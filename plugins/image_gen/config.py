"""Configuration for the ``image_gen`` plugin.

Defaults live in code; ``plugins/config/image_gen/config.yaml`` overrides them.
API credentials fall back to the environment variables used by the reference
MCP server (``IMAGE_API_KEY`` / ``IMAGE_BASE_URL`` / ``IMAGE_MODEL``) so the
plugin can reuse an existing setup.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("image_gen")

import copy
import os
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("image_gen")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "image_gen" / "config.yaml"
DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "image_gen"
IMAGES_DIR = DATA_DIR / "images"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "api": {
        # 留空则回退到环境变量 IMAGE_API_KEY
        "api_key": "",
        # 留空则回退到 IMAGE_BASE_URL，其次用 SiliconFlow 官方地址
        "base_url": "https://api.siliconflow.cn/v1",
        # 留空则回退到 IMAGE_MODEL，其次用 Kolors
        "model": "Kwai-Kolors/Kolors",
        "timeout": 180,
    },
    # 每次调用未显式给出参数时使用的生成默认值
    "defaults": {
        "image_size": "1024x1024",
        "batch_size": 1,
        "num_inference_steps": 20,
        "guidance_scale": 7.5,
    },
    "delivery": {
        # QQ 会话中直接把图片发给用户（QQ 适配器为前置）
        "send_to_qq": True,
        # 单张图片下载/保存的体积上限（字节），0 表示不限制
        "max_bytes": 52428800,
    },
    "input": {
        # 图生图单张本地参考图的大小上限（字节），0 表示不限制
        "max_bytes": 20971520,
    },
    # 命令执行前的提示语。生成图片要几十秒到几分钟，先回一句让用户知道
    # 机器人没有卡死。留空则不发提示。
    "notice": {
        "pending": "🎨 正在生成图片，通常需要几十秒到几分钟，请耐心等待……",
        # 第二行：本次实际使用的模型名。{model} 会被替换成当前模型；
        # 留空则不显示这一行。
        "model": "本次将使用模型：{model} 执行任务",
    },
    # 是否注册 generate_image 工具与 /image 命令
    "tools": True,
    # 获取模型列表（GET {base_url}/models）相关设置
    "models": {
        # 只保留 id/name 命中这些关键词的模型；留空表示不过滤
        "filter": [],
        # 模型列表内存缓存秒数；0 表示每次重新拉取
        "cache_ttl": 300,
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
            log.error(_i18n_t("image_gen_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    cfg = _deep_merge(DEFAULT_CONFIG, user_cfg)
    _apply_env(cfg)
    return cfg


def _apply_env(cfg: Dict[str, Any]) -> None:
    """Fill credentials from environment; explicit config wins."""
    api = cfg.setdefault("api", {})
    if not str(api.get("api_key") or "").strip():
        api["api_key"] = os.getenv("IMAGE_API_KEY", "")
    if not str(api.get("base_url") or "").strip():
        api["base_url"] = os.getenv("IMAGE_BASE_URL", "") or DEFAULT_CONFIG["api"]["base_url"]
    if not str(api.get("model") or "").strip():
        api["model"] = os.getenv("IMAGE_MODEL", "") or DEFAULT_CONFIG["api"]["model"]
