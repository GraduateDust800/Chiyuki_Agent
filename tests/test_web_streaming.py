"""Per-session streaming flag and pure-chat mode defaults.

Daily / companion modes must start with token streaming off so the finished
reply can be segmented and decorated with stickers before the first token is
shown. The composer may override that per session; switching back into a pure
chat mode turns it off again.

Run with::

    python -m unittest tests.test_web_streaming -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.chat import ChatSession  # noqa: E402
from src.modes import Mode, ModeManager  # noqa: E402
from plugins.web_ui import settings as web_settings  # noqa: E402
from plugins.web_ui import storage  # noqa: E402
from plugins.web_ui.session_manager import SessionManager  # noqa: E402


class _Client:
    character_id = "(Test)"
    system_prompt = "You are a test."
    model = "test-model"


class _ModeStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)
        self.base = base

        self.data = base / "Web"
        self.patches = [
            mock.patch.object(storage, "DATA_DIR", self.data),
            mock.patch.object(storage, "SESSIONS_DIR", self.data / "sessions"),
            mock.patch.object(storage, "INDEX_PATH", self.data / "index.json"),
            mock.patch.object(storage, "USERS_DIR", self.data / "users"),
            mock.patch.object(web_settings, "get_session_settings",
                              return_value={"inherit_workspace_digest": False}),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.modes = ModeManager(str(base / "modes.json"))
        self.modes.register_plugin_mode(
            Mode(id="daily", name="日常", persona_only=True, streaming=False),
            owner=object(),
        )
        self.modes.register_plugin_mode(
            Mode(id="waifu", name="陪伴", persona_only=True, streaming=False),
            owner=object(),
        )
        self.mgr = SessionManager(str(base / "workspace"))
        self.mgr.configure(_Client(), None, None, None, None,
                           mode_manager=self.modes)

    def _index_entry(self, sid: str) -> dict:
        for entry in storage.load_index(None):
            if entry.get("id") == sid:
                return entry
        raise AssertionError(f"{sid} missing from index")


class ModeStreamingDefaultTest(_ModeStoreTest):
    def test_mode_flag_round_trips(self):
        mode = Mode.from_dict({"id": "daily", "name": "日常", "streaming": False},
                              source="plugin")
        self.assertFalse(mode.streaming)
        self.assertFalse(mode.to_dict()["streaming"])
        self.assertFalse(Mode.from_dict(mode.to_dict(), source="plugin").streaming)

    def test_build_mode_defaults_to_streaming(self):
        mode = Mode.from_dict({"id": "build", "name": "Build"}, source="user")
        self.assertTrue(mode.streaming)

    def test_chat_mode_creation_starts_with_streaming_off(self):
        sid = self.mgr.create_session("chat", mode_id="daily")
        self.assertIs(self.mgr.streaming_enabled(sid), False)
        self.assertIs(self.mgr.get_meta(sid, None)["stream"], False)
        self.assertIs(self._index_entry(sid)["stream"], False)
        self.assertIs(storage.load_session_data(sid, None)["stream"], False)
        self.assertIs(self.mgr.list_sessions(None)[0]["stream"], False)

    def test_task_mode_creation_starts_with_streaming_on(self):
        sid = self.mgr.create_session("task")
        self.assertIs(self.mgr.streaming_enabled(sid), True)


class StreamingToggleTest(_ModeStoreTest):
    def test_explicit_choice_is_persisted(self):
        sid = self.mgr.create_session("chat", mode_id="daily")
        self.assertTrue(self.mgr.set_session_stream(sid, True, None))
        self.assertIs(self.mgr.streaming_enabled(sid), True)
        self.assertIs(self.mgr.get_meta(sid, None)["stream"], True)
        self.assertIs(storage.load_session_data(sid, None)["stream"], True)

        self.assertTrue(self.mgr.set_session_stream(sid, False, None))
        self.assertIs(self.mgr.streaming_enabled(sid), False)

    def test_switching_into_chat_mode_turns_streaming_off(self):
        sid = self.mgr.create_session("task")
        self.assertIs(self.mgr.streaming_enabled(sid), True)
        mode = self.mgr.set_session_mode(sid, "daily", None)
        self.assertIsNotNone(mode)
        self.assertIs(self.mgr.streaming_enabled(sid), False)

    def test_user_can_override_after_entering_chat_mode(self):
        sid = self.mgr.create_session("task")
        self.mgr.set_session_mode(sid, "waifu", None)
        self.mgr.set_session_stream(sid, True, None)
        self.assertIs(self.mgr.streaming_enabled(sid), True)
        # Re-applying the same chat mode is a mode switch; it disables again.
        self.mgr.set_session_mode(sid, "waifu", None)
        self.assertIs(self.mgr.streaming_enabled(sid), False)

    def test_setter_rejects_foreign_session(self):
        owner = "u1"
        storage.USERS_DIR.mkdir(parents=True, exist_ok=True)
        sid = self.mgr.create_session("owned", owner=owner)
        self.assertFalse(self.mgr.set_session_stream(sid, False, "u2"))
        self.assertFalse(self.mgr.set_session_stream("missing", False, owner))


class StreamingRestoreTest(_ModeStoreTest):
    def test_explicit_choice_survives_restore(self):
        sid = self.mgr.create_session("chat", mode_id="daily")
        self.mgr.set_session_stream(sid, True, None)
        entry = self._index_entry(sid)
        self.mgr._sessions.pop(sid, None)
        self.mgr._meta.pop(sid, None)
        self.mgr._restore_session(entry, None)
        self.assertIs(self.mgr.streaming_enabled(sid), True)

    def test_old_session_follows_its_mode(self):
        sid = "old00001"
        workspace = self.mgr.default_workspace_id(None)
        storage.save_index([{
            "id": sid,
            "name": "old",
            "created_at": "2026-01-01T00:00:00",
            "updated_at": "2026-01-01T00:00:00",
            "message_count": 1,
            "workspace_id": workspace,
            "mode": "daily",
        }], None)
        storage.save_session(sid, {
            "id": sid,
            "workspace_id": workspace,
            "mode": "daily",
            "history": [],
        }, None)
        self.mgr._restore_session(storage.load_index(None)[0], None)
        self.assertIs(self.mgr.streaming_enabled(sid), False)


if __name__ == "__main__":
    unittest.main()
