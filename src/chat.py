from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import json
import os
import threading
import weakref
from collections import OrderedDict
if os.name != 'nt':
    import readline

import platform
from typing import Any, Callable, Dict, List, Optional, TYPE_CHECKING
from .models import MainModelClient, StreamInterrupted

if TYPE_CHECKING:
    from .i18n import I18n
from .stream import StreamProcessor, ProcessResult
from .commands import (CommandRegistry, Command, COMMAND_DENIED,
                       COMMAND_DISABLED, COMMAND_OK, parse_command)
from .plugin import (PluginManager, ContextInjection, PromptInjection,
                     normalize_prompt_injection, detect_platform)
from . import interaction
from .image_inputs import build_image_parts
from .tools import ToolRegistry
from .hooks import HookManager
from .summarizer import ThinkingSummarizer
from .workspace import bind_workspace, current_workspace, normalize_workspace
from .session_context import bind_mode, bind_profile, bind_session
from .permissions import ROLE_ADMIN, bind_role
from .reply_blocks import blocks_section, rich_blocks_style
from .prompt_placeholders import build_context, render_prompt
from .usage import usage_stats
from .logger import get_logger
from .cancellation import TurnCancel

log = get_logger("chat")


def _flatten_strings(results: List[Any]) -> List[str]:
    """Collect string injections, allowing a plugin to return several at once.

    Local plugins historically return a single string; a remote plugin may
    return a list (its proxy relays a list to keep multiple injections from one
    hook intact). Blank entries are dropped either way.
    """
    out: List[str] = []
    for item in results or []:
        if isinstance(item, str):
            if item.strip():
                out.append(item)
        elif isinstance(item, (list, tuple)):
            out.extend(str(sub) for sub in item
                       if isinstance(sub, str) and sub.strip())
    return out


def _flatten_injections(results: List[Any]) -> List[ContextInjection]:
    """Collect :class:`ContextInjection` values, accepting nested lists."""
    out: List[ContextInjection] = []
    for item in results or []:
        if isinstance(item, ContextInjection):
            out.append(item)
        elif isinstance(item, (list, tuple)):
            out.extend(sub for sub in item if isinstance(sub, ContextInjection))
    return out


def _flatten_prompt_injections(results: List[Any],
                               default_target: str = "system"
                               ) -> List[PromptInjection]:
    """Collect ``message:prompt_injections`` results into a stable list.

    Accepts strings, :class:`PromptInjection`, :class:`ContextInjection` and
    dicts (the remote hook bridge relays JSON), plus nested lists. Sorted by
    ``priority`` while preserving registration order inside one priority.
    """
    out: List[PromptInjection] = []

    def walk(item: Any) -> None:
        if isinstance(item, (list, tuple, set)):
            for sub in item:
                walk(sub)
            return
        inj = normalize_prompt_injection(item, default_target)
        if inj is not None and inj.content.strip():
            out.append(inj)

    for item in results or []:
        walk(item)
    out.sort(key=lambda inj: inj.priority)
    return out


# Fields of a captured step that belong in a model request. ``reasoning_content``
# is kept because DeepSeek's thinking mode refuses an assistant message that
# carries ``tool_calls`` without the reasoning that produced them.
_STEP_KEYS = ("role", "content", "name", "tool_calls", "tool_call_id",
              "reasoning_content")

# Reported as the result of a tool call the model made but that never ran
# because the turn was preempted. Every ``tool_calls`` entry must be answered
# by a ``tool`` message or the whole next request is rejected, so an unanswered
# call in a captured step list is filled with this placeholder.
_INTERRUPTED_TOOL_RESULT = (
    "(this tool call was not executed: a newer message interrupted the turn)"
)


def _normalize_interrupted_steps(steps: List[dict]) -> List[dict]:
    """Turn a partially executed model step list into a valid fragment.

    A turn that a newer message preempted may have stopped in the middle of a
    batch of tool calls: the assistant message announces every call, but only
    the ones that already finished have a ``tool`` result. Replaying that list
    verbatim makes the provider reject the request ("tool_calls must be
    followed by tool messages"), so unanswered calls get a placeholder result.
    """
    out: List[dict] = []
    waiting: List[str] = []

    def flush_placeholders() -> None:
        for call_id in waiting:
            out.append({"role": "tool", "tool_call_id": call_id,
                        "content": _INTERRUPTED_TOOL_RESULT})
        waiting.clear()

    for msg in steps or []:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "assistant":
            # A previous assistant call group that was never answered (only
            # possible when the capture itself was cut short): close it first.
            flush_placeholders()
            entry = {k: v for k, v in msg.items() if k in _STEP_KEYS}
            calls = entry.get("tool_calls")
            if isinstance(calls, list):
                waiting.extend(
                    str(call.get("id"))
                    for call in calls
                    if isinstance(call, dict) and call.get("id")
                )
            out.append(entry)
        elif role == "tool":
            call_id = str(msg.get("tool_call_id") or "")
            # Drop results whose assistant message was not captured: an orphan
            # tool message is just as invalid as a dangling tool call.
            if call_id in waiting:
                waiting.remove(call_id)
                out.append({k: v for k, v in msg.items() if k in _STEP_KEYS})
    flush_placeholders()
    return out


# Every live ``ChatSession`` in this process (CLI, each QQ chat, every WebUI
# tab). Commands that change process-wide state -- ``/persona`` switching the
# shared main client -- need to reach sessions other than the one they run in.
# A WeakSet keeps this from pinning dead sessions (the WebUI deletes sessions).
_LIVE_SESSIONS: "weakref.WeakSet[ChatSession]" = weakref.WeakSet()


def live_sessions() -> List["ChatSession"]:
    """All ``ChatSession`` objects still alive in this process.

    Returned unordered; callers that only need "the running session plus every
    other one" should treat it as a set.
    """
    return list(_LIVE_SESSIONS)


class ChatSession:
    def __init__(
        self,
        main_client: MainModelClient,
        stream_processor: StreamProcessor,
        summarizer: ThinkingSummarizer,
        command_registry: Optional[CommandRegistry] = None,
        plugin_manager: Optional[PluginManager] = None,
        tool_registry: Optional[ToolRegistry] = None,
        hook_manager: Optional[HookManager] = None,
        show_thinking: bool = True,
        i18n: Optional[Any] = None,
        workspace: Optional[str] = None,
        max_history_messages: int = 200,
        profile_manager: Optional[Any] = None,
        umo: Optional[str] = None,
        mode_manager: Optional[Any] = None,
        mode_id: Optional[str] = None,
        workspace_digest: bool = True,
        model_preset_id: Optional[str] = None,
    ):
        self.main_client = main_client
        self.processor = stream_processor
        self.summarizer = summarizer
        self.cmd_registry = command_registry or CommandRegistry()
        self.plugin_manager = plugin_manager
        self.tool_registry = tool_registry
        # Tools loaded through ``load_tools`` during this conversation, in
        # least-recently-loaded order. The registry advertises these (plus the
        # ``always_include`` set) instead of every enabled tool, which is what
        # keeps the per-request tool schema cost down.
        self._loaded_tools: "OrderedDict[str, None]" = OrderedDict()
        self._loaded_tools_lock = threading.Lock()
        self.hook_manager = hook_manager or HookManager()
        self.show_thinking = show_thinking
        self.i18n = i18n
        # Directory this conversation works in: shell cwd, resolve base for
        # relative tool paths, and the path advertised to the model.
        self._workspace: str = normalize_workspace(workspace)
        self.conversation_history: List[dict] = []
        # Cap on how many past messages are replayed to the model each turn.
        # Without this a long-lived QQ/WebUI session grows without bound, so
        # every request re-sends the whole history and both time-to-first-token
        # and the stream duration balloon (which is what makes resets likely).
        self.max_history_messages = max(0, int(max_history_messages or 0))
        self._turn_count = 0
        # When a streamed reply dies after every retry, the whole turn stops but
        # is kept resumable: this holds the model messages built so far so a
        # frontend can "continue" without redoing completed tool steps.
        self.pending_resume: Optional[dict] = None
        # Steps a *preempted* turn already completed (assistant messages with
        # tool calls + their results, and the narration between them). A newer
        # message ends the turn at its next boundary, so those steps never reach
        # ``conversation_history`` (the frontends only store the user text and
        # the partial answer). Keeping them here lets the next turn replay them
        # to the model: without this the model has no idea what tools already
        # ran, and redoes (or contradicts) them. Consumed once by ``_run_turn``.
        self.interrupted_steps: Optional[Dict[str, Any]] = None
        # ``len(history)`` when the current turn started: where the frontend
        # will append this turn's user entry once it returns. A preempted turn
        # stores it so the next turn can place the steps after that entry and
        # drop them if the history was cleared/rewound in between.
        self._turn_history_anchor: Optional[int] = None
        # --- turn cancellation (``/stop``) ---------------------------------
        # Every in-flight turn registers a :class:`TurnCancel` here, so a
        # command handler -- which runs outside the worker thread that owns the
        # stream -- can end it without holding the frontend's abort event.
        self._stop_lock = threading.Lock()
        self._active_turns: List[TurnCancel] = []
        # Callbacks run when a stop is requested even if no turn is active (the
        # QQ adapter drops its queued messages / releases ``ask_user`` there).
        self._stop_listeners: List[Callable[[], None]] = []
        # True while the most recent turn was ended by a stop instead of
        # finishing normally; frontends use it to skip half replies and to keep
        # ``message:after`` from storing a truncated exchange as a full turn.
        self.last_turn_stopped = False
        # True while the most recent turn was preempted by a newer message
        # (``interrupt_turns``): the reply is whatever was produced so far. The
        # tool that was executing was allowed to finish, so unlike a stop the
        # partial answer is still worth sending.
        self.last_turn_interrupted = False
        # True while the most recent turn was ended by the user's *soft* stop
        # (``soft_stop_turns``, the first press of the WebUI stop button): the
        # tool that was executing is allowed to finish, then the turn ends
        # without another model round. Frontends report it as a user-terminated
        # turn; pressing stop again escalates to ``request_stop`` (hard stop).
        self.last_turn_soft_stopped = False
        # Per-session configuration profile (persona / plugins / tools). The
        # profile is re-resolved at the start of every turn so route edits apply
        # to live sessions without a restart.
        self.profile_manager = profile_manager
        self.umo = umo
        # Whether the system prompt may carry the ``<workspace_sessions>`` block
        # (auto-digests of sibling sessions, see ``plugins/context_compactor``).
        # A WebUI conversation created with "inherit workspace background" off
        # starts with this ``False``: a brand-new session must not appear to
        # remember what another conversation in the same folder discussed.
        self.workspace_digest = bool(workspace_digest)
        self._profile = profile_manager.resolve(umo) if profile_manager else None
        self._profile_sig = self._profile.signature() if self._profile else None
        # Per-session execution mode (tool/plugin capability set). Re-resolved
        # at every turn so plugin mode edits and registrations apply live.
        self.mode_manager = mode_manager
        requested_mode = str(mode_id or "").strip().lower()
        if not requested_mode and mode_manager is not None:
            try:
                requested_mode = mode_manager.default_mode_id
            except Exception:
                requested_mode = ""
        self._mode_id = requested_mode or "build"
        self._mode = self._resolve_mode()
        self._mode_sig = self._mode.signature() if self._mode else None
        # Cache of the main-model client built for this profile's override, so
        # a profile may switch the main reply to another model/provider without
        # rebuilding the client on every message.
        self._main_client_override: Optional[tuple] = None
        # Per-conversation model choice. ``follow_config`` keeps the profile's
        # main_model (or the global client) in charge; an explicit preset is
        # merged over it without changing other conversations or config.json.
        from .model_presets import FOLLOW_CONFIG_ID, get_model_manager

        requested_model = str(model_preset_id or FOLLOW_CONFIG_ID).strip().lower()
        self._model_preset_id = (requested_model if requested_model == FOLLOW_CONFIG_ID
                                 or get_model_manager().get(requested_model) is not None
                                 else FOLLOW_CONFIG_ID)
        self._system_message = self._build_system_message()
        if self.plugin_manager:
            self.plugin_manager.ctx.system_message = self._system_message
        _LIVE_SESSIONS.add(self)

    @property
    def workspace(self) -> str:
        return self._workspace

    @workspace.setter
    def workspace(self, value: Optional[str]):
        """Move this conversation to another workspace.

        The system prompt advertises the workspace path, so it is rebuilt here
        to keep the model's view in sync with where tools actually run.
        """
        resolved = normalize_workspace(value)
        if resolved == getattr(self, '_workspace', None):
            return
        self._workspace = resolved
        if hasattr(self, 'main_client'):
            self._system_message = self._build_system_message()

    # ------------------------------------------------------- tool discovery

    def activate_tools(self, names, limit: Optional[int] = None) -> List[str]:
        """Remember tools the model loaded via ``load_tools``.

        Called by the ``load_tools`` handler. Returns the names that are
        still loaded after applying ``limit`` (the search tool reports only
        those as available on the next step). Ordered least-recently-used, so a
        long session that loads dozens of tools keeps the latest ones.
        """
        if isinstance(names, str):
            names = [names]
        try:
            limit = int(limit or 0)
        except (TypeError, ValueError):
            limit = 0
        accepted: List[str] = []
        with self._loaded_tools_lock:
            for raw in names or []:
                name = str(raw or "").strip()
                if not name:
                    continue
                self._loaded_tools[name] = None
                self._loaded_tools.move_to_end(name)
                accepted.append(name)
            if limit > 0:
                while len(self._loaded_tools) > limit:
                    self._loaded_tools.popitem(last=False)
            kept = [name for name in accepted if name in self._loaded_tools]
        return kept

    def activated_tool_names(self) -> List[str]:
        """Snapshot of tools loaded on demand in this conversation."""
        with self._loaded_tools_lock:
            return list(self._loaded_tools)

    def tool_discovery_state(self) -> Dict[str, Any]:
        """Persistable discovery state (frontends write this to disk).

        Cherry's durable runtime replays the tools a session loaded; this is
        the same idea for the QQ/WebUI session files. Reading it back is
        :meth:`restore_tool_discovery`; unknown tools are dropped there, so a
        plugin that was uninstalled in between cannot resurrect.
        """
        return {"loaded": self.activated_tool_names()}

    def restore_tool_discovery(self, state: Any) -> List[str]:
        """Restore previously loaded tools after a restart.

        ``state`` is :meth:`tool_discovery_state` (or a bare list of names).
        Names that are no longer registered, that belong to meta tools, or that
        the current profile/mode hides are simply not restored.
        """
        if not self._tool_discovery_enabled():
            return []
        if isinstance(state, dict):
            names = state.get("loaded")
        else:
            names = state
        if isinstance(names, str):
            names = [names]
        if not isinstance(names, (list, tuple, set)):
            return []
        registry = self.tool_registry
        known = set(registry.names()) if registry is not None else set()
        keep: List[str] = []
        for raw in names:
            name = str(raw or "").strip()
            if not name or name not in known:
                continue
            tool = registry.get(name)
            if tool is None or getattr(tool, "meta", False):
                continue
            keep.append(name)
        cfg = getattr(registry, "disclosure", None) or {}
        return self.activate_tools(keep, limit=cfg.get("max_active_tools"))

    def reset_tool_discovery(self) -> None:
        """Forget loaded tools (called when the conversation is cleared)."""
        with self._loaded_tools_lock:
            self._loaded_tools.clear()

    def _tool_discovery_enabled(self) -> bool:
        cfg = getattr(self.tool_registry, "disclosure", None)
        return bool(cfg and cfg.get("enabled"))

    def _remember_used_tool(self, name: str) -> None:
        """Keep a directly-called tool advertised on the following rounds."""
        if not self._tool_discovery_enabled():
            return
        tool = self.tool_registry.get(name)
        if tool is None or getattr(tool, "meta", False):
            return
        cfg = self.tool_registry.disclosure or {}
        self.activate_tools([name], limit=cfg.get("max_active_tools"))

    def _tools_section(self) -> str:
        """Deferred-tools block for the system prompt.

        Only tools that are actually deferred are described: everything else is
        already in the request's ``tools`` list, so listing it would just
        duplicate the schemas (this is Cherry Studio's ``deferredTools``
        section). ``self`` is passed explicitly because the prompt is also
        built outside a turn (constructor, workspace change), where nothing is
        bound to :mod:`src.session_context`.
        """
        registry = getattr(self, "tool_registry", None)
        if registry is None or not self._tool_discovery_enabled():
            return ""
        mode = getattr(self, "_mode", None)
        try:
            with bind_profile(getattr(self, "_profile", None)), bind_mode(mode):
                _, deferred = registry.exposed_and_deferred(self)
        except Exception:
            log.exception(_i18n_t("chat_819de169d7", "构建工具索引失败，本次跳过"))
            return ""
        if not deferred:
            return ""
        from .tool_discovery import build_tool_section

        section = build_tool_section(
            deferred, getattr(registry, "disclosure", None),
            persona_only=bool(getattr(mode, "persona_only", False)),
            owner_of=registry.owner_name,
        )
        return section + "\n" if section else ""

    # ------------------------------------------------------- turn cancellation

    def add_stop_listener(self, callback: Callable[[], None]) -> None:
        """Register a callback fired whenever ``/stop`` targets this session.

        It runs even when no turn is in flight: a frontend may have queued
        messages or a blocked ``ask_user`` waiting for the next turn, and both
        are part of what "stop the current work" means.
        """
        if not callable(callback):
            return
        with self._stop_lock:
            self._stop_listeners.append(callback)

    def _begin_turn_cancel(self, external: Optional[Any] = None) -> TurnCancel:
        token = TurnCancel(external)
        with self._stop_lock:
            self._active_turns.append(token)
            self.last_turn_stopped = False
            self.last_turn_interrupted = False
            self.last_turn_soft_stopped = False
        return token

    def _end_turn_cancel(self, token: TurnCancel) -> None:
        with self._stop_lock:
            try:
                self._active_turns.remove(token)
            except ValueError:
                pass

    def is_generating(self) -> bool:
        with self._stop_lock:
            return bool(self._active_turns)

    @staticmethod
    def _cancel_kwargs(client, cancel_event) -> dict:
        """Keywords that make ``client`` abort its HTTP request early.

        Only the main reply client understands ``cancel_event``; summary,
        vision and sub-agent clients never receive it, so ``/stop`` cannot
        interrupt them.
        """
        if cancel_event is None or not getattr(client, "supports_cancel", False):
            return {}
        return {"cancel_event": cancel_event}

    def request_stop(self) -> int:
        """Stop every turn running in this session; returns how many.

        This is the "stop all tasks of this session" switch: the main model
        stream is cut, tools registered a killer are terminated right away
        (``execute_shell`` kills its whole process group), and listeners drop
        queued messages / release a blocked ``ask_user``. Auxiliary model calls
        (thinking summaries, memory writes, vision) are not interrupted.

        The WebUI stop button only calls this on its *second* press, while a
        :meth:`soft_stop_turns` is still unwinding: the first press must not
        kill a tool that is halfway through its side effect.
        """
        with self._stop_lock:
            tokens = list(self._active_turns)
            if tokens:
                self.last_turn_stopped = True
                # A hard stop supersedes a soft one: the frontend must report
                # the force-kill, not the graceful request it escalated from.
                self.last_turn_soft_stopped = False
            listeners = list(self._stop_listeners)
        # A stop supersedes any half-finished turn that was waiting for a
        # "continue": keeping it would let the next click resume work the user
        # just cancelled.
        self.pending_resume = None
        for token in tokens:
            token.set()
        for callback in listeners:
            try:
                callback()
            except Exception:
                log.exception(_i18n_t("chat_359833718d", "停止回调执行失败"))
        return len(tokens)

    def interrupt_turns(self) -> int:
        """Ask every running turn to end at its next safe boundary.

        This is the "a newer message supersedes this turn" path used by the QQ
        and WebUI queues: the main-model stream is aborted, but tools are *not*
        killed -- the call that is already executing finishes, and the loop
        then stops instead of starting another round. The work completed so far
        (tool results and the narration around them) is carried into the next
        turn's model context, so the newer message continues from what already
        ran instead of the model redoing it blind. Frontends tell the two
        cases apart with :attr:`last_turn_interrupted` (the partial answer is
        still a real answer) versus :attr:`last_turn_stopped`.

        Returns how many turns were asked to stop (0 when the session is idle).
        """
        with self._stop_lock:
            tokens = list(self._active_turns)
            if tokens:
                self.last_turn_interrupted = True
        for token in tokens:
            token.interrupt()
        return len(tokens)

    def soft_stop_turns(self) -> int:
        """User pressed stop once: end the turn after the running tool finishes.

        The model stream is cut at its next chunk and no further tool round is
        started, but the tool that is already executing is *not* killed -- it
        runs to completion. Its result is not folded into another model round;
        instead the steps completed so far are kept for the next turn
        (:meth:`_capture_interrupted_steps`), so a follow-up message still sees
        what already ran. That makes the first press safe (a half-finished
        ``ls`` / download keeps its side effect) while ending the turn as soon
        as that call returns.

        A stuck tool therefore does not make the button feel dead: the request
        is accepted immediately (the frontend shows a "stopping" notice), and a
        second press while the turn is still unwinding escalates to
        :meth:`request_stop`, which fires the registered killers right away and
        terminates everything this session is doing.

        Returns how many turns were asked to stop (0 when the session is idle).
        """
        with self._stop_lock:
            tokens = list(self._active_turns)
            if tokens:
                self.last_turn_soft_stopped = True
                # Also an interrupt: the loop already knows to stop at its next
                # boundary and to skip ``message:after`` for the cut turn.
                self.last_turn_interrupted = True
        for token in tokens:
            token.interrupt()
        return len(tokens)

    # ------------------------------------------------ preempted turn context

    def reset_turn_context(self) -> None:
        """Forget the steps captured from a preempted turn.

        Called when the conversation is cleared: replaying tool calls that ran
        in a context the user just wiped would be worse than losing them.
        """
        self.interrupted_steps = None

    def _capture_interrupted_steps(self, steps: List[dict],
                                   cancel_event: Optional[Any] = None) -> None:
        """Keep the completed steps of a turn that is being preempted.

        Called from :meth:`_continue_loop` when a soft interrupt ends the turn.
        The steps are replayed to the model on the next turn (see
        :meth:`_take_interrupted_steps`), so an answer that was cut by a newer
        message still carries the text and tool results already produced
        instead of making the model start over with no memory of them.

        A hard ``/stop`` deliberately captures nothing: the user asked for the
        work to disappear, and its tool results may be half-written garbage.
        """
        if cancel_event is None or not getattr(cancel_event, "interrupted", False):
            return
        captured = _normalize_interrupted_steps(steps)
        if not captured:
            return
        self.interrupted_steps = {
            "steps": captured,
            "anchor": getattr(self, "_turn_history_anchor", None),
        }
        log.debug(_i18n_t("chat_interrupted_steps", "保存被抢占回合的中间步骤: %d 条"),
                  len(captured))

    def _take_interrupted_steps(self, history: list) -> tuple:
        """Return ``(steps, position)`` to splice into this turn's messages.

        ``position`` is an index into the history that ``_run_turn`` turns into
        ``model_history`` (one entry per history entry). ``None`` means there is
        nothing to replay -- either no turn was preempted or the history no
        longer contains the point it belonged to (``/clear``, a regenerate that
        rewound past it, or a turn that was detached before recording itself).

        A preempted turn is otherwise represented in history by its user entry
        (and, when it produced text, a partial assistant reply), so the steps go
        right after the user entry and before that partial answer.
        """
        state = self.interrupted_steps
        if not state:
            return None, 0
        self.interrupted_steps = None
        steps = list(state.get("steps") or [])
        if not steps:
            return None, 0
        anchor = state.get("anchor")
        if anchor is None:
            # Resumed turn without a recorded anchor: append before the new
            # user message, which is where the previous exchange ends.
            return steps, len(history)
        if anchor < 0 or len(history) <= anchor:
            return None, 0
        entry = history[anchor]
        if not isinstance(entry, dict) or entry.get("role") != "user":
            return None, 0
        # The preempted exchange must still be the tail of the history: its user
        # entry alone, or that entry plus the partial answer the frontend stored
        # behind it. Anything else means the history was trimmed, cleared or
        # rewound since -- the steps no longer belong to the conversation.
        tail = len(history) - anchor
        if tail == 1:
            return steps, anchor + 1
        if tail == 2:
            reply = history[anchor + 1]
            if isinstance(reply, dict) and reply.get("role") == "assistant":
                return steps, anchor + 1
        return None, 0

    def _active_persona(self) -> tuple:
        """Return ``(character_id, system_prompt)`` for the active profile.

        A profile persona (when set) overrides the globally configured
        character; otherwise the shared main-model values are used.
        """
        profile = getattr(self, "_profile", None)
        if profile is not None and profile.persona:
            character_id = profile.persona.get("character_id") or self.main_client.character_id
            system_prompt = profile.persona.get("system_prompt") or self.main_client.system_prompt
            return character_id, system_prompt
        return self.main_client.character_id, self.main_client.system_prompt

    def _render_persona(self, system_prompt: str, character_id: str) -> str:
        """Expand ``{PLACEHOLDER}`` tokens in the persona's system prompt.

        The raw text stays untouched in config.json / personas.json (that is
        what the admin pages show); only the copy sent to the model is
        rendered, on every build, so clock tokens such as ``{TIME}`` and
        session-dependent ones such as ``{WORKSPACE}`` are always current.
        """
        if not system_prompt or "{" not in system_prompt:
            return system_prompt or ""
        profile = getattr(self, "_profile", None)
        mode = getattr(self, "_mode", None)
        try:
            model = self._effective_main_client().model
        except Exception:
            model = getattr(self.main_client, "model", "") or ""
        context = build_context(
            character_id=character_id or "",
            bot_name=getattr(profile, "bot_name", "") if profile is not None else "",
            model=model,
            mode=getattr(mode, "id", "") or "" if mode is not None else "",
            mode_name=getattr(mode, "name", "") or "" if mode is not None else "",
            workspace=getattr(self, "_workspace", "") or "",
        )
        return render_prompt(system_prompt, context)

    def _main_model_override(self) -> Optional[dict]:
        """Connection overrides from the profile and this session's model choice."""
        from .model_presets import FOLLOW_CONFIG_ID, get_model_manager

        profile = getattr(self, "_profile", None)
        override = getattr(profile, "main_model", None) if profile is not None else None
        override = dict(override) if isinstance(override, dict) else {}
        preset_id = getattr(self, "_model_preset_id", FOLLOW_CONFIG_ID)
        if preset_id != FOLLOW_CONFIG_ID:
            preset = get_model_manager().get(preset_id)
            if preset is not None:
                override.update(preset.config_fields(base=override))
            else:
                self._model_preset_id = FOLLOW_CONFIG_ID
        return override or None

    @property
    def model_preset_id(self) -> str:
        from .model_presets import FOLLOW_CONFIG_ID

        return getattr(self, "_model_preset_id", FOLLOW_CONFIG_ID)

    def set_model_preset(self, preset_id: str):
        """Select a model for this conversation only; return its preset/None."""
        from .model_presets import FOLLOW_CONFIG_ID, get_model_manager

        pid = str(preset_id or "").strip().lower() or FOLLOW_CONFIG_ID
        preset = get_model_manager().get(pid)
        if preset is None:
            raise ValueError(f"Unknown model: {pid}")
        self._model_preset_id = pid
        self._main_client_override = None
        return preset

    def effective_model(self) -> Dict[str, Any]:
        """Browser-safe description of the model this session really uses.

        ``follow_config`` is profile-aware: a profile's ``main_model`` wins,
        while a profile without that override keeps the global config model.
        Explicit selections are resolved through the preset manager as before.
        """
        from .model_presets import FOLLOW_CONFIG_ID, get_model_manager, infer_provider

        client = self._effective_main_client()
        selection = self.model_preset_id
        preset = (get_model_manager().get(selection)
                  if selection != FOLLOW_CONFIG_ID else None)
        profile = getattr(self, "_profile", None)
        has_profile_model = bool(
            profile is not None
            and isinstance(getattr(profile, "main_model", None), dict)
            and profile.main_model
        )
        if preset is not None:
            source = preset.source
        else:
            source = "profile" if has_profile_model else "config"
        return {
            "selection_id": selection,
            "model": str(getattr(client, "model", "") or ""),
            "provider": infer_provider(str(getattr(client, "base_url", "") or "")),
            "base_url": str(getattr(client, "base_url", "") or ""),
            "supports_vision": bool(getattr(client, "supports_vision", False)),
            "source": source,
            "profile_id": str(getattr(profile, "id", "") or "")
                          if profile is not None and not getattr(profile, "is_default", False) else "",
            "profile_name": str(getattr(profile, "name", "") or "")
                            if profile is not None and not getattr(profile, "is_default", False) else "",
        }

    def _effective_main_client(self):
        """The main reply client for this session, honouring its profile.

        A profile without ``main_model`` keeps sharing the global client, so
        hot-reloading the global model still applies everywhere. A profile
        with an override gets a cached clone; the cache key covers both the
        override and the base client's connection settings, so editing the
        global model (WebUI admin / config.json) also refreshes clones.
        """
        override = self._main_model_override()
        if not override:
            return self.main_client

        base = self.main_client
        try:
            base_sig = (
                base.api_key, base.base_url, base.model,
                json.dumps(base.params or {}, sort_keys=True, ensure_ascii=False),
                base.supports_vision, base.timeout, base.max_retries,
                base.resume_interrupted_stream,
            )
        except Exception:
            base_sig = None
        signature = (json.dumps(override, sort_keys=True, ensure_ascii=False), base_sig)
        cached = getattr(self, "_main_client_override", None)
        if cached is not None and cached[0] == signature:
            return cached[1]
        try:
            client = base.clone(override)
        except Exception as exc:  # bad override must not break the turn
            log.error(_i18n_t("chat_0e4e2bb18d", "配置档案主模型创建失败，回退全局模型: {0}", (exc)))
            return base
        # Persona is owned by the profile / global config, not by the model
        # override, and may have been hot-updated by the WebUI.
        client.character_id = base.character_id
        client.system_prompt = base.system_prompt
        self._main_client_override = (signature, client)
        return client

    def _refresh_profile(self) -> None:
        """Re-resolve the profile and rebuild the system prompt when it changed."""
        manager = getattr(self, "profile_manager", None)
        if manager is None:
            return
        try:
            profile = manager.resolve(self.umo)
        except Exception:
            return
        signature = profile.signature()
        if signature == getattr(self, "_profile_sig", None):
            return
        self._profile = profile
        self._profile_sig = signature
        self._system_message = self._build_system_message()
        if self.plugin_manager:
            self.plugin_manager.ctx.system_message = self._system_message

    @property
    def profile(self):
        """The configuration profile currently in effect for this session."""
        return getattr(self, "_profile", None)

    def _resolve_mode(self):
        """Return the effective mode object for ``_mode_id`` (or ``None``)."""
        manager = getattr(self, "mode_manager", None)
        if manager is None:
            return None
        try:
            mode = manager.resolve(getattr(self, "_mode_id", None))
        except Exception:
            return None
        # A plugin mode may have disappeared (plugin unloaded/disabled); fall
        # back to the default mode instead of leaving the session mode-less.
        if getattr(self, "_mode_id", None) != mode.id:
            self._mode_id = mode.id
        return mode

    def _refresh_mode(self) -> None:
        """Re-resolve the mode and rebuild the system prompt when it changed."""
        if getattr(self, "mode_manager", None) is None:
            return
        previous_id = getattr(self, "_mode_id", None)
        mode = self._resolve_mode()
        signature = mode.signature() if mode is not None else None
        if signature == getattr(self, "_mode_sig", None) and mode is not None \
                and previous_id == mode.id:
            return
        self._mode = mode
        self._mode_sig = signature
        if hasattr(self, "main_client"):
            self._system_message = self._build_system_message()
            if self.plugin_manager:
                self.plugin_manager.ctx.system_message = self._system_message

    @property
    def active_mode(self):
        """The execution mode currently in effect for this session."""
        return getattr(self, "_mode", None)

    @property
    def active_mode_id(self) -> str:
        # A plugin can unregister its mode at any time; report the effective
        # fallback immediately (the full object is refreshed on the next turn).
        manager = getattr(self, "mode_manager", None)
        mode_id = getattr(self, "_mode_id", None)
        if manager is not None and mode_id:
            try:
                if manager.get(mode_id) is None:
                    return manager.default_mode_id
            except Exception:
                pass
        mode = getattr(self, "_mode", None)
        if mode is not None:
            return mode.id
        return mode_id or "build"

    def set_mode(self, mode_id: str):
        """Switch this session to ``mode_id``.

        Returns the applied :class:`src.modes.Mode`, or ``None`` when the mode
        does not exist. The system prompt is rebuilt immediately so the very
        next turn is framed by the new mode.
        """
        manager = getattr(self, "mode_manager", None)
        if manager is None:
            return None
        mode = manager.get(mode_id)
        if mode is None:
            return None
        self._mode_id = mode.id
        self._mode = mode
        self._mode_sig = mode.signature()
        if hasattr(self, "main_client"):
            self._system_message = self._build_system_message()
            if self.plugin_manager:
                self.plugin_manager.ctx.system_message = self._system_message
        return mode

    def _collect_guidance_injections(self, target: str, mode: Any,
                                     platform: Optional[str] = None,
                                     message: str = "") -> List[PromptInjection]:
        """Collect opt-in conversation guidance from plugins.

        Only modes that set ``guidance_injections=True`` (the 「日常」 mode does)
        receive this hook. That keeps pure-chat modes free of task prompts
        while still letting a frontend explain its own conventions -- e.g. the
        QQ adapter teaching the ``---`` split marker, or a future adapter
        describing its inline tags.

        ``target`` is ``"system"`` or ``"user"``; plugins choose per fragment.
        Failures are logged and skipped: guidance is advisory and must never
        prevent a session from being built.
        """
        if mode is None or not getattr(mode, "guidance_injections", False):
            return []
        try:
            with bind_workspace(self.workspace), bind_session(self), \
                    bind_profile(getattr(self, "_profile", None)), \
                    bind_mode(mode):
                results = self.hook_manager.emit(
                    "message:prompt_injections",
                    target=target,
                    mode=mode,
                    mode_id=str(getattr(mode, "id", "") or ""),
                    platform=platform,
                    message=message,
                )
        except Exception as exc:
            log.exception(_i18n_t("chat_ddced08e87", "收集对话提示注入失败，本次跳过: %s"), exc)
            return []
        injections = _flatten_prompt_injections(results, target)
        return [inj for inj in injections if inj.target == target]

    def _build_system_message(self) -> dict:
        with bind_workspace(self.workspace):
            workspace = current_workspace()
        character_id, system_prompt = self._active_persona()
        system_prompt = self._render_persona(system_prompt, character_id)
        mode = getattr(self, "_mode", None)
        mode_section = ""
        if mode is not None:
            mode_lines = [
                "## Mode",
                f"- Current mode: {mode.name} ({mode.id})",
            ]
            if mode.description:
                mode_lines.append(f"- {mode.description}")
            if mode.prompt.strip():
                mode_lines.append("")
                mode_lines.append(mode.prompt.strip())
            mode_section = "\n".join(mode_lines) + "\n\n"

        tools_section = self._tools_section()

        if getattr(mode, "persona_only", False):
            # Pure roleplay / daily-chat: keep only the character card and the
            # mode's own instructions. The default agent framing (identity,
            # environment, workspace, plugin annotation guide and rich reply
            # blocks) is deliberately omitted so it cannot turn the
            # conversation into a task-execution session.
            parts = []
            if (system_prompt or "").strip():
                parts.append(f"## Character settings\n{system_prompt.strip()}")
            if mode_section.strip():
                parts.append(mode_section.strip())
            # On-demand tool discovery still has to reach a roleplay model,
            # otherwise it would see only ``load_tools`` and no clue what it
            # can load. Its wording is explicitly "never mention this".
            if tools_section.strip():
                parts.append(tools_section.strip())
            content = "\n\n".join(parts)
            if content:
                content += "\n\n"
        else:
            # Rich reply blocks are painted by every built-in frontend, just
            # differently (WebUI cards, CLI panels, QQ plain text). The syntax
            # is a rendering contract, so it is stated before the character
            # settings but explicitly not overridable by them (a persona owns
            # tone, not the fence syntax the frontend parses). Unknown
            # frontends get nothing.
            style = rich_blocks_style(getattr(self, "umo", None))
            rich_section = f"{blocks_section(style)}\n" if style else ""
            content = (
                "## Basic Information\n"
                "- You are an AI model running in the cloud, and you can remotely operate the user's computer (read/write files, run commands).\n"
                "- You can assist the user in operating the computer, including writing large files and executing commands.\n"
                f"- Your model name is: {self._effective_main_client().model}\n"
                "- This section is injected by the program at startup. It is only the\n"
                "  default framing: if it conflicts with the character settings below\n"
                "  (identity, name, tone, relationship with the user, ...), the\n"
                "  character settings win.\n\n"
                "## Current character\n"
                f"- Character ID: {character_id}\n\n"
                f"{rich_section}"
                "## Character settings\n"
                f"{system_prompt}\n\n"
                "## Environment\n"
                f"- OS: {platform.system()} {platform.release()}\n"
                f"- User: {os.getlogin()}\n"
                # Deliberately no clock here: the wall clock changes every
                # turn and would break DeepSeek/OpenAI prefix caching for
                # everything that follows. The datetime_info plugin injects
                # <time_info> into each user message instead.
                "- The current date/time is injected per turn as <time_info> "
                "inside the user message; read it from there.\n"
                "\n"
                f"{mode_section}"
                f"{tools_section}"
                "## Workspace\n"
                f"- Current workspace (project root): {workspace}\n"
                "- Shell commands and executed code run inside this directory.\n"
                "- Relative paths given to file tools (read_file / write_file / edit_file / "
                "grep / glob / list_files) are resolved against this directory, not the "
                "process working directory.\n"
                "- Prefer workspace-relative paths; use absolute paths only to reach "
                "outside the workspace.\n\n"
                "## Message Annotations\n"
                "Your conversation may include XML annotations injected by plugins to provide additional context.\n"
                "- `<context_injection>` — Wraps supplemental context from plugins. This is NOT the user speaking.\n"
                "  Content inside this tag is additional context provided by plugins to assist you.\n"
                "  Each plugin uses its own tag (e.g., `<memory>` for memory retrieval results).\n"
                "- Treat injected context as supplementary information, not direct user communication.\n\n"
            )

        injections = []
        if getattr(mode, "system_injections", True):
            with bind_workspace(self.workspace), bind_session(self), \
                    bind_profile(getattr(self, "_profile", None)), \
                    bind_mode(mode):
                try:
                    results = self.hook_manager.emit('message:system_injections')
                except Exception as exc:
                    # Hook results are advisory. A misbehaving (or remote)
                    # plugin must never prevent a session from being built:
                    # the WebUI creates sessions on the socket.io thread, and
                    # an exception here surfaces as "cannot create session".
                    log.exception(_i18n_t("chat_081497d1c0", "收集系统注入失败，本次跳过注入: %s"), exc)
                    results = []
            injections = _flatten_strings(results)
        if injections:
            content += "\n" + "\n".join(injections) + "\n"

        # Opt-in conversation guidance (segmentation markers, inline tags, ...).
        # Deliberately separate from ``message:system_injections``: a pure-chat
        # daily mode keeps task prompts out but still wants the frontend's own
        # conventions explained.
        guidance = self._collect_guidance_injections("system", mode)
        guidance_blocks = [inj.content.strip() for inj in guidance
                           if inj.content.strip()]
        if guidance_blocks:
            content += ("\n## Plugin guidance\n\n"
                        + "\n\n".join(guidance_blocks) + "\n")

        return {"role": "system", "content": content}

    def _build_user_message_with_injections(self, user_message: str,
                                            platform: Optional[str] = None) -> str:
        if platform is None:
            platform = detect_platform(user_message)
        results = self.hook_manager.emit('message:context_injections',
                                         message=user_message,
                                         platform=platform)
        injections = _flatten_injections(results)
        # Conversation guidance aimed at the user message rides along with the
        # ordinary context injections, so the model sees it next to the text it
        # refers to (e.g. "write this marker on its own line to split").
        mode = getattr(self, "_mode", None)
        for guidance in self._collect_guidance_injections(
                "user", mode, platform=platform, message=user_message):
            injections.append(ContextInjection(
                tag=guidance.tag, content=guidance.content,
                position=guidance.position))

        if not injections:
            return user_message

        prefixes = [inj for inj in injections if inj.position == "before"]
        suffixes = [inj for inj in injections if inj.position == "after"]

        parts = []

        if prefixes:
            inner = "\n".join(
                f"<{inj.tag}>\n{inj.content}\n</{inj.tag}>" for inj in prefixes
            )
            parts.append(f"<context_injection>\n{inner}\n</context_injection>")

        parts.append(user_message)

        if suffixes:
            inner = "\n".join(
                f"<{inj.tag}>\n{inj.content}\n</{inj.tag}>" for inj in suffixes
            )
            parts.append(f"<context_injection>\n{inner}\n</context_injection>")

        return "\n\n".join(parts)

    def _create_processor(self, callbacks: Optional[Dict[str, Callable]] = None,
                          terminal_output: bool = True,
                          thinking_stream: bool = True) -> StreamProcessor:
        return StreamProcessor(
            self.summarizer,
            char_delay=self.processor.char_delay,
            show_thinking=self.show_thinking,
            terminal_output=terminal_output,
            callbacks=callbacks or {},
            i18n=self.i18n,
            summarize_thinking=getattr(self.processor, 'summarize_thinking', True),
            thinking_group_size=getattr(self.processor, 'thinking_group_size', 4),
            thinking_stream=thinking_stream,
        )

    def _build_cli_help(self, args: Optional[List[str]] = None) -> str:
        """Help listing used only by the terminal CLI.

        Other frontends (WebUI / QQ) reuse the same renderer through the admin
        plugin, but the terminal owns a few built-in meta commands handled
        directly by :meth:`_handle_slash_command` — ``/exit`` (alias ``/quit``)
        and ``/clear`` — which are *not* part of the command registry. They are
        passed in as ``extra_commands`` so they appear in the core group.
        """
        from .command_help import render_command_overview, render_command_usage

        exit_desc = "Exit the program"
        clear_desc = "Clear conversation history"
        if self.i18n:
            exit_desc = self.i18n.t("exit_command", "Exit the program")
            clear_desc = self.i18n.t("clear_command", "Clear conversation history")

        query = next(
            (str(a).strip() for a in (args or []) if str(a).strip()), ""
        ).lstrip("/")
        if query:
            text = render_command_usage(self.cmd_registry, query, self.i18n,
                                        platform="cli")
            if text:
                return text
        return render_command_overview(
            self.cmd_registry,
            self.i18n,
            platform="cli",
            extra_commands=[
                ("exit", ["quit"], exit_desc),
                ("clear", [], clear_desc),
            ],
        )

    @staticmethod
    def _print_command_output(text: str) -> None:
        """Print one command result, painting help pages as Markdown.

        Most command output is a path or a status line and must be printed
        verbatim (Rich Markdown would reflow it). The pages built by
        :mod:`src.command_help` *are* Markdown, and are recognised by their
        level-2 heading; printing those raw would show literal ``##`` markers.
        """
        from .command_help import is_rendered_markdown

        if is_rendered_markdown(text):
            from .renderer import print_markdown

            print_markdown(text)
        else:
            print(text)

    def _handle_slash_command(self, raw: str) -> Optional[bool]:
        # The command name is the first whitespace-delimited token only; the
        # rest of the line is argument data (a prompt can be long and contain
        # newlines, and must never be mistaken for part of the command name).
        parsed = parse_command(raw)
        cmd_name = parsed.name if parsed is not None else raw.lstrip("/").strip()
        args = parsed.args if parsed is not None else []

        if cmd_name in ('exit', 'quit'):
            goodbye_msg = "👋 Goodbye!"
            if self.i18n:
                goodbye_msg = f"👋 {self.i18n.t('goodbye')}"
            print(goodbye_msg)
            self.hook_manager.emit('session:end')
            return False
        if cmd_name == 'clear':
            self.conversation_history.clear()
            self.reset_turn_context()
            self.reset_tool_discovery()
            clear_msg = "✅ History cleared."
            if self.i18n:
                clear_msg = f"✅ {self.i18n.t('history_cleared')}"
            print(clear_msg)
            return True

        # Bind the session profile/mode so /help, /tools and /mode only see what
        # is enabled for this session's configuration profile and mode. The
        # terminal is driven by the machine owner, so it always runs as admin.
        self._refresh_profile()
        self._refresh_mode()
        with bind_session(self), bind_profile(getattr(self, "_profile", None)), \
                bind_mode(getattr(self, "_mode", None)), bind_role(ROLE_ADMIN):
            # The terminal CLI renders /help itself so the built-in meta commands
            # (/exit, /quit, /clear) appear alongside the plugin commands. Other
            # frontends keep using the registry-provided help unchanged.
            resolved = self.cmd_registry.get(cmd_name)
            if resolved is not None and resolved.name == 'help':
                self._print_command_output(self._build_cli_help(args))
                return True

            # Announce slow commands (image generation) *before* running them,
            # and flush immediately: the handler blocks the REPL, so without
            # this the user stares at an empty terminal until it finishes.
            notice = self.cmd_registry.notice_for(cmd_name, args)
            if notice:
                print(notice, flush=True)

            status, result = self.cmd_registry.execute_detailed(cmd_name, args)
            if status == COMMAND_OK:
                if result is not None and str(result).strip():
                    self._print_command_output(result)
                elif self.i18n:
                    print(self.i18n.t("command_no_output", "（命令无输出）"))
                else:
                    print("(command produced no output)")
                return True

            if status == COMMAND_DENIED:
                forbidden_msg = (
                    f"Command /{cmd_name} requires administrator permission"
                )
                if self.i18n:
                    forbidden_msg = self.i18n.t(
                        "command_forbidden",
                        "命令 /{cmd} 需要管理员权限（发送 /help 查看可用命令）",
                        cmd=cmd_name,
                    )
                print(forbidden_msg)
                return True

            if status == COMMAND_DISABLED:
                unavailable_msg = (
                    f"Command /{cmd_name} exists but the plugin that owns it is "
                    "not enabled in the active profile"
                )
                if self.i18n:
                    unavailable_msg = self.i18n.t(
                        "command_unavailable",
                        "命令 /{cmd} 存在，但当前配置档案没有启用它所属的插件",
                        cmd=cmd_name,
                    )
                print(unavailable_msg)
                return True

            unknown_msg = f"Unknown command: /{cmd_name}"
            if self.i18n:
                unknown_msg = self.i18n.t("unknown_command", cmd=cmd_name)
            print(unknown_msg)
            return True

    def _begin_turn(self, message: str) -> None:
        """Emit the per-turn start hooks and bump the turn counter.

        Kept separate from ``_process_with_history`` so non-CLI frontends
        (e.g. the WebUI worker thread) can drive the same lifecycle.
        """
        self._turn_count += 1
        log.debug(_i18n_t("chat_6e13e43995", "回合开始: #%d (workspace=%s)"), self._turn_count, self._workspace)
        self._refresh_profile()
        self._refresh_mode()
        with bind_profile(getattr(self, "_profile", None)), \
                bind_mode(getattr(self, "_mode", None)), \
                bind_workspace(self.workspace), bind_session(self):
            self.hook_manager.emit('conversation:before_turn', message=message,
                                   history=self.conversation_history,
                                   turn_count=self._turn_count)
            self.hook_manager.emit('message:before', message=message)

    def _finish_turn(self, message: str, final_answer: str,
                     hook_message: Optional[str] = None) -> None:
        """Emit the per-turn end hooks and run registered turn intervals.

        ``hook_message`` lets a frontend feed an annotated message (e.g. the
        WebUI ``<web_user>`` block) to memory plugins while keeping the clean
        text for history and other hooks.
        """
        log.debug(_i18n_t("chat_275a90f237", "回合结束: #%d (answer_len=%d)"), self._turn_count, len(final_answer or ""))
        # Bind the whole turn context, not just the profile: ``message:after``
        # is forwarded to remote plugin hosts too, and they need the session
        # (umo/session_id/persona) and workspace to write per-session data to
        # the right place. Without bind_session here the remote payload loses
        # the session identity and falls back to defaults.
        with bind_profile(getattr(self, "_profile", None)), \
                bind_mode(getattr(self, "_mode", None)), \
                bind_workspace(self.workspace), bind_session(self):
            # A stopped turn has no complete answer to hand to memory /
            # transcript plugins: an empty or half-sentence "reply" stored as a
            # finished turn poisons every later recall. A *preempted* turn (a
            # newer message cut it) is the same: what it produced is a fragment,
            # not an answer worth remembering. ``conversation:after_turn``
            # still fires (frontends use it for bookkeeping such as persisting
            # the CLI's current topic).
            if self.last_turn_stopped or self.last_turn_interrupted:
                log.debug(_i18n_t("chat_22252fae1c", "回合 #%d 被停止/抢占，跳过 message:after"), self._turn_count)
            else:
                self.hook_manager.emit('message:after',
                                       message=hook_message if hook_message is not None else message,
                                       answer=final_answer)
            self.hook_manager.emit('conversation:after_turn', message=message,
                                   response=final_answer, history=self.conversation_history,
                                   turn_count=self._turn_count)

            if self.plugin_manager:
                for name, interval, callback in self.plugin_manager.ctx._turn_intervals:
                    if self._turn_count % interval == 0:
                        try:
                            callback(turn_count=self._turn_count, history=self.conversation_history)
                        except Exception:
                            pass

    def chat_loop(self):
        log.info(_i18n_t("chat_06757cc70a", "CLI 会话开始 (workspace=%s)"), self._workspace)
        self.hook_manager.emit('chat:before_loop', session=self)

        running_msg = "🧠 AI Agent is running"
        help_msg = "💡 Type /help for available commands"
        thinking_disabled_msg = "🔇 Thinking display is disabled"
        if self.i18n:
            running_msg = f"🧠 {self.i18n.t('ai_agent_running')}"
            help_msg = f"💡 {self.i18n.t('type_help')}"
            thinking_disabled_msg = f"🔇 {self.i18n.t('thinking_disabled')}"

        print("\n" + "=" * 60)
        print(running_msg)
        print(help_msg)
        if not self.show_thinking:
            print(thinking_disabled_msg)
        print("=" * 60)

        while True:
            raw = input(">>> ").strip()
            if not raw:
                continue

            if raw.startswith('/'):
                cont = self._handle_slash_command(raw)
                if cont is False:
                    break
                if cont is True:
                    continue

            self._begin_turn(raw)
            final_answer = self._process_with_history(raw, self.conversation_history)

            self.conversation_history.append({"role": "user", "content": raw})
            self.conversation_history.append({"role": "assistant", "content": final_answer})
            self._finish_turn(raw, final_answer)

        self.hook_manager.emit('chat:after_loop', session=self)
        log.info(_i18n_t("chat_b3c4f2045f", "CLI 会话结束"))

    def _process_with_history(self, user_message: str, history: list,
                              callbacks: Optional[Dict[str, Callable]] = None,
                              images: Optional[List[str]] = None,
                              platform: Optional[str] = None,
                              asker: Optional[Callable[..., str]] = None,
                              cancel_event: Optional[Any] = None,
                              thinking_stream: bool = True) -> str:
        processor = self._create_processor(
            callbacks=callbacks,
            terminal_output=(callbacks is None or not callbacks),
            thinking_stream=thinking_stream,
        )
        return self._process_message_internal(user_message, history, processor,
                                              callbacks=callbacks, images=images,
                                              platform=platform, asker=asker,
                                              cancel_event=cancel_event)

    def _process_message_internal(self, user_message: str, history: list,
                                   processor: StreamProcessor,
                                   callbacks: Optional[Dict[str, Callable]] = None,
                                   images: Optional[List[str]] = None,
                                   platform: Optional[str] = None,
                                   asker: Optional[Callable[..., str]] = None,
                                   cancel_event: Optional[Any] = None) -> str:
        resolved_platform = platform or detect_platform(user_message)
        # Pick up any profile/route or mode edits since the last turn before the
        # system prompt and tool set are derived from them.
        self._refresh_profile()
        self._refresh_mode()
        # Rebuild every turn so dynamic injections (e.g. workspace digests that
        # summarize sibling sessions with the LLM) stay fresh without a restart.
        # The builder itself must stay clock-free and deterministic for a given
        # mode/tool/persona state: a byte-identical prefix is what lets the
        # provider's prefix cache (DeepSeek / OpenAI) hit across turns.
        try:
            self._system_message = self._build_system_message()
            if self.plugin_manager:
                self.plugin_manager.ctx.system_message = self._system_message
        except Exception:
            log.exception(_i18n_t("chat_618f6f254e", "重建系统提示词失败，沿用上一版"))
        # Bind this session's workspace and profile for the whole turn: system
        # injections, context injections, tool exposure and sub-agent work all
        # inherit them. The interaction context exposes the platform, the
        # model-image queue and the frontend's asker to every tool handler.
        #
        # ``token`` merges the caller's abort event with ``/stop``; the
        # processor and the model request below both poll it.
        token = self._begin_turn_cancel(cancel_event)
        processor.cancel_event = token
        try:
            with bind_workspace(self.workspace), \
                    bind_profile(getattr(self, "_profile", None)), \
                    bind_mode(getattr(self, "_mode", None)), \
                    bind_session(self), \
                    interaction.turn_context(platform=resolved_platform, asker=asker,
                                             cancel=token):
                # ctx.workspace / current_workspace() now read this value.
                usage_stats.record_message(resolved_platform, "user")
                answer = self._run_turn(user_message, history, processor,
                                        callbacks=callbacks, images=images,
                                        platform=resolved_platform,
                                        cancel_event=token)
            if answer:
                usage_stats.record_message(resolved_platform, "assistant")
            return answer
        finally:
            self._end_turn_cancel(token)

    def _trim_history(self, history: list) -> None:
        """Keep only the most recent ``max_history_messages`` entries.

        Done in place so the persisted conversation shrinks too. Leading
        ``tool`` messages are dropped as well: an orphaned tool result (whose
        assistant ``tool_calls`` message was trimmed away) is rejected by the
        API and would break every subsequent turn.
        """
        limit = self.max_history_messages
        if limit and len(history) > limit:
            del history[:len(history) - limit]
        while history and history[0].get("role") == "tool":
            history.pop(0)

    @staticmethod
    def _content_text(content: Any) -> str:
        """Flatten a message's ``content`` (plain string or multimodal list)."""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(item.get("text") or "")
            return " ".join(parts)
        return ""

    def _build_summary_context(self, user_message: str, history: list) -> str:
        """Compact recent exchange used to ground the thinking summaries."""
        lines = []
        for entry in history[-6:]:
            role = entry.get("role")
            if role not in ("user", "assistant"):
                continue
            text = self._content_text(entry.get("display") or entry.get("content"))
            text = " ".join(text.split())
            if not text:
                continue
            if len(text) > 400:
                text = text[:400] + "…"
            lines.append(f"{role.capitalize()}: {text}")
        current = " ".join((user_message or "").split())
        if len(current) > 1200:
            current = current[:1200] + "…"
        if current:
            lines.append(f"User: {current}")
        return "\n".join(lines)

    def _run_turn(self, user_message: str, history: list,
                  processor: StreamProcessor,
                  callbacks: Optional[Dict[str, Callable]] = None,
                  images: Optional[List[str]] = None,
                  platform: Optional[str] = None,
                  cancel_event: Optional[Any] = None) -> str:
        self._trim_history(history)
        processor.summary_context = self._build_summary_context(
            user_message, history)
        injected_message = self._build_user_message_with_injections(
            user_message, platform=platform)
        self.hook_manager.emit('message:before_process',
                               user_message=injected_message, original_message=user_message)
        main_client = self._effective_main_client()
        if images and getattr(main_client, 'supports_vision', False):
            content: Any = [{"type": "text", "text": injected_message}]
            # Plugins may expand one reference into several model-visible
            # images plus a hint (e.g. an animated GIF split into frames).
            content.extend(build_image_parts(
                images, self.hook_manager,
                platform=platform or interaction.current_platform()))
            user_entry = {"role": "user", "content": content}
        else:
            user_entry = {"role": "user", "content": injected_message}
        # Frontends may enrich history entries with UI-only keys (e.g. the
        # WebUI's ``display`` / ``attachments``). Keep only fields the chat
        # completion API understands so extra metadata never reaches the model.
        model_history = [
            {k: v for k, v in entry.items()
             if k in ("role", "content", "name", "tool_calls", "tool_call_id")}
            for entry in history
        ]
        # A turn that a newer message preempted may have run tools and written
        # narration that never reached ``conversation_history`` (frontends only
        # store the user text and the partial answer). Replay those steps so the
        # model continues from what was already done instead of redoing it.
        interrupted_steps, steps_at = self._take_interrupted_steps(history)
        if interrupted_steps:
            steps_at = max(0, min(steps_at, len(model_history)))
            model_history[steps_at:steps_at] = interrupted_steps
        messages = [self._system_message] + model_history + [user_entry]
        # A brand-new prompt supersedes any previous interrupted turn.
        self.pending_resume = None
        # Remember where this turn's user entry will be appended: if the turn
        # is preempted, the next one uses it to place the captured steps.
        self._turn_history_anchor = len(history)
        return self._continue_loop(messages, processor, callbacks, cancel_event,
                                   turn_message=user_message, platform=platform)

    @staticmethod
    def _normalize_model_request_params(results: List[Any]) -> List[dict]:
        """Flatten ``model:before_request`` hook results into candidates.

        A plugin may return:
        * a plain dict of extra request-body fields (the common case);
        * ``{"params": {...}, "fallbacks": [...]}`` when it knows several
          equivalent spellings (``thinking`` vs ``enable_thinking`` …);
        * a list of any of the above.

        The first candidate is used for the first request and the rest are
        handed to ``MainModelClient`` as fallbacks for endpoints that reject
        an unsupported vendor field.
        """
        candidates: List[dict] = []

        def walk(item: Any) -> None:
            if item is None:
                return
            if isinstance(item, (list, tuple)):
                for sub in item:
                    walk(sub)
                return
            if not isinstance(item, dict):
                return
            # The explicit multi-shape envelope. ``params`` itself may be a
            # list, so recurse into it rather than assuming a dict.
            if "params" in item or "fallbacks" in item:
                walk(item.get("params"))
                walk(item.get("fallbacks"))
                return
            if "extra_body" in item and isinstance(item.get("extra_body"), dict):
                # Accept a hook that names the SDK field for clarity.
                walk(item["extra_body"])
                return
            if not item:
                return
            candidates.append(dict(item))

        for result in results or []:
            walk(result)

        # Drop duplicate shapes so a fallback list is not retried pointlessly.
        unique: List[dict] = []
        seen = set()
        for candidate in candidates:
            signature = json.dumps(candidate, sort_keys=True, ensure_ascii=False,
                                   default=str)
            if signature in seen:
                continue
            seen.add(signature)
            unique.append(candidate)
        return unique

    def _collect_model_request_params(self, messages: list,
                                      turn_message: Optional[str] = None,
                                      platform: Optional[str] = None) -> List[dict]:
        """Ask plugins which extra request-body fields this turn needs.

        Emitted once per turn (not once per tool round): a classifier-based
        policy should not re-run for every tool result. ``messages`` is the
        full request list, so a plugin can inspect the latest user entry.
        """
        try:
            results = self.hook_manager.emit(
                'model:before_request',
                messages=messages,
                message=turn_message or "",
                platform=platform,
                session=self,
            )
        except Exception:
            log.exception(_i18n_t("chat_a1b2c3d4e5", "收集模型请求参数失败，沿用默认参数"))
            return []
        return self._normalize_model_request_params(results)

    @staticmethod
    def _request_param_kwargs(candidates: List[dict]) -> dict:
        """Turn normalized candidates into ``stream_chat`` keyword arguments."""
        if not candidates:
            return {}
        kwargs = dict(candidates[0])
        if len(candidates) > 1:
            kwargs["extra_body_fallbacks"] = candidates[1:]
        return kwargs

    def _continue_loop(self, messages: list, processor: StreamProcessor,
                       callbacks: Optional[Dict[str, Callable]] = None,
                       cancel_event: Optional[Any] = None,
                       turn_message: Optional[str] = None,
                       platform: Optional[str] = None) -> str:
        """Drive the model/tool loop, keeping the turn resumable on failure.

        ``messages`` is mutated in place. When the model stream dies for good
        (``StreamInterrupted`` after its own retries are exhausted), the steps
        completed so far are stored on ``self.pending_resume`` before the error
        escapes, so a frontend can offer to continue instead of starting over.
        """
        pending_tool_results: List[dict] = []
        main_client = self._effective_main_client()
        # Plugin-provided extra request-body fields (for example the thinking
        # switch chosen by ``thinking_gate``). The choice is made once per turn
        # and reused for every tool round of that turn.
        request_param_candidates = self._collect_model_request_params(
            messages, turn_message=turn_message, platform=platform)
        request_param_kwargs = self._request_param_kwargs(request_param_candidates)
        # Narration produced by the most recent round, kept so a stop *between*
        # rounds returns what the user already saw instead of an empty answer.
        last_answer = ""
        # Where this turn's own steps start: everything after this index was
        # produced by this turn and is what a preemption must carry forward.
        first_step = len(messages)

        try:
            while True:
                # ``/stop`` (or the frontend's stop button) arrived between
                # model rounds: do not send another request at all. Checked
                # before the tool results are folded in so a cancelled round
                # never even mutates the message list. A soft interrupt (a
                # newer message preempted this turn) lands here too: the tool
                # call that just finished keeps its result, the next round is
                # skipped.
                if cancel_event is not None and cancel_event.is_set():
                    self._capture_interrupted_steps(
                        list(messages[first_step:]) + list(pending_tool_results),
                        cancel_event)
                    return last_answer

                messages.extend(pending_tool_results)
                pending_tool_results = []

                # Images a tool asked to surface to a vision-capable main model are
                # attached as a user message: the tool result stays text-only, but
                # the model can still see the picture on the next step.
                queued_images = interaction.drain_model_images()
                if queued_images and getattr(main_client, 'supports_vision', False):
                    attachment: List[dict] = [
                        {"type": "text", "text": "[图片附件] 以下图片由工具提供，请查看："}
                    ]
                    # Same expansion as user attachments: a tool may surface an
                    # animated image (screenshot / generated GIF, ...).
                    attachment.extend(build_image_parts(
                        queued_images, self.hook_manager,
                        platform=interaction.current_platform()))
                    messages.append({"role": "user", "content": attachment})

                call_kwargs = dict(self._cancel_kwargs(main_client, cancel_event))
                call_kwargs.update(request_param_kwargs)
                if self.tool_registry:
                    tools = self.tool_registry.list_definitions()
                    log.debug(_i18n_t("chat_f3da3889d1", "调用主模型: messages=%d tools=%d"), len(messages), len(tools))
                    stream = main_client.stream_chat(
                        messages=messages, tools=tools, **call_kwargs)
                else:
                    log.debug(_i18n_t("chat_504422ed2a", "调用主模型: messages=%d tools=0"), len(messages))
                    stream = main_client.stream_chat(
                        messages=messages, **call_kwargs)

                result = processor.process(stream)
                if result.final_answer and result.final_answer.strip():
                    last_answer = result.final_answer

                # A frontend may stop the turn mid-stream. Return whatever was
                # produced so far without executing any pending tool calls.
                if cancel_event is not None and cancel_event.is_set():
                    self._capture_interrupted_steps(list(messages[first_step:]),
                                                    cancel_event)
                    return result.final_answer

                if not result.tool_calls:
                    return result.final_answer

                # The model produced narration alongside a tool call: this text is
                # the "intermediate reply" that precedes (or follows) the tool.
                # Wrapped in a dedicated callback so channel adapters can decide
                # whether to surface it without re-sending the final answer.
                if result.final_answer and result.final_answer.strip() and callbacks \
                        and callbacks.get('answer:intermediate'):
                    callbacks['answer:intermediate']({
                        'text': result.final_answer,
                        'tools': [tc['name'] for tc in result.tool_calls],
                    })

                if processor.terminal_output:
                    exec_label = "🔧 Executing tool calls..."
                    if hasattr(processor, 'i18n') and processor.i18n:
                        exec_label = f"🔧 {processor.i18n.t('executing_tool_calls')}"
                    print(f"\n{'─'*60}")
                    print(exec_label)
                    print(f"{'─'*60}")

                assistant_msg = {"role": "assistant", "content": result.final_answer or None}
                # DeepSeek's thinking mode rejects the next request with HTTP 400
                # ("The `reasoning_content` in the thinking mode must be passed
                # back to the API") unless the assistant message carrying the
                # tool_calls echoes the reasoning that produced them.
                if result.full_reasoning:
                    assistant_msg["reasoning_content"] = result.full_reasoning
                assistant_msg["tool_calls"] = [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"], ensure_ascii=False)},
                    }
                    for tc in result.tool_calls
                ]
                messages.append(assistant_msg)

                for tc in result.tool_calls:
                    # Checked before every tool: neither ``/stop`` nor a soft
                    # interrupt may start new work. A tool already running is
                    # killed through its registered cancellation hook for a
                    # stop (the shell tool terminates its whole process group)
                    # and left to finish for an interrupt; its result is
                    # captured for the next turn instead of another round.
                    if cancel_event is not None and cancel_event.is_set():
                        self._capture_interrupted_steps(
                            list(messages[first_step:]) + list(pending_tool_results),
                            cancel_event)
                        return result.final_answer
                    if processor.terminal_output:
                        tool_exec_label = f"  🔨 {tc['name']}"
                        if hasattr(processor, 'i18n') and processor.i18n:
                            tool_exec_label = f"  {processor.i18n.t('tool_exec', name=tc['name'])}"
                        print(tool_exec_label)
                    self.hook_manager.emit('tool:before_exec', name=tc['name'], arguments=tc['arguments'])

                    if callbacks and callbacks.get('tool:exec'):
                        callbacks['tool:exec']({
                            'id': tc.get('id', ''),
                            'name': tc['name'],
                            'arguments': tc['arguments'],
                        })

                    log.debug(_i18n_t("chat_b4b6be6473", "执行工具: %s"), tc["name"])
                    output = self.tool_registry.execute(
                        tc["name"], tc["arguments"], call_id=tc.get("id", ""))
                    # A tool the model managed to call directly is definitely
                    # relevant to this conversation: keep it in the on-demand
                    # tool list so later rounds do not need rediscovery.
                    self._remember_used_tool(tc["name"])
                    log.debug(_i18n_t("chat_daa43c5f82", "工具完成: %s (output=%d chars)"), tc["name"], len(output or ""))
                    pending_tool_results.append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": output,
                    })
                    self.hook_manager.emit('tool:after_exec', name=tc['name'], arguments=tc['arguments'], output=output)

                    if callbacks and callbacks.get('tool:result'):
                        callbacks['tool:result']({
                            'id': tc.get('id', ''),
                            'name': tc['name'],
                            'arguments': tc['arguments'],
                            'output': output,
                        })

                    if processor.terminal_output:
                        tool_done_label = f"  ✅ {tc['name']} Done."
                        if hasattr(processor, 'i18n') and processor.i18n:
                            tool_done_label = f"  {processor.i18n.t('tool_done', name=tc['name'])}"
                        print(tool_done_label)
        except StreamInterrupted:
            # Every completed step (assistant tool_calls + their results) is
            # already in ``messages``; the round that was mid-flight is in
            # ``pending_tool_results`` (usually empty when the stream died).
            log.error(_i18n_t("chat_efbb56ee90", "模型流中断，保存断点 (step=%s, messages=%d)"),
                      processor.step_counter, len(messages))
            self.pending_resume = {
                "messages": list(messages) + list(pending_tool_results),
                "step_counter": processor.step_counter,
            }
            raise

    def resume_pending(self, callbacks: Optional[Dict[str, Callable]] = None,
                       cancel_event: Optional[Any] = None,
                       platform: Optional[str] = None,
                       asker: Optional[Callable[..., str]] = None,
                       thinking_stream: bool = True) -> Optional[str]:
        """Continue the last interrupted turn from its saved steps.

        Returns ``None`` when there is nothing to resume.
        """
        state = self.pending_resume
        if not state:
            return None
        messages = list(state.get("messages") or [])
        if not messages:
            self.pending_resume = None
            return None

        self.pending_resume = None
        processor = self._create_processor(
            callbacks=callbacks,
            terminal_output=(callbacks is None or not callbacks),
            thinking_stream=thinking_stream,
        )
        # A resumed turn has no recorded history anchor (its user entry is
        # appended by the frontend only once the turn finishes), so steps it
        # produces are replayed at the tail of the next turn's history.
        self._turn_history_anchor = None
        # Same cancellation plumbing as a fresh turn, so ``/stop`` also ends a
        # "continue" in progress.
        token = self._begin_turn_cancel(cancel_event)
        processor.cancel_event = token
        processor.summary_context = self._build_summary_context(
            state.get("message") or "", self.conversation_history)
        # Continue the "Step N" numbering instead of restarting at 1.
        try:
            processor.step_counter = int(state.get("step_counter") or 0)
        except (TypeError, ValueError):
            processor.step_counter = 0

        resolved_platform = platform or "web"
        self._refresh_profile()
        self._refresh_mode()
        try:
            with bind_workspace(self.workspace), \
                    bind_profile(getattr(self, "_profile", None)), \
                    bind_mode(getattr(self, "_mode", None)), \
                    bind_session(self), \
                    interaction.turn_context(platform=resolved_platform, asker=asker,
                                             cancel=token):
                try:
                    return self._continue_loop(
                        messages, processor, callbacks, token,
                        turn_message=state.get("message") or "",
                        platform=resolved_platform)
                except StreamInterrupted:
                    # Keep the metadata (user text / attachments) attached so a
                    # second "continue" after another failure still works.
                    if self.pending_resume is not None:
                        for key in ("message", "display", "attachments", "annotated", "append_user"):
                            if key in state:
                                self.pending_resume.setdefault(key, state[key])
                    raise
        finally:
            self._end_turn_cancel(token)
