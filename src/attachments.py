"""Shared attachment / image handling for chat frontends.

Every inbound image — WebUI uploads and images attached to QQ messages — is
persisted under ``data/plugin_data/Web/uploads``. Callers then decide, from the
main model's vision capability, whether to feed the image natively or inject a
transcription produced by the dedicated vision model.

Keeping the storage and reference-normalisation here means the WebUI server and
the QQ adapter behave identically and images are never silently dropped after a
turn.
"""
from __future__ import annotations

import base64
import mimetypes
import os
import re
import uuid
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import unquote, urlparse

import requests

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
UPLOADS_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "Web" / "uploads"

_SAFE = re.compile(r"[^\w.\-\u4e00-\u9fff]+")
_DEFAULT_EXT = ".png"
_EXT_FROM_MIME = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/svg+xml": ".svg",
    "image/avif": ".avif",
    "image/tiff": ".tiff",
}


def ensure_uploads_dir() -> Path:
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    return UPLOADS_DIR


def safe_name(name: str, fallback: str = "image") -> str:
    base = os.path.basename((name or "").split("?")[0].split("#")[0]).strip()
    cleaned = _SAFE.sub("_", unquote(base)).strip("._")
    return cleaned or fallback


def ext_from_bytes(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"BM"):
        return ".bmp"
    return _DEFAULT_EXT


def ext_from_mime(content_type: str, fallback: str = "") -> str:
    mime = (content_type or "").split(";")[0].strip().lower()
    return _EXT_FROM_MIME.get(mime, fallback)


def save_bytes(raw: bytes, name: str = "") -> Path:
    """Persist raw image bytes under the shared uploads dir; return the path."""
    ensure_uploads_dir()
    filename = safe_name(name or "image")
    if not Path(filename).suffix:
        filename += ext_from_bytes(raw)
    suffix = Path(filename).suffix
    target = UPLOADS_DIR / f"{Path(filename).stem}_{uuid.uuid4().hex}{suffix}"
    target.write_bytes(raw)
    return target


def _read_ref(ref: str) -> Optional[Tuple[bytes, str, str]]:
    """Return ``(raw, name, content_type)`` for an image reference, or None."""
    ref = (ref or "").strip()
    if not ref:
        return None
    if ref.startswith("data:"):
        header, _, payload = ref.partition(",")
        try:
            raw = base64.b64decode(payload, validate=False)
        except Exception:
            return None
        ctype = header[5:].split(";")[0].strip()
        return raw, "image", ctype
    if ref.startswith("base64://"):
        # OneBot's inline form for outbound media (``base64://<payload>``).
        # The QQ adapter sends replies to a remote NapCat that way, and those
        # references end up in the transcript: without decoding them here the
        # panel only ever had an opaque string where the picture should be.
        payload = ref[len("base64://"):]
        try:
            raw = base64.b64decode(payload, validate=False)
        except Exception:
            return None
        if not raw:
            return None
        return raw, "image", ""
    if ref.startswith(("http://", "https://")):
        resp = requests.get(ref, timeout=30)
        resp.raise_for_status()
        ctype = resp.headers.get("Content-Type", "")
        # QQ returns HTTP 200 with a JSON error when a signed CDN URL expires.
        # Never cache that body as an image (it previously became a .png that
        # failed only later, inside the vision model).
        if not resp.content or "json" in ctype.lower():
            raise ValueError(f"attachment download returned no usable content: {ref[:120]}")
        name = Path(urlparse(ref).path).name or "image"
        return resp.content, name, ctype
    if ref.startswith("file://"):
        ref = urlparse(ref).path
    path = Path(ref).expanduser()
    if path.is_file():
        mime, _ = mimetypes.guess_type(str(path))
        return path.read_bytes(), path.name, mime or ""
    return None


def save_ref(ref: str, name: str = "") -> Optional[Path]:
    """Persist any image reference (http URL / local path / file URI / data URI).

    Returns the local path inside ``UPLOADS_DIR`` or ``None`` when the reference
    cannot be fetched or read.
    """
    try:
        loaded = _read_ref(ref)
    except Exception:
        return None
    if not loaded:
        return None
    raw, ref_name, ctype = loaded
    final = name or ref_name or "image"
    if not Path(final).suffix:
        final += ext_from_mime(ctype) or ext_from_bytes(raw)
    return save_bytes(raw, final)


def is_image(name: str, content_type: str = "") -> bool:
    if (content_type or "").startswith("image/"):
        return True
    mime, _ = mimetypes.guess_type(name or "")
    return bool(mime and mime.startswith("image/"))


def bytes_to_data_uri(data: bytes, content_type: str = "") -> str:
    mime = (content_type or "").split(";")[0].strip() or "application/octet-stream"
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def path_to_data_uri(path: Path) -> Optional[str]:
    try:
        data = Path(path).read_bytes()
    except Exception:
        return None
    mime, _ = mimetypes.guess_type(str(path))
    return bytes_to_data_uri(data, mime or "image/png")
