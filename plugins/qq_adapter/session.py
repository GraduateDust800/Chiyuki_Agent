"""Per-QQ-conversation agent sessions.

Each QQ chat (a group or a private conversation) gets its own ``ChatSession``
so histories stay isolated, mirroring how MaiBot keeps one heartflow runtime
per chat stream. Turns are executed on a bounded thread pool because the core
agent loop is synchronous/blocking while the OneBot transport is asyncio.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

import copy
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.chat import ChatSession
from src.commands import COMMAND_DENIED, COMMAND_OK, COMMAND_UNKNOWN, parse_command
from src.permissions import ROLE_ADMIN, bind_role, required_permission
from src.stream import StreamProcessor
from src.workspace import normalize_workspace
from src.session_context import bind_mode, bind_profile, bind_session

from . import chatlog, decisions
from .workspace import get_store as get_workspace_store

from src.logger import get_logger

log = get_logger("qq_adapter")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "qq_adapter" / "sessions"


def chat_key(message_type: str, target_id: Any) -> str:
    kind = "group" if str(message_type) == "group" else "private"
    return f"{kind}:{target_id}"


# ``/session`` 的哪些子命令会替换当前聊天**正在使用**的那份历史。执行成功后，
# 前端缓存的「最近聊天上下文」必须跟着丢掉：QQ 适配器每一轮都会把最近聊天记录
# 拼进 ``<qq_context>``，不丢的话新会话第一轮看到的仍然是切换前的消息（包括
# 机器人自己之前的回复），看起来就像 ``/session new`` 没生效。
_TOPIC_RESET_SUBCOMMANDS = frozenset({"new", "switch", "delete", "rm", "del"})


def session_command_resets_history(name: str, args: Optional[List[str]]) -> bool:
    """``/session`` 的这次调用是否换掉了活动历史（new / switch / delete）。"""
    if str(name or "").strip().lstrip("/").lower() != "session":
        return False
    sub = str(args[0] if args else "").strip().lower()
    return sub in _TOPIC_RESET_SUBCOMMANDS


class QQSessionManager:
    """Creates, caches and drives ``ChatSession`` objects keyed by QQ chat."""

    def __init__(
        self,
        main_client: Any,
        summarizer: Any,
        cmd_registry: Any,
        tool_registry: Any,
        hook_manager: Any,
        plugin_manager: Any = None,
        i18n: Any = None,
        workspace_root: Optional[str] = None,
        max_workers: int = 4,
        persist: bool = True,
        thinking_summarize: bool = True,
        profile_manager: Any = None,
        clear_hook: Optional[Callable[[str], None]] = None,
        mode_manager: Any = None,
        workspace_store: Any = None,
    ):
        self._main_client = main_client
        self._summarizer = summarizer
        self._cmd_registry = cmd_registry
        self._tool_registry = tool_registry
        self._hook_manager = hook_manager
        self._plugin_manager = plugin_manager
        self._i18n = i18n
        self._persist = persist
        # Resolves each chat key (``group:<id>`` / ``private:<id>``) to a
        # configuration profile with UMO ``qq:<key>``.
        self._profile_manager = profile_manager
        # Execution modes (Build / Plan / plugin-defined) shared with the core.
        self._mode_manager = mode_manager
        # Global ``thinking_summarize`` switch: when false the raw reasoning is
        # surfaced verbatim and the summary model is never called.
        self._thinking_summarize = bool(thinking_summarize)
        # Called after a chat's context is cleared, so the adapter can drop the
        # in-memory state it owns for that chat (planner buffer, debounce queue).
        self._clear_hook = clear_hook
        # Called after ``/session new|switch|delete`` swapped a chat's live
        # history. The adapter's per-chat "最近聊天记录" buffer must be dropped
        # too, otherwise the first turn of the new topic still sees the
        # messages of the previous one.
        self._topic_hook: Optional[Callable[[str], None]] = None
        # Called when ``/stop`` targets a chat, so the adapter can drop queued
        # messages / release a blocked ``ask_user`` (the turn itself is ended by
        # the session's cancellation token).
        self._stop_hook = None

        self._workspace_root = normalize_workspace(
            workspace_root or os.environ.get("CHIYUKI_WORKSPACE") or os.getcwd()
        )
        # Per-chat workspaces (see ``.workspace``): one directory per group /
        # private chat so conversations cannot see each other's files, and so
        # ``context_compactor``'s workspace digests stay isolated. ``None``
        # keeps the legacy single-directory behaviour (used by unit tests).
        self._workspace_store = workspace_store

        self._sessions: Dict[str, ChatSession] = {}
        self._turn_counts: Dict[str, int] = {}
        self._locks: Dict[str, threading.Lock] = {}
        self._global_lock = threading.RLock()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="qq-agent")

    # ------------------------------------------------------------------ setup

    def _new_session(self, key: str) -> ChatSession:
        processor = StreamProcessor(self._summarizer, show_thinking=True, terminal_output=False,
                                    summarize_thinking=self._thinking_summarize)
        session = ChatSession(
            self._main_client,
            processor,
            self._summarizer,
            self._cmd_registry,
            self._plugin_manager,
            self._tool_registry,
            self._hook_manager,
            show_thinking=True,
            i18n=self._i18n,
            workspace=self.workspace_for(key),
            profile_manager=self._profile_manager,
            umo=f"qq:{key}",
            mode_manager=self._mode_manager,
        )
        # ``/stop`` needs to reach this chat's own in-memory queue, which lives
        # in the adapter; the session only knows the callback.
        session.add_stop_listener(
            lambda: self._stop_hook(key) if self._stop_hook is not None else None)
        return session

    def get_session(self, key: str) -> ChatSession:
        with self._global_lock:
            session = self._sessions.get(key)
            if session is None:
                session = self._new_session(key)
                if self._persist:
                    state = self._load_state(key)
                    history = state.get("history")
                    if isinstance(history, list) and history:
                        session.conversation_history = history
                    mode_id = str(state.get("mode") or "").strip()
                    if mode_id and self._mode_manager is not None \
                            and hasattr(session, "set_mode"):
                        session.set_mode(mode_id)
                    # Tools this chat already learned to use survive a restart
                    # (``load_tools`` loads, the session remembers). Unknown
                    # names are dropped by ``restore_tool_discovery``.
                    restored = session.restore_tool_discovery(
                        state.get("tool_discovery"))
                    if restored:
                        log.debug(_i18n_t("qq_adapter_2095578c4e", "恢复会话已加载工具 %s: %s"), key, restored)
                self._sessions[key] = session
                self._locks.setdefault(key, threading.Lock())
            return session

    def _lock_for(self, key: str) -> threading.Lock:
        with self._global_lock:
            return self._locks.setdefault(key, threading.Lock())

    # --------------------------------------------------------------- workspace

    def workspace_for(self, key: str) -> str:
        """Workspace directory a chat runs in (created on demand).

        With a per-chat store (the default) each ``group:<id>`` /
        ``private:<id>`` gets its own directory. Without one the manager falls
        back to the single legacy root.
        """
        if self._workspace_store is None:
            return self._workspace_root
        try:
            return self._workspace_store.path_for(key)
        except Exception as exc:  # pragma: no cover - never block a turn
            log.error(_i18n_t("qq_adapter_1ada023ac1", "解析工作区失败 %s: %s"), key, exc)
            return self._workspace_root

    def workspace_info(self, key: str) -> Optional[dict]:
        """Describe a chat's workspace for ``/workspace`` (``None`` = no store)."""
        if self._workspace_store is None:
            return None
        store = self._workspace_store
        path = self.workspace_for(key)
        return {
            "key": key,
            "path": path,
            "name": os.path.basename(path.rstrip(os.sep)) or path,
            "default_path": store.default_path(key),
            "overridden": store.is_override(key),
            "mode": store.mode,
            "root": store.root,
            "shared_root": store.shared_root,
            "relative": store.relative(path),
        }

    def set_workspace(self, key: str, target: str) -> str:
        """Point ``key`` at ``target`` and apply it to the live session."""
        if self._workspace_store is None:
            raise RuntimeError("per-chat workspaces are not configured")
        path = self._workspace_store.set(key, target)
        self._apply_workspace(key, path)
        log.info(_i18n_t("qq_adapter_8fcb572b3c", "工作区已切换 %s -> %s"), key, path)
        return path

    def reset_workspace(self, key: str) -> str:
        """Return ``key`` to its default (per-chat) directory."""
        if self._workspace_store is None:
            raise RuntimeError("per-chat workspaces are not configured")
        path = self._workspace_store.reset(key)
        self._apply_workspace(key, path)
        log.info(_i18n_t("qq_adapter_fa3b4a8039", "工作区已重置 %s -> %s"), key, path)
        return path

    def _apply_workspace(self, key: str, path: str) -> None:
        """Update the cached session (its system prompt advertises the path).

        Deliberately done without the per-chat turn lock: the command runs on
        the adapter's event loop, and a running turn may hold that lock for
        minutes. Assigning the attribute is atomic, and the next turn picks the
        new directory up.
        """
        with self._global_lock:
            session = self._sessions.get(key)
        if session is None:
            return
        try:
            session.workspace = path
        except Exception as exc:  # pragma: no cover - best effort
            log.error(_i18n_t("qq_adapter_4aa99192a6", "更新会话工作区失败 %s: %s"), key, exc)

    def list_workspaces(self) -> list:
        if self._workspace_store is None:
            return []
        return self._workspace_store.list_dirs()

    def workspace_snapshot(self) -> Optional[dict]:
        if self._workspace_store is None:
            return None
        return self._workspace_store.snapshot()

    def resolve_workspace_target(self, target: str) -> str:
        if self._workspace_store is None:
            raise RuntimeError("per-chat workspaces are not configured")
        return self._workspace_store.resolve_target(target)

    def profile_for(self, key: str):
        """Resolve the configuration profile bound to a QQ chat key.

        Used by the adapter so the planner (decision model + trigger gates)
        follows the same per-session profile as persona/plugins/tools.
        """
        if self._profile_manager is None:
            return None
        try:
            return self._profile_manager.resolve(f"qq:{key}")
        except Exception:
            return None

    def plugin_states(self) -> Optional[Dict[str, bool]]:
        """``plugin name -> enabled`` for every discovered plugin.

        The planner's read-only tool catalogue uses this to promise "tools from
        the plugins enabled in the current configuration": a plugin disabled in
        the panel has already unregistered its tools, but checking the state as
        well keeps the rule explicit and covers remote plugins whose host is
        offline. Returns ``None`` when no plugin manager is available (tests,
        bare adapters), meaning "trust the tool registry as-is".
        """
        manager = self._plugin_manager
        if manager is None:
            return None
        try:
            states = manager.list_plugin_states()
        except Exception as exc:
            log.debug(_i18n_t("qq_adapter_86fb20b68e", "读取插件启用状态失败: %s"), exc)
            return None
        result: Dict[str, bool] = {}
        for entry in states or []:
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            result[name] = bool(entry.get("enabled")) and bool(
                entry.get("available", True))
        return result

    # ------------------------------------------------------------- persistence

    def _path_for(self, key: str) -> Path:
        safe = key.replace(":", "_").replace("/", "_")
        return _DATA_DIR / f"{safe}.json"

    def _load_state(self, key: str) -> dict:
        path = self._path_for(key)
        if not path.exists():
            return {}
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _load_history(self, key: str) -> List[dict]:
        history = self._load_state(key).get("history", [])
        return history if isinstance(history, list) else []

    def delete(self, key: str) -> bool:
        """Drop a conversation's persisted history and cached session."""
        with self._global_lock:
            self._sessions.pop(key, None)
            self._locks.pop(key, None)
            self._turn_counts.pop(key, None)
        path = self._path_for(key)
        try:
            if path.exists():
                path.unlink()
                return True
        except Exception as exc:  # pragma: no cover - best effort
            log.error(_i18n_t("qq_adapter_8e4e792070", "删除会话失败 {0}: {1}", (key), (exc)))
        return False

    def _save(self, key: str) -> None:
        if not self._persist:
            return
        session = self._sessions.get(key)
        if session is None:
            return
        try:
            _DATA_DIR.mkdir(parents=True, exist_ok=True)
            path = self._path_for(key)
            tmp = path.with_suffix(".tmp")
            payload = {
                "key": key,
                "updated_at": datetime.now().isoformat(),
                "mode": getattr(session, "active_mode_id", "build"),
                "history": session.conversation_history,
                # Deferred-tool discovery state: the tools this chat already
                # loaded stay in its tool list after a restart.
                "tool_discovery": session.tool_discovery_state()
                if hasattr(session, "tool_discovery_state") else {},
            }
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            tmp.replace(path)
        except Exception as exc:  # pragma: no cover - best effort
            log.error(_i18n_t("qq_adapter_7924fa3dbe", "保存会话失败 {0}: {1}", (key), (exc)))

    # ------------------------------------------------------------------ turns

    def generate_companion_opening(self, key: str, prompt: str) -> str:
        """Generate the assistant's own proactive message and persist it.

        The prompt is an internal instruction, never a user turn. The generated
        assistant text joins the same history as ordinary replies, so later
        conversations continue naturally from it.
        """
        session = self.get_session(key)
        lock = self._lock_for(key)
        with lock:
            session._refresh_profile()
            refresh_mode = getattr(session, "_refresh_mode", None)
            if callable(refresh_mode):
                refresh_mode()
            with bind_profile(session.profile), \
                    bind_mode(getattr(session, "active_mode", None)), \
                    bind_session(session):
                opening = session._process_with_history(
                    prompt, copy.deepcopy(session.conversation_history),
                    platform="qq") or ""
            opening = str(opening).strip()
            if opening and opening != "[NO_REPLY]":
                session.conversation_history.append({"role": "assistant", "content": opening})
                self._hook_manager.emit("message:after", message="", answer=opening)
                self._save(key)
            return opening

    def run_turn(
        self,
        key: str,
        message: str,
        callbacks: Optional[Dict[str, Callable]] = None,
        images: Optional[List[str]] = None,
        asker: Optional[Callable[..., str]] = None,
    ) -> str:
        """Run one blocking agent turn for a chat and return the final answer."""
        session = self.get_session(key)
        lock = self._lock_for(key)
        with lock:
            # Resolve the chat's configuration profile/mode and bind them for
            # the whole turn so lifecycle hooks (message:after, ...) are gated
            # by them too.
            session._refresh_profile()
            refresh_mode = getattr(session, "_refresh_mode", None)
            if callable(refresh_mode):
                refresh_mode()
            with bind_profile(session.profile), \
                    bind_mode(getattr(session, "active_mode", None)), \
                    bind_session(session):
                history = session.conversation_history
                self._turn_counts[key] = self._turn_counts.get(key, 0) + 1
                turn_count = self._turn_counts[key]

                self._hook_manager.emit(
                    "conversation:before_turn",
                    message=message,
                    history=history,
                    turn_count=turn_count,
                )
                self._hook_manager.emit("message:before", message=message)

                final_answer = session._process_with_history(
                    message, history, callbacks, images=images,
                    platform="qq", asker=asker,
                )

                # ``/stop`` ended this turn: the reply is partial (often empty),
                # which must not be stored as the assistant's answer nor handed
                # to memory plugins as a finished exchange. A *preempted* turn
                # (a newer message interrupted it) is the same story for the
                # hooks, but its partial answer is still worth keeping.
                stopped = bool(getattr(session, "last_turn_stopped", False))
                interrupted = bool(getattr(session, "last_turn_interrupted", False))
                history.append({"role": "user", "content": message})
                if final_answer and final_answer.strip():
                    history.append({"role": "assistant", "content": final_answer})
                elif not stopped and not interrupted:
                    history.append({"role": "assistant", "content": final_answer or ""})

                if stopped or interrupted:
                    log.debug(_i18n_t("qq_adapter_b902ec421d", "回合被中止/抢占，跳过 message:after (%s, stopped=%s, "
                              "interrupted=%s)"), key, stopped, interrupted)
                else:
                    self._hook_manager.emit("message:after", message=message, answer=final_answer)
                self._hook_manager.emit(
                    "conversation:after_turn",
                    message=message,
                    response=final_answer,
                    history=history,
                    turn_count=turn_count,
                )
                self._run_turn_intervals(turn_count, history)
                self._save(key)
                return final_answer or ""

    def submit_turn(self, key: str, message: str,
                    callbacks: Optional[Dict[str, Callable]] = None):
        """Schedule a turn on the thread pool; returns a Future."""
        return self._executor.submit(self.run_turn, key, message, callbacks)

    def _run_turn_intervals(self, turn_count: int, history: List[dict]) -> None:
        if not self._plugin_manager:
            return
        intervals = getattr(self._plugin_manager.ctx, "_turn_intervals", []) or []
        for _name, interval, callback in intervals:
            if interval and turn_count % interval == 0:
                try:
                    callback(turn_count=turn_count, history=history)
                except Exception:
                    pass

    # ---------------------------------------------------------------- commands

    def command_permission(self, name: str) -> Optional[str]:
        """Minimum role needed to run ``name`` over QQ.

        ``None`` means the name is not a command at all. The adapter uses this
        *before* dispatching: a stranger's unknown ``/foo`` must fall through to
        normal chat instead of being answered with a permission error.

        ``/clear`` is handled by this manager rather than the registry, so it is
        special-cased as admin-only.
        """
        text = str(name or "").strip().lstrip("/")
        if not text:
            return None
        if text == "clear":
            return ROLE_ADMIN
        registry = self._cmd_registry
        if registry is None:
            return None
        peek = getattr(registry, "peek", None)
        if callable(peek):
            cmd = peek(text)
        else:  # defensive: a stub registry without ``peek``
            cmd = getattr(registry, "_commands", {}).get(text)
        if cmd is None:
            return None
        return required_permission(cmd)

    def command_notice(self, key: str, raw: str,
                       role: str = ROLE_ADMIN) -> Optional[str]:
        """Text the adapter should send *before* running this command.

        Slow commands (currently image generation) declare an announcement;
        resolving it here - under the chat's own profile and the caller's role -
        keeps the adapter from having to duplicate the registry lookup in a
        different thread. Returns ``None`` for unknown/disabled/forbidden
        commands or when the command has nothing to announce.
        """
        parsed = parse_command(raw)
        if parsed is None:
            return None
        session = self.get_session(key)
        session._refresh_profile()
        refresh_mode = getattr(session, "_refresh_mode", None)
        if callable(refresh_mode):
            refresh_mode()
        with bind_profile(getattr(session, "profile", None)), \
                bind_mode(getattr(session, "active_mode", None)), \
                bind_session(session), bind_role(role):
            return session.cmd_registry.notice_for(parsed.name, parsed.args)

    def run_command(self, key: str, raw: str,
                    role: str = ROLE_ADMIN) -> Tuple[str, Optional[str]]:
        """Handle a ``/command`` line for a chat.

        Returns ``(status, output)`` with ``status`` from :mod:`src.commands`
        (``ok`` / ``unknown`` / ``denied`` / ``disabled``). The status matters to
        the caller: "not registered", "registered but the caller is not allowed",
        "registered but hidden by the active profile" and "ran, printed nothing"
        must not all collapse into the same reply.

        ``role`` is the sender's role (see :mod:`src.permissions`): ``admin`` for
        a QQ number in ``commands.admins``, ``public`` for everyone else.
        """
        session = self.get_session(key)
        parsed = parse_command(raw)
        if parsed is None:
            return COMMAND_UNKNOWN, None
        # ``clear`` is per-chat state plumbing rather than a plugin command, so
        # it is handled here and never reaches the registry - but it must be
        # checked explicitly, otherwise opening commands to strangers would let
        # anyone wipe a group's context.
        if parsed.name == "clear":
            if role != ROLE_ADMIN:
                return COMMAND_DENIED, None
            self.clear(key)
            if self._i18n:
                return COMMAND_OK, self._i18n.t(
                    "qq_history_cleared",
                    "已清除当前会话上下文和 QQ 面板聊天记录。",
                )
            return COMMAND_OK, "Context and QQ panel transcript cleared."
        # Resolve under *this chat's* profile/mode context and the sender's role:
        # a command whose plugin they exclude must report ``disabled`` rather
        # than ``unknown``, and one they may not use must report ``denied``.
        refresh_mode = getattr(session, "_refresh_mode", None)
        if callable(refresh_mode):
            refresh_mode()
        mode_before = getattr(session, "active_mode_id", None)
        with bind_profile(getattr(session, "profile", None)), \
                bind_mode(getattr(session, "active_mode", None)), \
                bind_session(session), bind_role(role):
            result = session.cmd_registry.execute_detailed(parsed.name, parsed.args)
        # ``/stop`` and ``/mute`` run while the turn's worker thread is still
        # mutating ``conversation_history`` (``/mute`` stops the running turn
        # on purpose); writing here would race with it and could persist a
        # half-written turn. The turn saves once it unwinds anyway, and
        # ``/mute`` resuming saves its own recall injection.
        if parsed.name in ("stop", "mute"):
            return result
        # A successful command may have changed the history itself (``/compact``
        # replaces old messages with a summary, ``/clear`` is handled above).
        # Persist unconditionally so a restart before the next chat turn does not
        # resurrect the pre-command context. ``_save`` is a no-op when
        # persistence is disabled.
        if result[0] == COMMAND_OK and session_command_resets_history(
                parsed.name, parsed.args):
            # ``/session new|switch|delete`` swapped the live history: the
            # adapter keeps feeding its own recent-chat buffer into every turn,
            # so it has to forget that buffer as well. Without this the "new"
            # topic's first reply still quotes the previous conversation.
            self._notify_topic_changed(key)
        if result[0] == COMMAND_OK:
            self._save(key)
        # Persist a mode switch immediately so it survives a restart even when
        # no chat turn happens in between.
        elif getattr(session, "active_mode_id", None) != mode_before:
            self._save(key)
        return result

    def execute_command(self, key: str, raw: str,
                        role: str = ROLE_ADMIN) -> Optional[str]:
        """Handle a ``/command`` for a chat. Returns text, or None if unhandled.

        Thin wrapper over :meth:`run_command` kept for callers that only care
        about the text (and cannot act on the failure reason).
        """
        status, output = self.run_command(key, raw, role=role)
        if status != COMMAND_OK:
            return None
        return output

    def set_clear_hook(self, hook: Optional[Callable[[str], None]]) -> None:
        """Install a callback fired after a chat's context is cleared."""
        self._clear_hook = hook

    def set_topic_hook(self, hook: Optional[Callable[[str], None]]) -> None:
        """Install a callback fired after a chat's live topic is swapped.

        ``/session new`` / ``switch`` / ``delete`` replace
        ``conversation_history``; a frontend that mirrors the chat into its own
        buffer (the QQ adapter's recent-chat window) has to drop it at the same
        moment, or the next turn is answered with the previous topic in view.
        """
        self._topic_hook = hook

    def _notify_topic_changed(self, key: str) -> None:
        hook = getattr(self, "_topic_hook", None)
        if hook is None:
            return
        try:
            hook(key)
        except Exception as exc:  # pragma: no cover - best effort
            log.error(_i18n_t("qq_adapter_2682315a9d", "通知会话切换失败 {0}: {1}", (key), (exc)))

    def save(self, key: str) -> None:
        """Persist a chat's current history (public wrapper around ``_save``).

        Used by callers outside this class that changed the conversation
        history on purpose - e.g. ``/mute`` recalling the messages the bot
        missed while it kept quiet.
        """
        self._save(key)

    def set_stop_hook(self, hook: Optional[Callable[[str], None]]) -> None:
        """Install a callback fired when ``/stop`` targets a chat."""
        self._stop_hook = hook

    def turn_stopped(self, key: str) -> bool:
        """Whether this chat's most recent turn was ended by ``/stop``.

        The adapter checks it before sending the turn's reply: a stopped turn
        often produces an empty answer, which would otherwise be reported to
        the chat as a "the model returned nothing" failure.
        """
        with self._global_lock:
            session = self._sessions.get(key)
        return bool(session is not None and getattr(session, "last_turn_stopped", False))

    def turn_interrupted(self, key: str) -> bool:
        """Whether a newer message preempted this chat's most recent turn.

        Like :meth:`turn_stopped`, but the cut was *soft*: the tool that was
        executing finished, so whatever the model already said is a real (if
        truncated) answer and should still be sent. Only the "empty reply
        means failure" reporting is skipped.
        """
        with self._global_lock:
            session = self._sessions.get(key)
        return bool(session is not None
                    and getattr(session, "last_turn_interrupted", False))

    def interrupt_turn(self, key: str) -> int:
        """Ask this chat's running turn to stop at its next safe boundary.

        Used when a new message must not wait for a long turn to finish: the
        model stream is aborted, the tool call in flight completes, and no
        further round is started (``ChatSession.interrupt_turns``). Returns how
        many turns were preempted; 0 when the chat is idle.
        """
        with self._global_lock:
            session = self._sessions.get(key)
        if session is None:
            return 0
        interrupt = getattr(session, "interrupt_turns", None)
        if not callable(interrupt):
            return 0
        try:
            return int(interrupt() or 0)
        except Exception:  # pragma: no cover - never break inbound handling
            log.exception(_i18n_t("qq_adapter_12c27e335a", "中断会话回合失败 %s"), key)
            return 0
    def clear(self, key: str) -> None:
        """Clear everything that makes up a chat's context.

        Three stores have to agree, otherwise ``/clear`` only *looks* like it
        worked:

        * ``ChatSession.conversation_history`` - the agent's memory;
        * ``chatlog`` - what the QQ panel (port 6701) renders as the transcript;
        * ``decisions`` - the planner decisions mixed into that same timeline.

        The panel's chat entry itself is kept (empty), so the chat stays listed
        and can be resumed straight away.
        """
        session = self.get_session(key)
        session.conversation_history.clear()
        session.reset_turn_context()
        try:
            # A fresh conversation should start with the minimal tool list
            # again; otherwise every tool loaded earlier keeps costing tokens.
            session.reset_tool_discovery()
        except Exception:
            pass
        self._save(key)
        try:
            chatlog.clear_messages(key)
        except Exception as exc:  # pragma: no cover - best effort
            log.error(_i18n_t("qq_adapter_eb4eebeb12", "清除面板聊天记录失败 {0}: {1}", (key), (exc)))
        try:
            decisions.clear_key(key)
        except Exception as exc:  # pragma: no cover - best effort
            log.error(_i18n_t("qq_adapter_97accce87e", "清除面板决策记录失败 {0}: {1}", (key), (exc)))
        if self._clear_hook is not None:
            try:
                self._clear_hook(key)
            except Exception as exc:  # pragma: no cover - best effort
                log.error(_i18n_t("qq_adapter_6a810a401e", "清除运行态上下文失败 {0}: {1}", (key), (exc)))

    def shutdown(self) -> None:
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            self._executor.shutdown(wait=False)
