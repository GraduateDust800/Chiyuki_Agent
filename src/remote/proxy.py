"""Proxy plugin objects that stand in for plugins living on another machine.

Each remote plugin becomes one :class:`RemotePluginProxy` instance and is
loaded through the normal :class:`src.plugin.PluginManager`. That single
decision buys a lot:

* ownership tracking (``CURRENT_OWNER``) works, so profiles/modes can enable or
  disable a remote plugin exactly like a local one;
* ``/help`` grouping uses ``help_icon`` / ``help_title`` unchanged;
* the admin panel lists it next to local plugins;
* unloading/reloading goes through the same code paths.

The proxy registers thin tool/command/hook wrappers that tunnel over the host
connection. Nothing else in the core needs to know the plugin is remote.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import json
from typing import Any, Dict, List, Optional

from .artifacts import deliver_artifacts, rewrite_paths
from .hooks import RemoteHookBridge, build_call_context
from .protocol import RemoteError, json_safe, sanitize_name

from src.commands import Command
from src.plugin import Plugin, PluginContext
from src.tools import ToolDef

from src.logger import get_logger

log = get_logger("remote.proxy")


class RemotePluginProxy(Plugin):
    def __init__(self, host: Any, info: Dict[str, Any], name: str,
                 tags: bool = True):
        self._host = host
        self._info = dict(info or {})
        self.name = name
        self.description = str(self._info.get("description") or "")
        self.help_icon = str(self._info.get("help_icon") or "🔹")
        self.help_title = str(self._info.get("help_title") or "")
        self._tag = f"[{host.config.label}] "
        self._tags = tags
        self._disabled = False
        self._ctx: Optional[PluginContext] = None
        self._tool_names: Dict[str, str] = {}     # local -> remote
        self._command_names: Dict[str, str] = {}  # local -> remote
        self._bridges: List[tuple] = []           # (event, callback)

    # ------------------------------------------------------------ properties

    @property
    def remote_name(self) -> str:
        return str(self._info.get("name") or self.name)

    @property
    def host_id(self) -> str:
        return str(self._host.config.id)

    @property
    def available(self) -> bool:
        """False while the host is offline or the plugin is deliberately off."""
        return bool(getattr(self._host, "connected", False)) and not self._disabled

    def _set_disabled(self, disabled: bool) -> None:
        self._disabled = bool(disabled)

    # -------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        for tool in self._info.get("tools") or []:
            self._register_tool(ctx, tool)
        for command in self._info.get("commands") or []:
            self._register_command(ctx, command)
        self._register_hooks(ctx)

    def on_unload(self, ctx: PluginContext):
        ctx.tool_registry.unregister_owner(self)
        ctx.command_registry.unregister_owner(self)
        ctx.hook_manager.remove_owner(self)
        self._bridges.clear()
        self._tool_names.clear()
        self._command_names.clear()

    def hook_events(self) -> List[str]:
        return [event for event, _ in self._bridges]

    # -------------------------------------------------------- web_* forwarding

    def __getattr__(self, item: str):
        """Forward ``web_*`` calls to the real plugin on the host.

        The WebUI reads snapshots directly off plugin instances (memory page,
        todo panel). Those helpers are not tools/commands/hooks, so the proxy
        would otherwise just be missing them and every WebUI poll raised
        ``AttributeError``. Only ``web_*`` names are forwarded.
        """
        if item.startswith("web_") and item.replace("_", "").isalnum():
            return lambda *args, **kwargs: self._call_web_method(
                item, *args, **kwargs)
        raise AttributeError(item)

    def _call_web_method(self, method: str, *args, **kwargs):
        if not self.available:
            raise RuntimeError(
                _i18n_t("proxy_6b4f8576c6", "远程插件宿主 {0} 当前不可用（未连接）", (self.host_id)))
        timeout = float(getattr(self._host.config, "call_timeout", 60) or 60)
        payload = self._host.request("plugins/method", {
            "plugin": self.remote_name,
            "method": method,
            "args": json_safe(list(args)),
            "kwargs": json_safe(dict(kwargs)),
            "context": build_call_context(),
        }, timeout=min(max(timeout, 5.0), 120.0))
        if not isinstance(payload, dict):
            return payload
        return payload.get("result")

    # ------------------------------------------------------------------ tools

    def _unique_tool_name(self, ctx: PluginContext, raw: str) -> Optional[str]:
        base = sanitize_name(raw, fallback="tool")
        candidates = [base, f"{base}_{sanitize_name(self.host_id)}"]
        for candidate in candidates:
            if ctx.tool_registry.get(candidate) is None:
                return candidate
        return None

    def _register_tool(self, ctx: PluginContext, spec: Dict[str, Any]) -> None:
        remote_name = str(spec.get("name") or "").strip()
        if not remote_name:
            return
        local_name = self._unique_tool_name(ctx, remote_name)
        if local_name is None:
            log.warning(_i18n_t("proxy_71e57c842c", "远程工具重名，已跳过: %s/%s"), self.host_id, remote_name)
            return
        description = str(spec.get("description") or "")
        if self._tags and self._tag.strip():
            description = f"{self._tag}{description}"
        parameters = spec.get("parameters")
        if not isinstance(parameters, dict) or not parameters:
            parameters = {"type": "object", "properties": {}}
        tool = ToolDef(
            name=local_name,
            description=description,
            parameters=parameters,
            handler=lambda _remote=remote_name, **kwargs: self._call_tool(_remote, kwargs),
        )
        ctx.tool_registry.register(tool)
        self._tool_names[local_name] = remote_name

    def _call_tool(self, remote_name: str, arguments: Dict[str, Any]) -> str:
        if not self.available:
            return _i18n_t("proxy_3e88c9aa2b", "Error: 远程插件宿主 {0} 当前不可用（未连接）", (self.host_id))
        try:
            result = self._host.request("tools/call", {
                "tool": remote_name,
                "arguments": json_safe(arguments),
                "context": build_call_context(),
            }, timeout=self._host.config.call_timeout)
        except RemoteError as exc:
            return _i18n_t("proxy_4326fd38c4", "Error: 远程工具 {0} 调用失败: {1}", (remote_name), (exc.message))
        except Exception as exc:  # pragma: no cover - defensive
            return _i18n_t("proxy_4326fd38c4", "Error: 远程工具 {0} 调用失败: {1}", (remote_name), (exc))
        return self._format_result(result, remote_name)

    # --------------------------------------------------------------- commands

    def _register_command(self, ctx: PluginContext, spec: Dict[str, Any]) -> None:
        remote_name = str(spec.get("name") or "").strip()
        if not remote_name:
            return
        local_name = sanitize_name(remote_name, fallback="command")
        aliases = [sanitize_name(a, fallback="alias")
                   for a in (spec.get("aliases") or []) if str(a).strip()]
        conflicts = [n for n in [local_name] + aliases
                     if ctx.command_registry.peek(n) is not None]
        if conflicts:
            log.warning(_i18n_t("proxy_9f1938bb8c", "远程命令与本地命令冲突，已跳过 %s/%s: %s"),
                        self.host_id, remote_name, ", ".join(conflicts))
            return
        subcommands = []
        for item in spec.get("subcommands") or []:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                subcommands.append((str(item[0]), str(item[1])))
        command = Command(
            name=local_name,
            description=str(spec.get("description") or ""),
            handler=lambda args, _remote=remote_name: self._call_command(_remote, args),
            aliases=aliases,
            usage=str(spec.get("usage") or ""),
            subcommands=subcommands,
            examples=[str(x) for x in (spec.get("examples") or [])],
            note=str(spec.get("note") or ""),
            permission=str(spec.get("permission") or "admin"),
            pending_notice=(self._notice_caller(remote_name)
                            if spec.get("has_pending_notice") else None),
        )
        ctx.command_registry.register(command)
        self._command_names[local_name] = remote_name

    def _call_command(self, remote_name: str, args: List[str]) -> str:
        if not self.available:
            return _i18n_t("proxy_3e88c9aa2b", "Error: 远程插件宿主 {0} 当前不可用（未连接）", (self.host_id))
        try:
            result = self._host.request("commands/call", {
                "command": remote_name,
                "args": list(args or []),
                "context": build_call_context(),
            }, timeout=self._host.config.call_timeout)
        except RemoteError as exc:
            return _i18n_t("proxy_6e535fc557", "Error: 远程命令 /{0} 执行失败: {1}", (remote_name), (exc.message))
        except Exception as exc:  # pragma: no cover - defensive
            return _i18n_t("proxy_6e535fc557", "Error: 远程命令 /{0} 执行失败: {1}", (remote_name), (exc))
        return self._format_result(result, f"/{remote_name}")

    def _notice_caller(self, remote_name: str):
        def notice(args: List[str]) -> Optional[str]:
            if not self.available:
                return None
            try:
                result = self._host.request("commands/notice", {
                    "command": remote_name,
                    "args": list(args or []),
                    "context": build_call_context(),
                }, timeout=10.0)
            except Exception:
                return None
            text = (result or {}).get("text") if isinstance(result, dict) else None
            return str(text).strip() or None

        return notice

    # ------------------------------------------------------------------ hooks

    def _register_hooks(self, ctx: PluginContext) -> None:
        cfg = getattr(self._host.config, "hooks", None)
        if cfg is None or not cfg.enabled:
            return
        allowed = set(cfg.events)
        executor = getattr(self._host, "hook_executor", None)
        for event in self._info.get("hooks") or []:
            event = str(event or "").strip()
            if not event or event not in allowed:
                continue
            bridge = RemoteHookBridge(self._host, self.remote_name, event, cfg,
                                      executor=executor)
            ctx.hook_manager.on(event, bridge, owner=self)
            self._bridges.append((event, bridge))

    # ----------------------------------------------------------------- output

    def _format_result(self, result: Any, label: str) -> str:
        if not isinstance(result, dict):
            return str(result or "")
        text = str(result.get("text") or "")
        if result.get("truncated"):
            text += _i18n_t("proxy_ab3b93b2a8", "\n[输出过长，已截断]")
        artifacts = result.get("artifacts") or []
        if not artifacts:
            return text
        ctx = self._ctx
        plugin_manager = getattr(ctx, "plugin_manager", None) if ctx else None
        cfg = self._host.config.artifacts
        if not cfg.enabled:
            return text
        try:
            delivery = deliver_artifacts(
                self._host, artifacts, plugin_manager,
                platform=self._platform(),
                max_files=cfg.max_files,
                max_bytes=cfg.max_bytes,
            )
        except Exception as exc:  # pragma: no cover - defensive
            log.warning(_i18n_t("proxy_3c511c7c12", "远程产物投递失败 (%s): %s"), label, exc)
            return text
        text = rewrite_paths(text, delivery["paths"])
        files = delivery["files"]
        if not files:
            return text
        if self._platform() == "web":
            return json.dumps({
                "success": bool(result.get("ok", True)),
                "remote_artifacts": True,
                "host": self.host_id,
                "message": _i18n_t("proxy_9c54aaa752", "远程产物已接收"),
                "result": text,
                "files": [{
                    "name": item["name"],
                    "url": item.get("url", ""),
                    "size": item["size"],
                    "mime": item["mime"],
                    "kind": item["kind"],
                } for item in files],
            }, ensure_ascii=False)
        if self._platform() == "qq":
            if delivery.get("sent"):
                text = f"{text}\n（已发送 {len(files)} 个文件）".strip()
            else:
                listing = "\n".join(f"{item['name']} -> {item['path']}" for item in files)
                text = f"{text}\n{listing}".strip()
        else:
            listing = "\n".join(f"{item['name']} -> {item['path']}" for item in files)
            text = f"{text}\n{listing}".strip()
        return text

    @staticmethod
    def _platform() -> str:
        from src import interaction

        try:
            return interaction.current_platform() or "cli"
        except Exception:
            return "cli"
