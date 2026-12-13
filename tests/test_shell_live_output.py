"""``execute_shell`` can trade its timeout for a live feed.

A command that legitimately takes minutes (a system upgrade, a build, a long
script) used to die at ``timeout`` and answer "命令执行超时". With
``live_output: true`` the run has no deadline, its output is pushed to the UI
as it is produced, and the complete text still becomes the tool result.

Pinned here:

* chunks reach the emitter *while* the process runs, not only at the end;
* the tool result carries the whole output even when the live feed is capped;
* ``live_output`` really means "no timeout", and ``/stop`` still kills the tree;
* a call id reaches the handler (the UI needs it to address the right card).
"""

from __future__ import annotations

import json
import threading
import time
import unittest

from src.interaction import turn_context
from src.cancellation import TurnCancel
from src.hooks import HookManager
from src.tools import ToolDef, ToolRegistry, current_call_id

from plugins.shell import main as shell


def _run(command: str, **kwargs) -> dict:
    return json.loads(shell.execute_shell(command, **kwargs))


class LiveFeedTest(unittest.TestCase):
    def test_chunks_arrive_while_the_process_runs(self):
        """The first chunk must be visible long before the command exits."""
        seen: list[tuple[float, str]] = []
        proc = shell.subprocess.Popen(
            "printf first; sleep 0.6; printf second",
            shell=True, stdout=shell.subprocess.PIPE, stderr=shell.subprocess.PIPE,
            text=True, stdin=shell.subprocess.DEVNULL,
        )
        started = time.monotonic()
        stdout, stderr, interrupted = shell._communicate_live(
            proc, None, lambda text: seen.append((time.monotonic(), text)))
        elapsed = time.monotonic() - started

        self.assertFalse(interrupted)
        self.assertEqual("".join(stdout), "firstsecond")
        self.assertEqual(stderr, "")
        self.assertTrue(seen, "the live feed produced nothing")
        first_at = seen[0][0] - started
        self.assertIn("first", seen[0][1])
        # The feed is live, not a post-mortem dump: the first chunk lands well
        # before the command finished.
        self.assertLess(first_at, elapsed - 0.2)

    def test_result_keeps_everything_when_the_feed_is_capped(self):
        original = shell._LIVE_LIMIT
        shell._LIVE_LIMIT = 10
        try:
            seen: list[str] = []
            proc = shell.subprocess.Popen(
                "printf abcdefghijklmnopqrstuvwxyz",
                shell=True, stdout=shell.subprocess.PIPE,
                stderr=shell.subprocess.PIPE, text=True,
                stdin=shell.subprocess.DEVNULL,
            )
            stdout, _stderr, interrupted = shell._communicate_live(
                proc, None, seen.append)
        finally:
            shell._LIVE_LIMIT = original

        self.assertFalse(interrupted)
        # The UI saw a bounded amount plus the "truncated" notice...
        live = "".join(seen)
        self.assertIn("abcdefghij", live)
        self.assertNotIn("uvwxyz", live)
        self.assertEqual(len([t for t in seen if "实时输出" in t]), 1)
        # ...while the tool result is complete.
        self.assertEqual(stdout, "abcdefghijklmnopqrstuvwxyz")

    def test_live_mode_ignores_the_timeout(self):
        # 1.2s of work against a 1s timeout: the timed run fails, the live run
        # must not.
        self.assertFalse(_run("sleep 1.2; echo done", timeout=1)["success"])
        result = _run("sleep 1.2; echo done", timeout=1, live_output=True)
        self.assertTrue(result["success"], result)
        self.assertIn("done", result["stdout"])
        self.assertTrue(result["live_output"])
        self.assertGreaterEqual(result["duration_s"], 1.0)

    def test_stop_still_kills_a_live_command(self):
        cancel = TurnCancel()
        with turn_context(platform="cli", cancel=cancel):
            timer = threading.Timer(0.4, cancel.set)
            timer.start()
            started = time.monotonic()
            result = _run("sleep 30", live_output=True)
            elapsed = time.monotonic() - started
            timer.cancel()

        self.assertLess(elapsed, 10.0)
        self.assertFalse(result["success"])
        self.assertTrue(result["canceled"])


class EmitterTest(unittest.TestCase):
    def setUp(self):
        self._saved_hooks = shell._HOOKS
        shell._HOOKS = None

    def tearDown(self):
        shell._HOOKS = self._saved_hooks

    def test_no_listener_means_no_emitter(self):
        self.assertIsNone(shell._live_emitter())

    def test_emitter_forwards_the_call_id(self):
        hooks = HookManager()
        received: list[dict] = []
        hooks.on("tool:live_output", lambda **kw: received.append(kw), owner=object())
        shell._HOOKS = hooks
        emit = shell._live_emitter()
        self.assertIsNotNone(emit)
        emit("hello")
        self.assertEqual(received, [{"call_id": "", "name": "execute_shell",
                                     "text": "hello"}])

    def test_a_registry_call_reaches_the_listener_with_its_id(self):
        """The whole chain: registry -> ContextVar -> hook -> listener."""
        hooks = HookManager()
        chunks: list[dict] = []
        hooks.on("tool:live_output",
                 lambda **kw: chunks.append(kw), owner=object())
        registry = ToolRegistry(record_usage=False)
        shell.ShellPlugin().on_load(_Ctx(registry, hooks))

        with turn_context(platform="web"):
            output = registry.execute(
                "execute_shell",
                {"command": "printf live", "live_output": True},
                call_id="call_live_1")

        self.assertTrue(json.loads(output)["success"], output)
        self.assertTrue(chunks)
        self.assertEqual({c["call_id"] for c in chunks}, {"call_live_1"})
        self.assertIn("live", "".join(c["text"] for c in chunks))


class CallIdTest(unittest.TestCase):
    def test_handler_sees_the_call_id_and_it_is_reset(self):
        registry = ToolRegistry(record_usage=False)
        seen: list[str | None] = []

        def handler() -> str:
            seen.append(current_call_id())
            return "ok"

        registry.register(ToolDef(name="probe", description="", parameters={},
                                  handler=handler), owner=object())
        self.assertIsNone(current_call_id())
        registry.execute("probe", {}, call_id="call_123")
        self.assertEqual(seen, ["call_123"])
        # ``execute`` must not leak the id to whatever runs next.
        self.assertIsNone(current_call_id())


class SchemaTest(unittest.TestCase):
    def test_live_output_is_an_optional_boolean(self):
        registry = ToolRegistry(record_usage=False)
        shell.ShellPlugin().on_load(_Ctx(registry))
        definition = registry.get("execute_shell").to_openai_format()
        parameters = definition["function"]["parameters"]
        self.assertEqual(parameters["properties"]["live_output"]["type"], "boolean")
        self.assertNotIn("live_output", parameters["required"])
        self.assertIn("live_output", parameters["properties"]["timeout"]["description"])


class _Ctx:
    """Just enough of ``PluginContext`` for ``on_load``."""

    def __init__(self, registry, hooks=None):
        self.tool_registry = registry
        self.hook_manager = hooks or HookManager()


if __name__ == "__main__":
    unittest.main()
