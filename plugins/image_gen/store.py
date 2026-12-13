"""Image storage helpers for the ``image_gen`` plugin.

Generated images (URLs or base64 payloads) are saved under
``data/plugin_data/image_gen/images/`` so they survive link rot and can be
delivered through the QQ adapter or the ``file_share`` server.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("image_gen")

import base64
import binascii
import os
import re
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

import httpx

from .config import IMAGES_DIR

_SAFE = re.compile(r"[^\w.\-\u4e00-\u9fff]+")
_DEFAULT_EXT = ".png"


class FileTooLarge(ValueError):
    pass


def safe_name(name: str, fallback: str = "image") -> str:
    base = os.path.basename((name or "").split("?")[0].split("#")[0]).strip()
    cleaned = _SAFE.sub("_", base).strip("._")
    return cleaned or fallback


def unique_path(directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    stamp = f"{int(time.time())}_{os.getpid()}"
    candidate = directory / f"{stem}_{stamp}{suffix}"
    index = 1
    while candidate.exists():
        candidate = directory / f"{stem}_{stamp}_{index}{suffix}"
        index += 1
    return candidate


def _ext_from_bytes(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"BM"):
        return ".bmp"
    return _DEFAULT_EXT


def _ext_from_url(url: str) -> str:
    suffix = Path(urlsplit(url).path).suffix.lower()
    if suffix and len(suffix) <= 6 and suffix.isascii():
        return suffix
    return _DEFAULT_EXT


def save_bytes(data: bytes, name: str = "", max_bytes: int = 0) -> Path:
    if max_bytes and len(data) > max_bytes:
        raise FileTooLarge(_i18n_t("image_gen_2ac0480b26", "图片超过上限 {0} 字节", (max_bytes)))
    final = safe_name(name or "image")
    if not Path(final).suffix:
        final += _ext_from_bytes(data)
    target = unique_path(IMAGES_DIR, final)
    target.write_bytes(data)
    return target


def save_base64(b64_json: str, name: str = "", max_bytes: int = 0) -> Path:
    raw = str(b64_json or "")
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        data = base64.b64decode(raw, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(_i18n_t("image_gen_4491f82966", "base64 图片解码失败: {0}", (exc))) from exc
    return save_bytes(data, name=name, max_bytes=max_bytes)


def download(url: str, name: str = "", timeout: float = 60.0,
             max_bytes: int = 0) -> Path:
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                final = name or Path(urlsplit(url).path).name or "image"
                if not Path(final).suffix:
                    final += _ext_from_url(url)
                target = unique_path(IMAGES_DIR, safe_name(final))
                total = 0
                with open(target, "wb") as fh:
                    for chunk in resp.iter_bytes(65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if max_bytes and total > max_bytes:
                            raise FileTooLarge(_i18n_t("image_gen_2ac0480b26", "图片超过上限 {0} 字节", (max_bytes)))
                        fh.write(chunk)
    except FileTooLarge:
        target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        raise ValueError(_i18n_t("image_gen_4396389af4", "下载图片失败: {0}", (exc))) from exc
    return target
