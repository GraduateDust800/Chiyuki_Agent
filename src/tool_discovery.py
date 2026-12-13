"""Deferred tool discovery (Cherry Studio style, with load-on-match).

Sending every tool's full JSON schema on every request is the single largest
fixed cost of an agent turn, and most tools are irrelevant to most messages.
This project follows Cherry Studio's deferred-exposition model
(``src/main/ai/tools/adapters/aiSdk/exposition``), adapted to a loading
runtime:

* :mod:`src.tool_exposition` decides which tools are *deferred*: a token
  budget (10% of the context window), a minimum pool size and the static cost
  of the meta tools -- not a hand-tuned count;
* the request only advertises the inline set (``ToolRegistry.iter_exposed``);
* the system prompt carries a "Deferred tools" section (plain Markdown: how
  discovery works plus an inventory of the deferred owners, Cherry's
  ``deferredTools.ts``);
* ``load_tools`` matches *only* deferred entries, grouped by owner, and
  loads the best matches (Cherry's ``toolSearch.ts``). A hit is **loaded**:
  the next request advertises it directly, which is the behaviour this project
  keeps from its earlier implementation (and Cherry's Pi-durable runtime:
  ``deferred: true`` + ``tool_search``).

A tool the model already loaded or called is never deferred again. The state is
per conversation; ``/clear`` empties it, and frontends that persist sessions
(QQ, WebUI) also persist the loaded set so a restart does not re-teach the
model yesterday's tool list.

``config.json``::

    "tools": {
      "progressive": {
        "enabled": true,
        "index_style": "groups",       // groups | namespaces | names
        "always_include": [],
        "max_index_tools": 60,
        "max_index_description_chars": 80,
        "max_index_chars": 4000,
        "include_parameters": false,
        "max_search_results": 6,
        "max_active_tools": 24,
        "search_schema": false,        // verbose search results by default
        "defer": {
          "strategy": "auto",          // auto | all | none
          "context_window": 32000,
          "threshold_pct": 10,
          "min_pool_tools": 5,
          "meta_overhead_tokens": 500,
          "min_total_tools": 0,
          "never_defer": [],
          "always_defer": [],
          "defer_owners": []
        }
      }
    }

``enabled: false`` restores the classic behaviour (every available tool is
advertised up front). ``defer.strategy: "all"`` keeps the old "hide everything
except ``load_tools``" behaviour regardless of the token budget.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .logger import get_logger
from .session_context import get_active_session
from .tool_exposition import DEFAULT_DEFER, normalize_defer
from .tools import ToolDef

log = get_logger("tool_discovery")

# The meta tool the model calls to pull deferred tools into its list. It does
# not merely *search*: a match is loaded for the next round, so the verb is the
# outcome, not the lookup -- and ``search`` also read like web search to the
# model. ``SEARCH_TOOL_NAME`` stays as a deprecated alias for old imports.
TOOL_LOADER_NAME = "load_tools"
SEARCH_TOOL_NAME = TOOL_LOADER_NAME

INDEX_STYLES = ("groups", "namespaces", "names")

DEFAULT_DISCLOSURE: Dict[str, Any] = {
    "enabled": True,
    "always_include": [],
    "max_index_tools": 60,
    "max_index_description_chars": 80,
    "max_index_chars": 4000,
    "include_parameters": False,
    "max_search_results": 6,
    "max_active_tools": 24,
    # ``groups``: deferred tools grouped by owner (Cherry's structure, but with
    # names + one-line descriptions so the model knows what exists).
    # ``namespaces``: Cherry's exact prompt shape -- namespace + count only, the
    # model browses with ``load_tools``. ``names``: the legacy flat list.
    "index_style": "groups",
    # When false a search hit returns the signature only; the full schema is
    # already loaded into the next request's ``tools`` list. ``verbose: true``
    # on the call (or an unbound session) includes parameter details anyway.
    "search_schema": False,
    "defer": {**DEFAULT_DEFER,
              "never_defer": [], "always_defer": [], "defer_owners": []},
}

_MAX_INDEX_PARAMS = 6
_MAX_SEARCH_DESCRIPTION = 200
_MAX_PARAM_DESCRIPTION = 100
_NESTED_KEYS = ("progressive", "disclosure", "on_demand", "on_demand_loading")


# --------------------------------------------------------------- config


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on", "enable", "enabled"):
            return True
        if text in ("0", "false", "no", "off", "disable", "disabled"):
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _as_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def _as_patterns(value: Any) -> List[str]:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(part).strip() for part in value if str(part).strip()]
    return []


def normalize_disclosure(raw: Any = None) -> Dict[str, Any]:
    """Return a complete, clamped configuration for on-demand loading."""
    cfg = {**DEFAULT_DISCLOSURE, "always_include": [],
           "defer": dict(DEFAULT_DEFER)}
    if raw is None:
        return cfg
    if isinstance(raw, bool):
        cfg["enabled"] = raw
        return cfg
    if not isinstance(raw, dict):
        return cfg

    data: Dict[str, Any] = raw
    for key in _NESTED_KEYS:
        nested = raw.get(key)
        if isinstance(nested, dict):
            data = dict(nested)
            # ``{"enabled": false, "progressive": {...}}``: the outer switch
            # still wins so a single line can turn the whole feature off.
            if "enabled" in raw:
                data["enabled"] = raw["enabled"]
            break

    cfg["enabled"] = _as_bool(data.get("enabled"), cfg["enabled"])
    cfg["always_include"] = _as_patterns(data.get("always_include"))
    cfg["max_index_tools"] = _as_int(
        data.get("max_index_tools"), cfg["max_index_tools"], 0, 1000)
    cfg["max_index_description_chars"] = _as_int(
        data.get("max_index_description_chars"),
        cfg["max_index_description_chars"], 8, 1000)
    cfg["max_index_chars"] = _as_int(
        data.get("max_index_chars"), cfg["max_index_chars"], 0, 20000)
    cfg["include_parameters"] = _as_bool(
        data.get("include_parameters"), cfg["include_parameters"])
    cfg["max_search_results"] = _as_int(
        data.get("max_search_results"), cfg["max_search_results"], 1, 20)
    cfg["max_active_tools"] = _as_int(
        data.get("max_active_tools"), cfg["max_active_tools"], 1, 200)
    style = str(data.get("index_style") or "").strip().lower()
    if style in INDEX_STYLES:
        cfg["index_style"] = style
    cfg["search_schema"] = _as_bool(
        data.get("search_schema"), cfg["search_schema"])
    # ``tools.progressive.defer``; a bare ``"defer": true/false`` also works.
    defer_raw = data.get("defer")
    if defer_raw is None:
        # Legacy flat keys: ``{"defer_strategy": "all"}``.
        legacy = data.get("defer_strategy")
        if legacy is not None:
            defer_raw = {"strategy": legacy}
    cfg["defer"] = normalize_defer(defer_raw)
    return cfg


# --------------------------------------------------------------- formatting


def _one_line(text: Any, limit: int) -> str:
    flat = " ".join(str(text or "").split())
    if limit and len(flat) > limit:
        return flat[: max(1, limit - 1)].rstrip() + "…"
    return flat


def _properties(tool: ToolDef) -> Dict[str, Any]:
    params = tool.parameters if isinstance(tool.parameters, dict) else {}
    props = params.get("properties")
    return props if isinstance(props, dict) else {}


def _required_names(tool: ToolDef) -> set:
    params = tool.parameters if isinstance(tool.parameters, dict) else {}
    required = params.get("required")
    if not isinstance(required, (list, tuple, set)):
        return set()
    return {str(name) for name in required}


def tool_signature(tool: ToolDef, include_types: bool = False,
                   max_params: int = _MAX_INDEX_PARAMS) -> str:
    """``name(a, b?, c: string)`` -- a compact call signature.

    ``?`` marks an optional parameter; ``*`` marks a required one when types are
    shown. Parameter *names* are enough for the prompt index (the real schema
    arrives by loading the tool), while the search result shows types too.
    """
    props = _properties(tool)
    required = _required_names(tool)
    parts: List[str] = []
    for name, spec in props.items():
        if max_params and len(parts) >= max_params:
            parts.append("…")
            break
        label = str(name)
        if include_types:
            spec = spec if isinstance(spec, dict) else {}
            type_name = spec.get("type") or "any"
            if isinstance(type_name, (list, tuple)):
                type_name = "|".join(str(item) for item in type_name)
            mark = "" if label in required else "?"
            label = f"{label}{mark}: {type_name}"
        else:
            label = f"{label}{'' if label in required else '?'}"
        parts.append(label)
    return f"{tool.name}({', '.join(parts)})" if parts else tool.name


def _owner_label(name: str, owner_of: Optional[Any]) -> Optional[str]:
    if owner_of is None:
        return None
    try:
        return owner_of(name) or None
    except Exception:
        return None


def _grouped(tools: Sequence[ToolDef], owner_of: Optional[Any],
             ) -> List[Tuple[str, List[ToolDef]]]:
    """Deferred tools grouped by owner (= Cherry's namespace), stable order."""
    groups: Dict[str, List[ToolDef]] = {}
    for tool in sorted(tools, key=lambda item: item.name):
        if tool.meta:
            continue
        label = _owner_label(tool.name, owner_of) or "core"
        groups.setdefault(label, []).append(tool)
    return sorted(groups.items(), key=lambda item: item[0].lower())


def format_tool_index(tools: Sequence[ToolDef], cfg: Optional[Dict[str, Any]] = None,
                      ) -> str:
    """Bullet lines for the system-prompt index (budgeted, alphabetical)."""
    cfg = cfg or DEFAULT_DISCLOSURE
    max_tools = int(cfg.get("max_index_tools") or 0)
    desc_limit = int(cfg.get("max_index_description_chars") or 0)
    max_chars = int(cfg.get("max_index_chars") or 0)
    include_params = bool(cfg.get("include_parameters"))

    lines: List[str] = []
    used = 0
    remaining: List[str] = []
    for tool in sorted((t for t in tools if not t.meta), key=lambda t: t.name):
        if max_tools and len(lines) >= max_tools:
            remaining.append(tool.name)
            continue
        signature = tool_signature(tool, include_types=include_params)
        desc = _one_line(tool.description, desc_limit)
        line = f"- {signature}: {desc}" if desc else f"- {signature}"
        if max_chars and used + len(line) + 1 > max_chars:
            remaining.append(tool.name)
            continue
        lines.append(line)
        used += len(line) + 1

    if remaining:
        tail = ("Other enabled tools (load one with `load_tools` by name): "
                + ", ".join(remaining))
        if not max_chars or used + len(tail) + 1 <= max_chars:
            lines.append(tail)
        elif lines:
            lines.append("Other enabled tools are listed by `load_tools`.")
    return "\n".join(lines)


# The block is plain Markdown on purpose. Chat clients (the WebUI first) render
# the system prompt as Markdown, and a line that *starts* with a custom tag such
# as ``<deferred-tools>`` opens an HTML block: the renderer swallows the tag and
# collapses every newline inside it, so the whole inventory arrives as one
# unreadable paragraph. Markdown renders correctly and stays readable as raw
# text, which is also what the model is given.
_USAGE_BLOCK = (
    "- `load_tools({ queries?, namespace?, verbose? })` — load tools that are "
    "not in your tool list. Pass one or more tool names or keyword phrases as "
    "a **list** in `queries` (e.g. `[\"read_file\", \"browser automation\"]`); "
    "this is tool discovery, NOT web search. Omit `queries` to browse "
    "everything; pass `verbose: true` to include full parameter schemas.\n"
    "- A matched tool is loaded automatically: it becomes callable directly "
    "on your next step. Do not guess parameters before loading a tool, and "
    "never invent a tool name or a result.\n"
)

_LOADING_RULE = (
    "Some tools are not loaded inline. Only the tools present in your current "
    "tool list can be called directly.\n\n"
    + _USAGE_BLOCK
    + "\nDeferred tools, grouped by plugin owner:\n\n"
)


def _render_namespaces(groups: Sequence[Tuple[str, List[ToolDef]]]) -> str:
    lines = [
        f"- **{label}** ({len(items)} tool{'' if len(items) == 1 else 's'})"
        for label, items in groups
    ]
    return "\n".join(lines)


def _render_groups(groups: Sequence[Tuple[str, List[ToolDef]]],
                   cfg: Dict[str, Any]) -> str:
    max_tools = int(cfg.get("max_index_tools") or 0)
    desc_limit = int(cfg.get("max_index_description_chars") or 0)
    max_chars = int(cfg.get("max_index_chars") or 0)
    include_params = bool(cfg.get("include_parameters"))

    body: List[str] = []
    used = 0
    listed = 0
    skipped: List[str] = []
    for label, items in groups:
        rendered: List[str] = []
        for tool in items:
            if max_tools and listed >= max_tools:
                skipped.append(tool.name)
                continue
            signature = tool_signature(tool, include_types=include_params)
            desc = _one_line(tool.description, desc_limit)
            line = f"- {signature}: {desc}" if desc else f"- {signature}"
            if max_chars and used + len(line) + 1 > max_chars:
                skipped.append(tool.name)
                continue
            rendered.append(line)
            used += len(line) + 1
            listed += 1
        if rendered:
            heading = f"**{label}** ({len(items)} tool{'' if len(items) == 1 else 's'})"
            if body:
                body.append("")
            body.append(heading)
            body.extend(rendered)
            used += len(heading) + 1
    if skipped:
        if body:
            body.append("")
        tail = "Other deferred tools: " + ", ".join(skipped)
        if not max_chars or used + len(tail) + 1 <= max_chars:
            body.append(tail)
        else:
            body.append("Other deferred tools are listed by `load_tools`.")
    return "\n".join(body)


def build_tool_section(tools: Sequence[ToolDef], cfg: Optional[Dict[str, Any]] = None,
                       persona_only: bool = False,
                       owner_of: Optional[Any] = None) -> str:
    """The deferred-tools block appended to the main system prompt.

    ``tools`` must be the *deferred* set (:meth:`ToolRegistry.iter_deferred`).
    An empty set renders nothing: the request already carries every tool, so a
    section listing them would be pure duplication (Cherry does the same by
    only adding the block when ``tool_search`` is in the tool set).
    """
    cfg = cfg or DEFAULT_DISCLOSURE
    if not cfg.get("enabled"):
        return ""
    deferred = [tool for tool in tools if not tool.meta]
    if not deferred:
        return ""

    groups = _grouped(deferred, owner_of)
    if not groups:
        return ""
    style = str(cfg.get("index_style") or "groups")
    if style == "namespaces":
        body = _render_namespaces(groups)
    elif style == "names":
        body = format_tool_index(deferred, cfg)
    else:
        body = _render_groups(groups, cfg)
    if not body:
        return ""

    if persona_only:
        header = (
            "## Internal tools\n\n"
            "Keep this list to yourself: never mention tools, loading or this "
            "list to the user.\n\n"
        )
    else:
        header = "## Deferred tools\n\n"
    return header + _LOADING_RULE + body + "\n"


def _render_parameters(tool: ToolDef) -> List[str]:
    props = _properties(tool)
    required = _required_names(tool)
    if not props:
        return ["  (no parameters)"]
    lines: List[str] = []
    for name, spec in props.items():
        spec = spec if isinstance(spec, dict) else {}
        type_name = spec.get("type") or "any"
        if isinstance(type_name, (list, tuple)):
            type_name = "|".join(str(item) for item in type_name)
        flags = ["required"] if name in required else ["optional"]
        if "default" in spec:
            try:
                flags.append("default=" + json.dumps(spec["default"],
                                                     ensure_ascii=False))
            except Exception:
                flags.append("default=" + str(spec["default"]))
        line = f"  - {name} ({type_name}; {', '.join(flags)})"
        desc = _one_line(spec.get("description"), _MAX_PARAM_DESCRIPTION)
        if desc:
            line += f": {desc}"
        lines.append(line)
    return lines


def format_load_result(registry: Any, matches: Sequence[ToolDef],
                       activated: Sequence[str], session_bound: bool = True,
                       verbose: bool = False,
                       ) -> str:
    """Tool details returned to the model after ``load_tools``.

    Cherry renders the hit list as ``namespace`` + indented ``- name —
    description`` lines (``formatSearchForModel``); the parameter block is only
    included when the model asked for it (``verbose``) or when there is no
    session to load the tool into for the next step.
    """
    lines: List[str] = []
    activated = list(activated or [])
    if activated:
        lines.append("Loaded for the next step: " + ", ".join(activated) + ".")
        lines.append("Their full parameter schema is now in your tool list; "
                     "call them directly on your next step.")
    elif not session_bound:
        lines.append("Tool details are below, but there is no active "
                     "conversation to remember the selection: call the tool "
                     "directly with these parameters in this same step.")
    else:
        lines.append("No tool was loaded.")
    lines.append("")

    show_schema = bool(verbose) or not session_bound
    groups: Dict[str, List[ToolDef]] = {}
    for tool in matches:
        label = _owner_label(tool.name, getattr(registry, "owner_name", None)) or "core"
        groups.setdefault(label, []).append(tool)
    for label in sorted(groups, key=str.lower):
        lines.append(label)
        for tool in groups[label]:
            lines.append(
                f"  - {tool_signature(tool, include_types=True)}"
                f" — {_one_line(tool.description, _MAX_SEARCH_DESCRIPTION)}")
            if show_schema:
                lines.extend(_render_parameters(tool))
    lines.append("")
    lines.append("If these are not the tools you need, call `load_tools` "
                 "again with other keywords.")
    return "\n".join(lines)


# ----------------------------------------------------------------- search


def _terms(query: str) -> List[str]:
    return [part for part in re.split(r"[\s,，;；、/|]+", query.strip()) if part]


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= char <= "\u9fff" for char in text)


def score_tool(tool: ToolDef, query: str, owner: Optional[str] = None) -> int:
    """Relevance of ``tool`` for ``query``; 0 means "no match"."""
    q = str(query or "").strip().lower()
    if not q:
        return 0
    name = tool.name.lower()
    desc = " ".join(str(tool.description or "").lower().split())
    owner_l = str(owner or "").lower()

    if q == name:
        return 1000
    score = 0
    if q in name:
        score = max(score, 200 - max(0, len(name) - len(q)))
    if q in desc:
        score = max(score, 120)
    if owner_l and q in owner_l:
        score = max(score, 60)

    for term in _terms(q):
        if term == name:
            score += 200
        elif term in name:
            score += 50
        elif term in desc:
            score += 20
        elif owner_l and term in owner_l:
            score += 10

    # Chinese queries like "搜一下天气" have no whitespace to split on. Matching
    # character bigrams against the description keeps them useful without a
    # tokenizer (searching is cheap; a wrong match is corrected by the model).
    if score == 0 and _has_cjk(q):
        grams = {q[i:i + 2] for i in range(len(q) - 1)}
        hits = sum(1 for gram in grams if gram in name or gram in desc)
        score += min(hits, 4) * 10
    return score


def _exposure(registry: Any) -> Tuple[List[ToolDef], List[ToolDef]]:
    """``(inline, deferred)`` for the current request scope."""
    splitter = getattr(registry, "exposed_and_deferred", None)
    if callable(splitter):
        try:
            inline, deferred = splitter()
            return [tool for tool in inline if not tool.meta], list(deferred)
        except Exception:
            log.exception(_i18n_t("tool_discovery_4aadd744ee", "计算延迟工具集合失败"))
    try:
        tools = [tool for tool in registry.iter_searchable()]
    except Exception:
        log.exception(_i18n_t("tool_discovery_290ffa9395", "列举可搜索工具失败"))
        tools = []
    return tools, []


def _coerce_queries(value: Any) -> List[str]:
    """Normalise the ``queries`` argument to a list of distinct strings.

    The tool schema advertises an array, but models (and old callers) still
    send a bare string now and then, so both shapes are accepted.
    """
    if value is None:
        return []
    if isinstance(value, str):
        items: List[Any] = [value]
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(value, key=str) if isinstance(value, (set, frozenset)) \
            else list(value)
    else:
        items = [value]
    queries: List[str] = []
    for item in items:
        text = str(item).strip()
        if text and text not in queries:
            queries.append(text)
    return queries


def _matches_namespace(tool: ToolDef, namespace: str, registry: Any) -> bool:
    if not namespace:
        return True
    owner = _owner_label(tool.name, getattr(registry, "owner_name", None)) or "core"
    return namespace.strip().lower() == owner.lower()


def _format_browse(registry: Any, deferred: Sequence[ToolDef], namespace: str,
                   cfg: Dict[str, Any], verbose: bool) -> str:
    desc_limit = int(cfg.get("max_index_description_chars") or 0)
    show_desc = bool(verbose) or cfg.get("index_style") == "namespaces"
    lines = ["Deferred tools (pass one or more names/keywords in `queries` "
             "to load them):"]
    for label, items in _grouped(deferred, getattr(registry, "owner_name", None)):
        lines.append(label)
        for tool in items:
            desc = _one_line(tool.description, desc_limit) if show_desc else ""
            if desc:
                lines.append(f"  - {tool.name} — {desc}")
            else:
                lines.append(f"  - {tool.name}")
    if namespace:
        lines.append(f"(filtered by namespace={namespace!r})")
    return "\n".join(lines)


def _format_domain_hint(registry: Any, tools: Sequence[ToolDef],
                        label: str, cfg: Dict[str, Any]) -> str:
    """A query that only matched an owner: show that domain's catalogue."""
    desc_limit = int(cfg.get("max_index_description_chars") or 0)
    labels = sorted({_owner_label(tool.name, getattr(registry, "owner_name", None))
                     or "core" for tool in tools}, key=str.lower)
    where = ", ".join(labels)
    lines = [f"{label} matched the {where} domain, but no single tool name or "
             "description. Its deferred tools are:"]
    for label, items in _grouped(tools, getattr(registry, "owner_name", None)):
        lines.append(label)
        for tool in items:
            desc = _one_line(tool.description, desc_limit)
            lines.append(f"  - {tool.name}" + (f" — {desc}" if desc else ""))
    lines.append("")
    first = labels[0] if labels else ""
    lines.append("Load one by passing its exact name, or browse with "
                 f"`namespace: {first!r}`.")
    return "\n".join(lines)


def load_tools(registry: Any, queries: Any = None, limit: int = 0,
               namespace: str = "", verbose: bool = False,
               query: Any = None) -> str:
    """Implementation of the ``load_tools`` tool call.

    ``queries`` is a **list** of tool names / keyword phrases; a bare string is
    still accepted so old callers keep working. Every query is scored against
    the *deferred* tools, a tool keeps its best score, and the top ``limit``
    tools are loaded on the bound session, so the next model round advertises
    them directly. A query that names an already-inline tool is answered with
    "call it directly" instead of a redundant hit.
    """
    cfg = getattr(registry, "disclosure", None) or normalize_disclosure(None)
    if not cfg.get("enabled"):
        return ("On-demand tool loading is disabled. Use only the tools "
                "already present in your tool list.")

    inline, deferred = _exposure(registry)
    if not inline and not deferred:
        return ("No tools are available in the current mode/profile, "
                "so there is nothing to load.")

    if queries is None:
        queries = _coerce_queries(query)
    else:
        queries = _coerce_queries(queries)
        for item in _coerce_queries(query):
            if item not in queries:
                queries.append(item)
    label = ", ".join(repr(item) for item in queries)
    namespace = str(namespace or "").strip()
    deferred = [tool for tool in deferred
                if _matches_namespace(tool, namespace, registry)]

    browse = not queries or all(item.lower() in ("*", "all", "list", "ls")
                                for item in queries)
    if browse:
        if not deferred:
            return ("Every enabled tool is already in your tool list; call it "
                    "directly. `load_tools` only lists tools that are not "
                    "loaded yet.")
        return _format_browse(registry, deferred, namespace, cfg, verbose)

    try:
        requested = int(limit or 0)
    except (TypeError, ValueError):
        requested = 0
    default_limit = int(cfg.get("max_search_results") or 6)
    request_limit = _as_int(
        requested if requested > 0 else default_limit, default_limit, 1, 20)

    scored = []
    for tool in deferred:
        owner = _owner_label(tool.name, getattr(registry, "owner_name", None))
        # A term that is part of the owner label is a *domain* term, not a
        # discriminative one: "base" inside ``knowledge_base`` would otherwise
        # score every kb tool through descriptions like "1-based", and an
        # alphabetical slice of the domain would be loaded instead of the tool
        # the model actually asked for. Each query is scored on its own and a
        # tool keeps its best result, so a list is an OR, not one long phrase.
        full = 0
        base = 0
        for item in queries:
            base_query = item
            if owner:
                owner_label = owner.lower()
                terms = _terms(item.lower())
                kept = [term for term in terms if term not in owner_label]
                if len(kept) != len(terms):
                    base_query = " ".join(kept)
            base = max(base, score_tool(tool, base_query) if base_query else 0)
            full = max(full, score_tool(tool, item, owner))
        if full > 0:
            scored.append((full, base, tool))

    if not scored:
        # The model may be asking for something it already has inline: say so
        # instead of pretending it does not exist.
        already = []
        for tool in inline:
            owner = _owner_label(tool.name, getattr(registry, "owner_name", None))
            if any(score_tool(tool, item, owner) > 0 for item in queries):
                already.append(tool.name)
        if already:
            return ("Already in your tool list: " + ", ".join(sorted(already))
                    + ". Call it directly — no need to load or search again.")
        names = sorted(tool.name for tool in deferred)
        if not names:
            return (f"No tool matched {label}, and there is nothing deferred "
                    "left to load.")
        shown = names[:60]
        suffix = " …" if len(names) > len(shown) else ""
        return (f"No tool matched {label}. Deferred tools: "
                + ", ".join(shown) + suffix)

    if all(base == 0 for _, base, _ in scored):
        # Only the *namespace* matched (e.g. "knowledge base" against the
        # ``knowledge_base`` plugin). Loading an arbitrary alphabetical slice of
        # that domain would be a guess, so answer with the domain's catalogue
        # and let the model pick a name (Cherry's browse-by-namespace).
        return _format_domain_hint(registry, [tool for _, _, tool in scored],
                                   label, cfg)

    scored.sort(key=lambda item: (-item[0], -item[1], item[2].name))
    matches = [tool for _, _, tool in scored[:request_limit]]
    names = [tool.name for tool in matches]

    session_bound = False
    activated: List[str] = []
    session = get_active_session()
    if session is not None:
        activate = getattr(session, "activate_tools", None)
        if callable(activate):
            session_bound = True
            try:
                activated = list(activate(
                    names, limit=cfg.get("max_active_tools")) or [])
            except TypeError:
                # A custom session without the ``limit`` keyword.
                try:
                    activated = list(activate(names) or [])
                except Exception:
                    log.exception(_i18n_t("tool_discovery_e51a7c4885", "记录已加载工具失败"))
            except Exception:
                log.exception(_i18n_t("tool_discovery_e51a7c4885", "记录已加载工具失败"))
    if session_bound:
        log.debug(_i18n_t("tool_discovery_1d81a08c4f", "工具按需加载: queries=%r -> %s (active=%s)"),
                  queries, names, activated)
    show_schema = bool(verbose) or bool(cfg.get("search_schema")) or not session_bound
    return format_load_result(registry, matches, activated,
                              session_bound=session_bound,
                              verbose=show_schema)


def make_tool_loader(registry: Any) -> ToolDef:
    """Build the meta tool registered by ``main.py``.

    Wording follows Cherry's ``tool_search`` description: it is tool discovery,
    explicitly *not* web search, and it is grouped by namespace. It is named
    ``load_tools`` because a hit is loaded for the next round, and ``queries``
    is a list so one call can ask for several capabilities at once.
    """

    def handler(queries: Any = None, limit: int = 0, namespace: str = "",
                verbose: bool = False, query: Any = None, **_: Any) -> str:
        # ``query`` is the pre-list spelling; keep accepting it silently.
        return load_tools(registry, queries, limit, namespace=namespace,
                          verbose=verbose, query=query)

    return ToolDef(
        name=TOOL_LOADER_NAME,
        description=(
            "Load tools that are not in your current tool list. Pass one or "
            "more tool names or keyword phrases in `queries` (a list). This is "
            "tool discovery (NOT web search): results are grouped by plugin "
            "owner, and matched tools are loaded so you can call them directly "
            "on your next step. Omit `queries` to browse the deferred "
            "catalogue. Do not use it for tools that are already callable."
        ),
        parameters={
            "type": "object",
            "properties": {
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "One or more exact tool names or keyword phrases "
                        "describing the capabilities you need, e.g. "
                        "[\"read_file\", \"browser automation\"]. Each query is "
                        "matched separately. Omit or pass [] to browse "
                        "everything that is not loaded yet."
                    ),
                },
                "namespace": {
                    "type": "string",
                    "description": (
                        "Restrict the result to one owner/namespace, e.g. "
                        "'qq_adapter' or 'web'."
                    ),
                },
                "verbose": {
                    "type": "boolean",
                    "description": (
                        "Include each matched tool's full parameter schema in "
                        "the result (more tokens)."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of tools to load (default 6).",
                },
            },
            "required": [],
        },
        handler=handler,
        meta=True,
    )


# ------------------------------------------------ deprecated name aliases
# The meta tool used to be called ``search_tools`` and took a single ``query``.
# Handler-level calls with the old argument still work; these aliases keep old
# imports (plugins, scripts, tests) working.
search_tools = load_tools
make_search_tool = make_tool_loader
