"""The UI previews tool arguments while they stream in.

``StreamProcessor`` emits ``tool:args`` deltas (in addition to the one-shot
``tool:exec`` the executor fires later) so the tool card can render a live,
highlighted preview instead of an empty spinner. These tests pin the contract:

* every argument fragment is forwarded, in order, exactly once;
* nothing is sent before the card itself has been announced (the UI would drop
  a preview for an unknown tool id);
* fragments that arrived before the id/name were known are flushed in one go;
* a call without arguments emits no preview at all;
* once the model stops, every call emits ``tool:ready``: its arguments are
  complete, but the executor may not have reached it yet (a round runs one call
  at a time), so the card must stop claiming it is still receiving them.
"""

from __future__ import annotations

import threading
import unittest

from src.stream import StreamProcessor
from src.summarizer import ThinkingSummarizer


def _processor(callbacks):
    return StreamProcessor(
        ThinkingSummarizer(None),
        terminal_output=False,
        show_thinking=False,
        summarize_thinking=False,
        callbacks=callbacks,
    )


def _run(chunks):
    """Process a fake model stream and return the ``tool:args`` events."""
    events = []
    processor = _processor({
        "tool:streaming": lambda d: events.append(("streaming", d)),
        "tool:args": lambda d: events.append(("args", d)),
    })
    result = processor.process(iter(chunks))
    return events, result


def _tool_chunk(index, *, call_id=None, name=None, arguments=None):
    call = {"index": index}
    if call_id is not None:
        call["id"] = call_id
    function = {}
    if name is not None:
        function["name"] = name
    if arguments is not None:
        function["arguments"] = arguments
    if function:
        call["function"] = function
    return {"choices": [{"delta": {"tool_calls": [call]}}]}


class ToolArgsStreamingTest(unittest.TestCase):
    def test_fragments_are_forwarded_in_order_after_the_card(self):
        events, result = _run([
            _tool_chunk(0, call_id="call_1", name="write_file", arguments='{"pa'),
            _tool_chunk(0, arguments='th": "/tmp/a.txt", '),
            _tool_chunk(0, arguments='"content": "hi"}'),
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        ])

        kinds = [kind for kind, _ in events]
        self.assertEqual(kinds[0], "streaming")
        self.assertNotIn("args", kinds[:0])  # sanity: nothing before the card
        preview = "".join(d["text"] for k, d in events if k == "args")

        self.assertEqual(preview, '{"path": "/tmp/a.txt", "content": "hi"}')
        self.assertEqual(result.tool_calls[0]["arguments"],
                         {"path": "/tmp/a.txt", "content": "hi"})
        # Every args event carries the id the card was announced with.
        self.assertEqual({d["id"] for k, d in events if k == "args"}, {"call_1"})

    def test_arguments_seen_before_the_name_are_flushed_once(self):
        events, _ = _run([
            _tool_chunk(0, arguments='{"q": 1}'),
            _tool_chunk(0, call_id="call_2", name="search"),
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        ])

        preview = "".join(d["text"] for k, d in events if k == "args")
        self.assertEqual(preview, '{"q": 1}')
        self.assertEqual([k for k, _ in events][0], "streaming")

    def test_arguments_are_not_repeated_per_chunk(self):
        events, _ = _run([
            _tool_chunk(0, call_id="call_3", name="read_file", arguments='{"p"'),
            _tool_chunk(0, arguments=': 1}'),
            _tool_chunk(0, arguments=""),
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        ])

        args = [d["text"] for k, d in events if k == "args"]
        self.assertEqual("".join(args), '{"p": 1}')
        self.assertEqual(len(args), 2)  # one delta per chunk that carried text

    def test_calls_without_arguments_emit_no_preview(self):
        events, result = _run([
            _tool_chunk(0, call_id="call_4", name="list_files"),
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        ])

        self.assertEqual([k for k, _ in events], ["streaming"])
        self.assertEqual(result.tool_calls[0]["arguments"], {})


class ToolReadySignallingTest(unittest.TestCase):
    """``tool:ready``: the arguments are complete, the call is just waiting.

    A round's calls run one after another. Without this signal the cards behind
    the executing call kept their ``streaming`` state -- the UI showed
    "Receiving parameters…" for a payload that had already been parsed.
    """

    @staticmethod
    def _events(chunks, cancel: bool = False):
        events = []
        processor = _processor({
            "tool:streaming": lambda d: events.append(("streaming", d)),
            "tool:args": lambda d: events.append(("args", d)),
            "tool:ready": lambda d: events.append(("ready", d)),
        })
        if cancel:
            processor.cancel_event = threading.Event()
            processor.cancel_event.set()
        processor.process(iter(chunks))
        return events

    def test_every_call_is_announced_ready_after_the_stream(self):
        events = self._events([
            _tool_chunk(0, call_id="c1", name="read_file", arguments='{"path": "a"}'),
            _tool_chunk(1, call_id="c2", name="write_file",
                        arguments='{"path": "b", "content": "x"}'),
        ])

        ready = [d for k, d in events if k == "ready"]
        self.assertEqual([d["id"] for d in ready], ["c1", "c2"])
        self.assertEqual([d["name"] for d in ready], ["read_file", "write_file"])
        # Nothing is announced before the payload it refers to is complete.
        self.assertEqual([k for k, _ in events][-2:], ["ready", "ready"])

    def test_a_stopped_turn_announces_nothing(self):
        # A stop means nothing will execute; leaving cards in "queued" would be
        # a lie, so no ready event is emitted at all.
        self.assertEqual(self._events([
            _tool_chunk(0, call_id="c1", name="read_file", arguments="{}"),
        ], cancel=True), [])

    def test_a_turn_without_tool_calls_announces_nothing(self):
        self.assertEqual(self._events([
            {"choices": [{"delta": {"content": "hello"}}]},
        ]), [])


if __name__ == "__main__":
    unittest.main()
