"""Configuration for the ``file_share`` plugin.

Defaults live in code; ``plugins/config/file_share/config.yaml`` overrides them.
The plugin runs a tiny standalone HTTP server so files can be delivered to the
browser as Markdown links (the WebUI renders assistant replies as Markdown).
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("file_share")

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("file_share")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "file_share" / "config.yaml"
DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "file_share"
SERVED_DIR = DATA_DIR / "served"
SCREENSHOTS_DIR = DATA_DIR / "screenshots"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "server": {
        "host": "0.0.0.0",
        "port": 8090,
        # 浏览器实际能访问到的基址（例如内网 IP 或域名）。留空则用
        # http://127.0.0.1:{port}，异地访问的用户必须显式设置。
        "public_base_url": "",
        # 可选访问令牌；设置后下载链接会带上 ?token=...
        "token": "",
    },
    # 单个文件大小上限（字节），0 表示不限制
    "max_bytes": 104857600,
    # 线上 URL：true = 下载到本地后再提供（避免防盗链/链接失效），
    # false = 直接返回原 URL
    "proxy_urls": True,
    "download_timeout": 30,
    # 图片扩展名：命中时用 ![](url) 内联展示，否则用 [name](url) 下载链接
    "image_extensions": [
        ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg",
        ".ico", ".avif", ".heic", ".tif", ".tiff", ".apng",
    ],
    # QQ 会话里发送 .html 产物时的处理方式（WebUI / CLI 不受影响）
    "html": {
        # screenshot = 只发整页截图；file = 只发 .html；both = 截图 + 源文件
        "qq_delivery": "both",
        "screenshot_width": 1280,
        "screenshot_max_height": 20000,
        "screenshot_wait_ms": 500,
        "screenshot_timeout": 30,
        "screenshot_scale": 1,
        # shell 工具输出里出现刚写好的 .html 时，QQ 自动投递（无需模型再调
        # send_file）；auto_max_age 限制只认这么多秒内修改过的文件。
        "auto_send": True,
        "auto_max_age": 300,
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
            log.error(_i18n_t("file_share_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    return _deep_merge(DEFAULT_CONFIG, user_cfg)
