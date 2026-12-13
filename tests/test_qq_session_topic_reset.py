"""``/session new|switch|delete`` must also reset the adapter's recent buffer.

The topic store swaps ``ChatSession.conversation_history``, but the QQ adapter
keeps its own per-chat ``_recent`` window and renders it as "最近聊天记录" into
every ``<qq_context>``. Without a notification the first turn of a brand-new
topic is still shown (and quotes) the previous conversation, which looks
exactly like ``/session new`` did nothing.
"""
from __future__ import annotations

import unittest

from plugins.qq_adapter.session import (QQSessionManager,
                                        session_command_resets_history)
from src.commands import COMMAND_DENIED, COMMAND_OK


class SessionCommandDetectionTest(unittest.TestCase):
    def test_history_swapping_subcommands_are_detected(self):
        for raw in ("session", "/session", "SESSION", " session "):
            with self.subTest(command=raw):
                self.assertTrue(session_command_resets_history(raw, ["new"]))
        for sub in ("new", "switch", "delete", "rm", "del", "NEW", "Switch"):
            with self.subTest(sub=sub):
                self.assertTrue(session_command_resets_history("session", [sub]))

    def test_read_only_subcommands_are_ignored(self):
        for args in ([], ["list"], ["ls"], ["help"], ["new-topic"]):
            with self.subTest(args=args):
                self.assertFalse(session_command_resets_history("session", args))

    def test_other_commands_are_ignored(self):
        for name in ("clear", "compact", "stop", "mode"):
            with self.subTest(name=name):
                self.assertFalse(session_command_resets_history(name, ["new"]))


class _FakeRegistry:
    """Registry that only records what was executed."""

    def __init__(self, status: str = COMMAND_OK, output: str = "已新建会话"):
        self.status = status
        self.output = output
        self.calls = []

    def execute_detailed(self, name, args):
        self.calls.append((name, args))
        return self.status, self.output


class _FakeSession:
    profile = None
    active_mode = None
    active_mode_id = "build"

    def __init__(self, registry):
        self.cmd_registry = registry


def _manager(registry):
    """A ``QQSessionManager`` with the caches it needs for ``run_command``."""
    manager = QQSessionManager.__new__(QQSessionManager)
    manager._persist = False
    manager._mode_manager = None
    manager._i18n = None
    manager._sessions = {}
    manager._locks = {}
    manager._turn_counts = {}
    session = _FakeSession(registry)
    manager.get_session = lambda key: session
    manager._saved = []
    manager._save = lambda key: manager._saved.append(key)
    return manager, session


class TopicNotificationTest(unittest.TestCase):
    def test_new_and_switch_notify_the_frontend(self):
        for raw in ("/session new", "/session switch 2",
                    "/session delete 3", "/session rm 1"):
            with self.subTest(raw=raw):
                registry = _FakeRegistry()
                manager, _session = _manager(registry)
                seen = []
                manager.set_topic_hook(seen.append)

                status, _ = manager.run_command("group:1", raw)

                self.assertEqual(status, COMMAND_OK)
                self.assertEqual(seen, ["group:1"])

    def test_list_does_not_notify(self):
        registry = _FakeRegistry()
        manager, _session = _manager(registry)
        seen = []
        manager.set_topic_hook(seen.append)

        manager.run_command("group:1", "/session list")

        self.assertEqual(seen, [])

    def test_failed_command_does_not_notify(self):
        registry = _FakeRegistry(status=COMMAND_DENIED, output="")
        manager, _session = _manager(registry)
        seen = []
        manager.set_topic_hook(seen.append)

        manager.run_command("group:1", "/session new")

        self.assertEqual(seen, [])

    def test_a_failing_hook_never_breaks_the_command(self):
        registry = _FakeRegistry()
        manager, _session = _manager(registry)

        def boom(_key):
            raise RuntimeError("adapter gone")

        manager.set_topic_hook(boom)
        status, output = manager.run_command("group:1", "/session new")

        self.assertEqual(status, COMMAND_OK)
        self.assertEqual(output, "已新建会话")

    def test_no_hook_is_harmless(self):
        registry = _FakeRegistry()
        manager, _session = _manager(registry)
        status, _ = manager.run_command("group:1", "/session new")
        self.assertEqual(status, COMMAND_OK)


class AdapterBufferResetTest(unittest.TestCase):
    def test_topic_change_drops_recent_and_pending_buffers(self):
        from plugins.qq_adapter.adapter import QQAdapter

        class Fake:
            _on_context_cleared = QQAdapter._on_context_cleared
            _on_topic_changed = QQAdapter._on_topic_changed
            _dbg = lambda self, message, *args: None  # noqa: E731

            def __init__(self):
                import threading

                self._lock = threading.RLock()
                self._recent = {"group:1": ["old"], "group:2": ["other"]}
                self._pending = {"group:1": {"batch": True}}
                self._gen = {"group:1": 7}

        fake = Fake()
        fake._on_topic_changed("group:1")

        self.assertNotIn("group:1", fake._recent)
        self.assertNotIn("group:1", fake._pending)
        # Another chat's buffers must survive, and the bumped generation
        # invalidates debounce tasks that belong to the old topic.
        self.assertEqual(fake._recent["group:2"], ["other"])
        self.assertEqual(fake._gen["group:1"], 8)


if __name__ == "__main__":
    unittest.main()
