"""QQ adapter: live OneBot status + daily-mode conversation guidance.

``status(probe=True)`` queries ``get_status`` / ``get_version_info`` and caches
the result, so ``/status`` can show the real implementation / online state
without the control panel ever blocking on a slow bot. ``prompt_guidance()``
is what the adapter contributes to the daily mode's opt-in guidance channel.
"""
from __future__ import annotations

import threading
import unittest
from types import SimpleNamespace

from plugins.qq_adapter.adapter import QQAdapter
from src.plugin import PromptInjection


class _FakeOneBot:
    def __init__(self, connected=True):
        self.connected = connected
        self.calls = []

    def is_connected(self):
        return self.connected

    def call_action(self, action, params=None, timeout=None, wait_extra=5.0):
        self.calls.append((action, timeout, wait_extra))
        if action == "get_status":
            return {"status": "ok", "retcode": 0, "data": {
                "online": True, "good": True,
                "stat": {"message_received": 7, "message_sent": 2}}}
        if action == "get_version_info":
            return {"status": "ok", "retcode": 0, "data": {
                "app_name": "NapCat", "app_version": "4.8.0",
                "protocol_version": "v11"}}
        raise AssertionError(action)


def _bare_adapter(connected=True):
    adapter = QQAdapter.__new__(QQAdapter)
    adapter._onebot = _FakeOneBot(connected)
    adapter._config_conn = {"mode": "forward"}
    adapter._dialect = SimpleNamespace(name="generic", label="通用 OneBot")
    adapter._self_ids = {"123456"}
    adapter._started = True
    adapter._status_cfg = {"enabled": True, "timeout": 1, "cache_seconds": 30}
    adapter._status_cache = {}
    adapter._status_cache_at = 0.0
    adapter._status_error = ""
    adapter._status_lock = threading.Lock()
    adapter._status_probing = False
    adapter._debug = {}
    return adapter


class StatusProbeTest(unittest.TestCase):
    def test_probe_collects_onebot_status_and_version(self):
        adapter = _bare_adapter()
        state = adapter.status(probe=True)
        self.assertTrue(state["connected"])
        self.assertEqual(state["onebot"]["online"], True)
        self.assertEqual(state["onebot"]["app_name"], "NapCat")
        self.assertEqual(state["onebot"]["stat"]["message_received"], 7)
        actions = [call[0] for call in adapter._onebot.calls]
        self.assertEqual(actions, ["get_status", "get_version_info"])
        # A short timeout is passed so an unresponsive implementation cannot
        # hold the status command for long.
        self.assertTrue(all(call[1] == 1 for call in adapter._onebot.calls))

    def test_disconnected_never_calls_onebot(self):
        adapter = _bare_adapter(connected=False)
        state = adapter.status(probe=True)
        self.assertFalse(state["connected"])
        self.assertIsNone(state["onebot"])
        self.assertEqual(adapter._onebot.calls, [])

    def test_cache_avoids_a_second_query(self):
        adapter = _bare_adapter()
        adapter._status_cache = {"online": True}
        adapter._status_cache_at = 9e18  # far future: still fresh
        state = adapter.status(probe=True)
        self.assertEqual(adapter._onebot.calls, [])
        self.assertTrue(state["onebot"]["online"])

    def test_status_disabled_skips_probe(self):
        adapter = _bare_adapter()
        adapter._status_cfg = {"enabled": False}
        state = adapter.status(probe=True)
        self.assertEqual(adapter._onebot.calls, [])
        self.assertIsNone(state["onebot"])


class GuidanceTest(unittest.TestCase):
    def _adapter(self, marker=True, inline=True):
        adapter = QQAdapter.__new__(QQAdapter)
        adapter._started = True
        adapter._self_ids = set()
        adapter._reply_cfg = {
            "segmentation": {
                "enabled": True,
                "marker": {"enabled": marker, "text": "---", "prompt_hint": True},
            },
            "inline_directives": {
                "enabled": inline, "allow_mention": True,
                "allow_quote": True, "allow_at_all": False, "prompt_hint": True,
            },
        }
        adapter._inline_cfg = adapter._reply_cfg["inline_directives"]
        return adapter

    def test_guidance_mentions_the_configured_marker(self):
        guidance = self._adapter().prompt_guidance()
        self.assertIsInstance(guidance, PromptInjection)
        self.assertEqual(guidance.target, "system")
        self.assertIn("---", guidance.content)
        self.assertIn("空行分段", guidance.content)
        self.assertIn("<mention", guidance.content)
        self.assertIn("[NO_REPLY]", guidance.content)

    def test_disabled_features_are_not_advertised(self):
        guidance = self._adapter(marker=False, inline=False).prompt_guidance()
        self.assertNotIn("---", guidance.content)
        self.assertNotIn("<mention", guidance.content)

    def test_not_started_returns_none(self):
        adapter = self._adapter()
        adapter._started = False
        self.assertIsNone(adapter.prompt_guidance())


if __name__ == "__main__":
    unittest.main()
