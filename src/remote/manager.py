"""Main-process orchestration of remote plugin hosts.

:class:`RemotePluginManager` owns one :class:`HostClient` per configured host,
turns each host's plugin catalog into proxy plugins, and keeps all of that in
sync as connections come and go:

* connect → fetch ``plugins/list`` → create + load proxies;
* disconnect → proxies stay registered but report ``available = False``, so
  their tools vanish from the model's tool list and their commands answer
  "temporarily unavailable" instead of erroring;
* reconnect → refresh the catalog and rebuild proxies (names/ids are kept
  stable by deterministic naming).

Registration is deliberately defensive: a host that is unreachable at startup
does not delay or break the main program.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

from .client import HostClient
from .config import RemoteHostConfig, RemotePluginsConfig
from .hooks import make_hook_executor
from .protocol import RemoteError, sanitize_name
from .proxy import RemotePluginProxy

from src.logger import get_logger

log = get_logger("remote.manager")

DISABLED_PATH = Path("data") / "remote_plugins" / "disabled.json"

_MANAGER: Optional["RemotePluginManager"] = None


def init_remote_manager(plugin_manager: Any, config: Any, *,
                        enabled: bool = True) -> Optional["RemotePluginManager"]:
    """Build and start the manager; returns ``None`` when nothing is configured.

    ``config`` is the ``remote_plugins`` block ( :class:`RemotePluginsConfig`
    or a plain dict ). Validation errors are logged, never raised.
    """
    global _MANAGER
    if isinstance(config, dict):
        config = RemotePluginsConfig.from_dict(config)
    if config is None or not isinstance(config, RemotePluginsConfig):
        return None
    for message in getattr(config, "errors", []) or []:
        log.warning(_i18n_t("manager_e85f58ce5a", "remote_plugins 配置问题: %s"), message)
    if not enabled or not config.enabled:
        if config.hosts:
            log.info(_i18n_t("manager_5fc0dcef7a", "远程插件已配置但未启用（remote_plugins.enabled=false）"))
        return None
    hosts = config.active_hosts()
    if not hosts:
        log.warning(_i18n_t("manager_8d1e9fd061", "remote_plugins.enabled=true 但没有可用的主机（检查 enabled/token）"))
        return None
    manager = RemotePluginManager(plugin_manager, config)
    manager.start()
    _MANAGER = manager
    return manager


def get_remote_manager() -> Optional["RemotePluginManager"]:
    return _MANAGER


class RemotePluginManager:
    def __init__(self, plugin_manager: Any, config: RemotePluginsConfig,
                 disabled_path: Optional[Any] = None):
        self._plugin_manager = plugin_manager
        self._config = config
        self._clients: Dict[str, HostClient] = {}
        self._proxies: Dict[str, List[RemotePluginProxy]] = {}
        self._disabled: Dict[str, set] = {}
        self._lock = threading.RLock()
        self._executors: Dict[str, ThreadPoolExecutor] = {}
        self._disabled_path = Path(disabled_path or DISABLED_PATH)
        self._load_disabled()
        for host in config.active_hosts():
            self._executors[host.id] = make_hook_executor(4)

    # -------------------------------------------------------------- lifecycle

    def start(self) -> None:
        for host in self._config.active_hosts():
            client = HostClient(host, on_state=lambda state, h=host.id: self._on_state(h, state))
            client.hook_executor = self._executors.get(host.id)
            self._clients[host.id] = client
            client.start()
            log.info(_i18n_t("manager_a949fe3b78", "远程插件宿主已加入: %s (%s)"), host.label, host.id)

    def stop(self) -> None:
        for client in list(self._clients.values()):
            try:
                client.stop()
            except Exception:
                log.exception(_i18n_t("manager_0eb35bc0d5", "停止远程宿主客户端失败: %s"), client.config.label)
        self._clients.clear()
        with self._lock:
            for name, proxies in list(self._proxies.items()):
                for proxy in proxies:
                    self._unload_proxy(proxy)
            self._proxies.clear()
        for executor in self._executors.values():
            executor.shutdown(wait=False)
        self._executors.clear()

    # ------------------------------------------------------------------ state

    def _on_state(self, host_id: str, state: str) -> None:
        if state == "ready":
            # Registration touches the shared registries; do it off the reader
            # thread so a slow plugin import can't stall the socket.
            threading.Thread(target=self.refresh_host, args=(host_id,),
                             name=f"remote-register-{host_id}", daemon=True).start()

    def refresh_host(self, host_id: str) -> Dict[str, Any]:
        client = self._clients.get(host_id)
        if client is None or not client.connected:
            return {"ok": False, "error": _i18n_t("manager_09d45c0477", "宿主未连接")}
        try:
            catalog = client.request("plugins/list", {}, timeout=30.0)
        except RemoteError as exc:
            log.warning(_i18n_t("manager_bbb43ad4d5", "获取远程插件目录失败 %s: %s"), host_id, exc.message)
            return {"ok": False, "error": exc.message}
        except Exception as exc:  # pragma: no cover - defensive
            log.warning(_i18n_t("manager_bbb43ad4d5", "获取远程插件目录失败 %s: %s"), host_id, exc)
            return {"ok": False, "error": str(exc)}
        plugins = (catalog or {}).get("plugins") or []
        errors = (catalog or {}).get("errors") or []
        for err in errors:
            log.warning(_i18n_t("manager_15748102e3", "宿主 %s 插件加载错误: %s"), host_id, err)
        self._rebuild(host_id, plugins)
        return {"ok": True, "plugins": len(plugins)}

    def _rebuild(self, host_id: str, catalog: List[Dict[str, Any]]) -> None:
        client = self._clients[host_id]
        host_cfg = client.config
        with self._lock:
            for proxy in self._proxies.get(host_id, []):
                self._unload_proxy(proxy)
            built: List[RemotePluginProxy] = []
            disabled = self._disabled.get(host_id, set())
            for info in catalog:
                remote_name = str(info.get("name") or "").strip()
                if not remote_name:
                    continue
                if not host_cfg.allows_plugin(remote_name):
                    log.debug(_i18n_t("manager_7a29af6d6d", "宿主 %s 的插件 %s 被 include/exclude 排除"), host_id, remote_name)
                    continue
                if remote_name in disabled:
                    log.debug(_i18n_t("manager_6f04b3d3c9", "宿主 %s 的插件 %s 已被禁用"), host_id, remote_name)
                    continue
                proxy = RemotePluginProxy(
                    client, info, self._proxy_name(host_cfg, remote_name),
                    tags=host_cfg.tag_descriptions,
                )
                try:
                    self._plugin_manager.load(proxy, origin="remote", remote_host=host_id)
                except Exception:
                    log.exception(_i18n_t("manager_d5dcd85cee", "加载远程插件代理失败: %s/%s"), host_id, remote_name)
                    continue
                built.append(proxy)
            self._proxies[host_id] = built
        log.info(_i18n_t("manager_bd5cee45b2", "宿主 %s 已注册 %d 个远程插件"), host_id, len(built))

    def _proxy_name(self, host_cfg: RemoteHostConfig, remote_name: str) -> str:
        base = sanitize_name(remote_name, fallback="plugin")
        taken = {getattr(p, "name", "") for p in self._plugin_manager.plugins}
        if host_cfg.namespace:
            return sanitize_name(f"{host_cfg.effective_namespace}_{base}", fallback=base)
        if base not in taken:
            return base
        suffix = sanitize_name(host_cfg.id, fallback="host")
        return sanitize_name(f"{base}_{suffix}", fallback=f"{base}_host")

    def _unload_proxy(self, proxy: RemotePluginProxy) -> None:
        try:
            self._plugin_manager.unload_plugin(proxy.name, persist=False)
        except Exception:
            log.exception(_i18n_t("manager_b5e877e30e", "卸载远程插件代理失败: %s"), getattr(proxy, "name", proxy))

    # ------------------------------------------------------ enable / disable

    def _load_disabled(self) -> None:
        try:
            data = json.loads(self._disabled_path.read_text(encoding="utf-8"))
            for host_id, names in (data.get("hosts") or {}).items():
                self._disabled[str(host_id)] = {str(n) for n in names}
        except Exception:
            pass

    def _save_disabled(self) -> None:
        try:
            self._disabled_path.parent.mkdir(parents=True, exist_ok=True)
            self._disabled_path.write_text(json.dumps({
                "hosts": {host: sorted(names) for host, names in self._disabled.items()}
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            log.exception(_i18n_t("manager_4bac8b823c", "保存远程插件禁用列表失败"))

    def set_plugin_enabled(self, host_id: str, plugin_name: str, enabled: bool) -> Dict[str, Any]:
        client = self._clients.get(host_id)
        if client is None:
            return {"ok": False, "error": _i18n_t("manager_7bbe49bd04", "未知的远程宿主: {0}", (host_id))}
        names = self._disabled.setdefault(host_id, set())
        if enabled:
            names.discard(plugin_name)
        else:
            names.add(plugin_name)
        self._save_disabled()
        self.refresh_host(host_id)
        return {"ok": True, "enabled": bool(enabled)}

    def is_remote_plugin(self, name: str) -> bool:
        return any(p.name == name for proxies in self._proxies.values() for p in proxies)

    def remote_host_of(self, name: str) -> Optional[str]:
        for host_id, proxies in self._proxies.items():
            if any(p.name == name for p in proxies):
                return host_id
        return None

    def reload_plugin(self, host_id: str, remote_name: str) -> Dict[str, Any]:
        """Ask the host to reload one of its plugins, then refresh the catalog."""
        client = self._clients.get(host_id)
        if client is None:
            return {"ok": False, "error": _i18n_t("manager_7bbe49bd04", "未知的远程宿主: {0}", (host_id))}
        if not client.connected:
            return {"ok": False, "error": _i18n_t("manager_cc8acad4a1", "宿主 {0} 未连接", (host_id))}
        try:
            result = client.request("plugins/reload", {"plugin": remote_name},
                                    timeout=min(120.0, client.config.call_timeout))
        except RemoteError as exc:
            return {"ok": False, "error": exc.message}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        self.refresh_host(host_id)
        payload = dict(result or {})
        payload.update({"ok": True, "remote": True})
        return payload

    def reconnect(self, host_id: str) -> Dict[str, Any]:
        client = self._clients.get(host_id)
        if client is None:
            return {"ok": False, "error": _i18n_t("manager_7bbe49bd04", "未知的远程宿主: {0}", (host_id))}
        if client.connected:
            threading.Thread(target=self.refresh_host, args=(host_id,), daemon=True).start()
            return {"ok": True, "message": _i18n_t("manager_21121b5c93", "已连接，正在刷新插件目录")}
        try:
            client._close_socket(_i18n_t("manager_477c9cdc0c", "手动重连"))
        except Exception:
            pass
        return {"ok": True, "message": _i18n_t("manager_14bf1294a6", "已触发重连")}

    # ------------------------------------------------------------------- info

    def states(self) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        for host_id, client in self._clients.items():
            state = client.state()
            proxies = self._proxies.get(host_id, [])
            state["plugins"] = [{
                "name": p.name,
                "remote_name": p.remote_name,
                "description": p.description,
                "available": p.available,
                "tools": len(p._tool_names),
                "commands": len(p._command_names),
                "hooks": p.hook_events(),
            } for p in proxies]
            state["plugin_count"] = len(proxies)
            state["tool_count"] = sum(len(p._tool_names) for p in proxies)
            state["command_count"] = sum(len(p._command_names) for p in proxies)
            result.append(state)
        return result

    def summary_line(self) -> str:
        lines = []
        for state in self.states():
            mark = "🟢" if state.get("connected") else "⚪"
            latency = state.get("latency_ms")
            lat = f" {latency:.0f}ms" if latency else ""
            lines.append(
                _i18n_t("manager_ab7329ceca", "{0} {1} ({2}:{3}) {4}{5} · {6} 插件 / {7} 工具", (mark), (state['id']), (state['host']), (state['port']), (state.get('state')), (lat), (state.get('plugin_count', 0)), (state.get('tool_count', 0)))
            )
        return "\n".join(lines) or _i18n_t("manager_0bb693674c", "未配置远程插件宿主")


def make_remote_command(manager: RemotePluginManager, i18n: Any = None):
    """``/remote`` — inspect and nudge remote hosts."""

    def handler(args: List[str]) -> str:
        args = list(args or [])
        if not args:
            lines = [manager.summary_line()]
            for state in manager.states():
                if state.get("last_error"):
                    lines.append(_i18n_t("manager_58b3ddb985", "  ↳ {0} 最近错误: {1}", (state['id']), (state['last_error'])))
                for plugin in state.get("plugins") or []:
                    mark = "✓" if plugin["available"] else "✗"
                    lines.append(
                        _i18n_t("manager_5b5799f013", "  {0} {1} ({2} 工具 / {3} 命令)", (mark), (plugin['name']), (plugin['tools']), (plugin['commands']))
                    )
            return "\n".join(lines)
        action = args[0].lower()
        host_id = args[1] if len(args) > 1 else ""
        if action in {"reconnect", "重连"}:
            if not host_id:
                return _i18n_t("manager_ee62f693ae", "用法: /remote reconnect <host-id>")
            result = manager.reconnect(host_id)
            return result.get("message") or result.get("error") or _i18n_t("manager_33246f6a5e", "完成")
        if action in {"reload", "刷新"}:
            if not host_id:
                return _i18n_t("manager_0183ade934", "用法: /remote reload <host-id>")
            result = manager.refresh_host(host_id)
            if result.get("ok"):
                return _i18n_t("manager_78e510d4e8", "已刷新 {0}: {1} 个插件", (host_id), (result.get('plugins', 0)))
            return _i18n_t("manager_03e45d182f", "刷新失败: {0}", (result.get('error')))
        return _i18n_t("manager_4ea467bc16", "用法: /remote [reconnect|reload] <host-id>")

    return handler
