"""Configuration for the ``stickers`` (表情包) plugin."""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("stickers")

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("stickers")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "stickers" / "config.yaml"
DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "stickers"
FILES_DIR = DATA_DIR / "files"
INDEX_PATH = DATA_DIR / "index.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    # 自动偷取：只收集被 QQ 适配器判定为「表情包 / 动画表情」的入站图片，
    # 普通照片不会被收集。
    "auto_steal": {
        "enabled": True,
        "max_bytes": 8388608,
        "allowed_ext": [".gif", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".apng"],
        # 可发送（已收藏）表情的数量上限。被“忘记”的表情仍保留识别记忆，只不占名额。
        "max_items": 2000,
        # 视觉审核：决定是否把新表情据为己有。所有见过的表情都会被识别并永久记住，
        # 只有审核通过的表情才进入可发送库。
        "review": {
            "enabled": True,
            # 审核不通过时是否仍永久记住（仅识别，不收藏、不留图）。
            "remember_rejected": True,
            # 没有可用视觉模型时，无法审核，默认直接收藏。
            "keep_when_no_vision": True,
            "prompt": (
                "这是一张聊天表情包。请审核它是否适合作为机器人收藏的表情包，"
                "并只输出一个 JSON："
                '{"keep": true, "reason": "简短理由"}。'
                "只有同时满足以下条件才 keep=true：符合公序良俗、不含色情暴力等违规内容、"
                "不是聊天记录/网页/视频截图、画面文字不超过 5 个。"
            ),
        },
        # 可发送库满时，让模型决定是否取消收藏一个旧表情来给新表情腾位置。
        "replace": {
            "enabled": True,
            "nickname": "",           # 留空则用主模型的角色名
            "prompt_max": 20,         # 送入决策的最大候选数量
            "prompt": (
                "{nickname}的可发送表情包数量已满（{count}/{max}），"
                "需要决定是否取消收藏一个旧表情来收藏新表情。\n"
                "新表情描述：{description}\n"
                "现有表情：\n{emoji_list}\n"
                "请只回答：“不取消收藏”或“取消收藏编号X”（X为表情编号）。"
            ),
        },
    },
    "server": {
        "host": "0.0.0.0",
        "port": 8091,
        # 对外可达的基址；留空则 http://127.0.0.1:{port}。发送表情给 QQ 时，
        # OneBot 客户端（NapCat/Lagrange）需要能访问到这个地址。
        "public_base_url": "",
        "token": "",
    },
    # 用视觉模型为偷到的表情生成描述与情绪标签（可选）
    "vision": {
        "enabled": True,
        "prompt": (
            "这是一张聊天表情包。请只输出一个 JSON 对象，不要额外文字或 Markdown 代码块，"
            "格式严格为："
            '{"description": "一句简短的中文描述", '
            '"emotions": ["情绪词1", "情绪词2", "情绪词3"]}。'
            "emotions 是 2-4 个可用于检索的中文词语"
            "（如 开心、生气、无语、嘲讽、可爱、哭）。"
        ),
    },
    # 提供 send/steal/list 等工具与命令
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
        except Exception as exc:  # pragma: no cover
            log.error(_i18n_t("stickers_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    return _deep_merge(DEFAULT_CONFIG, user_cfg)
