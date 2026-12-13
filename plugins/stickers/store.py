"""Persistent sticker (表情包) library + permanent recognition memory.

The library is a JSON index (``index.json``) plus image files under ``files/``.
Every sticker the bot has ever *seen* gets a record keyed by content hash, so it
can be recognised again later (``description`` / ``emotions`` are kept even after
the image file is gone).

Each record carries two independent state flags (mirroring MaiBot's emoji DB):

* ``kept``    — the sticker is part of the sendable library (据为己有).
* ``banned``  — the sticker is blocked and will never be kept again.

Records with ``kept=False`` keep their description forever but no longer occupy
``files/`` (the bytes are dropped after recognition). Deleting the file must not
erase the recognition memory, so :func:`forget` only clears ``kept`` while
:func:`delete` is the hard "purge everything" operation.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("stickers")

import base64
import hashlib
import json
import random
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlsplit

from .config import DATA_DIR, FILES_DIR, INDEX_PATH
from src.logger import get_logger

log = get_logger("stickers")

_lock = threading.RLock()
_SAFE_EXT = re.compile(r"^\.[a-z0-9]{1,6}$")
_DEFAULT_EXT = ".png"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _normalize(item: Dict[str, Any]) -> Dict[str, Any]:
    """Fill in defaults for records written by older versions."""
    item.setdefault("name", "")
    item.setdefault("description", "")
    item.setdefault("emotions", [])
    item.setdefault("animated", False)
    item.setdefault("source", "")
    item.setdefault("created_at", _now())
    item.setdefault("last_seen", item.get("created_at") or _now())
    item.setdefault("times_seen", 1)
    # Records created before the keep/banned split were all sendable.
    item.setdefault("kept", True)
    item.setdefault("banned", False)
    item.setdefault("reviewed", False)
    item.setdefault("review_reason", "")
    item.setdefault("use_count", 0)
    item.setdefault("last_used", "")
    return item


def _index_signature() -> Optional[Tuple[int, int]]:
    """Cheap change detector for ``index.json`` (mtime + size)."""
    try:
        stat = INDEX_PATH.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


# Parsed index cache. The file is a few hundred KB and used to be re-read for
# every lookup — the QQ panel hashes every image in a chat and asks for its
# sticker record, which turned into hundreds of full JSON parses per render.
_index_cache: Dict[str, Any] = {"sig": None, "data": None}


def _load_index() -> Dict[str, Any]:
    sig = _index_signature()
    with _lock:
        if (sig is not None and sig == _index_cache.get("sig")
                and isinstance(_index_cache.get("data"), dict)):
            return _index_cache["data"]
        data: Dict[str, Any] = {"items": []}
        try:
            loaded = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("items"), list):
                loaded["items"] = [_normalize(it) for it in loaded["items"]
                                   if isinstance(it, dict)]
                data = loaded
        except Exception:
            pass
        _index_cache["sig"] = sig
        _index_cache["data"] = data
        return data


def _save_index(data: Dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = INDEX_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(INDEX_PATH)
    # Keep the parsed cache in sync with what we just wrote (same objects), so
    # a burst of reads after a write does not re-parse the whole file again.
    with _lock:
        _index_cache["sig"] = _index_signature()
        _index_cache["data"] = data


def list_all() -> List[Dict[str, Any]]:
    """Every seen sticker (kept + recognition-only)."""
    with _lock:
        return list(_load_index().get("items", []))


def list_kept() -> List[Dict[str, Any]]:
    """Only stickers that are currently part of the sendable library."""
    return [it for it in list_all() if it.get("kept") and not it.get("banned")]


def count() -> int:
    """Total number of remembered stickers (kept + recognition-only)."""
    return len(list_all())


def count_kept() -> int:
    return len(list_kept())


def get(item_id: str) -> Optional[Dict[str, Any]]:
    item_id = str(item_id or "").strip()
    for item in list_all():
        if item.get("id") == item_id:
            return item
    return None


def get_by_hash(content_hash: str) -> Optional[Dict[str, Any]]:
    digest = str(content_hash or "").strip().lower()
    if not digest:
        return None
    for item in list_all():
        item_id = str(item.get("id") or "")
        if item_id == digest or digest.startswith(item_id):
            return item
    return None


def _text(item: Dict[str, Any]) -> str:
    parts = [str(item.get("name") or ""), str(item.get("description") or "")]
    parts.extend(str(e) for e in item.get("emotions") or [])
    return " ".join(parts).lower()


def find(query: str, limit: int = 0, *, kept_only: bool = False) -> List[Dict[str, Any]]:
    items = list_kept() if kept_only else list_all()
    query = str(query or "").strip().lower()
    if query:
        items = [it for it in items if query in _text(it) or query == str(it.get("id"))]
    if limit and limit > 0:
        items = items[:limit]
    return items


def local_path(item: Dict[str, Any]) -> Optional[Path]:
    if not item:
        return None
    filename = str(item.get("file") or "")
    if not filename:
        return None
    path = FILES_DIR / filename
    return path if path.is_file() else None


def mark_used(item_id: str) -> None:
    with _lock:
        index = _load_index()
        for item in index.get("items", []):
            if item.get("id") == item_id:
                item["use_count"] = int(item.get("use_count", 0)) + 1
                item["last_used"] = _now()
                break
        _save_index(index)


def mark_seen(item_id: str) -> None:
    with _lock:
        index = _load_index()
        for item in index.get("items", []):
            if item.get("id") == item_id:
                item["times_seen"] = int(item.get("times_seen", 1)) + 1
                item["last_seen"] = _now()
                break
        _save_index(index)


def update(item_id: str, *, name: Optional[str] = None,
           description: Optional[str] = None,
           emotions: Optional[List[str]] = None,
           reviewed: Optional[bool] = None,
           review_reason: Optional[str] = None) -> bool:
    with _lock:
        index = _load_index()
        changed = False
        for item in index.get("items", []):
            if item.get("id") != item_id:
                continue
            if name is not None:
                item["name"] = str(name)
            if description is not None:
                item["description"] = str(description)
            if emotions is not None:
                item["emotions"] = [str(e) for e in emotions]
            if reviewed is not None:
                item["reviewed"] = bool(reviewed)
            if review_reason is not None:
                item["review_reason"] = str(review_reason)
            changed = True
            break
        if changed:
            _save_index(index)
        return changed


def set_kept(item_id: str, kept: bool) -> bool:
    """Mark a sticker as (not) part of the sendable library, keeping its memory."""
    with _lock:
        index = _load_index()
        for item in index.get("items", []):
            if item.get("id") == item_id:
                item["kept"] = bool(kept)
                if kept:
                    item["banned"] = False
                _save_index(index)
                return True
        return False


def set_banned(item_id: str, banned: bool = True) -> bool:
    """Ban (or unban) a sticker and drop it from the sendable library."""
    with _lock:
        index = _load_index()
        for item in index.get("items", []):
            if item.get("id") != item_id:
                continue
            item["banned"] = bool(banned)
            if banned:
                item["kept"] = False
                _remove_file(item)
            _save_index(index)
            return True
        return False


def forget(item_id: str, *, remove_file: bool = True) -> bool:
    """取消收藏: drop from the library but keep the recognition memory.

    The description/emotions survive (that is the point of "永久认识"), only the
    sendable flag (and optionally the image bytes) are cleared.
    """
    with _lock:
        index = _load_index()
        for item in index.get("items", []):
            if item.get("id") != item_id:
                continue
            item["kept"] = False
            if remove_file:
                _remove_file(item)
            _save_index(index)
            return True
        return False


def delete(item_id: str) -> bool:
    """Hard delete: forget the sticker *and* its recognition memory."""
    with _lock:
        index = _load_index()
        items = index.get("items", [])
        keep, removed = [], None
        for item in items:
            if item.get("id") == item_id:
                removed = item
            else:
                keep.append(item)
        if removed is None:
            return False
        index["items"] = keep
        _save_index(index)
        _remove_file(removed)
        return True


def _remove_file(item: Dict[str, Any]) -> None:
    filename = str(item.get("file") or "")
    if not filename:
        return
    try:
        (FILES_DIR / filename).unlink(missing_ok=True)
        item["file"] = ""
    except Exception:
        pass


INLINE_PINS_PATH = DATA_DIR / "inline_pins.json"
# One pin per rendered sticker bubble; a few thousand is years of chat. Old
# pins are dropped first so the file cannot grow without bound.
INLINE_PIN_LIMIT = 4000
_pins_lock = threading.RLock()


def _load_pins() -> Dict[str, str]:
    try:
        data = json.loads(INLINE_PINS_PATH.read_text(encoding="utf-8"))
        pins = data.get("pins") if isinstance(data, dict) else None
        if isinstance(pins, dict):
            return {str(k): str(v) for k, v in pins.items() if v}
    except Exception:
        pass
    return {}


def _save_pins(pins: Dict[str, str]) -> None:
    if len(pins) > INLINE_PIN_LIMIT:
        for key in list(pins)[: len(pins) - INLINE_PIN_LIMIT]:
            pins.pop(key, None)
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = INLINE_PINS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"pins": pins}, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(INLINE_PINS_PATH)
    except Exception as exc:
        log.debug("failed to save inline sticker pins: %s", exc)


def _pin_id(key: str) -> str:
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]


def pick_inline(query: str = "", key: str = "") -> Optional[Dict[str, Any]]:
    """Resolve an inline ``[Sticker:关键词]`` marker to one stable sticker.

    Chat history only stores the keyword, so the browser used to resolve it on
    every render with ``random.choice`` -- the same bubble showed a different
    image after each reload. ``key`` identifies the bubble (session, reply,
    sticker ordinal, keyword); the first resolution is remembered in
    ``inline_pins.json`` and reused from then on. Without a key this behaves
    like :func:`pick` (random each call), keeping older clients working.
    """
    query = str(query or "").strip()
    key = str(key or "").strip()
    if not key:
        return pick(query=query, allow_random=False)
    pin_id = _pin_id(key)
    with _pins_lock:
        pins = _load_pins()
        item_id = str(pins.get(pin_id) or "")
        if item_id:
            record = get(item_id)
            if (record and record.get("kept") and not record.get("banned")
                    and local_path(record) is not None
                    and (not query or query in _text(record)
                         or query == str(record.get("id")))):
                return record
        items = [it for it in find(query, kept_only=True)
                 if local_path(it) is not None]
        if not items:
            # The keyword no longer matches anything: forget the stale pin so a
            # later re-appearance of that keyword can pin again.
            if pins.pop(pin_id, None) is not None:
                _save_pins(pins)
            return None
        chosen = random.choice(items)
        pins[pin_id] = str(chosen.get("id") or "")
        _save_pins(pins)
        return chosen


def pick(query: str = "", item_id: str = "", *,
         allow_random: bool = True) -> Optional[Dict[str, Any]]:
    """Pick a sendable sticker (kept + not banned + file present).

    ``allow_random=False`` returns ``None`` when the query matches nothing
    instead of falling back to a random kept sticker: an inline
    ``[Sticker:关键词]`` marker must never send an unrelated sticker.
    """
    if item_id:
        record = get(item_id)
        if record and record.get("kept") and not record.get("banned"):
            return record
        return None
    items = find(query, kept_only=True)
    items = [it for it in items if local_path(it) is not None]
    if not items:
        if not allow_random:
            return None
        items = [it for it in list_kept() if local_path(it) is not None]
    return random.choice(items) if items else None


def sha1_id(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:16]


def ensure_file(item: Dict[str, Any], data: bytes) -> bool:
    """Write ``data`` back under ``files/`` when a record lost its image bytes.

    Used before a forgotten sticker is re-kept so it can actually be sent.
    """
    if not item or not data:
        return False
    if local_path(item) is not None:
        return True
    ext = (_ext_from_name(str(item.get("file") or ""))
           or _ext_from_name(str(item.get("name") or ""))
           or _detect_ext(data))
    filename = f"{item['id']}{ext}"
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    (FILES_DIR / filename).write_bytes(data)
    with _lock:
        index = _load_index()
        for it in index.get("items", []):
            if it.get("id") == item.get("id"):
                it["file"] = filename
                index["updated_at"] = _now()
                _save_index(index)
                break
    item["file"] = filename
    return True


# ------------------------------------------------------------------ ingestion

def _ext_from_name(name: str) -> str:
    suffix = Path((name or "").split("?")[0].split("#")[0]).suffix.lower()
    return suffix if _SAFE_EXT.match(suffix) else ""


def _detect_ext(data: bytes) -> str:
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".apng" if b"acTL" in data[:128] else ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:2] == b"BM":
        return ".bmp"
    return _DEFAULT_EXT


def _is_animated(data: bytes, ext: str) -> bool:
    if ext in (".gif", ".apng"):
        return True
    return data[:6] in (b"GIF87a", b"GIF89a") or b"acTL" in data[:128]


def add_bytes(
    data: bytes,
    *,
    name: str = "",
    source: str = "",
    description: str = "",
    emotions: Optional[List[str]] = None,
    allowed_ext: Optional[List[str]] = None,
    max_items: int = 0,
    max_bytes: int = 0,
    keep: bool = True,
    reviewed: bool = False,
    review_reason: str = "",
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Add raw image bytes to the library / recognition memory.

    Returns ``(record, status)``. ``status`` is one of:

    * ``added``     — a new record was created.
    * ``duplicate`` — the content hash is already known; ``record`` is the
      existing (updated) entry.
    * ``rejected``  — empty / oversize / extension not allowed.

    With ``keep=False`` the bytes are stored so a description can be generated,
    but the record starts outside the sendable library; the caller may later call
    :func:`set_kept` or :func:`forget` to drop the file while keeping the memory.
    """
    if not data:
        return None, "rejected"
    if max_bytes and len(data) > max_bytes:
        return None, "rejected"

    name_ext = _ext_from_name(name) or _ext_from_name(source)
    data_ext = _detect_ext(data)
    ext = name_ext or data_ext
    if allowed_ext:
        allowed = {str(e).lower() for e in allowed_ext}
        if ext not in allowed and data_ext not in allowed:
            return None, "rejected"
        if ext not in allowed:
            ext = data_ext

    digest = hashlib.sha1(data).hexdigest()
    item_id = digest[:16]

    with _lock:
        index = _load_index()
        items = index.get("items", [])
        existing = next((it for it in items if it.get("id") == item_id), None)
        if existing is not None:
            existing["times_seen"] = int(existing.get("times_seen", 1)) + 1
            existing["last_seen"] = _now()
            if description and not existing.get("description"):
                existing["description"] = str(description)
            if emotions and not existing.get("emotions"):
                existing["emotions"] = [str(e) for e in emotions]
            if keep:
                existing["kept"] = True
            _save_index(index)
            return existing, "duplicate"

        filename = f"{item_id}{ext}"
        FILES_DIR.mkdir(parents=True, exist_ok=True)
        (FILES_DIR / filename).write_bytes(data)

        record = {
            "id": item_id,
            "file": filename,
            "name": (name or "").strip(),
            "description": (description or "").strip(),
            "emotions": [str(e) for e in (emotions or [])],
            "animated": _is_animated(data, ext),
            "source": source,
            "created_at": _now(),
            "last_seen": _now(),
            "times_seen": 1,
            "kept": bool(keep),
            "banned": False,
            "reviewed": bool(reviewed),
            "review_reason": str(review_reason or ""),
            "use_count": 0,
            "last_used": "",
        }
        items.append(record)

        # Capacity: only *kept* stickers count. The oldest ones are forgotten
        # (their memory is retained, only the image file is dropped).
        if keep and max_items and count_kept_in(items) > max_items:
            overflow = count_kept_in(items) - max_items
            for it in items:
                if overflow <= 0:
                    break
                if it.get("kept") and not it.get("banned"):
                    it["kept"] = False
                    _remove_file(it)
                    overflow -= 1

        index["items"] = items
        index["updated_at"] = _now()
        _save_index(index)
        return record, "added"


def count_kept_in(items: List[Dict[str, Any]]) -> int:
    return sum(1 for it in items if it.get("kept") and not it.get("banned"))


def fetch_ref(ref: str, *, max_bytes: int = 0, timeout: float = 30.0) -> Tuple[bytes, str]:
    """Fetch image bytes from an http(s) URL, file path, file://, data: or base64://."""
    ref = (ref or "").strip()
    if not ref:
        raise ValueError("empty ref")

    if ref.startswith("data:"):
        _, _, payload = ref.partition(",")
        return base64.b64decode(payload), ""

    if ref.startswith("base64://"):
        return base64.b64decode(ref[len("base64://"):]), ""

    if ref.startswith(("http://", "https://")):
        log.debug(_i18n_t("stickers_87fb1b58c9", "下载表情 URL: %s"), ref[:200])
        import requests
        with requests.get(ref, stream=True, timeout=timeout,
                          headers={"User-Agent": "Mozilla/5.0"}) as resp:
            resp.raise_for_status()
            chunks, total = [], 0
            for chunk in resp.iter_content(65536):
                if not chunk:
                    continue
                total += len(chunk)
                if max_bytes and total > max_bytes:
                    raise ValueError(_i18n_t("stickers_2edd76dfde", "文件超过大小上限"))
                chunks.append(chunk)
        # Tencent QQ media URLs end in a bare ``/download`` route with the real
        # id in the query string; using the whole path as the sticker name made
        # every such emoji show up as ``/download``. Only keep a basename that
        # actually looks like a filename (carries an extension), else return an
        # empty name so callers fall back to the vision description.
        path_name = urlsplit(ref).path.rsplit("/", 1)[-1]
        return b"".join(chunks), path_name if _ext_from_name(path_name) else ""

    if ref.startswith("file://"):
        ref = unquote(urlsplit(ref).path)
    path = Path(ref).expanduser()
    if not path.is_file():
        raise FileNotFoundError(_i18n_t("stickers_e5950fd7f2", "文件不存在: {0}", (ref)))
    data = path.read_bytes()
    if max_bytes and len(data) > max_bytes:
        raise ValueError(_i18n_t("stickers_2edd76dfde", "文件超过大小上限"))
    return data, path.name
