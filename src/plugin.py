from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)
import fnmatch
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Set, TYPE_CHECKING

from .commands import CommandRegistry, Command
from .tools import ToolRegistry, ToolDef
from .hooks import HookManager
from .ownership import CURRENT_OWNER

from src.logger import get_logger

log = get_logger("plugin")

if TYPE_CHECKING:
    from .config import AppConfig
    from .i18n import I18n


@dataclass
class PluginContext:
    command_registry: CommandRegistry
    tool_registry: ToolRegistry
    hook_manager: HookManager
    app_config: Optional[AppConfig] = None
    cli_args: Optional[Any] = None
    plugin_manager: Optional[Any] = None
    i18n: Optional[Any] = None
    # True when the process was started with ``--debug`` (global verbose logs).
    debug: bool = False
    _cli_arguments: List[tuple] = field(default_factory=list)
    _turn_intervals: List[tuple] = field(default_factory=list)
    system_message: Optional[dict] = None
    # Per-session configuration profile manager (see ``src.profiles``). Set by
    # ``main.py`` so adapters/frontends can resolve persona/plugins/tools.
    profile_manager: Optional[Any] = None
    # Execution-mode registry (see ``src.modes``). Plugins can publish custom
    # modes through :meth:`register_mode`.
    mode_manager: Optional[Any] = None
    # Remote plugin manager (see ``src.remote``). Only set in the main process
    # when ``remote_plugins`` is configured; a plugin host leaves it ``None``.
    remote_manager: Optional[Any] = None

    def register_mode(self, mode: Optional[Any] = None, **kwargs) -> Any:
        """Publish a mode owned by the calling plugin.

        Usage::

            ctx.register_mode(
                id="research",
                name="Research",
                description="Web research without touching the workspace",
                plugins=["*",],
                excluded_plugins=["shell", "code_exec"],
                tools=["web_search", "fetch_webpage", "read_file"],
                prompt="Cite sources for every claim.",
            )

        A :class:`src.modes.Mode` instance or a dict with the same fields is
        accepted as the first argument too. The mode disappears automatically
        when the plugin is unloaded/disabled.
        """
        from .modes import Mode, get_mode_manager

        manager = self.mode_manager or get_mode_manager()
        self.mode_manager = manager
        if mode is None:
            mode = Mode.from_dict(kwargs, source="plugin")
        elif isinstance(mode, dict):
            mode = Mode.from_dict(mode, source="plugin")
        elif kwargs:
            raise ValueError("pass either a Mode/dict or keyword fields, not both")
        return manager.register_plugin_mode(mode, CURRENT_OWNER.get())

    def unregister_mode(self, mode_id: str) -> bool:
        """Remove a plugin-provided mode by id."""
        from .modes import get_mode_manager

        manager = self.mode_manager or get_mode_manager()
        return manager.unregister_plugin_mode(mode_id, CURRENT_OWNER.get())

    @property
    def workspace(self) -> str:
        """Directory of the running turn's workspace (see ``src.workspace``).

        Falls back to the process-wide default workspace when nothing is bound,
        so plugins can always read it without null checks.
        """
        from .workspace import current_workspace
        return current_workspace()

    def t(self, key: str, default: Optional[str] = None, **kwargs) -> str:
        """Translate a key using the plugin's i18n, falling back to core i18n."""
        if self.i18n:
            return self.i18n.t(key, default=default, **kwargs)
        # Format the fallback too: a plugin may be loaded without an i18n (tests,
        # headless hosts), and a template left with a literal ``{count}`` reads
        # worse than a translated one.
        text = default or key
        if kwargs:
            try:
                return text.format(**kwargs)
            except (KeyError, IndexError, ValueError):
                return text
        return text

    def add_cli_argument(self, *name_or_flags, **kwargs):
        self._cli_arguments.append((name_or_flags, kwargs))

    def register_turn_interval(self, name: str, interval: int, callback):
        self._turn_intervals.append((name, interval, callback))

    def remove_turn_interval(self, name: str):
        self._turn_intervals[:] = [
            item for item in self._turn_intervals if item[0] != name
        ]


@dataclass
class ContextInjection:
    tag: str
    content: str
    position: Literal["before", "after"] = "before"


@dataclass
class PromptInjection:
    """A plugin-provided prompt fragment for a mode that opts in.

    Ordinary modes receive task instructions through
    ``message:system_injections``. A pure-chat mode such as 「日常」 disables
    that hook, because a task prompt there would turn roleplay into work.
    Such a mode can instead set ``guidance_injections=True``: plugins then get
    ``message:prompt_injections`` and may contribute *conversation guidance*
    (how the frontend splits messages, which inline control tags exist, ...)
    without any of the agent/task framing.

    ``target`` chooses where the fragment lands:

    * ``"system"`` - appended to the system prompt under a short heading;
    * ``"user"``   - wrapped into the per-turn user message next to the normal
      ``<context_injection>`` blocks, so it travels with the message itself.

    ``position`` only matters for the user target; ``priority`` orders
    fragments (lower first) so a frontend can pin its guidance above another
    plugin's.
    """

    tag: str
    content: str
    target: Literal["system", "user"] = "system"
    position: Literal["before", "after"] = "after"
    priority: int = 100


def normalize_prompt_injection(value: Any,
                               default_target: str = "system"
                               ) -> Optional[PromptInjection]:
    """Coerce one hook result into a :class:`PromptInjection`.

    Accepts a ``PromptInjection``, a plain string (treated as system guidance),
    a ``ContextInjection`` (retargeted to ``default_target``) or a dict with
    ``tag`` / ``content`` / ``target`` / ``position`` / ``priority``. Returns
    ``None`` for empty content so a plugin can opt out by returning ``None``.

    Kept next to the dataclass so local plugins and the remote-hook bridge
    (whose results arrive as plain JSON) parse identically.
    """
    if value is None:
        return None
    if isinstance(value, PromptInjection):
        if not str(value.content or "").strip():
            return None
        return value
    if isinstance(value, ContextInjection):
        return PromptInjection(
            tag=value.tag, content=value.content, target=default_target,
            position=value.position)
    if isinstance(value, dict):
        content = str(value.get("content") or "").strip()
        if not content:
            return None
        target = str(value.get("target") or default_target).strip().lower()
        if target not in ("system", "user"):
            target = default_target
        position = str(value.get("position") or "after").strip().lower()
        if position not in ("before", "after"):
            position = "after"
        try:
            priority = int(value.get("priority", 100))
        except (TypeError, ValueError):
            priority = 100
        return PromptInjection(
            tag=str(value.get("tag") or "plugin_guidance").strip() or "plugin_guidance",
            content=content,
            target=target,
            position=position,
            priority=priority,
        )
    text = str(value or "").strip()
    if not text:
        return None
    # A bare string carries no target. Treat it as system guidance so it is not
    # duplicated when the core collects the user-message target as well; a
    # plugin that wants user-message guidance returns a dict/PromptInjection.
    return PromptInjection(tag="plugin_guidance", content=text, target="system")


# 平台来源标记，用于让插件区分「当前这条消息来自哪个前端」。
# - "qq"  ：QQ 适配器（消息被 <qq_context> 包裹）
# - "web" ：WebUI（消息被 <web_user> 前缀标注）
# - "cli" ：本地终端 / 其它未知来源
_QQ_CONTEXT_RE = r"<\s*qq_context\b"
_WEB_USER_RE = r"<\s*web_user\b"


def detect_platform(message: str) -> str:
    """从一条（可能被前端标注过的）用户消息中推断来源平台。

    插件可以在 ``message:context_injections`` 钩子里拿到 ``platform`` 参数，
    也可以自己在任何地方调用这个函数兜底判断。默认返回 ``"cli"``。
    """
    if not message:
        return "cli"
    if re.search(_QQ_CONTEXT_RE, message, re.IGNORECASE):
        return "qq"
    if re.search(_WEB_USER_RE, message, re.IGNORECASE):
        return "web"
    return "cli"


class Plugin(ABC):
    name: str = ""
    description: str = ""
    # Help page metadata (see ``src.command_help``): the icon that marks this
    # plugin's group in ``/help``, and the heading shown next to it. A plugin
    # that registers commands should set both; leaving them empty falls back to
    # the neutral bullet and the plugin name, so third-party plugins still get a
    # readable (if plain) entry.
    help_icon: str = "🔹"
    help_title: str = ""

    @abstractmethod
    def on_load(self, ctx: PluginContext):
        ...

    def on_unload(self, ctx: PluginContext):
        pass

    def on_config_reload(self, ctx: PluginContext):
        """Called by ``PluginManager.reload_plugin`` to apply new config.

        Plugins with runtime state (servers, adapters, caches) should override
        this to reconfigure themselves in place. The default implementation is
        a no-op, in which case the manager performs a full module reload.
        """
        pass


class PluginManager:
    DISABLED_PLUGINS_PATH = Path("plugins") / "config" / "disabled_plugins.json"

    def __init__(self, command_registry: CommandRegistry, tool_registry: ToolRegistry,
                 hook_manager: Optional[HookManager] = None,
                 app_config: Optional[Any] = None,
                 i18n: Optional[Any] = None,
                 disabled_plugins: Optional[Set[str]] = None,
                 mode_manager: Optional[Any] = None,
                 disabled_plugins_path: Optional[Any] = None):
        self.ctx = PluginContext(
            command_registry=command_registry,
            tool_registry=tool_registry,
            hook_manager=hook_manager or HookManager(),
            app_config=app_config,
            plugin_manager=self,
            i18n=i18n,
            mode_manager=mode_manager,
        )
        # Generic live output (a tool declaring ``live_output`` in its schema)
        # is published through the same hook bus the WebUI listens on.
        self.ctx.tool_registry.hooks = self.ctx.hook_manager
        self._plugins: List[Plugin] = []
        self._discovered: Dict[str, Dict[str, Any]] = {}
        # A plugin host keeps its own disabled list so it never edits the main
        # program's plugins/config/disabled_plugins.json.
        self._disabled_path = Path(disabled_plugins_path or self.DISABLED_PLUGINS_PATH)
        if disabled_plugins is None:
            disabled_plugins = self._read_disabled_plugins()
        self._disabled_plugins: Set[str] = {str(n) for n in (disabled_plugins or set())}

    def _read_disabled_plugins(self) -> Set[str]:
        try:
            data = json.loads(self._disabled_path.read_text(encoding="utf-8"))
            names = data.get("disabled_plugins")
            if isinstance(names, list):
                return {str(n).strip() for n in names if str(n).strip()}
        except Exception:
            pass
        return set()

    def _write_disabled_plugins(self) -> None:
        try:
            self._disabled_path.parent.mkdir(parents=True, exist_ok=True)
            self._disabled_path.write_text(
                json.dumps({"disabled_plugins": sorted(self._disabled_plugins)},
                           ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def get_cli_arguments(self) -> List[tuple]:
        return list(self.ctx._cli_arguments)

    def load(self, plugin: Plugin, module_name: Optional[str] = None,
             source_path: Optional[str] = None, origin: str = "local",
             remote_host: Optional[str] = None):
        plugin._plugin_module_name = module_name or plugin.__class__.__module__
        plugin._plugin_source_path = source_path
        plugin._plugin_origin = origin
        plugin._plugin_remote_host = remote_host
        token = CURRENT_OWNER.set(plugin)
        try:
            plugin.on_load(self.ctx)
        except Exception:
            log.exception(_i18n_t("plugin_4e47f08577", "插件加载失败: %s"), plugin.name)
            # A plugin that failed halfway may already have registered modes.
            self._remove_owned_modes(plugin)
            raise
        finally:
            CURRENT_OWNER.reset(token)
        self._plugins.append(plugin)
        if origin != "local" or remote_host:
            # Remote proxies have no directory entry of their own; record them
            # so the panel/help/profiles see a normal discovered plugin.
            self.note_discovered(
                plugin.name,
                description=getattr(plugin, "description", "") or "",
                origin=origin,
                remote_host=remote_host,
                remote_name=getattr(plugin, "remote_name", None),
            )
        log.debug(_i18n_t("plugin_e072646e9b", "插件已加载: %s (module=%s, origin=%s)"),
                  plugin.name, module_name or plugin.__class__.__module__, origin)

    def note_discovered(self, name: str, description: str = "", module: str = "",
                        path: str = "", origin: str = "local",
                        remote_host: Optional[str] = None,
                        remote_name: Optional[str] = None) -> None:
        """Record a plugin in the discovered table (used for remote proxies)."""
        entry = self._discovered.setdefault(str(name), {})
        entry["description"] = description or entry.get("description", "")
        entry["origin"] = origin
        if module:
            entry["module"] = module
        if path:
            entry["path"] = path
        if remote_host:
            entry["remote_host"] = remote_host
        if remote_name:
            entry["remote_name"] = remote_name

    def _remove_owned_modes(self, plugin: Plugin) -> None:
        manager = getattr(self.ctx, "mode_manager", None)
        if manager is not None:
            try:
                manager.unregister_owner(plugin)
            except Exception:
                log.exception(_i18n_t("plugin_170881d0e8", "移除插件模式失败: %s"), getattr(plugin, "name", plugin))

    def reload_plugin(self, name: str) -> Dict[str, Any]:
        """Reload a plugin by name, applying freshly written config.

        Plugins overriding ``on_config_reload`` reconfigure themselves in place.
        Others get a full module re-import (registrations from the previous
        instance are removed first, so hooks/tools/commands do not duplicate).
        """
        targets = [p for p in self._plugins if p.name == name]
        if not targets:
            log.warning(_i18n_t("plugin_17a027a2c9", "重载插件失败，未找到: %s"), name)
            return {"ok": False, "error": _i18n_t("plugin_66601ce889", "未找到插件: {0}", (name))}
        entry = self._discovered.get(name) or {}
        if entry.get("origin") == "remote":
            manager = getattr(self.ctx, "remote_manager", None)
            host_id = entry.get("remote_host")
            remote_name = entry.get("remote_name") or name
            if manager is None or not host_id:
                return {"ok": False, "error": _i18n_t("plugin_5651193d42", "远程插件管理器不可用")}
            return manager.reload_plugin(host_id, remote_name)
        hot = False
        for plugin in list(targets):
            if type(plugin).on_config_reload is not Plugin.on_config_reload:
                try:
                    plugin.on_config_reload(self.ctx)
                except Exception as exc:
                    log.exception(_i18n_t("plugin_1f3ffc38a3", "插件热重载失败: %s"), name)
                    return {"ok": False, "error": _i18n_t("plugin_200401b322", "重载失败: {0}", (exc))}
                hot = True
            else:
                try:
                    self._hard_reload(plugin)
                except Exception as exc:
                    log.exception(_i18n_t("plugin_d1da29017f", "插件重新加载失败: %s"), name)
                    return {"ok": False, "error": _i18n_t("plugin_b8409be874", "重新加载失败: {0}", (exc))}
        log.info(_i18n_t("plugin_62b3e48383", "插件已重载: %s (hot=%s)"), name, hot)
        return {"ok": True, "hot": hot}

    def _hard_reload(self, plugin: Plugin) -> None:
        self.ctx.tool_registry.unregister_owner(plugin)
        self.ctx.command_registry.unregister_owner(plugin)
        self.ctx.hook_manager.remove_owner(plugin)
        self._remove_owned_modes(plugin)
        try:
            plugin.on_unload(self.ctx)
        except Exception:
            pass
        if plugin in self._plugins:
            self._plugins.remove(plugin)

        module_name = getattr(plugin, "_plugin_module_name", None)
        source_path = getattr(plugin, "_plugin_source_path", None)
        if module_name and source_path and os.path.isfile(source_path):
            self._purge_module(module_name)
            self._load_module(module_name, source_path)

    @staticmethod
    def _purge_module(module_name: str) -> None:
        for key in list(sys.modules.keys()):
            if key == module_name or key.startswith(module_name + "."):
                sys.modules.pop(key, None)

    def unload_all(self):
        for p in self._plugins:
            try:
                p.on_unload(self.ctx)
            except Exception:
                log.exception(_i18n_t("plugin_b013c755f1", "插件卸载失败: %s"), getattr(p, "name", p))
            self._remove_owned_modes(p)
        self._plugins.clear()
        log.debug(_i18n_t("plugin_9ca209449a", "所有插件已卸载"))

    @staticmethod
    def _matches_filter(name: str, include: Optional[List[str]],
                        exclude: Optional[List[str]]) -> bool:
        """fnmatch-based include/exclude test for a plugin entry name."""
        if exclude and any(fnmatch.fnmatchcase(name, pat) for pat in exclude):
            return False
        if not include:
            return True
        return any(fnmatch.fnmatchcase(name, pat) for pat in include)

    def discover(self, plugin_dir: str, *, include: Optional[List[str]] = None,
                 exclude: Optional[List[str]] = None,
                 ignore_errors: bool = False,
                 install_requirements: bool = True) -> List[str]:
        """Load every plugin in ``plugin_dir``.

        ``include``/``exclude`` are fnmatch patterns matched against the entry
        name (package directory or module filename). ``ignore_errors`` is what
        a plugin host uses: one broken plugin is reported in the catalog and
        the rest still load. Returns human-readable load errors.
        """
        errors: List[str] = []
        if not os.path.isdir(plugin_dir):
            log.warning(_i18n_t("plugin_d893f34a59", "插件目录不存在: %s"), plugin_dir)
            return errors
        log.debug(_i18n_t("plugin_f42657908c", "扫描插件目录: %s"), plugin_dir)
        sys.path.insert(0, os.path.dirname(plugin_dir))
        for entry in sorted(os.listdir(plugin_dir)):
            path = os.path.join(plugin_dir, entry)
            is_module = (os.path.isfile(path) and entry.endswith('.py')
                         and not entry.startswith('_'))
            is_package = os.path.isdir(path) and not entry.startswith('_')
            if not (is_module or is_package):
                continue
            name = entry[:-3] if is_module else entry
            if not self._matches_filter(name, include, exclude):
                log.debug(_i18n_t("plugin_a3a177720c", "插件被 include/exclude 跳过: %s"), name)
                continue
            if is_package:
                init_path = os.path.join(path, '__init__.py')
                if not os.path.isfile(init_path):
                    continue
                module_name, module_path = entry, init_path
            else:
                module_name, module_path = name, path
            try:
                if install_requirements:
                    self._install_requirements(self._requirements_path(path), name)
                self._load_module(module_name, module_path)
            except Exception as exc:
                errors.append(f"{name}: {exc}")
                if not ignore_errors:
                    raise
                log.error(_i18n_t("plugin_e558f61c35", "插件加载失败（已跳过）: %s: %s"), name, exc)
        return errors

    @staticmethod
    def _requirements_path(plugin_path: str) -> Optional[str]:
        """Locate the requirements file of a plugin (package dir or single module)."""
        if not plugin_path:
            return None
        if plugin_path.endswith(".py"):
            candidate = plugin_path[:-3] + ".requirements.txt"
        else:
            candidate = os.path.join(plugin_path, "requirements.txt")
        return candidate if os.path.isfile(candidate) else None

    def _install_requirements(self, req_path: Optional[str], plugin_name: str = "") -> bool:
        """Install a plugin's requirements. Never raises.

        A disabled plugin should not pay for its dependencies, and a failing
        install (offline machine, no ``uv``, no wheels, no compiler) must not
        abort discovery: the plugin is expected to degrade gracefully when an
        optional backend is missing, so we log and carry on.
        """
        if not req_path:
            return False
        if plugin_name and plugin_name in self._disabled_plugins:
            log.debug(_i18n_t("plugin_efd00afe53", "插件已禁用，跳过依赖安装: %s"), plugin_name)
            return False

        commands: List[List[str]] = []
        if shutil.which("uv"):
            # ``--python`` pins uv to the interpreter running us instead of
            # relying on some .venv being found next to the cwd.
            commands.append(["uv", "pip", "install", "--python", sys.executable, "-r", req_path])
        commands.append([sys.executable, "-m", "pip", "install", "-r", req_path])

        log.info("Installing dependencies from %s...", req_path)
        errors: List[str] = []
        for cmd in commands:
            try:
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
            except Exception as exc:  # FileNotFoundError / TimeoutExpired / ...
                errors.append(f"{cmd[1] if len(cmd) > 1 else cmd[0]}: {exc}")
                continue
            if result.returncode == 0:
                log.info(_i18n_t("plugin_31e978da7a", "依赖安装完成 (%s): %s"), cmd[0], req_path)
                return True
            tail = (result.stderr or result.stdout or "").strip()
            errors.append(f"{cmd[0]}: {tail[-400:]}")
        log.error(_i18n_t("plugin_8bcc5d5e02", "依赖安装失败 (%s)，插件继续加载:\n%s"), req_path, "\n".join(errors))
        return False

    def _load_module(self, module_name: str, path: str):
        log.debug(_i18n_t("plugin_fb88f2ced3", "导入插件模块: %s (%s)"), module_name, path)
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec and spec.loader:
            module = importlib.util.module_from_spec(spec)
            if path.endswith('__init__.py'):
                pkg_dir = os.path.dirname(path)
                spec.submodule_search_locations = [pkg_dir]
                module.__package__ = module_name
                module.__path__ = [pkg_dir]
            else:
                module.__package__ = module_name.rpartition('.')[0]
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
            except Exception:
                log.exception(_i18n_t("plugin_401069a260", "插件模块导入失败: %s (%s)"), module_name, path)
                sys.modules.pop(module_name, None)
                raise
            for attr in dir(module):
                obj = getattr(module, attr)
                if isinstance(obj, type) and issubclass(obj, Plugin) and obj is not Plugin:
                    name = getattr(obj, "name", "") or module_name
                    self._discovered[name] = {
                        "module": module_name,
                        "path": path,
                        "description": getattr(obj, "description", "") or "",
                        "origin": "local",
                    }
                    if name in self._disabled_plugins:
                        continue
                    self.load(obj(), module_name=module_name, source_path=path)

    def list_plugin_states(self) -> List[Dict[str, Any]]:
        """Every discovered plugin with its enabled state (for the panel).

        ``origin`` is ``local`` for plugins loaded from this process's own
        directory and ``remote`` for proxies backed by a plugin host;
        ``available`` lets the UI grey out a remote plugin whose host is down.
        """
        loaded = {p.name: p for p in self._plugins}
        states: List[Dict[str, Any]] = []
        for name, entry in sorted(self._discovered.items()):
            plugin = loaded.get(name)
            states.append(self._state_entry(name, plugin, entry))
        # Include anything loaded that was not discovered via a file (edge case).
        for name, plugin in loaded.items():
            if name not in self._discovered:
                states.append(self._state_entry(name, plugin, {}))
        return states

    @staticmethod
    def _state_entry(name: str, plugin: Optional[Plugin],
                     entry: Dict[str, Any]) -> Dict[str, Any]:
        available = getattr(plugin, "available", None) if plugin is not None else None
        return {
            "name": name,
            "description": (getattr(plugin, "description", "") if plugin else "")
                           or entry.get("description", ""),
            "enabled": plugin is not None,
            "loaded": plugin is not None,
            "origin": entry.get("origin") or "local",
            "remote_host": entry.get("remote_host") or None,
            "available": True if available is None else bool(available),
        }

    def unload_plugin(self, name: str, persist: bool = False) -> Dict[str, Any]:
        """Unload a loaded plugin and remove every capability it registered.

        ``persist`` also writes it to the disabled list. Remote proxies are
        unloaded with ``persist=False`` during catalog refreshes: the manager
        keeps its own disabled state and must not edit the local list.
        """
        name = str(name)
        running = [p for p in self._plugins if p.name == name]
        if not running:
            if persist:
                self._disabled_plugins.add(name)
                self._write_disabled_plugins()
            return {"ok": True, "enabled": False}
        for plugin in running:
            self.ctx.tool_registry.unregister_owner(plugin)
            self.ctx.command_registry.unregister_owner(plugin)
            self.ctx.hook_manager.remove_owner(plugin)
            self._remove_owned_modes(plugin)
            try:
                plugin.on_unload(self.ctx)
            except Exception:
                log.exception(_i18n_t("plugin_b013c755f1", "插件卸载失败: %s"), name)
            if plugin in self._plugins:
                self._plugins.remove(plugin)
        if persist:
            self._disabled_plugins.add(name)
            self._write_disabled_plugins()
        return {"ok": True, "enabled": False}

    def set_plugin_enabled(self, name: str, enabled: bool) -> Dict[str, Any]:
        """Load or unload a discovered plugin at runtime, persisting the choice."""
        name = str(name)
        entry = self._discovered.get(name) or {}
        if entry.get("origin") == "remote":
            manager = getattr(self.ctx, "remote_manager", None)
            host_id = entry.get("remote_host")
            remote_name = entry.get("remote_name") or name
            if manager is None or not host_id:
                return {"ok": False, "error": _i18n_t("plugin_5651193d42", "远程插件管理器不可用")}
            return manager.set_plugin_enabled(host_id, remote_name, bool(enabled))

        running = [p for p in self._plugins if p.name == name]
        if enabled:
            if running:
                return {"ok": True, "enabled": True}
            if not entry:
                return {"ok": False, "error": _i18n_t("plugin_86423217a4", "未发现插件: {0}", (name))}
            self._disabled_plugins.discard(name)
            try:
                self._install_requirements(self._requirements_path(entry["path"]), name)
                self._purge_module(entry["module"])
                self._load_module(entry["module"], entry["path"])
            except Exception as exc:
                self._disabled_plugins.add(name)
                return {"ok": False, "error": _i18n_t("plugin_54f3d2166e", "启用失败: {0}", (exc))}
            self._write_disabled_plugins()
            return {"ok": True, "enabled": True}

        result = self.unload_plugin(name, persist=True)
        if result.get("ok"):
            result["enabled"] = False
        return result

    @property
    def plugins(self) -> List[Plugin]:
        return list(self._plugins)
