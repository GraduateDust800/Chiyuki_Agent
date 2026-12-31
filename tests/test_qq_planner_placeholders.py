"""Placeholders in the QQ planner's ``decision.system_prompt``.

``{character_id}`` / ``{character_name}`` / ``{bot_name}`` / ``{model}`` and
the clock tokens are resolved right before the decision prompt is sent; the
core's upper-case spellings (``{CHARACTER_ID}``, ``{TIME}`` ...) work too.
Unknown tokens - and tokens whose value is empty - are kept verbatim so a
misconfigured prompt shows up in the debug log instead of silently collapsing.

Run with::

    python -m unittest tests.test_qq_planner_placeholders -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plugins.qq_adapter.decider import (  # noqa: E402
    DECISION_PLACEHOLDERS,
    ReplyDecider,
    build_decider,
    render_decision_prompt,
)


class FakeSummary:
    def __init__(self, reply: str = '{"action": "skip"}', model: str = "planner-x"):
        self.reply = reply
        self.model = model
        self.calls: list = []

    def summarize(self, system_prompt, user_prompt, temperature=None,
                  max_tokens=None, **kwargs):
        self.calls.append({"system": system_prompt, "user": user_prompt})
        return self.reply


class RenderFunctionTest(unittest.TestCase):
    CTX = {"character_id": "cid", "character_name": "Name", "TIME": "12:00:00",
           "time": "12:00:00", "empty": ""}

    def test_lower_and_upper_case_spellings(self):
        self.assertEqual(render_decision_prompt("{character_id}", self.CTX), "cid")
        self.assertEqual(render_decision_prompt("{CHARACTER_ID}", self.CTX), "{CHARACTER_ID}")
        self.assertEqual(render_decision_prompt("{time}", self.CTX), "12:00:00")
        self.assertEqual(render_decision_prompt("{TIME}", self.CTX), "12:00:00")

    def test_double_brace_spelling(self):
        self.assertEqual(render_decision_prompt("{{character_name}}!", self.CTX), "Name!")

    def test_unknown_token_kept(self):
        # Lower-case braces used by other template layers must survive.
        self.assertEqual(render_decision_prompt("{name} {0} {foo_bar}", self.CTX),
                         "{name} {0} {foo_bar}")

    def test_empty_value_kept(self):
        self.assertEqual(render_decision_prompt("<{empty}>", self.CTX), "<{empty}>")

    def test_json_example_untouched(self):
        # A literal JSON example in the prompt is not a token.
        text = '例如 {"action": "reply", "reason": "x"}'
        self.assertEqual(render_decision_prompt(text, self.CTX), text)

    def test_no_braces_fast_path(self):
        self.assertEqual(render_decision_prompt("plain", self.CTX), "plain")
        self.assertEqual(render_decision_prompt("", self.CTX), "")


class DeciderContextTest(unittest.TestCase):
    def test_fallbacks(self):
        d = ReplyDecider(FakeSummary(), {"enabled": True})
        ctx = d.placeholder_context()
        self.assertEqual(ctx["character_id"], "")
        self.assertEqual(ctx["character_name"], "")
        self.assertEqual(ctx["bot_name"], "")
        self.assertEqual(ctx["model"], "planner-x")
        self.assertEqual(ctx["time"], ctx["TIME"])

        d = ReplyDecider(FakeSummary(), {"enabled": True}, character_id="cid")
        ctx = d.placeholder_context()
        self.assertEqual(ctx["character_name"], "cid")   # no display name -> id
        self.assertEqual(ctx["bot_name"], "cid")         # no bot name -> character_name
        self.assertEqual(ctx["CHARACTER_ID"], "cid")     # core spelling mirrors it

        d = ReplyDecider(FakeSummary(), {"enabled": True}, character_id="cid",
                         character_name="Name", bot_name="Bot")
        ctx = d.placeholder_context()
        self.assertEqual(ctx["character_name"], "Name")
        self.assertEqual(ctx["bot_name"], "Bot")
        self.assertEqual(ctx["BOT_NAME"], "Bot")

    def test_mandatory_placeholders_listed(self):
        self.assertIn("character_id", DECISION_PLACEHOLDERS)
        self.assertIn("character_name", DECISION_PLACEHOLDERS)


class DeciderPromptTest(unittest.TestCase):
    def test_system_prompt_and_persona_are_rendered(self):
        client = FakeSummary()
        decider = ReplyDecider(
            client, {"enabled": True, "system_prompt": "你是{character_name}({character_id})，"
                      "群里叫{bot_name}。现在 {time}。未知的 {whatever} 保留。"},
            persona="我是{{character_name}}，模型 {model}。", character_id="cid",
            character_name="Name", bot_name="Bot")
        decider.decide([], [], "QQ群")
        system = client.calls[0]["system"]
        self.assertIn("你是Name(cid)，群里叫Bot。现在 ", system)
        self.assertNotIn("{character_name}", system)
        self.assertIn("{whatever}", system)
        self.assertIn("【角色设定】\n我是Name，模型 planner-x。", system)
        # The JSON contract is appended after rendering and stays intact.
        self.assertIn('{"action": "reply|skip"', system)

    def test_prompt_without_tokens_is_unchanged(self):
        client = FakeSummary()
        decider = ReplyDecider(client, {"enabled": True, "system_prompt": "SYS"},
                               persona="PERSONA", character_id="cid")
        decider.decide([], [], "QQ群")
        system = client.calls[0]["system"]
        self.assertTrue(system.startswith("SYS\n\n【角色设定】\nPERSONA\n\n"))


class BuildDeciderTest(unittest.TestCase):
    CFG = {"enabled": True, "api_key": "k", "base_url": "http://x/v1", "model": "m"}

    def test_falls_back_to_main_model_character(self):
        app = SimpleNamespace(main_model=SimpleNamespace(
            api_key="k", base_url="http://x/v1", model="m",
            character_id="cid", system_prompt="PERSONA"))
        with mock.patch("plugins.qq_adapter.decider._lookup_persona_name",
                        return_value="Display") as lookup:
            d = build_decider(self.CFG, app)
        lookup.assert_called_once_with("cid")
        self.assertEqual(d.character_id, "cid")
        self.assertEqual(d.character_name, "Display")
        self.assertEqual(d.persona, "PERSONA")

    def test_explicit_values_win(self):
        d = build_decider(self.CFG, None, persona="P", character_id="x",
                          character_name="N", bot_name="B")
        self.assertEqual((d.character_id, d.character_name, d.bot_name), ("x", "N", "B"))

    def test_lookup_failure_is_soft(self):
        # ``find_persona`` blowing up (or the store being unreadable) must not
        # take the decider down with it; the id is used as the name instead.
        app = SimpleNamespace(main_model=SimpleNamespace(
            api_key="k", base_url="http://x/v1", model="m",
            character_id="cid", system_prompt="P"))
        with mock.patch("src.personas.find_persona", side_effect=RuntimeError("boom")):
            d = build_decider(self.CFG, app)
        self.assertEqual(d.character_name, "cid")


class AdapterEffectiveDeciderTest(unittest.TestCase):
    """``_effective_decider`` passes the chat's persona id / bot name through."""

    def _adapter(self, profile, bot_name="Bot", nickname="Bot"):
        from plugins.qq_adapter.adapter import QQAdapter

        adapter = QQAdapter.__new__(QQAdapter)
        adapter._profile_planner = lambda key: (profile, {})
        adapter._base_persona = "BASE"
        adapter._base_character_id = "base-cid"
        adapter._decision_cfg = {"enabled": True, "api_key": "k",
                                 "base_url": "http://x/v1", "model": "m"}
        adapter._app_config = None
        adapter._decider_cache = {}
        # Mirrors the real helper: no key -> global nickname, key -> chat's name.
        adapter._bot_display_name = lambda key=None: bot_name if key else nickname
        adapter.decider = SimpleNamespace(character_id="base-cid", bot_name=nickname)
        return adapter

    def test_same_identity_reuses_base_decider(self):
        profile = SimpleNamespace(id="p1", persona=None)
        adapter = self._adapter(profile)
        self.assertIs(adapter._effective_decider("group:1"), adapter.decider)

    def test_profile_persona_builds_decider_with_its_identity(self):
        profile = SimpleNamespace(id="p2", persona={"character_id": "cid2", "system_prompt": "P2"})
        adapter = self._adapter(profile, bot_name="Other")
        d = adapter._effective_decider("group:1")
        self.assertIsNot(d, adapter.decider)
        self.assertEqual(d.character_id, "cid2")
        self.assertEqual(d.bot_name, "Other")
        self.assertEqual(d.persona, "P2")
        # Cached by signature: same inputs -> same object.
        self.assertIs(adapter._effective_decider("group:1"), d)

    def test_bot_name_alone_rebuilds(self):
        profile = SimpleNamespace(id="p3", persona=None)
        adapter = self._adapter(profile, bot_name="Renamed")
        d = adapter._effective_decider("group:1")
        self.assertIsNot(d, adapter.decider)
        self.assertEqual(d.character_id, "base-cid")
        self.assertEqual(d.bot_name, "Renamed")


if __name__ == "__main__":
    unittest.main()
