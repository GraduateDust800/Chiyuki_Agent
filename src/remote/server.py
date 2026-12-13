"""The plugin-host server: loads plugins for another machine and serves RPCs.

A host is a *long-running process that owns real plugin instances*. The main
program connects to it over TCP, lists what it loaded, and calls through. The
host never talks to a messaging frontend itself: ``qq_adapter`` / ``web_ui``
are denied by default, because a second adapter would fight over the same bot
account.

Everything here is written to survive plugin failure: one plugin raising in
``on_load`` is reported in the catalog and the rest still load; one tool
raising only fails that call. The host process itself should never die because
of a plugin.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import hmac
import os
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from .artifacts import collector_context, read_artifact
from .config import PluginHostConfig, SUPPORTED_HOOK_EVENTS
from .protocol import (ERR_INTERNAL, ERR_INVALID_PARAMS, ERR_METHOD_NOT_FOUND,
                       ERR_NOT_FOUND, ERR_UNAUTHORIZED, ERR_UNSUPPORTED,
                       PROTOCOL_VERSION, ProtocolError, RemoteError,
                       failure, json_safe, read_frame, success, write_frame)

from src.commands import CommandRegistry
from src.hooks import HookManager
from src.i18n import get_i18n, set_language
from src.plugin import ContextInjection, PluginManager
from src.tools import ToolRegistry
from src.workspace import bind_workspace

from src.logger import get_logger

log = get_logger("remote.host")

PLUGIN_API_VERSION = 1


def _no_asker(**_kwargs) -> str:
    # The host has no terminal the user is looking at; ``ask_user`` must not
    # block on stdin here. Tools that need interaction belong on the main host.
    return ""


def _normalize_hook_result(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, ContextInjection):
        return {
            "type": "context_injection",
            "tag": value.tag,
            "content": value.content,
            "position": value.position,
        }
    if isinstance(value, bool):
        return {"type": "bool", "value": value}
    if isinstance(value, str):
        return {"type": "str", "value": value}
    if isinstance(value, (list, tuple)):
        return {"type": "list", "items": [_normalize_hook_result(v) for v in value]}
    return {"type": "str", "value": str(value)}


class PluginHostServer:
    def __init__(self, config: PluginHostConfig, base_dir: Optional[str] = None):
        self.config = config
        self.base_dir = os.path.abspath(base_dir or os.getcwd())
        self.command_registry = CommandRegistry()
        # The main process records usage for the call; recording twice would
        # double every remote tool's statistics.
        self.tool_registry = ToolRegistry(record_usage=False)
        self.hook_manager = HookManager()
        self.plugin_manager: Optional[PluginManager] = None
        self.app_config: Any = None
        self.i18n: Any = None
        self._load_errors: List[str] = []
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._clients: List["_Connection"] = []
        self._clients_lock = threading.Lock()
        self._shutdown_lock = threading.Lock()
        self._shutdown_done = False
        self._executor: Optional[ThreadPoolExecutor] = None
        self._slots: Optional[threading.BoundedSemaphore] = None
        self._started_at = time.time()
        self.bound_port: Optional[int] = None

    # ------------------------------------------------------------------ build

    def build(self) -> None:
        cfg = self.config
        if cfg.plugins_dir and not os.path.isabs(cfg.plugins_dir):
            cfg.plugins_dir = os.path.join(self.base_dir, cfg.plugins_dir)
        if cfg.disabled_file and not os.path.isabs(cfg.disabled_file):
            cfg.disabled_file = os.path.join(self.base_dir, cfg.disabled_file)
        set_language(cfg.language)
        self.i18n = get_i18n(cfg.language)
        self.app_config = self._load_app_config()

        self.plugin_manager = PluginManager(
            self.command_registry, self.tool_registry,
            hook_manager=self.hook_manager,
            app_config=self.app_config,
            i18n=self.i18n,
            disabled_plugins=self._read_disabled(),
            disabled_plugins_path=cfg.disabled_file,
        )
        self.plugin_manager.ctx.debug = cfg.debug
        self.plugin_manager.ctx.cli_args = SimpleNamespace(**cfg.args)
        self._load_errors = self.plugin_manager.discover(
            cfg.plugins_dir,
            include=cfg.include,
            exclude=cfg.exclude,
            ignore_errors=True,
            install_requirements=cfg.install_requirements,
        )
        for entry in self._load_errors:
            log.warning(_i18n_t("server_4e47f08577", "插件加载失败: %s"), entry)

        self.hook_manager.emit(
            'app:startup',
            config=self.app_config,
            cmd_registry=self.command_registry,
            tool_registry=self.tool_registry,
            args=self.plugin_manager.ctx.cli_args,
            i18n=self.i18n,
            hook_manager=self.hook_manager,
        )
        loaded = self.plugin_manager.plugins
        log.info(_i18n_t("server_d0fbce6867", "插件宿主 %s 已加载 %d 个插件"), cfg.host_id, len(loaded))

    def _load_app_config(self) -> Any:
        from src.config import AppConfig

        path = self.config.config_file
        if path and not os.path.isabs(path):
            path = os.path.join(self.base_dir, path)
        if path and os.path.isfile(path):
            try:
                return AppConfig.from_file(path)
            except Exception as exc:
                log.warning(_i18n_t("server_20cc1ab2ba", "读取 config_file 失败 (%s)，使用空模型配置: %s"), path, exc)
        return _MinimalConfig(self.config.language)

    def _read_disabled(self) -> set:
        import json

        try:
            data = json.loads(Path(self.config.disabled_file).read_text(encoding="utf-8"))
            names = data.get("disabled_plugins")
            if isinstance(names, list):
                return {str(n).strip() for n in names if str(n).strip()}
        except Exception:
            pass
        return set()

    # --------------------------------------------------------------- catalog

    def catalog(self) -> Dict[str, Any]:
        plugins: List[Dict[str, Any]] = []
        if self.plugin_manager is not None:
            for plugin in self.plugin_manager.plugins:
                plugins.append(self._plugin_entry(plugin))
        return {
            "host": self.config.to_dict(),
            "protocol": PROTOCOL_VERSION,
            "plugin_api": PLUGIN_API_VERSION,
            "uptime": time.time() - self._started_at,
            "plugins": plugins,
            "errors": list(self._load_errors),
        }

    def _plugin_entry(self, plugin: Any) -> Dict[str, Any]:
        tools: List[Dict[str, Any]] = []
        for name in self.tool_registry.names():
            owner = self.tool_registry.owner_of(name)
            if owner is not plugin:
                continue
            tool = self.tool_registry.get(name)
            tools.append({
                "name": name,
                "description": getattr(tool, "description", ""),
                "parameters": getattr(tool, "parameters", {}),
            })
        commands: List[Dict[str, Any]] = []
        seen = set()
        for cmd in self.command_registry.unique_commands():
            if id(cmd) in seen:
                continue
            seen.add(id(cmd))
            if self.command_registry.owner_of(cmd.name) is not plugin:
                continue
            commands.append({
                "name": cmd.name,
                "description": cmd.description,
                "aliases": list(cmd.aliases),
                "usage": cmd.usage,
                "subcommands": [list(pair) for pair in cmd.subcommands],
                "examples": list(cmd.examples),
                "note": cmd.note,
                "permission": cmd.permission,
                "has_pending_notice": cmd.pending_notice is not None,
            })
        return {
            "name": plugin.name,
            "description": getattr(plugin, "description", "") or "",
            "help_icon": getattr(plugin, "help_icon", "🔹"),
            "help_title": getattr(plugin, "help_title", "") or "",
            "tools": tools,
            "commands": commands,
            "hooks": self.hook_manager.events_for_owner(plugin),
        }

    # --------------------------------------------------------------- serving

    def serve_forever(self) -> None:
        cfg = self.config
        self._executor = ThreadPoolExecutor(max_workers=cfg.concurrency,
                                            thread_name_prefix="host-call")
        self._slots = threading.BoundedSemaphore(max(4, cfg.concurrency * 4))
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((cfg.listen_host, cfg.listen_port))
        sock.listen(16)
        self.bound_port = sock.getsockname()[1]
        if cfg.tls_enabled:
            sock = self._wrap_tls(sock)
        self._sock = sock
        log.info(_i18n_t("server_f7e847449f", "插件宿主监听 %s:%s (TLS=%s)"), cfg.listen_host, cfg.listen_port,
                 cfg.tls_enabled)
        try:
            while not self._stop.is_set():
                try:
                    client_sock, address = sock.accept()
                except OSError:
                    break
                connection = _Connection(self, client_sock, address)
                with self._clients_lock:
                    self._clients.append(connection)
                threading.Thread(target=connection.serve,
                                 name=f"host-conn-{address[1]}", daemon=True).start()
        finally:
            try:
                sock.close()
            except OSError:
                pass
        self.shutdown()

    def _wrap_tls(self, sock: socket.socket) -> socket.socket:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.config.cert_file, self.config.key_file)
        return context.wrap_socket(sock, server_side=True)

    def shutdown(self) -> None:
        with self._shutdown_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
        self._stop.set()
        listen_sock, self._sock = self._sock, None
        if listen_sock is not None:
            try:
                listen_sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                listen_sock.close()
            except OSError:
                pass
        with self._clients_lock:
            clients = list(self._clients)
            self._clients.clear()
        for connection in clients:
            connection.close()
        try:
            self.hook_manager.emit('app:shutdown')
        except Exception:
            log.exception(_i18n_t("server_cdd981b0ad", "宿主 app:shutdown 钩子失败"))
        if self.plugin_manager is not None:
            self.plugin_manager.unload_all()
        if self._executor is not None:
            self._executor.shutdown(wait=False)
            self._executor = None
        log.info(_i18n_t("server_ba7c2f40e0", "插件宿主已停止"))

    def submit(self, fn) -> None:
        assert self._executor is not None
        self._executor.submit(fn)

    def acquire_slot(self) -> bool:
        if self._slots is None:
            return True
        return self._slots.acquire(blocking=False)

    def release_slot(self) -> None:
        if self._slots is not None:
            try:
                self._slots.release()
            except ValueError:
                pass

    # ---------------------------------------------------------------- methods

    def handle(self, method: str, params: Dict[str, Any]) -> Any:
        handlers = {
            "ping": self._m_ping,
            "plugins/list": self._m_list,
            "plugins/reload": self._m_reload,
            "tools/call": self._m_tool_call,
            "plugins/method": self._m_plugin_method,
            "commands/call": self._m_command_call,
            "commands/notice": self._m_command_notice,
            "hooks/emit": self._m_hooks_emit,
            "artifacts/get": self._m_artifact_get,
            "shutdown": self._m_shutdown,
        }
        handler = handlers.get(method)
        if handler is None:
            raise RemoteError(ERR_METHOD_NOT_FOUND, _i18n_t("server_7618739dcf", "未知方法: {0}", (method)))
        return handler(params or {})

    def _m_ping(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return {"time": time.time(), "uptime": time.time() - self._started_at}

    def _m_list(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self.catalog()

    def _m_reload(self, params: Dict[str, Any]) -> Dict[str, Any]:
        name = str(params.get("plugin") or "").strip()
        if not name:
            raise RemoteError(ERR_INVALID_PARAMS, _i18n_t("server_aa5124cd0d", "缺少 plugin"))
        if self.plugin_manager is None:
            raise RemoteError(ERR_INTERNAL, _i18n_t("server_a4323b3d55", "插件管理器未初始化"))
        result = self.plugin_manager.reload_plugin(name)
        if not result.get("ok"):
            raise RemoteError(ERR_INTERNAL, str(result.get("error") or _i18n_t("server_8d5cd74545", "重载失败")))
        return result

    def _workspace_for(self, context: Dict[str, Any]) -> str:
        return self.config.map_workspace((context or {}).get("workspace"))

    def _m_tool_call(self, params: Dict[str, Any]) -> Dict[str, Any]:
        name = str(params.get("tool") or "").strip()
        arguments = params.get("arguments") or {}
        if not name:
            raise RemoteError(ERR_INVALID_PARAMS, _i18n_t("server_e282dcd0a7", "缺少 tool"))
        if not isinstance(arguments, dict):
            raise RemoteError(ERR_INVALID_PARAMS, _i18n_t("server_aaed3f1410", "arguments 必须是对象"))
        if self.tool_registry.get(name) is None:
            raise RemoteError(ERR_NOT_FOUND, _i18n_t("server_c277b28252", "工具不存在: {0}", (name)))
        context = params.get("context") or {}
        workspace = self._workspace_for(context)
        started = time.time()
        with bind_workspace(workspace), self._turn(context), \
                collector_context(self.config.artifacts, workspace) as collector:
            output = self.tool_registry.execute(name, dict(arguments))
            collector.scan(output)
            artifacts = collector.public_entries()
        text, truncated = self._limit(str(output))
        return {
            "ok": True,
            "text": text,
            "truncated": truncated,
            "artifacts": artifacts,
            "duration_ms": round((time.time() - started) * 1000, 1),
        }

    def _m_plugin_method(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Call a read-only ``web_*`` method on a remote plugin.

        The WebUI reads snapshots (memory page, todo panel) straight off the
        plugin instance. Remote plugins have no instance on this side, so those
        calls are forwarded here. Only ``web_*`` helpers are exposed: they are
        the frontend-facing, side-effect-free-ish API and nothing else needs to
        cross the wire.
        """
        name = str(params.get("plugin") or "").strip()
        method = str(params.get("method") or "").strip()
        args = params.get("args") or []
        kwargs = params.get("kwargs") or {}
        if not name or not method:
            raise RemoteError(ERR_INVALID_PARAMS, _i18n_t("server_e3e6c17eeb", "缺少 plugin 或 method"))
        if not method.startswith("web_") or not method.replace("_", "").isalnum():
            raise RemoteError(ERR_UNSUPPORTED, _i18n_t("server_ce1ec83426", "不允许调用的方法: {0}", (method)))
        if not isinstance(args, list):
            raise RemoteError(ERR_INVALID_PARAMS, _i18n_t("server_24ed6b1a27", "args 必须是数组"))
        if not isinstance(kwargs, dict):
            raise RemoteError(ERR_INVALID_PARAMS, _i18n_t("server_7ae301a64b", "kwargs 必须是对象"))
        plugin = None
        if self.plugin_manager is not None:
            for item in self.plugin_manager.plugins:
                if getattr(item, "name", "") == name:
                    plugin = item
                    break
        if plugin is None:
            raise RemoteError(ERR_NOT_FOUND, _i18n_t("server_0a21a9dbab", "插件不存在: {0}", (name)))
        fn = getattr(plugin, method, None)
        if not callable(fn):
            raise RemoteError(ERR_METHOD_NOT_FOUND,
                              _i18n_t("server_8bb41e25fb", "插件 {0} 没有方法 {1}", (name), (method)))
        context = params.get("context") or {}
        try:
            with bind_workspace(self._workspace_for(context)), self._turn(context):
                result = fn(*args, **kwargs)
        except Exception as exc:
            log.exception(_i18n_t("server_118ee89d4a", "远程插件方法调用失败: %s.%s"), name, method)
            raise RemoteError(ERR_INTERNAL, _i18n_t("server_1545f5226a", "{0} 调用失败: {1}", (method), (exc)))
        return {"ok": True, "result": json_safe(result)}

    def _m_command_call(self, params: Dict[str, Any]) -> Dict[str, Any]:
        name = str(params.get("command") or "").strip()
        args = params.get("args") or []
        if not name:
            raise RemoteError(ERR_INVALID_PARAMS, _i18n_t("server_7c7d57e184", "缺少 command"))
        if not isinstance(args, list):
            raise RemoteError(ERR_INVALID_PARAMS, _i18n_t("server_24ed6b1a27", "args 必须是数组"))
        cmd = self.command_registry.peek(name)
        if cmd is None:
            raise RemoteError(ERR_NOT_FOUND, _i18n_t("server_debfda9976", "命令不存在: {0}", (name)))
        context = params.get("context") or {}
        workspace = self._workspace_for(context)
        started = time.time()
        try:
            with bind_workspace(workspace), self._turn(context), \
                    collector_context(self.config.artifacts, workspace) as collector:
                output = cmd.handler([str(a) for a in args])
                if output:
                    collector.scan(output)
                artifacts = collector.public_entries()
        except Exception as exc:
            log.exception(_i18n_t("server_3cb22039cd", "远程命令执行失败: %s"), name)
            return {"ok": False, "text": _i18n_t("server_b2527a0e66", "Error: /{0} 执行失败: {1}", (name), (exc)), "artifacts": []}
        text, truncated = self._limit("" if output is None else str(output))
        return {
            "ok": True,
            "text": text,
            "truncated": truncated,
            "artifacts": artifacts,
            "duration_ms": round((time.time() - started) * 1000, 1),
        }

    def _m_command_notice(self, params: Dict[str, Any]) -> Dict[str, Any]:
        name = str(params.get("command") or "").strip()
        args = params.get("args") or []
        cmd = self.command_registry.peek(name)
        if cmd is None or cmd.pending_notice is None:
            return {"text": ""}
        notice = cmd.pending_notice
        if callable(notice):
            try:
                notice = notice([str(a) for a in args])
            except Exception:
                return {"text": ""}
        return {"text": str(notice or "").strip()}

    def _m_hooks_emit(self, params: Dict[str, Any]) -> Dict[str, Any]:
        plugin = str(params.get("plugin") or "").strip()
        event = str(params.get("event") or "").strip()
        if not plugin:
            raise RemoteError(ERR_INVALID_PARAMS, _i18n_t("server_aa5124cd0d", "缺少 plugin"))
        if event not in SUPPORTED_HOOK_EVENTS:
            raise RemoteError(ERR_UNSUPPORTED, _i18n_t("server_616d1999e6", "不支持转发的钩子: {0}", (event)))
        payload = params.get("payload") or {}
        if not isinstance(payload, dict):
            raise RemoteError(ERR_INVALID_PARAMS, _i18n_t("server_54563ecdab", "payload 必须是对象"))
        context = params.get("context") or {}
        workspace = self._workspace_for(context)
        with bind_workspace(workspace), self._turn(context):
            results = self.hook_manager.emit_owned(event, plugin, **payload)
        # A hook returning ``None`` means "nothing to add"; sending a bare
        # ``null`` makes the main process decode it as a list element and
        # breaks consumers that join string lists. Drop them here so the
        # wire format only ever carries real values.
        return {"results": [_normalize_hook_result(r) for r in results
                            if r is not None]}

    def _m_artifact_get(self, params: Dict[str, Any]) -> Dict[str, Any]:
        artifact_id = str(params.get("id") or "").strip()
        if not artifact_id:
            raise RemoteError(ERR_INVALID_PARAMS, _i18n_t("server_b139ef40d8", "缺少 id"))
        try:
            return read_artifact(
                artifact_id,
                int(params.get("offset") or 0),
                int(params.get("max_bytes") or 0),
                ttl=self.config.artifacts.ttl,
            )
        except KeyError as exc:
            raise RemoteError(ERR_NOT_FOUND, str(exc))
        except OSError as exc:
            raise RemoteError(ERR_INTERNAL, _i18n_t("server_2d043cda34", "读取产物失败: {0}", (exc)))

    def _m_shutdown(self, params: Dict[str, Any]) -> Dict[str, Any]:
        if not self.config.allow_remote_shutdown:
            raise RemoteError(ERR_UNAUTHORIZED, _i18n_t("server_10c295bdd6", "远程关闭未启用"))
        threading.Thread(target=self.shutdown, daemon=True).start()
        return {"ok": True}

    def _profile_for(self, context: Dict[str, Any]):
        """Build a profile carrying the caller's effective persona, if any.

        The main process resolves the persona for the current turn (profile
        override or global config) and sends it in ``context["persona"]``.
        Binding it here makes ``src.session_context.get_active_profile()`` work
        inside remote plugins exactly as it does locally -- in particular the
        long-term memory plugin keys its stores by ``persona.character_id``
        instead of falling back to this host's single global character.
        """
        context = context or {}
        raw = context.get("persona")
        persona: Dict[str, str] = {}
        if isinstance(raw, dict):
            character_id = str(raw.get("character_id") or "").strip()
            system_prompt = str(raw.get("system_prompt") or "")
            if character_id or system_prompt:
                persona = {
                    "character_id": character_id,
                    "system_prompt": system_prompt,
                }
        if not persona:
            return None
        from src.profiles import Profile

        pid = str(context.get("profile") or "").strip() or "remote"
        return Profile(id=pid, name=pid, persona=persona)

    def _turn(self, context: Dict[str, Any]):
        from contextlib import ExitStack

        from src import interaction
        from src.session_context import bind_profile

        platform = str((context or {}).get("platform") or "remote")
        stack = ExitStack()
        profile = self._profile_for(context)
        if profile is not None:
            stack.enter_context(bind_profile(profile))
        stack.enter_context(
            interaction.turn_context(platform=platform, asker=_no_asker))
        return stack

    def _limit(self, text: str) -> tuple:
        limit = max(1024, int(self.config.max_result_bytes))
        if len(text) <= limit:
            return text, False
        return text[:limit], True


class _MinimalConfig:
    """Stand-in ``AppConfig`` for hosts without a readable ``config.json``.

    Plugins read ``ctx.app_config`` for model credentials (vision, summary).
    A host that only runs a heavy local plugin may not have any; it still needs
    an object with the same attribute shape instead of ``None`` so plugin
    constructors don't trip.
    """

    def __init__(self, language: str = "zh-CN"):
        self.language = language
        self.main_model = None
        self.summary_model = None
        self.vision_model = None
        self.thinking_summarize = False
        self.command_permissions = None


class _Connection:
    def __init__(self, server: PluginHostServer, sock: socket.socket,
                 address: Any):
        self.server = server
        self.sock = sock
        self.address = address
        self._write_lock = threading.Lock()
        self._closed = threading.Event()
        self._client: Dict[str, Any] = {}

    # ------------------------------------------------------------------ auth

    def serve(self) -> None:
        try:
            self.sock.settimeout(15.0)
            reader = self.sock.makefile("rb")
            try:
                frame = read_frame(reader)
            except (ProtocolError, OSError) as exc:
                log.warning(_i18n_t("server_31c66c4237", "握手读取失败 (%s): %s"), self.address, exc)
                return
            if not frame or not self._handshake(frame):
                return
            self.sock.settimeout(None)
            while not self._closed.is_set() and not self.server._stop.is_set():
                try:
                    frame = read_frame(reader)
                except ProtocolError as exc:
                    log.warning(_i18n_t("server_aecf23fe3c", "帧错误 (%s): %s"), self.address, exc)
                    break
                except (OSError, ValueError):
                    break
                if frame is None:
                    break
                self._on_frame(frame)
        except Exception as exc:  # pragma: no cover - defensive
            log.exception(_i18n_t("server_5d2fc9658f", "连接处理异常 (%s): %s"), self.address, exc)
        finally:
            self.close()

    def _handshake(self, frame: Dict[str, Any]) -> bool:
        if frame.get("method") != "hello":
            self._error(frame.get("id"), ERR_UNAUTHORIZED, _i18n_t("server_927768789b", "首个请求必须是 hello"))
            return False
        params = frame.get("params") or {}
        expected = self.server.config.token
        provided = str(params.get("token") or "")
        if not hmac.compare_digest(provided.encode("utf-8"),
                                   expected.encode("utf-8")):
            time.sleep(0.2)
            log.warning(_i18n_t("server_3245d05c6e", "拒绝未授权连接: %s"), self.address)
            self._error(frame.get("id"), ERR_UNAUTHORIZED, _i18n_t("server_3faa7cc112", "token 不匹配"))
            return False
        protocol = params.get("protocol")
        if protocol != PROTOCOL_VERSION:
            self._error(frame.get("id"), ERR_UNSUPPORTED,
                        _i18n_t("server_3e7c3648a0", "协议版本不匹配: 客户端 {0}, 宿主 {1}", (protocol), (PROTOCOL_VERSION)))
            return False
        self._client = {
            "name": str(params.get("client") or ""),
            "protocol": protocol,
            "since": time.time(),
            "peer": f"{self.address[0]}:{self.address[1]}",
        }
        log.info(_i18n_t("server_71fd8fa5a4", "客户端已连接: %s (%s)"), self._client["peer"], self._client["name"])
        result = {
            "protocol": PROTOCOL_VERSION,
            "plugin_api": PLUGIN_API_VERSION,
            "host_id": self.server.config.host_id,
            "version": "1",
            "info": self.server.config.to_dict(),
        }
        self._reply(frame.get("id"), result)
        return True

    # --------------------------------------------------------------- framing

    def _on_frame(self, frame: Dict[str, Any]) -> None:
        request_id = frame.get("id")
        method = str(frame.get("method") or "")
        params = frame.get("params") or {}
        if request_id is None:
            # No notifications are defined; ignore rather than error out.
            return
        if not self.server.acquire_slot():
            self._error(request_id, ERR_INTERNAL, _i18n_t("server_7e5a7c6638", "宿主繁忙，请稍后重试"))
            return

        def run() -> None:
            try:
                result = self.server.handle(method, params if isinstance(params, dict) else {})
                self._reply(request_id, result)
            except RemoteError as exc:
                self._error(request_id, exc.code, exc.message, exc.data)
            except Exception as exc:
                log.exception(_i18n_t("server_dbe6e12397", "处理请求失败: %s"), method)
                self._error(request_id, ERR_INTERNAL, str(exc))
            finally:
                self.server.release_slot()

        try:
            self.server.submit(run)
        except RuntimeError:
            self.server.release_slot()
            self._error(request_id, ERR_INTERNAL, _i18n_t("server_1072c7156f", "宿主正在停止"))

    def _reply(self, request_id: Any, result: Any) -> None:
        self._send(success(request_id, result))

    def _error(self, request_id: Any, code: int, message: str,
               data: Any = None) -> None:
        self._send(failure(request_id, code, message, data))

    def _send(self, message: Dict[str, Any]) -> None:
        if self._closed.is_set():
            return
        try:
            write_frame(self.sock, message, self._write_lock)
        except OSError:
            self.close()

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self.sock.close()
        except OSError:
            pass
        with self.server._clients_lock:
            try:
                self.server._clients.remove(self)
            except ValueError:
                pass
