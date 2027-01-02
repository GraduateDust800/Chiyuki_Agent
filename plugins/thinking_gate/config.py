"""Configuration for the ``thinking_gate`` plugin.

The plugin has its own file at ``plugins/config/thinking_gate/config.yaml``
(auto-generated from ``config.schema.yaml`` on first start). The core master
switch and the core-side param candidates live in ``config.json`` under
``deep_thinking``; the plugin-side list is read first, then the core list is
appended as a fallback when ``auto_fallback`` is on.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("thinking_gate")

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("thinking_gate")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "thinking_gate" / "config.yaml"


DEFAULT_CONFIG: Dict[str, Any] = {
    # 深度思考可开关（插件侧）。核心 config.json 的 deep_thinking.enabled
    # 也必须为 true，两个开关同时打开才会启用判定。
    "enabled": True,
    "debug": False,
    # 每次决策都在 INFO 日志里打印来源、理由、耗时和注入参数（默认开启）。
    "log_decisions": True,
    # 额外打印判定模型返回的原始 JSON 全文。
    "log_raw_response": False,

    # ------------------------------------------------------------ classifier
    "classifier": {
        # 留空复用 config.json 的 summary_model（base_url / api_key / model）。
        "base_url": "",
        "api_key": "",
        "model": "",
        "timeout": 15.0,
        "temperature": 0.0,
        "max_tokens": 160,
        # 判定模型自己是否先思考。默认关闭：判定要快，而且部分端点不接受该字段。
        "thinking": False,
        # 送入判定模型的消息最大字符数。
        "max_input_chars": 4000,
        # 附带最近多少条对话作为背景（0 = 只看当前消息）。
        "history_messages": 4,
        # 同一会话同一问题的判定缓存时间（秒）。0 = 不缓存。
        "cache_seconds": 30,
        # 留空使用内置提示词。写自定义提示词时必须要求模型只返回 JSON。
        "prompt": "",
    },

    # 短于该长度的消息直接判定为「不需要思考」，不调用判定模型。
    "min_chars": 0,
    # 命中任一正则/子串时直接启用（跳过判定模型）。
    "always_think_patterns": [],
    # 命中任一正则/子串时直接跳过思考（跳过判定模型）。
    "never_think_patterns": [],

    # 判定失败时的策略：disabled / enabled / inherit。
    # disabled 最符合本插件的目标（简单问题不思考），且不会让失败的判定变成
    # 「每条消息都思考」。
    "on_error": "disabled",
    # 判定为「不需要思考」时，是否显式写入关闭参数。false = 沿用主模型原设置。
    "disable_when_not_needed": True,

    # --------------------------------------------------------- thinking params
    # 判定需要思考时写入请求体的参数候选，按顺序尝试。
    # 推荐在这里写上自己平台支持的写法；留空时使用内置候选。
    # 值为 None 表示从请求体中删除该键（例如关掉主配置里的 reasoning_effort）。
    "thinking_params": [
        {"thinking": {"type": "enabled"}, "reasoning_effort": "high"},
        {"enable_thinking": True},
        {"chat_template_kwargs": {"enable_thinking": True}},
        {"reasoning_effort": "high"},
    ],
    # 判定不需要思考时写入的关闭参数候选。
    "disable_params": [
        {"thinking": {"type": "disabled"}, "reasoning_effort": None},
        {"enable_thinking": False},
    ],

    # 配置里的候选被平台拒绝后，是否继续尝试核心配置 / 内置候选作为兜底。
    "auto_fallback": True,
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
            log.error(_i18n_t("thinking_gate_cfg_read_failed",
                              "读取 thinking_gate 配置失败 {0}: {1}",
                              cfg_path, exc))
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    # The WebUI-only presentation block must never reach the plugin logic.
    user_cfg.pop("config_ui", None)
    return _deep_merge(DEFAULT_CONFIG, user_cfg)


def as_bool(value: Any, default: bool = False) -> bool:
    """Coerce YAML/JSON booleans (including ``"true"`` strings)."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}
    return bool(value)
