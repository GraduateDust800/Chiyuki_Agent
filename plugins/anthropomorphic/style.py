"""Human-like style fragments adapted from MaiBot's ``attention_drift.py``.

These strings are injected into the main model's per-turn context and into the
planner's reply direction. They are prompt fragments, not hard rules: the main
agent still owns the final wording.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("anthropomorphic")

from typing import Any, Dict, Optional

DRIFT_RULES: Dict[str, str] = {
    "subtle": "漂移档位：轻微漂移。只在最近消息里出现非常自然的触发点时，轻轻联想一句；大多数时候继续当前话题。",
    "natural": "漂移档位：自然联想。可以接住最近消息里的梗、反差或熟人语气，但回复仍要清楚、短促、能被当前话题解释。",
    "active": "漂移档位：活跃联想。可以主动抓住新鲜、好笑、反差强或熟悉的细节接话，但不要为了抖机灵而跑题。",
    "scattered": "漂移档位：明显发散。可以被支线、关键词或反差点勾走一下，先接住那个点再回到正题；允许一次可理解的拐弯。",
    "wild": "漂移档位：强烈跳跃。可以先被最有趣的细节劫走一下，出现短促插话或突然联想；每轮最多一次明显跳跃，不能无视明确提问。",
}

ANCHOR_RULES: Dict[str, str] = {
    "strict": "回钩策略：严格回钩。联想或短反应之后，立刻回到当前正在聊的主题或被回复对象。",
    "balanced": "回钩策略：自然回钩。可以短暂沿着支线说一句，但结尾或主要意思要回到当前聊天。",
    "loose": "回钩策略：宽松关联。可以保留更自由的联想，但不能凭空换话题，也不能无视明确提问。",
}

REACTION_RULES: Dict[str, str] = {
    "reserved": "短反应风格：少量短反应。只有特别适合接话时，才用一句很短的反应开头。",
    "natural": "短反应风格：自然短反应。可以偶尔先用短句、吐槽或语气词接住话题，再继续正常回复。",
    "lively": "短反应风格：活泼短反应。更容易先用短促反应开头，但不要把回复拆得太碎，也不要每次都这样。",
}


def _pick(mapping: Dict[str, str], key: str, default_key: str) -> str:
    return mapping.get(str(key or "").strip(), mapping[default_key])


def build_style_block(cfg: Dict[str, Any], alternate_style: Optional[str] = None) -> str:
    """Build the per-turn human-style guidance block."""
    planner = cfg.get("planner", {}) if isinstance(cfg, dict) else {}
    lines = []

    behavior = str(planner.get("behavior_style") or "").strip()
    reply = str(planner.get("reply_style") or "").strip()
    if behavior:
        lines.append(_i18n_t("anthropomorphic_44e67f472e", "行为风格：{0}", (behavior)))
    if reply:
        lines.append(_i18n_t("anthropomorphic_d4550d086d", "表达风格：{0}", (reply)))
    if alternate_style:
        lines.append(_i18n_t("anthropomorphic_0677c4779e", "本轮临时风格：{0}", (alternate_style)))

    lines.append(_pick(DRIFT_RULES, planner.get("drift", "natural"), "natural"))
    lines.append(_pick(ANCHOR_RULES, planner.get("anchor", "balanced"), "balanced"))
    lines.append(_pick(REACTION_RULES, planner.get("reaction_style", "natural"), "natural"))

    lines.extend(
        [
            _i18n_t("anthropomorphic_43f3283f47", "像真人一样聊天：不要每条消息都回复，不要总结聊天，不要主动找话题填满沉默。"),
            _i18n_t("anthropomorphic_f70ae78415", "不要使用客服腔、助手腔、分点列表或“希望对你有帮助”这类话。"),
            _i18n_t("anthropomorphic_3f15ccaf87", "一般回复 1~3 条短消息；如果一句话就能说完，就只说一句。"),
        ]
    )

    extra = str((cfg.get("style_injection") or {}).get("extra") or "").strip()
    if extra:
        lines.append(extra)
    return "\n".join(lines)


def choose_alternate_style(cfg: Dict[str, Any], rng) -> Optional[str]:
    planner = cfg.get("planner", {}) if isinstance(cfg, dict) else {}
    styles = [str(s).strip() for s in (planner.get("styles") or []) if str(s).strip()]
    if not styles:
        return None
    try:
        probability = float(planner.get("style_switch_probability", 0.0) or 0.0)
    except (TypeError, ValueError):
        probability = 0.0
    if probability <= 0 or rng.random() >= probability:
        return None
    return rng.choice(styles)


def decorate_direction(direction: str, cfg: Dict[str, Any],
                       alternate_style: Optional[str] = None) -> str:
    """Append style hints to the planner-provided reply direction."""
    planner = cfg.get("planner", {}) if isinstance(cfg, dict) else {}
    parts = [str(direction or "").strip()]
    if alternate_style:
        parts.append(_i18n_t("anthropomorphic_0677c4779e", "本轮临时风格：{0}", (alternate_style)))
    behavior = str(planner.get("behavior_style") or "").strip()
    reply = str(planner.get("reply_style") or "").strip()
    if reply:
        parts.append(_i18n_t("anthropomorphic_91182a2653", "表达要求：{0}", (reply)))
    elif behavior:
        parts.append(_i18n_t("anthropomorphic_a867d97d59", "行为要求：{0}", (behavior)))
    drift = _pick(DRIFT_RULES, planner.get("drift", "natural"), "natural")
    parts.append(drift)
    suffix = str(planner.get("direction_suffix") or "").strip()
    if suffix:
        parts.append(suffix)
    text = "\n".join(p for p in parts if p)
    try:
        limit = int(planner.get("max_direction_chars", 240) or 240)
    except (TypeError, ValueError):
        limit = 240
    if limit > 0 and len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text
