"""Opt-in conversation guidance for pure-chat modes.

``message:prompt_injections`` is the narrow channel the 「日常」 mode opens:
plugins may teach frontend conventions (message splitting, inline tags)
without gaining the ability to add task prompts through
``message:system_injections``. These tests pin the contract:

* the mode flag is serialised (so the WebUI round-trip cannot drop it);
* a non-opt-in mode never emits the hook;
* fragments are filtered by target, ordered by priority, and accept strings,
  dicts and ``PromptInjection`` objects;
* a system fragment ends up in the system prompt, a user fragment in the
  per-turn user message.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from src.chat import ChatSession
from src.hooks import HookManager
from src.modes import Mode
from src.plugin import PromptInjection, normalize_prompt_injection


class _Owner:
    name = "test_plugin"


def _daily_mode(**overrides) -> Mode:
    data = {
        "id": "daily", "name": "日常", "plugins": ["*"], "tools": None,
        "persona_only": True, "system_injections": False,
        "guidance_injections": True,
    }
    data.update(overrides)
    return Mode.from_dict(data, source="plugin")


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


class ModeFlagTest(unittest.TestCase):
    def test_flag_round_trips(self):
        mode = _daily_mode()
        self.assertTrue(mode.guidance_injections)
        self.assertTrue(mode.to_dict()["guidance_injections"])
        restored = Mode.from_dict(mode.to_dict(), source="plugin")
        self.assertTrue(restored.guidance_injections)

    def test_default_is_off(self):
        mode = Mode.from_dict({"id": "build", "name": "Build"}, source="user")
        self.assertFalse(mode.guidance_injections)

    def test_signature_separates_the_flag(self):
        off = _daily_mode(guidance_injections=False)
        on = _daily_mode(guidance_injections=True)
        self.assertNotEqual(off.signature(), on.signature())


class NormalizeTest(unittest.TestCase):
    def test_accepts_string_dict_and_context_injection(self):
        from src.plugin import ContextInjection
        self.assertEqual(normalize_prompt_injection("hi").content, "hi")
        self.assertEqual(
            normalize_prompt_injection({"content": "x", "priority": 3}).priority, 3)
        ctx = ContextInjection(tag="t", content="c", position="before")
        self.assertEqual(normalize_prompt_injection(ctx, "user").target, "user")

    def test_empty_values_are_ignored(self):
        self.assertIsNone(normalize_prompt_injection(None))
        self.assertIsNone(normalize_prompt_injection("   "))
        self.assertIsNone(normalize_prompt_injection({"content": ""}))


class GuidanceCollectionTest(unittest.TestCase):
    def test_non_opt_in_mode_never_emits(self):
        mode = _daily_mode(guidance_injections=False)
        session = _bare_session(mode)
        called = []
        session.hook_manager.on(
            "message:prompt_injections",
            lambda **_: called.append(1) or PromptInjection("t", "x"),
            owner=_Owner())
        self.assertEqual(session._collect_guidance_injections("system", mode), [])
        self.assertEqual(called, [])

    def test_target_filter_and_priority(self):
        session = _bare_session(_daily_mode())

        def hook(**_):
            return [
                PromptInjection("late", "late", target="system", priority=200),
                PromptInjection("early", "early", target="system", priority=10),
                PromptInjection("user-only", "user-only", target="user"),
                "plain string",
            ]

        session.hook_manager.on("message:prompt_injections", hook, owner=_Owner())
        system = session._collect_guidance_injections("system", session._mode)
        self.assertEqual([inj.content for inj in system],
                         ["early", "plain string", "late"])
        user = session._collect_guidance_injections("user", session._mode)
        self.assertEqual([inj.content for inj in user], ["user-only"])

    def test_user_fragment_is_wrapped_into_the_user_message(self):
        session = _bare_session(_daily_mode())

        def hook(**_):
            return PromptInjection(
                tag="qq_guidance", content="write --- to split",
                target="user", position="after")

        session.hook_manager.on("message:prompt_injections", hook, owner=_Owner())
        text = session._build_user_message_with_injections("hi", platform="web")
        self.assertIn("hi", text)
        self.assertIn("<qq_guidance>", text)
        self.assertIn("write --- to split", text)

    def test_system_fragment_lands_in_the_system_prompt(self):
        session = _bare_session(_daily_mode())

        def hook(**_):
            return PromptInjection(
                tag="qq_guidance", content="segment with blank lines",
                target="system")

        session.hook_manager.on("message:prompt_injections", hook, owner=_Owner())
        message = session._build_system_message()
        self.assertEqual(message["role"], "system")
        self.assertIn("## Plugin guidance", message["content"])
        self.assertIn("segment with blank lines", message["content"])
        # The task-injection channel stays closed in daily mode.
        self.assertNotIn("## Workspace", message["content"])


class WebUIGuidanceTest(unittest.TestCase):
    def test_split_hint_only_reaches_web_chat_guidance_modes(self):
        from plugins.web_ui import WebUIPlugin

        session = _bare_session(_daily_mode())
        plugin = WebUIPlugin()
        plugin._status["running"] = True
        session.hook_manager.on("message:prompt_injections",
                                plugin._prompt_guidance, owner=plugin)

        daily = session._collect_guidance_injections("system", session._mode)
        self.assertEqual(len(daily), 1)
        self.assertIn("[SPLIT]", daily[0].content)

        # Build/Plan do not opt into guidance, so the hook never runs there.
        build = Mode.from_dict(
            {"id": "build", "name": "Build", "plugins": ["*"]},
            source="user")
        session._mode = build
        self.assertEqual(
            session._collect_guidance_injections("system", build), [])

        # A QQ session sharing the process must not receive WebUI hints.
        session._mode = _daily_mode()
        session.umo = "qq:123"
        self.assertEqual(
            session._collect_guidance_injections("system", session._mode), [])


class DailyModeRegistrationTest(unittest.TestCase):
    def test_daily_mode_opens_guidance_but_not_task_injections(self):
        from plugins.daily_mode import DailyModePlugin

        captured = {}

        class FakeCtx:
            def register_mode(self, **kwargs):
                captured.update(kwargs)

        DailyModePlugin().on_load(FakeCtx())
        self.assertTrue(captured["guidance_injections"])
        self.assertFalse(captured["system_injections"])
        self.assertTrue(captured["persona_only"])
        self.assertFalse(captured["streaming"])
        self.assertIn("system_status", captured["plugins"])


if __name__ == "__main__":
    unittest.main()
