"""Per-session ``workspace_digest`` flag of the WebUI.

WebUI conversations can opt in/out of the ``<workspace_sessions>`` background
block. New sessions default to *off* (a fresh conversation must not look like it
remembers another one); old sessions keep *on* after a restart.

Run with::

    python -m unittest tests.test_web_session_digest -v
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.chat import ChatSession  # noqa: E402
from plugins.web_ui import settings as web_settings  # noqa: E402
from plugins.web_ui import storage  # noqa: E402
from plugins.web_ui.session_manager import SessionManager  # noqa: E402


class _Client:
    """The minimal main-model client a ``ChatSession`` needs at build time."""

    character_id = "(Test)"
    system_prompt = "You are a test."
    model = "test-model"


class SessionDigestFlagTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)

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

        self.mgr = SessionManager(str(base / "workspace"))
        self.mgr.configure(_Client(), None, None, None, None)

    def _index_entry(self, sid: str) -> dict:
        for entry in storage.load_index(None):
            if entry.get("id") == sid:
                return entry
        raise AssertionError(f"{sid} missing from index")

    # ------------------------------------------------------------------ create

    def test_new_session_defaults_to_clean(self):
        sid = self.mgr.create_session("hello")
        meta = self.mgr.get_meta(sid, None)
        self.assertIs(meta["workspace_digest"], False)
        session = self.mgr.get_session(sid, None)
        self.assertIsInstance(session, ChatSession)
        self.assertIs(session.workspace_digest, False)

        entry = self._index_entry(sid)
        self.assertIs(entry["workspace_digest"], False)
        data = storage.load_session_data(sid, None)
        self.assertIs(data["workspace_digest"], False)

    def test_explicit_inherit_is_persisted(self):
        sid = self.mgr.create_session("with-bg", workspace_digest=True)
        self.assertIs(self.mgr.get_meta(sid, None)["workspace_digest"], True)
        self.assertIs(self.mgr.get_session(sid, None).workspace_digest, True)
        self.assertIs(self._index_entry(sid)["workspace_digest"], True)
        self.assertIs(storage.load_session_data(sid, None)["workspace_digest"], True)
        self.assertIs(self.mgr.list_sessions(None)[0]["workspace_digest"], True)

    def test_config_default_is_followed_when_not_given(self):
        with mock.patch.object(web_settings, "get_session_settings",
                               return_value={"inherit_workspace_digest": True}):
            sid = self.mgr.create_session("from-config")
        self.assertIs(self.mgr.get_meta(sid, None)["workspace_digest"], True)

    # ----------------------------------------------------------------- toggle

    def test_setter_updates_live_session_and_disk(self):
        sid = self.mgr.create_session("toggle")
        self.assertTrue(self.mgr.set_session_workspace_digest(sid, True, None))
        self.assertIs(self.mgr.get_session(sid, None).workspace_digest, True)
        self.assertIs(self.mgr.get_meta(sid, None)["workspace_digest"], True)
        self.assertIs(self._index_entry(sid)["workspace_digest"], True)

        self.assertTrue(self.mgr.set_session_workspace_digest(sid, False, None))
        self.assertIs(self.mgr.get_session(sid, None).workspace_digest, False)
        self.assertIs(storage.load_session_data(sid, None)["workspace_digest"], False)

    def test_setter_rejects_foreign_session(self):
        owner = "u1"
        storage.USERS_DIR.mkdir(parents=True, exist_ok=True)
        sid = self.mgr.create_session("owned", owner=owner)
        self.assertFalse(self.mgr.set_session_workspace_digest(sid, True, "u2"))
        self.assertFalse(self.mgr.set_session_workspace_digest("missing", True, owner))

    # ----------------------------------------------------------------- restore

    def test_restore_keeps_the_flag(self):
        sid = self.mgr.create_session("restore", workspace_digest=True)
        entry = self._index_entry(sid)
        self.mgr._sessions.pop(sid, None)
        self.mgr._meta.pop(sid, None)

        self.mgr._restore_session(entry, None)
        self.assertIs(self.mgr.get_meta(sid, None)["workspace_digest"], True)
        self.assertIs(self.mgr.get_session(sid, None).workspace_digest, True)

    def test_old_session_without_the_field_stays_inheriting(self):
        sid = "old00001"
        storage.save_index([{
            "id": sid,
            "name": "old",
            "created_at": "2026-01-01T00:00:00",
            "updated_at": "2026-01-01T00:00:00",
            "message_count": 1,
            "workspace_id": self.mgr.default_workspace_id(None),
        }], None)
        storage.save_session(sid, {
            "id": sid,
            "workspace_id": self.mgr.default_workspace_id(None),
            "history": [],
        }, None)
        self.mgr._restore_session(storage.load_index(None)[0], None)
        self.assertIs(self.mgr.get_meta(sid, None)["workspace_digest"], True)
        self.assertIs(self.mgr.get_session(sid, None).workspace_digest, True)


class SessionConfigDefaultsTest(unittest.TestCase):
    def test_missing_section_defaults_to_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"user": {"name": "x"}}), encoding="utf-8")
            with mock.patch.object(web_settings, "WEB_CONFIG", path):
                self.assertIs(
                    web_settings.get_session_settings()["inherit_workspace_digest"],
                    False)

    def test_explicit_true_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({
                "session": {"inherit_workspace_digest": True},
            }), encoding="utf-8")
            with mock.patch.object(web_settings, "WEB_CONFIG", path):
                self.assertIs(
                    web_settings.get_session_settings()["inherit_workspace_digest"],
                    True)


if __name__ == "__main__":
    unittest.main()
