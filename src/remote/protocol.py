"""Wire protocol shared by the plugin host and the main process.

Transport is plain TCP carrying newline-delimited JSON (NDJSON): one UTF-8
JSON object per line, every line terminated by ``\\n``. Requests follow the
JSON-RPC 2.0 shape (``jsonrpc`` / ``id`` / ``method`` / ``params``) so the
format is familiar, but only the small subset this project needs is
implemented -- there is no batch support and no server-initiated requests.

Why a custom protocol instead of MCP: MCP only models tools. A remote plugin
also publishes slash commands (with usage metadata, aliases and a dynamically
computed ``pending_notice``), hooks with typed payloads/return values, and
media artifacts. Encoding those on top of MCP would mean inventing a private
extension anyway, so the protocol stays small and explicit here.

Framing rules:

* a frame is a single line of JSON, at most ``max_bytes`` long;
* an oversized line is a protocol error and the connection is dropped
  (there is no partial deserialization to recover from);
* unknown JSON-RPC fields are ignored, which keeps the versioning story
  simple: additive changes do not require bumping :data:`PROTOCOL_VERSION`.

Security: the transport itself is not authenticated. Callers must send a
shared token in ``hello`` and the server compares it in constant time; for
links that leave the machine, wrap the socket in TLS or run it over a
WireGuard/SSH tunnel (see ``docs/plugin-host.md``).
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import json
import re
import threading
from typing import Any, BinaryIO, Dict, Optional

PROTOCOL_VERSION = 1
DEFAULT_PORT = 8710

#: A frame is capped so a hostile/buggy peer cannot exhaust memory by sending
#: one never-ending line.
MAX_FRAME_BYTES = 32 * 1024 * 1024

# JSON-RPC standard codes plus our own application codes.
ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603
ERR_UNAUTHORIZED = -32001
ERR_UNSUPPORTED = -32002
ERR_TIMEOUT = -32003
ERR_TOO_LARGE = -32004
ERR_NOT_FOUND = -32005

_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")


class ProtocolError(Exception):
    """Malformed frame / failed handshake."""


class FrameTooLarge(ProtocolError):
    """A peer sent a line larger than :data:`MAX_FRAME_BYTES`."""


class RemoteError(Exception):
    """A JSON-RPC error returned by the peer."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class NotConnected(RemoteError):
    """The host is not (or no longer) reachable."""

    def __init__(self, message: str = _i18n_t("protocol_0244603315", "远程插件宿主未连接")):
        super().__init__(ERR_UNAUTHORIZED, message)


class RemoteTimeout(RemoteError):
    """The peer did not answer within the allotted time."""

    def __init__(self, message: str = _i18n_t("protocol_6a94330bd4", "远程调用超时")):
        super().__init__(ERR_TIMEOUT, message)


def sanitize_name(name: Any, fallback: str = "plugin") -> str:
    """Turn an arbitrary remote name into a valid tool/plugin identifier.

    OpenAI function names allow ``[A-Za-z0-9_-]``; plugin names double as
    profile keys, so they follow the same rule. Anything else is replaced with
    ``_`` and a leading digit is prefixed (some clients reject those).
    """
    cleaned = _NAME_RE.sub("_", str(name or "")).strip("_")
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit():
        cleaned = f"p_{cleaned}"
    return cleaned


def encode_frame(message: Dict[str, Any]) -> bytes:
    """Serialize one frame (including its newline terminator)."""
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def write_frame(stream: Any, message: Dict[str, Any],
                lock: Optional[threading.Lock] = None) -> None:
    """Write one frame to a socket-like object.

    ``lock`` serialises writes when several threads share a connection (a
    tool call answering while a hook fires). ``stream`` may be a socket or a
    buffered file object; both expose ``sendall`` / ``write``.
    """
    data = encode_frame(message)
    guard = lock or _NO_LOCK
    with guard:
        sendall = getattr(stream, "sendall", None)
        if callable(sendall):
            sendall(data)
        else:
            stream.write(data)
            flush = getattr(stream, "flush", None)
            if callable(flush):
                flush()


def read_frame(stream: BinaryIO, max_bytes: int = MAX_FRAME_BYTES) -> Optional[Dict[str, Any]]:
    """Read one frame; ``None`` on clean EOF.

    Raises :class:`FrameTooLarge` for oversized lines and :class:`ProtocolError`
    for invalid JSON or a non-object payload.
    """
    line = stream.readline(max_bytes + 1)
    if not line:
        return None
    if len(line) > max_bytes:
        raise FrameTooLarge(_i18n_t("protocol_945d15a289", "帧超过上限 {0} 字节", (max_bytes)))
    try:
        payload = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(_i18n_t("protocol_f55ed06375", "无法解析帧: {0}", (exc))) from exc
    if not isinstance(payload, dict):
        raise ProtocolError(_i18n_t("protocol_b10909d5c4", "帧必须是 JSON 对象"))
    return payload


def success(request_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def failure(request_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    error: Dict[str, Any] = {"code": int(code), "message": str(message)}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def json_safe(value: Any, _depth: int = 0) -> Any:
    """Best-effort conversion of plugin values into JSON-serialisable data.

    Dataclasses are converted field by field (they are how the codebase models
    inbound messages, reply decisions and context injections), sets/tuples
    become lists, and anything unknown degrades to ``str()`` rather than
    failing the whole RPC. Depth is capped so a self-referential object cannot
    recurse forever.
    """
    if _depth > 8:
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): json_safe(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_safe(item, _depth + 1) for item in value]
    as_dict = getattr(value, "to_dict", None)
    if callable(as_dict):
        try:
            return json_safe(as_dict(), _depth + 1)
        except Exception:
            pass
    try:
        import dataclasses

        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return {f.name: json_safe(getattr(value, f.name), _depth + 1)
                    for f in dataclasses.fields(value)}
    except Exception:
        pass
    return str(value)


class _NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


_NO_LOCK = _NoLock()
