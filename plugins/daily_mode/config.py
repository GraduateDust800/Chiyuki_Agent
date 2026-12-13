"""``daily_mode`` plugin config.

The config lives in ``plugins/config/daily_mode/config.yaml`` and is
auto-generated from ``config.schema.yaml`` on first start (delete the file and
the next start writes a fresh default again). Every value also has an in-code
default here, so a missing / broken file -- or a headless test -- still
registers a working 「日常」 mode.

What is editable without touching code:

* ``plugins`` / ``tool_plugins`` -- the mode's allowlists.  Leaving a list
  empty means "use the built-in default", so a half-written config never locks
  the mode out of its chat plugins.
* ``extra_plugins`` / ``extra_tool_plugins`` -- appended after the resolved
  list, handy for adding one plugin without copying the whole default.

Remember that a mode gates *hooks* too, not just tools: the ``tts`` plugin is in
the default list because its "auto speak every reply" path runs on
``message:after`` / ``qq:reply_sent``.  Drop ``tts`` here and daily mode simply
stops speaking.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("daily_mode")

import copy
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from src.logger import get_logger

log = get_logger("daily_mode")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]

#: ``plugins/config/<dir>/config.yaml``; ``config_dir`` in the schema can rename it.
CONFIG_DIR = "daily_mode"
CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / CONFIG_DIR / "config.yaml"

# Plugins allowed to run in daily mode. They only contribute chat-side
# context/behaviour (current time, long-term memory, learned preferences,
# anthropomorphic style, stickers, voice transcription, QQ delivery, spoken
# replies) or grounding tools (search / MCP). Add a plugin here if it is safe
# for pure chat; everything not listed is hidden by the mode.
DEFAULT_PLUGINS: List[str] = [
    "Time",
    "long_term_memory",
    "self_learning",
    "anthropomorphic",
    "stickers",
    "silent_treatment",
    "voice_recognition",
    # Spoken replies: ``tts`` is gated by the mode like every other capability,
    # and its hooks are what turn ``每条回复自动朗读`` on.  Without it here the
    # auto-speech path never runs in daily / companion mode.
    "tts",
    "qq_adapter",
    # The WebUI plugin contributes chat-only guidance (the [SPLIT] multi-bubble
    # marker) through ``message:context_injections``; it has no task tools.
    "web_ui",
    # Keep long chats compactable; its workspace-digest system injection is
    # disabled below by ``system_injections=False``.
    "context_compactor",
    # Request-param policy only (no tools, no prompt injection): it may turn
    # deep thinking on/off per message even in pure-chat mode.
    "thinking_gate",
    # Grounding: web search, image search, page reading and MCP tools.
    "web_search",
    "web_images",
    "fetch_url",
    "mcp_bridge",
    "admin",
    "image_gen",
    "knowledge_base",
    # 只注册 /status 之类管理员命令，不提供任何任务工具；方便在陪聊时查看运行状态。
    "system_status",
]

# Only tools owned by these plugins are exposed. This keeps web search / MCP
# (whose tool names are dynamic) available while hiding memory management,
# sticker management, file/code/system tools, etc.
DEFAULT_TOOL_PLUGINS: List[str] = [
    "web_search",
    "web_images",
    "fetch_url",
    "mcp_bridge",
    "qq_adapter",
    "silent_treatment",
    "image_gen",
    "knowledge_base",
]

DEFAULT_ALIASES: List[str] = ["chat", "角色扮演", "日常聊天"]  # i18n: keep

DEFAULT_CONFIG: Dict[str, Any] = {
    # 插件总开关：false 时不注册「日常」模式（重载插件后生效）。
    "enabled": True,
    # 模式白名单（留空 = 使用上面的内置默认）。
    "plugins": list(DEFAULT_PLUGINS),
    # 在最终插件列表后追加的插件，不用重抄整份白名单。
    "extra_plugins": [],
    # 只暴露这些插件的工具（留空 = 内置默认；写成 null = 不限制来源）。
    "tool_plugins": list(DEFAULT_TOOL_PLUGINS),
    "extra_tool_plugins": [],
    # 模式行为开关，语义与 ``src/modes.py`` 的 Mode 字段一致。
    "inline_tools": True,
    "persona_only": True,
    "system_injections": False,
    "guidance_injections": True,
    # 纯聊天模式默认关闭流式传输，等整条回复收完再分段 / 显示表情。
    "streaming": False,
    "aliases": list(DEFAULT_ALIASES),
    # 追加在模式提示词后面的自定义说明（留空 = 只用内置提示词）。
    "prompt_append": "",
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def names(value: Any) -> List[str]:
    """Normalise a YAML list of plugin names: str-ify, strip, de-dupe."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    result: List[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def as_bool(value: Any, default: bool = False) -> bool:
    """Coerce YAML/JSON booleans (including ``"false"`` strings)."""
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
            log.error("failed to read daily_mode config %s: %s", cfg_path, exc)
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    # Presentation only: the WebUI block must never reach plugin logic.
    user_cfg.pop("config_ui", None)
    return _deep_merge(DEFAULT_CONFIG, user_cfg)


def resolve_plugins(config: Dict[str, Any]) -> List[str]:
    """The final plugin allowlist for the mode."""
    base = names((config or {}).get("plugins")) or list(DEFAULT_PLUGINS)
    for extra in names((config or {}).get("extra_plugins")):
        if extra not in base:
            base.append(extra)
    return base


def resolve_tool_plugins(config: Dict[str, Any]) -> Optional[List[str]]:
    """The final tool-owner allowlist (``None`` = every plugin)."""
    raw = (config or {}).get("tool_plugins", DEFAULT_TOOL_PLUGINS)
    if raw is None:
        base: Optional[List[str]] = None
    else:
        base = names(raw) or list(DEFAULT_TOOL_PLUGINS)
    if base is None:
        base = []
    else:
        base = list(base)
    for extra in names((config or {}).get("extra_tool_plugins")):
        if extra not in base:
            base.append(extra)
    return base


def resolve_aliases(config: Dict[str, Any]) -> List[str]:
    return names((config or {}).get("aliases")) or list(DEFAULT_ALIASES)


def config_path() -> Path:
    """Public accessor (the WebUI / CLI may want to print it)."""
    return CONFIG_PATH
