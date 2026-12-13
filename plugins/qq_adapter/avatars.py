"""QQ avatar fetching and on-disk cache for the control panel.

The panel proxies QQ avatars through the backend so the browser never has to
talk to the qlogo CDN directly (no CORS / hotlink surprises) and every avatar
is downloaded at most once. ``panel.avatar_url_template`` can point at a custom
avatar source for OneBot implementations that expose their own endpoints.

Only numeric ids are ever accepted, and the default templates are hard-wired to
the qlogo CDN, so the endpoint cannot be abused as an open proxy.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any, Optional, Tuple

try:  # requests ships with the project, but stay import-safe for the panel.
    import requests
except Exception:  # pragma: no cover - optional at import time
    requests = None

from src.attachments import ext_from_bytes

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
AVATARS_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "qq_adapter" / "avatars"

_ID_RE = re.compile(r"^\d{1,20}$")
_ALLOWED_SIZES = (40, 100, 140, 640)
_DEFAULT_SIZE = 100

USER_TEMPLATE = "https://q1.qlogo.cn/g?b=qq&nk={id}&s={size}"
GROUP_TEMPLATE = "https://p.qlogo.cn/gh/{id}/{id}/{size}"

_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}
_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

_lock = threading.Lock()


def normalise_kind(kind: Any) -> str:
    return "group" if str(kind).lower() == "group" else "user"


def normalise_size(size: Any) -> int:
    try:
        value = int(size)
    except (TypeError, ValueError):
        return _DEFAULT_SIZE
    return value if value in _ALLOWED_SIZES else _DEFAULT_SIZE


def is_valid_id(value: Any) -> bool:
    return bool(_ID_RE.match(str(value or "").strip()))


def build_url(kind: str, target_id: str, size: int, template: str = "") -> str:
    """Build the upstream avatar URL, honouring a custom template when set."""
    tmpl = (template or "").strip()
    if not tmpl:
        tmpl = GROUP_TEMPLATE if normalise_kind(kind) == "group" else USER_TEMPLATE
    try:
        return tmpl.format(kind=normalise_kind(kind), id=target_id, size=size)
    except (KeyError, IndexError, ValueError):
        return ""


def _cache_path(kind: str, target_id: str, size: int) -> Path:
    return AVATARS_DIR / f"{normalise_kind(kind)}_{target_id}_{size}.bin"


def _read_cache(path: Path) -> Optional[Tuple[bytes, str]]:
    try:
        raw = path.read_bytes()
    except Exception:
        return None
    if not raw:
        return None
    ext = ext_from_bytes(raw)
    return raw, _MIME_BY_EXT.get(ext, "image/png")


def _write_cache(path: Path, raw: bytes) -> None:
    with _lock:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(raw)
            tmp.replace(path)
        except Exception:
            pass


def _looks_like_image(raw: bytes) -> bool:
    if raw.startswith(b"\x89PNG\r\n\x1a\n") or raw.startswith(b"\xff\xd8\xff"):
        return True
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return True
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return True
    return raw.startswith(b"BM")


def _download(url: str, timeout: float) -> Optional[bytes]:
    if requests is None:
        return None
    try:
        resp = requests.get(
            url,
            timeout=timeout,
            headers={"User-Agent": _UA, "Referer": "https://qzone.qq.com/"},
        )
    except Exception:
        return None
    if resp.status_code != 200:
        return None
    raw = resp.content or b""
    if len(raw) < 24 or not _looks_like_image(raw):
        return None
    return raw


def get_avatar(
    kind: str,
    target_id: str,
    size: Any = None,
    template: str = "",
    refresh: bool = False,
    timeout: float = 8.0,
) -> Optional[Tuple[bytes, str]]:
    """Return ``(bytes, content_type)`` for an avatar, or ``None`` on failure.

    Cached copies are returned first; a download only happens on a cache miss
    (or when ``refresh`` is set). A failed download still falls back to any
    stale cache entry so a transient outage does not blank the UI.
    """
    kind = normalise_kind(kind)
    target_id = str(target_id or "").strip()
    if not is_valid_id(target_id):
        return None
    size = normalise_size(size)
    path = _cache_path(kind, target_id, size)

    if not refresh:
        cached = _read_cache(path)
        if cached is not None:
            return cached

    url = build_url(kind, target_id, size, template)
    if not url:
        return _read_cache(path)

    raw = _download(url, timeout)
    if raw is None:
        return _read_cache(path)

    _write_cache(path, raw)
    ext = ext_from_bytes(raw)
    return raw, _MIME_BY_EXT.get(ext, "image/png")
