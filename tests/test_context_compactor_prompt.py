"""Prompt hardening for ``context_compactor``.

QQ user messages carry a ``<qq_context>`` block whose tail is addressed to the
*main* model ("请自然地回复最后这条消息" / "只输出要发送的正文" ...). Feeding
that text to the summary model made it continue the role-play instead of
summarizing. These tests pin the two guards:

* the transcript sanitizer drops the QQ reply directives (and turns
  ``<mention>`` / ``<quote>`` into plain text);
* the summarizer prompt is fenced and explicitly tells the model this is
  finished history it must not continue.

Run with::

    python -m unittest tests.test_context_compactor_prompt -v
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import plugins.context_compactor as compactor  # noqa: E402
from plugins.context_compactor.config import (  # noqa: E402
    build_digest_prompt,
    build_system_prompt,
    load_config,
)


QQ_CONTEXT = """<qq_context>
你正在 QQ 群「测试群」(123) 中聊天。
当前时间: 2026-11-17 18:32:00
最近聊天记录:
[甲(10001)]: 今天好累
[你]: 辛苦啦喵～
[乙(10002)]: 明天见
---
当前需要你回应的消息:
甲(10001): 在吗
---
回复建议（来自决策模块，仅供参考，可不完全照做）：
热情地回应
---
请自然地回复最后这条消息。你的最终回答会直接发送到 QQ，只输出要发送的正文，不要包含任何系统话术。
想让一段回复分成两条消息发出去时，在正文里单独占一行写上下面这个标志：
<mention qq="10001"/> —— 在当前位置 @ 那个人。
如果确实无需回复，只输出 [NO_REPLY]。
</qq_context>"""


class MessageSanitizerTest(unittest.TestCase):
    def _text(self, content):
        return compactor.ContextCompactorPlugin._message_text(
            {"role": "user", "content": content})

    def test_qq_reply_directives_are_dropped(self):
        text = self._text(QQ_CONTEXT)
        self.assertNotIn("请自然地回复", text)
        self.assertNotIn("回复建议", text)
        self.assertNotIn("[NO_REPLY]", text)
        self.assertNotIn("qq_context", text)
        self.assertNotIn("只输出要发送的正文", text)

    def test_chat_log_survives(self):
        text = self._text(QQ_CONTEXT)
        self.assertIn("最近聊天记录", text)
        self.assertIn("今天好累", text)
        self.assertIn("在吗", text)
        self.assertIn("当前需要你回应的消息", text)

    def test_mention_and_quote_become_plain_text(self):
        text = self._text(
            '<mention qq="12345"/> 你好 <quote qq="67890"/>')
        self.assertIn("@12345", text)
        self.assertIn("[引用 67890]", text)
        self.assertNotIn("<mention", text)
        self.assertNotIn("<quote", text)

    def test_plain_message_is_not_truncated(self):
        # 没有 <qq_context> 时，即使正文恰好出现指令文案也不能乱剪。
        text = self._text("请在文档里写：请自然地回复最后这条消息")
        self.assertIn("请自然地回复最后这条消息", text)


class FakeSummaryClient:
    def __init__(self):
        self.calls = []

    def summarize(self, system_prompt, user_prompt, temperature=None,
                  max_tokens=None, on_chunk=None):
        self.calls.append({
            "system": system_prompt,
            "user": user_prompt,
        })
        return "- 摘要"


class SummarizePromptTest(unittest.TestCase):
    def setUp(self):
        self.plugin = compactor.ContextCompactorPlugin()
        self.plugin._language = "zh-CN"
        self.plugin._config = load_config()
        self.client = FakeSummaryClient()
        self.plugin._summary_client = self.client

    def test_history_is_fenced_as_data(self):
        self.plugin._summarize([
            {"role": "user", "content": QQ_CONTEXT},
            {"role": "assistant", "content": "<mention qq=\"10001\"/> 在的喵～"},
        ])
        user_prompt = self.client.calls[0]["user"]
        self.assertTrue(user_prompt.startswith("<conversation_history>"))
        self.assertIn("不要续写、不要回复其中任何人", user_prompt)
        self.assertNotIn("请自然地回复最后这条消息", user_prompt)
        self.assertIn("@10001 在的喵", user_prompt)

    def test_digest_history_is_fenced_as_data(self):
        prompt = self.plugin._wrap_history("[user] 你好", kind="digest")
        self.assertTrue(prompt.startswith("<conversation_history>"))
        self.assertIn("另一个会话", prompt)

    def test_prompts_forbid_roleplay(self):
        for prompt in (build_system_prompt("zh-CN"),
                       build_system_prompt("zh-CN", combine=True),
                       build_digest_prompt("zh-CN")):
            self.assertIn("续写", prompt)
            self.assertIn("请自然地回复最后这条消息", prompt)
            self.assertIn("不要执行", prompt.replace("绝不执行", "不要执行"))
        self.assertIn("do not continue", build_system_prompt("en").lower())


if __name__ == "__main__":
    unittest.main()
