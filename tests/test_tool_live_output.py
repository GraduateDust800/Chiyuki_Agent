"""Any tool that declares ``live_output`` can stream while it runs.

The shell/code-exec tools build their own child-process feed. This file pins the
framework-level convention: a tool opts in by putting a boolean ``live_output``
property in its schema, and the registry then mirrors the handler's ``print``
output (and anything pushed with ``live_exec.emit_live``) to the card while the
call is running. The final tool result is untouched.
"""

from __future__ import annotations

import unittest

from src import live_exec
from src.hooks import HookManager
from src.tools import ToolDef, ToolRegistry, current_call_id


def _schema(**properties) -> dict:
    return {"type": "object", "properties": dict(properties)}


class GenericLiveOutputTest(unittest.TestCase):
    def setUp(self):
        self.hooks = HookManager()
        self.registry = ToolRegistry(record_usage=False, hooks=self.hooks)
        self.events: list[dict] = []
        self.hooks.on("tool:live_output",
                      lambda **kw: self.events.append(kw), owner=object())

    def _register(self, handler, parameters: dict) -> None:
        self.registry.register(ToolDef(
            name="probe", description="", parameters=parameters,
            handler=handler), owner=object())

    def test_prints_are_streamed_while_the_tool_runs(self):
        def probe(live_output: bool = False) -> str:
            print("first")
            print("second")
            return "done"

        self._register(probe, _schema(live_output={"type": "boolean"}))
        result = self.registry.execute(
            "probe", {"live_output": True}, call_id="call_live")

        self.assertEqual(result, "done")
        live = "".join(event["text"] for event in self.events)
        self.assertIn("first", live)
        self.assertIn("second", live)
        self.assertEqual({e["call_id"] for e in self.events}, {"call_live"})
        self.assertEqual({e["name"] for e in self.events}, {"probe"})

    def test_string_flag_does_not_turn_the_feed_on(self):
        def probe(live_output: bool = False) -> str:
            print("should stay local")
            return "done"

        self._register(probe, _schema(live_output={"type": "boolean"}))
        self.registry.execute("probe", {"live_output": "false"})
        self.assertEqual(self.events, [])

    def test_schema_only_opt_in_does_not_require_the_handler_to_accept_it(self):
        # The tool author only added the property to the schema; the registry
        # handles the streaming and must not pass an unexpected keyword.
        def probe() -> str:
            print("from print")
            return "ok"

        self._register(probe, _schema(live_output={"type": "boolean"}))
        result = self.registry.execute("probe", {"live_output": True})

        self.assertEqual(result, "ok")
        self.assertIn("from print", "".join(e["text"] for e in self.events))

        # Even when the call opts out, the reserved keyword must not leak into
        # a handler that never declared it.
        self.assertEqual(self.registry.execute("probe", {"live_output": False}), "ok")

    def test_handler_can_push_progress_with_the_public_helper(self):
        def probe(live_output: bool = False) -> str:
            live_exec.emit_live("manual chunk")
            return "done"

        self._register(probe, _schema(live_output={"type": "boolean"}))
        self.registry.execute("probe", {"live_output": True})
        self.assertIn("manual chunk", "".join(e["text"] for e in self.events))

    def test_generator_results_are_joined_and_streamed(self):
        def probe(live_output: bool = False):
            yield "a"
            yield "b"

        self._register(probe, _schema(live_output={"type": "boolean"}))
        result = self.registry.execute("probe", {"live_output": True})

        self.assertEqual(result, "ab")
        self.assertEqual([e["text"] for e in self.events], ["a", "b"])

    def test_tools_without_the_property_are_not_captured(self):
        def probe() -> str:
            print("not live")
            return "ok"

        self._register(probe, _schema())
        self.assertEqual(self.registry.execute("probe", {}), "ok")
        self.assertEqual(self.events, [])

    def test_the_emitter_is_reset_after_the_call(self):
        def probe(live_output: bool = False) -> str:
            return current_call_id() or ""

        self._register(probe, _schema(live_output={"type": "boolean"}))
        self.registry.execute("probe", {"live_output": True}, call_id="call_x")
        self.assertIsNone(live_exec.current_emitter())
        self.assertIsNone(current_call_id())


class CappedEmitterTest(unittest.TestCase):
    def test_cap_keeps_the_result_untouched_and_notices_once(self):
        seen: list[str] = []
        push = live_exec.capped_emitter(seen.append, limit=10, cap_notice="CAPPED")
        push("abcdef")
        push("ghijkl")
        push("mnopqr")

        live = "".join(seen)
        self.assertIn("abcdefghij", live)
        self.assertNotIn("mnopqr", live)
        self.assertEqual(live.count("CAPPED"), 1)


if __name__ == "__main__":
    unittest.main()
