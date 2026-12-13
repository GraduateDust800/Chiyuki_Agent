"""Durable tool discovery: loaded tools survive a restart per conversation.

Cherry's Pi-durable runtime replays the deferred tools a session already
loaded; this project does the same through the session files of the frontends
that have them (QQ, WebUI). These tests pin the shared contract:

* ``ChatSession.tool_discovery_state()`` -> ``restore_tool_discovery()``
  round-trips;
* names that are no longer registered, or that point at meta tools, are
  dropped instead of resurrected;
* ``/clear`` empties the state;
* the QQ session file actually carries the state, so a new session object
  starts with yesterday's tool list.

Run with::

    python -m unittest tests.test_tool_discovery_durable -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.chat import ChatSession  # noqa: E402
from src.tool_discovery import make_tool_loader  # noqa: E402
from src.tools import ToolDef, ToolRegistry  # noqa: E402


def make_tool(name: str, *, meta: bool = False) -> ToolDef:
    return ToolDef(
        name=name,
        description="说明",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda **_: "ok",
        meta=meta,
    )


class FakeMainClient:
    model = "fake-model"
    character_id = "fake-character"
    system_prompt = "persona text"
    supports_vision = False


class FakeProcessor:
    char_delay = 0
    summarize_thinking = True
    thinking_group_size = 4
    terminal_output = False
    i18n = None


def make_registry() -> ToolRegistry:
    registry = ToolRegistry(record_usage=False)
    registry.set_disclosure(
        {"progressive": {"defer": {"strategy": "all"}}})
    for name in ("read_file", "web_search", "kb_search"):
        registry.register(make_tool(name))
    registry.register(make_tool_loader(registry))
    return registry


def make_session(registry: ToolRegistry | None = None) -> ChatSession:
    return ChatSession(
        FakeMainClient(),
        FakeProcessor(),
        summarizer=None,
        tool_registry=registry or make_registry(),
    )


class ChatSessionStateTest(unittest.TestCase):
    def test_state_round_trip(self):
        registry = make_registry()
        session = make_session(registry)
        session.activate_tools(["read_file", "web_search"])
        state = session.tool_discovery_state()
        self.assertEqual(state, {"loaded": ["read_file", "web_search"]})

        restored = make_session(registry)
        restored.restore_tool_discovery(state)
        self.assertEqual(restored.activated_tool_names(),
                         ["read_file", "web_search"])

    def test_bare_list_is_accepted(self):
        registry = make_registry()
        session = make_session(registry)
        session.restore_tool_discovery(["kb_search"])
        self.assertEqual(session.activated_tool_names(), ["kb_search"])

    def test_unknown_and_meta_names_are_dropped(self):
        registry = make_registry()
        session = make_session(registry)
        restored = session.restore_tool_discovery(
            {"loaded": ["read_file", "gone_plugin_tool", "search_tools", ""]})
        self.assertEqual(restored, ["read_file"])
        self.assertEqual(session.activated_tool_names(), ["read_file"])

    def test_restore_is_capped_by_max_active_tools(self):
        registry = make_registry()
        registry.set_disclosure({"progressive": {
            "defer": {"strategy": "all"}, "max_active_tools": 2}})
        session = make_session(registry)
        session.restore_tool_discovery(
            ["read_file", "web_search", "kb_search"])
        self.assertEqual(len(session.activated_tool_names()), 2)

    def test_disabled_discovery_restores_nothing(self):
        registry = make_registry()
        registry.set_disclosure({"enabled": False})
        session = make_session(registry)
        self.assertEqual(session.restore_tool_discovery(["read_file"]), [])
        self.assertEqual(session.activated_tool_names(), [])

    def test_reset_clears_the_state(self):
        session = make_session()
        session.activate_tools(["read_file"])
        session.reset_tool_discovery()
        self.assertEqual(session.tool_discovery_state(), {"loaded": []})


class QQPersistenceTest(unittest.TestCase):
    """The real session file path, redirected into a temp directory."""

    def setUp(self):
        from plugins.qq_adapter import session as qq_session

        self.qq_session = qq_session
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._old_dir = qq_session._DATA_DIR
        qq_session._DATA_DIR = Path(self.tmp.name)
        self.addCleanup(setattr, qq_session, "_DATA_DIR", self._old_dir)
        self.registry = make_registry()

    def make_manager(self):
        return self.qq_session.QQSessionManager(
            FakeMainClient(),
            None,
            cmd_registry=SimpleNamespace(get=lambda name: None,
                                          list_all=lambda *a, **k: []),
            tool_registry=self.registry,
            hook_manager=None,
            persist=True,
            workspace_root=self.tmp.name,
        )

    def test_loaded_tools_survive_a_restart(self):
        manager = self.make_manager()
        session = manager.get_session("group:42")
        session.activate_tools(["read_file", "web_search"])
        manager._save("group:42")

        # New manager = process restart: the in-memory cache is gone, the file
        # is not.
        restarted = self.make_manager()
        restored = restarted.get_session("group:42")
        self.assertEqual(restored.activated_tool_names(),
                         ["read_file", "web_search"])

    def test_old_session_files_without_the_field_still_load(self):
        manager = self.make_manager()
        path = manager._path_for("group:7")
        path.write_text('{"key": "group:7", "history": []}',
                        encoding="utf-8")
        session = manager.get_session("group:7")
        self.assertEqual(session.activated_tool_names(), [])

    def test_clear_resets_and_persists_the_empty_state(self):
        manager = self.make_manager()
        session = manager.get_session("group:9")
        session.activate_tools(["kb_search"])
        manager._save("group:9")
        session.reset_tool_discovery()
        manager._save("group:9")

        restarted = self.make_manager()
        self.assertEqual(restarted.get_session("group:9").activated_tool_names(),
                         [])


if __name__ == "__main__":
    unittest.main()
