"""TCP client for a plugin host, with multiplexed requests and auto-reconnect.

One :class:`HostClient` owns one connection to one host. A dedicated worker
thread connects, handshakes and then reads frames; callers issue requests from
any thread with :meth:`HostClient.request`, which blocks on the matching
``id``. This is what lets a long tool call run while hooks or other sessions
still get their RPCs answered on the same socket.

Reconnection is exponential with jitter (``retry_interval`` →
``retry_max_interval``). Requests made while disconnected fail immediately
with :class:`NotConnected` instead of blocking a chat turn; callers are
expected to degrade gracefully.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import random
import socket
import ssl
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .config import RemoteHostConfig
from .protocol import (PROTOCOL_VERSION, NotConnected, ProtocolError, RemoteError,
                       RemoteTimeout, read_frame, write_frame)

from src.logger import get_logger

log = get_logger("remote.client")

#: How often an idle connection is probed. Also bounds how long a silently
#: dead link (host powered off mid-session) keeps looking healthy.
HEARTBEAT_INTERVAL = 15.0
HEARTBEAT_TIMEOUT = 8.0


@dataclass
class _Pending:
    event: threading.Event = field(default_factory=threading.Event)
    result: Any = None
    error: Optional[RemoteError] = None


class HostClient:
    def __init__(self, cfg: RemoteHostConfig,
                 on_state: Optional[Callable[[str], None]] = None):
        self._cfg = cfg
        self._on_state = on_state
        self._write_lock = threading.Lock()
        self._lock = threading.Lock()
        self._pending: Dict[str, _Pending] = {}
        self._sock: Optional[socket.socket] = None
        self._reader: Any = None
        self._connected = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._heartbeat: Optional[threading.Thread] = None
        self._heartbeat_stop: Optional[threading.Event] = None
        self._state = "idle"
        self._state_detail = ""
        self._welcome: Dict[str, Any] = {}
        self._latency_ms: Optional[float] = None
        self._connected_at: Optional[float] = None
        self._last_error = ""
        self._attempts = 0

    # ------------------------------------------------------------- lifecycle

    @property
    def config(self) -> RemoteHostConfig:
        return self._cfg

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"remote-{self._cfg.id}",
                                        daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._close_socket(_i18n_t("client_0f15dd1350", "客户端已停止"))
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None
        self._set_state("stopped", _i18n_t("client_75dddf524e", "已停止"))

    def _run(self) -> None:
        delay = self._cfg.retry_interval
        while not self._stop.is_set():
            self._attempts += 1
            self._set_state("connecting", _i18n_t("client_38ae505785", "正在连接 {0}:{1}", (self._cfg.host), (self._cfg.port)))
            try:
                self._connect()
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                log.warning(_i18n_t("client_f6fdf520d8", "远程插件宿主 %s 连接失败: %s"), self._cfg.label, exc)
                self._teardown()
                if self._stop.wait(self._jitter(delay)):
                    break
                delay = min(delay * 1.8, self._cfg.retry_max_interval)
                continue

            self._attempts = 0
            delay = self._cfg.retry_interval
            self._set_state("ready", _i18n_t("client_735279e092", "已连接 {0}:{1}", (self._cfg.host), (self._cfg.port)))
            log.info(_i18n_t("client_04c7f4dad2", "远程插件宿主已连接: %s (%s:%s)"), self._cfg.label,
                     self._cfg.host, self._cfg.port)
            self._start_heartbeat()
            try:
                self._read_loop()
            except Exception as exc:  # pragma: no cover - defensive
                self._last_error = f"{type(exc).__name__}: {exc}"
                log.debug(_i18n_t("client_f860d07c19", "远程插件宿主读取中断 %s: %s"), self._cfg.label, exc)
            finally:
                self._stop_heartbeat()
                self._teardown()
            if self._stop.is_set():
                break
            self._set_state("disconnected", _i18n_t("client_9756815ffa", "连接已断开，正在重试"))
            log.warning(_i18n_t("client_27966fe7bd", "远程插件宿主连接断开: %s"), self._cfg.label)
            if self._stop.wait(self._jitter(delay)):
                break
            delay = min(delay * 1.8, self._cfg.retry_max_interval)

    def _jitter(self, delay: float) -> float:
        # ±25% so several hosts reconnecting after a network blip don't sync up.
        return max(0.1, delay * random.uniform(0.75, 1.25))

    def _connect(self) -> None:
        sock = socket.create_connection((self._cfg.host, self._cfg.port),
                                        timeout=self._cfg.connect_timeout)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        if self._cfg.tls.enabled:
            sock = self._wrap_tls(sock)
            sock.settimeout(self._cfg.connect_timeout)
        reader = sock.makefile("rb")
        self._sock, self._reader = sock, reader

        write_frame(sock, {
            "jsonrpc": "2.0",
            "id": "hello",
            "method": "hello",
            "params": {
                "token": self._cfg.token,
                "protocol": PROTOCOL_VERSION,
                "client": "chiyuki-agent",
                "host_hint": self._cfg.id,
            },
        })
        frame = read_frame(reader)
        if frame is None:
            raise ProtocolError(_i18n_t("client_eef006fc50", "宿主在握手前关闭了连接"))
        if frame.get("error"):
            error = frame["error"] or {}
            raise ProtocolError(_i18n_t("client_0635c3f2bf", "握手被拒绝: {0}", (error.get('message') or error)))
        result = frame.get("result") or {}
        remote_protocol = result.get("protocol")
        if remote_protocol != PROTOCOL_VERSION:
            raise ProtocolError(
                _i18n_t("client_b2708a0a0e", "协议版本不匹配: 本地 {0}, 远端 {1}", (PROTOCOL_VERSION), (remote_protocol)))
        self._welcome = dict(result)
        sock.settimeout(None)
        self._connected.set()
        self._connected_at = time.time()

    def _wrap_tls(self, sock: socket.socket) -> socket.socket:
        tls = self._cfg.tls
        if tls.insecure_skip_verify:
            context = ssl._create_unverified_context()
        else:
            context = ssl.create_default_context(cafile=tls.ca_file or None)
        hostname = tls.server_hostname or self._cfg.host
        return context.wrap_socket(sock, server_hostname=hostname)

    def _read_loop(self) -> None:
        assert self._reader is not None
        while not self._stop.is_set():
            frame = read_frame(self._reader)
            if frame is None:
                return
            self._dispatch(frame)

    def _dispatch(self, frame: Dict[str, Any]) -> None:
        method = frame.get("method")
        request_id = frame.get("id")
        if method == "ping" and request_id is not None:
            # Host-initiated liveness probe; answer without involving callers.
            try:
                self._send({"jsonrpc": "2.0", "id": request_id, "result": {"time": time.time()}})
            except Exception:
                pass
            return
        if request_id is None:
            return
        key = str(request_id)
        with self._lock:
            pending = self._pending.pop(key, None)
        if pending is None:
            # A late reply to a request we already timed out; harmless.
            return
        error = frame.get("error")
        if error:
            pending.error = RemoteError(
                int(error.get("code") or -32603),
                str(error.get("message") or "remote error"),
                error.get("data"),
            )
        else:
            pending.result = frame.get("result")
        pending.event.set()

    def _teardown(self) -> None:
        was_connected = self._connected.is_set()
        self._connected.clear()
        self._connected_at = None
        # Owned by the connection worker thread: it is the only thread that can
        # be blocked reading. Closing the socket from elsewhere (heartbeat /
        # stop) only shuts it down so this read returns, and the reader object
        # is closed here.
        sock, self._sock = self._sock, None
        reader, self._reader = self._reader, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if reader is not None:
            try:
                reader.close()
            except Exception:
                pass
        with self._lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for item in pending:
            item.error = NotConnected(_i18n_t("client_f4fb412ba9", "远程插件宿主连接已断开"))
            item.event.set()
        if was_connected:
            log.debug(_i18n_t("client_21f50991c2", "远程插件宿主连接已清理: %s"), self._cfg.label)

    def _close_socket(self, reason: str) -> None:
        """Unblock any pending I/O; the worker thread then tears down fully.

        We must not close the buffered reader here: it may be blocked in
        ``readinto`` on the worker thread, and closing it from another thread
        waits for that read to finish (a deadlock). Shutting the socket down
        makes the blocked read return EOF instead.
        """
        self._state_detail = reason
        sock, self._sock = self._sock, None
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    # -------------------------------------------------------------- heartbeat

    def _start_heartbeat(self) -> None:
        self._stop_heartbeat()
        stop_event = threading.Event()
        self._heartbeat_stop = stop_event

        def beat() -> None:
            while not stop_event.wait(HEARTBEAT_INTERVAL):
                started = time.time()
                try:
                    self.request("ping", {}, timeout=HEARTBEAT_TIMEOUT)
                except Exception as exc:
                    log.warning(_i18n_t("client_13c98c7a16", "远程插件宿主心跳失败 %s: %s"), self._cfg.label, exc)
                    self._close_socket(_i18n_t("client_f9c176c889", "心跳失败"))
                    return
                self._latency_ms = round((time.time() - started) * 1000, 1)

        self._heartbeat = threading.Thread(target=beat, name=f"remote-hb-{self._cfg.id}",
                                           daemon=True)
        self._heartbeat.start()

    def _stop_heartbeat(self) -> None:
        stop_event, self._heartbeat_stop = self._heartbeat_stop, None
        if stop_event is not None:
            stop_event.set()
        thread = self._heartbeat
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=HEARTBEAT_TIMEOUT + 1)
        self._heartbeat = None

    # --------------------------------------------------------------- requests

    def _send(self, message: Dict[str, Any]) -> None:
        sock = self._sock
        if sock is None or not self._connected.is_set():
            raise NotConnected(_i18n_t("client_764d29786b", "远程插件宿主 {0} 未连接", (self._cfg.label)))
        try:
            write_frame(sock, message, self._write_lock)
        except OSError as exc:
            self._close_socket(_i18n_t("client_15265c697d", "写入失败: {0}", (exc)))
            raise NotConnected(_i18n_t("client_cbbb68b4a2", "远程插件宿主 {0} 写入失败", (self._cfg.label))) from exc

    def request(self, method: str, params: Optional[Dict[str, Any]] = None,
                timeout: Optional[float] = None) -> Any:
        """Send one RPC and wait for its result (raises on error/timeout)."""
        if not self._connected.is_set():
            raise NotConnected(_i18n_t("client_764d29786b", "远程插件宿主 {0} 未连接", (self._cfg.label)))
        request_id = uuid.uuid4().hex
        pending = _Pending()
        with self._lock:
            self._pending[request_id] = pending
        try:
            self._send({"jsonrpc": "2.0", "id": request_id, "method": method,
                        "params": params or {}})
        except Exception:
            with self._lock:
                self._pending.pop(request_id, None)
            raise
        wait = self._cfg.call_timeout if timeout is None else timeout
        if not pending.event.wait(wait):
            with self._lock:
                self._pending.pop(request_id, None)
            raise RemoteTimeout(
                f"远程调用 {method} 超时（{wait:.0f}s，宿主可能仍在执行）")
        if pending.error is not None:
            raise pending.error
        return pending.result

    # ------------------------------------------------------------------ state

    def _set_state(self, state: str, detail: str = "") -> None:
        changed = state != self._state
        self._state = state
        if detail:
            self._state_detail = detail
        if changed and self._on_state is not None:
            try:
                self._on_state(state)
            except Exception:  # pragma: no cover - callback must not break us
                log.exception(_i18n_t("client_bedf904940", "远程宿主状态回调失败: %s"), self._cfg.label)

    def state(self) -> Dict[str, Any]:
        return {
            "id": self._cfg.id,
            "host": self._cfg.host,
            "port": self._cfg.port,
            "enabled": self._cfg.enabled,
            "state": self._state,
            "detail": self._state_detail,
            "connected": self.connected,
            "latency_ms": self._latency_ms,
            "connected_at": self._connected_at,
            "uptime": (time.time() - self._connected_at) if self._connected_at else None,
            "last_error": self._last_error,
            "attempts": self._attempts,
            "host_id": (self._welcome or {}).get("host_id"),
            "host_info": dict(self._welcome) if self._welcome else {},
            "namespace": self._cfg.effective_namespace,
        }
