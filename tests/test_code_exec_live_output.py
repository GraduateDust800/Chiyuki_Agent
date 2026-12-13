"""``execute_python_code`` can trade its timeout for a live feed.

Same contract as ``execute_shell``'s ``live_output``: no deadline, stdout and
stderr pushed to the UI while the script runs, complete output still becoming
the tool result. The extra trap on this side is buffering -- a pipe is not a
tty, so CPython block-buffers ``print`` and a naive implementation would only
show output at exit. Pinned here:

* chunks reach the emitter *while* the script runs, even for a plain ``print``
  with no ``flush=True`` (the ``-u`` flag);
* the tool result carries the whole output even when the live feed is capped;
* ``live_output`` really means "no timeout", and ``/stop`` still kills the tree;
* the call id reaches the listener, and the event names this tool.
"""

from __future__ import annotations

import json
import threading
import time
import unittest

from src.cancellation import TurnCancel
from src.hooks import HookManager
from src.interaction import turn_context
from src.tools import ToolRegistry

from plugins.code_exec import main as code_exec

TWO_PARTS = "import time\nprint('first')\ntime.sleep(0.6)\nprint('second')\n"


class _Ctx:
    """Just enough of ``PluginContext`` for ``on_load``."""

    def __init__(self, registry, hooks=None):
        self.tool_registry = registry
        self.hook_manager = hooks or HookManager()


def _registry(hooks=None) -> ToolRegistry:
    registry = ToolRegistry(record_usage=False)
    code_exec.CodeExecPlugin().on_load(_Ctx(registry, hooks))
    return registry


class LiveFeedTest(unittest.TestCase):
    def test_chunks_arrive_while_the_script_runs(self):
        """A plain ``print`` must show up immediately, not at exit."""
        hooks = HookManager()
        seen: list[tuple[float, dict]] = []
        hooks.on("tool:live_output", lambda **kw: seen.append((time.monotonic(), kw)),
                 owner=object())
        registry = _registry(hooks)

        started = time.monotonic()
        with turn_context(platform="web"):
            output = registry.execute("execute_python_code",
                                      {"code": TWO_PARTS, "live_output": True},
                                      call_id="call_live_py")
        elapsed = time.monotonic() - started
        result = json.loads(output)

        self.assertTrue(result["success"], output)
        self.assertEqual(result["stdout"].strip(), "first\nsecond")
        self.assertTrue(seen, "the live feed produced nothing")
        first_at = seen[0][0] - started
        self.assertIn("first", seen[0][1]["text"])
        # Live, not a post-mortem dump.
        self.assertLess(first_at, elapsed - 0.2)
        # Every chunk is addressed to this tool card.
        self.assertEqual({kw["name"] for _, kw in seen}, {"execute_python_code"})
        self.assertEqual({kw["call_id"] for _, kw in seen}, {"call_live_py"})

    def test_result_keeps_everything_when_the_feed_is_capped(self):
        seen: list[str] = []
        hooks = HookManager()
        hooks.on("tool:live_output", lambda text="", **kw: seen.append(text),
                 owner=object())
        registry = _registry(hooks)

        with turn_context(platform="web"):
            output = registry.execute(
                "execute_python_code",
                {"code": "import sys\nsys.stdout.write('a' * 210000)\n",
                 "live_output": True},
                call_id="call_live_cap")
        result = json.loads(output)

        self.assertTrue(result["success"], output)
        live = "".join(seen)
        # The UI saw a bounded amount plus the "truncated" notice...
        self.assertIn("实时输出过长", live)
        self.assertLess(len(live), 200_000 + 300)
        # ...while the tool result is complete.
        self.assertEqual(len(result["stdout"]), 210_000)

    def test_live_mode_ignores_the_timeout(self):
        body = "import time\ntime.sleep(1.2)\nprint('done')\n"
        timed = json.loads(_registry().execute(
            "execute_python_code", {"code": body, "timeout": 1}))
        self.assertFalse(timed["success"])
        self.assertIn("超时", timed["error"])

        with turn_context(platform="web"):
            live = json.loads(_registry().execute(
                "execute_python_code",
                {"code": body, "timeout": 1, "live_output": True}))
        self.assertTrue(live["success"], live)
        self.assertIn("done", live["stdout"])
        self.assertTrue(live["live_output"])
        self.assertGreaterEqual(live["duration_s"], 1.0)

    def test_live_output_accepts_a_string_flag(self):
        """``"false"`` must not switch the unbounded mode on."""
        with turn_context(platform="web"):
            result = json.loads(_registry().execute(
                "execute_python_code",
                {"code": "print('ok')", "live_output": "false"}))
        self.assertTrue(result["success"], result)
        self.assertNotIn("live_output", result)

    def test_stop_still_kills_a_live_script(self):
        cancel = TurnCancel()
        with turn_context(platform="cli", cancel=cancel):
            timer = threading.Timer(0.4, cancel.set)
            timer.start()
            started = time.monotonic()
            result = json.loads(_registry().execute(
                "execute_python_code",
                {"code": "import time\ntime.sleep(30)\n", "live_output": True},
                call_id="call_stop"))
            elapsed = time.monotonic() - started
            timer.cancel()

        self.assertLess(elapsed, 10.0)
        self.assertFalse(result["success"])
        self.assertTrue(result["canceled"])


class EmitterTest(unittest.TestCase):
    def setUp(self):
        self._saved_hooks = code_exec._HOOKS
        code_exec._HOOKS = None

    def tearDown(self):
        code_exec._HOOKS = self._saved_hooks

    def test_no_listener_means_no_emitter(self):
        self.assertIsNone(code_exec._live_emitter())

    def test_emitter_forwards_the_call_id_and_the_tool_name(self):
        hooks = HookManager()
        received: list[dict] = []
        hooks.on("tool:live_output", lambda **kw: received.append(kw), owner=object())
        code_exec._HOOKS = hooks
        emit = code_exec._live_emitter()
        self.assertIsNotNone(emit)
        emit("hello")
        self.assertEqual(received, [{"call_id": "", "name": "execute_python_code",
                                     "text": "hello"}])


class SchemaTest(unittest.TestCase):
    def test_live_output_is_an_optional_boolean(self):
        definition = _registry().get("execute_python_code").to_openai_format()
        parameters = definition["function"]["parameters"]
        self.assertEqual(parameters["properties"]["live_output"]["type"], "boolean")
        self.assertNotIn("live_output", parameters["required"])
        self.assertIn("live_output", parameters["properties"]["timeout"]["description"])


if __name__ == "__main__":
    unittest.main()
