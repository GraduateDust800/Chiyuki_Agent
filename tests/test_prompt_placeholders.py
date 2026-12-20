"""Persona system prompts may carry ``{PLACEHOLDER}`` tokens.

The tokens are expanded only in the copy sent to the model: the stored text
(config.json / personas.json / a profile's persona block) is what the admin
pages edit, so it must never be rewritten with the rendered values.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from src.chat import ChatSession
from src.hooks import HookManager
from src.modes import Mode
from src.prompt_placeholders import (
    CLOCK_PLACEHOLDERS,
    PLACEHOLDER_NAMES,
    build_context,
    find_placeholders,
    render_prompt,
)


def _bare_session(mode: Mode, system_prompt: str, profile=None) -> ChatSession:
    session = ChatSession.__new__(ChatSession)
    session.hook_manager = HookManager()
    session._profile = profile
    session.umo = "web:session:test"
    session._mode = mode
    session._tmp = tempfile.mkdtemp()
    session._workspace = session._tmp
    session.main_client = SimpleNamespace(
        model="test-model", character_id="cid", system_prompt=system_prompt)
    session.tool_registry = None
    return session


class RenderPromptTest(unittest.TestCase):
    def test_replaces_known_tokens_in_both_spellings(self):
        ctx = build_context(character_id="cid", model="m", now=datetime(
            2026, 12, 15, 19, 38, 43, tzinfo=timezone.utc))
        out = render_prompt(
            "id={CHARACTER_ID} model={{MODEL}} date={DATE} on {DATETIME}", ctx)
        self.assertEqual(out, "id=cid model=m date=2026-12-15 on 2026-12-15 19:38:43")

    def test_every_documented_placeholder_has_a_value(self):
        ctx = build_context(now=datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(sorted(ctx), sorted(PLACEHOLDER_NAMES))
        rendered = render_prompt(" ".join("{%s}" % n for n in PLACEHOLDER_NAMES), ctx)
        self.assertEqual(find_placeholders(rendered), [])

    def test_unknown_and_lowercase_braces_are_left_alone(self):
        ctx = build_context(character_id="cid")
        text = 'keep {WINDOWCLASS} and {name} and {"json": true}'
        self.assertEqual(render_prompt(text, ctx), text)
        self.assertEqual(find_placeholders(text), ["WINDOWCLASS"])

    def test_empty_template_and_no_braces(self):
        ctx = build_context()
        self.assertEqual(render_prompt("", ctx), "")
        self.assertEqual(render_prompt(None, ctx), "")
        self.assertEqual(render_prompt("plain", ctx), "plain")

    def test_values_are_not_reparsed(self):
        ctx = build_context(character_id="{MODEL}", model="real")
        # A single pass: the value's own braces must not be expanded again.
        self.assertEqual(render_prompt("{CHARACTER_ID}", ctx), "{MODEL}")

    def test_clock_tokens(self):
        now = datetime(2026, 12, 15, 19, 38, 43, tzinfo=timezone.utc)
        ctx = build_context(now=now)
        self.assertEqual(ctx["TIME"], "19:38:43")
        self.assertEqual(ctx["WEEKDAY"], "Tuesday")
        self.assertEqual(ctx["TIMEZONE"], "UTC")
        self.assertTrue(set(CLOCK_PLACEHOLDERS) <= set(ctx))


class SessionIntegrationTest(unittest.TestCase):
    def _mode(self, persona_only=False):
        data = {"id": "build", "name": "Build", "description": "Full access"}
        if persona_only:
            data["persona_only"] = True
        return Mode.from_dict(data, source="user")

    def test_system_message_contains_rendered_values(self):
        session = _bare_session(
            self._mode(), "You are {CHARACTER_ID} on {MODEL} in {WORKSPACE} ({UNKNOWN})")
        content = session._build_system_message()["content"]
        self.assertIn("You are cid on test-model in " + session._tmp, content)
        self.assertIn("({UNKNOWN})", content)
        # The stored persona is not rewritten.
        self.assertIn("{CHARACTER_ID}", session.main_client.system_prompt)

    def test_persona_only_mode_renders_too(self):
        session = _bare_session(self._mode(persona_only=True), "Bot {{BOT_NAME}} / mode {MODE_NAME}")
        content = session._build_system_message()["content"]
        self.assertIn("Bot cid / mode Build", content)

    def test_profile_bot_name_and_persona_win(self):
        profile = SimpleNamespace(
            bot_name="Chiyuki",
            persona={"character_id": "neko", "system_prompt": "I am {BOT_NAME} ({CHARACTER_ID})"})
        session = _bare_session(self._mode(), "ignored", profile=profile)
        self.assertIn("I am Chiyuki (neko)", session._build_system_message()["content"])

    def test_prompt_without_tokens_is_untouched(self):
        session = _bare_session(self._mode(), "persona {name} stays")
        self.assertIn("persona {name} stays", session._build_system_message()["content"])


if __name__ == "__main__":
    unittest.main()
