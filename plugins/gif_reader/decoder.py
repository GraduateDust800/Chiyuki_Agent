"""Split animated images (GIF / APNG / animated WebP) into still frames.

Pillow is already a core dependency, so no extra package is required. Only
animated files are expanded; a static picture returns ``None`` and the caller
keeps the original reference untouched.

The result is a list of JPEG ``data:`` URIs (small, and accepted by every
OpenAI-compatible vision endpoint) plus the metadata the plugin needs to build
its hint ("this is an animation, N frames, sampled frame by frame").
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("gif_reader")

import base64
import hashlib
import io
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import requests

from src.logger import get_logger

try:  # Pillow ships with the core project; degrade gracefully if it is gone.
    from PIL import Image
except Exception:  # pragma: no cover - only on a broken install
    Image = None  # type: ignore[assignment]

log = get_logger("gif_reader")

_FORMAT_KIND = {"GIF": "gif", "PNG": "apng", "WEBP": "webp"}
_FORMAT_LABEL = {"gif": "GIF", "apng": "APNG", "webp": "WebP"}

# Cheap pre-filter: most inbound images are JPEG/BMP etc. and never need their
# bytes decoded just to discover they are not animated.
_ANIMATED_MIMES = {"image/gif", "image/png", "image/webp", "image/apng"}
_ANIMATED_SUFFIXES = {".gif", ".png", ".webp", ".apng"}


def _quick_reject(ref: str) -> bool:
    """True when the reference obviously cannot be an animated image."""
    if ref.startswith("data:"):
        header = ref[5:].split(",", 1)[0]
        mime = header.split(";")[0].strip().lower()
        return bool(mime and mime not in _ANIMATED_MIMES)
    path = urlparse(ref).path if "://" in ref else ref
    suffix = Path(path).suffix.lower()
    return bool(suffix and suffix not in _ANIMATED_SUFFIXES)

# Decoded results are reused when the same animation is expanded twice in one
# turn (e.g. described first, then attached natively).
_CACHE: "OrderedDict[str, Expansion]" = OrderedDict()
_CACHE_LOCK = threading.RLock()

# Raw bytes keyed by a hash of the reference string, so a describe + model pass
# does not download the same file twice. Only the digest is kept as the key:
# a data URI can be megabytes long and must not be retained twice.
_RAW_CACHE: "OrderedDict[str, bytes]" = OrderedDict()
_RAW_CACHE_BYTES = 0
_RAW_CACHE_MAX_BYTES = 64 * 1024 * 1024
_RAW_CACHE_MAX_ITEMS = 16


@dataclass
class Expansion:
    """A successfully split animation."""

    refs: List[str]
    total_frames: int
    sampled_frames: int
    duration_seconds: float
    loop_forever: bool
    kind: str

    @property
    def kind_label(self) -> str:
        return _FORMAT_LABEL.get(self.kind, self.kind.upper())


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _formats(cfg: Dict[str, Any]) -> set:
    raw = cfg.get("animated_formats")
    if not isinstance(raw, (list, tuple, set)):
        raw = ["gif", "apng", "webp"]
    allowed = {str(item).strip().lower() for item in raw if str(item).strip()}
    return allowed or {"gif", "apng", "webp"}


def _read_ref(ref: str, max_bytes: int, timeout: float) -> Optional[bytes]:
    ref = (ref or "").strip()
    if not ref:
        return None
    if ref.startswith("data:"):
        header, _, payload = ref.partition(",")
        if ";base64" not in header.lower():
            return None
        try:
            raw = base64.b64decode(payload, validate=False)
        except Exception:
            return None
        return raw if 0 < len(raw) <= max_bytes else None

    if ref.startswith(("http://", "https://")):
        try:
            with requests.get(ref, timeout=timeout, stream=True) as resp:
                resp.raise_for_status()
                declared = resp.headers.get("Content-Length", "")
                if declared.isdigit() and int(declared) > max_bytes:
                    return None
                buffer = bytearray()
                for chunk in resp.iter_content(64 * 1024):
                    if not chunk:
                        continue
                    buffer.extend(chunk)
                    if len(buffer) > max_bytes:
                        return None
                return bytes(buffer) if buffer else None
        except Exception as exc:
            log.debug(_i18n_t("gif_reader_2cadd73069", "下载动图失败 %s: %s"), ref[:120], exc)
            return None

    if ref.startswith("file://"):
        ref = urlparse(ref).path
    path = Path(ref).expanduser()
    try:
        if not path.is_file() or path.stat().st_size > max_bytes:
            return None
        return path.read_bytes()
    except Exception:
        return None


def _cached_bytes(ref: str, max_bytes: int, timeout: float) -> Optional[bytes]:
    global _RAW_CACHE_BYTES
    key = hashlib.sha1(ref.encode("utf-8", "ignore")).hexdigest()
    with _CACHE_LOCK:
        hit = _RAW_CACHE.get(key)
        if hit is not None:
            _RAW_CACHE.move_to_end(key)
            return hit
    raw = _read_ref(ref, max_bytes, timeout)
    if not raw:
        return None
    with _CACHE_LOCK:
        old = _RAW_CACHE.pop(key, None)
        if old is not None:
            _RAW_CACHE_BYTES -= len(old)
        _RAW_CACHE[key] = raw
        _RAW_CACHE_BYTES += len(raw)
        while _RAW_CACHE and (len(_RAW_CACHE) > _RAW_CACHE_MAX_ITEMS
                              or _RAW_CACHE_BYTES > _RAW_CACHE_MAX_BYTES):
            dropped = _RAW_CACHE.popitem(last=False)[1]
            _RAW_CACHE_BYTES -= len(dropped)
    return raw


def _sample_indices(total: int, limit: int) -> List[int]:
    if total <= 0:
        return []
    if limit <= 0 or limit >= total:
        return list(range(total))
    if limit == 1:
        return [0]
    step = (total - 1) / (limit - 1)
    return sorted({int(round(index * step)) for index in range(limit)})


def _encode_frame(frame, max_dim: int, quality: int) -> str:
    """Composite transparency on white, downscale, and encode as JPEG."""
    rgba = frame.convert("RGBA")
    background = Image.new("RGB", rgba.size, (255, 255, 255))
    background.paste(rgba, mask=rgba.getchannel("A"))
    if max_dim > 0 and max(background.size) > max_dim:
        background.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    background.save(buffer, format="JPEG", quality=max(1, min(95, quality)),
                    optimize=True)
    payload = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{payload}"


def _decode(raw: bytes, max_frames: int, max_dim: int, quality: int,
            allowed: set) -> Optional[Expansion]:
    if Image is None:
        return None
    try:
        image = Image.open(io.BytesIO(raw))
    except Exception:
        return None

    fmt = str(getattr(image, "format", "") or "").upper()
    kind = _FORMAT_KIND.get(fmt)
    if kind is None or kind not in allowed:
        return None
    if not getattr(image, "is_animated", False):
        return None
    total = _as_int(getattr(image, "n_frames", 1), 1)
    if total <= 1:
        return None

    indices = _sample_indices(total, max_frames)
    refs: List[str] = []
    delays: List[float] = []
    for index in indices:
        try:
            image.seek(index)
        except (EOFError, OSError, ValueError):
            continue
        duration = image.info.get("duration")
        if isinstance(duration, (int, float)):
            delays.append(float(duration))
        try:
            refs.append(_encode_frame(image, max_dim, quality))
        except Exception as exc:
            log.debug(_i18n_t("gif_reader_c653b9cddb", "动图第 %s 帧编码失败: %s"), index, exc)
    if not refs:
        return None

    average_ms = (sum(delays) / len(delays)) if delays else 0.0
    loop_value = image.info.get("loop")
    try:
        loop_forever = loop_value is not None and int(loop_value) == 0
    except (TypeError, ValueError):
        loop_forever = False
    return Expansion(
        refs=refs,
        total_frames=total,
        sampled_frames=len(refs),
        duration_seconds=(average_ms * total) / 1000.0,
        loop_forever=loop_forever,
        kind=kind,
    )


def expand(ref: str, cfg: Dict[str, Any], *, max_frames: Optional[int] = None,
           purpose: str = "model") -> Optional[Expansion]:
    """Return the still-frame expansion of ``ref``, or ``None``.

    ``None`` means "leave this reference alone": not an animated image, an
    unsupported format, too large, or the file could not be read.
    """
    if Image is None:
        return None
    ref = (ref or "").strip()
    if not ref:
        return None
    if _quick_reject(ref):
        return None

    limit = _as_int(cfg.get("max_frames"), 6)
    if max_frames is not None:
        limit = _as_int(max_frames, limit)
    max_dim = _as_int(cfg.get("max_dim"), 512)
    quality = _as_int(cfg.get("jpeg_quality"), 80)
    max_bytes = _as_int(cfg.get("max_bytes"), 20 * 1024 * 1024)
    timeout = _as_float(cfg.get("download_timeout"), 20.0)
    allowed = _formats(cfg)
    cache_cfg = cfg.get("cache") or {}
    cache_enabled = bool(cache_cfg.get("enabled", True))
    cache_max = _as_int(cache_cfg.get("max_items"), 32)

    cache_key = (
        f"{hashlib.sha1(ref.encode('utf-8', 'ignore')).hexdigest()}"
        f"::{limit}::{max_dim}::{quality}::{','.join(sorted(allowed))}"
    )
    if cache_enabled:
        with _CACHE_LOCK:
            hit = _CACHE.get(cache_key)
            if hit is not None:
                _CACHE.move_to_end(cache_key)
                return hit

    raw = _cached_bytes(ref, max_bytes, timeout)
    if not raw:
        return None
    try:
        expansion = _decode(raw, limit, max_dim, quality, allowed)
    except Exception as exc:  # pragma: no cover - Pillow should not raise here
        log.debug(_i18n_t("gif_reader_3e830f9843", "拆帧失败 %s: %s"), ref[:120], exc)
        return None
    if expansion is None:
        return None

    if cache_enabled:
        with _CACHE_LOCK:
            _CACHE[cache_key] = expansion
            _CACHE.move_to_end(cache_key)
            while len(_CACHE) > max(1, cache_max):
                _CACHE.popitem(last=False)
    return expansion


def clear_cache() -> None:
    """Drop decoded frames and downloaded bytes (used by tests/reload)."""
    global _RAW_CACHE_BYTES
    with _CACHE_LOCK:
        _CACHE.clear()
        _RAW_CACHE.clear()
        _RAW_CACHE_BYTES = 0
