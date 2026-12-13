"""Non-streaming turns summarize the complete reasoning trace in one request.

Streaming turns summarize reasoning paragraph groups as they arrive. When the
WebUI has token streaming off, the answer is held back until the turn ends, so
the summary model should also receive the *whole* reasoning block once instead
of a sequence of independent fragments.
"""

from __future__ import annotations

import unittest

from src.stream import StreamProcessor


class _Summarizer:
    def __init__(self):
        self.calls = []

    def summarize_block(self, block, step_num, on_chunk=None, context=""):
        self.calls.append((step_num, block))
        result = f"## Step {step_num}\n\nsummary"
        if on_chunk:
            on_chunk(result)
        return result


def _reasoning(text):
    return {"choices": [{"delta": {"reasoning_content": text}}]}


def _content(text):
    return {"choices": [{"delta": {"content": text}}]}


class OneShotThinkingSummaryTest(unittest.TestCase):
    def _run(self, *, thinking_stream: bool):
        summarizer = _Summarizer()
        events = []
        processor = StreamProcessor(
            summarizer,
            terminal_output=False,
            show_thinking=True,
            summarize_thinking=True,
            thinking_group_size=2,
            thinking_stream=thinking_stream,
            callbacks={
                "thinking:block": lambda data: events.append(("block", data)),
                "thinking:end": lambda data: events.append(("end", data)),
            },
        )
        # Four paragraphs arrived in three chunks. Incremental mode would flush
        # full groups while the stream is still running.
        processor.process(iter([
            _reasoning("first\n\nsecond"),
            _reasoning("\n\nthird"),
            _reasoning("\n\nfourth"),
            _content("answer"),
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        ]))
        return summarizer, events

    def test_non_streaming_sends_the_whole_reasoning_once(self):
        summarizer, events = self._run(thinking_stream=False)
        self.assertEqual(len(summarizer.calls), 1)
        _step, block = summarizer.calls[0]
        self.assertEqual(block, "first\n\nsecond\n\nthird\n\nfourth")
        blocks = [data for kind, data in events if kind == "block"]
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["step"], 1)

    def test_streaming_mode_can_flush_before_the_turn_ends(self):
        summarizer, _events = self._run(thinking_stream=True)
        # With groups of two, the first pair is summarized while the rest of
        # the reasoning is still arriving.
        self.assertEqual(len(summarizer.calls), 2)
        self.assertEqual(summarizer.calls[0][1], "first\n\nsecond")
        self.assertEqual(summarizer.calls[1][1], "third\n\nfourth")


if __name__ == "__main__":
    unittest.main()
