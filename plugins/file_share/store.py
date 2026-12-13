"""File storage helpers for the ``file_share`` plugin.

Files are copied/downloaded into ``data/plugin_data/file_share/served/`` and then
served over HTTP. Names are sanitised and de-duplicated so a request can never
escape the served directory.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("file_share")

import hashlib
import mimetypes
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import unquote, urlsplit

_SAFE = re.compile(r"[^\w.\-\u4e00-\u9fff]+")

_EXT_FROM_MIME = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
    "application/zip": ".zip",
    "text/plain": ".txt",
    "application/json": ".json",
}


class FileTooLarge(ValueError):
    pass


def is_url(value: str) -> bool:
    return bool(value) and value.startswith(("http://", "https://"))


def safe_name(name: str, fallback: str = "file") -> str:
    base = os.path.basename((name or "").split("?")[0].split("#")[0]).strip()
    cleaned = _SAFE.sub("_", unquote(base)).strip("._")
    return cleaned or fallback


_DISPLAY_BAD = re.compile(r"[\x00-\x1f\x7f\"]")


def clean_display_name(name: str, fallback: str = "") -> str:
    """Clean a model-supplied display name for URLs and response headers.

    This is *only* a label: it may differ from the file actually stored on
    disk (``safe_name`` rewrites punctuation). Keeping it separate is what
    lets a link point at a real path while still offering a pretty name.
    """
    base = os.path.basename((name or "").replace("\\", "/")).strip()
    base = _DISPLAY_BAD.sub("", base).strip()
    base = base.lstrip(".").strip()
    while len(base.encode("utf-8", "ignore")) > 200:
        base = base[:-1]
    return base or fallback


def derive_name(value: str, fallback: str = "file") -> str:
    if is_url(value):
        path = urlsplit(value).path
        return safe_name(path, fallback)
    return safe_name(value, fallback)


def is_image(name: str, cfg: Dict[str, Any]) -> bool:
    exts = cfg.get("image_extensions") or []
    suffix = Path((name or "").split("?")[0]).suffix.lower()
    if suffix in {str(e).lower() for e in exts}:
        return True
    mime, _ = mimetypes.guess_type(name or "")
    return bool(mime and mime.startswith("image/"))


def unique_path(directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    candidate = directory / f"{stem}_{int(time.time())}_{os.getpid()}{suffix}"
    index = 1
    while candidate.exists():
        candidate = directory / f"{stem}_{int(time.time())}_{os.getpid()}_{index}{suffix}"
        index += 1
    return candidate


def safe_join(directory: Path, name: str) -> Optional[Path]:
    """Resolve ``name`` inside ``directory`` or return ``None`` if it escapes."""
    try:
        target = (directory / name).resolve()
        base = directory.resolve()
    except Exception:
        return None
    if target == base or base in target.parents:
        return target if target.is_file() else None
    return None


def save_bytes(data: bytes, name: str, directory: Path, max_bytes: int = 0) -> Path:
    if max_bytes and len(data) > max_bytes:
        raise FileTooLarge(_i18n_t("file_share_6f8b8c3f85", "文件超过上限 {0} 字节", (max_bytes)))
    target = unique_path(directory, safe_name(name))
    target.write_bytes(data)
    return target


def copy_local(path: str, directory: Path, max_bytes: int = 0) -> Path:
    source = Path(path).expanduser()
    if not source.is_file():
        raise FileNotFoundError(_i18n_t("file_share_9af1913454", "本地文件不存在: {0}", (path)))
    size = source.stat().st_size
    if max_bytes and size > max_bytes:
        raise FileTooLarge(_i18n_t("file_share_6f8b8c3f85", "文件超过上限 {0} 字节", (max_bytes)))
    target = unique_path(directory, safe_name(source.name))
    shutil.copy2(source, target)
    return target


def download_url(url: str, directory: Path, *, max_bytes: int = 0,
                 timeout: float = 30.0) -> Tuple[Path, str]:
    """Download ``url`` into ``directory``. Returns (path, content_type)."""
    import requests

    with requests.get(url, stream=True, timeout=timeout, allow_redirects=True) as resp:
        resp.raise_for_status()
        content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
        name = derive_name(url, "download")
        if not Path(name).suffix and content_type in _EXT_FROM_MIME:
            name += _EXT_FROM_MIME[content_type]
        target = unique_path(directory, safe_name(name))
        total = 0
        try:
            with open(target, "wb") as fh:
                for chunk in resp.iter_content(65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if max_bytes and total > max_bytes:
                        raise FileTooLarge(_i18n_t("file_share_6f8b8c3f85", "文件超过上限 {0} 字节", (max_bytes)))
                    fh.write(chunk)
        except Exception:
            target.unlink(missing_ok=True)
            raise
    return target, content_type


def hash_bytes(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()
