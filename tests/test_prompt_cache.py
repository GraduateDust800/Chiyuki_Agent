"""The system prompt must stay clock-free so prefix caching can hit.

Provider-side prefix caches (DeepSeek ``prompt_cache_hit_tokens``, OpenAI /
gateway ``prompt_tokens_details.cached_tokens``) only help when the request
prefix is byte-for-byte identical. A wall-clock line in ``## Environment``
used to invalidate every byte after it once a minute, so the date now travels
in the per-turn ``<time_info>`` context injection (``plugins/datetime_info.py``)
instead.

These tests pin that split:

* the built system prompt contains no clock reading and is stable across builds;
* the ``<time_info>`` injection reaches the *user* message;
* the plugin's payload still carries date, weekday, time and timezone.
"""
from __future__ import annotations

import re
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace

from plugins.datetime_info import Time, _time_injection
from src.chat import ChatSession
from src.hooks import HookManager
from src.modes import Mode

CLOCK_RE = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}")
TIME_RE = re.compile(r"\b\d{2}:\d{2}:\d{2}\b")


def _owner() -> object:
    return SimpleNamespace(name="datetime_info")


def _build_mode() -> Mode:
    return Mode.from_dict(
        {"id": "build", "name": "Build", "description": "Full access"},
        source="user")


def _bare_session(mode: Mode) -> ChatSession:
    session = ChatSession.__new__(ChatSession)
    session.hook_manager = HookManager()
    session._profile = None
    session.umo = "web:session:test"
    session._mode = mode
    session._tmp = tempfile.mkdtemp()
    session._workspace = session._tmp
    session.main_client = SimpleNamespace(
        model="test-model", character_id="cid", system_prompt="persona")
    session.tool_registry = None
    return session


class SystemPromptClockFreeTest(unittest.TestCase):
    def setUp(self):
        self.session = _bare_session(_build_mode())

    def test_no_clock_in_system_prompt(self):
        content = self.session._build_system_message()["content"]
        self.assertNotIn("Current date and time", content)
        self.assertIsNone(CLOCK_RE.search(content))
        self.assertIsNone(TIME_RE.search(content))

    def test_points_the_model_at_the_user_message(self):
        content = self.session._build_system_message()["content"]
        self.assertIn("## Environment", content)
        self.assertIn("<time_info>", content)

    def test_builds_are_identical(self):
        first = self.session._build_system_message()["content"]
        second = self.session._build_system_message()["content"]
        self.assertEqual(first, second)

    def test_persona_only_mode_is_clock_free_too(self):
        mode = Mode.from_dict(
            {"id": "daily", "name": "日常", "persona_only": True},
            source="user")
        content = _bare_session(mode)._build_system_message()["content"]
        self.assertIsNone(CLOCK_RE.search(content))
        self.assertIsNone(TIME_RE.search(content))


class TimeInjectionTest(unittest.TestCase):
    def test_payload_has_date_weekday_time_and_zone(self):
        content = _time_injection("hi").content
        now = datetime.now()
        self.assertIn(f"Current date: {now.date()}", content)
        self.assertIn(now.strftime("%A"), content)
        self.assertIn("Current time:", content)
        self.assertIn("Timezone:", content)
        self.assertTrue(content.endswith("\n"))

    def test_plugin_injects_into_the_user_message(self):
        session = _bare_session(_build_mode())
        Time().on_load(SimpleNamespace(
            tool_registry=SimpleNamespace(register=lambda *a, **k: None),
            hook_manager=session.hook_manager))
        text = session._build_user_message_with_injections("hello", platform="web")
        self.assertIn("<time_info>", text)
        self.assertIn("Current date:", text)
        # The clock must not leak into the cached system prefix.
        self.assertNotIn("Current date:", session._build_system_message()["content"])
        # Injection sits before the user text.
        self.assertLess(text.index("<time_info>"), text.index("hello"))


if __name__ == "__main__":
    unittest.main()
