"""Configuration for the ``bilibili`` plugin.

Defaults live in code; ``plugins/config/bilibili/config.yaml`` overrides them.
Downloaded media, the login QR code and the saved credential all land under
``data/plugin_data/bilibili``.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("bilibili")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "bilibili" / "config.yaml"

DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "bilibili"
DOWNLOADS_DIR = DATA_DIR / "downloads"
CREDENTIAL_PATH = DATA_DIR / "credential.json"
QRCODE_PATH = DATA_DIR / "qrcode_login.png"

#: Accepted ``download.quality`` values, highest first. ``best`` picks the
#: highest stream the account is allowed to fetch.
QUALITY_ALIASES: Dict[str, str] = {
    "8k": "8k",
    "8K": "8k",
    "dolby": "dolby",
    "hdr": "hdr",
    "4k": "4k",
    "1080p60": "1080p60",
    "1080p+": "1080p+",
    "1080p_plus": "1080p+",
    "1080p": "1080p",
    "720p": "720p",
    "480p": "480p",
    "360p": "360p",
    "best": "best",
    "auto": "best",
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    # Whether the ``bili_*`` tools are registered at all.
    "tools": True,
    # Timeout (seconds) for the lightweight metadata requests.
    "request_timeout": 20,
    "login": {
        # Where the scanned QR code is written; empty uses QRCODE_PATH.
        "qrcode_path": "",
    },
    "download": {
        # Target directory; empty uses DOWNLOADS_DIR.
        "dir": "",
        # 8k / dolby / hdr / 4k / 1080p60 / 1080p+ / 1080p / 720p / 480p / 360p / best
        "quality": "1080p",
        # avc (H.264, most compatible) / hevc / av1 / auto
        "codec": "avc",
        # 192k / 132k / 64k / hires / dolby
        "audio_quality": "192k",
        # Merge the separated DASH video/audio streams with ffmpeg.
        "merge": True,
        # ffmpeg binary; empty looks for ``ffmpeg`` on PATH.
        "ffmpeg": "",
        # Per-stream attempts before giving up.
        "retries": 3,
        # Read timeout for each download request (seconds).
        "timeout_seconds": 30,
        # Fetch the cover image next to the media file.
        "with_cover": True,
        # Save the danmaku (XML) next to the media file.
        "with_danmaku": False,
        # File name template; {title} {bvid} {page} {quality} are available.
        "filename_template": "{title}",
        # Push the finished file to the user through ``send_file``.
        "auto_send": True,
        # Skip auto-send above this size (MiB, 0 = no limit).
        "auto_send_max_mb": 300,
    },
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    cfg_path = Path(path) if path else _CONFIG_PATH
    user_cfg: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            import yaml
            with open(cfg_path, "r", encoding="utf-8") as fh:
                user_cfg = yaml.safe_load(fh) or {}
        except Exception as exc:  # pragma: no cover - best effort
            log.error("Failed to read %s: %s", cfg_path, exc)
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    cfg = _deep_merge(DEFAULT_CONFIG, user_cfg)
    _apply_env(cfg)
    return cfg


def _apply_env(cfg: Dict[str, Any]) -> None:
    """Environment overrides for containerised deployments."""
    if not str(cfg.get("download", {}).get("dir") or "").strip():
        env_dir = os.getenv("BILIBILI_DOWNLOAD_DIR", "").strip()
        if env_dir:
            cfg.setdefault("download", {})["dir"] = env_dir
    if not str(cfg.get("download", {}).get("ffmpeg") or "").strip():
        env_ffmpeg = os.getenv("BILIBILI_FFMPEG", "").strip()
        if env_ffmpeg:
            cfg.setdefault("download", {})["ffmpeg"] = env_ffmpeg


def download_dir(cfg: Dict[str, Any]) -> Path:
    """Resolved (and created) directory that downloads land in."""
    override = str((cfg.get("download") or {}).get("dir") or "").strip()
    path = Path(os.path.expanduser(override)) if override else DOWNLOADS_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path


def qrcode_path(cfg: Dict[str, Any]) -> Path:
    override = str((cfg.get("login") or {}).get("qrcode_path") or "").strip()
    path = Path(os.path.expanduser(override)) if override else QRCODE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def normalize_quality(value: Any) -> str:
    """Normalise a quality request to one of :data:`QUALITY_ALIASES` values."""
    text = str(value or "").strip().lower()
    if not text:
        return "best"
    if text in QUALITY_ALIASES:
        return QUALITY_ALIASES[text]
    digits = "".join(ch for ch in text if ch.isdigit())
    if digits in {"360", "480", "720", "1080", "2160", "4320"}:
        return {"360": "360p", "480": "480p", "720": "720p",
                "1080": "1080p", "2160": "4k", "4320": "8k"}[digits]
    return "best"
