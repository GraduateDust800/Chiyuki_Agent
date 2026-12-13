"""OneBot v11 WebSocket transport.

Implements both connection styles used by NapCat / LLOneBot / Lagrange /
go-cqhttp:

* **forward** — this process is the client and dials the bot framework's
  websocket server.
* **reverse** — this process is the server and the bot framework dials in.

The transport is asyncio based and runs on a dedicated background thread so the
rest of Chiyuki (which is synchronous) can call :meth:`OneBotManager.call_action`
without caring about the event loop.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

import asyncio
import json
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Set
from urllib.parse import urlencode, urlparse, urlunparse, parse_qs

from src.logger import get_logger

log = get_logger("qq_adapter")

try:  # websockets >= 14 exposes the new asyncio implementation.
    from websockets.asyncio.client import connect as _new_ws_connect  # noqa: F401
    _WS_NEW_API = True
except Exception:  # pragma: no cover - legacy websockets
    _WS_NEW_API = False


class OneBotError(RuntimeError):
    pass


class OneBotAPIError(OneBotError):
    def __init__(self, action: str, retcode: Any, message: str = ""):
        super().__init__(f"OneBot action {action} failed (retcode={retcode}): {message}")
        self.action = action
        self.retcode = retcode
        self.message = message


class _Connection:
    """A single websocket link with its own echo/future table."""

    def __init__(self, ws: Any):
        self.ws = ws
        self.self_id: Optional[str] = None
        self.pending: Dict[str, asyncio.Future] = {}
        self.closed = False

    def fail_pending(self, exc: Exception) -> None:
        for future in list(self.pending.values()):
            if not future.done():
                future.set_exception(exc)
        self.pending.clear()


def _extract_path_headers(ws: Any) -> tuple[str, Dict[str, str]]:
    """Best-effort extraction of request path/headers across websockets APIs."""
    path = ""
    headers: Dict[str, str] = {}

    request = getattr(ws, "request", None)
    if request is not None:
        path = getattr(request, "path", "") or ""
        raw_headers = getattr(request, "headers", None)
        if raw_headers is not None:
            try:
                headers = {str(k).lower(): str(v) for k, v in raw_headers.items()}
            except Exception:
                headers = {}

    if not path:
        path = getattr(ws, "path", "") or ""

    if not headers:
        raw = getattr(ws, "request_headers", None)
        if raw is not None:
            try:
                headers = {str(k).lower(): str(v) for k, v in raw.items()}
            except Exception:
                headers = {}

    return path, headers


def _normalise_url(url: str, access_token: str) -> str:
    """Inject ``?access_token=`` into a websocket URL when configured."""
    if not access_token:
        return url
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    if "access_token" not in query and "accessToken" not in query:
        query["access_token"] = [access_token]
    new_query = urlencode({k: v[0] for k, v in query.items()})
    return urlunparse(parsed._replace(query=new_query))


class OneBotManager:
    """Owns the websocket lifecycle and exposes a synchronous action API."""

    def __init__(
        self,
        connection: Dict[str, Any],
        on_event: Callable[[Dict[str, Any]], None],
        on_state: Optional[Callable[[bool, str], None]] = None,
    ):
        self._conn_cfg = dict(connection or {})
        self._on_event = on_event
        self._on_state = on_state

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._stopping = False

        self._forward_conn: Optional[_Connection] = None
        self._connections: Set[_Connection] = set()
        self._self_ids: Set[str] = set()
        self._lock = threading.RLock()

        self._server = None
        self._heartbeat_task: Optional[asyncio.Task] = None
        self._listen_ready = threading.Event()

    # ------------------------------------------------------------------ state

    @property
    def loop(self) -> Optional[asyncio.AbstractEventLoop]:
        return self._loop

    @property
    def self_ids(self) -> Set[str]:
        return set(self._self_ids)

    def is_connected(self) -> bool:
        with self._lock:
            if self._forward_conn is not None and not self._forward_conn.closed:
                return True
            return any(not c.closed for c in self._connections)

    # -------------------------------------------------------------- lifecycle

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stopping = False
        self._thread = threading.Thread(target=self._run, name="qq-onebot", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=10):
            raise OneBotError(_i18n_t("qq_adapter_c7d52a8899", "OneBot 事件循环启动超时"))

    def stop(self) -> None:
        self._stopping = True
        loop = self._loop
        if loop is None:
            return
        try:
            asyncio.run_coroutine_threadsafe(self._shutdown(), loop).result(timeout=10)
        except Exception:
            pass

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        mode = str(self._conn_cfg.get("mode", "forward")).lower()
        try:
            if mode == "reverse":
                loop.run_until_complete(self._run_reverse())
            else:
                loop.run_until_complete(self._run_forward())
        except Exception as exc:  # pragma: no cover - transport level
            self._emit_state(False, _i18n_t("qq_adapter_948ef00e36", "传输层退出: {0}", (exc)))
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
            self._loop = None

    async def _shutdown(self) -> None:
        self._stopping = True
        if self._heartbeat_task:
            self._heartbeat_task.cancel()
        if self._forward_conn:
            try:
                await self._forward_conn.ws.close()
            except Exception:
                pass
        for conn in list(self._connections):
            try:
                await conn.ws.close()
            except Exception:
                pass
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass

    # -------------------------------------------------------------- forward

    async def _run_forward(self) -> None:
        self._ready.set()
        url = _normalise_url(str(self._conn_cfg.get("url", "")), self._access_token())
        reconnect_delay = float(self._conn_cfg.get("reconnect_delay", 5.0) or 5.0)
        self._heartbeat_interval = float(self._conn_cfg.get("heartbeat_interval", 0) or 0)

        while not self._stopping:
            try:
                self._emit_state(False, _i18n_t("qq_adapter_80e9c2c673", "正在连接 OneBot 服务端..."))
                async with self._ws_connect(url) as ws:
                    conn = _Connection(ws)
                    with self._lock:
                        self._forward_conn = conn
                    self._emit_state(True, _i18n_t("qq_adapter_f95931bbdd", "OneBot 已连接"))
                    reader = asyncio.ensure_future(self._read_loop(conn))
                    try:
                        await self._bootstrap_self_id(conn)
                        self._start_heartbeat_if_needed()
                        await reader
                    finally:
                        reader.cancel()
            except Exception as exc:
                self._emit_state(False, _i18n_t("qq_adapter_05f6becd07", "连接断开: {0}", (exc)))
            finally:
                with self._lock:
                    if self._forward_conn is not None:
                        self._forward_conn.closed = True
                        self._forward_conn.fail_pending(OneBotError(_i18n_t("qq_adapter_570f6d331c", "连接已断开")))
                    self._forward_conn = None
            if self._stopping:
                break
            await asyncio.sleep(reconnect_delay)

    def _ws_connect(self, url: str):
        if _WS_NEW_API:
            from websockets.asyncio.client import connect as ws_connect
            header_key = "additional_headers"
        else:
            try:
                import websockets
                ws_connect = websockets.connect
            except Exception as exc:  # pragma: no cover
                raise OneBotError(_i18n_t("qq_adapter_52c52cafaf", "缺少 websockets 依赖: {0}", (exc)))
            header_key = "extra_headers"
        kwargs: Dict[str, Any] = {"ping_interval": 20, "ping_timeout": 20, "max_size": None}
        token = self._access_token()
        if token:
            kwargs[header_key] = {"Authorization": f"Bearer {token}"}
        return ws_connect(url, **kwargs)

    # -------------------------------------------------------------- reverse

    async def _run_reverse(self) -> None:
        try:
            from websockets.asyncio.server import serve as ws_serve
        except Exception:
            try:
                import websockets
                ws_serve = websockets.serve
            except Exception as exc:  # pragma: no cover
                raise OneBotError(_i18n_t("qq_adapter_52c52cafaf", "缺少 websockets 依赖: {0}", (exc)))

        host = str(self._conn_cfg.get("listen_host", "0.0.0.0"))
        port = int(self._conn_cfg.get("listen_port", 6700))
        self._heartbeat_interval = 0.0
        expected_path = str(self._conn_cfg.get("listen_path", "/onebot/v11/ws"))

        kwargs: Dict[str, Any] = {"ping_interval": 20, "ping_timeout": 20, "max_size": None}
        try:
            self._server = await ws_serve(self._handle_reverse, host, port, **kwargs)
        except TypeError:
            self._server = await ws_serve(self._handle_reverse, host, port)
        self._ready.set()
        self._listen_ready.set()
        self._emit_state(True, _i18n_t("qq_adapter_a3db7d67a0", "OneBot 反向服务监听 {0}:{1}{2}", (host), (port), (expected_path)))
        async with self._server:
            await self._server.wait_closed()

    async def _handle_reverse(self, ws: Any, *args: Any) -> None:
        path, headers = _extract_path_headers(ws)
        expected_path = str(self._conn_cfg.get("listen_path", "/onebot/v11/ws"))
        token = self._access_token()

        if expected_path and path and expected_path not in path:
            await self._safe_close(ws, 1008, "invalid path")
            return

        if token:
            auth = headers.get("authorization", "")
            query = parse_qs(urlparse(path).query)
            query_token = (query.get("access_token") or query.get("accessToken") or [""])[0]
            if auth not in (f"Bearer {token}", token) and query_token != token:
                await self._safe_close(ws, 1008, "invalid token")
                return

        self_id = headers.get("x-self-id") or headers.get("x-selfid")
        query = parse_qs(urlparse(path).query)
        if not self_id:
            self_id = (query.get("self_id") or [None])[0]

        conn = _Connection(ws)
        conn.self_id = str(self_id) if self_id else None
        if conn.self_id:
            self._self_ids.add(conn.self_id)
        with self._lock:
            self._connections.add(conn)
        self._emit_state(True, _i18n_t("qq_adapter_54cce6a01e", "OneBot 反向连接已建立"))

        reader = asyncio.ensure_future(self._read_loop(conn))
        try:
            await self._bootstrap_self_id(conn)
            await reader
        except Exception:
            pass
        finally:
            reader.cancel()
            conn.closed = True
            conn.fail_pending(OneBotError(_i18n_t("qq_adapter_570f6d331c", "连接已断开")))
            with self._lock:
                self._connections.discard(conn)
            if not self.is_connected():
                self._emit_state(False, _i18n_t("qq_adapter_470990ddaf", "OneBot 连接已断开"))

    @staticmethod
    async def _safe_close(ws: Any, code: int, reason: str) -> None:
        try:
            await ws.close(code=code, reason=reason)
        except Exception:
            pass

    # -------------------------------------------------------------- shared

    async def _read_loop(self, conn: _Connection) -> None:
        async for raw in conn.ws:
            if isinstance(raw, bytes):
                try:
                    raw = raw.decode("utf-8", errors="replace")
                except Exception:
                    continue
            if not isinstance(raw, str):
                continue
            try:
                payload = json.loads(raw)
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            await self._handle_payload(conn, payload)

    async def _handle_payload(self, conn: _Connection, payload: Dict[str, Any]) -> None:
        echo = payload.get("echo")
        if echo is not None:
            future = conn.pending.pop(str(echo), None)
            if future is not None and not future.done():
                future.set_result(payload)
            return

        self_id = payload.get("self_id")
        if self_id is not None:
            conn.self_id = str(self_id)
            self._self_ids.add(str(self_id))

        post_type = payload.get("post_type")
        if post_type in ("meta_event", "message", "message_sent", "notice", "request") or "post_type" in payload:
            try:
                self._on_event(payload)
            except Exception as exc:  # pragma: no cover - user callback
                log.error(_i18n_t("qq_adapter_6ef5eb652a", "事件处理异常: {0}", (exc)))

    async def _bootstrap_self_id(self, conn: _Connection) -> None:
        if conn.self_id:
            return
        try:
            resp = await self._call_action_on(conn, "get_login_info", {})
            data = resp.get("data") or {}
            uid = data.get("user_id")
            if uid is not None:
                conn.self_id = str(uid)
                self._self_ids.add(conn.self_id)
        except Exception:
            pass

    def _start_heartbeat_if_needed(self) -> None:
        interval = getattr(self, "_heartbeat_interval", 0.0) or 0.0
        if interval <= 0 or self._heartbeat_task:
            return
        if self._loop is None:
            return
        self._heartbeat_task = self._loop.create_task(self._heartbeat_loop(interval))

    async def _heartbeat_loop(self, interval: float) -> None:
        while not self._stopping:
            await asyncio.sleep(interval)
            try:
                await self._call_async("get_status", {})
            except Exception:
                pass

    # -------------------------------------------------------------- actions

    def _access_token(self) -> str:
        return str(self._conn_cfg.get("access_token", "") or "")

    def _pick_connection(self) -> "_Connection":
        with self._lock:
            if self._forward_conn is not None and not self._forward_conn.closed:
                return self._forward_conn
            live = [c for c in self._connections if not c.closed]
        if not live:
            raise OneBotError(_i18n_t("qq_adapter_ff5d3f0a3f", "OneBot 尚未连接"))
        return live[-1]

    async def _call_action_on(self, conn: _Connection, action: str,
                              params: Dict[str, Any], timeout: Optional[float] = None) -> Dict[str, Any]:
        if conn.closed:
            raise OneBotError(_i18n_t("qq_adapter_fe0137859a", "连接已关闭"))
        echo = uuid.uuid4().hex
        future: asyncio.Future = self._loop.create_future()
        conn.pending[echo] = future
        payload = {"action": action, "params": params or {}, "echo": echo}
        await conn.ws.send(json.dumps(payload, ensure_ascii=False))
        wait = timeout if timeout is not None else float(self._conn_cfg.get("action_timeout", 20.0) or 20.0)
        try:
            response = await asyncio.wait_for(future, timeout=wait)
        except asyncio.TimeoutError as exc:
            conn.pending.pop(echo, None)
            raise OneBotError(_i18n_t("qq_adapter_aa450a667a", "OneBot action 超时: {0}", (action))) from exc
        finally:
            conn.pending.pop(echo, None)
        status = response.get("status")
        retcode = response.get("retcode", 0)
        if status == "failed" or (isinstance(retcode, int) and retcode not in (0, 1)):
            raise OneBotAPIError(action, retcode, str(response.get("message") or response.get("wording") or ""))
        return response

    async def _call_async(self, action: str, params: Dict[str, Any],
                          timeout: Optional[float] = None) -> Dict[str, Any]:
        conn = self._pick_connection()
        return await self._call_action_on(conn, action, params, timeout=timeout)

    async def call_action_async(self, action: str, params: Optional[Dict[str, Any]] = None,
                                timeout: Optional[float] = None) -> Dict[str, Any]:
        """Invoke a OneBot API action from within the transport event loop."""
        return await self._call_async(action, params or {}, timeout=timeout)

    def call_action(self, action: str, params: Optional[Dict[str, Any]] = None,
                    timeout: Optional[float] = None,
                    wait_extra: float = 5.0) -> Dict[str, Any]:
        """Synchronously invoke a OneBot API action (from a non-loop thread).

        ``wait_extra`` is the slack added on top of ``timeout`` before the
        *calling* thread gives up. The default (5s) suits normal sends; a
        status probe passes a small value so an unresponsive implementation
        cannot block a status command for long.
        """
        loop = self._loop
        if loop is None or not loop.is_running():
            raise OneBotError(_i18n_t("qq_adapter_88c9e0f1ae", "OneBot 事件循环未运行"))
        future = asyncio.run_coroutine_threadsafe(
            self._call_async(action, params or {}, timeout=timeout), loop
        )
        return future.result(timeout=(timeout or 20.0) + float(wait_extra))

    # -------------------------------------------------------------- helpers

    def _emit_state(self, connected: bool, detail: str) -> None:
        if self._on_state:
            try:
                self._on_state(connected, detail)
            except Exception:
                pass
