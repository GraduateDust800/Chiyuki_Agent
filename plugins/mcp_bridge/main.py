from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("mcp_bridge")

import json
import os
import subprocess
import threading
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

from src.plugin import Plugin, PluginContext
from src.tools import ToolDef

from src.logger import get_logger

log = get_logger("mcp_bridge")

# ── helpers ─────────────────────────────────────────────────────────────

SUPPORTED_PROTOCOL_VERSIONS = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]


def _jsonrpc_request(method: str, params: Any = None) -> str:
    req = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": method}
    if params is not None:
        req["params"] = params
    return json.dumps(req, ensure_ascii=False)


def _parse_sse_line(line: str, event: dict):
    if line.startswith("event: "):
        event["event"] = line[7:].strip()
    elif line.startswith("data: "):
        val = line[6:]
        prev = event.get("data")
        event["data"] = (prev + "\n" + val) if prev else val
    elif line.startswith("id: "):
        event["id"] = line[4:].strip()
    elif line.startswith("retry: "):
        event["retry"] = int(line[7:].strip())
    elif line.startswith(":"):
        pass


def _read_sse(stream) -> Optional[dict]:
    event: Dict[str, Any] = {}
    while True:
        try:
            line = next(stream)
        except StopIteration:
            return event if event else None
        if line in ("\n", "\r\n", ""):
            if event:
                return event
            continue
        _parse_sse_line(line, event)


def _sanitize_name(raw: str) -> str:
    """Ensure name is valid for OpenAI/DeepSeek API: ^[a-zA-Z0-9_-]+$"""
    result = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in raw)
    while "__" in result:
        result = result.replace("__", "_")
    return result.strip("_") or "unknown_tool"


def _normalize_schema(schema: dict) -> dict:
    """Ensure the schema has type=object at top level and a properties dict."""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    normalized = dict(schema)
    if normalized.get("type") != "object":
        normalized["type"] = "object"
    normalized.setdefault("properties", {})
    return normalized


def _format_tool_result(result: dict) -> str:
    content = result.get("content", [])
    is_error = result.get("isError", False)
    parts = []
    for item in content:
        t = item.get("type", "")
        if t == "text":
            parts.append(item.get("text", ""))
        elif t == "image":
            data = item.get("data", "")
            mime = item.get("mimeType", "image/png")
            parts.append(f"![{mime}](data:{mime};base64,{data})")
        elif t == "resource":
            res = item.get("resource", {})
            text = res.get("text", "") or res.get("blob", "")
            uri = res.get("uri", "")
            mime = res.get("mimeType", "")
            header = f"[Resource: {uri}]" if uri else "[Resource]"
            if mime:
                header += f" ({mime})"
            parts.append(f"{header}\n{text}" if text else header)
        else:
            parts.append(json.dumps(item, ensure_ascii=False))
    output = "\n".join(parts)
    if is_error:
        return json.dumps({"error": output}, ensure_ascii=False)
    return output


# ── transports ──────────────────────────────────────────────────────────


class Transport(ABC):

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._session_id: Optional[str] = None

    @abstractmethod
    def connect(self): ...

    @abstractmethod
    def disconnect(self): ...

    @abstractmethod
    def send_request(self, method: str, params: Any = None) -> dict: ...

    def list_tools(self) -> List[Dict[str, Any]]:
        resp = self.send_request("tools/list")
        return resp.get("result", {}).get("tools", [])

    def call_tool(self, name: str, args: Dict[str, Any]) -> str:
        resp = self.send_request("tools/call", {"name": name, "arguments": args})
        result = resp.get("result", {})
        error = resp.get("error")
        if error:
            return json.dumps({"error": error.get("message", str(error))}, ensure_ascii=False)
        return _format_tool_result(result)


class StdioTransport(Transport):

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.command: List[str] = cfg["command"]
        self.env = cfg.get("env", {})
        self._proc: Optional[subprocess.Popen] = None

    def connect(self):
        merged = {**os.environ, **self.env} if self.env else None
        self._proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=merged, text=True,
        )
        threading.Thread(
            target=self._drain_stderr, daemon=True
        ).start()
        self._initialize()

    def _drain_stderr(self):
        if self._proc and self._proc.stderr:
            for _ in iter(self._proc.stderr.readline, ""):
                pass

    def _initialize(self, protocol_version: str = "2025-11-25"):
        req = json.loads(_jsonrpc_request("initialize", {
            "protocolVersion": protocol_version,
            "capabilities": {},
            "clientInfo": {"name": "mcp-bridge", "version": "1.0.0"},
        }))
        self._write_line(json.dumps(req, ensure_ascii=False))
        self._read_response(req["id"])
        self._write_line(json.dumps(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        ))

    def disconnect(self):
        if self._proc:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
            self._proc = None

    def send_request(self, method: str, params: Any = None) -> dict:
        req = json.loads(_jsonrpc_request(method, params))
        self._write_line(json.dumps(req, ensure_ascii=False))
        return self._read_response(req["id"])

    def _write_line(self, text: str):
        if self._proc and self._proc.stdin:
            self._proc.stdin.write(text + "\n")
            self._proc.stdin.flush()

    def _read_response(self, expected_id: str) -> dict:
        if not self._proc or not self._proc.stdout:
            raise ConnectionError("stdio transport not connected")
        while True:
            line = self._proc.stdout.readline()
            if not line:
                raise ConnectionError("MCP server closed connection")
            msg = json.loads(line)
            if "id" not in msg:
                continue
            return msg


class LegacySseTransport(Transport):
    """HTTP+SSE transport from MCP 2024-11-05 (deprecated but common)."""

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.sse_url: str = cfg["url"]
        self._post_url: Optional[str] = None
        self._client: Optional[httpx.Client] = None
        self._sse_stream: Any = None
        self._reader_thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._pending: Dict[str, threading.Event] = {}
        self._responses: Dict[str, dict] = {}

    def connect(self):
        self._client = httpx.Client(timeout=httpx.Timeout(connect=30, read=None, write=30, pool=30))
        self._sse_stream = self._client.stream("GET", self.sse_url)
        self._sse_stream.__enter__()
        self._reader_thread = threading.Thread(target=self._read_sse_loop, daemon=True)
        self._reader_thread.start()

        for _ in range(300):
            if self._post_url:
                break
            threading.Event().wait(0.1)
        if not self._post_url:
            raise ConnectionError("SSE endpoint did not send 'endpoint' event")

    def disconnect(self):
        if self._sse_stream:
            try:
                self._sse_stream.__exit__(None, None, None)
            except Exception:
                pass
        if self._client:
            self._client.close()

    def _read_sse_loop(self):
        try:
            stream = self._sse_stream.iter_lines() if self._sse_stream else []
            for event in iter(lambda: _read_sse(stream), None):
                self._handle_sse_event(event)
        except Exception:
            pass

    def _handle_sse_event(self, event: dict):
        etype = event.get("event", "")
        data_raw = event.get("data", "")
        if etype == "endpoint":
            self._post_url = data_raw.strip()
            return
        try:
            msg = json.loads(data_raw)
        except json.JSONDecodeError:
            return
        rid = msg.get("id")
        if rid:
            with self._lock:
                if rid in self._pending:
                    self._responses[rid] = msg
                    self._pending[rid].set()

    def send_request(self, method: str, params: Any = None) -> dict:
        if not self._client or not self._post_url:
            raise ConnectionError("SSE transport not connected")
        req = json.loads(_jsonrpc_request(method, params))
        rid = req["id"]
        ev = threading.Event()
        with self._lock:
            self._pending[rid] = ev

        try:
            resp = self._client.post(
                self._post_url,
                content=json.dumps(req, ensure_ascii=False),
                headers={"Content-Type": "application/json"},
            )
            resp.raise_for_status()
            if not ev.wait(timeout=self.cfg.get("timeout", 120)):
                raise TimeoutError(f"MCP request {method} timed out")
            with self._lock:
                return self._responses.pop(rid)
        finally:
            with self._lock:
                self._pending.pop(rid, None)
                self._responses.pop(rid, None)


class StreamableHttpTransport(Transport):
    """Streamable HTTP transport (2025-03-26 and later)."""

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.url: str = cfg["url"]
        self.protocol_version: str = cfg.get("protocol_version", "2025-11-25")
        self._client: Optional[httpx.Client] = None

    def connect(self):
        self._client = httpx.Client(timeout=httpx.Timeout(connect=30, read=None, write=30, pool=30))
        self._initialize()

    def disconnect(self):
        if self._client:
            self._client.close()
            self._client = None

    def _initialize(self):
        req = json.loads(_jsonrpc_request("initialize", {
            "protocolVersion": self.protocol_version,
            "capabilities": {},
            "clientInfo": {"name": "mcp-bridge", "version": "1.0.0"},
        }))
        http_resp, body = self._do_http(req)
        sid = http_resp.headers.get("Mcp-Session-Id")
        if sid:
            self._session_id = sid

    def send_request(self, method: str, params: Any = None) -> dict:
        req = json.loads(_jsonrpc_request(method, params))
        http_resp, body = self._do_http(req)
        return body

    def _do_http(self, req: dict) -> tuple[Any, dict]:
        if not self._client:
            raise ConnectionError("Streamable HTTP transport not connected")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.protocol_version,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id

        body = json.dumps(req, ensure_ascii=False)
        http_resp = self._client.post(self.url, content=body, headers=headers)
        http_resp.raise_for_status()

        ct = http_resp.headers.get("content-type", "")
        if "text/event-stream" in ct:
            return http_resp, self._consume_sse_stream(http_resp, req["id"])
        return http_resp, http_resp.json()

    def _consume_sse_stream(self, http_resp, expected_id: str) -> dict:
        for event in iter(lambda: _read_sse(http_resp.iter_lines()), None):
            data_raw = event.get("data", "")
            if not data_raw:
                continue
            try:
                msg = json.loads(data_raw)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == expected_id or (
                "result" in msg or "error" in msg
            ):
                return msg
        raise ConnectionError("SSE stream ended without a response")


# ── transport factory ───────────────────────────────────────────────────

TRANSPORT_MAP: Dict[str, type[Transport]] = {
    "stdio": StdioTransport,
    "sse": LegacySseTransport,
    "streamable-http": StreamableHttpTransport,
}


def _create_transport(cfg: dict) -> Transport:
    ttype = cfg.get("transport", "stdio")
    cls = TRANSPORT_MAP.get(ttype)
    if not cls:
        raise ValueError(f"Unknown transport type: {ttype} (supported: {list(TRANSPORT_MAP)})")
    return cls(cfg)


# ── plugin ──────────────────────────────────────────────────────────────


class McpBridgePlugin(Plugin):
    name = "mcp_bridge"
    description = _i18n_t("mcp_bridge_eef4e493fc", "MCP 桥接插件 - 支持 stdio / SSE / Streamable HTTP 三种传输方式")

    def __init__(self):
        self._servers: List[Transport] = []

    def _load_config(self) -> List[Dict[str, Any]]:
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "config", "mcp_bridge", "config.json",
        )
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return []

    def on_load(self, ctx: PluginContext):
        configs = self._load_config()
        if not configs:
            return

        for cfg in configs:
            name = cfg.get("name", "")
            if not name:
                continue

            try:
                transport = _create_transport(cfg)
                transport.connect()
                tools = transport.list_tools()
            except Exception as e:
                log.error(_i18n_t("mcp_bridge_0c1084e65d", "无法连接 '{0}' ({1}): {2}", (name), (cfg.get('transport','stdio')), (e)))
                continue

            self._servers.append(transport)

            for tool in tools:
                raw_tool_name = tool.get("name", "")
                tool_desc = tool.get("description", "")
                input_schema = _normalize_schema(tool.get("inputSchema", {}))

                safe_name = _sanitize_name(f"{name}_{raw_tool_name}")
                ctx.tool_registry.register(ToolDef(
                    name=safe_name,
                    description=f"[{name}] {tool_desc}" if tool_desc else f"[{name}]",
                    parameters=input_schema,
                    handler=lambda _t=raw_tool_name, _s=transport, **kw: _s.call_tool(_t, kw),
                ))

            log.info(_i18n_t("mcp_bridge_988800609d", "已注册 {0} ({1}) → {2} 个工具", (name), (cfg.get('transport','stdio')), (len(tools))))

    def on_unload(self, ctx: PluginContext):
        for s in self._servers:
            try:
                s.disconnect()
            except Exception:
                pass
        self._servers.clear()
