"""gif_reader 插件配置。

配置位于 ``plugins/config/gif_reader/config.yaml``；插件本身不落盘，展开后的
帧以 data URI 形式直接交给模型，因此没有独立数据目录。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("gif_reader")

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("gif_reader")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "gif_reader" / "config.yaml"


DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "debug": False,
    # 留空则跟随 config.json 的 language
    "language": "",

    # 最多抽取多少帧（按时间轴等间隔取样）
    "max_frames": 6,
    # 单帧最长边（像素）；0 表示不缩放
    "max_dim": 512,
    # 抽帧后编码为 JPEG 的质量
    "jpeg_quality": 80,
    # 允许处理的动画格式（按文件内容识别）
    "animated_formats": ["gif", "apng", "webp"],

    # 只在指定前台生效，留空表示全部（qq / web / cli）
    "platforms": [],

    # 纯文本模型需要视觉模型转述时，是否也拆帧
    "describe_frames": True,
    # 转述时一次请求最多带几帧（一起发给视觉模型，只要求一条整体描述）
    "describe_max_frames": 4,

    # 单张动图的最大字节数
    "max_bytes": 20 * 1024 * 1024,
    # 远程下载超时（秒）
    "download_timeout": 20,

    # 覆盖提示词模板；留空使用 i18n 默认文案
    # 可用占位符：{kind_label} {total_frames} {duration}（已是「约 N 秒」短语）{loop} {frames}
    "prompt": "",

    "cache": {
        "enabled": True,
        "max_items": 32,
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
        except Exception as exc:  # pragma: no cover
            log.error(_i18n_t("gif_reader_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    return _deep_merge(DEFAULT_CONFIG, user_cfg)
