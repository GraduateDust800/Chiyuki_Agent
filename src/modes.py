"""Per-session execution modes (Build / Plan / plugin-defined modes).

A *mode* is a lighter-weight, user-facing switch than a configuration profile:
it decides **which tools and plugins are available** and can add a short
instruction block to the system prompt. Modes are selected per conversation
from the WebUI composer or with ``/mode <name>``.

A mode may also set ``persona_only=True``. The core system prompt then contains
only the character settings plus the mode's instructions: the default agent
framework (identity, environment, workspace, tool guidance and rich reply
blocks) is omitted. This is meant for pure roleplay / daily-chat modes.

``system_injections=False`` additionally skips plugin
``message:system_injections`` hooks, so no plugin can add task instructions to
the system prompt. Per-turn ``message:context_injections`` (memory, time,
learned preferences, ...) are still collected.

``guidance_injections=True`` opens a deliberately narrow third channel: plugins
may answer ``message:prompt_injections`` with conversation guidance (how the
frontend segments a reply, which inline control tags it understands, ...) and
choose whether it is appended to the system prompt or attached to the user
message. It is independent of ``system_injections`` so a pure-chat mode can
stay free of task prompts while still teaching the model frontend conventions.

``inline_tools=True`` bypasses progressive disclosure for this mode: every tool
it allows goes straight into the request's ``tools`` list, so the model never
has to call ``load_tools`` first. Meant for small, curated chat modes (a
roleplay persona will not interrupt a scene to run a tool search); task modes
keep the default and let the token budget decide.

Built-in modes
--------------
* ``build`` - full access (every plugin and tool).
* ``plan``  - read-only planning: file/system mutation tools are hidden and
  write-capable plugins are excluded, while inspection tools stay available.
  ``execute_shell`` is the one exception: it lets the model inspect the
  workspace and unpack user-uploaded archives into a temporary directory,
  with the mode prompt forbidding writes to the project.

Plugin modes are registered at runtime through :meth:`PluginContext.register_mode`
and can be replaced / removed together with the owning plugin. They are never
persisted (the plugin's code is the source of truth).

User edits are stored in ``data/modes/modes.json``::

    {
      "default": "build",
      "modes": [
        {"id": "build", "name": "Build", "plugins": ["*"], ...},
        {"id": "review", "name": "Review", "plugins": ["file_ops"], ...}
      ]
    }

Only user-defined modes / overrides are written there; built-in definitions and
plugin modes stay in code, so deleting an override restores the default.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import json
import re
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .logger import get_logger

log = get_logger("modes")

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STORE_PATH = _PROJECT_ROOT / "data" / "modes" / "modes.json"

DEFAULT_MODE_ID = "build"
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_READ_ONLY_TOOLS = [
    # file inspection
    "read_file", "grep", "glob", "list_files",
    # web / media inspection
    "fetch_webpage", "web_search", "search_web_images", "view_image",
    # environment / clarification
    "get_current_time", "get_user_location", "ask_user",
    # planning & skills
    "todo_write", "todo_read", "list_skills", "load_skill",
    # knowledge / memory lookup
    "kb_search", "kb_find", "kb_read", "kb_list", "kb_stats",
    "search_memories", "recall_all_memories", "get_memory_stats",
    "list_persistent_memories",
    "learning_search", "learning_stats", "jargon_candidates",
    # read-only computer inspection
    "list_actions", "get_action_help", "list_windows", "screen_info",
    # sticker lookup
    "sticker_list", "sticker_recognize",
]

# Tools that Plan mode exposes *on top of* the read-only set. ``execute_shell``
# can write to disk, so it only belongs here because the plan prompt limits it
# to inspection commands and to unpacking user-uploaded archives into a
# temporary directory (see the plan mode prompt below).
_PLAN_EXTRA_TOOLS = ["execute_shell"]


def normalize_mode_id(value: Any) -> str:
    """Normalise a mode id to lowercase ``[a-z0-9_-]``."""
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if not _ID_RE.match(text):
        raise ValueError(
            f"模式 ID 只能包含小写字母、数字、连字符和下划线: {value!r}"
        )
    return text


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(name or "").strip().lower()).strip("-")
    return slug or uuid.uuid4().hex[:8]


@dataclass
class Mode:
    """A named capability set exposed to a conversation."""

    id: str
    name: str
    description: str = ""
    # Plugin set semantics mirror ``Profile.plugins``: ``["*"]`` = all,
    # ``[]`` = none, otherwise an explicit allowlist.
    plugins: List[str] = field(default_factory=lambda: ["*"])
    # Plugins that are always denied. Kept separate from ``plugins`` so the
    # common "all except these" case stays easy to edit in the UI.
    excluded_plugins: List[str] = field(default_factory=list)
    # ``None`` = every registered tool, otherwise an allowlist.
    tools: Optional[List[str]] = None
    # ``None`` = tools from every plugin, otherwise only these owning plugins
    # may contribute tools (the ``tools`` name allowlist still applies on top).
    # Useful for exposing dynamic tools (e.g. MCP server tools whose names are
    # only known at runtime) without exposing every tool of every allowed
    # plugin.
    tool_plugins: Optional[List[str]] = None
    # When True, every tool the mode allows is advertised directly in the
    # request's ``tools`` list: the progressive-disclosure gate
    # (``tools.progressive`` in config.json) is skipped for this mode. Meant for
    # small, hand-picked chat modes whose tools *are* the point of the mode and
    # whose model should not have to perform a discovery round first (a
    # roleplay persona will not call ``load_tools`` on its own). Task modes keep
    # the default (False) so the token budget decides per turn.
    inline_tools: bool = False
    # Extra system-prompt instructions for this mode.
    prompt: str = ""
    # When True the default agent framework prompt (identity, environment,
    # workspace, message-annotation guide and rich reply-block contract) is
    # omitted: only the character settings and this mode's instructions are
    # sent. Intended for pure roleplay / daily-chat modes.
    persona_only: bool = False
    # When False, ``message:system_injections`` hooks are not collected for
    # this mode. Per-turn context injections are unaffected. Useful when a
    # mode must keep the system prompt fully author-controlled.
    system_injections: bool = True
    # When True, plugins may answer ``message:prompt_injections`` with
    # conversation guidance (segmentation markers, inline tags, ...). Each
    # fragment chooses ``target="system"`` or ``target="user"``. This is a
    # separate switch from ``system_injections``: a pure-chat mode keeps task
    # prompts out while still letting the frontend explain its own conventions.
    guidance_injections: bool = False
    # Frontends that render replies token by token start a chat mode with
    # streaming *off*: segmentation / inline-sticker post-processing is only
    # reliable once the whole answer exists. The user can still turn it back on
    # from the composer (with a warning).
    streaming: bool = True
    aliases: List[str] = field(default_factory=list)
    # "builtin" | "user" | "plugin" (set by the manager).
    source: str = "builtin"

    @property
    def is_builtin(self) -> bool:
        return self.id in _BUILTIN_IDS

    def allows_plugin(self, name: Optional[str]) -> bool:
        if not name:
            return True
        if name in self.excluded_plugins:
            return False
        if "*" in self.plugins:
            return True
        return name in self.plugins

    def allows_tool(self, name: str, plugin: Optional[str] = None) -> bool:
        if self.tool_plugins is not None:
            if not plugin or plugin not in self.tool_plugins:
                return False
        return self.tools is None or name in self.tools

    def signature(self) -> tuple:
        return (
            self.id, self.name, self.description,
            tuple(self.plugins), tuple(self.excluded_plugins),
            None if self.tools is None else tuple(self.tools),
            None if self.tool_plugins is None else tuple(self.tool_plugins),
            self.inline_tools,
            self.prompt, self.persona_only, self.system_injections,
            self.guidance_injections, self.streaming,
            tuple(self.aliases), self.source,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "plugins": list(self.plugins),
            "excluded_plugins": list(self.excluded_plugins),
            "tools": None if self.tools is None else list(self.tools),
            "tool_plugins": (None if self.tool_plugins is None
                             else list(self.tool_plugins)),
            "inline_tools": self.inline_tools,
            "prompt": self.prompt,
            "persona_only": self.persona_only,
            "system_injections": self.system_injections,
            "guidance_injections": self.guidance_injections,
            "streaming": self.streaming,
            "aliases": list(self.aliases),
            "source": self.source,
            "builtin": self.is_builtin,
            "editable": self.source != "plugin",
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], source: str = "user") -> "Mode":
        if not isinstance(data, dict):
            raise ValueError(_i18n_t("modes_0ee5120ccf", "模式必须是对象"))
        mid = normalize_mode_id(data.get("id"))
        name = str(data.get("name") or "").strip()
        if not mid:
            mid = _slugify(name)
        if not _ID_RE.match(mid):
            raise ValueError(f"无效的模式 ID: {mid!r}")
        if not name:
            name = mid

        plugins_raw = data.get("plugins")
        if isinstance(plugins_raw, list):
            plugins = [str(p).strip() for p in plugins_raw if str(p).strip()]
        else:
            plugins = ["*"]

        excluded_raw = data.get("excluded_plugins")
        excluded = ([str(p).strip() for p in excluded_raw if str(p).strip()]
                    if isinstance(excluded_raw, list) else [])

        tools_raw = data.get("tools")
        tools: Optional[List[str]] = None
        if isinstance(tools_raw, list):
            tools = [str(t).strip() for t in tools_raw if str(t).strip()]

        tool_plugins_raw = data.get("tool_plugins")
        tool_plugins: Optional[List[str]] = None
        if isinstance(tool_plugins_raw, list):
            tool_plugins = [str(p).strip() for p in tool_plugins_raw
                            if str(p).strip()]

        aliases_raw = data.get("aliases")
        aliases = ([str(a).strip().lower() for a in aliases_raw if str(a).strip()]
                   if isinstance(aliases_raw, list) else [])

        return cls(
            id=mid,
            name=name,
            description=str(data.get("description") or ""),
            plugins=plugins,
            excluded_plugins=excluded,
            tools=tools,
            tool_plugins=tool_plugins,
            inline_tools=bool(data.get("inline_tools", False)),
            prompt=str(data.get("prompt") or ""),
            persona_only=bool(data.get("persona_only", False)),
            system_injections=bool(data.get("system_injections", True)),
            guidance_injections=bool(data.get("guidance_injections", False)),
            streaming=bool(data.get("streaming", True)),
            aliases=aliases,
            source=source,
        )


def _builtin_modes() -> List[Mode]:
    return [
        Mode(
            id="build",
            name="Build",
            description="Full access: edit files, run commands and use every tool.",
            plugins=["*"],
            excluded_plugins=[],
            tools=None,
            prompt="",
            aliases=["default"],
            source="builtin",
        ),
        Mode(
            id="plan",
            name="Plan",
            description=(
                "Read-only planning: inspect and analyse without changing files "
                "(read-only shell and unpacking uploads into a temp dir are allowed)."
            ),
            plugins=["*"],
            excluded_plugins=[
                "code_exec", "computer_control", "image_gen",
            ],
            tools=list(_READ_ONLY_TOOLS) + list(_PLAN_EXTRA_TOOLS),
            prompt=(
                "You are in Plan mode. Inspect the project, gather evidence and "
                "produce a concrete, step-by-step implementation plan. You may "
                "run read-only shell commands (ls, find, file, du, git log, "
                "git diff, reading text out of archives, ...) and unpack "
                "archives the user uploaded into a temporary directory (for "
                "example via `mktemp -d`) so you can inspect their contents. "
                "Do NOT modify project files, install packages, change the "
                "system or run destructive commands: although execute_shell "
                "can technically write, this mode stays read-only. End with "
                "the exact files that should change and what each change "
                "should do."
            ),
            aliases=["planning"],
            source="builtin",
        ),
    ]


_BUILTIN_MODES: Dict[str, Mode] = {m.id: m for m in _builtin_modes()}
_BUILTIN_IDS = frozenset(_BUILTIN_MODES)


class ModeManager:
    """Loads, merges and persists execution modes.

    Resolution order (highest priority first): plugin modes, user overrides /
    user-defined modes, built-in modes. The effective mode list is what the
    WebUI selector and ``/mode`` display.
    """

    def __init__(self, store_path: Optional[str] = None) -> None:
        self.path = Path(store_path) if store_path else DEFAULT_STORE_PATH
        self._lock = threading.RLock()
        self._user_modes: Dict[str, Mode] = {}
        self._plugin_modes: Dict[str, Tuple[Mode, Any]] = {}
        self._default_id = DEFAULT_MODE_ID
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []
        self.reload()

    # ------------------------------------------------------------------ io

    def _read(self) -> Dict[str, Any]:
        try:
            if self.path.exists():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception as exc:
            log.warning(_i18n_t("modes_94831ebf9f", "读取模式配置失败 (%s): %s"), self.path, exc)
        return {"modes": [], "default": DEFAULT_MODE_ID}

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "default": self._default_id,
            "modes": [m.to_dict() for m in self._user_modes.values()],
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
        tmp.replace(self.path)

    def reload(self) -> None:
        with self._lock:
            data = self._read()
            users: Dict[str, Mode] = {}
            raw_modes = data.get("modes")
            if isinstance(raw_modes, list):
                for raw in raw_modes:
                    try:
                        mode = Mode.from_dict(raw, source="user")
                    except Exception as exc:
                        log.warning(_i18n_t("modes_e4226589d7", "忽略无效模式配置: %s"), exc)
                        continue
                    users[mode.id] = mode
            default = str(data.get("default") or DEFAULT_MODE_ID).strip().lower()
            self._user_modes = users
            self._default_id = default or DEFAULT_MODE_ID

    # ------------------------------------------------------------- resolution

    def get(self, mode_id: Optional[str]) -> Optional[Mode]:
        mid = str(mode_id or "").strip().lower()
        if not mid:
            return None
        with self._lock:
            entry = self._plugin_modes.get(mid)
            if entry is not None:
                return entry[0]
            if mid in self._user_modes:
                return self._user_modes[mid]
            return _BUILTIN_MODES.get(mid)

    def resolve(self, mode_id: Optional[str]) -> Mode:
        """Return the requested mode, falling back to the default/Build mode."""
        mode = self.get(mode_id)
        if mode is not None:
            return mode
        return self.default_mode()

    def default_mode(self) -> Mode:
        with self._lock:
            mode = self.get(self._default_id)
        if mode is not None:
            return mode
        # A default supplied by an unloaded plugin must never leave a session
        # without a mode: Build is always available.
        return _BUILTIN_MODES[DEFAULT_MODE_ID]

    @property
    def default_mode_id(self) -> str:
        return self.default_mode().id

    def find(self, query: str) -> Optional[Mode]:
        """Resolve ``query`` by id, name or alias (case-insensitive)."""
        text = str(query or "").strip().lower()
        if not text:
            return None
        modes = self.list_modes()
        for mode in modes:
            if text in (mode.id.lower(), mode.name.lower()) or text in mode.aliases:
                return mode
        # Unique prefix match, so /mode bu still selects Build.
        matches = [
            mode for mode in modes
            if mode.id.lower().startswith(text) or mode.name.lower().startswith(text)
        ]
        return matches[0] if len(matches) == 1 else None

    def list_modes(self) -> List[Mode]:
        """Effective modes in display order: Build, Plan, user, plugin."""
        with self._lock:
            result: List[Mode] = []
            seen: set[str] = set()
            order = ["build", "plan", *self._user_modes.keys(),
                     *self._plugin_modes.keys()]
            for mid in order:
                if mid in seen:
                    continue
                seen.add(mid)
                entry = self._plugin_modes.get(mid)
                mode = (entry[0] if entry is not None else None) \
                    or self._user_modes.get(mid) or _BUILTIN_MODES.get(mid)
                if mode is not None:
                    result.append(mode)
            return result

    def payload(self) -> Dict[str, Any]:
        return {
            "modes": [m.to_dict() for m in self.list_modes()],
            "default_mode_id": self.default_mode_id,
        }

    # ------------------------------------------------------------------ CRUD

    def upsert(self, payload: Dict[str, Any]) -> Mode:
        """Create or edit a user mode (also used to override a built-in)."""
        if not isinstance(payload, dict):
            raise ValueError(_i18n_t("modes_0ee5120ccf", "模式必须是对象"))
        with self._lock:
            pid = normalize_mode_id(payload.get("id"))
            if pid and pid in self._plugin_modes:
                raise ValueError(_i18n_t("modes_897184a467", "模式 {0} 由插件提供，不能在这里修改", (pid)))
            mode = Mode.from_dict({**payload, "id": pid or None}, source="user")
            if mode.id in self._plugin_modes:
                raise ValueError(_i18n_t("modes_897184a467", "模式 {0} 由插件提供，不能在这里修改", (mode.id)))
            self._user_modes[mode.id] = mode
            self._write()
        self._notify()
        return mode

    def delete(self, mode_id: str) -> bool:
        """Delete a user mode / override. Built-ins cannot be deleted outright."""
        mid = normalize_mode_id(mode_id)
        with self._lock:
            if mid in self._plugin_modes:
                raise ValueError(_i18n_t("modes_7cbe812b60", "模式 {0} 由插件提供，不能删除", (mid)))
            if mid not in self._user_modes:
                return False
            del self._user_modes[mid]
            # Deleting an override of a built-in mode keeps it usable, so keep
            # it as the default; deleting a user-only mode falls back to Build.
            if self._default_id == mid and mid not in _BUILTIN_MODES:
                self._default_id = DEFAULT_MODE_ID
            self._write()
        self._notify()
        return True

    def set_default(self, mode_id: str) -> Mode:
        mid = normalize_mode_id(mode_id)
        mode = self.get(mid)
        if mode is None:
            raise ValueError(_i18n_t("modes_9b853c164a", "模式不存在: {0}", (mode_id)))
        with self._lock:
            self._default_id = mode.id
            self._write()
        self._notify()
        return mode

    # -------------------------------------------------------------- plugins

    def register_plugin_mode(self, mode: Mode | Dict[str, Any], owner: Any = None) -> Mode:
        if isinstance(mode, dict):
            mode = Mode.from_dict(mode, source="plugin")
        mode.source = "plugin"
        if not mode.id:
            mode.id = _slugify(mode.name)
        mode.id = normalize_mode_id(mode.id)
        if not mode.id:
            raise ValueError(_i18n_t("modes_8f6afef0d0", "模式 ID 不能为空"))
        if not mode.name:
            mode.name = mode.id
        with self._lock:
            self._plugin_modes[mode.id] = (mode, owner)
        log.info(_i18n_t("modes_69bd78c22c", "插件模式已注册: %s (%s)"), mode.id, getattr(owner, "name", "core"))
        self._notify()
        return mode

    def unregister_plugin_mode(self, mode_id: str, owner: Any = None) -> bool:
        try:
            mid = normalize_mode_id(mode_id)
        except ValueError:
            return False
        with self._lock:
            entry = self._plugin_modes.get(mid)
            if entry is None:
                return False
            if owner is not None and entry[1] is not owner:
                return False
            self._plugin_modes.pop(mid, None)
        log.info(_i18n_t("modes_6b0217468b", "插件模式已移除: %s"), mid)
        self._notify()
        return True

    def unregister_owner(self, owner: Any) -> None:
        if owner is None:
            return
        removed: List[str] = []
        with self._lock:
            for mid, (_, registered_owner) in list(self._plugin_modes.items()):
                if registered_owner is owner:
                    self._plugin_modes.pop(mid, None)
                    removed.append(mid)
        if removed:
            log.info(_i18n_t("modes_149765239b", "已移除插件 %s 的模式: %s"),
                     getattr(owner, "name", owner), ", ".join(removed))
            self._notify()

    # ------------------------------------------------------------ listeners

    def subscribe(self, callback: Callable[[Dict[str, Any]], None]) -> Callable[[], None]:
        """Register a listener called whenever the effective mode list changes."""
        with self._lock:
            self._listeners.append(callback)

        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._listeners.remove(callback)
                except ValueError:
                    pass

        return unsubscribe

    def _notify(self) -> None:
        payload = self.payload()
        with self._lock:
            listeners = list(self._listeners)
        for callback in listeners:
            try:
                callback(payload)
            except Exception:
                log.exception(_i18n_t("modes_e6c79ca6d8", "模式变更监听器执行失败"))


# --------------------------------------------------------------- singleton

_MANAGER: Optional[ModeManager] = None
_MANAGER_LOCK = threading.Lock()


def init_mode_manager(store_path: Optional[str] = None) -> ModeManager:
    """Create (or replace) the process-wide mode manager."""
    global _MANAGER
    with _MANAGER_LOCK:
        _MANAGER = ModeManager(store_path)
    return _MANAGER


def get_mode_manager() -> ModeManager:
    """Return the process-wide mode manager, creating it on first use."""
    global _MANAGER
    if _MANAGER is None:
        with _MANAGER_LOCK:
            if _MANAGER is None:
                _MANAGER = ModeManager()
    return _MANAGER


# ---------------------------------------------------------------- /mode cmd

def make_mode_command(manager: ModeManager, i18n: Any = None) -> Callable[[List[str]], str]:
    """Build the handler for the built-in ``/mode`` command."""

    def tr(key: str, default: str, **kwargs) -> str:
        if i18n is not None:
            try:
                return i18n.t(key, default, **kwargs)
            except Exception:
                pass
        try:
            return default.format(**kwargs)
        except Exception:
            return default

    def describe(mode: Mode) -> str:
        # Built-in descriptions follow the UI language; custom/plugin modes
        # keep exactly what their author wrote.
        if mode.source == "builtin":
            return tr(f"mode_{mode.id}_description", mode.description)
        return mode.description or ""

    def handler(args: List[str]) -> str:
        from .session_context import get_active_session

        query = " ".join(args).strip()
        session = get_active_session()
        current_id = getattr(session, "active_mode_id", None) or manager.default_mode_id

        if not query or query.lower() in ("list", "ls", "all"):
            from .command_help import (display_width, md_heading, md_quote,
                                       pad, style_for_platform)

            entries = [(mode, f"{mode.name} ({mode.id})")
                       for mode in manager.list_modes()]

            # WebUI / CLI paint Markdown: headings and bullets carry the
            # structure, and the current mode is marked with ▶ + bold.
            if style_for_platform() == "markdown":
                parts = [md_heading(2, f"🎛️ {tr('mode_list_title', 'Available modes')}")]
                items = []
                for mode, _label in entries:
                    mark = "▶ " if mode.id == current_id else ""
                    line = f"- {mark}**{mode.name}** (`{mode.id}`)"
                    desc = describe(mode)
                    if desc:
                        line += f" — {desc}"
                    items.append(line)
                parts.append("\n".join(items))
                parts.append(md_quote(tr("mode_usage", "Use /mode <name> to switch.")))
                return "\n\n".join(parts)

            width = max((display_width(label) for _, label in entries), default=0)
            lines = [tr("mode_list_header", "Available modes:")]
            for mode, label in entries:
                # The marker column must keep the same display width for every
                # row (▶ is two cells), otherwise the descriptions shear.
                mark = "▶" if mode.id == current_id else "  "
                line = f"  {mark} {pad(label, width)}"
                desc = describe(mode)
                if desc:
                    line += f"  {desc}"
                lines.append(line.rstrip())
            lines.append("")
            lines.append(tr("mode_usage", "Use /mode <name> to switch."))
            return "\n".join(lines)

        mode = manager.find(query)
        if mode is None:
            names = ", ".join(m.id for m in manager.list_modes())
            return tr("mode_not_found", "Unknown mode: {name}. Available: {modes}",
                      name=query, modes=names)

        if session is None:
            return tr("mode_no_session",
                      "No active session; run this command from a conversation.")

        if getattr(session, "set_mode", None) is None:
            return tr("mode_no_session",
                      "No active session; run this command from a conversation.")
        applied = session.set_mode(mode.id)
        if applied is None:
            return tr("mode_not_found", "Unknown mode: {name}. Available: {modes}",
                      name=query, modes=", ".join(m.id for m in manager.list_modes()))
        return tr("mode_switched", "Switched to {name} mode.", name=applied.name)

    return handler
