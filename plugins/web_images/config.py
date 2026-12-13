"""Configuration for the ``web_images`` plugin.

Defaults live in code; ``plugins/config/web_images/config.yaml`` overrides them.
``searxng_base_url`` falls back to the ``WEB_IMAGES_SEARXNG_BASE_URL``
environment variable when left empty, so a self-hosted instance can be wired up
without editing the YAML.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("web_images")

import copy
import os
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("web_images")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "web_images" / "config.yaml"
DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "web_images"
IMAGES_DIR = DATA_DIR / "images"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    # auto | mainland | global — which search sources to prefer.
    "source_mode": "auto",
    # Hard cap for a single call (clamped to 1..10), matching the tool schema.
    "max_results": 10,
    # Fallback when the model omits the required ``count`` argument.
    "default_count": 5,
    "safe_search": True,
    # Per-request timeout for both search and download (seconds).
    "timeout_seconds": 15,
    # Download size cap per image, clamped to 0.1..50 MiB.
    "max_download_mb": 10.0,
    # Optional SearXNG instance; empty means the provider is skipped.
    "searxng_base_url": "",
    # Optional override for where downloaded images land; empty uses IMAGES_DIR.
    "images_dir": "",
    "delivery": {
        # Send images straight into the current QQ conversation.
        "send_to_qq": True,
        # Download candidates to disk before delivering. When false the tool
        # only returns search metadata ("metadata_only" mode).
        "download": True,
    },
    # Whether the ``search_web_images`` tool is registered.
    "tools": True,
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
            log.error(_i18n_t("web_images_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    cfg = _deep_merge(DEFAULT_CONFIG, user_cfg)
    _apply_env(cfg)
    return cfg


def _apply_env(cfg: Dict[str, Any]) -> None:
    if not str(cfg.get("searxng_base_url") or "").strip():
        cfg["searxng_base_url"] = os.getenv("WEB_IMAGES_SEARXNG_BASE_URL", "")
