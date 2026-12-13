"""Deferred tool exposition (Cherry Studio's ``shouldDefer`` contract).

The numbers pinned here are Cherry's own (``shouldDefer.ts``):

* ``threshold = context_window * threshold_pct%``;
* the auto pool needs ``min_pool_tools`` entries before deferring;
* the pool's schema cost must beat the threshold *and* the static cost of the
  meta tools.

Plus this project's addition: a tool the session already loaded is never
deferred again (that is the "known tools stay in the ``tools`` list"
behaviour).

Run with::

    python -m unittest tests.test_tool_exposition -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.session_context import bind_session  # noqa: E402
from src.tool_discovery import make_tool_loader  # noqa: E402
from src.tool_exposition import (  # noqa: E402
    DEFAULT_DEFER,
    DeferDecision,
    classify_tool,
    estimate_tokens,
    normalize_defer,
    should_defer,
    tool_token_cost,
)
from src.tools import ToolDef, ToolRegistry  # noqa: E402


def make_tool(name: str, description: str = "desc", defer: str = "auto",
              params: dict | None = None, meta: bool = False) -> ToolDef:
    return ToolDef(
        name=name,
        description=description,
        parameters={"type": "object",
                    "properties": params or {"query": {"type": "string"}},
                    "required": ["query"]},
        handler=lambda **_: "ok",
        meta=meta,
        defer=defer,
    )


class FakePlugin:
    def __init__(self, name: str):
        self.name = name


class FakeSession:
    """Minimal session for the registry's disclosure state."""

    def __init__(self, names=None):
        self.names = list(names or [])

    def activated_tool_names(self):
        return list(self.names)


class NormalizeTest(unittest.TestCase):
    def test_defaults_match_cherry_constants(self):
        cfg = normalize_defer(None)
        self.assertEqual(cfg["strategy"], "auto")
        self.assertEqual(cfg["threshold_pct"], 10)
        self.assertEqual(cfg["min_pool_tools"], 5)
        self.assertEqual(cfg["meta_overhead_tokens"], 500)
        self.assertEqual(cfg["context_window"], DEFAULT_DEFER["context_window"])

    def test_bool_shorthand(self):
        self.assertEqual(normalize_defer(False)["strategy"], "none")
        self.assertEqual(normalize_defer(True)["strategy"], "auto")

    def test_unknown_and_out_of_range_values_are_clamped(self):
        cfg = normalize_defer({
            "strategy": "nonsense",
            "context_window": -5,
            "threshold_pct": 700,
            "min_pool_tools": -1,
            "min_total_tools": "x",
            "never_defer": "read_file, web_search",
            "always_defer": ["huge_tool"],
            "defer_owners": "remote_a",
        })
        self.assertEqual(cfg["strategy"], "auto")
        self.assertEqual(cfg["context_window"], 0)
        self.assertEqual(cfg["threshold_pct"], 100)
        self.assertEqual(cfg["min_pool_tools"], 0)
        self.assertEqual(cfg["min_total_tools"], 0)
        self.assertEqual(cfg["never_defer"], ["read_file", "web_search"])
        self.assertEqual(cfg["always_defer"], ["huge_tool"])
        self.assertEqual(cfg["defer_owners"], ["remote_a"])

    def test_enabled_shorthand_maps_to_strategy(self):
        self.assertEqual(
            normalize_defer({"enabled": False})["strategy"], "none")
        self.assertEqual(
            normalize_defer({"enabled": True})["strategy"], "auto")


class CostTest(unittest.TestCase):
    def test_ascii_and_cjk_estimates(self):
        self.assertGreater(estimate_tokens("a" * 400), 90)
        self.assertGreater(estimate_tokens("很" * 100), 90)
        # CJK is one token per character; ASCII is roughly four per token.
        self.assertGreater(estimate_tokens("很" * 100),
                           estimate_tokens("a" * 400) // 2)
        self.assertEqual(estimate_tokens(""), 0)

    def test_tool_cost_counts_schema_and_description(self):
        small = make_tool("small", "short")
        big = make_tool("big", "x" * 2000)
        self.assertLess(tool_token_cost(small), tool_token_cost(big))


class ClassifyTest(unittest.TestCase):
    def test_policy_precedence(self):
        policy = normalize_defer({
            "never_defer": ["pinned"],
            "always_defer": ["hidden"],
            "defer_owners": ["remote"],
        })
        owner_of = lambda name: "remote" if name.startswith("r_") else "local"  # noqa: E731
        self.assertEqual(classify_tool(make_tool("m", meta=True), policy), "never")
        self.assertEqual(classify_tool(make_tool("pinned"), policy), "never")
        self.assertEqual(classify_tool(make_tool("hidden"), policy), "always")
        self.assertEqual(classify_tool(make_tool("x", defer="never"), policy), "never")
        self.assertEqual(classify_tool(make_tool("x", defer="always"), policy), "always")
        self.assertEqual(
            classify_tool(make_tool("r_tool"), policy, owner_of=owner_of), "always")
        self.assertEqual(classify_tool(make_tool("plain"), policy), "auto")

    def test_loaded_tools_are_never_deferred(self):
        policy = normalize_defer({"strategy": "all"})
        tool = make_tool("web_search")
        self.assertEqual(classify_tool(tool, policy), "auto")
        self.assertEqual(
            classify_tool(tool, policy, loaded={"web_search"}), "never")


class ShouldDeferTest(unittest.TestCase):
    def test_empty_and_strategy_none(self):
        self.assertEqual(should_defer([], None).deferred, frozenset())
        self.assertEqual(
            should_defer([make_tool("a")], {"strategy": "none"}).count, 0)

    def test_min_total_tools_short_circuits(self):
        tools = [make_tool(f"t{i}", "x" * 2000) for i in range(5)]
        decision = should_defer(tools, {"min_total_tools": 10})
        self.assertEqual(decision.count, 0)
        self.assertEqual(decision.reason, "too few tools")

    def test_auto_pool_below_min_pool_tools_is_inline(self):
        tools = [make_tool(f"t{i}", "x" * 2000) for i in range(4)]
        decision = should_defer(tools, {"context_window": 1000})
        self.assertEqual(decision.count, 0)
        self.assertEqual(decision.reason, "auto pool too small")

    def test_auto_pool_below_threshold_is_inline(self):
        tools = [make_tool(f"t{i}", "short") for i in range(5)]
        decision = should_defer(tools, {"context_window": 100000})
        self.assertEqual(decision.count, 0)
        self.assertEqual(decision.reason, "auto pool below threshold")
        self.assertEqual(decision.threshold, 10000)

    def test_auto_pool_below_meta_overhead_is_inline(self):
        # ~150 chars of description + schema is above a 100-token threshold but
        # below the 500-token meta-tool overhead Cherry requires.
        tools = [make_tool(f"t{i}", "x" * 150) for i in range(5)]
        decision = should_defer(tools, {"context_window": 1000})
        self.assertGreater(decision.pool_tokens, decision.threshold)
        self.assertLess(decision.pool_tokens, 500)
        self.assertEqual(decision.count, 0)
        self.assertEqual(decision.reason, "auto pool below meta overhead")

    def test_large_pool_is_deferred(self):
        tools = [make_tool(f"t{i}", "x" * 800) for i in range(5)]
        decision = should_defer(tools, {"context_window": 1000})
        self.assertEqual({tool.name for tool in tools}, set(decision.deferred))
        self.assertEqual(decision.reason, "auto pool deferred")

    def test_always_policy_defers_even_when_the_pool_stays_inline(self):
        tools = [make_tool(f"t{i}", "short") for i in range(2)]
        tools.append(make_tool("experimental", "short", defer="always"))
        decision = should_defer(tools, {"context_window": 100000})
        self.assertEqual(decision.deferred, frozenset({"experimental"}))

    def test_strategy_all_defers_the_pool_but_keeps_never_and_loaded(self):
        tools = [
            make_tool("pinned"),
            make_tool("loaded_tool"),
            make_tool("other"),
        ]
        decision = should_defer(
            tools,
            {"strategy": "all", "never_defer": ["pinned"]},
            loaded={"loaded_tool"},
        )
        self.assertEqual(decision.deferred, frozenset({"other"}))
        self.assertEqual(decision.reason, "strategy=all")

    def test_threshold_is_a_percentage_of_the_context_window(self):
        tools = [make_tool(f"t{i}", "x" * 800) for i in range(5)]
        decision = should_defer(
            tools, {"context_window": 4000, "threshold_pct": 25})
        self.assertEqual(decision.threshold, 1000)

    def test_decision_type_is_stable(self):
        decision = should_defer([make_tool("a")], None)
        self.assertIsInstance(decision, DeferDecision)
        self.assertEqual(decision.count, len(decision.deferred))


class RegistryExpositionTest(unittest.TestCase):
    def make_registry(self, count: int = 6, description: str = "x" * 800,
                      cfg: dict | None = None) -> ToolRegistry:
        registry = ToolRegistry(record_usage=False)
        registry.set_disclosure(cfg or {
            "progressive": {"defer": {"strategy": "all"}}})
        for index in range(count):
            registry.register(make_tool(f"tool_{index}", description),
                              owner=FakePlugin("demo"))
        registry.register(make_tool_loader(registry))
        return registry

    def test_strategy_all_hides_everything_but_the_doorway(self):
        registry = self.make_registry()
        inline, deferred = registry.exposed_and_deferred(FakeSession())
        self.assertEqual([tool.name for tool in inline], ["load_tools"])
        self.assertEqual(len(deferred), 6)

    def test_loaded_tools_leave_the_deferred_set(self):
        registry = self.make_registry()

        session = FakeSession()
        with bind_session(session):
            inline, deferred = registry.exposed_and_deferred()
            self.assertEqual(len(deferred), 6)
            session.names = ["tool_2"]
            inline, deferred = registry.exposed_and_deferred()
        self.assertIn("tool_2", [tool.name for tool in inline])
        self.assertNotIn("tool_2", [tool.name for tool in deferred])

    def test_auto_pool_with_cheap_tools_stays_inline(self):
        registry = self.make_registry(description="short", cfg={
            "progressive": {"defer": {"context_window": 100000}}})
        names = [item["function"]["name"] for item in registry.list_definitions()]
        self.assertNotIn("load_tools", names)
        self.assertEqual(len(names), 6)

    def test_no_doorway_means_no_deferral(self):
        registry = ToolRegistry(record_usage=False)
        registry.set_disclosure({
            "progressive": {"defer": {"strategy": "all"}}})
        registry.register(make_tool("tool_a"))

        with bind_session(FakeSession()):
            inline, deferred = registry.exposed_and_deferred()
        self.assertEqual([tool.name for tool in inline], ["tool_a"])
        self.assertEqual(deferred, [])

    def test_outside_a_session_everything_is_inline(self):
        registry = self.make_registry()
        names = [item["function"]["name"] for item in registry.list_definitions()]
        self.assertNotIn("load_tools", names)
        self.assertEqual(len(names), 6)


if __name__ == "__main__":
    unittest.main()
