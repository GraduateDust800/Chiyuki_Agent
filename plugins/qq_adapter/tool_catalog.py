"""Read-only tool catalogue for the QQ reply planner.

The planner (``decider.ReplyDecider``) must not *call* tools: it only decides
whether a message is worth answering and describes the reply direction handed
to the main agent.  Giving it the OpenAI tool schemas would turn a plain JSON
decision call into a tool-use loop, slow down every single candidate message
and break the JSON parser whenever the model emitted ``tool_calls``.

What it does need is *awareness*: "this question needs a web search", "this
image can be inspected", "the user is asking to execute something".  So we
render the tools that are actually available **right now** for this chat into
a compact, read-only block appended to the planner's system prompt.

Availability follows the exact same layers as the main model:

* the plugin is loaded/ enabled in the current configuration
  (``plugin_states``; disabled plugins have already unregistered their tools),
* the session's configuration profile allows the plugin and the tool,
* the execution mode allows the plugin / tool / tool source,
* remote plugin hosts are online.

On top of that this module keeps the block cheap: one line per tool, bounded
description length, a hard character budget and an optional allow/deny list.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

import fnmatch
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

from src.logger import get_logger
from src.session_context import bind_mode, bind_profile

log = get_logger("qq_adapter.planner_tools")

DEFAULT_TOOL_CATALOG: Dict[str, Any] = {
    # Code default is off: enabling it changes the planner prompt (and its
    # token cost) so it must be an explicit choice in config.yaml.
    "enabled": False,
    # "plugins" = only tools registered by plugins (everything in this project
    # today); "all" would also include future core tools.
    "source": "plugins",
    # Drop tools whose owning plugin is disabled in the current configuration.
    # Disabled plugins already unregister their tools, so this is a cheap
    # second line of defence (and keeps the promise explicit in one place).
    "only_enabled_plugins": True,
    # Budget: first by tool count, then by total characters.
    "max_tools": 20,
    "max_description_chars": 60,
    "max_chars": 1000,
    # Tool signature shown as ``name(arg1, arg2): description``.
    "include_parameters": True,
    # Tools matching an earlier pattern get a described line before the rest;
    # unmatched tools follow in name order and may only be listed by name.
    "priority": [],
    # fnmatch patterns matched against the tool name.
    "exclude": [],
}

_HEADER = _i18n_t("qq_adapter_452a1bbac2", "【主模型可用工具（只读清单）】")
_INTRO = (
    _i18n_t("qq_adapter_be43983bd6", "这些函数工具由当前启用的插件提供，只有随后真正回复的主模型能调用。"
    "你不能调用、不能在 JSON 里写工具调用或编造结果；"
    "只用于判断是否值得接话，以及在 direction 里建议该用哪个工具做什么，"
    "例如「先调用 web_search 搜索今天的天气再回答」。不要提清单之外的工具。")
)
_EXTRA_PREFIX = _i18n_t("qq_adapter_e42561840b", "其余可用工具：")

_WS_RE = re.compile(r"\s+")


@dataclass
class ToolCatalog:
    """Rendered catalogue plus the numbers worth logging."""

    text: str = ""
    count: int = 0
    chars: int = 0


def _as_int(value: Any, default: int, minimum: int = 0) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, number)


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(value)


def normalize_catalog_config(raw: Any) -> Dict[str, Any]:
    """Coerce a user-supplied ``decision.tool_catalog`` block into valid values."""
    cfg = dict(DEFAULT_TOOL_CATALOG)
    if isinstance(raw, bool):
        # ``tool_catalog: true`` is a convenient shorthand.
        cfg["enabled"] = raw
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if "enabled" in raw:
        cfg["enabled"] = _as_bool(raw.get("enabled"), cfg["enabled"])
    source = str(raw.get("source") or cfg["source"]).strip().lower()
    cfg["source"] = source if source in ("plugins", "all") else cfg["source"]
    if "only_enabled_plugins" in raw:
        cfg["only_enabled_plugins"] = _as_bool(
            raw.get("only_enabled_plugins"), cfg["only_enabled_plugins"])
    cfg["max_tools"] = _as_int(raw.get("max_tools"), cfg["max_tools"], 0)
    cfg["max_description_chars"] = _as_int(
        raw.get("max_description_chars"), cfg["max_description_chars"], 8)
    cfg["max_chars"] = _as_int(raw.get("max_chars"), cfg["max_chars"], 0)
    if "include_parameters" in raw:
        cfg["include_parameters"] = _as_bool(
            raw.get("include_parameters"), cfg["include_parameters"])
    exclude = raw.get("exclude")
    if isinstance(exclude, str):
        exclude = [exclude]
    if isinstance(exclude, (list, tuple, set)):
        cfg["exclude"] = [str(item).strip() for item in exclude if str(item).strip()]
    priority = raw.get("priority")
    if isinstance(priority, str):
        priority = [priority]
    if isinstance(priority, (list, tuple)):
        cfg["priority"] = [str(item).strip() for item in priority if str(item).strip()]
    return cfg


def _excluded(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def _enabled_plugin(name: Optional[str], states: Optional[Dict[str, bool]]) -> bool:
    """Whether ``name`` is enabled, when plugin states are available.

    ``states`` is ``None`` when the caller cannot provide plugin state (tests,
    bare registries) — in that case the registry itself is authoritative.
    """
    if not name or states is None:
        return True
    return bool(states.get(name, False))


def collect_tools(registry: Any, profile: Any = None, mode: Any = None,
                  cfg: Optional[Dict[str, Any]] = None,
                  plugin_states: Optional[Dict[str, bool]] = None) -> List[Any]:
    """Registered ``ToolDef`` objects available to this chat right now."""
    cfg = normalize_catalog_config(cfg)
    if not cfg["enabled"] or registry is None:
        return []
    try:
        # The registry filters by the bound profile/mode; binding here keeps
        # the planner exactly in sync with what the main model is offered.
        with bind_profile(profile), bind_mode(mode):
            tools = list(registry.iter_available())
    except Exception as exc:  # pragma: no cover - never break a decision
        log.debug(_i18n_t("qq_adapter_f26f352f81", "收集 planner 工具清单失败: %s"), exc)
        return []

    result: List[Any] = []
    seen = set()
    for tool in tools:
        name = str(getattr(tool, "name", "") or "")
        if not name or name in seen:
            continue
        owner = registry.owner_name(name) if hasattr(registry, "owner_name") else None
        if cfg["source"] == "plugins" and not owner:
            # Core tools (owner is None) are not plugin-provided.
            continue
        if not _enabled_plugin(owner, plugin_states):
            continue
        if _excluded(name, cfg["exclude"]):
            continue
        seen.add(name)
        result.append(tool)
    return result


def _one_line(text: Any, limit: int) -> str:
    line = _WS_RE.sub(" ", str(text or "")).strip()
    if limit > 0 and len(line) > limit:
        line = line[: max(1, limit - 1)].rstrip() + "…"
    return line


def _parameter_names(tool: Any, limit: int = 6) -> List[str]:
    schema = getattr(tool, "parameters", None)
    if not isinstance(schema, dict):
        return []
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return []
    names = [str(name) for name in properties.keys()]
    return names[:limit]


def _tool_line(tool: Any, cfg: Dict[str, Any]) -> str:
    name = str(getattr(tool, "name", "") or "").strip()
    signature = name
    if cfg["include_parameters"]:
        names = _parameter_names(tool)
        if names:
            signature = f"{name}({', '.join(names)})"
    description = _one_line(tool.description, cfg["max_description_chars"])
    return f"{signature}: {description}" if description else signature


def format_tool_catalog(tools: List[Any], cfg: Optional[Dict[str, Any]] = None) -> str:
    """Render the compact, deterministic (name-sorted) catalogue block."""
    cfg = normalize_catalog_config(cfg)
    if not cfg["enabled"] or not tools:
        return ""

    # Deterministic order: high-value tools (``priority`` patterns) first, then
    # by name. Stable output keeps the planner prompt byte-identical between
    # calls when nothing changed, which is what makes prefix caching work.
    patterns = list(cfg.get("priority") or [])

    def _rank(tool: Any) -> tuple:
        name = str(getattr(tool, "name", ""))
        for index, pattern in enumerate(patterns):
            if fnmatch.fnmatchcase(name, pattern):
                return (index, name)
        return (len(patterns), name)

    ordered = sorted(tools, key=_rank)
    max_tools = int(cfg["max_tools"])
    budget = int(cfg["max_chars"])

    lines = [_HEADER, _INTRO]
    used = sum(len(line) + 1 for line in lines)
    shown = 0
    rest: List[Any] = []

    for index, tool in enumerate(ordered):
        if max_tools and shown >= max_tools:
            rest = ordered[index:]
            break
        line = "- " + _tool_line(tool, cfg)
        if budget and used + len(line) + 1 > budget:
            rest = ordered[index:]
            break
        lines.append(line)
        used += len(line) + 1
        shown += 1

    if rest and (not budget or used < budget):
        room = (budget - used - 1) if budget else 0
        if not budget or room > len(_EXTRA_PREFIX) + 4:
            names = "、".join(str(getattr(t, "name", "")) for t in rest)
            if budget and len(_EXTRA_PREFIX) + len(names) > room:
                names = names[: max(1, room - len(_EXTRA_PREFIX) - 1)].rstrip() + "…"
            lines.append(_EXTRA_PREFIX + names)

    return "\n".join(lines)


def build_tool_catalog(registry: Any, profile: Any = None, mode: Any = None,
                       cfg: Optional[Dict[str, Any]] = None,
                       plugin_states: Optional[Dict[str, bool]] = None) -> ToolCatalog:
    """Collect + render in one step. Never raises."""
    cfg = normalize_catalog_config(cfg)
    if not cfg["enabled"]:
        return ToolCatalog()
    try:
        tools = collect_tools(registry, profile, mode, cfg, plugin_states)
        text = format_tool_catalog(tools, cfg)
    except Exception as exc:  # pragma: no cover - never break a decision
        log.debug(_i18n_t("qq_adapter_958f3601a9", "构建 planner 工具清单失败: %s"), exc)
        return ToolCatalog()
    return ToolCatalog(text=text, count=len(tools), chars=len(text))
