"""QQ adapter runtime: event pipeline, planner gate, tools and replies.

Ties the OneBot transport to the Chiyuki agent sessions. Responsibilities:

* normalise inbound OneBot events into :class:`InboundMessage`
* enforce access lists and deduplicate retried deliveries
* debounce bursts of messages, then ask the reply-necessity planner gate
  whether to answer (aligned with MaiBot's behaviour)
* build a context-rich prompt, run the agent turn, and send the reply back
* expose QQ actions as tools the model can call mid-turn
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

import asyncio
import base64
import contextvars
import json
import mimetypes
import os
import random
import re
import socket
import sys
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Iterator, List, Optional
from urllib.parse import urlsplit

from src.tools import ToolDef
from src.vision import to_data_uri
from src.image_inputs import expand_image
from src import attachments
from src import interaction
from src.commands import (COMMAND_DENIED, COMMAND_DISABLED, COMMAND_OK,
                          COMMAND_UNKNOWN, parse_command)
from src.permissions import ROLE_ADMIN, ROLE_PUBLIC, bind_role
from src.session_context import bind_mode, bind_profile, bind_session
from src.reply_blocks import render_plain
from src.plugin import PromptInjection
from src.logger import get_logger

from plugins.stickers import (
    inline_marker_spans,
    parse_inline_markers,
    remove_marker_at,
    strip_inline_markers,
    tidy_spacing,
)

from .config import as_list, deep_merge
from .dialect import (OneBotDialect, build_dialect, dialect_for_app_name)
from .directives import (InlineTag, apply_inline_tags, at_placeholder,
                         parse_inline_tags, strip_inline_tags)
from . import chatlog, decisions, panel_state
from .decider import ReplyDecision, ReplyDecider, build_decider
from .onebot import OneBotManager
from .planner import ChatGateState, ReplyNecessityInput, score_reply_necessity
from .silence import SilenceStore
from .quoted import (QuotedContent, extract_forwards, extract_forwards_rich,
                     extract_quoted, is_forward_segment)
from .segment import (ParsedMessage, build_rich_segments, build_reply_segments,
                      clean_media_label, looks_like_media_file, parse_message,
                      split_text)
from .segmentation import (DEFAULT_MARKER, segment_reply, split_by_marker,
                           strip_marker, tidy_message_text)
from .session import QQSessionManager, chat_key
from .tool_catalog import build_tool_catalog
from .waiting import (budget_text, coerce_wait_seconds, followup_note,
                      format_wait_seconds, normalize_wait_config,
                      wait_state_at, fresh_wait_state)
from .i18n import (configure as configure_i18n, media_emoji_described,
                   media_emoji_failed, media_emoji_named, media_file_named,
                   media_image_described, media_image_failed,
                   media_label, media_placeholder, media_voice_transcribed,
                   tr)

NO_REPLY_SENTINEL = "[NO_REPLY]"

# How many times the vision model is asked to describe one image before the
# adapter gives up and marks the placeholder as unrecognised.
IMAGE_DESC_MAX_ATTEMPTS = 2

# How many images are described at the same time. One request takes ~20 s on
# the Qwen vision endpoints, so a five-image turn used to block the reply for
# well over a minute; three in flight keeps that under half and stays well
# inside a normal rate limit.
IMAGE_DESC_CONCURRENCY = 3

# Emitted for every planner decision, right before a reply is acted on. It is
# the adapter's public veto point: a plugin may return a dict with any of
# ``reply`` / ``reason`` / ``direction`` / ``source`` /
# ``at_user_id`` / ``quote_message_id`` to override the decision (see
# ``silent_treatment`` for the reference user).
QQ_BEFORE_REPLY_HOOK = "qq:before_reply"

# Emitted *after* a reply has been completely delivered to the chat (all text
# bubbles of all segments are gone).  A plugin that wants to append something
# of its own - the TTS voice, for one - waits for this instead of guessing with
# a fixed delay: ``message:after`` fires while the reply is still on its way
# out (smart segmentation costs a model call, then ``min_interval`` paces every
# bubble), so a delay-based voice lands *between* two bubbles and the chat turns
# into "文字、语音、文字、语音".
QQ_REPLY_SENT_HOOK = "qq:reply_sent"

from .companion import (
    build_companion_request,
    companion_values,
    is_generic_opening,
    render_companion_template,
    retry_note as companion_retry_note,
    transcript_lines,
)

log = get_logger("qq_adapter")

QQ_TOOL_NAMES = [
    "qq_send_message",
    "qq_send_image",
    "qq_send_file",
    "qq_send_video",
    "qq_send_music",
    "qq_send_emoji",
    "qq_poke",
    "qq_recall_message",
    "qq_get_group_member_info",
    "qq_get_group_info",
    "qq_list_groups",
    "qq_list_group_members",
    "qq_list_recent_messages",
]

# A QQ group can hold hundreds of members; cap the tool output so one call
# cannot flood the model context. ``limit`` may raise it up to the max.
GROUP_MEMBER_DEFAULT_LIMIT = 200
GROUP_MEMBER_MAX_LIMIT = 500

# Longest description kept inside an inline ``[图片：…]`` / ``[表情包：…]``
# marker. Frame-by-frame animation descriptions are far longer than that and
# the frames are attached to the request anyway, so the marker keeps a gist.
MEDIA_LABEL_MAX_CHARS = 600

_CURRENT_CHAT: contextvars.ContextVar = contextvars.ContextVar("qq_current_chat", default=None)

_HEADING_RE = re.compile(r"^[ \t]*#{1,6}[ \t]*", re.MULTILINE)
_BULLET_RE = re.compile(r"^[ \t]*[-*+][ \t]+", re.MULTILINE)
# OneBot message ids are signed ints; NapCat/Lagrange regularly emit negative
# ids, so ``str(id).isdigit()`` is *not* a valid "is this a real id" check.
_SIGNED_ID_RE = re.compile(r"^-?\d+$")


def format_command_reply(name: str, status: str, output: Optional[str]) -> str:
    """Render the reply text for a finished command from its status.

    ``name`` is the *command name only* - arguments are never echoed back, so a
    long prompt typed after an unknown command cannot be mistaken for part of
    the command itself. Each failure mode gets its own wording:

    * unknown       -> the name is not registered at all;
    * denied        -> registered, but the sender's role is too low;
    * disabled      -> registered, but the profile excludes its plugin;
    * ok            -> print the output, or say it produced none.
    """
    if status == COMMAND_UNKNOWN:
        return tr("qq_command_unknown",
                  "未知命令：/{name}（发送 /help 查看可用命令）", name=name)
    if status == COMMAND_DENIED:
        return tr("qq_command_denied",
                  "命令 /{name} 需要管理员权限（发送 /help 查看你可以使用的命令）",
                  name=name)
    if status == COMMAND_DISABLED:
        return tr("qq_command_disabled",
                  "命令 /{name} 存在，但当前配置档案没有启用它所属的插件"
                  "（发送 /help 查看可用命令）", name=name)
    text = "" if output is None else str(output)
    return text if text.strip() else tr("qq_command_no_output", "（命令无输出）")



def _error_kind(exc: BaseException) -> str:
    """Python's own exception type name for *exc*.

    Builtins stay bare (``ValueError``) because their name is unambiguous;
    anything else keeps its module so a reader can tell ``httpx.ConnectError``
    from some random plugin's ``ConnectError``. This is deliberately *not*
    translated: the class name is what a traceback or a bug report uses.
    """
    cls = type(exc)
    name = getattr(cls, "__qualname__", None) or cls.__name__
    module = getattr(cls, "__module__", "") or ""
    if module in ("", "builtins", "__main__"):
        return name
    # ``asyncio.exceptions.CancelledError`` is just ``asyncio.CancelledError``
    # for anyone reading a chat message - collapse that private submodule.
    head, _, tail = module.rpartition(".")
    if head and tail in ("exceptions", "errors"):
        parent = sys.modules.get(head)
        if parent is not None and getattr(parent, name, None) is cls:
            module = head
    return f"{module}.{name}"


def _error_brief(exc: BaseException) -> str:
    """``TypeError: expecting str`` - type name plus message, never just ``""``.

    Several exceptions stringify to an empty string (``CancelledError``,
    ``TimeoutError()`` ...), which used to leave replies like
    ``命令执行失败:`` with nothing after the colon.
    """
    kind = _error_kind(exc)
    text = str(exc).strip()
    return f"{kind}: {text}" if text else kind


def _markdown_to_plain(md: str) -> str:
    """Flatten the thinking summary markdown into QQ-friendly plain text."""
    text = md or ""
    text = _HEADING_RE.sub("", text)
    text = _BULLET_RE.sub("• ", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return text.strip()


def _human_duration(seconds: int) -> str:
    """Render a ban duration for human/model consumption."""
    if seconds <= 0:
        return tr("qq_duration_permanent", "永久")
    if seconds < 60:
        return tr("qq_duration_seconds", "{value}秒", value=seconds)
    if seconds < 3600:
        return tr("qq_duration_minutes", "{value}分钟", value=seconds // 60)
    if seconds < 86400:
        return tr("qq_duration_hours", "{value}小时", value=seconds // 3600)
    return tr("qq_duration_days", "{value}天", value=seconds // 86400)


@dataclass
class InboundMessage:
    post_type: str
    message_type: str  # "group" | "private"
    user_id: str
    self_id: str
    message_id: str
    timestamp: float
    parsed: ParsedMessage
    sender_name: str = ""
    sender_card: str = ""
    group_id: Optional[str] = None
    group_name: str = ""
    # LLOneBot/OneBot report the peer of a self-sent private message via
    # ``target_id`` while ``user_id`` stays the bot itself. Keeping it separate
    # lets the transcript stay under the real conversation key.
    target_id: Optional[str] = None
    raw: Optional[list] = None
    quoted: Optional[QuotedContent] = None
    system: bool = False
    mid: str = ""
    rich: List[Dict[str, Any]] = field(default_factory=list)
    forward_cards: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def key(self) -> str:
        if self.message_type == "group":
            target = self.group_id
        else:
            target = self.target_id or self.user_id
        return chat_key(self.message_type, target)

    @property
    def display_name(self) -> str:
        return self.sender_card or self.sender_name or self.user_id


@dataclass
class RecentEntry:
    name: str
    user_id: str
    text: str
    is_self: bool
    timestamp: float
    message_id: str
    images: List[str] = field(default_factory=list)
    emojis: List[str] = field(default_factory=list)
    files: List[Dict[str, Any]] = field(default_factory=list)
    quoted: Optional[QuotedContent] = None
    system: bool = False
    seq: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class ChatContext:
    """ContextVar payload so QQ tools know where to send."""

    adapter: "QQAdapter"
    key: str
    message_type: str
    user_id: str
    group_id: Optional[str]
    last_message_id: str
    # Role of the *sender* for permission checks (``admin`` / ``public``). Set
    # when the command is dispatched so the announcement and the execution run
    # under the same role the message was accepted with.
    role: str = ROLE_ADMIN


class QQAdapter:
    # The adapter registers its ``qq_*`` tools with ``owner=self``. The tool
    # registry reads the owning plugin name off that object
    # (``ToolRegistry.owner_name``), so it must match the plugin name: without
    # it the owner looks like a *core* tool, and a mode that lists owning
    # plugins in ``tool_plugins`` (e.g. the 「日常」 mode) silently drops every
    # QQ tool because ``None`` is not in its allowlist.
    name = "qq_adapter"

    # The ``qq:reply_sent`` event name, so a plugin can discover whether this
    # adapter reports "the text is out" without importing the module.
    REPLY_SENT_HOOK = QQ_REPLY_SENT_HOOK

    # At most this many ``[Sticker:…]`` markers per reply become their own
    # message; every extra marker would add one more bubble to the chat.
    _MAX_INLINE_STICKERS = 3

    def __init__(self, config: Dict[str, Any], session_manager: QQSessionManager,
                 i18n: Any = None, decider: Any = None, persona: str = "",
                 vision: Any = None, main_supports_vision: bool = False,
                 segmenter: Any = None, hook_manager: Any = None,
                 app_config: Any = None, character_id: str = ""):
        # Every helper in this package resolves translations lazily through the
        # module-level language; keep it in sync even when the adapter is
        # constructed directly (tests, tooling) rather than by the plugin.
        configure_i18n(getattr(i18n, "language", None))
        self.config = config
        self.sessions = session_manager
        self.i18n = i18n
        self.decider = decider
        self.segmenter = segmenter
        self.persona = persona or ""
        # Kept so per-profile planner overrides can rebuild a decider on demand
        # (they may point at a different model than the global decision config).
        self._app_config = app_config
        self._base_persona = persona or ""
        # Global persona id; a profile persona may override it per chat.
        self._base_character_id = str(character_id or "").strip()
        self._decision_cfg = config.get("decision", {}) or {}
        # profile id -> (signature, ReplyDecider|None); rebuilt when the
        # profile's planner override or the global decision config changes.
        self._decider_cache: Dict[str, tuple] = {}
        self.vision = vision
        self.main_supports_vision = bool(main_supports_vision)
        self._hook_manager = hook_manager
        # key -> (monotonic timestamp, answer) of the last *fully delivered*
        # reply; ``last_reply_sent`` exposes it to follow-up plugins.
        self._last_reply_sent: Dict[str, Any] = {}
        self._image_desc: Dict[str, str] = {}
        # Original image ref -> how many times the vision model failed on it.
        # Failures are retried (a transient empty response is common) but not
        # cached as "no description", and never retried forever.
        self._image_desc_failed: Dict[str, int] = {}
        # Original image ref -> local path in the shared uploads dir, so each
        # inbound image is downloaded/persisted at most once per adapter.
        self._image_files: Dict[str, str] = {}
        # Generic attachment refs (including videos) share the same cache.
        self._attachment_files: Dict[str, str] = {}
        # 语音转写缓存：原始 record ref -> 文本（由 voice_recognition 插件提供）。
        self._voice_text: Dict[str, str] = {}
        # record ref -> 已解析出的可下载地址，避免重复调用 get_record。
        self._record_files: Dict[str, str] = {}
        # 原始语音/视频引用 -> 本机缓存的绝对路径。供 qq:media、语音识别和
        # 后续多模态插件使用；不能把 OneBot 容器内的 path 当成这个路径。
        self._av_local_files: Dict[str, str] = {}
        self._voice_file_cache: Dict[str, str] = {}

        conn_cfg = config.get("connection", {})
        self._config_conn = dict(conn_cfg)
        self._implementation_cfg = str(
            conn_cfg.get("implementation", "auto") or "auto"
        ).strip().lower()
        # ``auto`` starts with the standard OneBot dialect and is refined by
        # get_version_info after the websocket connects. An explicit value
        # (napcat / llonebot / generic) skips detection and also fixes the
        # outgoing image / mface field names.
        self._dialect: OneBotDialect = build_dialect(self._implementation_cfg)
        if self._implementation_cfg not in ("", "auto", "generic", "napcat", "llonebot"):
            log.warning(_i18n_t("qq_adapter_55cd0e77ef", "未知 OneBot 实现 %r，使用通用方言"), self._implementation_cfg)
        self._dialect_detected = self._implementation_cfg not in ("", "auto")
        # Bumped on every disconnect so a stale probe cannot overwrite the
        # dialect detected for a newer connection.
        self._dialect_epoch = 0
        self._onebot = OneBotManager(conn_cfg, on_event=self._on_event, on_state=self._on_state)

        self._bot_cfg = config.get("bot", {})
        self._access = config.get("access", {})
        self._trigger = config.get("trigger", {})
        self._reply_cfg = config.get("reply", {})
        self._forward_cfg = self._reply_cfg.get("forward", {}) or {}
        self._inline_cfg = self._reply_cfg.get("inline_directives", {}) or {}
        self._quoted_cfg = config.get("quoted_message", {})
        self._notice_cfg = config.get("notice", {})
        self._tool_cfg = config.get("tools", {})
        self._cmd_cfg = config.get("commands", {})
        self._media_cfg = config.get("media", {}) or {}
        self._intermediate_cfg = config.get("intermediate", {})
        self._mention_cfg = config.get("mentions", {}) or {}
        self._silent_cfg = config.get("silent", {}) or {}
        # OneBot 真实状态（get_status / get_version_info）的查询配置与缓存。
        # 后台线程刷新，status() 只读缓存，绝不阻塞消息收发。
        self._status_cfg = config.get("status", {}) or {}
        self._status_cache: Dict[str, Any] = {}
        self._status_cache_at = 0.0
        self._status_error = ""
        self._status_lock = threading.Lock()
        self._status_probing = False
        self._debug = config.get("debug", {})
        self._log_events = bool(self._debug.get("log_events"))

        # @ 提及渲染配置：把 @QQ号 变成 @名称/人格ID(号码)
        self._mention_enabled = bool(self._mention_cfg.get("enabled", True))
        self._mention_fetch_names = bool(self._mention_cfg.get("fetch_names", True))
        self._mention_name_style = str(
            self._mention_cfg.get("name_style", "card") or "card"
        )
        self._member_personas: Dict[str, str] = {}
        for key, value in (self._mention_cfg.get("member_personas") or {}).items():
            skey = str(key).strip()
            sval = str(value).strip()
            if skey and sval:
                self._member_personas[skey] = sval

        self._self_ids = {str(x) for x in as_list(self._bot_cfg.get("self_ids"))}
        self._wake_words = [w.lower() for w in as_list(self._trigger.get("wake_words"))]

        self._gate_states: Dict[str, ChatGateState] = {}
        # 静默模式（/mute）：开关状态 + 静默期间错过的消息，落盘到
        # data/plugin_data/qq_adapter/silent.json，重启后仍然有效。
        try:
            silence_limit = int(self._silent_cfg.get("max_recall_messages", 100) or 100)
        except (TypeError, ValueError):
            silence_limit = 100
        self._silence = SilenceStore(max_messages=silence_limit)
        self._recent: Dict[str, Deque[RecentEntry]] = {}
        self._pending: Dict[str, List[InboundMessage]] = {}
        self._gen: Dict[str, int] = {}
        self._tasks: Dict[str, asyncio.Task] = {}
        self._seen: Dict[str, float] = {}
        self._lock = threading.RLock()
        # Per-chat serialisation. ``_inbound_locks`` keeps ``_recent`` /
        # ``_pending`` in arrival order while the (async) quoting/forward
        # enrichment of earlier messages is still running. ``_turn_locks``
        # ensures a chat runs at most one agent turn at a time, so a slow turn
        # can never have its reply overtaken by a later, faster one.
        self._inbound_locks: Dict[str, asyncio.Lock] = {}
        self._turn_locks: Dict[str, asyncio.Lock] = {}
        # chat_key -> True while an agent turn is actually running. Used by the
        # debounce to avoid firing a second reply the instant a slow turn ends.
        self._turn_active: Dict[str, bool] = {}

        self._group_names: Dict[str, str] = {}
        self._member_names: Dict[str, str] = {}
        # group_id -> 禁言到期时间戳（float("inf") 表示永久禁言）
        self._muted_until: Dict[str, float] = {}
        self._started = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._tool_registry: Any = None
        self._registered_tools: set = set()
        # Outbound ids of intermediate progress notices (thinking / tool calls).
        # They are dropped from ``_recent`` so they never become model context.
        self._progress_ids: set = set()
        # chat_key -> {"event": threading.Event, "holder": dict}. Installed
        # while an ``ask_user`` tool waits for the user's next message.
        self._ask_waiters: Dict[str, Dict[str, Any]] = {}
        # chat_key -> asyncio.Task sleeping out a planner ``action: "wait"``.
        # A new inbound message, /stop, /clear, /mute or deleting the chat
        # cancels it; the timer firing re-asks the planner.
        self._wait_tasks: Dict[str, asyncio.Task] = {}
        # chat_key -> {"rounds": int, "seconds": float, "updated": monotonic}.
        # A wait streak survives a cancellation by a new message, so
        # "wait -> new message -> wait" keeps counting; a real reply/skip,
        # /clear, /stop or ``decision.wait.reset_seconds`` of quiet resets it.
        self._wait_streaks: Dict[str, Dict[str, Any]] = {}
        # chat_key -> note injected into the planner's ``note`` field for the
        # next decision only (used by the post-wait re-judgement).
        self._turn_notes: Dict[str, str] = {}

        # ``/clear`` wipes the session manager's stores (history, panel
        # transcript, planner decisions); the buffers below live here, so the
        # manager calls back into us to drop them as well.
        register = getattr(self.sessions, "set_clear_hook", None)
        if callable(register):
            register(self._on_context_cleared)
        # ``/session new|switch|delete`` swaps a chat's ``conversation_history``
        # in place. ``_recent`` is not part of that store, so the adapter has to
        # drop it itself; otherwise the injected "最近聊天记录" still carries
        # the previous topic into the first turn of the new one.
        register_topic = getattr(self.sessions, "set_topic_hook", None)
        if callable(register_topic):
            register_topic(self._on_topic_changed)
        # ``/stop`` ends the turn through the session's cancellation token; the
        # queued-message buffer and a blocked ``ask_user`` wait live here.
        register_stop = getattr(self.sessions, "set_stop_hook", None)
        if callable(register_stop):
            register_stop(self._on_stop_requested)

    def _on_stop_requested(self, key: str) -> None:
        """Drop a chat's queued work when ``/stop`` is issued.

        The running turn is cancelled by the session itself. What must be
        dropped here: the debounced batch that has not started yet (otherwise
        it fires right after the stop and answers the very messages the user
        just cancelled), and an ``ask_user`` question that is blocking the
        worker thread (it would otherwise sit there for up to ``timeout``).
        """
        with self._lock:
            self._pending.pop(key, None)
            # Bumping the generation invalidates any debounce task still
            # sleeping, exactly like ``/clear`` does.
            self._gen[key] = self._gen.get(key, 0) + 1
            waiter = self._ask_waiters.pop(key, None)
            cancel = getattr(self, "_cancel_wait_locked", None)
            if callable(cancel):
                cancel(key)
            notes = getattr(self, "_turn_notes", None)
            if isinstance(notes, dict):
                notes.pop(key, None)
        reset = getattr(self, "_reset_wait_streak", None)
        if callable(reset):
            reset(key)
        if waiter is not None:
            # An empty answer is what the tool sees for "the user did not
            # answer"; the model is about to be stopped anyway.
            waiter["holder"]["answer"] = ""
            waiter["event"].set()
            self._dbg(_i18n_t("qq_adapter_e41f4ee413", "停止时释放 ask_user 等待: %s"), key)

    def _on_context_cleared(self, key: str) -> None:
        """Forget a chat's in-memory context after ``/clear``.

        ``_recent`` is what the planner is shown as "the conversation so far",
        and ``_pending`` holds the debounced batch waiting to be answered. Left
        alone they would keep feeding pre-``/clear`` messages into the next turn,
        which makes the clear look like it did nothing.
        """
        with self._lock:
            self._recent.pop(key, None)
            self._pending.pop(key, None)
            # Bumping the generation invalidates any debounce task still
            # sleeping, so an old burst cannot fire a reply after the clear.
            self._gen[key] = self._gen.get(key, 0) + 1
            # A pending planner ``wait`` belongs to the old topic too.
            cancel = getattr(self, "_cancel_wait_locked", None)
            if callable(cancel):
                cancel(key)
            notes = getattr(self, "_turn_notes", None)
            if isinstance(notes, dict):
                notes.pop(key, None)
        reset = getattr(self, "_reset_wait_streak", None)
        if callable(reset):
            reset(key)

    def _on_topic_changed(self, key: str) -> None:
        """Forget a chat's recent-chat window after ``/session new|switch``.

        The topic store replaces ``ChatSession.conversation_history``, but the
        per-chat ``_recent`` buffer -- rendered as "最近聊天记录" into every
        ``<qq_context>`` and handed to the reply planner -- lives in the
        adapter. Keeping it means a brand-new topic still reads (and quotes)
        the previous conversation, which looks exactly like ``/session new``
        did nothing. Same treatment as ``/clear``: drop the buffer and any
        debounced batch that belongs to the old topic.
        """
        self._on_context_cleared(key)
        self._dbg(_i18n_t("qq_adapter_7c58c64278", "会话切换后清理最近聊天缓冲: %s"), key)

    # ------------------------------------------------------------ silent mode

    def is_silent(self, key: str) -> bool:
        """Whether ``key`` is in ``/mute`` mode (no replies at all)."""
        return self._silence.is_silent(key)

    def silence_state(self, key: str) -> Dict[str, Any]:
        return self._silence.state(key)

    def enter_silence(self, key: str) -> Dict[str, Any]:
        """Start silent mode and make sure nothing already in flight speaks.

        A queued debounce batch or a running turn would otherwise answer right
        after the user asked for quiet, which looks like the command was
        ignored. Both are dropped here (the same path ``/stop`` uses).
        """
        state = self._silence.enter(key)
        self._on_stop_requested(key)
        try:
            session = self.sessions.get_session(key)
        except Exception:
            session = None
        if session is not None:
            stop = getattr(session, "request_stop", None)
            if callable(stop):
                try:
                    stop()
                except Exception:
                    pass
        log.info(_i18n_t("qq_adapter_c70388f0cb", "进入静默模式: %s"), key)
        return state

    def resume_silence(self, key: str) -> Dict[str, Any]:
        """Leave silent mode, optionally recalling what was missed."""
        state = self._silence.exit(key)
        messages = list(state.get("messages") or [])
        recall_enabled = bool(self._silent_cfg.get("recall_enabled", True))
        recalled = 0
        if messages and recall_enabled:
            recalled = self._inject_recall(key, messages, since=state.get("since"))
        log.info(_i18n_t("qq_adapter_1078bbf7d6", "退出静默模式: %s（错过 %d 条，召回 %d 条）"),
                 key, len(messages), recalled)
        return {
            "since": state.get("since"),
            "missed": len(messages),
            "recalled": recalled,
            "recall_enabled": recall_enabled,
        }

    def _record_silent(self, msg: InboundMessage) -> None:
        """Buffer one message that arrived while the chat was silent."""
        self._silence.record(msg.key, {
            "name": tr("qq_system_sender", "系统") if msg.system else msg.display_name,
            "user_id": msg.user_id,
            "text": self._message_text_for_model(msg),
            "system": bool(msg.system),
            "timestamp": msg.timestamp,
            "message_id": msg.message_id,
        })

    def _chat_label(self, key: str) -> str:
        kind, _, target = key.partition(":")
        if kind == "group":
            name = self._group_names.get(target, "")
            return tr("qq_silent_recall_group", "群聊「{name}」({id})",
                      name=name or "-", id=target)
        return tr("qq_silent_recall_private", "私聊 {id}", id=target)

    def _render_recall(self, key: str, messages: List[Dict[str, Any]],
                       since: Optional[str] = None) -> str:
        """Render the missed messages as a compact transcript for the model."""
        try:
            limit_msgs = int(self._silent_cfg.get("max_recall_messages", 100) or 100)
        except (TypeError, ValueError):
            limit_msgs = 100
        try:
            limit_chars = int(self._silent_cfg.get("max_recall_chars", 4000) or 4000)
        except (TypeError, ValueError):
            limit_chars = 4000

        items = list(messages)
        omitted = 0
        if 0 < limit_msgs < len(items):
            omitted = len(items) - limit_msgs
            items = items[-limit_msgs:]

        lines: List[str] = []
        used = 0
        for entry in reversed(items):
            stamp = ""
            try:
                stamp = datetime.fromtimestamp(
                    float(entry.get("timestamp") or 0)).strftime("%H:%M")
            except (TypeError, ValueError, OSError):
                stamp = ""
            text = str(entry.get("text") or "").strip()
            if not text:
                continue
            if entry.get("system"):
                line = f"[{stamp}] {text}" if stamp else text
            else:
                who = f"{entry.get('name') or entry.get('user_id')}" \
                      f"({entry.get('user_id')}): "
                line = f"[{stamp}] {who}{text}" if stamp else f"{who}{text}"
            if limit_chars > 0 and lines and used + len(line) > limit_chars:
                break
            lines.append(line)
            used += len(line)
        omitted += len(items) - len(lines)
        lines.reverse()

        header = tr(
            "qq_silent_recall_header",
            "（{label}：我在这段时间保持安静、没有回复。以下是我错过的消息，"
            "从 {since} 开始，共 {count} 条）",
            label=self._chat_label(key), since=since or "-", count=len(items))
        if omitted:
            header += "\n" + tr("qq_silent_recall_omitted",
                                "（更早的 {count} 条已省略）", count=omitted)
        return header + "\n" + "\n".join(lines)

    def _inject_recall(self, key: str, messages: List[Dict[str, Any]],
                       since: Optional[str] = None) -> int:
        """Append the recalled transcript to the chat's session history."""
        text = self._render_recall(key, messages, since=since).strip()
        if not text:
            return 0
        try:
            session = self.sessions.get_session(key)
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_8b16f4fcf0", "召回上下文失败（%s）: %s"), key, exc)
            return 0
        role = str(self._silent_cfg.get("recall_role", "system") or "system").strip().lower()
        if role not in ("system", "user"):
            role = "system"
        history = getattr(session, "conversation_history", None)
        if history is None:
            return 0
        # A mid-history ``system`` message is the same convention the
        # context_compactor plugin uses for its summaries.
        history.append({"role": role, "content": text})
        session.pending_resume = None
        save = getattr(self.sessions, "save", None)
        if callable(save):
            try:
                save(key)
            except Exception:
                pass
        return len(messages)

    # ------------------------------------------------------- access lists

    ACCESS_LISTS = ("group_whitelist", "group_blacklist",
                    "user_whitelist", "user_blacklist")

    def access_lists(self) -> Dict[str, List[str]]:
        """Snapshot of the four access lists currently in force."""
        return {name: as_list(self._access.get(name)) for name in self.ACCESS_LISTS}

    def update_access_list(self, name: str, values: List[str]) -> List[str]:
        """Persist one access list and apply it to the live adapter.

        Writes ``plugins/config/qq_adapter/config.yaml`` (comments preserved)
        and swaps the in-memory list, so the next inbound message is already
        checked against the new value - no restart, no plugin reload.
        """
        if name not in self.ACCESS_LISTS:
            raise ValueError(f"unknown access list: {name}")
        cleaned: List[str] = []
        for value in values:
            text = str(value).strip()
            if text and text not in cleaned:
                cleaned.append(text)
        from .config_store import update_config

        update_config({"access": {name: cleaned}})
        self._access[name] = cleaned
        log.info(_i18n_t("qq_adapter_473704f71e", "访问名单已更新 %s: %s"), name, cleaned)
        return cleaned

    # --------------------------------------------------- reply probability

    @staticmethod
    def _probability_of(trigger: Dict[str, Any]) -> float:
        try:
            value = float(trigger.get("reply_probability", 1.0))
        except (TypeError, ValueError):
            value = 1.0
        return max(0.0, min(1.0, value))

    def reply_probability(self) -> float:
        """Global reply probability (``trigger.reply_probability``)."""
        return self._probability_of(self._trigger)

    def effective_reply_probability(self, key: str) -> float:
        """Probability in force for ``key`` (a profile may override it)."""
        return self._probability_of(self._effective_trigger(key))

    def set_reply_probability(self, value: float) -> float:
        """Persist the global reply probability and apply it immediately."""
        value = max(0.0, min(1.0, float(value)))
        from .config_store import update_config

        update_config({"trigger": {"reply_probability": value}})
        self._trigger["reply_probability"] = value
        log.info(_i18n_t("qq_adapter_19362ce114", "触发概率已更新: %.2f"), value)
        return value

    def _dbg(self, message: Any, *args: Any) -> None:
        """Verbose trace: shown with ``--debug`` or ``debug.log_events: true``."""
        if self._log_events or log.is_debug():
            log.debug(message, *args, force=True)

    # -------------------------------------------------------------- lifecycle

    def start(self) -> None:
        self._started = True
        log.info(_i18n_t("qq_adapter_ffeee2f923", "QQ 适配器 OneBot 实现: %s%s"), self._dialect.label,
                 "" if self._implementation_cfg not in ("", "auto")
                 else _i18n_t("qq_adapter_dae080ea03", "（自动识别）"))
        self._onebot.start()

    def stop(self) -> None:
        self._started = False
        # Do not leave post-wait timers running after shutdown.
        with self._lock:
            keys = list(self._wait_tasks.keys())
            self._turn_notes.clear()
            self._wait_streaks.clear()
            for key in keys:
                self._cancel_wait_locked(key)
        try:
            self._onebot.stop()
        except Exception:
            pass
        log.info(tr("qq_stopped", "QQ 适配器已停止。"))

    def delete_chat(self, key: str) -> bool:
        """Delete a conversation's transcript and agent memory.

        Called by the control panel. This is the only way a stored chat is
        removed; after this the next message from that chat starts fresh.
        """
        chatlog.delete_chat(key)
        try:
            self.sessions.delete(key)
        except Exception as exc:  # pragma: no cover - best effort
            log.error(_i18n_t("qq_adapter_f89e836017", "删除会话历史失败 {0}: {1}", (key), (exc)))
        with self._lock:
            self._recent.pop(key, None)
            self._pending.pop(key, None)
            self._gen.pop(key, None)
            self._tasks.pop(key, None)
            self._turn_active.pop(key, None)
            self._gate_states.pop(key, None)
            self._cancel_wait_locked(key)
            self._turn_notes.pop(key, None)
            self._wait_streaks.pop(key, None)
        # A deleted chat should not come back as "still silent" after a restart.
        self._silence.clear(key)
        return True

    def _on_state(self, connected: bool, detail: str) -> None:
        state = _i18n_t("qq_adapter_65fe35c45e", "已连接") if connected else _i18n_t("qq_adapter_f2f3e9803c", "未连接")
        log.info(f"OneBot {state}: {detail}")
        if connected:
            self._schedule_group_refresh()
            self._schedule_dialect_detect()
            # Refresh the live OneBot status as soon as a link exists, so the
            # panel and /status have real get_status / get_version_info data.
            self._schedule_status_probe(force=True)
        elif self._implementation_cfg in ("", "auto"):
            # Re-probe on the next connection: the user may have switched the
            # bot implementation without reloading the plugin config.
            self._dialect_epoch += 1
            self._dialect_detected = False

    # ----------------------------------------------------------- implementation

    def _schedule_dialect_detect(self) -> None:
        """Probe ``get_version_info`` once per connection (auto mode only)."""
        if self._implementation_cfg not in ("", "auto") or self._dialect_detected:
            return
        epoch = self._dialect_epoch
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._detect_dialect(epoch))
        except RuntimeError:
            loop = self._onebot.loop
            if loop is not None and loop.is_running():
                asyncio.run_coroutine_threadsafe(self._detect_dialect(epoch), loop)

    async def _detect_dialect(self, epoch: Optional[int] = None) -> None:
        try:
            resp = await self._onebot.call_action_async("get_version_info", {})
        except Exception as exc:
            self._dbg(_i18n_t("qq_adapter_ae0552be47", "get_version_info 不可用，保持通用 OneBot 方言: %s"), exc)
            if epoch is None or epoch == self._dialect_epoch:
                self._dialect_detected = True
            return
        if epoch is not None and epoch != self._dialect_epoch:
            return
        data = resp.get("data") if isinstance(resp, dict) else None
        app_name = ""
        if isinstance(data, dict):
            app_name = str(data.get("app_name") or data.get("app")
                           or data.get("name") or "")
        detected = dialect_for_app_name(app_name)
        if detected is not None:
            self._dialect = detected
        else:
            self._dbg(_i18n_t("qq_adapter_20bae04666", "未识别的 OneBot 实现 %r，保持通用方言"), app_name)
        self._dialect_detected = True
        log.info(_i18n_t("qq_adapter_bed46b36f0", "OneBot 实现: %s%s"), self._dialect.label,
                 f" ({app_name})" if app_name else "")

    def _finalize_segments(self, segments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Apply implementation-specific outgoing field names."""
        try:
            return self._dialect.normalize_outgoing_segments(segments)
        except Exception as exc:  # never drop a reply because of a dialect bug
            self._dbg(_i18n_t("qq_adapter_267c0ea2a0", "方言出站转换失败，按原样发送: %s"), exc)
            return segments

    def _schedule_group_refresh(self) -> None:
        """Refresh the joined-group list once a link is up."""
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._refresh_group_list())
        except RuntimeError:
            loop = self._onebot.loop
            if loop is not None and loop.is_running():
                asyncio.run_coroutine_threadsafe(self._refresh_group_list(), loop)

    async def _refresh_group_list(self) -> None:
        try:
            resp = await self._onebot.call_action_async("get_group_list", {})
        except Exception as exc:
            self._dbg(_i18n_t("qq_adapter_6b496885e9", "获取群列表失败: %s"), exc)
            return
        groups = resp.get("data") or []
        if not isinstance(groups, list):
            return
        chatlog.record_groups(groups)
        with self._lock:
            for group in groups:
                if not isinstance(group, dict):
                    continue
                gid = group.get("group_id")
                name = str(group.get("group_name") or "")
                if gid is not None and name:
                    self._group_names[str(gid)] = name
        self._dbg(_i18n_t("qq_adapter_ba8503cc95", "已同步群列表 (%d)"), len(groups))

    # --------------------------------------------------------------- inbound

    def _on_event(self, payload: Dict[str, Any]) -> None:
        """Callback invoked on the OneBot event loop thread."""
        self._dbg("event %s/%s: %s", payload.get("post_type"), payload.get("message_type"),
                  json.dumps(payload, ensure_ascii=False, default=str)[:4000])

        post_type = payload.get("post_type")
        if payload.get("self_id") is not None:
            self._self_ids.add(str(payload["self_id"]))

        if post_type == "message":
            self._handle_message_event(payload, is_self=False)
        elif post_type == "message_sent":
            self._handle_message_event(payload, is_self=True)
        elif post_type == "notice":
            self._handle_notice(payload)
        elif post_type == "request":
            self._handle_request(payload)

    def _handle_message_event(self, payload: Dict[str, Any], is_self: bool) -> None:
        loop = self._onebot.loop
        if loop is None:
            return
        loop.call_soon_threadsafe(self._schedule_message_task, payload, is_self)

    def _schedule_message_task(self, payload: Dict[str, Any], is_self: bool) -> None:
        try:
            asyncio.ensure_future(self._process_message_event(payload, is_self))
        except RuntimeError:
            pass

    async def _process_message_event(self, payload: Dict[str, Any], is_self: bool) -> None:
        try:
            msg = self._build_inbound(payload, is_self=is_self)
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_eb954613c3", "解析消息失败: {0}", (exc)))
            return
        if msg is None:
            return
        self._dbg("inbound%s %s id=%s from=%s(%s): %r", " [self]" if is_self else "",
                  msg.key, msg.message_id, msg.display_name, msg.user_id,
                  (msg.parsed.text or "")[:300])
        # QQ CDN URLs expire. Cache every attachment before any async quote /
        # forward lookup or model work, even if this turn never uses the image.
        await self._persist_message_media(msg)
        # Enrichment (quoted / merged-forward fetches) is async and may take
        # different amounts of time per message. Holding the chat's inbound lock
        # keeps messages recorded in the exact order they arrived, even when an
        # earlier one is still fetching its quote while a later one is ready.
        async with self._inbound_lock(msg.key):
            if not is_self:
                await self._resolve_mentions(msg)
                self._refresh_mention_text(msg)
                await self._enrich_quoted(msg)
                await self._enrich_forwards(msg)
            # Quotes / chat records were fetched after the first pass and may
            # contain additional expiring references. Persist those too before
            # recording or handing the message to the model pipeline.
            await self._persist_message_media(msg)
            self._dispatch_inbound(msg)
            self._dbg(_i18n_t("qq_adapter_6fab70d2d4", "已记录入站消息 %s (pending=%d)"), msg.message_id,
                      len(self._pending.get(msg.key, [])))

    async def _enrich_quoted(self, msg: InboundMessage) -> None:
        """Fetch the content of a quoted message and attach it to ``msg``."""
        if not self._quoted_cfg.get("enabled", True):
            return
        reply_id = msg.parsed.reply_id
        if not reply_id:
            return
        try:
            msg.quoted = await extract_quoted(
                self._onebot,
                reply_id,
                cfg=self._quoted_cfg,
                group_id=msg.group_id,
                message_type=msg.message_type,
                self_ids=self._self_ids,
                self_name=self._profile_bot_name(msg.key),
            )
            if msg.quoted is not None:
                self._dbg(_i18n_t("qq_adapter_4b055dc04b", "引用消息 %s 解析成功: sender=%s text=%r"),
                          reply_id, getattr(msg.quoted, "sender", ""),
                          str(getattr(msg.quoted, "text", ""))[:200])
        except Exception as exc:
            self._dbg(_i18n_t("qq_adapter_15c6cc5dbf", "获取引用消息失败 (%s): %s"), reply_id, exc)

    async def _enrich_forwards(self, msg: InboundMessage) -> None:
        """Expand merged-forward ("chat record") segments sent directly.

        The referenced nodes (including nested chat records, bounded by the
        configured recursion depth) are fetched and inlined into the message
        text for the model; their images are appended so the usual vision
        pipeline handles them (native image input or vision description). In the
        same pass a structured view is built and kept on the message so the QQ
        panel can render the chat record as an expandable card.
        """
        if not self._quoted_cfg.get("enabled", True):
            return
        if not any(is_forward_segment(seg) for seg in msg.parsed.segments):
            return
        try:
            bot_name = self._profile_bot_name(msg.key)
            results = await asyncio.gather(
                extract_forwards(
                    self._onebot,
                    msg.parsed.segments,
                    cfg=self._quoted_cfg,
                    group_id=msg.group_id,
                    message_type=msg.message_type,
                    self_ids=self._self_ids,
                    self_name=bot_name,
                ),
                extract_forwards_rich(
                    self._onebot,
                    msg.parsed.segments,
                    cfg=self._quoted_cfg,
                    group_id=msg.group_id,
                    message_type=msg.message_type,
                    self_ids=self._self_ids,
                    self_name=bot_name,
                ),
                return_exceptions=True,
            )
        except Exception as exc:
            self._dbg(_i18n_t("qq_adapter_c44c0b700d", "解析合并转发失败: %s"), exc)
            return
        content = results[0] if isinstance(results[0], QuotedContent) else None
        cards = results[1] if isinstance(results[1], list) else []
        if cards:
            msg.forward_cards = cards
        if content is None:
            return
        # Render the block *without* annotating it here: descriptions are only
        # computed later (in ``_prepare_images``), so annotating now would bake
        # bare ``[图片]`` markers into the text and leave no way to fill them
        # in. The block keeps its markers and the forward's media sequence is
        # spliced into the message's own sequence below, so the normal
        # ``_annotate`` pass (model prompt / recent context) fills them in.
        block = self._render_quoted(content, annotate=False)
        if not block and content.media_seq:
            # A record whose nodes carry media but no text renders to an empty
            # string. Synthesise the markers so the spliced media sequence
            # still lines up with real placeholders in the text.
            block = " ".join(
                media_placeholder(
                    "emoji" if item.get("kind") == "emoji"
                    else "voice" if item.get("kind") == "record"
                    else "image")
                for item in content.media_seq)
        marker = media_placeholder("forward")
        marker_at = msg.parsed.text.find(marker)
        if block:
            if marker_at >= 0:
                before = msg.parsed.text[:marker_at]
                after = msg.parsed.text[marker_at + len(marker):]
                # Only strip the *remaining* top-level markers: a nested chat
                # record that could not be expanded leaves a literal
                # ``[合并转发]`` inside the block, and that one must stay (it
                # is how the model learns something was there).
                msg.parsed.text = before + tr(
                    "qq_media_forward_block", "【合并转发消息】\n{block}",
                    block=block) + after.replace(marker, "")
            else:
                msg.parsed.text = tr(
                    "qq_media_forward_append",
                    "{text}\n【合并转发消息】\n{block}",
                    text=msg.parsed.text, block=block).strip()
        if content.images:
            msg.parsed.images.extend(content.images)
        # The chat record's ``[图片]`` / ``[表情包]`` markers are part of the
        # message text now, but ``_annotate`` matches them against
        # ``parsed.media_seq`` in document order. Without this splice the
        # markers inside the block could never be resolved, which is why a
        # chat record reached the model as a wall of bare ``[图片]``.
        self._splice_media_seq(msg.parsed, marker_at, content.media_seq)

    @staticmethod
    def _media_marker_count(text: str) -> int:
        """How many annotatable media markers ``text`` contains."""
        labels = (media_placeholder("image"), media_placeholder("emoji"),
                  media_placeholder("voice"))
        pattern = "|".join(re.escape(label) for label in labels)
        return len(re.findall(pattern, text or ""))

    @classmethod
    def _splice_media_seq(cls, parsed: ParsedMessage, at: int,
                          seq: Optional[List[Dict[str, Any]]]) -> None:
        """Insert ``seq`` into ``parsed.media_seq`` at the right position.

        ``media_seq`` is consumed in document order, so a chat-record block
        spliced into the middle of the text must contribute its entries at the
        matching index - otherwise a description resolved for an image inside
        the record would land on an unrelated ``[图片]`` elsewhere in the
        message (or vice versa).
        """
        if not seq:
            return
        index = len(parsed.media_seq)
        if at is not None and at >= 0:
            index = min(cls._media_marker_count(parsed.text[:at]),
                        len(parsed.media_seq))
        parsed.media_seq[index:index] = [dict(item) for item in seq]


    @staticmethod
    def _merge_forward_cards(rich: List[Dict[str, Any]],
                             cards: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Replace forward placeholders with the fetched structured cards.

        ``build_rich_segments`` emits a bare ``{"type": "forward"}`` placeholder
        for every chat-record segment. The fetched cards already carry the full
        node list, so they replace the first placeholder; extra structured cards
        (or forward forms without a placeholder, e.g. ``json`` chat records) are
        appended so nothing is dropped.
        """
        if not cards:
            return rich
        result: List[Dict[str, Any]] = []
        inserted = False
        for item in rich:
            if item.get("type") == "forward":
                if not inserted:
                    result.extend(cards)
                    inserted = True
                continue
            result.append(item)
        if not inserted:
            result.extend(cards)
        return result

    def _attach_quote_card(self, rich: List[Dict[str, Any]],
                           quoted: Optional[QuotedContent]) -> List[Dict[str, Any]]:
        """Attach the fetched quoted message to the ``reply`` segment.

        The transcript stores only the reply id (QQ's own message id), which
        renders as an opaque ``引用 -123456`` in the panel. The quoted content
        is already fetched before recording, so a compact card is kept next to
        the id: the panel can then show who was quoted and a preview of the
        text / images, and link back to the original message when it is still
        in the transcript.
        """
        if quoted is None or not rich:
            return rich
        text = str(getattr(quoted, "text", "") or "").strip()
        card: Dict[str, Any] = {
            "id": str(getattr(quoted, "reply_id", "") or ""),
            "sender": str(getattr(quoted, "sender", "") or ""),
            "text": text[:600] + ("…" if len(text) > 600 else ""),
        }
        images = [str(ref) for ref in (getattr(quoted, "images", []) or [])
                  if str(ref or "").strip()]
        with self._lock:
            cached_images = [self._image_files.get(ref, ref)
                             for ref in images]
        # Panel image entries are either upload filenames or remote fallbacks.
        images = [str(Path(ref).name) if not ref.startswith(
                      ("http://", "https://", "data:", "base64://")) else ref
                  for ref in cached_images]
        if images:
            card["images"] = images[:3]
        files = [str(getattr(item, "name", "") or "") for item in
                 (getattr(quoted, "files", []) or [])]
        files = [name for name in files if name]
        if files:
            card["files"] = files[:3]
        if not (card["text"] or card.get("images") or card.get("files")):
            return rich
        for item in rich:
            if item.get("type") == "reply" and "quote" not in item:
                item["quote"] = card
                item.setdefault("id", card["id"])
                break
        return rich

    def _dispatch_inbound(self, msg: InboundMessage, enqueue: bool = True) -> None:
        """Runs on the event loop thread.

        ``enqueue=False`` records the message as context/transcript but never
        schedules a reply turn - used for pure system notices.
        """
        if self._is_duplicate(msg.message_id):
            self._dbg(_i18n_t("qq_adapter_e879f2d963", "丢弃重复消息 id=%s"), msg.message_id)
            return

        # Progress notices we just sent come back as ``message_sent`` events.
        # Don't let them count as chat history (or, worse, as the model's own
        # conversational turns and get re-injected as context).
        if msg.message_id and self._is_progress_message(msg.message_id):
            self._dbg(_i18n_t("qq_adapter_7353c98ccb", "忽略过程消息 id=%s"), msg.message_id)
            return

        is_self = msg.user_id in self._self_ids
        self._record_recent(msg.key, RecentEntry(
            name=msg.display_name,
            user_id=msg.user_id,
            text=msg.parsed.text,
            is_self=is_self,
            timestamp=msg.timestamp,
            message_id=msg.message_id,
            images=list(msg.parsed.images),
            emojis=list(msg.parsed.emojis),
            files=[dict(f) for f in msg.parsed.files],
            quoted=msg.quoted,
            system=msg.system,
            seq=[dict(item) for item in msg.parsed.media_seq],
        ))

        # Let other plugins observe inbound media (stickers, images, files).
        # Kept generic: qq_adapter never assumes what the observer does with it.
        if not is_self:
            self._emit_media_event(msg)

        gate = self._gate_for(msg.key)
        if is_self:
            gate.record_self_reply(msg.timestamp or time.time())
            self._dbg(_i18n_t("qq_adapter_25fe579930", "记录机器人自身消息 id=%s"), msg.message_id)
            return

        # Commands bypass the planner/agent pipeline entirely and are driven by
        # the shared command registry. Never let them fall through to the
        # normal reply path. Resolved *before* the ``ask_user`` check on
        # purpose: while a question is pending, ``/stop`` must still act as a
        # command instead of being consumed as the user's answer.
        command_text = self._command_candidate(msg)

        # An ``ask_user`` question is pending for this chat: this message is the
        # answer, not a new turn. Stop here so the blocked tool can resume.
        with self._lock:
            waiter = self._ask_waiters.pop(msg.key, None) \
                if command_text is None else None
        if waiter is not None:
            waiter["holder"]["answer"] = (msg.parsed.text or "").strip()
            waiter["event"].set()
            self._dbg(_i18n_t("qq_adapter_5d171dd2f3", "消息作为 ask_user 回答被消费: %r"), (msg.parsed.text or "")[:120])
            return

        content = msg.parsed.text or tr("qq_media_non_text", "[非文本消息]")
        quoted = self._render_quoted(msg.quoted)
        if quoted:
            content = tr("qq_record_quote", "{content}（引用：{quoted}）",
                         content=content, quoted=quoted[:200])
        rich = build_rich_segments(msg.parsed)
        rich = self._merge_forward_cards(rich, msg.forward_cards)
        rich = self._attach_quote_card(rich, msg.quoted)
        msg.rich = rich
        msg.mid = chatlog.record_message(
            msg.message_type,
            msg.group_id if msg.message_type == "group" else msg.user_id,
            role="user",
            content=content,
            name=msg.display_name,
            user_id=msg.user_id,
            group_name=msg.group_name,
            segments=rich,
            message_id=msg.message_id,
        )
        if rich:
            self._schedule_media_persist(
                msg.key, msg.mid, rich,
                getattr(msg.parsed, "records", []) or [])

        # Commands bypass the planner/agent pipeline entirely and are driven by
        # the shared command registry. Never let them fall through to the
        # normal reply path.
        if self._maybe_handle_command(msg, candidate=command_text):
            self._dbg(_i18n_t("qq_adapter_ecdd9284e9", "消息作为命令处理 id=%s"), msg.message_id)
            return

        if not self._allowed(msg):
            self._record_access_skip(msg)
            self._dbg(_i18n_t("qq_adapter_36334e76b6", "消息被访问控制拦截 id=%s"), msg.message_id)
            return

        # Companion sleep is an adapter-level gate: unlike a reply-decision
        # hook it prevents planner/vision/model work entirely. Returning True
        # means "handled": the message stays in the transcript but no turn is
        # queued. Commands above deliberately remain available while asleep.
        sleep_hook = self._hook_manager
        if sleep_hook is not None and sleep_hook.has("qq:before_process"):
            try:
                blocked = any(result is True for result in sleep_hook.emit(
                    "qq:before_process", message=msg, key=msg.key,
                    mode=self.sessions.get_session(msg.key).active_mode_id))
            except Exception:
                log.exception("qq:before_process hook failed for %s", msg.key)
                blocked = False
            if blocked:
                return

        # Silent mode (``/mute``): keep the message in the transcript and the
        # recall buffer, but never answer it. Commands were already dispatched
        # above, so ``/mute`` itself can still be used to come back.
        if self._silence.is_silent(msg.key):
            self._record_silent(msg)
            self._dbg(_i18n_t("qq_adapter_b9c266ee07", "静默中，仅记录消息 id=%s"), msg.message_id)
            return

        if not enqueue:
            return

        gate.record_message(msg.timestamp or time.time())
        self._pending.setdefault(msg.key, []).append(msg)

        max_pending = int(self._trigger.get("max_pending_messages", 20) or 20)
        if len(self._pending[msg.key]) > max_pending:
            self._pending[msg.key] = self._pending[msg.key][-max_pending:]

        try:
            self._schedule_debounce(msg.key)
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_005e737a46", "调度失败: {0}", (exc)))

    def _record_access_skip(self, msg: InboundMessage) -> None:
        """Log a message that never reached the planner because of access rules."""
        target = msg.group_id if msg.message_type == "group" else msg.user_id
        cfg = self._trigger.get("reply_necessity", {})
        reason = tr("qq_skip_access", "访问控制拦截")
        if msg.message_type == "group":
            if as_list(self._access.get("group_whitelist")) and str(target) not in as_list(self._access.get("group_whitelist")):
                reason = tr("qq_skip_group_not_whitelisted", "群不在白名单")
            elif str(target) in as_list(self._access.get("group_blacklist")):
                reason = tr("qq_skip_group_blacklisted", "群在黑名单")
        elif not self._access.get("private_enabled", True):
            reason = tr("qq_skip_private_disabled", "私聊已关闭")
        decisions.record({
            "key": msg.key,
            "kind": msg.message_type,
            "target_id": str(target),
            "name": msg.group_name or msg.display_name or str(target),
            "action": "skip",
            "reason": reason,
            "score": None,
            "threshold": int(cfg.get("threshold", 80) or 80),
            "detail": tr("qq_skip_not_scored", "该消息未进入 Planner 评分"),
            "preview": f"{msg.display_name}: {self._message_text_for_model(msg)[:120]}",
        })

    # --------------------------------------------------------------- commands

    def _is_admin(self, user_id: str) -> bool:
        admins = as_list(self._cmd_cfg.get("admins"))
        return bool(admins) and str(user_id) in admins

    def _role_for(self, user_id: str) -> str:
        """Permission role of a sender: admin when listed, else public."""
        return ROLE_ADMIN if self._is_admin(user_id) else ROLE_PUBLIC

    def _command_candidate(self, msg: InboundMessage) -> Optional[str]:
        """Return the command text (still carrying its prefix) when ``msg`` is
        syntactically a command, else ``None``.

        Purely syntactic: it checks the admin list, the prefix and - for
        non-admins - whether the name is a *registered* command. It does not
        apply the per-channel permission rules (``allow_group`` /
        ``require_at_in_group``); those live in :meth:`_command_body` /
        :meth:`_is_blocked_command` so a recognised-but-forbidden command can be
        told apart from ordinary chat.

        Strangers may drive public commands (``/help``, ``/mode``) when
        ``commands.allow_public`` is on. Their unknown ``/foo`` is deliberately
        *not* treated as a command: it must fall through to normal chat rather
        than be swallowed by the command layer.
        """
        cfg = self._cmd_cfg
        if not cfg.get("enabled", True):
            return None
        if msg.user_id in self._self_ids:
            return None
        is_admin = self._is_admin(msg.user_id)
        if not is_admin:
            if not cfg.get("allow_public", True):
                return None
            # Admins deliberately bypass the access lists (so a listed owner can
            # still drive the bot from an unlisted group); strangers must not.
            if not self._allowed(msg):
                return None
        text = msg.parsed.command_text()
        if not text:
            return None
        prefix = str(cfg.get("prefix", "/") or "/")
        if prefix and not text.startswith(prefix):
            return None
        if not is_admin and not self._is_known_command(text, prefix):
            return None
        return text

    def _is_known_command(self, text: str, prefix: str) -> bool:
        """Whether ``text`` names a command the registry can judge."""
        parsed = parse_command(text, prefix=prefix)
        if parsed is None or not parsed.name:
            return False
        lookup = getattr(self.sessions, "command_permission", None)
        if not callable(lookup):
            return True  # cannot tell; let the registry answer
        try:
            return lookup(parsed.name) is not None
        except Exception:
            return True

    def _command_body(self, msg: InboundMessage,
                      candidate: Optional[str] = None) -> Optional[str]:
        """Return the command string (without prefix) if ``msg`` is a command
        allowed to run here, else ``None``.

        ``candidate`` lets a caller that already ran :meth:`_command_candidate`
        (``_dispatch_inbound`` does, before the ``ask_user`` check) reuse it
        instead of resolving twice.
        """
        cfg = self._cmd_cfg
        text = self._command_candidate(msg) if candidate is None else candidate
        if text is None:
            return None
        if msg.message_type == "group":
            if not cfg.get("allow_group", True):
                return None
            if cfg.get("require_at_in_group", False):
                if not any(msg.parsed.is_at(sid) for sid in self._self_ids):
                    return None
        elif msg.message_type == "private":
            if not cfg.get("allow_private", True):
                return None
        else:
            return None

        prefix = str(cfg.get("prefix", "/") or "/")
        body = text[len(prefix):].strip()
        return body or None

    def _is_blocked_command(self, msg: InboundMessage) -> bool:
        """True when ``msg`` is a recognised command that this channel forbids
        from running (e.g. a group command without the required @).

        Such messages are swallowed instead of falling through to the normal
        reply pipeline - otherwise the persona model ends up "answering" a
        command (reciting the command list), which is exactly the confusing
        behaviour ``require_at_in_group`` is meant to avoid.
        """
        if self._command_candidate(msg) is None:
            return False
        cfg = self._cmd_cfg
        if msg.message_type == "group":
            if not cfg.get("allow_group", True):
                return True
            if cfg.get("require_at_in_group", False):
                return not any(msg.parsed.is_at(sid) for sid in self._self_ids)
            return False
        if msg.message_type == "private":
            return not cfg.get("allow_private", True)
        return True

    def _record_command_skip(self, msg: InboundMessage) -> None:
        """Log a command-shaped message that was swallowed because of the
        channel permission rules (shown in the QQ decision panel)."""
        if not self._cmd_cfg.get("log_decisions", True):
            return
        if msg.message_type == "group":
            target = msg.group_id
        else:
            target = msg.user_id
        decisions.record({
            "key": msg.key,
            "kind": msg.message_type,
            "target_id": str(target),
            "name": str(msg.user_id),
            "action": "skip",
            "reason": tr("qq_skip_command_untriggered",
                         "命令未满足条件（群聊未 @ 机器人或该渠道已禁用）"),
            "score": None,
            "threshold": None,
            "detail": tr("qq_skip_command_intercepted",
                         "命令消息已被拦截，未进入普通回复流程"),
            "source": "command",
            "preview": f"{msg.user_id}: {self._message_text_for_model(msg)[:120]}",
        })

    def _maybe_handle_command(self, msg: InboundMessage,
                              candidate: Optional[str] = None) -> bool:
        """Schedule execution of a command. Returns True if handled."""
        body = self._command_body(msg, candidate=candidate)
        if body is None:
            if self._is_blocked_command(msg):
                self._record_command_skip(msg)
                # Swallow it: a command-shaped message must never leak into the
                # normal chat/reply pipeline.
                return True
            return False
        context = ChatContext(
            adapter=self,
            key=msg.key,
            message_type=msg.message_type,
            user_id=msg.user_id,
            group_id=msg.group_id,
            last_message_id=msg.message_id,
            role=self._role_for(msg.user_id),
        )
        try:
            asyncio.ensure_future(self._run_command(context, "/" + body))
        except RuntimeError as exc:
            log.error(_i18n_t("qq_adapter_dadc931e26", "调度命令失败: {0}", (exc)))
            return False
        return True

    async def _announce_command(self, context: ChatContext, raw: str) -> None:
        """Send a command's pending notice, if it declares one.

        Best-effort: a lookup or send failure must not prevent the command
        itself from running, so both are swallowed and just logged.
        """
        try:
            notice = self.sessions.command_notice(
                context.key, raw, role=getattr(context, "role", ROLE_ADMIN))
        except Exception as exc:
            log.warning(_i18n_t("qq_adapter_869a088847", "获取命令提示失败: {0}", (exc)))
            return
        if not notice:
            return
        try:
            # Plain single message: no quoting, no smart segmentation - a short
            # "please wait" line must not get split into several bubbles.
            await self._send_reply(context, notice, quote=False, segment=False)
        except Exception as exc:
            log.warning(_i18n_t("qq_adapter_9ccf0a2692", "发送命令提示失败: {0}", (exc)))

    def _execute_command_sync(self, context: ChatContext, raw: str):
        """Run a command on the executor thread with the QQ turn context set.

        Commands run outside a normal agent turn, so ``_CURRENT_CHAT`` (used by
        media-producing plugins such as ``screenshot``) and the interaction
        platform would otherwise be unset. ``run_in_executor`` does not carry
        contextvars across threads, so they are installed here.

        Returns the ``(status, output)`` pair from
        :meth:`QQSessionManager.run_command`; the status lets the caller tell
        a typo apart from a command that is merely disabled by the profile.
        """
        token = _CURRENT_CHAT.set(context)
        try:
            session = self.sessions.get_session(context.key)
            session._refresh_profile()
            refresh_mode = getattr(session, "_refresh_mode", None)
            if callable(refresh_mode):
                refresh_mode()
            with bind_profile(session.profile), \
                    bind_mode(getattr(session, "active_mode", None)), \
                    bind_session(session), \
                    bind_role(getattr(context, "role", ROLE_ADMIN)), \
                    interaction.turn_context(platform="qq"):
                return self.sessions.run_command(
                    context.key, raw,
                    role=getattr(context, "role", ROLE_ADMIN))
        finally:
            _CURRENT_CHAT.reset(token)

    async def _run_command(self, context: ChatContext, raw: str) -> None:
        loop = asyncio.get_running_loop()
        failed = False
        status = COMMAND_OK
        output: Optional[str] = None
        # Announce slow commands (image generation) up front: waiting 1-3 minutes
        # in silence looks like a dead bot. Sent *before* the executor call so it
        # lands while the work is still running.
        await self._announce_command(context, raw)
        try:
            status, output = await loop.run_in_executor(
                None, self._execute_command_sync, context, raw
            )
        except Exception as exc:
            failed = True
            status = COMMAND_OK
            output = tr("qq_command_failed", "命令执行失败: {error}", error=_error_brief(exc))

        # Only the *name* identifies the command - never echo the argument
        # payload back. An argument list can be huge (image prompts) and
        # displaying it as if it were part of the command is misleading.
        parsed = parse_command(raw)
        name = parsed.name if parsed is not None else raw.lstrip("/")

        if failed:
            result = str(output)
        else:
            result = format_command_reply(name, status, output)
        # ``/clear`` is not part of the conversation: its echo and its
        # confirmation must not land in the panel transcript, otherwise the
        # chat the user just cleared instantly shows two fresh entries again.
        # Only a *successful* clear has that property - a denied one is an
        # ordinary reply.
        cleared = (name == "clear" and not failed and status == COMMAND_OK)

        if self._cmd_cfg.get("log_decisions", True) and not cleared:
            decisions.record({
                "key": context.key,
                "kind": context.message_type,
                "target_id": str(context.group_id if context.message_type == "group"
                                 else context.user_id),
                "name": str(context.user_id),
                "action": "reply",
                "reason": _i18n_t("qq_adapter_37f7e0c332", "命令 /{0}", (name)),
                "score": None,
                "threshold": None,
                "detail": result[:500],
                "source": "command",
                # Keep the panel preview short: the raw line can be a multi-KB
                # image prompt and the full text is already in the chatlog.
                "preview": f"{context.user_id}: {raw[:120]}",
            })

        await self._send_reply(context, result, quote=False, segment=False,
                               record=not cleared)

    # --------------------------------------------------------------- helpers

    def _build_inbound(self, payload: Dict[str, Any], is_self: bool) -> Optional[InboundMessage]:
        message_type = payload.get("message_type")
        if message_type not in ("group", "private"):
            return None
        self_id = str(payload.get("self_id", ""))
        user_id = str(payload.get("user_id", ""))
        if not user_id:
            return None

        group_id = payload.get("group_id")
        if group_id is not None:
            group_id = str(group_id)

        # Self-sent private messages in LLOneBot carry the real peer here while
        # ``user_id`` remains the bot account.
        target_id = payload.get("target_id")
        if target_id is not None:
            target_id = str(target_id)

        # LLOneBot includes group_name on every message event; older caches
        # (get_group_list) can be stale, so prefer the event value when present.
        event_group_name = str(payload.get("group_name") or "").strip()
        if group_id and event_group_name:
            with self._lock:
                self._group_names[group_id] = event_group_name

        sender = payload.get("sender") or {}
        sender_name = str(sender.get("nickname") or "")
        sender_card = str(sender.get("card") or "")

        # Remember the speaker's display name so @ mentions of people who have
        # spoken before resolve without an extra OneBot call.
        if self._mention_name_style == "nickname":
            seed_name = sender_name or sender_card
        else:
            seed_name = sender_card or sender_name
        if user_id and seed_name:
            with self._lock:
                self._member_names[user_id] = seed_name

        # @ rendering is chat-scoped: the chat's configuration profile may give
        # the bot its own display name (the wake words stay manually configured).
        chat = chat_key(
            message_type,
            group_id if message_type == "group" else (target_id or user_id),
        )
        at_resolver = None
        if self._mention_enabled:
            at_resolver = lambda qq, _key=chat: self._at_label(qq, key=_key)
        parsed = parse_message(
            payload.get("message"), self_id=self_id,
            at_resolver=at_resolver,
        )
        ts = payload.get("time")
        try:
            timestamp = float(ts) if ts is not None else time.time()
        except (TypeError, ValueError):
            timestamp = time.time()

        msg = InboundMessage(
            post_type=payload.get("post_type", "message"),
            message_type=str(message_type),
            user_id=user_id,
            self_id=self_id,
            message_id=str(payload.get("message_id", "")),
            timestamp=timestamp,
            parsed=parsed,
            sender_name=sender_name,
            sender_card=sender_card,
            group_id=group_id,
            group_name=self._group_names.get(group_id, "") if group_id else "",
            target_id=target_id,
            raw=payload.get("message") if isinstance(payload.get("message"), list) else None,
        )
        if is_self:
            msg.self_id = self_id
        return msg

    # ----------------------------------------------------------- @ 提及渲染

    def _profile_bot_name(self, key: Optional[str] = None) -> str:
        """Only the chat profile's ``bot_name`` override (empty when unset)."""
        if not key:
            return ""
        try:
            profile = self.sessions.profile_for(key)
        except Exception:
            profile = None
        return str(getattr(profile, "bot_name", "") or "").strip()

    def _bot_display_name(self, key: Optional[str] = None) -> str:
        """The bot's own display name for a chat.

        A configuration profile may set ``bot_name`` to give the bot a
        different name in its own conversations; otherwise the platform-wide
        ``bot.nickname`` is used. This only affects how the bot is rendered in
        @ mentions / injected context - wake words remain independent.
        """
        return self._profile_bot_name(key) or str(
            self._bot_cfg.get("nickname") or "").strip()

    def _mention_name(self, qq: str, key: Optional[str] = None) -> str:
        """Cached display name for a QQ id (the bot itself uses its profile name)."""
        uid = str(qq or "")
        if not uid:
            return ""
        if uid in self._self_ids:
            nick = self._bot_display_name(key)
            if nick:
                return nick
        with self._lock:
            name = self._member_names.get(uid)
        return str(name or "")

    def _at_label(self, qq: str, key: Optional[str] = None) -> Optional[str]:
        """Render an @ mention as ``@名称/人格ID(号码)``.

        Returns ``None`` when nothing is known, so the caller keeps the plain
        ``@QQ号`` form. Called synchronously while a message is flattened.
        """
        uid = str(qq or "").strip()
        if not uid:
            return None
        if uid == "all":
            return tr("qq_at_all", "@全体成员")
        name = self._mention_name(uid, key=key)
        persona = self._member_personas.get(uid, "")
        if name and persona:
            return f"@{name}/{persona}({uid})"
        if name:
            return f"@{name}({uid})"
        if persona:
            return f"@{persona}({uid})"
        return None

    async def _resolve_mentions(self, msg: InboundMessage) -> None:
        """Fill missing @-target names via get_group_member_info (best effort)."""
        if not (self._mention_enabled and self._mention_fetch_names):
            return
        if msg.message_type != "group" or not msg.group_id:
            return
        missing: List[str] = []
        for qq in msg.parsed.at_ids:
            if qq == "all" or qq in self._self_ids:
                continue
            if self._mention_name(qq, key=msg.key):
                continue
            if qq not in missing:
                missing.append(qq)
        for qq in missing:
            name = await self._fetch_member_name(msg.group_id, qq)
            if name:
                with self._lock:
                    self._member_names[qq] = name

    async def _fetch_member_name(self, group_id: str, qq: str) -> str:
        """Query one group member's card / nickname, honouring name_style."""
        try:
            resp = await self._onebot.call_action_async(
                "get_group_member_info",
                {"group_id": _as_id(group_id), "user_id": _as_id(qq)},
            )
        except Exception:
            return ""
        data = resp.get("data") if isinstance(resp, dict) else None
        if not isinstance(data, dict):
            return ""
        if self._mention_name_style == "nickname":
            return str(data.get("nickname") or data.get("card") or "").strip()
        return str(data.get("card") or data.get("nickname") or "").strip()

    def _refresh_mention_text(self, msg: InboundMessage) -> None:
        """Re-flatten a message so @ mentions use the freshly resolved names."""
        if not self._mention_enabled or not msg.parsed.at_ids:
            return
        try:
            msg.parsed = parse_message(
                msg.parsed.segments, self_id=msg.self_id,
                at_resolver=lambda qq: self._at_label(qq, key=msg.key),
            )
        except Exception:
            pass

    def mention_names(self) -> Dict[str, str]:
        """Snapshot of the QQ id -> display name cache (for the panel UI)."""
        with self._lock:
            return dict(self._member_names)

    def _is_duplicate(self, message_id: str) -> bool:
        if not message_id:
            return False
        now = time.time()
        with self._lock:
            if message_id in self._seen and now - self._seen[message_id] < 300:
                return True
            self._seen[message_id] = now
            if len(self._seen) > 5000:
                cutoff = now - 300
                self._seen = {k: v for k, v in self._seen.items() if v >= cutoff}
        return False

    def _remember_progress(self, response: Any) -> None:
        """Track the id of a progress notice we sent, so its echoed
        ``message_sent`` event can be excluded from chat history."""
        try:
            message_id = (response or {}).get("data", {}).get("message_id")
        except AttributeError:
            message_id = None
        if message_id is None:
            return
        with self._lock:
            self._progress_ids.add(str(message_id))
            if len(self._progress_ids) > 500:
                self._progress_ids = set(list(self._progress_ids)[-250:])

    def _is_progress_message(self, message_id: str) -> bool:
        with self._lock:
            if message_id in self._progress_ids:
                self._progress_ids.discard(message_id)
                return True
        return False

    def _gate_for(self, key: str) -> ChatGateState:
        with self._lock:
            gate = self._gate_states.get(key)
            if gate is None:
                gate = ChatGateState()
                self._gate_states[key] = gate
            return gate

    def _inbound_lock(self, key: str) -> asyncio.Lock:
        """Serialise inbound recording for one chat (arrival order)."""
        with self._lock:
            lock = self._inbound_locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._inbound_locks[key] = lock
            return lock

    def _turn_lock(self, key: str) -> asyncio.Lock:
        """Serialise agent turns for one chat (reply order)."""
        with self._lock:
            lock = self._turn_locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._turn_locks[key] = lock
            return lock

    def _record_recent(self, key: str, entry: RecentEntry) -> None:
        size = int(self._trigger.get("history_context_size", 20) or 20)
        with self._lock:
            buf = self._recent.get(key)
            if buf is None:
                buf = deque(maxlen=max(size * 2, 40))
                self._recent[key] = buf
            buf.append(entry)

    def last_message_at(self, key: str) -> float:
        """Epoch of the newest message seen in a chat (``0`` when unknown).

        Companion mode uses it to stay quiet while a conversation is still
        going on: firing a proactive message one minute after a normal exchange
        is what makes it feel like the bot forgot the chat.
        """
        with self._lock:
            entries = self._recent.get(str(key or ""))
            if not entries:
                return 0.0
            for entry in reversed(entries):
                try:
                    stamp = float(getattr(entry, "timestamp", 0) or 0)
                except (TypeError, ValueError):
                    stamp = 0.0
                if stamp > 0:
                    return stamp
        return 0.0

    def _allowed(self, msg: InboundMessage) -> bool:
        access = self._access
        if msg.message_type == "private":
            if not access.get("private_enabled", True):
                return False
            if not self._match_id(msg.user_id, access.get("user_whitelist"), access.get("user_blacklist")):
                return False
        else:
            if not access.get("group_enabled", True):
                return False
            if not self._match_id(msg.group_id or "", access.get("group_whitelist"), access.get("group_blacklist")):
                return False
            if not self._match_id(msg.user_id, access.get("user_whitelist"), access.get("user_blacklist")):
                return False
        return True

    @staticmethod
    def _match_id(value: str, whitelist: Any, blacklist: Any) -> bool:
        wl = as_list(whitelist)
        bl = as_list(blacklist)
        if value in bl:
            return False
        if wl and value not in wl:
            return False
        return True

    # --------------------------------------------------------------- debounce

    def _maybe_preempt_turn(self, key: str) -> bool:
        """Cut a running turn short when a new message needs an answer.

        The agent turn is asked to stop at its next *safe* boundary: the model
        stream is aborted and no further round starts, but the tool call that is
        already executing is allowed to finish (unlike ``/stop``, which kills
        its process group). The waiting batch is then answered right away.

        Only messages that clearly need a reply preempt: an @-mention, a wake
        word, a private chat, or a group message the local reply-necessity
        score rates high enough. Ordinary group chatter keeps waiting for the
        running turn to finish - the planner may well decide to skip it, and
        cutting the bot's own answer for a message it will ignore would be
        pointless.
        """
        with self._lock:
            if not self._turn_active.get(key):
                return False
            pending = list(self._pending.get(key) or ())
        if not pending:
            return False
        try:
            should, reason, _meta = self._decide_reply(pending)
        except Exception:  # a scoring quirk must never break inbound handling
            log.debug(_i18n_t("qq_adapter_add8054513", "抢占判断失败 %s"), key, exc_info=True)
            return False
        if not should:
            return False
        interrupt = getattr(self.sessions, "interrupt_turn", None)
        if not callable(interrupt):
            return False
        try:
            count = int(interrupt(key) or 0)
        except Exception:
            log.exception(_i18n_t("qq_adapter_d530adfafa", "打断运行中的回合失败 %s"), key)
            return False
        if count:
            self._dbg(_i18n_t("qq_adapter_693b90242e", "新消息需要回复（%s），打断运行中的回合: %s"), reason, key)
        return bool(count)

    def _schedule_debounce(self, key: str) -> None:
        # News arrived: the conversation moved on, so a planner ``wait`` from
        # the previous batch must not fire later and answer those old messages
        # after this burst has already been judged.
        self._cancel_wait(key, _i18n_t("qq_adapter_6418732368", "新消息"))
        self._gen[key] = self._gen.get(key, 0) + 1
        gen = self._gen[key]
        old = self._tasks.get(key)
        if old is not None and not old.done():
            old.cancel()
        # A message that needs an answer must not queue behind a long running
        # turn; a merely chatty one must not truncate the bot's own answer.
        self._maybe_preempt_turn(key)
        delay = float(self._trigger.get("debounce_seconds", 1.5) or 0)
        self._tasks[key] = asyncio.ensure_future(self._debounce(key, gen, delay))
        self._dbg(_i18n_t("qq_adapter_eac4dcaf16", "防抖排程 %s gen=%d delay=%.2fs pending=%d"),
                  key, gen, delay, len(self._pending.get(key, [])))

    async def _debounce(self, key: str, gen: int, delay: float) -> None:
        # Wait out the quiet window first. A message arriving meanwhile cancels
        # this task and re-arms it, so the batch is judged on the last burst
        # instead of firing a second reply the instant the previous one starts.
        try:
            if delay > 0:
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        if self._gen.get(key) != gen:
            return
        # A turn may still be running: the new message preempted it (see
        # ``_maybe_preempt_turn``), so it ends at its next safe boundary - right
        # after the tool call in flight. Poll for that instead of waiting out
        # another full window, so the answer follows the cut immediately.
        waiting_logged = False
        while self._turn_active.get(key):
            if not waiting_logged:
                self._dbg(_i18n_t("qq_adapter_dcf8f368be", "防抖等待中 %s：上一轮仍在运行，等它安全停下"), key)
                waiting_logged = True
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                return
            if self._gen.get(key) != gen:
                return
        # Past this point the task is committed to running a whole turn, not
        # just waiting out the debounce window. Detach it from ``_tasks`` so a
        # message arriving mid-turn can no longer cancel it: cancelling here
        # would abort ``_process_pending`` at whatever it is awaiting (the
        # agent future or the reply send), yet the executor thread would still
        # finish the turn and persist the answer to the session history — the
        # thinking notices stay in the chat while the final reply is silently
        # swallowed. ``_schedule_debounce`` only needs ``_tasks`` to cancel a
        # task that is still sleeping, so popping it here is enough.
        self._tasks.pop(key, None)
        try:
            await self._process_pending(key)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            log.error(_i18n_t("qq_adapter_48703a5da2", "处理消息失败 {0}: {1}", (key), (exc)))

    # ------------------------------------------------------------ planner wait

    def _cancel_wait_locked(self, key: str) -> None:
        """Cancel a chat's pending planner wait. Caller may hold ``_lock``."""
        task = self._wait_tasks.pop(key, None)
        if task is None or task.done():
            return
        try:
            # ``call_soon_threadsafe`` keeps this safe when /stop or /clear is
            # issued from a non-event-loop thread (WebUI, tests).
            loop = task.get_loop()
            loop.call_soon_threadsafe(task.cancel)
        except Exception:  # pragma: no cover - best effort
            try:
                task.cancel()
            except Exception:
                pass

    def _cancel_wait(self, key: str, reason: str = "") -> None:
        with self._lock:
            self._cancel_wait_locked(key)
            self._turn_notes.pop(key, None)
        if reason:
            self._dbg(_i18n_t("qq_adapter_bbe8c0e0bc", "取消等待 %s（%s）"), key, reason)

    def _should_reply(self, pending: List[InboundMessage]) -> tuple[bool, str]:
        should, reason, meta = self._decide_reply(pending)
        self._record_decision(pending, should, reason, meta)
        return should, reason

    def _record_decision(self, pending: List[InboundMessage], should: bool,
                         reason: str, meta: Dict[str, Any]) -> None:
        first = pending[-1]
        target = first.group_id if first.message_type == "group" else first.user_id
        decisions.record({
            "key": first.key,
            "kind": first.message_type,
            "target_id": str(target),
            "name": first.group_name or first.display_name or str(target),
            "action": "reply" if should else "skip",
            "reason": reason,
            "score": meta.get("score"),
            "threshold": meta.get("threshold"),
            "detail": meta.get("detail", ""),
            "source": meta.get("source", "score"),
            "preview": self._pending_preview(pending),
        })
        log.info(_i18n_t("qq_adapter_f403b521c9", "决策[%s] %s: %s | %s"), meta.get("source", "score"),
                 _i18n_t("qq_adapter_ffc7850925", "回复") if should else _i18n_t("qq_adapter_31a98593f1", "跳过"), reason, first.key)

    def _decide_reply(self, pending: List[InboundMessage],
                      trigger: Optional[Dict[str, Any]] = None,
                      wake_words: Optional[List[str]] = None) -> tuple[bool, str, Dict[str, Any]]:
        trigger = trigger if trigger is not None else self._trigger
        wake_words = wake_words if wake_words is not None else self._wake_words
        first = pending[-1]
        is_group = first.message_type == "group"
        cfg = trigger.get("reply_necessity", {})
        threshold = int(cfg.get("threshold", 80) or 80)
        frequency = float(cfg.get("default_frequency", 1.0) or 1.0)

        has_at = any(m.parsed.is_at(self_id) for m in pending for self_id in self._self_ids)
        texts = [m.parsed.text for m in pending if m.parsed.text]
        has_mention = any(w and (w in t.lower()) for w in wake_words for t in texts)

        base = {"score": None, "threshold": threshold, "detail": ""}

        # Explicit wake signals always win.
        if has_at or has_mention:
            return True, tr("qq_reason_wake", "唤醒(@/关键词)"), base
        if not is_group and trigger.get("respond_to_private", True):
            return True, tr("qq_reason_private", "私聊"), base
        if is_group and trigger.get("require_trigger_in_group", False):
            return False, tr("qq_reason_group_not_woken", "群聊未唤醒"), base

        if not cfg.get("enabled", True):
            return bool(is_group is False), tr("qq_reason_scoring_disabled",
                                               "评分关闭"), base

        gate = self._gate_for(first.key)
        self_replies, window_messages = gate.snapshot_counts()
        score = score_reply_necessity(ReplyNecessityInput(
            texts=texts,
            pending_count=len(pending),
            trigger_threshold=threshold,
            has_at=has_at,
            has_mention=has_mention,
            is_group_chat=is_group,
            recent_self_replies=self_replies,
            recent_window_messages=window_messages,
            effective_frequency=frequency,
            idle_seconds=gate.idle_seconds(),
            idle_reached_average=gate.idle_reached_average(),
        ))
        meta = {"score": score.score, "threshold": threshold, "detail": score.detail}
        return score.score >= threshold, score.detail, meta

    async def _process_pending(self, key: str) -> None:
        # One turn at a time per chat: the whole pipeline (image prep, planner,
        # agent run, final send) is serialised. Without this, a message that
        # arrives mid-turn starts its own turn in parallel and, if its processing
        # is shorter, gets its reply out first - reversing the visible order.
        #
        # Messages are drained only once the lock is held, so anything that
        # arrived while the previous turn was still running joins the next turn
        # (in arrival order) instead of being shadowed as stray "recent history".
        # Such a message does not have to wait for that turn to finish on its
        # own: ``_maybe_preempt_turn`` already asked the agent to stop at its
        # next safe boundary (after the tool in flight), and ``_debounce``
        # continues as soon as it does.
        async with self._turn_lock(key):
            pending = self._pending.pop(key, [])
            if not pending:
                return
            self._turn_active[key] = True
            self._dbg(_i18n_t("qq_adapter_505be76b45", "开始一轮 %s：%d 条待处理消息"), key, len(pending))
            try:
                await self._process_pending_locked(key, pending)
            finally:
                self._turn_active.pop(key, None)
                self._dbg(_i18n_t("qq_adapter_3e64751f8a", "结束一轮 %s"), key)

    async def _process_pending_locked(self, key: str, pending: List[InboundMessage]) -> None:
        first = pending[-1]
        # ``/mute`` can be issued while a batch was already dequeued (or while
        # the planner is thinking); never spend a vision/planner/agent call on a
        # chat that has just been asked to keep quiet.
        if self.is_silent(key):
            for message in pending:
                self._record_silent(message)
            self._reset_wait_streak(key)
            self._dbg(_i18n_t("qq_adapter_b7732a5aaa", "静默中，丢弃本轮待处理消息 %s（%d 条）"), key, len(pending))
            return
        if first.message_type == "group" and not first.group_name and first.group_id:
            first.group_name = await self._ensure_group_name(first.group_id)

        native_images, image_hint = await self._prepare_images(key, pending)
        await self._prepare_voices(key, pending)

        decision = await self._decide(key, pending)
        # Plugins get the final word on this batch (e.g. silent_treatment asks
        # for silence when the sender is being cold-shouldered).
        decision = self._apply_reply_hooks(key, pending, decision)

        # ``action: "wait"``: hold the batch instead of speaking. The timer
        # re-asks the planner (or honours reply_after_wait) when it fires; a
        # new inbound message cancels it in ``_schedule_debounce``. Probability
        # is not rolled here because nothing is being said yet.
        if decision is not None and getattr(decision, "action", "") == "wait":
            if self.is_silent(key):
                for message in pending:
                    self._record_silent(message)
                self._reset_wait_streak(key)
                self._dbg(_i18n_t("qq_adapter_95d1eb9b60", "静默在等待决策期间开启，丢弃本轮: %s"), key)
                return
            if self._schedule_wait(key, pending, decision):
                return
            # Wait disabled / over budget: fall through as an ordinary skip.
            log.info(_i18n_t("qq_adapter_531e1d7d09", "planner 要求等待但无法排程，按跳过处理: %s"), key)
            self._reset_wait_streak(key)
            return

        # The reply-probability dice is rolled once, on the final decision,
        # whatever produced it - this is what makes ``/probability`` apply to
        # the planner, the scoring rules and plugin-provided decisions alike.
        decision = self._apply_reply_probability(key, pending, decision)
        # Silent mode may have been switched on while the planner was running.
        if self.is_silent(key):
            for message in pending:
                self._record_silent(message)
            self._reset_wait_streak(key)
            self._dbg(_i18n_t("qq_adapter_d33a7d5570", "静默在决策期间开启，丢弃本轮回复: %s"), key)
            return
        if decision is None or not decision.reply:
            self._reset_wait_streak(key)
            reason = decision.reason if decision else tr("qq_skip_no_decision", "无决策")
            log.info(_i18n_t("qq_adapter_a155098605", "跳过回复 %s: %s"), key, reason)
            return

        await self._deliver_reply(key, pending, decision,
                                  native_images, image_hint)

    async def _deliver_reply(self, key: str, pending: List[InboundMessage],
                             decision: ReplyDecision,
                             native_images: Optional[List[str]] = None,
                             image_hint: str = "",
                             proactive: bool = False) -> None:
        """Run the main model for ``pending`` and send its answer.

        Split out of :meth:`_process_pending_locked` so the post-wait path can
        reuse the whole turn (absorb late messages, build context, send).
        """
        # Speaking ends the consecutive-wait streak for this chat: the next
        # unfinished sentence gets a fresh budget.
        self._reset_wait_streak(key)
        # Image prep and the planner call are slow, so more messages often land
        # in ``_pending`` while we were busy deciding. Absorb them into *this*
        # turn: otherwise the model already sees them in the recent history and
        # answers them, and the queued turn then answers the very same messages
        # again (the "replied once, planner replied again" double reply).
        extra = self._pending.pop(key, None)
        if extra:
            pending = pending + extra
            native_images, image_hint = await self._prepare_images(key, pending)
            await self._prepare_voices(key, pending)
            # New messages mean this is no longer a purely proactive opening.
            proactive = False
            self._dbg(_i18n_t("qq_adapter_0b0e3351fb", "吸收规划期间到达的 %d 条消息（本轮共 %d 条）"),
                      len(extra), len(pending))
        first = pending[-1]

        context = ChatContext(
            adapter=self,
            key=key,
            message_type=first.message_type,
            user_id=first.user_id,
            group_id=first.group_id,
            last_message_id=first.message_id,
        )

        message = self._build_turn_input(pending, guidance=decision.direction,
                                         image_hint=image_hint,
                                         proactive=proactive)
        self._dbg(_i18n_t("qq_adapter_f275eb727c", "主模型输入（%d 字符）:\n%s"), len(message), message)

        loop = asyncio.get_running_loop()
        try:
            future = loop.run_in_executor(
                None, self._run_agent_turn, context, key, message, native_images
            )
            final_answer = await future
        except Exception as exc:
            log.exception(_i18n_t("qq_adapter_dd14a74407", "agent 执行失败: %s"), exc)
            await self._handle_turn_failure(
                context, tr("qq_reason_execution_error", "执行异常"), str(exc),
                error_type=_error_kind(exc))
            return

        # ``/stop`` ended this turn: send nothing at all. Falling through with
        # the partial (often empty) answer would either show half a sentence or
        # report a bogus "empty reply" failure right after the user stopped it.
        turn_stopped = getattr(self.sessions, "turn_stopped", None)
        if callable(turn_stopped) and turn_stopped(key):
            self._dbg(_i18n_t("qq_adapter_dcbc4c6c35", "会话已被 /stop 中止，丢弃本轮回复: %s"), key)
            return

        # A newer message preempted this turn: the tool that was running has
        # finished, so whatever the model already wrote is a legitimate (if
        # cut) answer and is still sent. Only an *empty* preempted turn is
        # dropped quietly - reporting it as "the model returned nothing" would
        # blame the user's own interruption on the model.
        turn_interrupted = getattr(self.sessions, "turn_interrupted", None)
        preempted = bool(callable(turn_interrupted) and turn_interrupted(key))
        if preempted:
            self._dbg(_i18n_t("qq_adapter_d3319f6d16", "回合被新消息抢占，发送已生成的部分: %s"), key)

        self._dbg(_i18n_t("qq_adapter_855b682a32", "主模型最终回复:\n%s"), final_answer)
        if not final_answer or not final_answer.strip():
            if preempted:
                return
            await self._handle_turn_failure(
                context, tr("qq_reason_empty_reply", "空回复"), _i18n_t("qq_adapter_bd982bf5ea", "模型未返回正文"))
            return
        if final_answer.strip() == NO_REPLY_SENTINEL:
            self._dbg(_i18n_t("qq_adapter_176abc7851", "主模型选择 [NO_REPLY]，不发送"))
            return
        # Last-mile companion gate: sleep may have begun while the model was
        # generating. Drop the completed answer rather than waking the chat.
        if self._hook_manager is not None and self._hook_manager.has("qq:before_send"):
            try:
                if any(result is False for result in self._hook_manager.emit(
                        "qq:before_send", key=key, pending=pending, answer=final_answer)):
                    return
            except Exception:
                log.exception("qq:before_send hook failed for %s", key)
        await self._send_reply(
            context, final_answer,
            at_user_id=decision.at_user_id,
            quote_id=decision.quote_message_id,
        )
        # The text is out (all bubbles): tell whoever is waiting to append
        # something of its own now, so a voice never lands between two bubbles.
        self._notify_reply_sent(key, final_answer, context)

    # ---------------------------------------------------- planner wait (timer)

    def _wait_streak(self, key: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        """Current consecutive-wait streak for ``key`` (stale ones forgotten)."""
        streaks = getattr(self, "_wait_streaks", None)
        if streaks is None:
            streaks = {}
            self._wait_streaks = streaks
        return wait_state_at(streaks.get(key), cfg, time.monotonic())

    def _reset_wait_streak(self, key: str) -> None:
        """End a chat's consecutive-wait streak (terminal verdict or reset)."""
        with self._lock:
            streaks = getattr(self, "_wait_streaks", None)
            if isinstance(streaks, dict) and streaks.pop(key, None) is not None:
                self._dbg(_i18n_t("qq_adapter_195b4052de", "重置连续等待计数 %s"), key)

    def _schedule_wait(self, key: str, pending: List[InboundMessage],
                       decision: ReplyDecision, round_no: Optional[int] = None) -> bool:
        """Start the timer for a planner ``wait`` verdict.

        The round number is derived from the chat's wait streak, so a wait
        that a new message cancelled still counts towards the next one
        ("wait -> new message -> wait" is a continuation, not a fresh start).
        Returns ``False`` when the wait cannot be honoured (disabled, no
        running loop, ``max_rounds`` / ``max_total_seconds`` exceeded); the
        caller then treats the verdict as a normal skip.
        """
        cfg = self._effective_wait_config(key)
        if not cfg.get("enabled") or not pending:
            return False
        streak = self._wait_streak(key, cfg)
        round_no = max(int(round_no or 0), int(streak["rounds"]) + 1)
        max_rounds = int(cfg.get("max_rounds", 3) or 0)
        if max_rounds and round_no > max_rounds:
            log.info(_i18n_t("qq_adapter_dfe948ead5", "planner 连续等待轮次超限（%d > %d），按跳过处理: %s"),
                     round_no, max_rounds, key)
            return False
        seconds = coerce_wait_seconds(getattr(decision, "wait_seconds", 0), cfg)
        if seconds <= 0:
            return False
        max_total = float(cfg.get("max_total_seconds") or 0.0)
        if max_total:
            remaining = max_total - float(streak["seconds"])
            if remaining < float(cfg.get("min_seconds") or 0.0):
                log.info(_i18n_t("qq_adapter_ae07cd3b30", "planner 连续等待累计时长超限（已 %s，上限 %s），按跳过处理: %s"),
                         format_wait_seconds(streak["seconds"]),
                         format_wait_seconds(max_total), key)
                return False
            if seconds > remaining:
                log.info(_i18n_t("qq_adapter_426396c720", "planner 等待 %s 超过剩余预算，缩短为 %s: %s"),
                         format_wait_seconds(seconds),
                         format_wait_seconds(remaining), key)
                seconds = float(remaining)
        if seconds <= 0:  # budget exhausted exactly (min_seconds may be 0)
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            log.debug(_i18n_t("qq_adapter_c15234d0e9", "没有运行中的事件循环，无法排程等待: %s"), key)
            return False

        with self._lock:
            old = self._wait_tasks.pop(key, None)
        if old is not None and not old.done():
            try:
                old.cancel()
            except Exception:
                pass

        # Remember the per-chat generation: a message arriving while the timer
        # sleeps bumps it, so the wake-up can abort even if it lost the race
        # and the new burst has already been judged.
        wait_gen = self._gen.get(key, 0)
        task = loop.create_task(
            self._run_wait(key, seconds, list(pending), decision, round_no,
                           wait_gen))
        with self._lock:
            self._wait_tasks[key] = task
            self._wait_streaks[key] = {
                "rounds": round_no,
                "seconds": float(streak["seconds"]) + float(seconds),
                "updated": time.monotonic(),
            }
        log.info(_i18n_t("qq_adapter_5c0b86875d", "决策[llm-wait] 等待 %s 后再判断: %s（第 %d 轮）"),
                 format_wait_seconds(seconds), key, round_no)
        self._dbg(_i18n_t("qq_adapter_322d3e22ef", "planner 等待排程 %s: %.1fs round=%d pending=%d"),
                  key, seconds, round_no, len(pending))
        return True

    async def _run_wait(self, key: str, seconds: float,
                        pending: List[InboundMessage], decision: ReplyDecision,
                        round_no: int, wait_gen: int = 0) -> None:
        """Sleep out a wait, then re-judge (or honour ``reply_after_wait``)."""
        task = asyncio.current_task()
        try:
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            return
        if self._wait_tasks.get(key) is not task:
            return
        with self._lock:
            self._wait_tasks.pop(key, None)
            # A new message (or /clear, /stop) bumped the generation while we
            # slept; it has already been (or is about to be) judged by the
            # normal pipeline, so do not answer the old batch again.
            if self._gen.get(key, 0) != wait_gen:
                self._dbg(_i18n_t("qq_adapter_f35b51239f", "等待期间上下文已变化，放弃本轮等待: %s"), key)
                return
        try:
            async with self._turn_lock(key):
                # Re-check under the turn lock: /clear or a new message may
                # have landed between the wake-up and acquiring the lock.
                with self._lock:
                    if self._gen.get(key, 0) != wait_gen:
                        self._dbg(_i18n_t("qq_adapter_f35b51239f", "等待期间上下文已变化，放弃本轮等待: %s"), key)
                        return
                if self.is_silent(key):
                    for message in pending:
                        self._record_silent(message)
                    self._dbg(_i18n_t("qq_adapter_1edc8f9b89", "等待结束时已静默，不再发言: %s"), key)
                    return
                absorbed = False
                with self._lock:
                    extra = self._pending.pop(key, None)
                if extra:
                    pending = pending + extra
                    absorbed = True
                    # Invalidate the debounce task that would otherwise judge
                    # these messages a second time.
                    self._gen[key] = self._gen.get(key, 0) + 1
                    stale = self._tasks.pop(key, None)
                    if stale is not None and not stale.done():
                        try:
                            stale.cancel()
                        except Exception:
                            pass
                    self._dbg(_i18n_t("qq_adapter_6e50095cee", "等待结束吸收 %d 条新消息"), len(extra))
                self._turn_active[key] = True
                try:
                    await self._resume_after_wait(
                        key, pending, decision, round_no, absorbed=absorbed)
                finally:
                    self._turn_active.pop(key, None)
                    self._dbg(_i18n_t("qq_adapter_046eaae39a", "等待结束 %s"), key)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - never kill the loop
            log.exception(_i18n_t("qq_adapter_6ee100d6af", "等待结束后处理失败 %s: %s"), key, exc)

    async def _resume_after_wait(self, key: str, pending: List[InboundMessage],
                                 prior: ReplyDecision, round_no: int,
                                 absorbed: bool = False) -> None:
        """Decide what to do once the wait timer has fired."""
        if not pending:
            return
        cfg = self._effective_wait_config(key)
        seconds = float(getattr(prior, "wait_seconds", 0.0) or 0.0)
        streak = self._wait_streak(key, cfg)

        # Cheap mode: no second planner call, just honour the intent recorded
        # with the wait verdict.
        if not cfg.get("replan", True):
            self._reset_wait_streak(key)
            if bool(getattr(prior, "reply_after_wait", True)):
                synthetic = ReplyDecision(
                    reply=True, source="llm-wait",
                    reason=tr("qq_reason_wait_done", "等待结束，主动发言"),
                    direction=getattr(prior, "direction", ""), action="reply")
                decision = self._apply_reply_hooks(key, pending, synthetic)
                decision = self._apply_reply_probability(key, pending, decision)
                if decision is None or not decision.reply:
                    return
                native_images, image_hint = await self._prepare_images(key, pending)
                await self._prepare_voices(key, pending)
                self._record_decision(
                    pending, True, synthetic.reason,
                    {"source": "llm-wait", "detail": synthetic.direction})
                await self._deliver_reply(
                    key, pending, decision, native_images, image_hint,
                    proactive=not absorbed)
            else:
                reason = tr("qq_reason_wait_done_skip", "等待结束，保持沉默")
                self._record_decision(
                    pending, False, reason,
                    {"source": "llm-wait", "detail": "reply_after_wait=false"})
            return

        # Default: ask the planner again with a note explaining the wait.
        with self._lock:
            self._turn_notes[key] = followup_note(
                getattr(prior, "direction", ""), seconds, round_no, cfg,
                streak["seconds"])
        try:
            decision = await self._decide(key, pending)
            decision = self._apply_reply_hooks(key, pending, decision)
        finally:
            with self._lock:
                self._turn_notes.pop(key, None)

        if decision is not None and getattr(decision, "action", "") == "wait":
            # The planner wants to wait again; ``_schedule_wait`` enforces
            # ``max_rounds`` / ``max_total_seconds`` and turns an over-limit
            # wait into silence.
            if not self._schedule_wait(key, pending, decision, round_no + 1):
                self._reset_wait_streak(key)
            return
        if decision is None or not decision.reply:
            self._reset_wait_streak(key)
            return

        decision = self._apply_reply_probability(key, pending, decision)
        if decision is None or not decision.reply:
            self._reset_wait_streak(key)
            return
        # Silent mode may have been switched on while the planner was running.
        if self.is_silent(key):
            for message in pending:
                self._record_silent(message)
            self._dbg(_i18n_t("qq_adapter_e91833b9a4", "静默在等待结束决策期间开启，丢弃回复: %s"), key)
            return

        native_images, image_hint = await self._prepare_images(key, pending)
        await self._prepare_voices(key, pending)
        await self._deliver_reply(
            key, pending, decision, native_images, image_hint,
            proactive=not absorbed)

    async def _handle_turn_failure(self, context: ChatContext, reason: str, detail: str,
                                   error_type: Optional[str] = None) -> None:
        """Surface a failed/empty turn instead of silently dropping it.

        Progress/thinking messages may already have been sent to the chat, so
        returning silently here is what makes the final reply look "swallowed"
        by the thinking. Record the failure and send a short fallback so the
        user is not left hanging.

        ``reason`` is the localised panel label ("执行异常"); ``error_type``
        overrides the text shown after ``错误类型:`` and defaults to it, so an
        exception can surface Python's own class name instead.
        """
        log.warning(_i18n_t("qq_adapter_3e8468e71c", "本轮未产生回复（{0}）: {1}", (reason), (detail)))
        target = context.group_id if context.message_type == "group" else context.user_id
        decisions.record({
            "key": context.key,
            "kind": context.message_type,
            "target_id": str(target),
            "name": str(target),
            "action": "error",
            "reason": reason,
            "score": None,
            "threshold": None,
            "detail": (detail or "")[:500],
            "source": "agent",
            "preview": "",
        })
        fallback = tr("qq_agent_error",
                      "Chiyuki Agent 请求失败\n错误类型: {error_type}\n"
                      "错误信息: {error_message}\n\n请在控制台查看和分享错误详情。",
                      error_type=error_type or reason,
                      error_message=(detail or "").strip() or "-")
        try:
            await self._send_reply(context, fallback, quote=False, segment=False)
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_2dfc42fff2", "发送失败提示失败: {0}", (exc)))

    # ------------------------------------------------- per-profile planner

    def _profile_planner(self, key: str) -> tuple:
        """Return ``(profile, planner_override)`` for a QQ chat key."""
        try:
            profile = self.sessions.profile_for(key)
        except Exception:
            profile = None
        planner = getattr(profile, "planner", None) if profile is not None else None
        return profile, (planner if isinstance(planner, dict) else {})

    def _main_supports_vision(self, key: str) -> bool:
        """Whether this chat's main reply model accepts image input natively."""
        profile, _ = self._profile_planner(key)
        override = getattr(profile, "main_model", None) if profile is not None else None
        if isinstance(override, dict) and "supports_vision" in override:
            return bool(override["supports_vision"])
        return self.main_supports_vision

    def _effective_trigger(self, key: str) -> Dict[str, Any]:
        """Merge the global trigger config with the profile's ``planner.trigger``."""
        _, planner = self._profile_planner(key)
        override = planner.get("trigger")
        if isinstance(override, dict) and override:
            return deep_merge(self._trigger, override)
        return self._trigger

    def _wake_words_for(self, trigger: Dict[str, Any]) -> List[str]:
        if trigger is self._trigger:
            return self._wake_words
        return [str(w).lower() for w in as_list(trigger.get("wake_words"))]

    def _effective_decider(self, key: str) -> Optional[ReplyDecider]:
        """Build/return the decision model for a chat, honouring its profile."""
        profile, planner = self._profile_planner(key)
        profile_persona = (getattr(profile, "persona", None) or {}) if profile is not None else {}
        persona = profile_persona.get("system_prompt") or self._base_persona
        character_id = str(profile_persona.get("character_id") or "").strip() or self._base_character_id
        # The name the bot goes by in *this* chat (profile ``bot_name`` wins
        # over the global nickname) feeds the ``{bot_name}`` placeholder.
        bot_name = self._bot_display_name(key)

        override: Dict[str, Any] = {}
        for name in ("enabled", "history_size", "system_prompt", "allow_at",
                     "tool_catalog", "wait"):
            if name in planner:
                override[name] = planner[name]
        model_override = planner.get("model")
        if isinstance(model_override, dict):
            for name in ("api_key", "base_url", "model", "params", "timeout"):
                if name in model_override:
                    override[name] = model_override[name]
        if (not override and persona == self._base_persona
                and character_id == self._base_character_id
                and bot_name == self._bot_display_name()):
            return self.decider

        merged = deep_merge(self._decision_cfg, override)
        signature = json.dumps([merged, persona, character_id, bot_name],
                               sort_keys=True, ensure_ascii=False)
        cache_key = str(getattr(profile, "id", "") or key)
        cached = self._decider_cache.get(cache_key)
        if cached is not None and cached[0] == signature:
            return cached[1]
        decider = build_decider(merged, self._app_config, persona=persona,
                                character_id=character_id, bot_name=bot_name)
        self._decider_cache[cache_key] = (signature, decider)
        return decider

    def _planner_tool_catalog(self, key: str, decider: Any) -> str:
        """Read-only tool list appended to the planner system prompt.

        Built per decision (not cached) so enabling/disabling a plugin,
        switching the chat's profile/mode or a remote host going offline applies
        to the very next message. Never raises: a missing catalogue only makes
        the planner slightly less informed.
        """
        cfg = getattr(decider, "tool_catalog_cfg", None)
        if not cfg or not cfg.get("enabled"):
            return ""
        registry = self._tool_registry
        if registry is None:
            return ""
        try:
            profile, _ = self._profile_planner(key)
            session = self.sessions.get_session(key)
            if profile is None:
                profile = getattr(session, "profile", None)
            mode = getattr(session, "active_mode", None)
            states = None
            if cfg.get("only_enabled_plugins", True):
                getter = getattr(self.sessions, "plugin_states", None)
                if callable(getter):
                    states = getter()
            catalog = build_tool_catalog(
                registry, profile=profile, mode=mode, cfg=cfg,
                plugin_states=states,
            )
            if catalog.text:
                self._dbg(_i18n_t("qq_adapter_75fb20397d", "planner 工具清单: %d 个工具 / %d 字符"),
                          catalog.count, catalog.chars)
            return catalog.text
        except Exception as exc:  # pragma: no cover - never block a decision
            log.debug(_i18n_t("qq_adapter_958f3601a9", "构建 planner 工具清单失败: %s"), exc)
            return ""

    def _effective_wait_config(self, key: str) -> Dict[str, Any]:
        """Global ``decision.wait`` merged with the profile's ``planner.wait``."""
        base = (self._decision_cfg or {}).get("wait")
        try:
            _, planner = self._profile_planner(key)
        except Exception:
            planner = {}
        override = planner.get("wait") if isinstance(planner, dict) else None
        if isinstance(override, dict) and override:
            if isinstance(base, dict):
                return normalize_wait_config(deep_merge(base, override))
            return normalize_wait_config(override)
        return normalize_wait_config(base)

    async def _decide(self, key: str, pending: List[InboundMessage]) -> Optional[ReplyDecision]:
        """Run the two reply gates: planner (LLM) first, scoring rules second.

        The reply-probability dice is intentionally *not* rolled here. It lives
        in :meth:`_apply_reply_probability` and is called from
        ``_process_pending_locked``, so it also covers decisions made by plugins
        that replace this method wholesale (``anthropomorphic`` does), and both
        gates get exactly one roll.
        """
        trigger = self._effective_trigger(key)
        wake_words = self._wake_words_for(trigger)
        first = pending[-1]
        is_group = first.message_type == "group"
        has_at = any(m.parsed.is_at(self_id) for m in pending
                     for self_id in self._self_ids)
        texts = [m.parsed.text for m in pending if m.parsed.text]
        has_mention = any(w and (w in t.lower()) for w in wake_words for t in texts)

        # Config gates that sit in front of the planner.
        if not is_group and not trigger.get("respond_to_private", True):
            reason = tr("qq_skip_private_disabled", "私聊已关闭")
            self._record_decision(pending, False, reason, {"source": "trigger"})
            return ReplyDecision(reply=False, source="trigger", reason=reason)
        if (is_group and trigger.get("require_trigger_in_group", False)
                and not (has_at or has_mention)):
            reason = tr("qq_reason_group_not_woken", "群聊未唤醒")
            self._record_decision(pending, False, reason, {"source": "trigger"})
            return ReplyDecision(reply=False, source="trigger", reason=reason)

        # The planner (LLM decision model) is the primary gate: every eligible
        # message - including direct @/唤醒词 and private chats - is handed to it
        # first, and it may decide to stay silent. Its config follows the chat's
        # configuration profile when one is set.
        decider = self._effective_decider(key)
        if decider is not None:
            decision = await self._llm_decide(
                key, pending, decider, has_at=has_at, has_mention=has_mention)
            if decision is not None:
                self._record_llm_decision(pending, decision)
                return decision
            self._dbg(_i18n_t("qq_adapter_9d6a61596f", "planner 未返回有效决策，回退规则判断: %s"), key)

        # Deterministic fallback when the planner is disabled or unavailable.
        if has_at or has_mention:
            reason = tr("qq_reason_wake", "唤醒(@/关键词)")
            self._record_decision(pending, True, reason, {"source": "wake"})
            return ReplyDecision(reply=True, source="wake", reason=reason)
        if not is_group:
            reason = tr("qq_reason_private", "私聊")
            self._record_decision(pending, True, reason, {"source": "private"})
            return ReplyDecision(reply=True, source="private", reason=reason)

        should, reason, meta = self._decide_reply(pending, trigger, wake_words)
        meta["source"] = "score"
        self._record_decision(pending, should, reason, meta)
        return ReplyDecision(reply=should, source="score", reason=reason)

    def _apply_reply_probability(self, key: str,
                                 pending: List[InboundMessage],
                                 decision: Optional[ReplyDecision]
                                 ) -> Optional[ReplyDecision]:
        """Randomly veto a "reply" verdict according to ``reply_probability``.

        Called on the final decision (whatever produced it) so the planner, the
        scoring rules and plugin overrides all obey the same dice. Direct
        address (an @, a wake word, a private message) is exempt by default
        (``trigger.probability_exempt_direct``): randomly ignoring someone
        calling the bot by name reads as a broken bot, not as personality.
        ``/mute`` is the tool for "do not speak at all".
        """
        if decision is None or not decision.reply:
            return decision
        trigger = self._effective_trigger(key)
        probability = self._probability_of(trigger)
        if probability >= 1.0:
            return decision

        first = pending[-1]
        is_group = first.message_type == "group"
        has_at = any(m.parsed.is_at(self_id) for m in pending
                     for self_id in self._self_ids)
        has_mention = False
        if is_group and not has_at:
            texts = [m.parsed.text for m in pending if m.parsed.text]
            wake_words = self._wake_words_for(trigger)
            has_mention = any(w and (w in t.lower()) for w in wake_words
                              for t in texts)
        exempt = bool(trigger.get("probability_exempt_direct", True))
        if exempt and (has_at or has_mention or not is_group):
            return decision
        if probability > 0.0 and random.random() < probability:
            return decision

        reason = tr("qq_skip_probability", "触发概率未命中（{p}）",
                    p=f"{probability:.2f}")
        self._record_decision(pending, False, reason, {
            "source": "probability",
            "threshold": None,
            "detail": tr("qq_skip_probability_detail", "原判定来自 {source}",
                         source=decision.source),
        })
        log.info(_i18n_t("qq_adapter_48c0b0c851", "决策[probability] 跳过: %s | 概率 %.2f"), key, probability)
        return ReplyDecision(reply=False, source="probability", reason=reason,
                             direction=decision.direction)

    async def _llm_decide(self, key: str, pending: List[InboundMessage],
                          decider: ReplyDecider,
                          has_at: bool = False, has_mention: bool = False) -> Optional[ReplyDecision]:
        first = pending[-1]
        with self._lock:
            recent = list(self._recent.get(key, []))[-decider.history_size:]
        records = []
        for e in recent:
            text = self._annotate(e.text, e.seq)
            quoted = self._render_quoted(e.quoted)
            if quoted:
                text = _i18n_t("qq_adapter_c10491c91b", "{0}（引用消息：{1}）", (text), (quoted)) if text else _i18n_t("qq_adapter_03a435eb48", "（引用消息：{0}）", (quoted))
            records.append({
                "message_id": e.message_id, "name": e.name, "user_id": e.user_id,
                "text": text, "is_self": e.is_self, "system": e.system,
            })
        messages = [
            {"message_id": m.message_id, "name": m.display_name, "user_id": m.user_id,
             "text": self._message_text_for_model(m), "system": m.system}
            for m in pending
        ]

        if first.message_type == "group":
            if first.group_name:
                label = _i18n_t("qq_adapter_bfedb49fd0", "QQ群「{0}」({1})", (first.group_name), (first.group_id))
            else:
                label = _i18n_t("qq_adapter_5ed9531a98", "QQ群 {0}", (first.group_id))
        else:
            label = _i18n_t("qq_adapter_ee333b81cf", "QQ私聊「{0}」({1})", (first.display_name), (first.user_id))
        note = self._decide_note(first, has_at=has_at, has_mention=has_mention,
                                 pending=pending)
        self._dbg(_i18n_t("qq_adapter_de41598101", "planner 输入 label=%s note=%s records=%d pending=%d"),
                  label, note, len(records), len(messages))

        loop = asyncio.get_running_loop()
        # Render the catalogue before hopping to the executor: it binds the
        # chat's profile/mode via contextvars, which the worker thread would not
        # see, and it keeps the planner call itself a pure text request.
        tool_catalog = self._planner_tool_catalog(key, decider)
        try:
            return await loop.run_in_executor(
                None, decider.decide, records, messages, label, note, tool_catalog)
        except Exception as exc:
            log.exception(_i18n_t("qq_adapter_df88cd3204", "决策失败: %s"), exc)
            return None

    def _decide_note(self, first: InboundMessage, has_at: bool, has_mention: bool,
                     pending: Optional[List[InboundMessage]] = None) -> str:
        """Context hint so the planner knows how it was addressed.

        A per-chat note may be attached for one decision only (post-wait).
        """
        if first.message_type == "private":
            note = _i18n_t("qq_adapter_9063d4e68a", "注意：这是与机器人的私聊，对方直接对机器人说话。")
        elif has_at:
            note = _i18n_t("qq_adapter_bc0f372ea7", "注意：本条消息 @ 了机器人，是直接对机器人说话。回复时通常不必再 @ 回去，直接接话即可。")
        elif has_mention:
            note = _i18n_t("qq_adapter_af677c0f67", "注意：本条消息命中了机器人的唤醒词，是直接对机器人说话。回复时通常不必再 @ 回去，直接接话即可。")
        else:
            note = ""
        # A per-chat note may be attached for one decision only (post-wait).
        key = str(getattr(first, "key", "") or "")
        extra = ""
        if key:
            with self._lock:
                extra = self._turn_notes.get(key, "")
        if extra:
            note = f"{note}\n{extra}" if note else extra
        # ``[语音：…]`` must not read like an unreadable media placeholder. The
        # planner is a text-only model: without this hint it tends to answer a
        # transcribed voice with "内容不明确" and skip, even though the text is
        # right there. Only batches that actually contain a voice get it.
        batch = pending if pending else [first]
        if any(getattr(getattr(m, "parsed", None), "records", None) for m in batch):
            voice_note = _i18n_t(
                "qq_adapter_5f7c2a91d0",
                "注意：本轮包含语音消息，{example} 是语音自动转写出的原话（可能有少量同音字或断句误差），请当作对方亲口说的话来判断是否接话；不要因为它是语音、或转写有点乱就判定「内容不明确」。如果只剩 {empty} 没有任何文字，说明没有识别出来，按「没听清」处理，不要臆测内容。",
                example=media_voice_transcribed("…"),
                empty=media_placeholder("voice"))
            note = f"{note}\n{voice_note}" if note else voice_note
        return note

    # ------------------------------------------------------ plugin decision hook

    def _apply_reply_hooks(self, key: str, pending: List[InboundMessage],
                           decision: Optional[ReplyDecision]) -> Optional[ReplyDecision]:
        """Let plugins veto or steer the reply decision via ``qq:before_reply``.

        Hooks receive ``key``, the debounced ``pending`` batch, the planner
        ``decision`` and the bot's own ``self_ids``. Returning ``None`` (or any
        non-dict) means "no opinion"; a dict may carry any of ``reply`` (bool),
        ``reason``, ``direction``, ``source``, ``at_user_id``,
        ``quote_message_id``, ``action`` (reply/skip/wait), ``wait_seconds`` or
        ``reply_after_wait``. Multiple hooks are merged in registration order,
        later values winning per key.

        A plugin-forced silence is written to the panel's decision log so it
        does not look like the bot merely fell asleep.
        """
        hook = self._hook_manager
        if hook is None or not hook.has(QQ_BEFORE_REPLY_HOOK):
            return decision
        try:
            results = hook.emit(
                QQ_BEFORE_REPLY_HOOK, key=key, pending=pending,
                decision=decision, self_ids=sorted(self._self_ids),
            )
        except Exception as exc:  # pragma: no cover - defensive
            log.exception(_i18n_t("qq_adapter_ef96c127a2", "qq:before_reply 钩子执行失败: %s"), exc)
            return decision

        patch: Dict[str, Any] = {}
        for result in results or []:
            if not isinstance(result, dict):
                continue
            for name in ("reply", "reason", "direction", "source",
                         "at_user_id", "quote_message_id",
                         "action", "wait_seconds", "reply_after_wait"):
                if name in result and result[name] is not None:
                    patch[name] = result[name]
        if not patch:
            return decision

        base = decision or ReplyDecision(reply=False)
        action = str(patch.get("action") or getattr(base, "action", "") or "")
        # A hook that explicitly answers ``reply`` (pro or con) also overrides
        # a wait verdict: ``reply=False`` means "do not even wait"
        # (``silent_treatment`` relies on this), ``reply=True`` means "speak
        # now". Hooks that only steer direction keep the wait.
        if not patch.get("action") and "reply" in patch:
            action = "reply" if patch["reply"] else "skip"
        merged = ReplyDecision(
            reply=bool(patch.get("reply", getattr(base, "reply", False))),
            source=str(patch.get("source") or getattr(base, "source", "") or "hook"),
            reason=str(patch.get("reason") or getattr(base, "reason", "")),
            at_user_id=patch.get("at_user_id", getattr(base, "at_user_id", None)),
            quote_message_id=patch.get("quote_message_id",
                                      getattr(base, "quote_message_id", None)),
            direction=str(patch.get("direction") or getattr(base, "direction", "")),
            action=action,
            wait_seconds=patch.get("wait_seconds", getattr(base, "wait_seconds", 0)),
            reply_after_wait=patch.get("reply_after_wait",
                                      getattr(base, "reply_after_wait", True)),
        )
        if (decision is not None
                and (getattr(decision, "reply", False)
                     or getattr(decision, "action", "") == "wait")
                and not merged.reply and merged.action != "wait" and pending):
            self._record_decision(pending, False,
                                  merged.reason or tr("qq_skip_plugin_veto", "插件拦截"),
                                  {"source": merged.source})
        if (decision is None or getattr(decision, "reply", False) != merged.reply
                or getattr(decision, "action", "") != merged.action
                or patch.get("direction")):
            log.info(_i18n_t("qq_adapter_c5355ffc7a", "qq:before_reply 插件改判 %s: reply=%s action=%s reason=%s"),
                     key, merged.reply, merged.action, merged.reason)
        return merged

    def _notify_reply_sent(self, key: str, answer: str,
                           context: Optional[ChatContext] = None) -> None:
        """Emit ``qq:reply_sent`` once the reply is fully out.

        Plugins use this to append their own message *after* the text instead
        of racing it (the TTS voice reads the reply, so it must not cut the
        bubbles in half). The payload stays primitive on purpose - a hook may
        be forwarded to a remote plugin host, and a ``ChatContext`` object does
        not survive that trip.
        """
        hook = self._hook_manager
        # Recorded even when nobody listens: a plugin whose hook was gated (or
        # which loaded late) can ask ``last_reply_sent`` whether the text really
        # did go out before speaking a queued voice on a timeout.
        with self._lock:
            self._last_reply_sent[key] = (time.monotonic(), str(answer or ""))
        if hook is None or not hook.has(QQ_REPLY_SENT_HOOK):
            return
        try:
            hook.emit(QQ_REPLY_SENT_HOOK, key=key, answer=answer,
                      message_type=getattr(context, "message_type", ""),
                      group_id=getattr(context, "group_id", None),
                      user_id=getattr(context, "user_id", None))
        except Exception as exc:  # pragma: no cover - defensive
            log.exception(_i18n_t("qq_adapter_reply_sent_hook_failed",
                                  "qq:reply_sent 钩子执行失败: %s"), exc)

    def last_reply_sent(self, key: str) -> Optional[float]:
        """``time.monotonic()`` of the last fully delivered reply for ``key``.

        ``None`` means this adapter has not delivered a reply there (yet). Used
        by plugins that queue a follow-up message: a timeout must not speak a
        reply that was never sent.
        """
        with self._lock:
            entry = self._last_reply_sent.get(str(key or ""))
        return entry[0] if entry else None

    def _pending_preview(self, pending: List[InboundMessage]) -> str:
        parts = []
        for msg in pending[-5:]:
            # Use the same annotated text the planner sees, so the decision log
            # shows "[图片：…]" / "[表情包: …]" instead of bare placeholders.
            text = self._message_text_for_model(msg).strip().replace("\n", " ")
            if msg.system:
                parts.append(text)
            else:
                parts.append(f"{msg.display_name}: {text}")
        preview = " | ".join(parts)
        return preview[:200] + "…" if len(preview) > 200 else preview

    def _record_llm_decision(self, pending: List[InboundMessage], decision: ReplyDecision) -> None:
        first = pending[-1]
        target = first.group_id if first.message_type == "group" else first.user_id
        is_wait = getattr(decision, "action", "") == "wait"
        reason = "LLM" + (f":{decision.reason}" if decision.reason else "")
        if is_wait:
            # ``action: "wait"`` is a verdict of its own in the decision log;
            # the prebuilt panel badge falls back to 跳过 (nothing is sent now)
            # while the reason still says 等待 30秒.
            wait_label = tr("qq_reason_wait", "等待 {seconds}",
                            seconds=format_wait_seconds(
                                getattr(decision, "wait_seconds", 0)))
            reason = f"{reason}（{wait_label}）"
            action = "wait"
            source = "llm-wait"
        else:
            action = "reply" if decision.reply else "skip"
            source = "llm"
        decisions.record({
            "key": first.key,
            "kind": first.message_type,
            "target_id": str(target),
            "name": first.group_name or first.display_name or str(target),
            "action": action,
            "reason": reason,
            "score": None,
            "threshold": None,
            "detail": decision.direction,
            "at_user_id": decision.at_user_id,
            "quote_message_id": decision.quote_message_id,
            "source": source,
            "preview": self._pending_preview(pending),
        })
        if is_wait:
            log.info(_i18n_t("qq_adapter_8ac43a6f11", "决策[llm-wait] 等待 %s 后再判断: %s%s | %s"),
                     format_wait_seconds(getattr(decision, "wait_seconds", 0)),
                     decision.reason or "",
                     _i18n_t("qq_adapter_6480db4111", " -> 方向: {0}", (decision.direction)) if decision.direction else "",
                     first.key)
        else:
            log.info(_i18n_t("qq_adapter_4402f40d20", "决策[planner] %s: %s%s | %s"),
                     _i18n_t("qq_adapter_ffc7850925", "回复") if decision.reply else _i18n_t("qq_adapter_31a98593f1", "跳过"),
                     decision.reason or "",
                     _i18n_t("qq_adapter_6480db4111", " -> 方向: {0}", (decision.direction)) if decision.direction else "",
                     first.key)

    @staticmethod
    def _quoted_images(quoted: Optional[QuotedContent]) -> List[str]:
        return list(quoted.images) if quoted is not None else []

    def _max_images(self) -> int:
        """Max images processed per turn (native input or vision description)."""
        try:
            value = int(self._quoted_cfg.get("max_images", 5))
        except (TypeError, ValueError):
            value = 5
        return value if value > 0 else 0

    async def _prepare_images(self, key: str,
                              pending: List[InboundMessage]) -> tuple:
        """Return ``(native image data URIs, animation hint)``.

        When the main model can see, the pictures are attached natively;
        animated images (GIF stickers, APNG ...) go through the core
        ``image:expand`` hook first so ``gif_reader`` can split them into
        frames and describe what they are. That hint travels with the text
        prompt, because the frames alone look like unrelated stills.

        When the model cannot see, descriptions are pre-computed instead so
        the ``[图片]`` / ``[表情包]`` markers can be filled in.

        Images pulled from the current message(s) - including merged-forward
        chat records - are capped at ``quoted_message.max_images`` (default 5).
        """
        refs: List[str] = []
        for m in pending:
            refs.extend(m.parsed.images)
            refs.extend(m.parsed.emojis)
            refs.extend(self._quoted_images(m.quoted))
        max_images = self._max_images()
        refs = list(dict.fromkeys(refs))
        if max_images > 0:
            refs = refs[:max_images]

        native: List[str] = []
        hint = ""
        main_vision = self._main_supports_vision(key)
        if refs:
            with self._lock:
                recent = list(self._recent.get(key, []))
            emoji_refs = set()
            for m in pending:
                emoji_refs.update(m.parsed.emojis)
            for entry in recent:
                emoji_refs.update(entry.emojis)

            # The planner is a text-only model, and the panel renders text
            # labels, so descriptions are needed even when the main model can
            # see images natively. With no planner and a vision-capable main
            # model, skip the extra vision calls.
            need_desc = (not main_vision) or (self.decider is not None)
            if self.vision is None and need_desc:
                # Without this the failure used to be completely silent: no
                # request, no error, and a bare ``[图片]`` the model invents a
                # question about. Mark them unrecognised instead.
                log.warning(
                    _i18n_t("qq_adapter_d562ac981a", "视觉模型未配置，本轮 %d 张图片无法转述（%s）"),
                    len(refs), key)
                for ref in refs:
                    self._image_desc_failed.setdefault(
                        ref, IMAGE_DESC_MAX_ATTEMPTS)
            elif self.vision is not None and need_desc:
                all_refs = list(refs)
                for entry in recent:
                    all_refs.extend(entry.images)
                    all_refs.extend(entry.emojis)
                    all_refs.extend(self._quoted_images(entry.quoted))
                await self._ensure_image_descs(all_refs, emoji_refs=emoji_refs)
            if main_vision:
                native, hint = await self._prepare_native_images(refs)

        # Whatever was resolved (images through the vision model, market-emoji
        # names from the segment) is written back so the panel shows the same
        # "[图片：…]" / "[表情包：…]" text the model saw.
        self._backfill_segment_descriptions(pending)
        return native, hint

    async def _prepare_native_images(self, refs: List[str]) -> tuple:
        """Persist refs and expand animations into frames (see ``image:expand``)."""
        loop = asyncio.get_running_loop()
        unique = list(dict.fromkeys(refs))
        uris, hints = await loop.run_in_executor(None, self._native_uris, unique)
        return [u for u in uris if u], "\n".join(h for h in hints if h)

    def _native_uris(self, refs: List[str]) -> tuple:
        """Persist each ref, then build a data URI from the local copy.

        Animated references are handed to the ``image:expand`` hook first: the
        returned frames are already JPEG data URIs, so a GIF sticker reaches a
        vision-capable model as several stills plus a "this is an animation"
        hint instead of just its first frame.
        """
        uris: List[str] = []
        hints: List[str] = []
        for ref in refs:
            try:
                path = self._persist_image(ref)
            except Exception:
                path = None
            source = path or ref
            expanded = self._expand_image(source)
            if expanded and expanded.get("refs"):
                if expanded.get("text"):
                    hints.append(expanded["text"])
                uris.extend(expanded["refs"])
                continue
            uri = to_data_uri(path) if path else to_data_uri(ref)
            if uri:
                uris.append(uri)
        return uris, hints

    def _expand_image(self, ref: str) -> Optional[Dict[str, Any]]:
        """Ask plugins (e.g. ``gif_reader``) to expand one image reference."""
        hook = self._hook_manager
        if hook is None or not ref:
            return None
        try:
            return expand_image(hook, ref, platform="qq", purpose="model")
        except Exception as exc:  # a broken hook must never drop the image
            self._dbg(_i18n_t("qq_adapter_6b73071603", "图片展开失败 %s: %s"), str(ref)[:80], exc)
            return None

    # -------------------------------------------------------------- voice

    async def _prepare_voices(self, key: str, pending: List[InboundMessage]) -> None:
        """把入站语音交给 ``qq:transcribe`` 钩子转写，结果缓存进 ``_voice_text``。

        真正的识别由 ``voice_recognition`` 插件完成；适配器只负责解析 record
        段、必要时调用 OneBot ``get_record`` 拿到可下载地址，并把 [语音] 就地
        替换为 [语音：文本]。未安装该插件时保持原样。
        """
        hook = self._hook_manager
        if hook is None or not hook.has('qq:transcribe'):
            return
        refs: List[Dict[str, Any]] = []
        for msg in pending:
            for record in getattr(msg.parsed, "records", []) or []:
                refs.append(record)
        if not refs:
            return
        loop = asyncio.get_running_loop()
        for record in refs:
            # ``cache_key`` must match the ref stored in ``media_seq`` /
            # ``annotation_sequence`` (url → path → file → file_id), because
            # :meth:`_annotate` looks the transcription up with that same ref.
            # Keeping this key stable is what makes recognition work for
            # adapters that only expose a file id and need get_record.
            cache_key = str(record.get("ref") or "").strip()
            ref = ""
            for candidate in (cache_key, record.get("url"), record.get("path"),
                              record.get("file"), record.get("file_id"),
                              record.get("id")):
                candidate = str(candidate or "").strip()
                if candidate and self._is_fetchable_record_ref(candidate):
                    ref = candidate
                    break
            # record 的 ref 常是 file_id（NapCat/SnowLuma 本地标识）而非直链；
            # 这种情况需要用 get_record 换取真正可下载的地址。
            if not ref:
                ref = await self._resolve_record_ref(record)
            if not ref:
                self._dbg(_i18n_t("qq_adapter_1f33edf684", "语音 %r 无法解析出可读取的下载地址，跳过"), cache_key)
                continue
            if self._voice_text.get(cache_key) or self._voice_text.get(ref):
                self._dbg(_i18n_t("qq_adapter_741c38212b", "语音 %r 已有转写缓存"), cache_key)
                continue
            self._dbg(_i18n_t("qq_adapter_ee83fe5289", "语音 %r -> %s (%.0fs)，请求转写"),
                      cache_key, ref, float(record.get("seconds") or 0))
            local_path = str(record.get("local_path") or "").strip()
            if local_path and os.path.isfile(local_path):
                ref = local_path
            payload = {
                "platform": "qq",
                "chat_key": key,
                "ref": ref,
                "local_path": local_path if os.path.isfile(local_path) else "",
                "seconds": record.get("seconds"),
                "user_id": pending[-1].user_id,
                "group_id": pending[-1].group_id,
                "message_type": pending[-1].message_type,
            }
            try:
                results = await loop.run_in_executor(
                    None, lambda p=payload: hook.emit('qq:transcribe', media=p))
            except Exception as exc:
                self._dbg(_i18n_t("qq_adapter_9524301ae2", "语音转写失败: %s"), exc)
                continue
            text = ""
            for item in results or []:
                if isinstance(item, str) and item.strip():
                    text = item.strip()
                    break
            if text:
                # Cache under both the display key and the resolved download
                # ref so either lookup path finds the transcription.
                if cache_key:
                    self._voice_text[cache_key] = text
                self._voice_text.setdefault(ref, text)
                self._dbg(_i18n_t("qq_adapter_cfb4066701", "语音 %r 转写结果: %s"), cache_key, text)
            else:
                self._dbg(_i18n_t("qq_adapter_013754c94c", "语音 %r 转写为空"), cache_key)

    @staticmethod
    def _is_fetchable_record_ref(ref: str) -> bool:
        ref = (ref or "").strip()
        if not ref:
            return False
        if ref.startswith(("http://", "https://", "data:", "file://")):
            return True
        return os.path.isabs(ref) and os.path.isfile(ref)

    async def _resolve_record_ref(self, record: Dict[str, Any]) -> str:
        """record 段没有直链时，用 OneBot ``get_record`` 换取可下载地址。

        各家 OneBot 实现的字段并不统一，这里尽量兼容：

        * **NapCat**：收到 ``record`` 时给 ``file``（文件标识）/``path``；
          ``get_record`` 返回 ``file``（本地转码后的路径）。
        * **SnowLuma**：收到时给 ``file``（文件名）/``url``；``get_record`` 返回
          ``file``/``url``，带 ``out_format`` 时还可能附带 ``base64``。
        * 其它实现可能使用 ``file_id`` / ``id``。

        因此按优先级尝试多种参数组合（先带 ``out_format=mp3``，失败再去掉），
        并从响应里依次取 ``url`` / ``file`` / ``path`` / ``base64``，尽力拿到
        ASR 可读取的音频来源。
        """
        identifiers = [
            str(record.get("file") or "").strip(),
            str(record.get("file_id") or "").strip(),
            str(record.get("id") or "").strip(),
        ]
        primary = next((x for x in identifiers if x), "")
        if not primary:
            return str(record.get("ref") or "").strip()
        with self._lock:
            cached = self._record_files.get(primary)
        if cached:
            return cached

        param_variants: List[Dict[str, Any]] = []
        for with_format in (True, False):
            params: Dict[str, Any] = {"file": primary}
            file_id = str(record.get("file_id") or "").strip()
            if file_id and file_id != primary:
                params["file_id"] = file_id
            if with_format:
                params["out_format"] = "mp3"
            param_variants.append(params)

        for params in param_variants:
            self._dbg(_i18n_t("qq_adapter_b7424a2b54", "调用 get_record: %s"), params)
            try:
                resp = await self._onebot.call_action_async("get_record", params)
            except Exception as exc:
                self._dbg(_i18n_t("qq_adapter_28cb359728", "get_record 失败 (%s): %s"), params, exc)
                continue
            resolved = self._extract_record_source(resp)
            if resolved:
                self._dbg(_i18n_t("qq_adapter_511c6e581f", "get_record 结果: %s"), resolved[:200])
                with self._lock:
                    self._record_files[primary] = resolved
                return resolved
        return str(record.get("ref") or "").strip()

    @staticmethod
    def _extract_record_source(resp: Any) -> str:
        """Pull a readable audio source out of a ``get_record`` response.

        Accepts a URL / local path (``url`` > ``file`` > ``path``) and falls back
        to base64 payloads, which SnowLuma returns when ``out_format`` is set.
        """
        data = resp.get("data") if isinstance(resp, dict) else None
        if isinstance(data, str):
            data = {"base64": data}
        if not isinstance(data, dict):
            return ""

        candidates = [str(data.get(field) or "").strip()
                      for field in ("url", "file", "path")]
        candidates = [c for c in candidates if c]
        for value in candidates:
            if QQAdapter._is_fetchable_record_ref(value):
                return value

        payload = data.get("base64") or data.get("data")
        if isinstance(payload, str) and payload.strip():
            payload = payload.strip()
            if payload.startswith("data:"):
                return payload
            fmt = str(data.get("out_format") or data.get("format") or "mp3").lower()
            return f"data:audio/{fmt};base64,{payload}"

        # Nothing fetchable: hand back whatever the adapter reported so the
        # caller still has a (possibly host-local) reference to log.
        return candidates[0] if candidates else ""

    @staticmethod
    def _sticker_keyword(path: str) -> str:
        """Recognised sticker keyword from the stickers library, if present.

        The library records the download's file name (``raw300.gif``) when a
        sticker was never described, so that fallback must be filtered out -
        otherwise the model reads ``[表情包：raw300.gif]``.
        """
        try:
            import hashlib
            from plugins.stickers import store as sticker_store
            digest = hashlib.sha1(Path(path).read_bytes()).hexdigest()
            record = sticker_store.get_by_hash(digest)
        except Exception:
            return ""
        if not isinstance(record, dict):
            return ""
        description = clean_media_label(record.get("description") or "")
        if description:
            return description
        name = str(record.get("name") or "").strip()
        if not name or looks_like_media_file(name):
            return ""
        return clean_media_label(name)

    async def _ensure_image_descs(self, refs: List[str],
                                  emoji_refs: Optional[set] = None) -> None:
        if not refs:
            return
        emoji_refs = emoji_refs or set()
        todo: List[str] = []
        for ref in dict.fromkeys(refs):
            if self._image_desc.get(ref):
                continue
            if self._image_desc_failed.get(ref, 0) >= IMAGE_DESC_MAX_ATTEMPTS:
                continue
            todo.append(ref)
        if not todo:
            return
        # Descriptions are independent, and each one costs ~20 s of HTTP time
        # in an executor thread; run a few at once so a multi-image message
        # does not serialise into minutes of silence before the reply.
        semaphore = asyncio.Semaphore(IMAGE_DESC_CONCURRENCY)

        async def _describe(ref: str) -> None:
            async with semaphore:
                await self._describe_ref(ref, emoji_refs)

        await asyncio.gather(*(_describe(ref) for ref in todo))

    async def _describe_ref(self, ref: str, emoji_refs: set) -> None:
        """Resolve one image/sticker into ``self._image_desc`` (or a failure)."""
        loop = asyncio.get_running_loop()
        try:
            path = await loop.run_in_executor(None, self._persist_image, ref)
        except Exception:
            path = None
        desc = ""
        attempted = False
        # A sticker already recognised by the stickers plugin needs no
        # model call - its permanent keyword is the description.
        if path and ref in emoji_refs:
            desc = await loop.run_in_executor(None, self._sticker_keyword, path)
        if not desc and self.vision is not None:
            attempted = True
            try:
                desc = await loop.run_in_executor(
                    None, self.vision.describe, path or ref)
            except Exception as exc:
                log.warning(_i18n_t("qq_adapter_192ce3a31a", "图片描述异常: {0}", (exc)))
                desc = ""
        if desc:
            self._image_desc[ref] = desc
            self._image_desc_failed.pop(ref, None)
        elif attempted:
            # Never store an empty string here: that used to make the
            # failure permanent, so one bad vision response turned the
            # image into a bare ``[图片]`` for the rest of the process.
            attempts = self._image_desc_failed.get(ref, 0) + 1
            self._image_desc_failed[ref] = attempts
            log.warning(
                _i18n_t("qq_adapter_cf8e337196", "图片描述为空（第 %d/%d 次）%s: %s"),
                attempts, IMAGE_DESC_MAX_ATTEMPTS,
                _i18n_t("qq_adapter_c1fe187de0", "，不再重试") if attempts >= IMAGE_DESC_MAX_ATTEMPTS else _i18n_t("qq_adapter_711ba94d71", "，下轮重试"),
                str(ref)[:80])
        else:
            # No vision client was available at all: say so instead of leaving
            # the marker silently bare and pretending nothing was attempted.
            log.warning(_i18n_t("qq_adapter_ab4d468e6c", "视觉模型不可用，无法转述图片: %s"), str(ref)[:80])
            self._image_desc_failed[ref] = IMAGE_DESC_MAX_ATTEMPTS
        self._dbg(_i18n_t("qq_adapter_99793ebe2b", "图片/表情 %s 描述: %s"), str(ref)[:80], desc or _i18n_t("qq_adapter_6238bf9ad5", "（无）"))

    def _persist_image(self, ref: str, name: str = "") -> Optional[str]:
        """Download/copy an inbound attachment into the shared uploads dir.

        Despite the historical method name this also handles files and videos.
        Cache by original reference so eager raw-segment persistence and the
        later AV metadata pass never download the same large video twice.
        """
        with self._lock:
            cached = self._image_files.get(ref)
            if not cached:
                cached = getattr(self, "_attachment_files", {}).get(ref)
        if cached:
            return cached
        path = attachments.save_ref(ref, name)
        if path is None:
            return None
        with self._lock:
            self._image_files.setdefault(ref, str(path))
            if not hasattr(self, "_attachment_files"):
                self._attachment_files = {}
            self._attachment_files.setdefault(ref, str(path))
            return self._attachment_files[ref]

    def _annotate(self, text: str,
                  seq: Optional[List[Dict[str, Any]]] = None) -> str:
        """Substitute resolved descriptions into ``[图片]`` / ``[表情包]`` markers.

        ``seq`` is the ordered media sequence of the message (see
        :func:`segment.annotation_sequence`); the matching placeholder is
        consumed in document order. Market emojis fall back to their name
        (``hint``) when the vision model produced no description.
        """
        if not text or not seq:
            return text
        queue = deque(seq)
        image_label = media_placeholder("image")
        emoji_label = media_placeholder("emoji")
        voice_label = media_placeholder("voice")
        wanted_by_marker = {
            image_label: "image",
            emoji_label: "emoji",
            voice_label: "record",
        }

        def _sub(match: "re.Match[str]") -> str:
            marker = match.group(0)
            wanted = wanted_by_marker.get(marker, "image")
            chosen = None
            for index, item in enumerate(queue):
                if item.get("kind") == wanted:
                    chosen = item
                    del queue[index]
                    break
            if chosen is None:
                return marker
            ref = str(chosen.get("ref") or "")
            if marker == voice_label:
                text = self._voice_text.get(ref) if ref else ""
                return media_voice_transcribed(text) if text else voice_label
            desc = self._image_desc.get(ref) if ref else ""
            if not desc:
                desc = str(chosen.get("hint") or "")
            # A raw file name / URL is not a description (``[表情包：raw300.gif]``
            # was the symptom); drop it so the marker stays generic instead.
            raw_desc = desc
            desc = clean_media_label(desc)
            if raw_desc and not desc:
                # Losing a real description here is invisible to the model and
                # used to be the reason a successful vision call still ended up
                # as a bare ``[图片]`` in the prompt.
                log.warning(_i18n_t("qq_adapter_a0eecdac13", "描述被判定为文件名/URL 而丢弃: %s"),
                            str(raw_desc)[:120].replace("\n", " "))
            # A frame-by-frame GIF description can be thousands of characters
            # and the frames themselves are attached natively, so the inline
            # marker only needs a short gist.
            if len(desc) > MEDIA_LABEL_MAX_CHARS:
                desc = desc[:MEDIA_LABEL_MAX_CHARS].rstrip() + "…"
            if marker == image_label:
                if desc:
                    return media_image_described(desc)
                # Attempts exhausted: say so instead of handing the model a
                # bare ``[图片]`` it will invent a question about.
                return media_image_failed() if ref in self._image_desc_failed else image_label
            if desc:
                return media_emoji_described(desc)
            return media_emoji_failed() if ref in self._image_desc_failed else emoji_label

        pattern = "|".join(
            re.escape(label) for label in (image_label, emoji_label, voice_label))
        return re.sub(pattern, _sub, text)

    @staticmethod
    def _quoted_seq(quoted: Optional[QuotedContent]) -> List[Dict[str, Any]]:
        if quoted is None:
            return []
        if quoted.media_seq:
            return [dict(item) for item in quoted.media_seq]
        return [{"kind": "image", "ref": ref} for ref in quoted.images]

    def _render_quoted(self, quoted: Optional[QuotedContent],
                       annotate: bool = True) -> str:
        """Render a quoted message into a compact text block for the model.

        ``annotate=False`` keeps the raw ``[图片]`` markers untouched; used
        when the block is spliced into a message whose own ``media_seq`` will
        later be annotated, so descriptions are resolved in document order
        instead of being frozen before the vision pass has run.
        """
        if quoted is None:
            return ""
        text = (self._annotate(quoted.text, self._quoted_seq(quoted))
                if annotate else quoted.text)

        locations: List[str] = []
        for item in quoted.files:
            location = item.local_path or item.url
            if location:
                locations.append(f"{item.name} → {location}")
        if locations:
            suffix = "；".join(locations)
            file_note = tr("qq_media_file_suffix", "（文件：{files}）",
                           files=suffix)
            text = f"{text}{file_note}" if text else file_note
        return text.strip()

    def _message_text_for_model(self, msg: InboundMessage) -> str:
        base = self._annotate(msg.parsed.text, msg.parsed.media_seq) \
            or tr("qq_media_non_text", "[非文本消息]")
        # Native audio/video model inputs are not wired into the generic chat
        # pipeline yet. Until then, expose only verified local absolute paths
        # so a media tool/plugin can open the exact file. Never print a remote
        # OneBot container path as though it existed on this machine.
        locations: List[str] = []
        for kind, items in (("语音", getattr(msg.parsed, "records", []) or []),
                            ("视频", getattr(msg.parsed, "videos", []) or [])):
            for item in items:
                if not isinstance(item, dict):
                    continue
                local = str(item.get("local_path") or "").strip()
                if local and os.path.isfile(local):
                    name = str(item.get("name") or Path(local).name)
                    locations.append(f"{kind} {name} → {local}")
        if locations:
            base += _i18n_t("qq_adapter_c3df19c932",
                            "\n（本地媒体文件：{0}）", ("；".join(locations)))
        quoted = self._render_quoted(msg.quoted)
        if quoted:
            who = msg.quoted.sender if msg.quoted and msg.quoted.sender else _i18n_t("qq_adapter_51c29d677d", "对方")
            base = _i18n_t("qq_adapter_121eda5010", "{0}\n（引用 {1} 的消息：{2}）", (base), (who), (quoted))
        return base

    async def _ensure_group_name(self, group_id: str) -> str:
        cached = self._group_names.get(group_id)
        if cached:
            return cached
        try:
            resp = await self._onebot.call_action_async("get_group_info", {"group_id": _as_id(group_id)})
            name = str((resp.get("data") or {}).get("group_name") or "")
            if name:
                self._group_names[group_id] = name
                chatlog.set_group_name(group_id, name)
                return name
        except Exception:
            pass
        return ""

    def _run_agent_turn(self, context: ChatContext, key: str, message: str,
                        images: Optional[List[str]] = None) -> str:
        token = _CURRENT_CHAT.set(context)
        try:
            callbacks: Dict[str, Callable] = {
                "answer:end": lambda d: None,
            }
            if self._intermediate_cfg.get("show_intermediate_reply", False):
                callbacks["answer:intermediate"] = lambda d: self._send_progress(
                    context, str(d.get("text") or ""))
            if self._intermediate_cfg.get("show_thinking", False):
                callbacks["thinking:block"] = lambda d: self._send_progress(
                    context, self._format_thinking(d))
            if self._intermediate_cfg.get("show_tool_calls", False):
                callbacks["tool:exec"] = lambda d: self._send_progress(
                    context, self._format_tool_call(d))

            def asker(question, options=None, multi=False, timeout=600.0):
                return self._ask_user(context, question, options, multi, timeout)

            return self.sessions.run_turn(key, message, callbacks, images=images,
                                          asker=asker)
        finally:
            _CURRENT_CHAT.reset(token)

    def _ask_user(self, context: ChatContext, question: str,
                  options: Optional[List[str]] = None, multi: bool = False,
                  timeout: float = 600.0) -> str:
        """Send an ``ask_user`` question to the chat and wait for a reply."""
        event = threading.Event()
        holder: Dict[str, Any] = {}
        with self._lock:
            self._ask_waiters[context.key] = {"event": event, "holder": holder}
        try:
            self.send_text(context, self._format_ask(question, options, multi))
            answered = event.wait(timeout=max(float(timeout or 0), 1.0))
        finally:
            with self._lock:
                self._ask_waiters.pop(context.key, None)
        if not answered:
            return tr("qq_ask_timeout", "(用户未在时限内回复)")
        raw = str(holder.get("answer", "")).strip()
        if options and raw:
            picked: List[str] = []
            for part in re.split(r"[,，、\s]+", raw):
                part = part.strip()
                if not part:
                    continue
                if part.isdigit() and 1 <= int(part) <= len(options):
                    picked.append(options[int(part) - 1])
                else:
                    picked.append(part)
            if picked:
                return "、".join(dict.fromkeys(picked)) if multi else picked[0]
        return raw

    @staticmethod
    def _format_ask(question: str, options: Optional[List[str]] = None,
                    multi: bool = False) -> str:
        lines = ["❓ " + str(question or "")]
        if options:
            for index, option in enumerate(options, 1):
                lines.append(f"{index}. {option}")
            lines.append(tr("qq_ask_multi_hint",
                            "可多选，用逗号分隔编号或直接回复内容。") if multi
                         else tr("qq_ask_single_hint", "回复编号或直接输入回答。"))
        return "\n".join(lines)

    # ------------------------------------------------------- intermediate output

    def _format_thinking(self, data: Dict[str, Any]) -> str:
        summary = str(data.get("summary") or "").strip()
        if not summary:
            return ""
        step = data.get("step", "")
        template = str(self._intermediate_cfg.get(
            "thinking_template",
            tr("qq_thinking_template", "💭 思考 {step}\n{content}")))
        content = _markdown_to_plain(summary)
        try:
            return template.format(step=step, content=content)
        except (KeyError, ValueError, IndexError):
            return tr("qq_thinking_template", "💭 思考 {step}\n{content}",
                      step=step, content=content)

    def _format_tool_call(self, data: Dict[str, Any]) -> str:
        name = str(data.get("name") or "").strip()
        if not name:
            return ""
        args = data.get("arguments")
        try:
            args_text = json.dumps(args, ensure_ascii=False) if args else ""
        except Exception:
            args_text = str(args or "")
        template = str(self._intermediate_cfg.get(
            "tool_call_template",
            tr("qq_tool_call_template", "🔧 正在调用：{name}")))
        try:
            return template.format(name=name, arguments=args_text)
        except (KeyError, ValueError, IndexError):
            return tr("qq_tool_call_template", "🔧 正在调用：{name}", name=name)

    def _send_progress(self, context: ChatContext, text: str) -> None:
        """Send an intermediate progress notice.

        Unlike ``send_text`` this does not touch the reply-necessity gate, so
        progress chatter never counts as a "real" reply or lowers willingness
        to answer later messages.
        """
        text = (text or "").strip()
        if not text:
            return
        if context.message_type == "group" and self._is_muted(context.group_id):
            return
        text = self._flatten_rich(text)
        # 过程消息只是给人看的状态提示：内联指令在这里没有意义，标签必须清掉，
        # 否则会原样出现在群里。
        text = strip_inline_tags(text)
        if not text:
            return
        # 过程消息不参与分段，但控制标志同样不能原样发出。
        marker_enabled, marker_text, _ = self._marker_settings(
            self._reply_cfg.get("segmentation", {}) or {}
        )
        if marker_enabled:
            text = strip_marker(text, marker_text)
            if not text:
                return
        try:
            split_length = int(self._reply_cfg.get("split_length", 1200) or 1200)
            for chunk in split_text(text, split_length):
                # 过程提示同样不该在聊天框里留空行（思考摘要常带空行）。
                chunk = tidy_message_text(chunk)
                if not chunk:
                    continue
                segments = build_reply_segments(chunk)
                if context.message_type == "group":
                    resp = self._onebot.call_action(
                        "send_group_msg",
                        {"group_id": _as_id(context.group_id), "message": segments})
                else:
                    resp = self._onebot.call_action(
                        "send_private_msg",
                        {"user_id": _as_id(context.user_id), "message": segments})
                self._remember_progress(resp)
                self._log_segments(context, segments)
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_0496cd82c0", "发送中间消息失败: {0}", (exc)))

    # ---------------------------------------------------------------- context

    def _build_turn_input(self, pending: List[InboundMessage], guidance: str = "",
                           image_hint: str = "", proactive: bool = False) -> str:
        first = pending[-1]
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        size = int(self._trigger.get("history_context_size", 20) or 20)
        with self._lock:
            recent = list(self._recent.get(first.key, []))[-size:]

        lines: List[str] = []
        if first.message_type == "group":
            group_name = first.group_name or first.group_id or _i18n_t("qq_adapter_ff9fd250fe", "未知群")
            header = _i18n_t("qq_adapter_b230fd15d4", "你正在 QQ 群「{0}」({1}) 中聊天。", (group_name), (first.group_id))
            if self._is_muted(first.group_id):
                header += _i18n_t("qq_adapter_b017356b39", "\n（注意：你当前在本群处于禁言状态，暂时无法发言。）")
        else:
            header = _i18n_t("qq_adapter_d88d5c3948", "你正在与 QQ 用户「{0}」({1}) 私聊。", (first.display_name), (first.user_id))

        for entry in recent:
            text = self._annotate(entry.text, entry.seq)
            quoted = self._render_quoted(entry.quoted)
            if quoted:
                who_label = entry.quoted.sender if entry.quoted and entry.quoted.sender else _i18n_t("qq_adapter_51c29d677d", "对方")
                text = _i18n_t("qq_adapter_121eda5010", "{0}\n（引用 {1} 的消息：{2}）", (text), (who_label), (quoted)) if text else _i18n_t("qq_adapter_7187fde6bb", "（引用 {0} 的消息：{1}）", (who_label), (quoted))
            if not text:
                continue
            if entry.system:
                lines.append(text)
            else:
                who = _i18n_t("qq_adapter_9995ff12d5", "[你]") if entry.is_self else f"[{entry.name}({entry.user_id})]"
                lines.append(f"{who}: {text}")

        pending_lines = []
        for m in pending:
            if m.system:
                pending_lines.append(self._message_text_for_model(m))
            else:
                pending_lines.append(
                    f"{m.display_name}({m.user_id}): {self._message_text_for_model(m)}"
                )

        context_block = "\n".join(lines) if lines else _i18n_t("qq_adapter_6238bf9ad5", "（无）")
        current_block = "\n".join(pending_lines)
        image_block = f"---\n{image_hint}\n" if image_hint else ""
        guidance_block = ""
        if guidance:
            guidance_block = (
                _i18n_t("qq_adapter_0f430e740a", "---\n回复建议（来自决策模块，仅供参考，可不完全照做）：\n{0}\n", (guidance))
            )
        if proactive:
            opening = (
                _i18n_t("qq_adapter_dc0897bd8a", "现在轮到你主动开口：请接着上面的对话自然地说一句，"
                "不要复述或总结，也不要提到等待、计时或系统流程。"))
            current_label = _i18n_t("qq_adapter_b55365ff50", "刚才的对话（现在轮到你主动开口）：")
        else:
            opening = _i18n_t("qq_adapter_f87e355dd2", "请自然地回复最后这条消息。")
            current_label = _i18n_t("qq_adapter_953311a01e", "当前需要你回应的消息：")
        return (
            _i18n_t("qq_adapter_323754671e", "<qq_context>\n{0}\n当前时间: {1}\n最近聊天记录:\n{2}\n---\n{3}\n{4}\n{5}{6}---\n{7}你的最终回答会直接发送到 QQ，只输出要发送的正文，不要包含任何系统话术。请用空行分段：每一段会作为一条独立的 QQ 消息发送，一般 1~3 段即可。每段要能独立读懂，不要把一句话拆到两段，也不要在一段里堆太多内容；成对的括号、引号请在同段内闭合。{8}{9}如果确实无需回复，只输出 [NO_REPLY]。\n</qq_context>", (header), (now), (context_block), (current_label), (current_block), (image_block), (guidance_block), (opening), (self._marker_prompt_hint()), (self._inline_prompt_hint()))
        )

    def _marker_prompt_hint(self) -> str:
        """Tell the main model about the explicit segmentation marker.

        The marker itself is pure post-processing (``_send_reply`` just cuts on
        it), so a model that has not been told about it will never use it.
        ``reply.segmentation.marker.prompt_hint: false`` keeps the prompt
        identical while still consuming a marker the model happens to write
        (e.g. because a persona prompt taught it).
        """
        seg_cfg = self._reply_cfg.get("segmentation", {}) or {}
        enabled, text, _ = self._marker_settings(seg_cfg)
        if not enabled:
            return ""
        marker_cfg = seg_cfg.get("marker", {}) if isinstance(seg_cfg, dict) else {}
        if isinstance(marker_cfg, str):
            marker_cfg = {}
        if not isinstance(marker_cfg, dict):
            marker_cfg = {}
        if not bool(marker_cfg.get("prompt_hint", True)):
            return ""
        return (
            _i18n_t("qq_adapter_6a091dec50", "\n想让一段回复分成两条消息发出去时，在正文里单独占一行写上下面这个标志（这一行只写标志，不要加别的字）：\n{0}\n适配器会在那里断开，标志本身不会发送；不需要精确控制断点就完全不要写。\n", (text))
        )

    def _inline_prompt_hint(self) -> str:
        """Tell the main model about the inline @ / quote tags (config gated).

        Only the adapter can turn the tags into real segments, and the model
        will never write a tag it has not been told about, so this short hint
        is what makes the feature usable. ``reply.inline_directives.prompt_hint:
        false`` keeps the model unaware while still parsing tags it happens to
        write (e.g. because a persona prompt teaches them).
        """
        settings = self._inline_settings()
        if not settings["enabled"] or not settings["prompt"]:
            return ""
        lines: List[str] = []
        if settings["mention"]:
            lines.append(
                _i18n_t("qq_adapter_c8a9c207a3", "<mention qq=\"QQ号\"/> —— 在当前位置 @ 那个人，"
                "可以写多个、放在正文任意位置。"))
        if settings["quote"]:
            lines.append(
                _i18n_t("qq_adapter_70b276795e", "<quote qq=\"QQ号\"/> —— 引用那个人最近的一条消息，"
                "适合对话太长、需要明确自己在回谁的时候。"))
        if not lines:
            return ""
        return (
            _i18n_t("qq_adapter_bbb5848c30", "\n需要点名或明确接话对象时，可以在正文里直接写下面的标签"
            "（标签不会出现在聊天里，会自动变成真正的 @ / 引用）：\n")
            + "\n".join(lines)
            + _i18n_t("qq_adapter_3dca151f9d", "\n不需要就完全不要写，也不要在正文里解释这些标签。\n")
        )

    # ------------------------------------------------------------------ reply

    # --------------------------------------------------------- merged forward
    #
    # 长回复折叠：回复的纯文本字符数超过阈值时，把整条回复打包成一条「合并
    # 转发」（聊天记录）消息发送，而不是拆成许多条普通消息刷屏。思路参考
    # AstrBot 的 ``platform_settings.forward_threshold``——只折叠、不切割；
    # 这里额外支持把超长回复按 ``node_max_length`` 拆成多个转发节点。
    # 仅 QQ / OneBot v11（NapCat / Lagrange 等）支持该能力。

    def _forward_threshold(self) -> int:
        """Configured fold threshold in characters (0 = disabled)."""
        try:
            value = int(self._forward_cfg.get("threshold", 1500) or 0)
        except (TypeError, ValueError):
            return 0
        return value if value > 0 else 0

    def _forward_node_limit(self) -> int:
        """Max characters per forward node (0 = a single node for everything)."""
        try:
            value = int(self._forward_cfg.get("node_max_length", 0) or 0)
        except (TypeError, ValueError):
            return 0
        return value if value > 0 else 0

    def _forward_identity(self) -> tuple:
        """``(self_id, nickname)`` shown on each forwarded node."""
        with self._lock:
            self_id = next(iter(self._self_ids), "")
        nickname = str(self._forward_cfg.get("nickname") or "").strip()
        if not nickname:
            nickname = str(self._bot_cfg.get("nickname") or "").strip()
        return str(self_id), (nickname or "Bot")

    def _build_forward_nodes(self, text: str) -> List[Dict[str, Any]]:
        """Pack ``text`` into one or more OneBot v11 ``node`` segments."""
        text = (text or "").strip()
        if not text:
            return []
        limit = self._forward_node_limit()
        pieces = split_text(text, limit) if limit > 0 else [text]
        self_id, nickname = self._forward_identity()
        nodes: List[Dict[str, Any]] = []
        for piece in pieces:
            if not piece:
                continue
            nodes.append({
                "type": "node",
                "data": {
                    "user_id": self_id,
                    "nickname": nickname,
                    "content": build_reply_segments(piece),
                },
            })
        return nodes

    async def _send_forward(self, context: ChatContext, text: str,
                            record: bool = True) -> None:
        """Send ``text`` as a merged-forward (chat record) message."""
        nodes = self._finalize_segments(self._build_forward_nodes(text))
        if not nodes:
            return
        self._dbg(_i18n_t("qq_adapter_1132e19185", "发送合并转发：%d 个节点，共 %d 字"), len(nodes), len(text))
        if context.message_type == "group":
            params = {"group_id": _as_id(context.group_id), "messages": nodes}
            await self._onebot.call_action_async(
                "send_group_forward_msg", params)
        else:
            params = {"user_id": _as_id(context.user_id), "messages": nodes}
            await self._onebot.call_action_async(
                "send_private_forward_msg", params)
        # 仍然把可读正文写进聊天记录，保证 WebUI 端记录完整。
        self._log_segments(context, build_reply_segments(text), record=record)

    def _flatten_rich(self, text: str) -> str:
        """Turn the assistant's rich reply blocks into QQ-friendly text.

        ``src/reply_blocks.py`` teaches the model two fenced blocks (sources /
        changed files) that the WebUI paints as cards and the CLI as panels.
        QQ is plain text, so they become short bulleted lists instead of
        arriving as literal ```Quote fences. Text without blocks is untouched.
        """
        if not text or "```" not in text:
            return text
        language = getattr(self.i18n, "language", None) or "zh-CN"
        try:
            return render_plain(text, language=language)
        except Exception as exc:  # a broken block must never drop a reply
            log.error(_i18n_t("qq_adapter_d8abf09412", "富文本块拍平失败，按原文发送: {0}", (exc)))
            return text

    # ------------------------------------------- inline @ / quote directives
    #
    # The main model may steer the outbound message itself:
    #
    #     <mention qq="123456"/>    @ that person right here (repeatable)
    #     <quote qq="123456"/>      reply to that person's latest message
    #     <quote id="987654321"/>   reply to exactly that message
    #
    # Any tag found overrides the planner's choice (`at_user_id` /
    # `quote_message_id`), which is what "直接替换成主模型的" means: the model
    # knows what it is writing, the planner only saw the input. Tags are always
    # consumed, never sent as text.

    def _inline_settings(self) -> Dict[str, Any]:
        """``reply.inline_directives`` with defaults filled in."""
        cfg = self._inline_cfg if isinstance(self._inline_cfg, dict) else {}
        return {
            "enabled": bool(cfg.get("enabled", True)),
            "mention": bool(cfg.get("allow_mention", True)),
            "quote": bool(cfg.get("allow_quote", True)),
            # @全体成员 is a different story: opt-in only, because a chatty bot
            # that can ping the whole group is a nuisance by default.
            "at_all": bool(cfg.get("allow_at_all", False)),
            "prompt": bool(cfg.get("prompt_hint", True)),
        }

    def _apply_inline_directives(self, key: str, text: str) -> tuple:
        """Consume ``<mention>`` / ``<quote>`` tags written by the main model.

        Returns ``(masked_text, used, quote_id)``. ``used`` says whether the
        model wrote *any* directive: when it did, the whole @ / quote choice
        belongs to the model and the planner's values are discarded. Mentions
        are masked as control tokens so :func:`build_reply_segments` can turn
        them back into ``at`` segments at their original position.
        """
        settings = self._inline_settings()
        if not settings["enabled"] or "<" not in (text or ""):
            return text, False, None
        tags = parse_inline_tags(text)
        if not tags:
            # 只剩半个标签（例如单独一个 </mention>）：清掉，别让它出现在群里。
            if "</" in text:
                return strip_inline_tags(text), False, None
            return text, False, None

        masked, mentions, quotes = apply_inline_tags(
            text, tags,
            mention_allowed=settings["mention"],
            quote_allowed=settings["quote"],
        )
        # @ 自己（机器人）没有意义；@全体成员 默认关闭。
        kept: List[str] = []
        for qq in mentions:
            if qq.lower() == "all":
                if settings["at_all"]:
                    kept.append(qq)
                continue
            if qq in self._self_ids:
                continue
            kept.append(qq)
        dropped = [qq for qq in mentions if qq not in kept]
        for qq in set(dropped):
            masked = masked.replace(at_placeholder(qq), "")
        if dropped:
            self._dbg(_i18n_t("qq_adapter_413eb0be03", "主模型 @ 目标被忽略: %s"), dropped)

        quote_id = self._resolve_quote_target(key, quotes[-1]) if quotes else None
        self._dbg(_i18n_t("qq_adapter_1603e72d20", "主模型内联指令: mention=%s quote=%s -> %s"),
                  kept, [tag.value for tag in quotes], quote_id)
        return masked, True, quote_id

    def _resolve_quote_target(self, key: str, tag: InlineTag) -> Optional[str]:
        """Turn a ``<quote qq="…"/>`` / ``<quote id="…"/>`` into a message id.

        ``id`` points at one exact message, ``qq`` at "the newest message that
        person sent". Both are checked against the recent transcript: OneBot
        fails the send (or quotes something unrelated) when handed an id it has
        never seen, so an unresolvable target is dropped rather than guessed.
        """
        value = str(tag.value or "").strip().lstrip("@")
        if not value:
            return None
        with self._lock:
            recent = list(self._recent.get(key, []))
        known: Dict[str, str] = {}
        latest_by_user: Dict[str, str] = {}
        for entry in recent:
            mid = str(entry.message_id or "").strip()
            if not mid or entry.system:
                continue
            known[mid] = str(entry.user_id)
            latest_by_user[str(entry.user_id)] = mid

        if tag.field in ("id", "message_id", "msg_id"):
            candidates = [value]
            if value in latest_by_user:
                candidates.append(latest_by_user[value])
        else:
            candidates = []
            if value in latest_by_user:
                candidates.append(latest_by_user[value])
            candidates.append(value)
        for candidate in candidates:
            if candidate in known:
                return candidate
        log.info(_i18n_t("qq_adapter_0343c8c527", "主模型引用了未知目标 %r（qq/id），本条回复不引用该消息"), value)
        return None

    def _marker_settings(self, seg_cfg: Dict[str, Any]) -> tuple:
        """``reply.segmentation.marker`` -> ``(enabled, text, max_segments)``.

        ``marker: "[SPLIT]"`` (a bare string) is accepted as shorthand for
        ``{enabled: true, text: "[SPLIT]"}``, so hand-written configs work.
        """
        marker_cfg = seg_cfg.get("marker", {}) if isinstance(seg_cfg, dict) else {}
        if isinstance(marker_cfg, str):
            marker_cfg = {"enabled": True, "text": marker_cfg}
        if not isinstance(marker_cfg, dict):
            marker_cfg = {}
        enabled = bool(marker_cfg.get("enabled", True))
        text = str(marker_cfg.get("text") or DEFAULT_MARKER).strip()
        try:
            max_segments = int(marker_cfg.get("max_segments", 0) or 0)
        except (TypeError, ValueError):
            max_segments = 0
        if not text:
            return False, DEFAULT_MARKER, 0
        return enabled, text, max_segments

    def _resolve_inline_sticker(self, query: str) -> Optional[tuple]:
        """Resolve an inline ``[Sticker:关键词]`` marker to ``(record, source)``.

        Matching is strict (``allow_random=False``): a marker that matches
        nothing resolves to ``None`` so the caller can drop the marker instead
        of sending an unrelated sticker from the library.
        """
        query = (query or "").strip()
        if not query:
            return None
        try:
            from plugins.stickers import store as sticker_store
        except Exception:
            return None
        record = sticker_store.pick(query=query, allow_random=False)
        if record is None:
            self._dbg(_i18n_t("qq_adapter_d56de61b9a", "内联 sticker 未匹配，跳过: {0}"),
                      query)
            return None
        source = ""
        path = sticker_store.local_path(record)
        if path is not None:
            source = str(path)
        else:
            # No local bytes (the plugin stored it behind its HTTP server).
            try:
                from plugins.stickers.config import load_config as load_sticker_cfg
                from plugins.stickers.server import sticker_url

                source = sticker_url(load_sticker_cfg(), record)
            except Exception:
                source = ""
        if not source:
            self._dbg(_i18n_t("qq_adapter_441cccdfbe", "sticker 文件丢失: {0}"),
                      record.get("id"))
            return None
        return record, source

    def _plan_inline_stickers(self, text: str) -> tuple:
        """Split ``text`` into text runs and *resolvable* sticker sends.

        Returns ``(plan, cleaned)``.  ``plan`` is ``None`` when the reply holds
        no resolvable marker: the caller then sends ``cleaned`` (markers
        removed) through the normal segmentation path, so a pile of markers that
        match nothing can never turn one reply into a burst of tiny messages.
        Otherwise ``plan`` is a list of ``("text", str)`` / ``("sticker",
        (record, source))`` items in the original order, capped at
        ``_MAX_INLINE_STICKERS`` stickers (extra markers are dropped, their
        surrounding text merged) to keep the reply from flooding the chat.

        Dropped markers are removed from the text *before* the runs are built,
        and one that owns its line takes the line break with it.  Otherwise the
        newline before and after it would survive as an empty line inside the
        neighbouring run - which is exactly the blank gap this must not leave.
        """
        spans = inline_marker_spans(text)
        if not spans:
            return None, text
        cache: Dict[str, Optional[tuple]] = {}
        dropped: List[tuple] = []
        sent = 0
        for start, end, query in spans:
            if sent >= self._MAX_INLINE_STICKERS:
                self._dbg(_i18n_t("qq_adapter_7c1d4e9a2b",
                                  "内联 sticker 超出单条回复上限，跳过: {0}"), query)
                dropped.append((start, end))
                continue
            if query not in cache:
                cache[query] = self._resolve_inline_sticker(query)
            resolved = cache[query]
            if resolved is None:
                # Dropped marker: it disappears together with its line, so the
                # text on both sides stays one run with no blank gap.
                dropped.append((start, end))
                continue
            sent += 1
        if sent == 0:
            return None, strip_inline_markers(text)

        cleaned = text
        for start, end in reversed(dropped):
            cleaned, _ = remove_marker_at(cleaned, start, end)
        cleaned = tidy_spacing(cleaned)

        plan: List[tuple] = []
        buffer: List[str] = []
        for seg in parse_inline_markers(cleaned):
            if seg.get("type") != "sticker":
                buffer.append(seg.get("content", ""))
                continue
            resolved = cache.get(seg.get("content", ""))
            if resolved is None:
                continue
            run = tidy_spacing("".join(buffer))
            buffer = []
            if run:
                plan.append(("text", run))
            plan.append(("sticker", resolved))
        run = tidy_spacing("".join(buffer))
        if run:
            plan.append(("text", run))
        if not any(kind == "sticker" for kind, _ in plan):
            return None, cleaned
        return plan, cleaned

    async def _send_sticker_record(self, context: ChatContext, resolved: tuple) -> bool:
        """Send one resolved inline sticker through the async OneBot path.

        Calling the blocking :meth:`send_sticker` here would freeze the whole
        adapter event loop for the duration of the upload.
        """
        started = time.monotonic()
        try:
            from plugins.stickers import store as sticker_store
        except Exception:
            return False
        record, source = resolved
        last_exc: Optional[Exception] = None
        for ref in self._iter_media_refs(source):
            segment = {"type": "image", "data": {"file": ref, "sub_type": 1}}
            try:
                await self._send_segments(context, [segment], record=True)
            except Exception as exc:
                last_exc = exc
                continue
            sticker_store.mark_used(record['id'])
            self._dbg(_i18n_t("qq_adapter_b6c552430c",
                              "内联 sticker 已发送: {0}（{1} ms）"),
                      record.get('id'), int((time.monotonic() - started) * 1000))
            return True
        log.error(_i18n_t("qq_adapter_24a1cc6b8e", "发送内联 sticker 失败: {0}"),
                  last_exc)
        return False

    async def _send_inline_sticker(self, context: ChatContext, query: str) -> bool:
        """Resolve and send the sticker named by an inline ``[Sticker:…]`` marker."""
        resolved = self._resolve_inline_sticker(query)
        if resolved is None:
            return False
        return await self._send_sticker_record(context, resolved)

    async def _send_reply(self, context: ChatContext, text: str,
                          at_user_id: Optional[str] = None,
                          quote_id: Optional[str] = None,
                          quote: Optional[bool] = None,
                          segment: Optional[bool] = None,
                          record: bool = True,
                          parse_stickers: bool = True,
                          smart_segment: bool = True) -> None:
        if context.message_type == "group" and self._is_muted(context.group_id):
            log.warning(_i18n_t("qq_adapter_d83ba7e9ba", "当前群处于禁言状态，跳过回复"))
            return
        # QQ has no Markdown: the assistant's ```Quote / ```Product blocks are
        # flattened into readable text before anything is forwarded/split, so a
        # card never arrives as raw backticks or gets cut mid-block.
        text = self._flatten_rich(text)
        # 主模型可以在正文里直接写 <mention>/<quote>：一旦出现就以它为准，
        # 直接替换 planner 定下的 @ / 引用目标（标签本身不会发出去）。
        text, inline_used, inline_quote = self._apply_inline_directives(
            context.key, text)
        if inline_used:
            at_user_id = None
            quote_id = inline_quote

        # Inline sticker markers: ``[Sticker:关键词]`` are resolved up front and
        # sent as separate sticker messages, with the text around them delivered
        # in between.  A marker that matches nothing is *removed* (no blank gap,
        # no extra message): when nothing resolves, the cleaned text falls
        # through to the normal segmentation path below, so a reply stuffed with
        # unusable markers stays one coherent message instead of a burst.
        if parse_stickers:
            try:
                plan, cleaned = self._plan_inline_stickers(text)
            except Exception:
                plan, cleaned = None, strip_inline_markers(text)
            if plan:
                self._dbg(_i18n_t("qq_adapter_4f2e8a9c1d", "内联 sticker 分段: {0} 段"), len(plan))
                first = True
                for kind, payload in plan:
                    if kind == "text":
                        await self._send_reply(
                            context, payload,
                            at_user_id=at_user_id if first else None,
                            quote_id=quote_id if first else None,
                            quote=quote if first else False,
                            segment=segment,
                            record=record,
                            parse_stickers=False,
                            smart_segment=smart_segment,
                        )
                    else:
                        await self._send_sticker_record(context, payload)
                    first = False
                return
            text = cleaned

        split_length = int(self._reply_cfg.get("split_length", 1200) or 1200)
        seg_cfg = self._reply_cfg.get("segmentation", {}) or {}
        marker_enabled, marker_text, marker_max = self._marker_settings(seg_cfg)

        # 显式分段标志：模型写了 [SPLIT] 就按标志切分，一条标志一条消息。
        # 它的优先级最高——既然模型明确指定了断点，就不再走智能分段，也不
        # 折叠成合并转发，更不会被 max_segments 合并掉。
        marker_chunks: Optional[List[str]] = None
        if marker_enabled:
            if segment is False:
                # 命令输出 / 错误提示必须保持单条，但控制标志本身不能漏出去。
                text = strip_marker(text, marker_text)
            else:
                marker_chunks, marked = split_by_marker(
                    text, marker_text,
                    max_length=split_length,
                    max_segments=marker_max,
                )
                if marked:
                    self._dbg(_i18n_t("qq_adapter_19959f6cd6", "按分段标志 %s 拆成 %d 段"), marker_text, len(marker_chunks))
                else:
                    marker_chunks = None

        if marker_chunks is None:
            # 长回复折叠：纯文本超过阈值时整体打包成一条合并转发消息，避免刷屏。
            # 失败（例如 OneBot 实现不支持该 action）时回退到普通分段逻辑。
            # segment=False（命令输出 / 错误提示）绝不折叠：合并转发的正文存在
            # 服务端，客户端拉不回来时整张卡片只会显示「加载失败」，而命令结果
            # 必须能直接读到，不能赌 resid 是否有效。
            if segment is not False and bool(self._forward_cfg.get("enabled", True)):
                threshold = self._forward_threshold()
                if threshold > 0 and len(text) > threshold:
                    try:
                        await self._send_forward(context, text, record=record)
                        self._gate_for(context.key).record_self_reply(time.time())
                        return
                    except Exception as exc:
                        log.error(_i18n_t("qq_adapter_2330bc0d68", "发送合并转发失败，回退为普通分段: {0}", (exc)))
            # ``segment=None`` follows the configured switch; callers can force
            # it off (e.g. command output / error notices stay a single message).
            segment_enabled = bool(seg_cfg.get("enabled", True)) if segment is None else bool(segment)
            max_segments = int(seg_cfg.get("max_segments", 3) or 3)

            chunks: Optional[List[str]] = None
            if segment_enabled and self.segmenter is not None and smart_segment:
                smart_cfg = seg_cfg.get("smart", {}) or {}
                min_length = int(smart_cfg.get("min_length", 0) or 0)
                if len(text) >= min_length:
                    try:
                        chunks = await asyncio.to_thread(
                            self.segmenter.segment, text, max_segments
                        )
                    except Exception as exc:
                        log.error(_i18n_t("qq_adapter_ba8abc250b", "智能分段失败，回退到规则分段: {0}", (exc)))
                        chunks = None
                    if chunks is not None and split_length > 0:
                        wrapped: List[str] = []
                        for chunk in chunks:
                            if len(chunk) > split_length:
                                wrapped.extend(split_text(chunk, split_length))
                            else:
                                wrapped.append(chunk)
                        chunks = [c for c in wrapped if c]

            if chunks is None:
                chunks = segment_reply(
                    text,
                    enabled=segment_enabled,
                    max_segments=max_segments,
                    max_length=split_length,
                )
        else:
            chunks = marker_chunks

        await self._deliver_chunks(
            context, chunks,
            at_user_id=at_user_id, quote_id=quote_id, quote=quote, record=record,
            # 命令输出 / 错误提示（segment=False）是排版好的整块文本，保留它
            # 自己的空行分组；普通回复里出现的空行一律折叠掉，聊天框里不该
            # 出现空行。
            tidy=segment is not False,
        )

    async def _deliver_chunks(self, context: ChatContext, chunks: List[str], *,
                              at_user_id: Optional[str] = None,
                              quote_id: Optional[str] = None,
                              quote: Optional[bool] = None,
                              record: bool = True,
                              tidy: bool = True) -> None:
        """Send ``chunks`` as consecutive messages (quote / @ on the first)."""
        if tidy:
            chunks = [tidy_message_text(chunk) for chunk in (chunks or [])]
        chunks = [c for c in (chunks or []) if c]
        if not chunks:
            return
        self._dbg(_i18n_t("qq_adapter_698cee7b00", "发送回复：%d 段，at=%s quote_id=%s"), len(chunks), at_user_id, quote_id)
        for index, chunk in enumerate(chunks):
            self._dbg(_i18n_t("qq_adapter_88b54fff77", "  第 %d 段: %r"), index + 1, chunk)
        min_interval = float(self._reply_cfg.get("min_interval", 0.8) or 0)
        quote_enabled = bool(self._reply_cfg.get("quote_reply", True)) if quote is None else bool(quote)

        for index, chunk in enumerate(chunks):
            first = index == 0
            reply_id = None
            if first:
                if quote_id:
                    reply_id = quote_id
                elif quote_enabled and context.last_message_id:
                    reply_id = context.last_message_id
                if reply_id and not _SIGNED_ID_RE.match(str(reply_id)):
                    reply_id = None
            at_qq = at_user_id if (first and context.message_type == "group") else None
            if at_qq and (str(at_qq) in self._self_ids or not str(at_qq).isdigit()):
                at_qq = None
            segments = build_reply_segments(chunk, reply_id=reply_id, at_qq=at_qq)
            try:
                await self._send_segments(context, segments, record=record)
            except Exception as exc:
                log.error(_i18n_t("qq_adapter_728397ba8a", "发送消息失败: {0}", (exc)))
                break
            self._gate_for(context.key).record_self_reply(time.time())
            if min_interval > 0 and index < len(chunks) - 1:
                await asyncio.sleep(min_interval)

    async def _send_segments(self, context: ChatContext, segments: List[Dict[str, Any]],
                             record: bool = True) -> None:
        if context.message_type == "group" and self._is_muted(context.group_id):
            log.warning(_i18n_t("qq_adapter_d50e92f131", "当前群处于禁言状态，跳过发送"))
            return
        self._dbg(_i18n_t("qq_adapter_568dd07899", "发送分段 %s: %s"), context.key,
                  json.dumps(segments, ensure_ascii=False, default=str)[:1000])
        outgoing = self._finalize_segments(segments)
        if context.message_type == "group":
            params = {"group_id": _as_id(context.group_id), "message": outgoing}
            response = await self._onebot.call_action_async("send_group_msg", params)
        else:
            params = {"user_id": _as_id(context.user_id), "message": outgoing}
            response = await self._onebot.call_action_async("send_private_msg", params)
        self._log_segments(context, outgoing, record=record,
                           sent_id=_sent_message_id(response))

    def _log_segments(self, context: ChatContext, segments: List[Dict[str, Any]],
                      record: bool = True, sent_id: str = "") -> None:
        """Record an outbound message so the WebUI transcript stays complete.

        ``record=False`` sends the message without writing it to the transcript
        (used for the ``/clear`` confirmation, which must leave no trace in the
        panel the user just cleared). ``sent_id`` is the id QQ returned for the
        sent message, stored so quotes can be traced back to it.
        """
        if not record:
            return
        parts: List[str] = []
        rich: List[Dict[str, Any]] = []
        for seg in segments or []:
            if not isinstance(seg, dict):
                continue
            seg_type = seg.get("type")
            data = seg.get("data") or {}
            if seg_type == "text":
                text_part = str(data.get("text") or "")
                parts.append(text_part)
                if text_part:
                    rich.append({"type": "text", "text": text_part})
            elif seg_type == "image":
                image_marker = media_placeholder("image")
                parts.append(image_marker)
                ref = str(data.get("file") or data.get("url")
                          or data.get("file_id") or "")
                rich.append({"type": "image", "ref": ref})
            elif seg_type == "file":
                name = str(data.get("name") or media_label("file"))
                parts.append(media_file_named(name))
                rich.append({"type": "file", "name": name})
            elif seg_type == "face":
                face_marker = media_placeholder("face")
                parts.append(face_marker)
                rich.append({"type": "text", "text": face_marker})
            elif seg_type in ("mface", "emoji"):
                name = str(data.get("summary") or data.get("name") or "")
                parts.append(media_emoji_named(name) if name
                             else media_placeholder("emoji"))
                rich.append({
                    "type": "emoji",
                    "ref": str(data.get("url") or ""),
                    "name": name,
                })
            elif seg_type == "at":
                qq = str(data.get("qq", ""))
                parts.append(f"@{qq}")
                rich.append({"type": "at", "qq": qq})
            else:
                parts.append(f"[{seg_type}]")
                rich.append({"type": "text", "text": f"[{seg_type}]"})
        text = "".join(parts).strip()
        if not text:
            return
        target = context.group_id if context.message_type == "group" else context.user_id
        with self._lock:
            self_id = next(iter(self._self_ids), "")
        mid = chatlog.record_message(context.message_type, target, role="assistant",
                                     content=text, user_id=self_id, segments=rich,
                                     message_id=sent_id)
        if rich:
            self._schedule_media_persist(context.key, mid, rich)

    # ------------------------------------------------------------- outbound sync

    def send_text(self, chat: ChatContext, text: str) -> bool:
        """Synchronous send used by QQ tools (called from agent threads)."""
        if chat.message_type == "group" and self._is_muted(chat.group_id):
            return False
        text = self._flatten_rich(text)
        # 工具发送同样支持主模型内联指令：<mention>/<quote> 会被换成真正的
        # @ 段 / 引用，标签本身不会出现在聊天里。
        text, inline_used, inline_quote = self._apply_inline_directives(
            chat.key, text)
        # 工具发送不解析表情标记，但绝不能把 ``[Sticker:…]`` 原样发出去。
        text = strip_inline_markers(text)
        # 工具发送同样支持显式分段标志：标记本身不发送，按标记拆成多条。
        split_length = int(self._reply_cfg.get("split_length", 1200) or 1200)
        marker_enabled, marker_text, marker_max = self._marker_settings(
            self._reply_cfg.get("segmentation", {}) or {}
        )
        chunks = [text]
        if marker_enabled:
            marker_chunks, marked = split_by_marker(
                text, marker_text,
                max_length=split_length,
                max_segments=marker_max,
            )
            if marked:
                chunks = marker_chunks
        chunks = [tidy_message_text(chunk) for chunk in chunks]
        chunks = [chunk for chunk in chunks if chunk]
        if not chunks:
            return False
        try:
            for index, chunk in enumerate(chunks):
                reply_id = inline_quote if (inline_used and index == 0) else None
                segments = self._finalize_segments(
                    build_reply_segments(chunk, reply_id=reply_id))
                if chat.message_type == "group":
                    response = self._onebot.call_action(
                        "send_group_msg",
                        {"group_id": _as_id(chat.group_id), "message": segments})
                else:
                    response = self._onebot.call_action(
                        "send_private_msg",
                        {"user_id": _as_id(chat.user_id), "message": segments})
                self._log_segments(chat, segments, sent_id=_sent_message_id(response))
            self._gate_for(chat.key).record_self_reply(time.time())
            return True
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_9fa106ff6b", "工具发送文本失败: {0}", (exc)))
            return False

    def _dispatch_segments(self, chat: ChatContext, segments: List[Dict[str, Any]]) -> bool:
        """Send segments to OneBot, letting failures propagate to the caller."""
        outgoing = self._finalize_segments(segments)
        if chat.message_type == "group":
            response = self._onebot.call_action(
                "send_group_msg",
                {"group_id": _as_id(chat.group_id), "message": outgoing})
        else:
            response = self._onebot.call_action(
                "send_private_msg",
                {"user_id": _as_id(chat.user_id), "message": outgoing})
        self._log_segments(chat, outgoing, sent_id=_sent_message_id(response))
        return True

    def send_segments(self, chat: ChatContext, segments: List[Dict[str, Any]],
                      *, quiet: bool = False) -> bool:
        """Send ``segments`` synchronously (public API for other plugins).

        ``quiet`` is for the *first* attempt of a caller that will retry with
        another form: a local path the OneBot host cannot see fails with
        ``retcode=1200 路径不存在`` and the base64 retry right after it succeeds,
        so logging that attempt as a failure only scares whoever reads the log.
        """
        if chat.message_type == "group" and self._is_muted(chat.group_id):
            return False
        try:
            return self._dispatch_segments(chat, segments)
        except Exception as exc:
            if quiet:
                log.warning(_i18n_t("qq_adapter_5f1c8d3a7e",
                                    "工具发送尝试失败（将换一种形式重试）: {0}", (exc)))
            else:
                log.error(_i18n_t("qq_adapter_e967135fcd", "工具发送失败: {0}", (exc)))
            return False

    # -------------------------------------------------------- outgoing media
    #
    # A local file can only be sent by OneBot when the bot framework shares the
    # same filesystem. With a remote NapCat/SnowLuma (e.g. ``ws://10.0.0.2``)
    # the ``file://`` path is resolved on the *bot* host and fails with ENOENT,
    # so we inline the bytes as ``base64://`` instead. ``media.mode`` controls
    # this; ``auto`` picks base64 only when the endpoint is not local.

    def _media_mode(self) -> str:
        mode = str(self._media_cfg.get("mode", "auto")).strip().lower()
        return mode if mode in ("auto", "path", "base64") else "auto"

    def _base64_limit_bytes(self) -> int:
        try:
            value = float(self._media_cfg.get("max_base64_mb", 0) or 0)
        except (TypeError, ValueError):
            value = 0
        return int(value * 1024 * 1024) if value > 0 else 0

    def _onebot_is_remote(self) -> bool:
        """Whether the OneBot peer runs on a different filesystem than us."""
        mode = str(self._config_conn.get("mode", "forward")).lower()
        if mode == "reverse":
            host = str(self._config_conn.get("listen_host", "0.0.0.0")).lower()
            return host not in ("127.0.0.1", "localhost", "::1")
        host = (urlsplit(str(self._config_conn.get("url", ""))).hostname or "").lower()
        return host not in _local_hosts()

    def _local_path_for(self, value: str) -> Optional[Path]:
        value = (value or "").strip()
        if value.startswith("file://"):
            candidate = urlsplit(value).path
        elif value.startswith(("/", "~")) or (os.name == "nt" and len(value) > 1 and value[1] == ":"):
            candidate = value
        else:
            candidate = value
        try:
            path = Path(candidate).expanduser()
        except Exception:
            return None
        return path if path.is_file() else None

    def _to_base64_uri(self, path: Path) -> Optional[str]:
        limit = self._base64_limit_bytes()
        try:
            size = path.stat().st_size
        except OSError:
            return None
        if limit and size > limit:
            log.warning(_i18n_t("qq_adapter_5bc5f3c996", "文件超过 base64 上限 (%s > %s 字节): %s"), size, limit, path.name)
            return None
        try:
            raw = path.read_bytes()
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_f1e691b885", "读取文件失败，无法转 base64: {0}: {1}", (path.name), (exc)))
            return None
        return "base64://" + base64.b64encode(raw).decode("ascii")

    def _iter_media_refs(self, value: str) -> "Iterator[str]":
        """Yield OneBot ``file`` refs to try, best first, for a URL/path input.

        The base64 form is generated lazily: under ``auto`` a local endpoint is
        tried as a ``file://`` path first, and only when that fails (e.g. the
        bot runs in a container without this mount) do we read and inline it.
        """
        value = (value or "").strip()
        if not value:
            return
        if value.startswith(("http://", "https://", "base64://", "data:")):
            yield value
            return
        path = self._local_path_for(value)
        if path is None:
            yield value
            return
        path_ref = path.as_uri()
        mode = self._media_mode()
        if mode == "path":
            yield path_ref
            return
        if mode == "base64" or self._onebot_is_remote():
            inline = self._to_base64_uri(path)
            if inline:
                yield inline
            yield path_ref
            return
        # auto + local endpoint: path first, base64 only if that path fails.
        yield path_ref
        inline = self._to_base64_uri(path)
        if inline:
            yield inline

    def send_image(self, chat: ChatContext, image: str, name: Optional[str] = None,
                   sub_type: Optional[int] = None) -> bool:
        """Send one image to a QQ chat (public API for other plugins).

        ``sub_type=1`` marks the image as a QQ sticker / 动画表情 (表情包) instead
        of an ordinary picture. NapCat/Lagrange read ``sub_type`` while
        LLOneBot reads ``subType``; :attr:`_dialect` adds the spelling the
        connected implementation expects, so it renders as a real sticker.
        """
        raw = str(image or "").strip()
        if not raw:
            return False
        if chat.message_type == "group" and self._is_muted(chat.group_id):
            return False
        last_exc: Optional[Exception] = None
        for ref in self._iter_media_refs(raw):
            data: Dict[str, Any] = {"file": ref}
            if name:
                data["name"] = str(name)
            if sub_type is not None:
                data["sub_type"] = int(sub_type)
            try:
                self._dispatch_segments(chat, [{"type": "image", "data": data}])
                return True
            except Exception as exc:
                last_exc = exc
        log.error(_i18n_t("qq_adapter_592adbef6b", "图片发送失败: {0}", (last_exc)))
        return False

    def send_sticker(self, chat: ChatContext, image: str,
                     name: Optional[str] = None) -> bool:
        """Send one sticker / 表情包 (an image with the implementation's
        sticker flag).

        Works with NapCat/Lagrange and LLOneBot; the client downloads ``image``
        and relays it as QQ's 动画表情. LLOneBot needs ``subType`` instead of
        ``sub_type``, which :meth:`_finalize_segments` handles.
        """
        return self.send_image(chat, image, name=name, sub_type=1)

    def send_face(self, chat: ChatContext, emoji_id: Any,
                  sub_type: Optional[int] = None) -> bool:
        """Send a QQ system face (普通表情 / 超级表情) to a QQ chat."""
        return self.send_segments(
            chat, [self._dialect.face_segment(emoji_id, sub_type=sub_type)])

    def send_mface(self, chat: ChatContext, mface: Dict[str, Any]) -> bool:
        """Send a market face / 商城表情, falling back to a sticker image.

        LLOneBot/NapCat need the original ``emoji_id``, ``emoji_package_id`` and
        ``key`` to reproduce a market face. When a received message carried that
        metadata we send an ``mface`` segment; otherwise (e.g. an ordinary GIF
        URL) we send it as a QQ sticker image instead.
        """
        cleaned = dict(mface or {})
        segment = self._dialect.mface_segment(cleaned)
        if segment is not None:
            return self.send_segments(chat, [segment])
        url = str(cleaned.get("url") or "").strip()
        if url:
            return self.send_sticker(chat, url, name=str(cleaned.get("summary") or ""))
        return False

    def send_file(self, chat: ChatContext, file: str, name: Optional[str] = None) -> bool:
        """Send one file to a QQ chat (public API for other plugins).

        Tries the dedicated upload actions first, then falls back to a ``file``
        message segment. Local files are handed to the bot as base64 when it
        runs on another host (see :meth:`send_image`).
        """
        raw = str(file or "").strip()
        if not raw:
            return False
        if chat.message_type == "group" and self._is_muted(chat.group_id):
            return False
        display = str(name or "").strip() or _basename(raw)
        last_exc: Optional[Exception] = None
        for ref in self._iter_media_refs(raw):
            if chat.message_type == "group":
                action = "upload_group_file"
                params = {"group_id": _as_id(chat.group_id), "file": ref, "name": display}
            else:
                action = "upload_private_file"
                params = {"user_id": _as_id(chat.user_id), "file": ref, "name": display}
            try:
                self._onebot.call_action(action, params)
                return True
            except Exception as exc:
                last_exc = exc
            segment_ref = ref
            if not ref.startswith(("http://", "https://", "base64://", "data:")):
                path = self._local_path_for(ref)
                if path is not None:
                    segment_ref = path.as_uri()
            try:
                self._dispatch_segments(
                    chat, [{"type": "file", "data": {"file": segment_ref, "name": display}}])
                return True
            except Exception as exc:
                last_exc = exc
        log.error(_i18n_t("qq_adapter_c08d0a53c3", "文件发送失败: {0}", (last_exc)))
        return False

    def send_video(self, chat: ChatContext, video: str, name: Optional[str] = None) -> bool:
        """Send one video to a QQ chat (public API for other plugins).

        Mirrors :meth:`send_image`: local files are inlined as base64 when the
        OneBot host is remote, and a ``video`` segment is used so NapCat /
        LLOneBot / Lagrange render it as a real video bubble.
        """
        raw = str(video or "").strip()
        if not raw:
            return False
        if chat.message_type == "group" and self._is_muted(chat.group_id):
            return False
        display = str(name or "").strip() or _basename(raw)
        last_exc: Optional[Exception] = None
        for ref in self._iter_media_refs(raw):
            try:
                self._dispatch_segments(
                    chat, [{"type": "video", "data": {"file": ref, "name": display}}])
                return True
            except Exception as exc:
                last_exc = exc
        log.error(_i18n_t("qq_adapter_9ff135782c", "视频发送失败: {0}", (last_exc)))
        return False

    def send_voice(self, chat: ChatContext, voice: str, name: Optional[str] = None) -> bool:
        """Send one voice / 语音 message (public API for other plugins)."""
        raw = str(voice or "").strip()
        if not raw:
            return False
        if chat.message_type == "group" and self._is_muted(chat.group_id):
            return False
        last_exc: Optional[Exception] = None
        for ref in self._iter_media_refs(raw):
            try:
                self._dispatch_segments(
                    chat, [{"type": "record", "data": {"file": ref}}])
                return True
            except Exception as exc:
                last_exc = exc
        log.error(_i18n_t("qq_adapter_91a67e0075", "语音发送失败: {0}", (last_exc)))
        return False

    def send_json(self, chat: ChatContext, data: Any) -> bool:
        """Send a JSON card / 卡片消息 (public API for other plugins).

        ``data`` may be a dict (serialized here) or an already-serialized JSON
        string, e.g. a ``com.tencent.structmsg`` share card.
        """
        if isinstance(data, dict):
            payload = json.dumps(data, ensure_ascii=False)
        else:
            payload = str(data or "").strip()
        if not payload:
            return False
        try:
            return self._dispatch_segments(
                chat, [{"type": "json", "data": {"data": payload}}])
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_40097cd7dd", "卡片消息发送失败: {0}", (exc)))
            return False

    def send_music(self, chat: ChatContext, music_type: str, title: str,
                   artist: str = "", jump_url: str = "", music_url: str = "",
                   pic: str = "") -> bool:
        """Send a music card (public API for other plugins).

        ``music_type`` ``custom`` builds the card from ``title`` / ``artist`` /
        ``jump_url`` / ``music_url`` / ``pic``; the platform shortcuts
        ``qq`` / ``163`` / ``xm`` only need ``title`` (song id or keyword).
        """
        seg_type = str(music_type or "custom").strip().lower() or "custom"
        data: Dict[str, Any] = {"type": seg_type}
        if seg_type == "custom":
            if not str(title or "").strip() or not str(jump_url or "").strip():
                log.warning("send_music: custom 音乐卡片需要 title 与 jump_url")
                return False
            data.update({
                "title": str(title),
                "artist": str(artist or ""),
                "jump_url": str(jump_url),
                "music_url": str(music_url or ""),
                "pic": str(pic or ""),
            })
        else:
            data["id"] = str(title or "")
        try:
            return self._dispatch_segments(chat, [{"type": "music", "data": data}])
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_dd274d839d", "音乐卡片发送失败: {0}", (exc)))
            return False

    def send_share(self, chat: ChatContext, url: str, title: str,
                   content: str = "", image: str = "") -> bool:
        """Send a link-share card (public API for other plugins)."""
        url = str(url or "").strip()
        title = str(title or "").strip()
        if not url or not title:
            log.warning("send_share: 需要 url 与 title")
            return False
        data: Dict[str, Any] = {"url": url, "title": title}
        if str(content or "").strip():
            data["content"] = str(content)
        if str(image or "").strip():
            data["image"] = str(image)
        try:
            return self._dispatch_segments(chat, [{"type": "share", "data": data}])
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_b6c84dc2a9", "链接分享发送失败: {0}", (exc)))
            return False

    def send_location(self, chat: ChatContext, lat: str, lon: str,
                      title: str = "", address: str = "") -> bool:
        """Send a location card (public API for other plugins)."""
        data: Dict[str, Any] = {
            "lat": str(lat or ""), "lon": str(lon or ""),
            "title": str(title or ""), "address": str(address or ""),
        }
        try:
            return self._dispatch_segments(chat, [{"type": "location", "data": data}])
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_b215031157", "位置消息发送失败: {0}", (exc)))
            return False

    def send_contact(self, chat: ChatContext, contact_type: str, contact_id: str) -> bool:
        """Send a friend/group contact card (public API for other plugins).

        ``contact_type`` is ``qq`` (好友名片) or ``group`` (群名片).
        """
        seg_type = str(contact_type or "qq").strip().lower()
        if seg_type not in ("qq", "group"):
            log.warning("send_contact: contact_type 仅支持 qq / group")
            return False
        data: Dict[str, Any] = {"type": seg_type}
        if seg_type == "group":
            data["group_id"] = _as_id(contact_id)
        else:
            data["qq"] = _as_id(contact_id)
        try:
            return self._dispatch_segments(chat, [{"type": "contact", "data": data}])
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_5c0b4ea98c", "名片发送失败: {0}", (exc)))
            return False

    @staticmethod
    def current_chat() -> Optional[ChatContext]:
        """The QQ chat handled by the current agent turn, if any.

        Other plugins call this from inside a tool to learn whether the turn is
        running on QQ (and where to send).
        """
        return _CURRENT_CHAT.get()

    def _emit_media_event(self, msg: InboundMessage) -> None:
        """Notify observers about inbound media via the ``qq:media`` hook."""
        hook = self._hook_manager
        if hook is None:
            return
        parsed = msg.parsed
        images = list(parsed.images)
        emojis = list(parsed.emojis)
        files = [dict(f) for f in parsed.files]
        records = [dict(r) for r in getattr(parsed, "records", [])]
        videos = [dict(v) for v in getattr(parsed, "videos", [])]
        if not (images or emojis or files or records or videos):
            return
        payload: Dict[str, Any] = {
            "platform": "qq",
            "chat_key": msg.key,
            "message_type": msg.message_type,
            "group_id": msg.group_id,
            "user_id": msg.user_id,
            "sender": msg.display_name,
            "message_id": msg.message_id,
            "timestamp": msg.timestamp,
            "text": parsed.text,
            "images": images,
            "emojis": emojis,
            "files": files,
            "records": records,
            "videos": videos,
            # 统一入口，方便多模态插件不必理解 OneBot 的字段差异。
            # local_path 只有在本机缓存成功后才有值；source 保留可下载来源。
            "media": ([dict(item, kind="audio", source=self._media_source(item))
                       for item in records] +
                      [dict(item, kind="video", source=self._media_source(item))
                       for item in videos]),
            "faces": list(parsed.face_ids),
            # Market-face metadata (emoji_id / package / key) when the
            # implementation reports it; observers may use it to re-send the
            # original 商城表情 instead of downloading the preview GIF.
            "mfaces": [dict(m) for m in getattr(parsed, "mfaces", [])],
        }
        try:
            hook.emit("qq:media", media=payload)
        except Exception:
            pass

    # ---------------------------------------------------------- media cache

    @staticmethod
    def _media_source(item: Dict[str, Any]) -> str:
        """Best currently known readable source for an audio/video item.

        A verified local cache wins. Otherwise retain the original URL/path/id;
        consumers can tell whether it is really local by checking local_path.
        """
        local = str(item.get("local_path") or "").strip()
        if local and os.path.isfile(local):
            return local
        for key in ("url", "path", "ref", "file", "file_id", "id"):
            value = str(item.get(key) or "").strip()
            if value:
                return value
        return ""

    def _cache_av_path(self, item: Dict[str, Any], path: Any) -> str:
        """Record an absolute, existing local media path on *item*."""
        try:
            local = str(Path(path).expanduser().resolve())
        except (OSError, TypeError, ValueError):
            return ""
        if not os.path.isfile(local):
            return ""
        item["local_path"] = local
        with self._lock:
            for key in ("ref", "url", "path", "file", "file_id", "id"):
                ref = str(item.get(key) or "").strip()
                if ref:
                    self._av_local_files[ref] = local
        return local

    def _schedule_media_persist(self, key: str, mid: str,
                                segments: List[Dict[str, Any]],
                                records: Optional[List[Dict[str, Any]]] = None) -> None:
        """Persist inbound images / stickers / voices so the WebUI can render them.

        Downloads run off the event loop; when done the stored transcript is
        patched with the cached file name so the panel serves a stable local
        copy instead of an expiring QQ CDN URL. Voice records are additionally
        decoded from SILK to WAV (when the voice_recognition plugin is present)
        so a plain browser ``<audio>`` element can play them.
        """
        if not key or not mid:
            return
        loop = self._onebot.loop
        if loop is None or not loop.is_running():
            return
        try:
            asyncio.run_coroutine_threadsafe(
                self._persist_chat_media(key, mid, segments, records), loop)
        except Exception:
            pass

    async def _persist_media_segments(self, segments: List[Dict[str, Any]]) -> None:
        """Eagerly cache all media below ``segments``; no vision/limit gating.

        Segment ``file`` fields are patched with the local filename in place so
        the transcript/panel can use the same objects. Failures are logged but
        never block message delivery.
        """
        targets = self._walk_media_segments(segments)
        groups: Dict[str, List[tuple]] = {}
        for path, item in targets:
            data = item.get("data") if isinstance(item.get("data"), dict) else item
            if data.get("file") and "data" not in item:
                continue
            ref = str(data.get("ref") or data.get("url") or
                      data.get("path") or "").strip()
            # Raw OneBot image segments may only expose ``file`` as the URL;
            # for file segments it is instead a platform file id, not a URL.
            if (not ref and item.get("type") in ("image", "emoji")):
                ref = str(data.get("file") or "").strip()
            if not ref:
                continue
            groups.setdefault(ref, []).append((path, item))
        if not groups:
            return
        loop = asyncio.get_running_loop()
        semaphore = asyncio.Semaphore(4)

        def _download(ref: str, item: Dict[str, Any]) -> Optional[str]:
            if item.get("type") == "record":
                path = self._save_voice_file(ref, seconds=item.get("seconds"))
                return str(path) if path else None
            saved = attachments.save_ref(
                ref, str(item.get("name") or
                         (item.get("data") or {}).get("name") or ""))
            return str(saved) if saved else None

        async def _save(ref: str, items: List[tuple]) -> None:
            async with semaphore:
                try:
                    if items[0][1].get("type") == "record":
                        saved = await loop.run_in_executor(
                            None, _download, ref, items[0][1])
                    else:
                        original = items[0][1]
                        data = (original.get("data") if isinstance(
                            original.get("data"), dict) else original)
                        saved = await loop.run_in_executor(
                            None, self._persist_image, ref,
                            str(data.get("name") or ""))
                except Exception as exc:
                    log.warning(_i18n_t("qq_adapter_cb46a430af", "入站附件下载异常: %s: %s"), str(ref)[:80], exc)
                    saved = None
            if saved is None:
                log.warning(_i18n_t("qq_adapter_7f61b2c505", "入站附件下载失败（原始地址可能已过期）: %s"), str(ref)[:80])
                return
            name = Path(saved).name
            for _path, item in items:
                target = item.get("data") if isinstance(item.get("data"), dict) else item
                if item.get("type") in ("record", "video"):
                    local = self._cache_av_path(item, saved)
                    if local:
                        item["local_path"] = local
                if target is not item:
                    # Raw OneBot segments are only downloaded here. Patching
                    # their ``file`` would replace the URL used as the stable
                    # image/description cache key on the next parse.
                    continue
                target["file"] = name

        await asyncio.gather(*(_save(ref, items) for ref, items in groups.items()))

    async def _persist_message_media(self, msg: InboundMessage) -> None:
        """Cache message media and expose verified absolute AV paths.

        This runs before ``qq:media`` is emitted. A multimodal observer can
        therefore open ``records[*].local_path`` / ``videos[*].local_path``
        directly instead of racing a later panel-only download.
        """
        await self._persist_media_segments(msg.parsed.segments)
        records = getattr(msg.parsed, "records", None) or []
        voice_items = [dict(r, type="record") for r in records if isinstance(r, dict)]
        if voice_items:
            await self._persist_media_segments(voice_items)
            by_ref = {str(r.get("ref") or ""): r for r in records
                      if isinstance(r, dict)}
            for item in voice_items:
                original = by_ref.get(str(item.get("ref") or ""))
                if original is not None and item.get("file"):
                    original["file"] = item["file"]
            for segment in msg.parsed.segments:
                data = segment.get("data") or {}
                ref = str(data.get("url") or data.get("path") or
                          data.get("file") or "")
                original = by_ref.get(ref)
                if original is not None and original.get("file"):
                    data["file"] = original["file"]
        await self._persist_av_metadata(
            msg.parsed, group_id=msg.group_id, message_type=msg.message_type)
        # Raw OneBot segments are deliberately not given a ``file`` field by
        # the generic downloader (it is the stable ref on the next parse).
        # Propagate the verified cache separately for rich panel segments.
        for kind, items in (("record", records),
                            ("video", getattr(msg.parsed, "videos", []) or [])):
            by_ref: Dict[str, Dict[str, Any]] = {}
            for item in items:
                if not isinstance(item, dict):
                    continue
                for key in ("ref", "url", "path", "file", "file_id", "id"):
                    ref = str(item.get(key) or "").strip()
                    if ref:
                        by_ref.setdefault(ref, item)
            for segment in msg.parsed.segments:
                if str(segment.get("type") or "") not in (
                        ("record", "voice") if kind == "record" else ("video",)):
                    continue
                data = segment.get("data") or {}
                original = None
                for key in ("url", "path", "file", "file_id", "id"):
                    original = by_ref.get(str(data.get(key) or "").strip())
                    if original is not None:
                        break
                if original is None:
                    continue
                if original.get("local_path"):
                    data["local_path"] = original["local_path"]
                if kind == "record" and original.get("file"):
                    data["file"] = original["file"]
        if msg.quoted is not None:
            await self._persist_media_segments(
                [{"type": "image", "ref": ref} for ref in msg.quoted.images])
        if msg.forward_cards:
            await self._persist_media_segments(msg.forward_cards)

    async def _persist_av_metadata(self, parsed: ParsedMessage,
                                   group_id: str = "",
                                   message_type: str = "") -> None:
        """Download top-level voice/video refs and fill ``local_path``.

        ``attachments.save_ref`` supports HTTP(S), file URIs, data URIs and
        local paths. Bare OneBot ids are resolved through get_file / group or
        private file URL actions when the implementation supports them.
        """
        loop = asyncio.get_running_loop()
        for kind, items in (("record", getattr(parsed, "records", []) or []),
                            ("video", getattr(parsed, "videos", []) or [])):
            if kind == "record" and not hasattr(self, "_voice_file_cache"):
                self._voice_file_cache = {}
            for item in items:
                if not isinstance(item, dict):
                    continue
                existing = str(item.get("local_path") or "").strip()
                if existing and os.path.isfile(existing):
                    continue
                source = ""
                with self._lock:
                    for key in ("ref", "url", "path", "file", "file_id", "id"):
                        ref = str(item.get(key) or "").strip()
                        cached = self._av_local_files.get(ref, "")
                        if cached and os.path.isfile(cached):
                            source = cached
                            break
                if source:
                    self._cache_av_path(item, source)
                    continue
                for key in ("url", "path", "ref"):
                    candidate = str(item.get(key) or "").strip()
                    if candidate and self._is_fetchable_record_ref(candidate):
                        source = candidate
                        break
                if not source:
                    try:
                        source = await self._resolve_av_source(
                            item, group_id=group_id, message_type=message_type)
                    except Exception as exc:
                        self._dbg("解析入站媒体下载地址失败: %s", exc)
                        source = ""
                if not source:
                    continue
                try:
                    if kind == "record":
                        saved = await loop.run_in_executor(
                            None, self._save_voice_file, source,
                            str(item.get("ref") or ""), item.get("seconds"))
                    else:
                        saved = await loop.run_in_executor(
                            None, self._persist_image, source,
                            str(item.get("name") or ""))
                except Exception as exc:
                    self._dbg("缓存入站%s失败: %s",
                              "语音" if kind == "record" else "视频", exc)
                    saved = None
                if saved:
                    local = self._cache_av_path(item, saved)
                    if local:
                        # ``file`` remains a basename for the panel; the full
                        # path is deliberately kept separately in local_path.
                        item["file"] = Path(local).name

    async def _resolve_av_source(self, item: Dict[str, Any], group_id: str = "",
                                 message_type: str = "") -> str:
        """Resolve a bare OneBot audio/video id to a readable URL or path."""
        candidates: List[str] = []
        for key in ("file_id", "file", "id", "ref"):
            value = str(item.get(key) or "").strip()
            if value and value not in candidates:
                candidates.append(value)
        actions: List[tuple] = []
        for value in candidates:
            actions.extend((("get_file", {"file_id": value}),
                            ("get_file", {"file": value})))
        if group_id:
            gid: Any = int(group_id) if str(group_id).isdigit() else group_id
            for value in candidates:
                actions.append(("get_group_file_url",
                                {"group_id": gid, "file_id": value}))
        elif message_type == "private":
            for value in candidates:
                actions.append(("get_private_file_url", {"file_id": value}))
        for action, params in actions:
            try:
                resp = await self._onebot.call_action_async(action, params)
            except Exception:
                continue
            data = resp.get("data") if isinstance(resp, dict) else None
            if isinstance(data, str):
                data = {"url": data}
            if not isinstance(data, dict):
                continue
            for key in ("url", "file", "path"):
                value = str(data.get(key) or "").strip()
                if value and self._is_fetchable_record_ref(value):
                    return value
        return ""

    @staticmethod
    def _walk_media_segments(
        segments: List[Any],
        prefix: tuple = ("segments",),
        depth: int = 0,
    ) -> List[tuple]:
        """Collect ``(path, segment)`` for every image/emoji in a segment tree.

        Merged-forward ("chat record") cards keep their nodes under
        ``nodes[i].segments``, and a chat record can contain further chat
        records, so plain shallow iteration missed every image inside a
        forward - the panel then had only the expiring QQ CDN URL to show.
        ``path`` is what :func:`chatlog.update_path` expects.
        """
        found: List[tuple] = []
        if depth > 10 or not isinstance(segments, list):
            return found
        for index, item in enumerate(segments):
            if not isinstance(item, dict):
                continue
            path = prefix + (index,)
            seg_type = item.get("type")
            if seg_type in ("image", "emoji", "file", "video"):
                found.append((path, item))
                continue
            data = item.get("data") if isinstance(item.get("data"), dict) else item
            nodes = data.get("nodes")
            if seg_type == "forward" and isinstance(nodes, list):
                for node_index, node in enumerate(nodes):
                    if not isinstance(node, dict):
                        continue
                    found.extend(QQAdapter._walk_media_segments(
                        node.get("segments"),
                        path + ("nodes", node_index, "segments"),
                        depth + 1,
                    ))
        return found

    async def _persist_chat_media(self, key: str, mid: str,
                                  segments: List[Dict[str, Any]],
                                  records: Optional[List[Dict[str, Any]]] = None) -> None:
        if not key or not mid:
            return
        loop = asyncio.get_running_loop()
        record_by_ref: Dict[str, Dict[str, Any]] = {}
        for record in records or []:
            if not isinstance(record, dict):
                continue
            for candidate in (record.get("ref"), record.get("url"),
                              record.get("path"), record.get("file"),
                              record.get("file_id"), record.get("id")):
                value = str(candidate or "").strip()
                if value:
                    record_by_ref.setdefault(value, record)

        # Voice bubbles only exist at the top level (records inside a chat
        # record are rendered as a plain [语音] placeholder).
        for index, item in enumerate(segments):
            if str(item.get("type")) == "record":
                await self._persist_voice_segment(
                    key, mid, index, item, record_by_ref, loop)

        await self._persist_media_segments(segments)
        if records:
            await self._persist_media_segments(records)

    async def _persist_voice_segment(self, key: str, mid: str, index: int,
                                     item: Dict[str, Any],
                                     record_by_ref: Dict[str, Dict[str, Any]],
                                     loop: Any) -> None:
        """Download + persist one voice segment as a browser-playable file."""
        if item.get("file"):
            return
        ref = str(item.get("ref") or "").strip()
        source = ref if self._is_fetchable_record_ref(ref) else ""
        if not source:
            record = record_by_ref.get(ref)
            if record is not None:
                try:
                    source = await self._resolve_record_ref(record)
                except Exception:
                    source = ""
        if not source:
            return
        try:
            path = await loop.run_in_executor(
                None, self._save_voice_file, source, ref, item.get("seconds"))
        except Exception:
            path = None
        if path is not None:
            fields: Dict[str, Any] = {"file": Path(path).name}
            record = record_by_ref.get(ref)
            local = self._cache_av_path(record if record is not None else item, path)
            if local:
                fields["local_path"] = local
                item["local_path"] = local
            # Some OneBot implementations omit the duration (LLOneBot sends 0),
            # which leaves the panel bubble without a length. Now that the audio
            # is decoded locally we can measure it.
            if not item.get("seconds"):
                seconds = self._audio_seconds(path)
                if seconds:
                    fields["seconds"] = seconds
            chatlog.update_segment(key, mid, index, **fields)

    @staticmethod
    def _audio_seconds(path: Path) -> int:
        try:
            import wave
            with wave.open(str(path), "rb") as fh:
                rate = fh.getframerate() or 0
                if rate:
                    return int(round(fh.getnframes() / rate))
        except Exception:
            pass
        return 0

    # Extensions we are willing to hand a browser as an audio source.
    _AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus",
                   ".amr", ".silk", ".flac", ".webm", ".mp4"}

    def _save_voice_file(self, source: str, ref: str = "",
                         seconds: Any = None) -> Optional[Path]:
        """Read a voice ref and store it under the shared uploads dir.

        QQ voices are SILK v3, which browsers cannot play, so when the
        ``voice_recognition`` plugin is available its decoder is reused to turn
        the audio into WAV first. Returns the local path (or None on failure).
        """
        with self._lock:
            cached = getattr(self, "_voice_file_cache", {}).get(source, "")
        if cached and os.path.isfile(cached):
            return Path(cached)
        data: Optional[bytes] = None
        filename = ""
        try:
            from plugins.voice_recognition.asr import normalize_audio, read_source
            data, filename = read_source(source)
            data, filename = normalize_audio(data or b"", filename)
        except Exception:
            data = None
        if not data:
            try:
                loaded = self._read_audio_ref(source)
            except Exception:
                loaded = None
            if not loaded:
                return None
            data, filename = loaded
        if not data:
            return None
        ext = Path(str(filename or "")).suffix.lower()
        if ext not in self._AUDIO_EXTS:
            ext = self._sniff_audio_ext(data)
        try:
            target = attachments.ensure_uploads_dir() / f"voice_{uuid.uuid4().hex}{ext}"
            target.write_bytes(data)
        except Exception:
            return None
        with self._lock:
            if not hasattr(self, "_voice_file_cache"):
                self._voice_file_cache = {}
            self._voice_file_cache[source] = str(target)
        return target

    @staticmethod
    def _read_audio_ref(ref: str) -> Optional[Any]:
        """Fallback reader for audio refs (http / file / data URI / local path)."""
        import requests
        value = str(ref or "").strip()
        if not value:
            return None
        if value.startswith("data:"):
            header, _, payload = value.partition(",")
            try:
                raw = base64.b64decode(payload, validate=False)
            except Exception:
                return None
            ctype = header[5:].split(";")[0].strip()
            ext = mimetypes.guess_extension(ctype) or ""
            return raw, "voice" + ext
        if value.startswith("file://"):
            value = urlsplit(value).path
        if value.startswith(("http://", "https://")):
            # 优先用语音插件的下载逻辑：腾讯链接带 format=amr 时服务端会把原始
            # SILK 转码成 8kHz/5.15kbps 的 AMR-NB，去掉参数才拿得到原始音频。
            try:
                from plugins.voice_recognition.asr import fetch_audio
                return fetch_audio(value)
            except Exception:
                pass
            resp = requests.get(value, timeout=60)
            resp.raise_for_status()
            name = Path(urlsplit(value).path).name or "voice"
            return resp.content, name
        path = Path(value).expanduser()
        if path.is_file():
            return path.read_bytes(), path.name
        return None

    @staticmethod
    def _sniff_audio_ext(data: bytes) -> str:
        head = bytes((data or b"")[:16])
        if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
            return ".wav"
        if head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
            return ".mp3"
        if head.startswith(b"OggS"):
            return ".ogg"
        if head.startswith(b"#!AMR"):
            return ".amr"
        if head.startswith(b"fLaC"):
            return ".flac"
        if head.startswith(b"\x02#!SILK") or head.startswith(b"#!SILK"):
            return ".silk"
        return ".bin"

    def _backfill_segment_descriptions(self,
                                       pending: List[InboundMessage]) -> None:
        """Write resolved image/emoji descriptions and voice transcripts back
        into the transcript."""
        for msg in pending:
            if not msg.mid or not msg.rich:
                continue
            self._backfill_rich_items(msg.key, msg.mid, msg.rich)

    def _backfill_rich_items(self, key: str, mid: str,
                             segments: List[Any],
                             prefix: tuple = ("segments",),
                             depth: int = 0) -> None:
        """Backfill one level of rich segments, descending into chat records.

        Images inside a merged forward live in ``nodes[i].segments``; the
        shallow pass that only looked at top-level segments left every
        forwarded picture without a description in the panel.
        """
        if depth > 10 or not isinstance(segments, list):
            return
        for index, item in enumerate(segments):
            if not isinstance(item, dict):
                continue
            path = prefix + (index,)
            seg_type = item.get("type")
            if seg_type == "forward" and isinstance(item.get("nodes"), list):
                for node_index, node in enumerate(item["nodes"]):
                    if not isinstance(node, dict):
                        continue
                    self._backfill_rich_items(
                        key, mid, node.get("segments"),
                        path + ("nodes", node_index, "segments"), depth + 1)
                continue
            if seg_type == "record":
                ref = str(item.get("ref") or "")
                text = self._voice_text.get(ref) if ref else ""
                if text and item.get("text") != text:
                    item["text"] = text
                    chatlog.update_path(key, mid, path, text=text)
                continue
            if seg_type not in ("image", "emoji"):
                continue
            ref = str(item.get("ref") or "")
            desc = self._image_desc.get(ref) if ref else ""
            if not desc and seg_type == "emoji":
                desc = str(item.get("name") or "")
            desc = clean_media_label(desc)
            if not desc and ref in self._image_desc_failed:
                # The panel should show the same "unrecognised" marker the
                # model saw, instead of an empty description.
                failed = (media_image_failed() if seg_type == "image"
                          else media_emoji_failed())
                desc = failed.strip("[]")
            if desc and item.get("desc") != desc:
                item["desc"] = desc
                chatlog.update_path(key, mid, path, desc=desc)


    def call_action(self, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._onebot.call_action(action, params)

    # ---------------------------------------------------------------- notices

    # ``notice_type`` / ``notify.sub_type`` values that map to a notice key.
    _NOTICE_TYPES = (
        "group_ban", "group_recall", "friend_recall", "group_admin",
        "group_increase", "group_decrease", "group_card", "group_upload",
        "friend_add", "offline_file",
        # LLOneBot extensions (also emitted by some NapCat versions).
        "group_dismiss", "essence", "group_msg_emoji_like",
    )
    _NOTIFY_SUBTYPES = (
        "poke", "honor", "lucky_king",
        # LLOneBot: group title change / profile like.
        "title", "profile_like",
    )

    @classmethod
    def _notice_key(cls, notice_type: Any, sub_type: Any) -> Optional[str]:
        """Map a raw OneBot notice onto our canonical notice key."""
        if notice_type == "notify":
            return sub_type if sub_type in cls._NOTIFY_SUBTYPES else None
        if notice_type in cls._NOTICE_TYPES:
            return str(notice_type)
        return None

    def _notice_type_enabled(self, key: str) -> bool:
        types = self._notice_cfg.get("types") or {}
        return bool(types.get(key, True))

    def _handle_notice(self, payload: Dict[str, Any]) -> None:
        notice_type = payload.get("notice_type")
        sub_type = payload.get("sub_type")
        self._dbg("notice %s/%s: %s", notice_type, sub_type,
                  json.dumps(payload, ensure_ascii=False, default=str)[:1500])

        if not self._notice_cfg.get("enabled", True):
            return

        key = self._notice_key(notice_type, sub_type)
        if key is None:
            return

        # Track the bot's own mute state even if the notice is not injected.
        if key == "group_ban":
            self._update_mute_state(payload)

        if not self._notice_type_enabled(key):
            return

        # A poke is only interesting when the bot itself is the target.
        if key == "poke":
            target_id = str(payload.get("target_id", ""))
            user_id = str(payload.get("user_id", ""))
            if not (target_id in self._self_ids or (not target_id and user_id not in self._self_ids)):
                return

        text = self._render_notice(key, payload)
        if not text:
            return

        trigger = bool((self._notice_cfg.get("trigger_reply") or {}).get(key, False))
        message = self._build_notice_message(payload, key, text, trigger=trigger)
        if message is None:
            return

        loop = self._onebot.loop
        if loop is None:
            return
        loop.call_soon_threadsafe(
            self._schedule_notice_task, message, trigger)

    def _schedule_notice_task(self, message: InboundMessage, trigger: bool) -> None:
        try:
            asyncio.ensure_future(self._dispatch_notice(message, trigger))
        except RuntimeError:
            pass

    async def _dispatch_notice(self, message: InboundMessage, trigger: bool) -> None:
        # Notices are recorded through the same lock as normal messages so a
        # system event interleaved between two user messages keeps its position.
        async with self._inbound_lock(message.key):
            self._dispatch_inbound(message, trigger)

    def send_companion_message(self, key: str, text: str,
                               user_id: Optional[str] = None,
                               instruction: str = "",
                               on_sent=None,
                               options: Optional[Dict[str, Any]] = None) -> bool:
        """Generate and send the assistant's own proactive QQ message.

        ``instruction`` guides the model; it is never sent as a user message.
        Only the assistant's generated reply enters QQ and conversation history.

        ``options`` is companion mode's continuation policy (how many recent
        turns are quoted, whether a content-free greeting is regenerated, ...).
        Every key has a working default, so a bare adapter call still behaves.
        """
        policy = dict(options or {})
        context_messages = _as_int(policy.get("context_messages")) or 20
        context_chars = _as_int(policy.get("context_chars")) or 4000
        avoid_generic = bool(policy.get("avoid_generic", True))
        generic_retry = max(0, _as_int(policy.get("generic_retry", 1)))
        generic_fallback = str(policy.get("generic_fallback") or "skip").strip().lower()
        if not str(key or "").startswith(("group:", "private:")):
            return False
        if self.is_silent(key):
            return False
        session = self.sessions.get_session(key)
        if getattr(session, "active_mode_id", "") != "waifu":
            return False
        if key.startswith("private:"):
            uid = str(user_id or key.split(":", 1)[1])
            group_id = None
            message_type = "private"
        else:
            uid = ""
            group_id = key.split(":", 1)[1]
            message_type = "group"
        loop = self._onebot.loop
        if loop is None or not loop.is_running():
            return False

        async def run() -> bool:
            async with self._turn_lock(key):
                if self.is_silent(key):
                    return False
                if self.sessions.get_session(key).active_mode_id != "waifu":
                    return False
                if any(result is False for result in self._hook_manager.emit(
                        "qq:before_send", key=key, answer=str(text or ""))):
                    return False
                context = ChatContext(
                    adapter=self, key=key, message_type=message_type,
                    user_id=uid, group_id=group_id, last_message_id="",
                )
                opening = str(text or "").strip()
                if not opening:
                    with self._lock:
                        recent = list(self._recent.get(key, []))[-max(1, context_messages):]
                    entries = [
                        {"role": "assistant" if entry.is_self and not getattr(entry, "system", False)
                         else "user",
                         "text": entry.text,
                         "name": "" if entry.is_self else f"{entry.name}({entry.user_id})",
                         "timestamp": getattr(entry, "timestamp", 0)}
                        for entry in recent
                    ]
                    transcript = transcript_lines(
                        entries, max_messages=context_messages,
                        max_chars=context_chars)
                    prompt = str(instruction or "").strip() or _i18n_t(
                        "qq_adapter_comp_default_instruction",
                        "自然地关心对方近况，接续之前的对话，只问一句。")
                    user_entries = [entry for entry in recent
                                    if not entry.is_self and entry.text]
                    last_user = user_entries[-1] if user_entries else None
                    profile = self.sessions.profile_for(key)
                    values = companion_values(
                        user_name=self._name_for(uid or (last_user.user_id if last_user else "")),
                        assistant_name=getattr(profile, "bot_name", "") or getattr(session.profile, "bot_name", ""),
                        chat_name=key,
                        last_user_message=last_user.text if last_user else "",
                        minutes_since_last_user=int(max(0, (time.time() - last_user.timestamp) / 60)) if last_user and last_user.timestamp else "unknown",
                        unanswered_count=policy.get("unanswered_count", 0),
                    )
                    prompt = render_companion_template(prompt, values)

                    async def draft(note: str = "") -> str:
                        request = build_companion_request(
                            values=values, transcript=transcript,
                            instruction=prompt, platform="qq", retry_note=note)
                        raw = await asyncio.get_running_loop().run_in_executor(
                            None, self.sessions.generate_companion_opening, key, request)
                        return tidy_message_text(strip_inline_tags(str(raw or ""))).strip()

                    try:
                        opening = await draft()
                        # A fresh "晚上好，今天累不累" one second after talking
                        # about dinner reads like the bot forgot the last hour.
                        # Regenerate once with a stricter instruction instead.
                        if avoid_generic and entries and opening \
                                and opening != NO_REPLY_SENTINEL \
                                and is_generic_opening(opening):
                            fallback = last_user.text if last_user is not None else ""
                            for _attempt in range(generic_retry):
                                log.info(_i18n_t(
                                    "qq_adapter_comp_generic_retry",
                                    "陪伴主动消息被判成泛泛的寒暄，按上下文重新生成一次: %s"), opening)
                                candidate = await draft(companion_retry_note(fallback))
                                if candidate and candidate != NO_REPLY_SENTINEL \
                                        and not is_generic_opening(candidate):
                                    opening = candidate
                                    break
                            else:
                                if generic_fallback != "send":
                                    log.info(_i18n_t(
                                        "qq_adapter_comp_generic_skip",
                                        "陪伴主动消息仍是寒暄开场，本轮不发送: %s"), opening)
                                    return False
                    except Exception as exc:
                        log.warning(_i18n_t("qq_adapter_comp_generate_failed",
                                            "陪伴主动消息生成失败 %s: %s"), key, exc)
                        return False
                if not opening or opening == NO_REPLY_SENTINEL:
                    return False
                if any(result is False for result in self._hook_manager.emit(
                        "qq:before_send", key=key, answer=opening)):
                    return False
                await self._send_reply(context, opening)
                self._notify_reply_sent(key, opening, context)
                if on_sent is not None:
                    on_sent()
                return True

        asyncio.run_coroutine_threadsafe(run(), loop)
        return True

    def _name_for(self, user_id: Any) -> str:
        """Best-effort display name for a QQ id, from the recent chat buffer."""
        uid = str(user_id or "")
        if not uid:
            return tr("qq_name_someone", "某人")
        if uid in self._self_ids:
            return tr("qq_name_bot_self", "你（机器人）")
        with self._lock:
            for entries in self._recent.values():
                for entry in reversed(entries):
                    if entry.user_id == uid and entry.name:
                        return f"{entry.name}({uid})"
        return uid

    def _render_notice(self, key: str, payload: Dict[str, Any]) -> str:
        user = self._name_for(payload.get("user_id"))
        operator = self._name_for(payload.get("operator_id"))
        target = self._name_for(payload.get("target_id"))

        def is_self(uid: Any) -> bool:
            return str(uid or "") in self._self_ids

        if key == "poke":
            return tr("qq_system_poke", "[系统] {user} 戳了戳你", user=user)
        if key == "group_ban":
            duration = _as_int(payload.get("duration"))
            if payload.get("sub_type") == "lift_ban":
                if is_self(payload.get("user_id")):
                    return tr("qq_system_ban_lifted_self",
                              "[系统] {operator} 解除了你的禁言",
                              operator=operator)
                return tr("qq_system_ban_lifted_other",
                          "[系统] {operator} 解除了 {user} 的禁言",
                          operator=operator, user=user)
            if is_self(payload.get("user_id")):
                return tr("qq_system_banned_self",
                          "[系统] {operator} 把你禁言了（{duration}）",
                          operator=operator, duration=_human_duration(duration))
            return tr("qq_system_banned_other",
                      "[系统] {operator} 把 {user} 禁言了（{duration}）",
                      operator=operator, user=user,
                      duration=_human_duration(duration))
        if key == "group_recall":
            actor = self._name_for(payload.get("operator_id") or payload.get("user_id"))
            return tr("qq_system_group_recall",
                      "[系统] {actor} 撤回了一条群消息", actor=actor)
        if key == "friend_recall":
            return tr("qq_system_friend_recall",
                      "[系统] {user} 撤回了一条消息", user=user)
        if key == "group_admin":
            if payload.get("sub_type") == "set":
                return tr("qq_system_admin_set",
                          "[系统] {user} 被设为管理员", user=user)
            return tr("qq_system_admin_unset",
                      "[系统] {user} 被取消了管理员", user=user)
        if key == "group_increase":
            if payload.get("sub_type") == "invite" and payload.get("operator_id"):
                return tr("qq_system_group_invite",
                          "[系统] {user} 被 {operator} 邀请加入了群聊",
                          user=user, operator=operator)
            return tr("qq_system_group_join",
                      "[系统] {user} 加入了群聊", user=user)
        if key == "group_decrease":
            sub = payload.get("sub_type")
            if sub == "kick":
                return tr("qq_system_group_kick",
                          "[系统] {user} 被 {operator} 移出了群聊",
                          user=user, operator=operator)
            if sub == "kick_me":
                return tr("qq_system_group_kick_me",
                          "[系统] 你（机器人）被 {operator} 移出了群聊",
                          operator=operator)
            return tr("qq_system_group_leave",
                      "[系统] {user} 退出了群聊", user=user)
        if key == "group_card":
            old = str(payload.get("card_old") or "")
            new = str(payload.get("card_new") or "")
            return tr("qq_system_group_card",
                      "[系统] {user} 的群名片从「{old}」改为「{new}」",
                      user=user, old=old, new=new)
        if key == "group_upload":
            return tr("qq_system_group_upload",
                      "[系统] {user} 上传了群文件「{name}」",
                      user=user, name=_file_name(payload.get("file")))
        if key == "friend_add":
            return tr("qq_system_friend_add",
                      "[系统] {user} 添加了机器人为好友", user=user)
        if key == "group_dismiss":
            return tr("qq_system_group_dismiss", "[系统] 群聊已解散")
        if key == "essence":
            if payload.get("sub_type") == "add":
                return tr("qq_system_essence_add",
                          "[系统] {operator} 把 {user} 的消息设为精华消息",
                          operator=operator, user=user)
            return tr("qq_system_essence_remove",
                      "[系统] {operator} 把 {user} 的消息取消精华",
                      operator=operator, user=user)
        if key == "title":
            title = str(payload.get("title") or "").strip()
            return tr("qq_system_title",
                      "[系统] {user} 的群头衔变更为「{title}」",
                      user=user, title=title)
        if key == "profile_like":
            nick = str(payload.get("operator_nick") or operator)
            times = _as_int(payload.get("times")) or 1
            return tr("qq_system_profile_like",
                      "[系统] {nick} 赞了你的名片（{times} 次）",
                      nick=nick, times=times)
        if key == "group_msg_emoji_like":
            likes = payload.get("likes")
            ids: List[str] = []
            if isinstance(likes, list):
                for item in likes:
                    if isinstance(item, dict) and item.get("emoji_id") not in (None, ""):
                        ids.append(str(item["emoji_id"]))
            suffix = f" {', '.join(ids)}" if ids else ""
            if payload.get("is_add", True):
                return tr("qq_system_emoji_like_add",
                          "[系统] {user} 添加了消息表情{suffix}",
                          user=user, suffix=suffix)
            return tr("qq_system_emoji_like_remove",
                      "[系统] {user} 取消了消息表情{suffix}",
                      user=user, suffix=suffix)
        if key == "honor":
            honor = payload.get("honor_type") or tr("qq_honor_default", "群荣誉")
            return tr("qq_system_honor",
                      "[系统] {user} 获得了群荣誉「{honor}」",
                      user=user, honor=honor)
        if key == "lucky_king":
            return tr("qq_system_lucky_king",
                      "[系统] {user} 成为 {target} 红包的运气王",
                      user=user, target=target)
        if key == "offline_file":
            return tr("qq_system_offline_file",
                      "[系统] {user} 发送了离线文件「{name}」",
                      user=user, name=_file_name(payload.get("file")))
        return ""

    def _build_notice_message(self, payload: Dict[str, Any], key: str, text: str,
                              trigger: bool) -> Optional[InboundMessage]:
        group_id = payload.get("group_id")
        group_id = str(group_id) if group_id is not None else None
        actor = payload.get("operator_id") or payload.get("user_id")
        user_id = str(actor) if actor else "0"
        if user_id in self._self_ids:
            # Never use the bot's own id as the sender: ``_dispatch_inbound``
            # would treat it as a self-sent message and drop it.
            for cand in (payload.get("target_id"), payload.get("user_id")):
                if cand is not None and str(cand) not in self._self_ids:
                    user_id = str(cand)
                    break
        self_id = str(payload.get("self_id", ""))
        ts = payload.get("time")
        try:
            timestamp = float(ts) if ts is not None else time.time()
        except (TypeError, ValueError):
            timestamp = time.time()
        at_ids = [self_id] if (trigger and self_id) else []
        message_type = "group" if group_id is not None else "private"
        return InboundMessage(
            post_type="notice",
            message_type=message_type,
            user_id=user_id,
            self_id=self_id,
            message_id=f"notice_{key}_{payload.get('time', timestamp)}_{user_id}",
            timestamp=timestamp,
            parsed=ParsedMessage(text=text, at_ids=at_ids),
            sender_name=tr("qq_system_sender", "系统"),
            group_id=group_id,
            group_name=self._group_names.get(group_id, "") if group_id else "",
            system=True,
        )

    def _update_mute_state(self, payload: Dict[str, Any]) -> None:
        """Track whether the bot itself is muted in a group."""
        if not self._notice_cfg.get("track_mute", True):
            return
        group_id = payload.get("group_id")
        if group_id is None:
            return
        if str(payload.get("user_id", "")) not in self._self_ids:
            return
        gid = str(group_id)
        if payload.get("sub_type") == "lift_ban":
            self._muted_until.pop(gid, None)
            return
        duration = _as_int(payload.get("duration"))
        self._muted_until[gid] = (time.time() + duration) if duration > 0 else float("inf")

    def _is_muted(self, group_id: Optional[str]) -> bool:
        if group_id is None or not self._notice_cfg.get("track_mute", True):
            return False
        gid = str(group_id)
        expiry = self._muted_until.get(gid)
        if expiry is None:
            return False
        if expiry <= time.time():
            self._muted_until.pop(gid, None)
            return False
        return True

    def _handle_request(self, payload: Dict[str, Any]) -> None:
        self._dbg(_i18n_t("qq_adapter_d0dde4f717", "收到请求事件: %s"), json.dumps(payload, ensure_ascii=False, default=str)[:1000])

    # ---------------------------------------------------------------- tools

    def register_tools(self, tool_registry: Any) -> None:
        if not self._tool_cfg.get("enabled", True):
            return

        self._tool_registry = tool_registry
        self._registered_tools = set()
        disabled = set(panel_state.disabled_tools())

        def add(tool: ToolDef) -> None:
            if tool.name in disabled:
                return
            tool_registry.register(tool, owner=self)
            self._registered_tools.add(tool.name)

        def current() -> Optional[ChatContext]:
            return _CURRENT_CHAT.get()

        def _need() -> ChatContext:
            ctx = current()
            if ctx is None:
                raise RuntimeError(tr("qq_tool_not_in_chat",
                                      "当前不在 QQ 会话中，无法执行该操作"))
            return ctx

        def qq_send_message(text: str) -> str:
            ctx = _need()
            ok = self.send_text(ctx, str(text))
            return tr("qq_tool_sent", "已发送") if ok \
                else tr("qq_tool_send_failed", "发送失败")

        def qq_send_image(image: str) -> str:
            ctx = _need()
            ok = self.send_image(ctx, str(image))
            return tr("qq_tool_image_sent", "已发送图片") if ok \
                else tr("qq_tool_image_failed", "图片发送失败")

        def qq_send_file(file: str, name: str = "") -> str:
            ctx = _need()
            display = str(name or "").strip() or _basename(str(file))
            ok = self.send_file(ctx, str(file), name)
            return tr("qq_tool_file_sent", "已发送文件 {name}", name=display) if ok \
                else tr("qq_tool_file_failed", "文件发送失败或文件不存在")

        def qq_send_emoji(emoji_id: str, sub_type: int = 0) -> str:
            ctx = _need()
            ok = self.send_face(ctx, emoji_id, sub_type=sub_type or None)
            return tr("qq_tool_emoji_sent", "已发送表情") if ok \
                else tr("qq_tool_emoji_failed", "表情发送失败")

        def qq_send_video(video: str, name: str = "") -> str:
            ctx = _need()
            ok = self.send_video(ctx, str(video), str(name or "") or None)
            return tr("qq_tool_video_sent", "已发送视频") if ok \
                else tr("qq_tool_video_failed", "视频发送失败")

        def qq_send_music(music_type: str, title: str, artist: str = "",
                          jump_url: str = "", music_url: str = "",
                          pic: str = "") -> str:
            ctx = _need()
            ok = self.send_music(ctx, str(music_type or "custom"), str(title or ""),
                                 artist=str(artist or ""), jump_url=str(jump_url or ""),
                                 music_url=str(music_url or ""), pic=str(pic or ""))
            return tr("qq_tool_music_sent", "已发送音乐卡片") if ok \
                else tr("qq_tool_music_failed", "音乐卡片发送失败")

        def qq_poke(user_id: str) -> str:
            ctx = _need()
            try:
                if ctx.message_type == "group":
                    ctx.adapter.call_action("send_poke", {
                        "group_id": _as_id(ctx.group_id), "user_id": _as_id(user_id),
                    })
                else:
                    ctx.adapter.call_action("friend_poke", {"user_id": _as_id(user_id)})
                return tr("qq_tool_poked", "已戳一戳 {user_id}", user_id=user_id)
            except Exception as exc:
                return tr("qq_tool_poke_failed", "戳一戳失败: {error}", error=_error_brief(exc))

        def qq_recall(message_id: str) -> str:
            ctx = _need()
            try:
                ctx.adapter.call_action("delete_msg", {"message_id": _as_id(message_id)})
                return tr("qq_tool_recalled", "已撤回")
            except Exception as exc:
                return tr("qq_tool_recall_failed", "撤回失败: {error}", error=_error_brief(exc))

        def qq_get_group_member_info(user_id: str) -> str:
            ctx = _need()
            if ctx.message_type != "group":
                return tr("qq_tool_group_only", "当前不是群聊")
            try:
                resp = ctx.adapter.call_action("get_group_member_info", {
                    "group_id": _as_id(ctx.group_id), "user_id": _as_id(user_id),
                })
                return _json(resp.get("data", {}))
            except Exception as exc:
                return tr("qq_tool_query_failed", "查询失败: {error}", error=_error_brief(exc))

        def qq_get_group_info() -> str:
            ctx = _need()
            if ctx.message_type != "group":
                return tr("qq_tool_group_only", "当前不是群聊")
            try:
                resp = ctx.adapter.call_action("get_group_info", {"group_id": _as_id(ctx.group_id)})
                return _json(resp.get("data", {}))
            except Exception as exc:
                return tr("qq_tool_query_failed", "查询失败: {error}", error=_error_brief(exc))

        def qq_list_groups() -> str:
            """Every group the bot itself has joined (no chat context needed)."""
            try:
                resp = self.call_action("get_group_list", {})
            except Exception as exc:
                return tr("qq_tool_query_failed", "查询失败: {error}",
                          error=_error_brief(exc))
            raw = resp.get("data") if isinstance(resp, dict) else None
            groups = [g for g in raw if isinstance(g, dict) and g.get("group_id") is not None] \
                if isinstance(raw, list) else []
            if not groups:
                return tr("qq_tool_no_groups", "（机器人尚未加入任何群）")
            groups.sort(key=lambda g: _as_int(g.get("group_id")))
            lines = [tr("qq_tool_groups_header", "你已加入 {count} 个群：",
                        count=len(groups))]
            for group in groups:
                gid = str(group.get("group_id"))
                name = str(group.get("group_name") or "").strip() or gid
                total = _as_int(group.get("member_count"))
                if total > 0:
                    lines.append(tr(
                        "qq_tool_group_line",
                        "- {name}（群号 {group_id}，{count} 人）",
                        name=name, group_id=gid, count=total))
                else:
                    lines.append(tr(
                        "qq_tool_group_line_plain",
                        "- {name}（群号 {group_id}）",
                        name=name, group_id=gid))
            return "\n".join(lines)

        def qq_list_group_members(group_id: str = "", limit: int = 0) -> str:
            """Member list of one group; defaults to the current group."""
            gid = str(group_id or "").strip()
            if not gid:
                ctx = current()
                if ctx is None or ctx.message_type != "group" or not ctx.group_id:
                    return tr("qq_tool_group_id_required",
                              "当前不是群聊，请提供要查询的群号 group_id。")
                gid = str(ctx.group_id)
            try:
                resp = self.call_action("get_group_member_list",
                                        {"group_id": _as_id(gid)})
            except Exception as exc:
                return tr("qq_tool_query_failed", "查询失败: {error}",
                          error=_error_brief(exc))
            raw = resp.get("data") if isinstance(resp, dict) else None
            members = [m for m in raw if isinstance(m, dict)] \
                if isinstance(raw, list) else []
            if not members:
                return tr("qq_tool_no_members",
                          "（未获取到成员列表，可能是权限不足或群号无效）")
            cap = _as_int(limit) or GROUP_MEMBER_DEFAULT_LIMIT
            cap = max(1, min(cap, GROUP_MEMBER_MAX_LIMIT))
            total = len(members)
            name = self._group_names.get(gid, "")
            if not name:
                # The list cache may be cold (e.g. queried from WebUI); one
                # extra call keeps the header readable instead of echoing the id.
                try:
                    info = self.call_action("get_group_info", {"group_id": _as_id(gid)})
                    data = info.get("data") if isinstance(info, dict) else None
                    name = str((data or {}).get("group_name") or "").strip()
                    if name:
                        self._group_names[gid] = name
                except Exception:
                    name = ""
            name = name or gid
            lines = [tr("qq_tool_members_header",
                        "群「{name}」（群号 {group_id}）共 {total} 名成员：",
                        name=name, group_id=gid, total=total)]
            for member in members[:cap]:
                uid = str(member.get("user_id") or "").strip()
                card = str(member.get("card") or "").strip()
                nick = str(member.get("nickname") or "").strip()
                if self._mention_name_style == "nickname":
                    display = nick or card
                else:
                    display = card or nick
                display = display or uid
                role = str(member.get("role") or "").strip().lower()
                if role == "owner":
                    role_label = tr("qq_tool_role_owner", "群主")
                elif role == "admin":
                    role_label = tr("qq_tool_role_admin", "管理员")
                else:
                    role_label = ""
                if role_label:
                    lines.append(tr("qq_tool_member_line_role",
                                    "- {name}({user_id}, {role})",
                                    name=display, user_id=uid, role=role_label))
                else:
                    lines.append(tr("qq_tool_member_line",
                                    "- {name}({user_id})",
                                    name=display, user_id=uid))
            if total > cap:
                lines.append(tr("qq_tool_members_truncated",
                                "（共 {total} 人，这里只显示前 {shown} 人；"
                                "可调大 limit 继续查看）",
                                total=total, shown=cap))
            return "\n".join(lines)

        def qq_list_recent_messages(count: int = 20) -> str:
            ctx = _need()
            size = int(count) if count else 20
            with ctx.adapter._lock:
                recent = list(ctx.adapter._recent.get(ctx.key, []))[-max(1, size):]
            lines = []
            for entry in recent:
                who = tr("qq_self_label", "[你]") if entry.is_self \
                    else f"{entry.name}({entry.user_id})"
                lines.append(f"{who}: {entry.text}")
            return "\n".join(lines) if lines \
                else tr("qq_tool_no_recent", "（没有最近消息）")

        add(ToolDef(
            name="qq_send_message",
            description=tr(
                "qq_tool_desc_send_message",
                "在当前 QQ 会话中额外发送一条文本消息（用于分多条发言）。"),
            parameters={"type": "object", "properties": {
                "text": {"type": "string", "description": _i18n_t("qq_adapter_1c3116cad7", "要发送的文本内容")},
            }, "required": ["text"]},
            handler=qq_send_message,
        ))
        add(ToolDef(
            name="qq_send_image",
            description=tr(
                "qq_tool_desc_send_image",
                "在当前 QQ 会话中发送一张图片。image 可以是网络 URL、本地文件绝对路径或 "
                "file:// URI；本地文件在机器人跨机器部署时会自动转 base64 发送。"),
            parameters={"type": "object", "properties": {
                "image": {"type": "string", "description": _i18n_t("qq_adapter_0c71c3633b", "图片 URL 或本地路径")},
            }, "required": ["image"]},
            handler=qq_send_image,
        ))
        add(ToolDef(
            name="qq_send_file",
            description=tr(
                "qq_tool_desc_send_file",
                "在当前 QQ 会话中发送一个文件。file 可以是网络 URL、本地文件绝对路径或 "
                "file:// URI；name 为可选的文件显示名。"),
            parameters={"type": "object", "properties": {
                "file": {"type": "string", "description": _i18n_t("qq_adapter_2af3dbc85d", "文件 URL 或本地路径")},
                "name": {"type": "string", "description": _i18n_t("qq_adapter_1077d8ea2b", "文件显示名（可选）")},
            }, "required": ["file"]},
            handler=qq_send_file,
        ))
        add(ToolDef(
            name="qq_send_video",
            description=tr(
                "qq_tool_desc_send_video",
                "在当前 QQ 会话中发送一个视频。video 可以是网络 URL、本地文件绝对路径或 "
                "file:// URI；本地文件在机器人跨机器部署时会自动转 base64 发送。"),
            parameters={"type": "object", "properties": {
                "video": {"type": "string", "description": _i18n_t("qq_adapter_2c4380136b", "视频 URL 或本地路径")},
                "name": {"type": "string", "description": _i18n_t("qq_adapter_e630e4727d", "视频显示名（可选）")},
            }, "required": ["video"]},
            handler=qq_send_video,
        ))
        add(ToolDef(
            name="qq_send_music",
            description=tr(
                "qq_tool_desc_send_music",
                "在当前 QQ 会话中发送一张音乐卡片。music_type 为 custom 时需要 title 与 "
                "jump_url（跳转链接），可选 artist / music_url / pic；为 qq / 163 / xm 时 "
                "title 填歌曲 ID，其余参数忽略。"),
            parameters={"type": "object", "properties": {
                "music_type": {"type": "string", "description": _i18n_t("qq_adapter_36759fb2f9", "音乐来源：custom / qq / 163 / xm")},
                "title": {"type": "string", "description": _i18n_t("qq_adapter_4bcb783dc0", "歌曲名（custom）或歌曲 ID（平台卡片）")},
                "artist": {"type": "string", "description": _i18n_t("qq_adapter_51ec0d3b67", "歌手名（可选）")},
                "jump_url": {"type": "string", "description": _i18n_t("qq_adapter_73809267a5", "点击卡片跳转的链接（custom 必填）")},
                "music_url": {"type": "string", "description": _i18n_t("qq_adapter_7c7667f8d4", "音频直链（可选）")},
                "pic": {"type": "string", "description": _i18n_t("qq_adapter_ce3e337656", "封面图 URL（可选）")},
            }, "required": ["music_type", "title"]},
            handler=qq_send_music,
        ))
        add(ToolDef(
            name="qq_send_emoji",
            description=tr(
                "qq_tool_desc_send_emoji",
                "在当前 QQ 会话中发送一个 QQ 系统表情，参数为表情 ID（如 178 为微笑）。"),
            parameters={"type": "object", "properties": {
                "emoji_id": {"type": "string", "description": _i18n_t("qq_adapter_47de18a5c4", "QQ 表情 ID")},
                "sub_type": {
                    "type": "integer",
                    "description": _i18n_t("qq_adapter_dd9f9d26cb", "表情类型（可选）：1 普通小表情 / 2 常规 / 3 超级表情；留空自动判断"),
                },
            }, "required": ["emoji_id"]},
            handler=qq_send_emoji,
        ))
        add(ToolDef(
            name="qq_poke",
            description=tr("qq_tool_desc_poke",
                            "戳一戳当前会话中的某个用户（群聊或私聊）。"),
            parameters={"type": "object", "properties": {
                "user_id": {"type": "string", "description": _i18n_t("qq_adapter_c476718461", "目标 QQ 号")},
            }, "required": ["user_id"]},
            handler=qq_poke,
        ))
        add(ToolDef(
            name="qq_recall_message",
            description=tr("qq_tool_desc_recall",
                            "撤回一条本机器人发送的 QQ 消息（需要 message_id）。"),
            parameters={"type": "object", "properties": {
                "message_id": {"type": "string", "description": _i18n_t("qq_adapter_62269f0c7b", "要撤回的消息 ID")},
            }, "required": ["message_id"]},
            handler=qq_recall,
        ))
        add(ToolDef(
            name="qq_get_group_member_info",
            description=tr("qq_tool_desc_group_member_info",
                            "查询当前群聊中某成员的资料（昵称、群名片、角色等）。"),
            parameters={"type": "object", "properties": {
                "user_id": {"type": "string", "description": _i18n_t("qq_adapter_f857d60266", "成员 QQ 号")},
            }, "required": ["user_id"]},
            handler=qq_get_group_member_info,
        ))
        add(ToolDef(
            name="qq_get_group_info",
            description=tr("qq_tool_desc_group_info",
                            "查询当前群聊的信息（群名、人数等）。"),
            parameters={"type": "object", "properties": {}},
            handler=qq_get_group_info,
        ))
        add(ToolDef(
            name="qq_list_groups",
            description=tr("qq_tool_desc_list_groups",
                            "列出机器人（也就是你）自己已加入的所有 QQ 群，包含群号、"
                            "群名和成员人数。不需要参数。"),
            parameters={"type": "object", "properties": {}},
            handler=qq_list_groups,
        ))
        add(ToolDef(
            name="qq_list_group_members",
            description=tr("qq_tool_desc_list_group_members",
                            "查询某个 QQ 群的成员列表（群名片/昵称、QQ 号、群主/管理员"
                            "身份）。不传 group_id 时使用当前群；limit 控制最多返回多少"
                            "条（默认 200，上限 500）。"),
            parameters={"type": "object", "properties": {
                "group_id": {
                    "type": "string",
                    "description": tr("qq_tool_param_group_id",
                                      "要查询的群号；留空表示当前群"),
                },
                "limit": {
                    "type": "integer",
                    "description": tr("qq_tool_param_limit",
                                      "最多返回多少名成员（默认 200，上限 500）"),
                },
            }},
            handler=qq_list_group_members,
        ))
        add(ToolDef(
            name="qq_list_recent_messages",
            description=tr("qq_tool_desc_list_recent",
                            "查看当前 QQ 会话最近的聊天记录（在需要回顾上下文时使用）。"),
            parameters={"type": "object", "properties": {
                "count": {"type": "integer", "description": _i18n_t("qq_adapter_beeb90d717", "返回的条数，默认 20")},
            }},
            handler=qq_list_recent_messages,
        ))

    # ------------------------------------------------------------- panel hooks

    def tool_states(self) -> List[Dict[str, Any]]:
        """Every known QQ tool with its current enabled state."""
        disabled = set(panel_state.disabled_tools())
        tools_enabled = bool(self._tool_cfg.get("enabled", True))
        return [
            {
                "name": name,
                "enabled": tools_enabled and name not in disabled and name in self._registered_tools,
                "registered": name in self._registered_tools,
            }
            for name in QQ_TOOL_NAMES
        ]

    def set_disabled_tools(self, disabled: List[str]) -> List[Dict[str, Any]]:
        """Persist the disabled tool set and re-register tools immediately."""
        panel_state.set_disabled_tools([n for n in disabled if n in QQ_TOOL_NAMES])
        if self._tool_registry is not None:
            for name in self._registered_tools:
                self._tool_registry.unregister(name)
            self._registered_tools = set()
            self.register_tools(self._tool_registry)
        return self.tool_states()

    def unregister_tools(self) -> None:
        if self._tool_registry is None:
            return
        for name in list(self._registered_tools):
            self._tool_registry.unregister(name)
        self._registered_tools = set()

    # --------------------------------------------------- OneBot live status

    def _status_enabled(self) -> bool:
        return bool(self._status_cfg.get("enabled", True))

    def _status_timeout(self) -> float:
        try:
            return max(0.5, float(self._status_cfg.get("timeout", 3) or 3))
        except (TypeError, ValueError):
            return 3.0

    def _status_ttl(self) -> float:
        try:
            return max(0.0, float(self._status_cfg.get("cache_seconds", 30) or 0))
        except (TypeError, ValueError):
            return 30.0

    def _status_fresh(self) -> bool:
        if not self._status_cache_at:
            return False
        return (time.time() - self._status_cache_at) < self._status_ttl()

    def _schedule_status_probe(self, force: bool = False) -> None:
        """Refresh the live OneBot status in a background thread.

        Never called on the OneBot event loop: ``call_action`` blocks the
        calling thread, so probing from inside the loop would deadlock.
        Failures are throttled by the same cache timestamp.
        """
        if not self._status_enabled() or not self._onebot.is_connected():
            return
        if not force and self._status_fresh():
            return
        with self._status_lock:
            if self._status_probing:
                return
            if not force and self._status_fresh():
                return
            self._status_probing = True
        threading.Thread(target=self._probe_status_background,
                         name="qq-status-probe", daemon=True).start()

    def _probe_status_background(self) -> None:
        try:
            self._probe_status_once()
        except Exception as exc:  # pragma: no cover - defensive
            self._dbg(_i18n_t("qq_adapter_e0d8df81a0", "OneBot 状态查询失败: %s"), exc)
        finally:
            with self._status_lock:
                self._status_probing = False
                self._status_cache_at = time.time()

    def _probe_status_once(self) -> Dict[str, Any]:
        """Query ``get_status`` / ``get_version_info`` synchronously.

        Returns the merged live dict (also stored in the cache). Returns ``{}``
        when called from the OneBot event loop, where blocking is impossible.
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:  # pragma: no cover - only reachable from the transport thread
            return {}

        timeout = self._status_timeout()
        result: Dict[str, Any] = {}
        errors: List[str] = []
        for action, summariser in (
            ("get_status", summarize_onebot_status),
            ("get_version_info", summarize_onebot_version),
        ):
            try:
                resp = self._onebot.call_action(
                    action, None, timeout=timeout, wait_extra=1.0)
                result.update(summariser(resp))
            except Exception as exc:
                errors.append(f"{action}: {_error_brief(exc)}")
                self._dbg(_i18n_t("qq_adapter_e1c4613054", "%s 查询失败: %s"), action, exc)
        if errors:
            result["error"] = "; ".join(errors)[:300]
        with self._status_lock:
            self._status_cache = dict(result)
            self._status_error = str(result.get("error") or "")
        return result

    def status(self, probe: bool = False, refresh: bool = True) -> Dict[str, Any]:
        """Snapshot of the adapter for the panel and the ``/status`` command.

        ``probe=True`` (used by ``/status``) forces a live OneBot query when
        the cache is stale. The default path only schedules a background
        refresh, so the control panel's polling can never block on a slow (or
        dead) bot implementation. ``refresh=False`` reads the cache without
        scheduling anything (used when live probing is disabled by config).
        """
        if self._status_enabled() and self._onebot.is_connected():
            if probe and not self._status_fresh():
                try:
                    self._probe_status_once()
                except Exception as exc:  # pragma: no cover - defensive
                    self._dbg(_i18n_t("qq_adapter_e0d8df81a0", "OneBot 状态查询失败: %s"), exc)
            elif not probe and refresh:
                self._schedule_status_probe()
        with self._status_lock:
            live = dict(self._status_cache)
            checked = self._status_cache_at or None
            probing = self._status_probing
            error = self._status_error
        return {
            "connected": self._onebot.is_connected(),
            "mode": str(self._config_conn.get("mode", "forward")),
            "implementation": self._dialect.name,
            "implementation_label": self._dialect.label,
            "self_ids": sorted(self._self_ids),
            "started": self._started,
            "onebot": live or None,
            "onebot_checked": checked,
            "onebot_probing": probing,
            "onebot_error": error or None,
        }

    def prompt_guidance(self) -> Optional[PromptInjection]:
        """Conversation guidance for modes that opt into plugin prompts.

        Emitted through ``message:prompt_injections``. Only the system target
        is produced: on QQ the user message already carries the same hints
        (``_build_turn_input``), and duplicating them there would waste
        context. Content follows the configured switches, so disabling a
        marker / inline directive also removes it from the guidance.
        """
        if not self._started:
            return None
        lines = [
            _i18n_t("qq_adapter_ade0d78c70", "## 对话辅助：QQ 消息走向"),
            _i18n_t("qq_adapter_3e1892b95d", "- 你的回复会直接发到 QQ，只输出要发送的正文，不要包含系统话术或解释。"),
            _i18n_t("qq_adapter_ee852489c9", "- 用空行分段：每一段会作为一条独立的 QQ 消息发送，一般 1~3 段即可。"
            "每段要能独立读懂，不要把一句话拆到两段；成对的括号、引号请在同段内闭合。"),
        ]
        seg_cfg = self._reply_cfg.get("segmentation", {}) or {}
        marker_enabled, marker_text, _ = self._marker_settings(seg_cfg)
        marker_cfg = seg_cfg.get("marker", {}) if isinstance(seg_cfg, dict) else {}
        if isinstance(marker_cfg, str):
            marker_cfg = {}
        if (marker_enabled
                and (not isinstance(marker_cfg, dict)
                     or bool(marker_cfg.get("prompt_hint", True)))):
            lines.append(
                _i18n_t("qq_adapter_1dbd95b1ab", "- 想精确控制断点时，在正文里单独占一行写 {0}（这一行只写标志，不要加别的字）：适配器会在那里断开，标志本身不会发送；不需要精确断点就完全不要写。", (marker_text)))
        settings = self._inline_settings()
        if settings["enabled"] and settings["prompt"]:
            tags: List[str] = []
            if settings["mention"]:
                tags.append(_i18n_t("qq_adapter_c02bc31914", '<mention qq="QQ号"/> 在当前位置 @ 那个人'))
            if settings["quote"]:
                tags.append(_i18n_t("qq_adapter_e3b92ff31f", '<quote qq="QQ号"/> 引用那个人最近的一条消息'))
            if tags:
                lines.append(_i18n_t("qq_adapter_29d21ccdec", "- 正文里还可以直接写：") + "；".join(tags) + _i18n_t("qq_adapter_db1fea7a2b", "。"
                             "标签本身不会发出。"))
        lines.append(_i18n_t("qq_adapter_3c091d2577", "- 如果确实无需回复，只输出 [NO_REPLY]。"))
        return PromptInjection(
            tag="qq_guidance",
            content="\n".join(lines),
            target="system",
            priority=50,
        )


def _resp_data(resp: Any) -> Dict[str, Any]:
    """Return the ``data`` object of a OneBot action response."""
    if isinstance(resp, dict):
        data = resp.get("data")
        if isinstance(data, dict):
            return data
    return {}


def _as_bool_or_none(value: Any) -> Optional[bool]:
    return None if value is None else bool(value)


def summarize_onebot_status(resp: Any) -> Dict[str, Any]:
    """Normalise ``get_status`` into a small, render-friendly dict.

    OneBot v11 defines ``online`` / ``good`` plus a ``stat`` object; some
    implementations only return part of it. Missing fields stay ``None`` so a
    report can distinguish "unknown" from "offline".
    """
    data = _resp_data(resp)
    stat_raw = data.get("stat")
    stat: Dict[str, int] = {}
    if isinstance(stat_raw, dict):
        for key, value in stat_raw.items():
            if key in ("last_message_time",):
                stat[str(key)] = _as_int(value)
            elif isinstance(value, (int, float, str)):
                stat[str(key)] = _as_int(value)
    result: Dict[str, Any] = {
        "online": _as_bool_or_none(data.get("online")),
        "good": _as_bool_or_none(data.get("good")),
    }
    if stat:
        result["stat"] = stat
    return result


def summarize_onebot_version(resp: Any) -> Dict[str, Any]:
    """Normalise ``get_version_info`` (app / protocol version)."""
    data = _resp_data(resp)
    result: Dict[str, Any] = {}
    for key in ("app_name", "app_version", "protocol_version"):
        value = data.get(key)
        if value is not None and str(value).strip():
            result[key] = str(value).strip()
    return result



def _as_id(value: Any) -> Any:
    """OneBot wants numeric ids where possible (ids may be negative)."""
    if value is None:
        return value
    text = str(value)
    return int(text) if _SIGNED_ID_RE.match(text) else text


def _sent_message_id(response: Any) -> str:
    """Extract ``data.message_id`` from a OneBot action response.

    Sending a message returns the id QQ assigned to it; recording that id in
    the transcript lets a later quote/reply be resolved back to the exact
    message (and the panel show the real QQ id).
    """
    data = response.get("data") if isinstance(response, dict) else None
    if isinstance(data, dict):
        value = data.get("message_id")
        if value not in (None, ""):
            return str(value)
    return ""


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _file_name(file: Any) -> str:
    if isinstance(file, dict):
        return str(file.get("name") or tr("qq_unknown_file", "未知文件"))
    return tr("qq_unknown_file", "未知文件")


_LOCAL_HOSTS: Optional[set] = None


def _local_hosts() -> set:
    """Host names / addresses that resolve to this machine (for remote checks)."""
    global _LOCAL_HOSTS
    if _LOCAL_HOSTS is not None:
        return _LOCAL_HOSTS
    hosts = {"", "localhost", "127.0.0.1", "::1", "0.0.0.0"}
    try:
        name = socket.gethostname()
        hosts.add(name.lower())
        for info in socket.getaddrinfo(name, None):
            hosts.add(str(info[4][0]).lower())
    except Exception:
        pass
    # Hostname resolution often omits the LAN address; ask the routing table
    # (a UDP connect sends no packets) so ws://<own-lan-ip> stays "local".
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            hosts.add(str(probe.getsockname()[0]).lower())
    except Exception:
        pass
    _LOCAL_HOSTS = hosts
    return hosts


def _basename(value: str) -> str:
    value = value or ""
    if value.startswith(("base64://", "data:")):
        return media_label("file")
    try:
        name = Path(urlsplit(value).path).name
    except Exception:
        name = ""
    return name or Path(value).name or media_label("file")


def _json(data: Any) -> str:
    import json
    try:
        return json.dumps(data, ensure_ascii=False)
    except Exception:
        return str(data)
