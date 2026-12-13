"""Configuration for the ``silent_treatment`` plugin.

Defaults live here; ``plugins/config/silent_treatment/config.yaml`` deep-merges
over them, so a user only writes the keys they actually change. The plugin talks
to the QQ adapter exclusively through the ``qq:before_reply`` hook, therefore
nothing in this file depends on the adapter being importable.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("silent_treatment")

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("silent_treatment")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "silent_treatment" / "config.yaml"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,

    # 新规则的默认时长；0 表示“永不自动解除”（仅当 allow_permanent 为 true）。
    "default_duration_minutes": 30,
    # 单条规则时长上限（分钟），0 表示不限制。
    "max_duration_minutes": 240,
    # 是否允许 duration_minutes = -1（永久）的规则。
    "allow_permanent": True,

    # all：只有当这一批消息「全部」来自被冷处理的人时才沉默；
    # any：只要其中有一个人在被冷处理，这一批就全体沉默（更狠，但可能漏掉
    #      无辜群友的话）。
    "strictness": "all",

    # “嘴硬但心软”：被无视满这么多条消息后自动解除该规则，并允许模型用一句
    # 很冷淡的话回应（0 = 永不心软，真正的冷暴力）。
    "give_in_after": 0,

    # silent 模式：完全不回复。
    "silent": {
        # 被直接 @ 时是否仍然不理。
        "ignore_at": True,
        # 私聊里是否也完全不理。
        "ignore_private": True,
    },

    # cold 模式：群里的普通闲聊一律不理，但被直接点名 / 私聊时会给一句冷淡的
    # 短回复（靠 direction 提示实现，不额外调用模型）。
    "cold": {
        "reply_at": True,
        "reply_private": True,
        "direction": (
            "你现在对他很冷淡：只回一两个字或一句极短的话，"
            "不解释、不展开、不主动接话，也不要道歉。"
        ),
    },

    # 向主模型注入的“你正在冷处理某人”提示。留空字符串可关闭单条提示。
    # 可用占位符：{name} {user_id} {count} {last} {minutes}
    "hints": {
        "enabled": True,
        # silent 规则生效期间（包括你正在回复别人的时候）
        "silent": (
            "【冷处理中】你正在无视「{name}」({user_id})："
            "对方已经有 {count} 条消息没有得到你的回应。"
            "继续不要回应、也不要主动提到对方。"
        ),
        # cold 规则生效期间（你正准备回复时）
        "cold": (
            "【冷淡对待】你对「{name}」({user_id}) 现在没什么耐心，"
            "不会像平时那样热络地接他的话。"
        ),
        # 规则到期 / 主动解除 / 心软之后的第一次
        "released": (
            "【冷处理结束】你之前一直没理「{name}」({user_id})；"
            "现在可以（也可以继续不）用一句很冷淡的话回应对方。"
        ),
        # 附在提示末尾的“他最后说了什么”，便于模型判断要不要松口。
        "last_text": "（对方最后说的是：「{last}」）",
        # 提示里引用的最近消息最多保留多少字。
        "last_text_chars": 60,
    },

    # 暴露给模型的 silent_treatment 工具
    "tools": {
        "enabled": True,
    },

    # 每轮 QQ 对话里附在用户消息前的一句提醒：手边有这个工具，但不要滥用。
    # 只在 QQ 平台注入；WebUI / CLI 不会看到。
    "prompt": {
        "enabled": True,
        "text": (
            "（可选手段：如果同一个人反复骚扰、阴阳怪气，让你真的不想接话，"
            "可以用 silent_treatment 工具把对方放进冷处理名单，暂时对他已读不回。"
            "只在确有情绪时偶尔用，别拿它对付正常聊天的人。）"
        ),
    },

    # 预置名单：启动时自动生效（chat_key 省略或 "*" 表示所有会话）。
    # 运行期用 /cold stop 解除后，重启会重新生效。
    "static_targets": [],
}


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    cfg_path = Path(path) if path else CONFIG_PATH
    user_cfg: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            import yaml

            with open(cfg_path, "r", encoding="utf-8") as fh:
                loaded = yaml.safe_load(fh) or {}
            if isinstance(loaded, dict):
                user_cfg = loaded
        except Exception as exc:  # pragma: no cover - config is best effort
            log.error(_i18n_t("silent_treatment_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
    return deep_merge(DEFAULT_CONFIG, user_cfg)
