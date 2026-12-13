"""Preemptive interruption: a new message cuts a running turn short.

The behaviour under test is the "queue no longer waits" contract shared by the
QQ adapter and the WebUI:

* :meth:`TurnCancel.interrupt` ends the turn at its next safe boundary but
  leaves registered killers (running tool subprocesses) alone;
* :meth:`ChatSession.interrupt_turns` stops the model stream after the tool
  call in flight returns and skips the next round;
* the QQ adapter only preempts for messages that clearly need an answer;
* ``/stop`` still kills tools -- the soft path must not weaken it.

Run with::

    python -m unittest tests.test_turn_interrupt -v
"""

from __future__ import annotations

import asyncio
import threading
import time
import unittest
from types import SimpleNamespace

from src.cancellation import TurnCancel


class TurnCancelInterruptTest(unittest.TestCase):
    def test_interrupt_stops_polling_without_killing_tools(self):
        token = TurnCancel()
        killed = []
        self.assertTrue(token.register_killer(lambda: killed.append("killer")))
        self.assertFalse(token.is_set())

        token.interrupt()

        self.assertTrue(token.is_set())
        self.assertTrue(token.interrupted)
        self.assertEqual(killed, [])

    def test_registering_a_killer_after_interrupt_keeps_it_alive(self):
        token = TurnCancel()
        token.interrupt()
        killed = []
        # The tool that is starting *after* the interrupt still gets to run:
        # the registry must not fire the killer immediately.
        self.assertTrue(token.register_killer(lambda: killed.append("later")))
        self.assertEqual(killed, [])

    def test_hard_stop_after_interrupt_still_kills(self):
        token = TurnCancel()
        killed = []
        token.register_killer(lambda: killed.append("killer"))
        token.interrupt()
        self.assertEqual(killed, [])
        token.set()
        self.assertTrue(token.is_set())
        self.assertEqual(killed, ["killer"])

    def test_hard_stop_kills_exactly_once(self):
        token = TurnCancel()
        killed = []
        token.register_killer(lambda: killed.append("killer"))
        token.set()
        token.set()
        self.assertTrue(token.is_set())
        self.assertEqual(killed, ["killer"])


# --------------------------------------------------------------------------- #
# ChatSession: the soft interrupt keeps the tool result and skips the next round
# --------------------------------------------------------------------------- #


class _StubClient:
    character_id = "test-persona"
    system_prompt = "test system prompt"
    model = "test-model"
    supports_vision = False
    supports_cancel = True

    def __init__(self):
        self.calls = 0
        self.seen: list = []

    def stream_chat(self, messages=None, cancel_event=None, **kwargs):
        self.calls += 1
        # Keep a copy: the loop mutates the list after this call returns.
        self.seen.append([dict(m) for m in (messages or [])])
        return iter(())


class _Result:
    def __init__(self, final_answer="", tool_calls=None, full_reasoning=""):
        self.final_answer = final_answer
        self.tool_calls = list(tool_calls or [])
        self.full_reasoning = full_reasoning


class _StubProcessor:
    terminal_output = False

    def __init__(self, results):
        self._results = list(results)
        self.calls = 0
        self.step_counter = 0
        self.summary_context = ""
        self.cancel_event = None

    def process(self, stream):
        self.calls += 1
        if not self._results:
            return _Result("")
        return self._results.pop(0)


class _StubRegistry:
    disclosure = None

    def __init__(self, execute=None):
        self.executed = []
        self._execute = execute

    def list_definitions(self):
        return []

    def names(self):
        return []

    def get(self, name):
        return None

    def execute(self, name, arguments, call_id=None):
        # ``call_id`` mirrors ``ToolRegistry.execute``: the chat loop passes the
        # model's tool call id so tools can stream progress to their card.
        self.executed.append(name)
        if self._execute is not None:
            return self._execute(name, arguments)
        return "tool output"


def _make_session(results, registry=None):
    from src.chat import ChatSession
    from src.hooks import HookManager

    client = _StubClient()
    processor = _StubProcessor(results)
    registry = registry or _StubRegistry()
    session = ChatSession(
        client, processor, None, None, None, registry, HookManager(),
        show_thinking=False, workspace="/tmp",
    )
    return session, processor, registry, client


class ChatSessionInterruptTest(unittest.TestCase):
    def setUp(self):
        from src.chat import _LIVE_SESSIONS
        self._live = _LIVE_SESSIONS
        self._before = set(_LIVE_SESSIONS)

    def tearDown(self):
        self._live.difference_update(self._live - self._before)

    def test_interrupt_waits_for_the_running_tool_and_skips_next_round(self):
        tool_started = threading.Event()
        release_tool = threading.Event()
        killer_calls = []

        def run_tool(name, arguments):
            # Mirrors execute_shell: registers a killer, blocks, then returns.
            token = session_ref[0]._active_turns[0]
            token.register_killer(lambda: killer_calls.append("killed"))
            tool_started.set()
            release_tool.wait(5.0)
            return "shell output"

        session_ref = [None]
        session, processor, registry, client = _make_session(
            [_Result("", tool_calls=[{"id": "c1", "name": "shell", "arguments": {}}])],
            _StubRegistry(run_tool),
        )
        session_ref[0] = session

        token = session._begin_turn_cancel()
        answers = []

        def run():
            answers.append(session._continue_loop(
                [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}],
                processor, None, token))

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        self.assertTrue(tool_started.wait(5.0), "tool never started")

        # A newer message arrives while the tool is running.
        self.assertEqual(session.interrupt_turns(), 1)
        self.assertTrue(session.last_turn_interrupted)
        self.assertFalse(session.last_turn_stopped)
        # The turn is still blocked inside the tool: the interrupt asks for a
        # boundary stop, it does not tear the call down.
        self.assertTrue(worker.is_alive(), "the turn must wait for the tool")

        # The interrupt itself did not kill the tool.
        self.assertEqual(killer_calls, [])
        self.assertEqual(registry.executed, ["shell"])

        release_tool.set()
        worker.join(5.0)
        self.assertFalse(worker.is_alive())

        # The tool finished, its result was folded in, but no second model
        # round was started and the answer is the (empty) narration so far.
        self.assertEqual(client.calls, 1)
        self.assertEqual(processor.calls, 1)
        self.assertEqual(answers, [""])
        self.assertEqual(killer_calls, [])
        session._end_turn_cancel(token)

    def test_interrupt_before_the_request_spends_no_tokens(self):
        session, processor, _registry, client = _make_session([_Result("unused")])
        token = session._begin_turn_cancel()
        token.interrupt()

        answer = session._continue_loop(
            [{"role": "system", "content": "s"}], processor, None, token)

        self.assertEqual(answer, "")
        self.assertEqual(client.calls, 0)
        self.assertEqual(processor.calls, 0)
        session._end_turn_cancel(token)

    def test_soft_stop_does_not_flag_the_turn_as_stopped(self):
        session, _processor, _registry, _client = _make_session([])
        self.assertEqual(session.interrupt_turns(), 0)  # idle: nothing to cut
        self.assertFalse(session.last_turn_interrupted)
        token = session._begin_turn_cancel()
        self.assertEqual(session.interrupt_turns(), 1)
        self.assertTrue(session.is_generating())
        session._end_turn_cancel(token)
        self.assertFalse(session.is_generating())

    def test_new_turn_clears_the_interrupt_flags(self):
        session, _processor, _registry, _client = _make_session([])
        session.last_turn_interrupted = True
        session.last_turn_stopped = True
        session._begin_turn_cancel()
        self.assertFalse(session.last_turn_interrupted)
        self.assertFalse(session.last_turn_stopped)

    def test_new_turn_clears_the_soft_stop_flag(self):
        session, _processor, _registry, _client = _make_session([])
        session.last_turn_soft_stopped = True
        token = session._begin_turn_cancel()
        self.assertFalse(session.last_turn_soft_stopped)
        session._end_turn_cancel(token)


# --------------------------------------------------------------------------- #
# A preempted turn keeps its steps: the next turn sees them in its context
# --------------------------------------------------------------------------- #


class InterruptedStepsReplayTest(unittest.TestCase):
    """A newer message must not make the model forget what already ran.

    The frontends only store the user text and the partial answer of a
    preempted turn. Its tool calls + results are kept on the session and
    replayed to the model on the next turn, so it continues from the work that
    was already done instead of redoing it blind.
    """

    def setUp(self):
        from src.chat import _LIVE_SESSIONS
        self._live = _LIVE_SESSIONS
        self._before = set(_LIVE_SESSIONS)

    def tearDown(self):
        self._live.difference_update(self._live - self._before)

    def _start_preempted_turn(self, results, tool):
        """Run ``turn A`` in a worker; the caller interrupts it."""
        session, processor, _registry, client = _make_session(
            results, _StubRegistry(tool))
        token = session._begin_turn_cancel()
        history: list = []
        answers: list = []
        errors: list = []

        def run():
            try:
                answers.append(session._run_turn(
                    "A问", history, processor, platform="web",
                    cancel_event=token))
            except Exception as exc:  # surfaced by the assertions
                errors.append(exc)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        return session, client, history, answers, errors, worker, token

    def test_tool_steps_and_narration_are_replayed_on_the_next_turn(self):
        started = threading.Event()
        release = threading.Event()

        def run_tool(name, arguments):
            started.set()
            release.wait(5.0)
            return "shell output"

        (session, client, history, answers, errors, worker, token) = \
            self._start_preempted_turn(
                [_Result("先查一下", tool_calls=[
                    {"id": "c1", "name": "shell", "arguments": {}}])],
                run_tool)
        try:
            self.assertTrue(started.wait(5.0), "tool never started")
            # A newer message arrives while the tool is running.
            self.assertEqual(session.interrupt_turns(), 1)
            release.set()
            worker.join(5.0)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])
            # The narration the user already saw is the turn's answer.
            self.assertEqual(answers, ["先查一下"])
            self.assertIsNotNone(session.interrupted_steps)

            # What a frontend stores for the preempted turn.
            history.append({"role": "user", "content": "A问"})
            history.append({"role": "assistant", "content": "先查一下"})

            session._run_turn("B问", history,
                              _StubProcessor([_Result("完成")]), platform="web")

            messages = client.seen[-1]
            self.assertEqual(
                [m["role"] for m in messages],
                ["system", "user", "assistant", "tool", "assistant", "user"],
                messages)
            # The intermediate text and the tool call it announced.
            self.assertEqual(messages[2]["content"], "先查一下")
            self.assertEqual(messages[2]["tool_calls"][0]["id"], "c1")
            self.assertEqual(messages[2]["tool_calls"][0]["function"]["name"], "shell")
            # The result the tool actually produced.
            self.assertEqual(messages[3]["tool_call_id"], "c1")
            self.assertEqual(messages[3]["content"], "shell output")
            # And the newer prompt still comes last.
            self.assertEqual(messages[-1]["content"], "B问")
            # Replayed exactly once.
            self.assertIsNone(session.interrupted_steps)
        finally:
            session._end_turn_cancel(token)

    def test_a_tool_call_that_never_ran_is_closed_with_a_placeholder(self):
        started = threading.Event()
        release = threading.Event()

        def run_tool(name, arguments):
            started.set()
            release.wait(5.0)
            return "first output"

        (session, client, history, _answers, errors, worker, token) = \
            self._start_preempted_turn(
                [_Result("", tool_calls=[
                    {"id": "c1", "name": "a", "arguments": {}},
                    {"id": "c2", "name": "b", "arguments": {}},
                ])],
                run_tool)
        try:
            self.assertTrue(started.wait(5.0))
            self.assertEqual(session.interrupt_turns(), 1)
            release.set()
            worker.join(5.0)
            self.assertEqual(errors, [])

            history.append({"role": "user", "content": "A问"})
            session._run_turn("B问", history,
                              _StubProcessor([_Result("完成")]), platform="web")

            messages = client.seen[-1]
            self.assertEqual(
                [m["role"] for m in messages],
                ["system", "user", "assistant", "tool", "tool", "user"],
                messages)
            results = {m.get("tool_call_id"): m.get("content")
                       for m in messages if m.get("role") == "tool"}
            self.assertEqual(results["c1"], "first output")
            # The second call is answered too, or the provider would reject the
            # whole request for a dangling ``tool_call_id``.
            self.assertIn("interrupted", results["c2"])
        finally:
            session._end_turn_cancel(token)

    def test_clearing_the_conversation_drops_the_captured_steps(self):
        started = threading.Event()
        release = threading.Event()

        def run_tool(name, arguments):
            started.set()
            release.wait(5.0)
            return "shell output"

        (session, client, history, _answers, errors, worker, token) = \
            self._start_preempted_turn(
                [_Result("", tool_calls=[
                    {"id": "c1", "name": "shell", "arguments": {}}])],
                run_tool)
        try:
            self.assertTrue(started.wait(5.0))
            self.assertEqual(session.interrupt_turns(), 1)
            release.set()
            worker.join(5.0)
            self.assertEqual(errors, [])

            # ``/clear`` (and every frontend's clear path) calls this.
            session.reset_turn_context()
            history.clear()
            session._run_turn("B问", history,
                              _StubProcessor([_Result("完成")]), platform="web")

            messages = client.seen[-1]
            self.assertEqual([m["role"] for m in messages], ["system", "user"])
        finally:
            session._end_turn_cancel(token)


# --------------------------------------------------------------------------- #
# The stop button: first press is soft, the second press forces it
# --------------------------------------------------------------------------- #


class ChatSessionSoftStopTest(unittest.TestCase):
    def setUp(self):
        from src.chat import _LIVE_SESSIONS
        self._live = _LIVE_SESSIONS
        self._before = set(_LIVE_SESSIONS)

    def tearDown(self):
        self._live.difference_update(self._live - self._before)

    def test_soft_stop_waits_for_the_tool_and_skips_the_next_round(self):
        tool_started = threading.Event()
        release_tool = threading.Event()
        killer_calls = []

        def run_tool(name, arguments):
            token = session_ref[0]._active_turns[0]
            token.register_killer(lambda: killer_calls.append("killed"))
            tool_started.set()
            release_tool.wait(5.0)
            return "shell output"

        session_ref = [None]
        session, processor, registry, client = _make_session(
            [_Result("", tool_calls=[{"id": "c1", "name": "shell", "arguments": {}}])],
            _StubRegistry(run_tool),
        )
        session_ref[0] = session

        token = session._begin_turn_cancel()
        answers = []

        def run():
            answers.append(session._continue_loop(
                [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}],
                processor, None, token))

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        self.assertTrue(tool_started.wait(5.0), "tool never started")

        # First press of the stop button: accepted immediately, but the tool
        # already running is not killed -- the turn waits for it.
        self.assertEqual(session.soft_stop_turns(), 1)
        self.assertTrue(session.last_turn_soft_stopped)
        self.assertTrue(session.last_turn_interrupted)
        self.assertFalse(session.last_turn_stopped)
        self.assertTrue(worker.is_alive())
        self.assertEqual(killer_calls, [])

        release_tool.set()
        worker.join(5.0)
        self.assertFalse(worker.is_alive())
        # No second model round: the tool result is dropped and the turn ends.
        self.assertEqual(client.calls, 1)
        self.assertEqual(processor.calls, 1)
        self.assertEqual(killer_calls, [])
        session._end_turn_cancel(token)

    def test_second_press_escalates_to_the_hard_stop(self):
        tool_started = threading.Event()
        release_tool = threading.Event()
        killer_calls = []

        def run_tool(name, arguments):
            token = session_ref[0]._active_turns[0]
            token.register_killer(lambda: killer_calls.append("killed"))
            tool_started.set()
            release_tool.wait(5.0)
            return "shell output"

        session_ref = [None]
        session, processor, _registry, _client = _make_session(
            [_Result("", tool_calls=[{"id": "c1", "name": "shell", "arguments": {}}])],
            _StubRegistry(run_tool),
        )
        session_ref[0] = session

        token = session._begin_turn_cancel()
        worker = threading.Thread(
            target=lambda: session._continue_loop(
                [{"role": "system", "content": "s"}], processor, None, token),
            daemon=True)
        worker.start()
        self.assertTrue(tool_started.wait(5.0))

        self.assertEqual(session.soft_stop_turns(), 1)
        self.assertEqual(killer_calls, [])
        # The soft stop did not unwind yet (the tool is still blocked), so a
        # second press is the hard stop: everything dies right now.
        self.assertEqual(session.request_stop(), 1)
        self.assertTrue(session.last_turn_stopped)
        self.assertFalse(session.last_turn_soft_stopped)
        self.assertEqual(killer_calls, ["killed"])

        release_tool.set()
        worker.join(5.0)
        self.assertFalse(worker.is_alive())
        session._end_turn_cancel(token)


# --------------------------------------------------------------------------- #
# QQ adapter: only messages that need an answer preempt the running turn
# --------------------------------------------------------------------------- #


class _FakeSessions:
    def __init__(self, count=1):
        self.calls = []
        self.count = count

    def interrupt_turn(self, key):
        self.calls.append(key)
        return self.count


def _bare_adapter(sessions, pending, turn_active=True):
    from plugins.qq_adapter.adapter import QQAdapter

    adapter = QQAdapter.__new__(QQAdapter)
    adapter._lock = threading.RLock()
    adapter._log_events = False
    adapter._turn_active = {"group:1": turn_active}
    adapter._pending = {"group:1": list(pending)}
    adapter._gate_states = {}
    adapter._self_ids = {"999"}
    adapter._wake_words = ["千雪"]
    adapter._trigger = {"reply_necessity": {"enabled": True, "threshold": 80}}
    adapter.sessions = sessions
    return adapter


def _msg(text="", at=False):
    parsed = SimpleNamespace(text=text, is_at=lambda self_id: at)
    return SimpleNamespace(
        key="group:1", message_type="group", group_id="1", user_id="42",
        parsed=parsed,
    )


class QQPreemptTest(unittest.TestCase):
    def test_missing_turn_never_interrupts(self):
        sessions = _FakeSessions()
        adapter = _bare_adapter(sessions, [_msg("@我", at=True)], turn_active=False)
        self.assertFalse(adapter._maybe_preempt_turn("group:1"))
        self.assertEqual(sessions.calls, [])

    def test_mention_preempts(self):
        sessions = _FakeSessions()
        adapter = _bare_adapter(sessions, [_msg("千雪在吗", at=True)])
        self.assertTrue(adapter._maybe_preempt_turn("group:1"))
        self.assertEqual(sessions.calls, ["group:1"])

    def test_private_chat_preempts(self):
        sessions = _FakeSessions()
        adapter = _bare_adapter(sessions, [_msg("你好")])
        message = adapter._pending["group:1"][0]
        message.message_type = "private"
        adapter._trigger["respond_to_private"] = True
        self.assertTrue(adapter._maybe_preempt_turn("group:1"))
        self.assertEqual(sessions.calls, ["group:1"])

    def test_ordinary_group_chatter_does_not_preempt(self):
        sessions = _FakeSessions()
        adapter = _bare_adapter(sessions, [_msg("今天吃什么")])
        adapter._trigger["reply_necessity"] = {"enabled": True, "threshold": 999}
        self.assertFalse(adapter._maybe_preempt_turn("group:1"))
        self.assertEqual(sessions.calls, [])

    def test_idle_session_is_reported_as_not_preempted(self):
        sessions = _FakeSessions(count=0)
        adapter = _bare_adapter(sessions, [_msg("千雪", at=True)])
        self.assertFalse(adapter._maybe_preempt_turn("group:1"))
        self.assertEqual(sessions.calls, ["group:1"])


class QQSessionManagerInterruptTest(unittest.TestCase):
    def _manager(self, session):
        from plugins.qq_adapter.session import QQSessionManager

        manager = QQSessionManager.__new__(QQSessionManager)
        manager._sessions = {"group:1": session}
        manager._global_lock = threading.RLock()
        return manager

    def test_interrupt_turn_forwards_to_the_session(self):
        calls = []

        class _Session:
            last_turn_interrupted = False

            def interrupt_turns(self):
                calls.append("interrupt")
                self.last_turn_interrupted = True
                return 1

        session = _Session()
        manager = self._manager(session)
        self.assertEqual(manager.interrupt_turn("group:1"), 1)
        self.assertTrue(manager.turn_interrupted("group:1"))
        self.assertFalse(manager.turn_stopped("group:1"))
        self.assertEqual(calls, ["interrupt"])

    def test_unknown_chat_is_never_created_just_to_interrupt(self):
        manager = self._manager(None)
        manager._sessions = {}
        self.assertEqual(manager.interrupt_turn("group:404"), 0)
        self.assertFalse(manager.turn_interrupted("group:404"))


class QQTurnHistoryTest(unittest.TestCase):
    """A preempted turn must not store an empty assistant message."""

    def _run_turn(self, answer, stopped=False, interrupted=False):
        from plugins.qq_adapter.session import QQSessionManager
        from types import SimpleNamespace

        class _Chat:
            profile = None
            last_turn_stopped = stopped
            last_turn_interrupted = interrupted
            conversation_history = []

            def _refresh_profile(self):
                return None

            def _process_with_history(self, *args, **kwargs):
                return answer

        chat = _Chat()
        manager = QQSessionManager.__new__(QQSessionManager)
        manager._lock_for = lambda key: threading.RLock()
        manager.get_session = lambda key: chat
        manager._turn_counts = {}
        manager._hook_manager = SimpleNamespace(emit=lambda *a, **k: None)
        manager._plugin_manager = None
        manager._save = lambda key: None
        manager._run_turn_intervals = lambda count, history: None
        manager._i18n = None
        manager.run_turn("group:1", "hi")
        return chat.conversation_history

    def test_interrupted_empty_turn_stores_only_the_prompt(self):
        history = self._run_turn("", interrupted=True)
        self.assertEqual(history, [{"role": "user", "content": "hi"}])

    def test_interrupted_partial_turn_keeps_the_partial_answer(self):
        history = self._run_turn("说到一半", interrupted=True)
        self.assertEqual(history[-1], {"role": "assistant", "content": "说到一半"})

    def test_normal_empty_turn_keeps_the_old_behaviour(self):
        history = self._run_turn("")
        self.assertEqual(history[-1], {"role": "assistant", "content": ""})


class QQDebouncePreemptTest(unittest.IsolatedAsyncioTestCase):
    """After a preemption the batch must not wait out another full window."""

    async def test_debounce_continues_as_soon_as_the_turn_stops(self):
        adapter = _bare_adapter(_FakeSessions(), [_msg("@我", at=True)])
        adapter._gen = {"group:1": 7}
        adapter._tasks = {}
        processed = []

        async def fake_process(key):
            processed.append(key)

        adapter._process_pending = fake_process

        task = asyncio.ensure_future(adapter._debounce("group:1", 7, 0.01))
        await asyncio.sleep(0.1)
        self.assertEqual(processed, [])
        # The preempted turn ends at its safe boundary.
        adapter._turn_active.pop("group:1", None)
        await asyncio.wait_for(task, timeout=1.0)
        self.assertEqual(processed, ["group:1"])

    async def test_stale_debounce_task_does_not_double_process(self):
        adapter = _bare_adapter(_FakeSessions(), [_msg("@我", at=True)])
        adapter._gen = {"group:1": 9}   # a newer message bumped the generation
        adapter._tasks = {}
        processed = []

        async def fake_process(key):
            processed.append(key)

        adapter._process_pending = fake_process
        adapter._turn_active.pop("group:1", None)
        await asyncio.wait_for(adapter._debounce("group:1", 8, 0.01), timeout=1.0)
        self.assertEqual(processed, [])


if __name__ == "__main__":
    unittest.main()
