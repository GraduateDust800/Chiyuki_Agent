"""Configuration for the anthropomorphic plugin.

Defaults live here; ``plugins/config/anthropomorphic/config.yaml`` deep-merges
over them, so users only need to write the keys they want to change. The
plugin itself can stay disabled via ``plugins/config/disabled_plugins.json``
without loading any of its runtime patches.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("anthropomorphic")

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("anthropomorphic")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "anthropomorphic" / "config.yaml"
DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "anthropomorphic"

DEFAULT_CONFIG: Dict[str, Any] = {
    # The plugin is only active when it is enabled here too. The real master
    # switch is the plugin loader (disabled_plugins.json); this lets a user
    # keep the plugin loaded but temporarily dormant. The code default is
    # False so a fresh checkout that lacks the ignored
    # ``plugins/config/anthropomorphic/config.yaml`` cannot activate the
    # plugin by accident. The shipped YAML sets it to true.
    "enabled": False,

    "planner": {
        "enabled": True,
        # Use an LLM for the final reply/silence decision. When false the
        # adapter's deterministic reply-necessity score is used.
        "use_llm": True,
        # @ / wake-word messages bypass the trigger gate. Private chats also
        # bypass it by default, matching the old adapter behaviour.
        "force_at": True,
        "force_private": True,

        "gate": {
            "enabled": True,
            # Window used to compare expected replies with actual replies.
            "window_seconds": 3600.0,
            # Like MaiBot's talk_value: 1.0 = no throttling, 0.0 = silent.
            # The per-profile planner.trigger.reply_necessity.default_frequency
            # overrides this when present.
            "frequency": 0.9,
            # Hard floor: messages below this probability never reach the LLM.
            # 0 disables the floor.
            "min_probability": 0.0,
            # Messages falling below the dynamic threshold are skipped without
            # spending an LLM call.
            "skip_below_threshold": True,
        },

        "idle_backoff": {
            "enabled": True,
            "base_seconds": 15.0,
            "cap_seconds": 300.0,
            "start_count": 2,
            # A burst of this many pending messages bypasses the backoff.
            "bypass_pending_count": 6,
        },

        # Decision model. Empty fields fall back to config.json's main model.
        # Set these to a cheaper model if you do not want the main model to be
        # called once per candidate message.
        "model": {
            "api_key": "",
            "base_url": "",
            "model": "",
            "params": {"temperature": 0.3, "max_tokens": 1024},
            "timeout": 30.0,
            "history_size": 30,
            "system_prompt": "",
        },

        # Read-only tool catalogue appended to the planner prompt (same
        # semantics as qq_adapter's ``decision.tool_catalog``): the planner
        # sees which tools the main model may call, but cannot call them. Only
        # a per-profile ``planner.tool_catalog`` override is merged on top.
        "tool_catalog": {
            "enabled": False,
            "source": "plugins",
            "only_enabled_plugins": True,
            "max_tools": 20,
            "max_description_chars": 60,
            "max_chars": 1000,
            "include_parameters": True,
            "priority": [],
            "exclude": [],
        },

        # Planner ``action: "wait"``: hold a batch when the conversation looks
        # unfinished, then re-judge (or honour reply_after_wait) when the timer
        # fires. Same semantics as qq_adapter's ``decision.wait``: consecutive
        # waits are allowed but bounded by ``max_rounds`` / ``max_total_seconds``.
        "wait": {
            "enabled": False,
            "default_seconds": 30.0,
            "min_seconds": 5.0,
            "max_seconds": 120.0,
            "max_rounds": 3,
            "max_total_seconds": 180.0,
            "reset_seconds": 300.0,
            "replan": True,
        },

        # MaiBot's PersonalityConfig fields. ``behavior_style`` is about when
        # and how to participate; ``reply_style`` is about wording.
        "behavior_style": (
            "你是一个正在 QQ 群里聊天的普通群友，不是客服，也不是助手。"
            "先看大家在聊什么，再决定要不要接话。不要每条都回，不要总结聊天，"
            "不要主动找话题填满沉默。被直接问到、被 @、或者有自然接梗点时才说话。"
        ),
        "reply_style": (
            "风格平淡、简短、口语化，像贴吧或群聊里的回复。"
            "不要列清单，不要长篇大论，不要使用客服腔和总结句。"
            "可以省略主语、用短句、偶尔吐槽；一般 1~3 条消息，每条尽量短。"
        ),
        # Alternative styles are picked occasionally for one turn only.
        "styles": [
            "用 1~2 个字回应，像随手敲出来的一样。",
            "用一两个符号或语气词回应，但不要每轮都这样。",
            "带一点贴吧式的冷幽默，句子很短。",
            "说话稍微跳脱一点，可以先接一个有趣的细节再回到话题。",
        ],
        "style_switch_probability": 0.08,

        # Attention drift / anchoring / short-reaction style, adapted from
        # MaiBot's attention_drift.py. Allowed values are listed in style.py.
        "drift": "natural",
        "anchor": "balanced",
        "reaction_style": "natural",

        # Extra text appended to the planner's reply direction (guidance).
        "direction_suffix": "",
        "max_direction_chars": 240,
    },

    # Quote policy for the final reply. The LLM may already choose a quote id;
    # this only decides what to do when it does not.
    "quote": {
        "enabled": True,
        "group": "occasionally",   # never | occasionally | often
        "private": "occasionally",
        "occasionally_probability": 0.25,
        "often_probability": 0.60,
    },

    "postprocess": {
        "enabled": True,

        # Chinese typo injection, adapted from MaiBot's typo_generator.py.
        # Requires pypinyin for the full homophone set; without it a small
        # built-in confusion table is used.
        "typo": {
            "enabled": True,
            "error_rate": 0.01,
            "tone_error_rate": 0.10,
            "min_freq": 9,
            "max_freq_diff": 200,
            "max_typos": 2,
            # Very long replies (code, logs, ...) are left untouched.
            "max_chars": 180,
            "skip_code": True,
            "correction_enabled": True,
            "correction_probability": 0.50,
            # The adapter does not expose the id of the message it just sent,
            # so "quote the typo message" would actually quote the user's last
            # message. Off by default to avoid a misleading quote.
            "correction_quote": False,
            "correction_quote_probability": 1.0,
            "correction_template": "{correction}",
        },

        # Simulated typing / reading time before each outgoing message.
        "timing": {
            "enabled": True,
            "typing_speed": 1.0,
            "chinese_seconds": 0.18,
            "english_seconds": 0.08,
            "initial_delay": 0.4,
            "segment_delay": 0.2,
            "min_delay": 0.0,
            "max_delay": 6.0,
        },
    },

    # Per-turn style guidance injected into the main model's user message.
    # Kept out of the cached system prompt so hot-reloading actually applies.
    "style_injection": {
        "enabled": True,
        "platforms": ["qq"],
        "extra": "",
    },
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
            log.error(_i18n_t("anthropomorphic_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
    return deep_merge(DEFAULT_CONFIG, user_cfg)
