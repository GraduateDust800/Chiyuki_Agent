"""``/session`` must answer in the WebUI instead of refusing outright.

The WebUI keeps its conversations in its own per-account store and switches
them from the sidebar, so the command only serves the read-only views there:
``/session id`` (the current session id and counts) and ``/session list``
(the sidebar's conversations, current one marked). These tests pin that
rendering plus the UMO helpers behind it.
"""
from __future__ import annotations

import unittest

from plugins import admin
from src.session_context import bind_session


class _Ctx:
    """Minimal PluginContext.t() stand-in (default string, formatted)."""

    def t(self, key, default=None, **kwargs):
        text = default or key
        if kwargs:
            try:
                return text.format(**kwargs)
            except (KeyError, IndexError, ValueError):
                return text
        return text


class _Session:
    workspace = "/tmp/workspace"
    active_mode_id = "build"

    def __init__(self, umo, history):
        self.umo = umo
        self.conversation_history = history


def _history(turns=1):
    items = []
    for index in range(turns):
        items.append({"role": "user", "content": f"q{index}"})
        items.append({"role": "assistant", "content": f"a{index}"})
    return items


class UmoHelperTest(unittest.TestCase):
    def test_platform_and_web_id(self):
        self.assertEqual(admin._session_platform("web:session:abc123"), "web")
        self.assertEqual(admin._session_platform("qq:group:1"), "qq")
        self.assertEqual(admin._session_platform("cli:local:default"), "cli")
        self.assertEqual(admin._web_session_id("web:session:abc123"), "abc123")
        self.assertEqual(admin._web_session_id("qq:group:1"), "")


class SessionInfoTest(unittest.TestCase):
    def test_web_info_shows_the_session_id(self):
        session = _Session("web:session:ef001f21", _history())
        with bind_session(session):
            text = admin._render_session_info(
                _Ctx(), session, session.umo, session.conversation_history,
                name="Test chat")
        self.assertIn("ef001f21", text)
        self.assertIn("WebUI", text)
        self.assertIn("Test chat", text)
        self.assertIn("1 条消息", text)
        # The storage key is reported as-is, the id without its UMO prefix.
        self.assertIn("web:session:ef001f21", text)

    def test_info_uses_plain_layout_for_qq(self):
        session = _Session("qq:group:987654321", _history())
        with bind_session(session):
            text = admin._render_session_info(
                _Ctx(), session, session.umo, session.conversation_history)
        self.assertNotIn("##", text)
        self.assertIn("  ", text)  # aligned plain-text rows
        self.assertIn("QQ", text)
        # No topic was supplied, so the UMO doubles as the identifier.
        self.assertIn("qq:group:987654321", text)


class WebSessionListTest(unittest.TestCase):
    def setUp(self):
        self._original = admin._web_session_index
        admin._web_session_index = lambda sid: (None, {"id": sid,
                                                       "name": "current"}, [
            {"id": "aaaa1111", "name": "older chat", "message_count": 1,
             "updated_at": "2026-11-01T00:00:00"},
            {"id": "ef001f21", "name": "current", "message_count": 9,
             "updated_at": "2026-11-02T00:00:00"},
        ])

    def tearDown(self):
        admin._web_session_index = self._original

    def test_list_marks_current_and_points_at_the_sidebar(self):
        session = _Session("web:session:ef001f21", _history())
        with bind_session(session):
            text = admin._render_web_session_list(
                _Ctx(), session, session.umo, session.conversation_history)
        self.assertIn("older chat", text)
        self.assertIn("ef001f21", text)
        self.assertIn("▶", text)
        self.assertIn("侧边栏", text)
        # The live history overrides a possibly stale index count.
        self.assertIn("1 条消息", text)


if __name__ == "__main__":
    unittest.main()
