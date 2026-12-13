"""``waifu_mode`` plugin config.

The file lives in ``plugins/config/waifu_mode/config.yaml`` and is
auto-generated from ``config.schema.yaml`` on first start. Runtime behaviour
(sleep schedule, proactive interval, templates, targets) is *not* here -- that
is user data in ``data/plugin_data/waifu_mode/settings.json``. This file only
describes which plugins/tools the 「陪伴」 mode may use and how it registers.

``inherit_daily: true`` (the default) means the companion mode reuses the plugin
and tool allowlists of 「日常」(``plugins/config/daily_mode/config.yaml``) and
then appends its own additions -- so a plugin added for daily chat is available
while companioning too, and there is only one list to keep tidy. Set it to
``false`` to give companion mode a completely separate whitelist.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("waifu_mode")

import copy
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.logger import get_logger

log = get_logger("waifu_mode")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "waifu_mode" / "config.yaml"

DEFAULT_ALIASES: List[str] = ["waifu", "陪伴模式"]  # i18n: keep

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    # 继承「日常」模式的插件 / 工具白名单，再追加下面的 extra_*。
    "inherit_daily": True,
    # inherit_daily: false 时的独立白名单（留空 = 用日常模式的内置默认）。
    "plugins": [],
    "extra_plugins": [],
    "tool_plugins": [],
    "extra_tool_plugins": [],
    # 模式行为开关，语义同 src/modes.py 的 Mode 字段。
    "inline_tools": True,
    "persona_only": True,
    "system_injections": False,
    "guidance_injections": True,
    # 陪伴模式与日常模式一样，默认关闭流式传输。
    "streaming": False,
    "aliases": list(DEFAULT_ALIASES),
    # 追加在模式提示词后面的补充说明（留空 = 只用内置提示词）。
    "prompt_append": "",
    # 主动消息的「接续」策略：把最近的真实对话一起送给模型，并检查生成
    # 结果是不是只有一句泛泛的寒暄（那会让对话看起来被重置了）。
    "continuation": {
        "context_messages": 20,
        "context_chars": 4000,
        "idle_minutes": 10,
        "avoid_generic_greeting": True,
        "generic_retry": 1,
        "generic_fallback": "skip",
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


def _daily_module():
    """The ``plugins.daily_mode.config`` module, or ``None`` if unavailable."""
    try:
        from plugins.daily_mode import config as daily_config
    except Exception:  # pragma: no cover - daily_mode is a hard dependency
        log.warning("cannot import the daily_mode config module; "
                    "waifu_mode falls back to its built-in defaults")
        return None
    return daily_config


def _names(value: Any) -> List[str]:
    module = _daily_module()
    if module is not None:
        return module.names(value)
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(item).strip() for item in value if str(item or "").strip()]


def as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}
    return bool(value)


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    """Defaults merged with the user file -- what the plugin actually uses."""
    cfg_path = Path(path) if path else CONFIG_PATH
    user_cfg: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            import yaml
            with open(cfg_path, "r", encoding="utf-8") as fh:
                user_cfg = yaml.safe_load(fh) or {}
        except Exception as exc:  # pragma: no cover - config is best effort
            log.error("failed to read waifu_mode config %s: %s", cfg_path, exc)
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    user_cfg.pop("config_ui", None)
    return _deep_merge(DEFAULT_CONFIG, user_cfg)


_CACHE_LOCK = threading.Lock()
_CACHE: Dict[str, Any] = {"key": None, "config": None}


def load_config_cached(path: Optional[Path] = None) -> Dict[str, Any]:
    """``load_config`` memoised until the file changes on disk.

    The companion scheduler asks for the continuation policy every few seconds;
    re-parsing YAML each time is wasteful, but an edited config should still
    apply without a restart, so the cache key is the file's mtime/size.
    """
    cfg_path = Path(path) if path else CONFIG_PATH
    try:
        stat = cfg_path.stat()
        key = (str(cfg_path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        key = (str(cfg_path), None, None)
    with _CACHE_LOCK:
        if _CACHE.get("key") == key and isinstance(_CACHE.get("config"), dict):
            return copy.deepcopy(_CACHE["config"])
    config = load_config(cfg_path)
    with _CACHE_LOCK:
        _CACHE["key"] = key
        _CACHE["config"] = config
    return copy.deepcopy(config)


def daily_config() -> Dict[str, Any]:
    """The effective 「日常」 config (empty dict when it cannot be read)."""
    module = _daily_module()
    if module is None:
        return {}
    try:
        return module.load_config()
    except Exception:  # pragma: no cover - defensive
        return {}


def resolve_plugins(config: Dict[str, Any]) -> List[str]:
    """Plugin allowlist for companion mode, ``waifu_mode`` itself included."""
    config = config or {}
    module = _daily_module()
    inherit = as_bool(config.get("inherit_daily"), True)
    if inherit and module is not None:
        base = module.resolve_plugins(daily_config())
    elif module is not None:
        base = _names(config.get("plugins")) or list(module.DEFAULT_PLUGINS)
    else:
        base = _names(config.get("plugins"))
    result = list(base)
    for name in _names(config.get("extra_plugins")):
        if name not in result:
            result.append(name)
    # The mode owns the companion tool and its hooks: always allowed.
    if "waifu_mode" not in result:
        result.append("waifu_mode")
    return result


def resolve_tool_plugins(config: Dict[str, Any]) -> Optional[List[str]]:
    """Tool-owner allowlist for companion mode (``None`` = every plugin)."""
    config = config or {}
    module = _daily_module()
    inherit = as_bool(config.get("inherit_daily"), True)
    base: Optional[List[str]]
    if inherit and module is not None:
        base = module.resolve_tool_plugins(daily_config())
    else:
        raw = config.get("tool_plugins")
        if raw is None:
            base = None
        else:
            base = _names(raw) or (
                list(module.DEFAULT_TOOL_PLUGINS) if module is not None else [])
    result: List[str] = list(base or [])
    for name in _names(config.get("extra_tool_plugins")):
        if name not in result:
            result.append(name)
    if "waifu_mode" not in result:
        result.append("waifu_mode")
    return result


def resolve_aliases(config: Dict[str, Any]) -> List[str]:
    return _names((config or {}).get("aliases")) or list(DEFAULT_ALIASES)
