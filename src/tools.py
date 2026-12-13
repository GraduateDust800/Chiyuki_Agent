from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)
import inspect
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from .ownership import CURRENT_OWNER
from . import session_context
from .usage import usage_stats
from .logger import get_logger

log = get_logger("tools")

# Id of the model's tool call that is executing on this thread right now. A
# handler that produces *progressive* output (``execute_shell`` streaming a
# long command) has no way to receive it as an argument, but the frontend needs
# the id to attach the chunks to the right card. ``tool_registry.execute``
# publishes it for the duration of the call.
_CURRENT_CALL_ID: ContextVar[Optional[str]] = ContextVar(
    "current_tool_call_id", default=None)


def current_call_id() -> Optional[str]:
    """Id of the tool call running on this thread (``None`` outside a call)."""
    return _CURRENT_CALL_ID.get()


# Keys whose value is one nested schema, a list of schemas, or a name→schema map.
_SINGLE_SCHEMA_KEYS = frozenset({
    "items", "additionalProperties", "contains", "propertyNames",
    "not", "if", "then", "else",
})
_LIST_SCHEMA_KEYS = frozenset({"anyOf", "oneOf", "allOf", "prefixItems"})
_MAP_SCHEMA_KEYS = frozenset({"properties", "patternProperties", "$defs", "definitions"})


def sanitize_tool_schema(schema: Any) -> Any:
    """Copy a JSON schema, giving every array node an ``items`` schema.

    Gemini validates function declarations strictly: an ``ARRAY`` node without
    ``items`` fails the **whole** request before generation with HTTP 400
    (``...parameters.properties[x].items: missing field``), while OpenAI /
    DeepSeek accept the underspecified schema. Many MCP servers publish exactly
    that shape -- AgentLoops' ``project_patch`` declares
    ``ops: {"type": "array"}`` -- so a toolset that works everywhere else dies
    as soon as it is routed through a Gemini endpoint (directly or through an
    OpenAI-compatible relay).

    ``items: {}`` means "any item" in JSON Schema, so tolerant providers see no
    semantic change. The input is never mutated: a sanitized copy is returned.
    """
    if isinstance(schema, str):
        # Bare type names are accepted shorthand in some toolsets but are not
        # schema objects; normalize them so the array case can be repaired too.
        if schema == "array":
            return {"type": "array", "items": {}}
        return {"type": schema}
    if isinstance(schema, list):
        return [sanitize_tool_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    out: Dict[str, Any] = {}
    for key, value in schema.items():
        if key in _MAP_SCHEMA_KEYS and isinstance(value, dict):
            out[key] = {name: sanitize_tool_schema(sub)
                        for name, sub in value.items()}
        elif key in _LIST_SCHEMA_KEYS and isinstance(value, list):
            out[key] = [sanitize_tool_schema(sub) for sub in value]
        elif key in _SINGLE_SCHEMA_KEYS and isinstance(value, (dict, str)):
            out[key] = sanitize_tool_schema(value)
        else:
            out[key] = value

    if out.get("type") == "array" and not out.get("items"):
        out["items"] = {}
    return out


@dataclass
class ToolDef:
    name: str
    description: str
    parameters: Dict[str, Any]  # JSON Schema
    handler: Callable[..., str]
    # Infrastructure of the tool system itself (``load_tools``). Meta tools
    # bypass profile/mode allowlists so the model can never lose the only way
    # to discover the remaining tools. They also never show up as search
    # results, and are hidden while on-demand loading is disabled.
    meta: bool = False
    # Defer policy for the deferred-exposition gate (``src.tool_exposition``):
    # ``auto`` (default, decided by the token budget), ``always`` (hide it even
    # when the rest stays inline -- experimental tools, huge schemas) or
    # ``never`` (always inline: cheap discovery entry points the model should
    # see without a lookup). The operator's config can override this.
    defer: str = "auto"

    def to_openai_format(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                # Gemini rejects arrays without ``items`` outright (see
                # ``sanitize_tool_schema``); hand every provider a schema that
                # is valid JSON Schema at every node.
                "parameters": sanitize_tool_schema(self.parameters),
            },
        }


def _accepts_keyword(handler: Callable[..., Any], name: str) -> bool:
    """Whether ``handler`` can be called with ``name=...``.

    Tools that opt into live output by declaring the property often do not
    need to receive it themselves (the registry streams their ``print`` output),
    so a schema-only opt-in must not turn into a ``TypeError``. When the
    signature cannot be inspected we pass the argument through: that is the
    historical behaviour and ``**kwargs`` handlers stay supported.
    """
    try:
        parameters = inspect.signature(handler).parameters
    except (TypeError, ValueError):
        return True
    parameter = parameters.get(name)
    if parameter is not None:
        return parameter.kind in (parameter.POSITIONAL_OR_KEYWORD,
                                  parameter.KEYWORD_ONLY)
    return any(p.kind is p.VAR_KEYWORD for p in parameters.values())


def _is_stream_result(result: Any) -> bool:
    """Generators/iterators are consumed chunk by chunk (live generators too)."""
    if isinstance(result, (str, bytes, bytearray)):
        return False
    return hasattr(result, "__next__")


def _owner_available(owner: Any) -> bool:
    """Whether a tool's owner is currently usable.

    Local plugins have no ``available`` attribute and are always usable. A
    remote-plugin proxy exposes one derived from its host connection, so its
    tools disappear from the model's tool list while the host is offline
    instead of failing every call.
    """
    if owner is None:
        return True
    available = getattr(owner, "available", None)
    return True if available is None else bool(available)


class ToolRegistry:
    def __init__(self, record_usage: bool = True, hooks: Optional[Any] = None):
        self._tools: Dict[str, ToolDef] = {}
        self._owners: Dict[str, Any] = {}
        # A plugin host must not duplicate the main process's usage statistics:
        # the call is recorded once, on the side the user is talking to.
        self.record_usage = bool(record_usage)
        # Hook manager used to publish generic live output (``live_output`` in
        # a tool's schema). ``PluginManager`` fills this in; a registry built
        # outside a plugin system simply never streams.
        self.hooks = hooks
        # Progressive tool disclosure (``None`` = disabled). When enabled, only
        # ``load_tools`` + tools a session has loaded are sent as OpenAI tool
        # definitions; the rest stay discoverable through the system prompt.
        # ``main.py`` fills this from ``config.json``; a registry that was never
        # configured (tests, a remote plugin host) keeps the classic behaviour.
        self.disclosure: Optional[Dict[str, Any]] = None

    def register(self, tool: ToolDef, owner: Optional[Any] = None):
        if owner is None:
            owner = CURRENT_OWNER.get()
        existing = self._tools.get(tool.name)
        if existing is not None and existing.meta and not tool.meta:
            # ``load_tools`` is reserved infrastructure: a plugin that
            # happens to use the same name must not replace the doorway with a
            # plain tool (which would hide the on-demand mechanism).
            log.warning(_i18n_t("tools_51cbcbffb4", "工具名 %s 由工具系统保留，忽略来自 %s 的注册"),
                        tool.name, getattr(owner, "name", None))
            return
        self._tools[tool.name] = tool
        self._owners[tool.name] = owner
        log.debug(_i18n_t("tools_0eeb3a0d07", "注册工具: %s (owner=%s)"), tool.name, getattr(owner, "name", None))

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)
        self._owners.pop(name, None)

    def unregister_owner(self, owner: Any) -> None:
        if owner is None:
            return
        for name, registered_owner in list(self._owners.items()):
            if registered_owner is owner:
                self._tools.pop(name, None)
                self._owners.pop(name, None)

    def get(self, name: str) -> Optional[ToolDef]:
        return self._tools.get(name)

    def set_disclosure(self, raw: Any = None) -> Dict[str, Any]:
        """Enable/disable on-demand tool loading from a config fragment.

        ``raw`` is the ``tools`` block of ``config.json`` (or a bare
        ``{"enabled": ...}`` dict). ``None`` loads the defaults, which enable
        the feature; pass ``{"enabled": False}`` to restore the old behaviour
        of exposing every available tool up front.

        Normalisation lives in :mod:`src.tool_discovery`; the import is lazy so
        that module can import ``ToolDef`` from here without a cycle.
        """
        from .tool_discovery import normalize_disclosure

        self.disclosure = normalize_disclosure(raw)
        return self.disclosure

    def execute(self, name: str, arguments: Dict[str, Any],
                call_id: Optional[str] = None) -> str:
        tool = self.get(name)
        if not tool:
            log.warning(_i18n_t("tools_d0ac2f6ade", "工具不存在: %s"), name)
            return f"Error: tool '{name}' not found"
        # Capability checks also apply at execution time, not just to the
        # advertised definitions: a model can hallucinate a tool call that was
        # never exposed (e.g. write_file while in Plan mode). Meta tools are
        # the doorway to every other tool and stay callable in every mode.
        if not tool.meta:
            owner = self.owner_name(name)
            if not session_context.plugin_allowed(owner) \
                    or not session_context.tool_allowed(name, owner):
                log.warning(_i18n_t("tools_ea510bef51", "工具在当前配置档案/模式下不可用: %s"), name)
                return (f"Error: tool '{name}' is not available in the current "
                        "mode/profile")
            if not _owner_available(self._owners.get(name)):
                log.warning(_i18n_t("tools_b5273eb20b", "工具所属插件当前不可用: %s"), name)
                return (f"Error: tool '{name}' is temporarily unavailable "
                        "(its remote plugin host is offline)")
        log.debug(_i18n_t("tools_65ef3c7528", "执行工具: %s args=%r"), name, arguments)
        # Copy so the registry can drop a schema-only ``live_output`` flag
        # without surprising the caller (the model's parsed arguments are also
        # kept in the transcript).
        arguments = dict(arguments or {})
        # A handler cannot receive the call id as an argument, but tools that
        # stream progress need it to address the frontend card.
        token = _CURRENT_CALL_ID.set(str(call_id) if call_id else None)
        live_token = None
        try:
            try:
                live_token = self._begin_live_output(name, tool, arguments)
                result = tool.handler(**arguments)
                if _is_stream_result(result):
                    result = self._consume_stream(result)
                log.debug(_i18n_t("tools_0cb7cbec95", "工具执行完成: %s (output=%d chars)"), name, len(str(result)))
                if self.record_usage:
                    usage_stats.record_tool_call(name, ok=True)
                return result
            except Exception as e:
                log.exception(_i18n_t("tools_c5bcb1567b", "工具执行失败: %s"), name)
                if self.record_usage:
                    usage_stats.record_tool_call(name, ok=False)
                return f"Error executing {name}: {e}"
        finally:
            if live_token is not None:
                from . import live_exec

                live_exec.reset_emitter(live_token)
            _CURRENT_CALL_ID.reset(token)

    def _begin_live_output(self, name: str, tool: ToolDef,
                           arguments: Dict[str, Any]):
        """Install the generic live sink for a tool that opted in.

        Opting in is entirely schema-driven: the tool declares a boolean
        ``live_output`` property and the model sets it to true. The registry
        then mirrors the handler's ``print`` output (and anything pushed with
        ``live_exec.emit_live``) to the card while it runs. The final tool
        result is unchanged.
        """
        parameters = tool.parameters if isinstance(tool.parameters, dict) else {}
        properties = parameters.get("properties")
        if not isinstance(properties, dict) or "live_output" not in properties:
            return None
        from . import live_exec

        requested = live_exec.coerce_bool(arguments.get("live_output"))
        # A tool may opt in with the schema alone; don't hand it a keyword it
        # never declared (the shared live machinery does the streaming). This
        # happens even for ``false`` so a schema-only tool never sees it.
        if not _accepts_keyword(tool.handler, "live_output"):
            arguments.pop("live_output", None)
        if not requested:
            return None
        if self.hooks is None or not self.hooks.has("tool:live_output"):
            return None
        emit = live_exec.make_emitter(self.hooks, name)
        emit = live_exec.capped_emitter(
            emit,
            cap_notice=_i18n_t(
                "tools_live_output_capped",
                "…[实时输出过长，后续内容不再实时显示，完整结果见工具结束后的返回值]"))
        if emit is None:
            return None
        live_exec.install_stream_capture()
        return live_exec.activate_emitter(emit)

    @staticmethod
    def _consume_stream(result: Any) -> str:
        """Join a generator result, forwarding every chunk as live output."""
        from . import live_exec

        parts: List[str] = []
        for chunk in result:
            if chunk is None:
                continue
            text = chunk if isinstance(chunk, str) else str(chunk)
            parts.append(text)
            live_exec.emit_live(text)
        return "".join(parts)

    def names(self) -> List[str]:
        """Every registered tool name, regardless of the active profile."""
        return list(self._tools.keys())

    def owner_name(self, name: str) -> Optional[str]:
        """Plugin name that registered ``name`` (``None`` for core tools)."""
        owner = self._owners.get(name)
        return getattr(owner, "name", None) if owner is not None else None

    def owner_of(self, name: str) -> Optional[Any]:
        """Plugin object that registered ``name`` (``None`` for core tools)."""
        return self._owners.get(name)

    def iter_available(self) -> List[ToolDef]:
        """Tools callable for the active profile/mode.

        This is the single source of truth shared by the main model
        (``iter_exposed`` / ``list_definitions``), on-demand tool search and
        the QQ planner's read-only tool catalogue, so all of them agree on what
        is currently callable.

        When no profile is bound the list is unfiltered. Otherwise tools whose
        owning plugin is disabled by the profile's plugin set are dropped, and
        the active mode's tool-name / tool-source allowlists are applied on top.
        Tools owned by an offline remote host are omitted too. Meta tools
        (``load_tools``) always survive: they are the only way to load the
        tools a restrictive mode hides.
        """
        result: List[ToolDef] = []
        # Snapshot: a remote host can register/unregister tools on another
        # thread while a turn is assembling its tool list.
        for name, tool in list(self._tools.items()):
            if not tool.meta:
                owner = self.owner_name(name)
                if not session_context.plugin_allowed(owner):
                    continue
                if not session_context.tool_allowed(name, owner):
                    continue
                if not _owner_available(self._owners.get(name)):
                    continue
            result.append(tool)
        return result

    def iter_searchable(self) -> List[ToolDef]:
        """Tools ``load_tools`` may load (everything except meta tools)."""
        return [tool for tool in self.iter_available() if not tool.meta]

    def _session_tools(self, session: Optional[Any] = None) -> Optional[List[str]]:
        """Names the bound session has loaded, or ``None`` outside a session."""
        if session is None:
            session = session_context.get_active_session()
        if session is None:
            return None
        getter = getattr(session, "activated_tool_names", None)
        if not callable(getter):
            return None
        try:
            return list(getter() or [])
        except Exception:
            log.exception(_i18n_t("tools_f553bbfb7a", "读取会话已加载工具失败"))
            return None

    def exposed_and_deferred(self, session: Optional[Any] = None,
                             ) -> Tuple[List[ToolDef], List[ToolDef]]:
        """Split the available tools into ``(inline, deferred)``.

        Mirrors Cherry Studio's ``applyDeferExposition``: the inline side is the
        request's ``tools`` list, the deferred side is what the system prompt's
        "Deferred tools" section and ``load_tools`` describe. The meta
        doorway is only advertised while something is actually deferred.

        ``session`` defaults to the ambient :mod:`src.session_context` session.
        ``src.chat`` passes its own session explicitly because the system
        prompt is also built outside a turn (constructor, workspace change).

        A mode with ``inline_tools=True`` skips the gate: every tool it allows
        goes straight into the request's ``tools`` list, so chat modes never
        pay a ``load_tools`` round-trip.
        """
        available = self.iter_available()
        # A mode can opt out of deferred exposition entirely: a small,
        # hand-picked toolbox (daily chat / roleplay) is advertised directly
        # instead of making the model perform a discovery round first. Nothing
        # is deferred, so the ``load_tools`` doorway is not advertised either.
        mode = session_context.get_active_mode()
        if mode is not None and getattr(mode, "inline_tools", False):
            return [tool for tool in available if not tool.meta], []
        cfg = self.disclosure
        if not cfg or not cfg.get("enabled"):
            return [tool for tool in available if not tool.meta], []
        loaded = self._session_tools(session)
        if loaded is None:
            # No conversation state to remember a selection in: nothing could
            # load a hidden tool, so advertise everything (sub-agents, /tools).
            return [tool for tool in available if not tool.meta], []
        real = [tool for tool in available if not tool.meta]
        if not real:
            return [], []
        if not any(tool.meta for tool in available):
            # The doorway itself is not registered/available: deferring would
            # make the tools unreachable.
            return real, []
        from .tool_exposition import should_defer

        # ``always_include`` is the operator's "keep this inline" list; it is
        # the same rule as ``defer.never_defer`` (Cherry: ``defer: 'never'``).
        policy = dict(cfg.get("defer") or {})
        never = list(policy.get("never_defer") or [])
        for name in cfg.get("always_include") or []:
            if name not in never:
                never.append(name)
        policy["never_defer"] = never
        decision = should_defer(
            real, policy, loaded=loaded, owner_of=self.owner_name)
        if not decision.deferred:
            return real, []
        deferred = [tool for tool in real if tool.name in decision.deferred]
        inline = [tool for tool in available if tool.name not in decision.deferred]
        log.debug(_i18n_t("tools_275022173c", "工具延迟暴露: %s"), decision.reason)
        return inline, deferred

    def iter_exposed(self, session: Optional[Any] = None) -> List[ToolDef]:
        """Tools actually advertised to the model in the current context.

        * disclosure disabled (or no registry config): every available tool;
        * no conversation bound (admin listing, sub-agents): every available
          non-meta tool -- nothing would be able to load the hidden ones;
        * otherwise: every available tool minus the deferred set (the meta
          doorway is added only when that set is non-empty). Tools this
          session already loaded or called are never deferred again.
        """
        return self.exposed_and_deferred(session)[0]

    def iter_deferred(self, session: Optional[Any] = None) -> List[ToolDef]:
        """Tools hidden behind ``load_tools`` right now (may be empty)."""
        return self.exposed_and_deferred(session)[1]

    def list_definitions(self) -> List[Dict[str, Any]]:
        """OpenAI-format definitions of :meth:`iter_exposed`."""
        return [tool.to_openai_format() for tool in self.iter_exposed()]

    def list_all_definitions(self, include_meta: bool = True) -> List[Dict[str, Any]]:
        """OpenAI-format definitions of every available tool (no disclosure).

        Used by ``/tools`` and by sub-agents, which run without a session-bound
        discovery state and need the complete toolbox.
        """
        return [tool.to_openai_format() for tool in self.iter_available()
                if include_meta or not tool.meta]
