"""Deferred tool exposition -- the Cherry Studio model.

Reference implementation (``cherry-studio-2.2.2``):

* ``src/main/ai/tools/adapters/aiSdk/exposition/shouldDefer.ts``
* ``src/main/ai/tools/adapters/aiSdk/exposition/applyDeferExposition.ts``
* ``src/main/ai/runtime/aiSdk/prompts/deferredTools.ts``

Cherry never blindly inlines every tool. Each registry entry declares a defer
policy (``never`` / ``always`` / ``auto``) and a request only pays for the
schemas whose cost is worth it: above a budget the rest is hidden behind
``tool_search`` and the system prompt carries a namespace inventory instead of
the schemas.

The gate is driven by real numbers, not by a hand-tuned tool count:

* ``threshold = context_window * threshold_pct%`` (10% in Cherry) -- the auto
  pool is deferred only when its schemas eat more than a tenth of the context;
* the pool needs at least ``min_pool_tools`` entries (Cherry: 5), otherwise the
  search round-trip can never pay for itself;
* the savings must also exceed the static cost of the meta tools (500 tokens).

``always`` entries are deferred regardless of cost; ``never`` entries stay
inline (cheap entry points, tools a plugin pins, anything already known).

Deliberate difference from Cherry's AI-SDK adapter: this project keeps the
*load* semantics of Cherry's Pi-durable runtime (``deferred: true`` +
``tool_search``) instead of ``tool_invoke``. A tool the model loaded through
``load_tools`` -- or called directly -- is therefore exempt from deferral:
that is the "known tools end up in the ``tools`` list" behaviour this project
relies on.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Sequence

# Same constants as Cherry's ``shouldDefer.ts``.
DEFER_THRESHOLD_PCT = 10
FALLBACK_CONTEXT_WINDOW = 32_000
META_TOOLS_OVERHEAD_TOKENS = 500
MIN_AUTO_DEFER_COUNT = 5

STRATEGIES = ("auto", "all", "none")
POLICIES = ("auto", "always", "never")

DEFAULT_DEFER: Dict[str, Any] = {
    "strategy": "auto",
    "context_window": FALLBACK_CONTEXT_WINDOW,
    "threshold_pct": DEFER_THRESHOLD_PCT,
    "min_pool_tools": MIN_AUTO_DEFER_COUNT,
    "meta_overhead_tokens": META_TOOLS_OVERHEAD_TOKENS,
    "min_total_tools": 0,
    "never_defer": [],
    "always_defer": [],
    "defer_owners": [],
}


# --------------------------------------------------------------- normalisation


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


def normalize_defer(raw: Any = None) -> Dict[str, Any]:
    """Return a complete, clamped defer policy.

    ``True``/``False`` are accepted as ``strategy: auto``/``none`` so a single
    config line can switch the behaviour without a nested block.
    """
    cfg: Dict[str, Any] = {
        **DEFAULT_DEFER,
        "never_defer": [],
        "always_defer": [],
        "defer_owners": [],
    }
    if raw is None:
        return cfg
    if isinstance(raw, bool):
        cfg["strategy"] = "auto" if raw else "none"
        return cfg
    if not isinstance(raw, dict):
        return cfg

    strategy = str(raw.get("strategy") or "").strip().lower()
    if not strategy and "enabled" in raw:
        strategy = "auto" if _as_bool(raw.get("enabled"), True) else "none"
    if strategy in STRATEGIES:
        cfg["strategy"] = strategy

    cfg["context_window"] = _as_int(
        raw.get("context_window"), cfg["context_window"], 0, 10_000_000)
    cfg["threshold_pct"] = _as_int(
        raw.get("threshold_pct"), cfg["threshold_pct"], 1, 100)
    cfg["min_pool_tools"] = _as_int(
        raw.get("min_pool_tools"), cfg["min_pool_tools"], 0, 1000)
    cfg["meta_overhead_tokens"] = _as_int(
        raw.get("meta_overhead_tokens"), cfg["meta_overhead_tokens"], 0, 100_000)
    cfg["min_total_tools"] = _as_int(
        raw.get("min_total_tools"), cfg["min_total_tools"], 0, 1000)
    cfg["never_defer"] = _as_patterns(raw.get("never_defer"))
    cfg["always_defer"] = _as_patterns(raw.get("always_defer"))
    cfg["defer_owners"] = _as_patterns(raw.get("defer_owners"))
    return cfg


# ------------------------------------------------------------------- cost model


def estimate_tokens(text: Any) -> int:
    """Cheap token estimate: CJK counts as one token per character, ASCII as 4.

    Cherry uses the real ``tokenx`` tokenizer here. A defer/inline gate only
    needs the right order of magnitude and must not add a hard dependency, so
    this stays a pure character heuristic (deliberately conservative).
    """
    if not text:
        return 0
    value = str(text)
    cjk = 0
    for char in value:
        code = ord(char)
        if (0x3040 <= code <= 0x30FF       # kana
                or 0x3400 <= code <= 0x4DBF    # CJK ext A
                or 0x4E00 <= code <= 0x9FFF    # CJK unified
                or 0xF900 <= code <= 0xFAFF    # CJK compatibility
                or 0xFF00 <= code <= 0xFFEF):  # full-width forms
            cjk += 1
    return cjk + int(max(0, len(value) - cjk) / 4) + 1


def tool_token_cost(tool: Any) -> int:
    """Estimated cost of advertising one tool: name + description + schema."""
    try:
        payload = tool.to_openai_format()
    except Exception:
        payload = {
            "name": getattr(tool, "name", ""),
            "description": getattr(tool, "description", ""),
            "parameters": getattr(tool, "parameters", None),
        }
    try:
        text = json.dumps(payload, ensure_ascii=False)
    except Exception:
        text = str(payload)
    return estimate_tokens(text)


def pool_token_cost(tools: Iterable[Any]) -> int:
    return sum(tool_token_cost(tool) for tool in tools)


# -------------------------------------------------------------------- decision


@dataclass(frozen=True)
class DeferDecision:
    """Outcome of :func:`should_defer` (comes with its own explanation)."""

    deferred: FrozenSet[str]
    threshold: int
    pool_tokens: int
    auto_pool: int
    reason: str

    @property
    def count(self) -> int:
        return len(self.deferred)


def _owner_label(name: str, owner_of: Optional[Callable[[str], Optional[str]]]) -> str:
    if owner_of is None:
        return ""
    try:
        return str(owner_of(name) or "").strip()
    except Exception:
        return ""


def _classify_normalized(tool: Any, p: Dict[str, Any], loaded: set,
                         owner_of: Optional[Callable[[str], Optional[str]]]) -> str:
    name = str(getattr(tool, "name", "") or "")
    if getattr(tool, "meta", False):
        return "never"
    if p["strategy"] == "none":
        return "never"
    if name in loaded:
        # Known tools never disappear again: this is what keeps them in the
        # request's ``tools`` list across rounds and restarts.
        return "never"
    if name in p["never_defer"]:
        return "never"
    if name in p["always_defer"]:
        return "always"
    owner = _owner_label(name, owner_of).lower()
    if owner and owner in {str(item).lower() for item in p["defer_owners"]}:
        # A noisy domain (remote host, big MCP server) can be pinned behind
        # search regardless of the token budget. Checked before the tool's own
        # declaration so an operator can pin a domain whose plugins did not
        # declare anything (the default is ``auto`` for every tool).
        return "always"
    declared = str(getattr(tool, "defer", "") or "").strip().lower()
    if declared in POLICIES:
        return declared
    return "auto"


def classify_tool(tool: Any, policy: Any = None, loaded: Iterable[str] = (),
                  owner_of: Optional[Callable[[str], Optional[str]]] = None) -> str:
    """``never`` / ``always`` / ``auto`` for one tool.

    Precedence: meta tools -> already known -> config ``never_defer`` ->
    config ``always_defer`` -> config ``defer_owners`` -> the tool's own
    declaration -> ``auto``. Config wins over the plugin's ``ToolDef.defer`` so
    an operator can always override a bad declaration. ``defer_owners`` means
    "this whole owner is always deferred" (remote hosts, large MCP servers).
    """
    return _classify_normalized(
        tool,
        normalize_defer(policy),
        {str(item) for item in (loaded or ())},
        owner_of,
    )


def should_defer(tools: Sequence[Any], policy: Any = None,
                 loaded: Iterable[str] = (),
                 owner_of: Optional[Callable[[str], Optional[str]]] = None,
                 ) -> DeferDecision:
    """Which of ``tools`` should be hidden behind ``load_tools``.

    ``tools`` is the *available* set (already filtered by profile/mode). Meta
    tools are ignored: they are the doorway, never the payload.
    """
    p = normalize_defer(policy)
    entries = [tool for tool in tools if not getattr(tool, "meta", False)]
    loaded_set = frozenset(str(item) for item in (loaded or ()))

    context = p["context_window"] or FALLBACK_CONTEXT_WINDOW
    threshold = int(context * (p["threshold_pct"] / 100.0))

    if p["strategy"] == "none":
        return DeferDecision(frozenset(), threshold, 0, 0, "strategy=none")
    if p["min_total_tools"] and len(entries) < p["min_total_tools"]:
        return DeferDecision(frozenset(), threshold, 0, 0, "too few tools")

    always: List[Any] = []
    auto: List[Any] = []
    for tool in entries:
        kind = _classify_normalized(tool, p, loaded_set, owner_of)
        if kind == "always":
            always.append(tool)
        elif kind == "auto":
            auto.append(tool)

    if p["strategy"] == "all":
        deferred = {tool.name for tool in always} | {tool.name for tool in auto}
        return DeferDecision(frozenset(deferred), threshold,
                             pool_token_cost(auto), len(auto), "strategy=all")

    always_names = frozenset(tool.name for tool in always)
    if len(auto) < p["min_pool_tools"]:
        # Below the minimum pool the meta round-trip can never pay off, so the
        # (async, per-tool) cost estimate is pure waste -- Cherry skips it here
        # too.
        return DeferDecision(always_names, threshold, 0, len(auto),
                             "auto pool too small")

    auto_cost = pool_token_cost(auto)
    if auto_cost <= threshold:
        return DeferDecision(always_names, threshold, auto_cost, len(auto),
                             "auto pool below threshold")
    if auto_cost <= p["meta_overhead_tokens"]:
        return DeferDecision(always_names, threshold, auto_cost, len(auto),
                             "auto pool below meta overhead")

    deferred = always_names | {tool.name for tool in auto}
    return DeferDecision(frozenset(deferred), threshold, auto_cost,
                         len(auto), "auto pool deferred")


def describe(decision: DeferDecision) -> str:
    """One-line log/README-friendly summary."""
    return (f"deferred={decision.count} auto_pool={decision.auto_pool} "
            f"cost={decision.pool_tokens}t threshold={decision.threshold}t "
            f"({decision.reason})")
