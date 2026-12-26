"""A reply must never end up being the model's private reasoning.

Two ways the old code could show (or send) ``reasoning_content`` as the
assistant's answer:

* a reasoning model spent its whole ``max_tokens`` budget inside the chain of
  thought and the stream ended without a single ``content`` delta;
* the user pressed stop while the model was still thinking.

In both cases :class:`~src.stream.StreamProcessor` promoted the raw reasoning
to the final answer, which also made the turn look complete so it could not be
continued. The model client now retries an empty reply once with thinking
disabled, extends a reply cut by the token ceiling, and the processor only
surfaces a notice when even that fails.
"""

from __future__ import annotations

import json
import threading
import unittest
from types import SimpleNamespace

import requests

from src.models import MainModelClient
from src.stream import StreamProcessor
from src.summarizer import ThinkingSummarizer


# --------------------------------------------------------------------------- #
# StreamProcessor: reasoning is never the answer
# --------------------------------------------------------------------------- #


def _processor(callbacks=None):
    return StreamProcessor(
        ThinkingSummarizer(None),
        terminal_output=False,
        show_thinking=False,
        summarize_thinking=False,
        callbacks=callbacks,
    )


def _reasoning_only_stream():
    yield {"choices": [{"delta": {"reasoning_content": "让我想想主人问的是啥。"}}]}
    yield {"choices": [{"delta": {"reasoning_content": "\n\n先看历史，再看工具。"}}]}
    yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}


class _Cancel:
    def __init__(self):
        self._set = False

    def is_set(self):
        return self._set

    def set(self):
        self._set = True


class StreamProcessorNoLeakTest(unittest.TestCase):
    def test_reasoning_only_reply_becomes_a_notice_not_the_thinking(self):
        chunks = []
        processor = _processor({"answer:chunk": lambda d: chunks.append(d["text"])})
        result = processor.process(_reasoning_only_stream())

        thinking = "让我想想主人问的是啥。\n\n先看历史，再看工具。"
        self.assertEqual(result.full_reasoning, thinking)
        self.assertNotEqual(result.final_answer, thinking)
        self.assertNotIn("先看历史，再看工具", result.final_answer)
        self.assertTrue(result.final_answer.strip())
        self.assertEqual(chunks, [result.final_answer])

    def test_stop_during_thinking_returns_no_answer(self):
        cancel = _Cancel()

        def chunks():
            yield {"choices": [{"delta": {"reasoning_content": "让我想想。"}}]}
            yield {"choices": [{"delta": {"reasoning_content": "\n\n还没想完。"}}]}
            yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

        processor = _processor({"thinking:start": lambda d: cancel.set()})
        processor.cancel_event = cancel
        result = processor.process(chunks())

        self.assertEqual(result.final_answer, "")

    def test_reasoning_step_before_a_tool_call_is_not_an_answer(self):
        def chunks():
            yield {"choices": [{"delta": {"reasoning_content": "先查一下文件。"}}]}
            yield {"choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "id": "call_1",
                "function": {"name": "read_file", "arguments": "{}"},
            }]}}]}
            yield {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}

        result = _processor().process(chunks())
        self.assertEqual(result.final_answer, "")
        self.assertEqual([tc["name"] for tc in result.tool_calls], ["read_file"])

    def test_visible_answer_is_still_returned_unchanged(self):
        def chunks():
            yield {"choices": [{"delta": {"reasoning_content": "想一想。"}}]}
            yield {"choices": [{"delta": {"content": "主人好呀"}}]}
            yield {"choices": [{"delta": {"content": "喵~"}}]}
            yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

        result = _processor().process(chunks())
        self.assertEqual(result.final_answer, "主人好呀喵~")
        self.assertEqual(result.full_reasoning, "想一想。")


# --------------------------------------------------------------------------- #
# MainModelClient: the stream is continued instead of silently stopping
# --------------------------------------------------------------------------- #


class _Response:
    status_code = 200
    headers = {}

    def __init__(self, chunks, status=200, error=None):
        self._chunks = list(chunks)
        self.status_code = status
        self._error = error or {}

    def iter_lines(self):
        for chunk in self._chunks:
            yield ("data: " + json.dumps(chunk)).encode()
        yield b"data: [DONE]"

    def json(self):
        return self._error

    def close(self):
        pass


class _Session:
    def __init__(self, responses):
        self._responses = list(responses)
        self.posts = []
        self.closed = 0

    def post(self, url, **kwargs):
        self.posts.append(kwargs.get("json"))
        return self._responses.pop(0)

    def close(self):
        self.closed += 1


def _client(responses, *, params=None, max_retries=0, resume=True):
    client = MainModelClient.__new__(MainModelClient)
    client.model = "deepseek-flash"
    client.api_key = "k"
    client.base_url = "https://api.deepseek.com/v1"
    client.timeout = 5
    client.max_retries = max_retries
    client.params = dict(params or {})
    client.resume_interrupted_stream = resume
    client._local = threading.local()
    session = _Session(responses)
    client._get_session = lambda: session
    client._discard_session = lambda: None
    client._sleep_backoff = lambda *a, **k: None
    return client, session


def _text_of(chunks):
    text = ""
    for chunk in chunks:
        choices = chunk.get("choices") or []
        if choices:
            text += choices[0].get("delta", {}).get("content") or ""
    return text


class StreamContinuationTest(unittest.TestCase):
    def test_token_ceiling_continues_the_partial_answer(self):
        responses = [
            _Response([
                {"choices": [{"delta": {"content": "前半句，"}}]},
                {"choices": [{"delta": {}, "finish_reason": "length"}]},
            ]),
            _Response([
                {"choices": [{"delta": {"content": "后半句。"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]),
        ]
        client, session = _client(responses)
        yielded = list(client.stream_chat([{"role": "user", "content": "讲个故事"}]))

        self.assertEqual(_text_of(yielded), "前半句，后半句。")
        self.assertEqual(len(session.posts), 2)
        # The continuation replays what the user already saw and asks for the
        # rest instead of restarting the answer.
        second = session.posts[1]["messages"]
        self.assertEqual(second[-2], {"role": "assistant", "content": "前半句，"})
        self.assertIn("cut off", second[-1]["content"])

    def test_ceiling_without_resume_keeps_the_partial_answer(self):
        responses = [
            _Response([
                {"choices": [{"delta": {"content": "只有前半句"}}]},
                {"choices": [{"delta": {}, "finish_reason": "length"}]},
            ]),
        ]
        client, session = _client(responses, resume=False)
        yielded = list(client.stream_chat([{"role": "user", "content": "hi"}]))
        self.assertEqual(_text_of(yielded), "只有前半句")
        self.assertEqual(len(session.posts), 1)

    def test_reasoning_only_reply_is_recovered_with_thinking_off(self):
        responses = [
            _Response([
                {"choices": [{"delta": {"reasoning_content": "想很久。"}}]},
                {"choices": [{"delta": {}, "finish_reason": "length"}]},
            ]),
            _Response([
                {"choices": [{"delta": {"content": "主人好呀喵~"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]),
        ]
        client, session = _client(
            responses,
            params={"thinking": {"type": "enabled"}, "reasoning_effort": "high"},
        )
        yielded = list(client.stream_chat([{"role": "user", "content": "你好"}]))

        self.assertEqual(_text_of(yielded), "主人好呀喵~")
        self.assertEqual(len(session.posts), 2)
        second = session.posts[1]
        # The retry asks for the answer itself, with thinking turned off.
        self.assertEqual(second["thinking"], {"type": "disabled"})
        self.assertNotIn("reasoning_effort", second)
        self.assertIn("ended without a visible reply", second["messages"][-1]["content"])

    def test_reasoning_only_reply_without_a_thinking_switch_still_recovers(self):
        responses = [
            _Response([
                {"choices": [{"delta": {"reasoning_content": "想很久。"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]),
            _Response([
                {"choices": [{"delta": {"content": "答案"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]),
        ]
        client, session = _client(responses)
        yielded = list(client.stream_chat([{"role": "user", "content": "你好"}]))
        self.assertEqual(_text_of(yielded), "答案")
        self.assertNotIn("thinking", session.posts[1])

    def test_empty_after_the_recovery_gives_up_without_leaking(self):
        responses = [
            _Response([
                {"choices": [{"delta": {"reasoning_content": "想很久。"}}]},
                {"choices": [{"delta": {}, "finish_reason": "length"}]},
            ]),
            _Response([
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]),
        ]
        client, session = _client(responses)
        yielded = list(client.stream_chat([{"role": "user", "content": "你好"}]))

        self.assertEqual(_text_of(yielded), "")
        self.assertEqual(len(session.posts), 2)   # recovery is tried exactly once

    def test_normal_answer_costs_a_single_request(self):
        responses = [
            _Response([
                {"choices": [{"delta": {"content": "正常回复"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]),
        ]
        client, session = _client(responses)
        yielded = list(client.stream_chat([{"role": "user", "content": "hi"}]))
        self.assertEqual(_text_of(yielded), "正常回复")
        self.assertEqual(len(session.posts), 1)


class EndpointPinnedParamTest(unittest.TestCase):
    """A pinned sampling value (``temperature`` only X is allowed) is adopted."""

    def test_pinned_temperature_is_adopted_from_the_error(self):
        error = {"error": {"message": "`temperature` only 0.6 is allowed for this model"}}
        responses = [
            _Response([], status=400, error=error),
            _Response([
                {"choices": [{"delta": {"content": "主人好呀喵~"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]),
        ]
        client, session = _client(responses, params={"temperature": 1})
        yielded = list(client.stream_chat([{"role": "user", "content": "hi"}]))

        self.assertEqual(_text_of(yielded), "主人好呀喵~")
        self.assertEqual(len(session.posts), 2)
        self.assertEqual(session.posts[0]["temperature"], 1)
        # The retry uses the exact value the endpoint names, so a drifting
        # pin (1 → 0.6) never kills a whole turn.
        self.assertEqual(session.posts[1]["temperature"], 0.6)

    def test_other_400_errors_are_still_raised(self):
        error = {"error": {"message": "`messages` is malformed"}}
        responses = [
            _Response([], status=400, error=error),
            _Response([
                {"choices": [{"delta": {"content": "答案"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ]),
        ]
        client, session = _client(responses, params={"temperature": 1})
        # Unrelated 400 keeps surfacing as an error, and the pinned-value
        # path never fires for a field it does not name.
        with self.assertRaises(requests.exceptions.HTTPError):
            list(client.stream_chat([{"role": "user", "content": "hi"}]))
        self.assertEqual(len(session.posts), 1)
        self.assertEqual(session.posts[0]["temperature"], 1)


if __name__ == "__main__":
    unittest.main()
