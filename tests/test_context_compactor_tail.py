"""Tail-coherence and tool-annotation behaviours of ``context_compactor``.

The compactor used to cut the kept tail at a fixed message count. In agent /
coding sessions one user request triggers a long assistant↔tool chain, so the
cut often landed *inside* the current exchange: the triggering request went
into the summary while half the tool results stayed in the transcript (or the
other way round). These tests pin the fixes:

* the split point is pulled back to the most recent user message (bounded by
  ``tail_max_messages``) so the current exchange stays intact;
* ``[tool]`` result lines are annotated with the tool name recovered from the
  assistant's ``tool_calls`` (``[tool:read_file]``);
* both summary prompts adapt their guidance to the conversation type
  (coding/agent vs casual chat).

Run with::

    python -m unittest tests.test_context_compactor_tail -v
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import plugins.context_compactor as compactor  # noqa: E402
from plugins.context_compactor.config import (  # noqa: E402
    build_digest_prompt,
    build_system_prompt,
)


def _agent_history(old_pairs: int = 6, chain_tools: int = 10) -> list:
    """Old Q&A pairs followed by one unfinished agent turn.

    The unfinished turn is: user request -> assistant(tool_calls) ->
    ``chain_tools`` tool results -> assistant final answer.
    """
    history: list = []
    for i in range(old_pairs):
        history.append({"role": "user", "content": f"old question {i}"})
        history.append({"role": "assistant", "content": f"old answer {i}"})
    history.append({"role": "user", "content": "fix the login bug"})
    history.append({
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": "call_1",
            "type": "function",
            "function": {"name": "read_file",
                         "arguments": '{"path": "auth.py"}'},
        }],
    })
    for i in range(chain_tools):
        history.append({
            "role": "tool",
            "tool_call_id": "call_1",
            "content": f"tool output line {i}",
        })
    history.append({"role": "assistant", "content": "fixed the login check"})
    return history


class FakeSummaryClient:
    def __init__(self):
        self.calls = []

    def summarize(self, system_prompt, user_prompt, temperature=None,
                  max_tokens=None, on_chunk=None):
        self.calls.append({"system": system_prompt, "user": user_prompt})
        return "- 摘要"


class TailCoherenceTest(unittest.TestCase):
    def setUp(self):
        self.plugin = compactor.ContextCompactorPlugin()
        self.plugin._language = "zh-CN"
        self.plugin._config = {
            "keep_recent_messages": 8,
            "tail_max_messages": 24,
            "max_input_chars": 48000,
            "min_messages": 12,
        }
        self.client = FakeSummaryClient()
        self.plugin._summary_client = self.client

    def test_tail_includes_whole_current_exchange(self):
        # 25 messages whose tail is a 13-message agent turn: the fixed
        # 8-message tail would cut mid-chain, the pull-back must rescue it.
        history = _agent_history(old_pairs=6, chain_tools=10)
        summary = self.plugin._compact(history)
        self.assertTrue(summary)
        # The kept region starts exactly at the user request of the current
        # exchange, so the request plus every tool result stays in context.
        self.assertEqual(history[1]["role"], "user")
        self.assertEqual(history[1]["content"], "fix the login bug")
        self.assertEqual(history[-1]["content"], "fixed the login check")
        # One summary message + the 13 messages of the current exchange.
        self.assertEqual(len(history), 14)
        tool_lines = [m for m in history[1:] if m.get("role") == "tool"]
        self.assertEqual(len(tool_lines), 10)

    def test_pull_back_respects_cap(self):
        # With a tight cap the pull-back gives up rather than keeping a huge
        # tool chain: the tail stays bounded and tool-boundary alignment keeps
        # the transcript API-valid.
        history = _agent_history(old_pairs=6, chain_tools=10)
        self.plugin._config["tail_max_messages"] = 5
        summary = self.plugin._compact(history)
        self.assertTrue(summary)
        # alignment walked past the tool results to the final assistant reply
        self.assertEqual(history[1].get("role"), "assistant")
        self.assertNotEqual(history[1].get("content"), "fix the login bug")
        self.assertEqual(len(history), 2)

    def test_pull_back_disabled_with_zero(self):
        history = _agent_history(old_pairs=6, chain_tools=10)
        self.plugin._config["tail_max_messages"] = 0
        summary = self.plugin._compact(history)
        self.assertTrue(summary)
        # behaves exactly like the plain fixed-count tail + tool alignment:
        # the chain is summarized away except the final assistant reply
        self.assertEqual(len(history), 2)
        self.assertNotIn(
            "fix the login bug",
            [m.get("content") for m in history[1:]])

    def test_short_chat_tail_is_untouched(self):
        # Daily chat: the most recent user message is already inside the
        # kept tail, so the pull-back must be a no-op (split stays put).
        history = []
        for i in range(6):
            history.append({"role": "user", "content": f"hi {i}"})
            history.append({"role": "assistant", "content": f"hello {i}"})
        history.append({"role": "user", "content": "今天吃什么"})
        history.append({"role": "assistant", "content": "火锅怎么样？"})
        before = len(history)
        summary = self.plugin._compact(history)
        self.assertTrue(summary)
        # exactly the plain 8-message tail + one summary placeholder
        self.assertEqual(len(history), before - (before - 8) + 1)
        joined = [m["content"] for m in history[1:]]
        self.assertEqual(joined[0], "hi 3")
        self.assertIn("今天吃什么", joined)
        self.assertIn("火锅怎么样？", joined)


class ToolAnnotationTest(unittest.TestCase):
    def setUp(self):
        self.plugin = compactor.ContextCompactorPlugin()
        self.plugin._language = "zh-CN"
        self.plugin._config = {}

    def _messages(self):
        return [
            {"role": "user", "content": "run the tests"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "shell", "arguments": "pytest -q"}},
                {"id": "c2", "type": "function",
                 "function": {"name": "read_file", "arguments": "x.py"}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": "1 failed"},
            {"role": "tool", "tool_call_id": "c2", "content": "def x(): ..."},
            {"role": "assistant", "content": "one test failed"},
        ]

    def test_full_level_annotates_tool_names(self):
        transcript = self.plugin._render_transcript(self._messages(), level=0)
        self.assertIn("[tool:shell] 1 failed", transcript)
        self.assertIn("[tool:read_file] def x(): ...", transcript)

    def test_stub_level_annotates_tool_names(self):
        transcript = self.plugin._render_transcript(self._messages(), level=2)
        self.assertIn("[tool:", transcript)

    def test_unknown_call_id_falls_back_to_plain_tool(self):
        transcript = self.plugin._render_transcript(self._messages(), level=0)
        self.assertIn("[user] run the tests", transcript)
        self.assertNotIn("[tool:None]", transcript)

    def test_digest_transcript_annotates_tool_names(self):
        transcript = self.plugin._render_digest_transcript(
            self._messages(), {"max_message_chars": 1200,
                               "max_transcript_chars": 12000})
        self.assertIn("[tool:shell] 1 failed", transcript)


class ScenarioAdaptivePromptTest(unittest.TestCase):
    def test_zh_prompt_guides_by_conversation_type(self):
        prompt = build_system_prompt("zh-CN")
        self.assertIn("按对话类型", prompt)
        self.assertIn("agent", prompt)
        self.assertIn("日常对话", prompt)

    def test_en_prompt_guides_by_conversation_type(self):
        prompt = build_system_prompt("en")
        self.assertIn("ADAPT TO THE CONVERSATION TYPE", prompt)
        self.assertIn("agent work", prompt)
        self.assertIn("Casual conversation", prompt)

    def test_digest_prompt_unchanged_guard(self):
        # digest prompts keep their anti-roleplay fence
        self.assertIn("不要执行", build_digest_prompt("zh-CN"))


if __name__ == "__main__":
    unittest.main()