"""WebUI: a prompt typed mid-turn preempts the running turn.

Drives the real socket handlers of ``create_server`` (only ``sio`` is stubbed)
and replaces the model call with a controlled blocking fake, so the exact
ordering can be asserted: the second prompt must come back immediately, the
first turn must be cut at its next boundary (not after its full runtime), and
the queued prompt must then be answered.

Run with::

    python -m unittest tests.test_web_queue_preempt -v
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class WebQueuePreemptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from plugins.web_ui import storage
        from plugins.web_ui.session_manager import SessionManager
        from plugins.web_ui import server as web_server
        from src import web_accounts

        cls._tmp = tempfile.TemporaryDirectory()
        base = Path(cls._tmp.name)
        cls._saved = {
            "data": storage.DATA_DIR,
            "sessions": storage.SESSIONS_DIR,
            "index": storage.INDEX_PATH,
            "users": storage.USERS_DIR,
            "accounts_path": web_accounts.ACCOUNTS_PATH,
        }
        storage.DATA_DIR = base
        storage.SESSIONS_DIR = base / "sessions"
        storage.INDEX_PATH = base / "index.json"
        storage.USERS_DIR = base / "users"
        storage.ensure_user_dirs(None)

        cls.store = web_accounts.AccountStore(base)
        web_accounts._default_store = cls.store

        os.environ["CHIYUKI_WEBUI_NO_SERVE"] = "1"

        class _StubClient:
            character_id = "test-persona"
            system_prompt = "test system prompt"
            model = "test-model"
            supports_vision = False

        sm = SessionManager(workspace_root=str(base / "legacy-ws"))
        sm._main_client = _StubClient()
        sm._init_owner_workspaces(None)
        cls.app = web_server.create_server(
            sm, host="127.0.0.1", port=0, no_browser=True, auth_enabled=False,
        )
        cls.sm = sm
        cls.sio = cls.app.sio

    @classmethod
    def tearDownClass(cls):
        from plugins.web_ui import storage
        from src import web_accounts

        os.environ.pop("CHIYUKI_WEBUI_NO_SERVE", None)
        saved = cls._saved
        storage.DATA_DIR = saved["data"]
        storage.SESSIONS_DIR = saved["sessions"]
        storage.INDEX_PATH = saved["index"]
        storage.USERS_DIR = saved["users"]
        web_accounts._default_store = None
        web_accounts.ACCOUNTS_PATH = saved["accounts_path"]
        cls._tmp.cleanup()

    # ------------------------------------------------------------------ setup

    def setUp(self):
        self.events = []
        self._saved_emit = self.sio.emit
        self._saved_enter = self.sio.enter_room

        from plugins.web_ui import server as web_server
        self._saved_grace = web_server.STOP_GRACE_SECONDS
        self._saved_kill_wait = web_server.STOP_KILL_WAIT_SECONDS
        # Keep the stop button's waits short: the tests care about the order of
        # events, not about the production 3s / 2s grace windows.
        web_server.STOP_GRACE_SECONDS = 0.4
        web_server.STOP_KILL_WAIT_SECONDS = 0.4

        async def fake_emit(event, data=None, to=None, room=None, **kwargs):
            self.events.append((event, data))

        async def fake_enter_room(sid, room, namespace=None):
            return None

        self.sio.emit = fake_emit
        self.sio.enter_room = fake_enter_room

        self.sid = f"test-{id(self)}"
        self.session_id = self.sm.create_session("preempt-test")
        s = self.sm.get_session(self.session_id)
        s._begin_turn = lambda message: None
        s._finish_turn = lambda *a, **k: None
        s.pending_resume = None
        self.session = s

        self.prompts = []
        self.answers = []
        self.started = threading.Event()
        self.block_turns = 1
        self.empty_when_cut = False
        s._process_with_history = self._fake_model

    def tearDown(self):
        from plugins.web_ui import server as web_server
        web_server.STOP_GRACE_SECONDS = self._saved_grace
        web_server.STOP_KILL_WAIT_SECONDS = self._saved_kill_wait
        self.sio.emit = self._saved_emit
        self.sio.enter_room = self._saved_enter

    def _fake_model(self, message, history, *args, **kwargs):
        """Block like a long turn until the soft interrupt arrives."""
        cancel = kwargs.get("cancel_event")
        token = self.session._begin_turn_cancel(cancel)
        self.prompts.append(message)
        try:
            if self.block_turns > 0:
                self.block_turns -= 1
                self.started.set()
                deadline = time.time() + 10.0
                while time.time() < deadline and not token.is_set():
                    time.sleep(0.005)
                if token.is_set():
                    text = "" if self.empty_when_cut else "半截:" + message
                    self.answers.append(text)
                    return text
            text = "完整:" + message
            self.answers.append(text)
            return text
        finally:
            self.session._end_turn_cancel(token)

    def _stuck_model(self, message, history, *args, **kwargs):
        """Block like a *tool* that only returns once its killer fires.

        The soft stop gives it a short grace; if it is still running after
        that, the stop button kills it -- and only if even the killer does not
        release it is the turn detached from the session.
        """
        cancel = kwargs.get("cancel_event")
        token = self.session._begin_turn_cancel(cancel)
        self.prompts.append(message)
        token.register_killer(self._kill_stuck)
        try:
            self.started.set()
            self.released.wait(10.0)
            return ""
        finally:
            self.session._end_turn_cancel(token)

    def _unkillable_model(self, message, history, *args, **kwargs):
        """Block in something that ignores both the stop and its killer."""
        cancel = kwargs.get("cancel_event")
        token = self.session._begin_turn_cancel(cancel)
        self.prompts.append(message)
        if len(self.prompts) > 1:
            self.session._end_turn_cancel(token)
            return "完整:" + message
        token.register_killer(self._deaf_killer)
        try:
            self.started.set()
            self.released.wait(10.0)
            return ""
        finally:
            self.session._end_turn_cancel(token)

    def _kill_stuck(self):
        self.killed.append(1)
        self.released.set()

    def _deaf_killer(self):
        # Deliberately useless: an in-process blocking call cannot be killed.
        self.killed.append(1)

    def _stop(self):
        stop = self.sio.handlers["/"]["abort_message"]
        asyncio.run(stop(self.sid, {"session_id": self.session_id}))

    def _send(self, text):
        handler = self.sio.handlers["/"]["send_message"]
        asyncio.run(handler(self.sid, {"session_id": self.session_id, "message": text}))

    def _send_in_thread(self, text):
        done = threading.Event()
        errors = []

        def run():
            try:
                self._send(text)
            except Exception as exc:  # surfaced by the assertion below
                errors.append(exc)
            finally:
                done.set()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread, done, errors

    def _notice_texts(self):
        return [d.get("message", "") for e, d in self.events if e == "notice"]

    def _queue_sizes(self):
        return [len(d.get("items") or [])
                for e, d in self.events if e == "queue:updated"]

    # ------------------------------------------------------------------ tests

    def test_new_prompt_preempts_instead_of_waiting_for_the_turn(self):
        thread, done, errors = self._send_in_thread("A问")
        self.assertTrue(self.started.wait(5.0), "the first turn never started")

        started_at = time.time()
        self._send("B问")  # must return at once, without waiting for A
        queue_latency = time.time() - started_at
        self.assertLess(queue_latency, 1.0,
                        "queueing must not block on the running turn")
        self.assertTrue(any("打断" in text for text in self._notice_texts()),
                        self._notice_texts())

        self.assertTrue(done.wait(5.0), "the preempted turn never finished")
        self.assertEqual(errors, [])
        self.assertFalse(thread.is_alive())

        history = self.session.conversation_history
        roles = [m["role"] for m in history]
        self.assertEqual(roles, ["user", "assistant", "user", "assistant"])
        self.assertEqual(history[1]["content"], "半截:" + self.prompts[0])
        self.assertEqual(history[3]["content"], "完整:" + self.prompts[1])
        self.assertEqual(self.answers, ["半截:" + self.prompts[0],
                                        "完整:" + self.prompts[1]])
        # The queue was emptied by the drain that follows the cut turn.
        self.assertEqual(self._queue_sizes()[-1], 0)

    def test_preempted_before_any_text_stores_no_empty_answer(self):
        self.empty_when_cut = True
        thread, done, errors = self._send_in_thread("A问")
        self.assertTrue(self.started.wait(5.0))

        self._send("B问")
        self.assertTrue(done.wait(5.0))
        self.assertEqual(errors, [])

        history = self.session.conversation_history
        # No dangling empty assistant message: just the two prompts and B's reply.
        self.assertEqual([m["role"] for m in history], ["user", "user", "assistant"])
        self.assertEqual(history[-1]["content"], "完整:" + self.prompts[1])

    def test_stop_button_still_drops_the_queue(self):
        thread, done, errors = self._send_in_thread("A问")
        self.assertTrue(self.started.wait(5.0))
        self._send("B问")

        stop = self.sio.handlers["/"]["abort_message"]
        asyncio.run(stop(self.sid, {"session_id": self.session_id}))
        self.assertTrue(done.wait(5.0))
        self.assertEqual(errors, [])

        # A hard stop kills the turn and drops the parked prompt: B never runs.
        self.assertEqual(len(self.prompts), 1)
        # The partial text the user already saw stays in history (a stop is not
        # a preemption: it keeps ``last_turn_stopped`` semantics).
        self.assertEqual([m["role"] for m in self.session.conversation_history],
                         ["user", "assistant"])

    def test_stop_button_first_press_is_soft(self):
        """One press: soft first, but bounded -- the stuck tool is then killed."""
        self.released = threading.Event()
        self.killed = []
        self.session._process_with_history = self._stuck_model

        thread, done, errors = self._send_in_thread("A问")
        self.assertTrue(self.started.wait(5.0), "the turn never started")

        pressed_at = time.time()
        self._stop()
        # The press returned on its own (after the short grace), even though the
        # tool ignored it: the button never feels dead.
        self.assertLess(time.time() - pressed_at, 3.0)
        self.assertTrue(any("正在停止" in text for text in self._notice_texts()),
                        self._notice_texts())
        # Past the grace the tool was killed and the turn unwound.
        self.assertEqual(self.killed, [1], "the stuck tool must be killed")
        self.assertTrue(done.wait(5.0))
        self.assertEqual(errors, [])
        self.assertFalse(thread.is_alive())
        # The browser saw the round end as a user-terminated one.
        self.assertTrue(any("用户终止" in text for text in self._notice_texts()),
                        self._notice_texts())
        # Only the prompt is stored: no assistant reply was triggered.
        self.assertEqual([m["role"] for m in self.session.conversation_history],
                         ["user"])

    def test_stop_button_second_press_forces_everything(self):
        """Pressed again while the soft stop unwinds: hard stop, all dies."""
        self.released = threading.Event()
        self.killed = []
        self.session._process_with_history = self._stuck_model

        thread, done, errors = self._send_in_thread("A问")
        self.assertTrue(self.started.wait(5.0))

        first = threading.Thread(target=self._stop, daemon=True)
        first.start()
        time.sleep(0.1)  # still inside the grace window
        self.assertEqual(self.killed, [], "the soft stop must not kill at once")

        pressed_at = time.time()
        self._stop()   # second press: the hard stop fires the killer at once
        self.assertLess(time.time() - pressed_at, 0.5)
        first.join(5.0)

        self.assertEqual(self.killed, [1])
        self.assertTrue(any("强制" in text for text in self._notice_texts()),
                        self._notice_texts())
        self.assertTrue(done.wait(5.0))
        self.assertEqual(errors, [])
        self.assertFalse(thread.is_alive())

    def test_stop_on_an_idle_session_clears_a_stale_processing_state(self):
        """Pressing stop with nothing running must still reset the UI."""
        self._stop()
        interrupted = [d for e, d in self.events if e == "turn:interrupted"]
        self.assertTrue(interrupted, [e for e, _ in self.events])
        busy = [d.get("running") for e, d in self.events if e == "session:busy"]
        self.assertIs(busy[-1], False)
        self.assertEqual(self._notice_texts(), [])

    def test_unkillable_tool_is_detached_and_the_session_unlocks(self):
        """A tool that ignores the killer must still free the composer."""
        self.released = threading.Event()
        self.killed = []
        self.session._process_with_history = self._unkillable_model

        thread, done, errors = self._send_in_thread("A问")
        self.assertTrue(self.started.wait(5.0), "the turn never started")

        pressed_at = time.time()
        self._stop()
        elapsed = time.time() - pressed_at
        # The handler gave up waiting (grace + one kill window) and returned.
        self.assertLess(elapsed, 5.0)
        self.assertEqual(self.killed, [1], "the killer fired once")
        # The browser was told the round ended as an error, not with a reply.
        interrupted = [d for e, d in self.events if e == "turn:interrupted"]
        self.assertTrue(interrupted, [e for e, _ in self.events])
        self.assertTrue(any("用户终止" in (d.get("message") or "")
                            for d in interrupted), interrupted)
        busy = [d.get("running") for e, d in self.events if e == "session:busy"]
        self.assertIs(busy[-1], False)
        # The stuck worker is still parked on the tool, but it no longer blocks
        # the session: a new prompt is answered instead of being queued.
        self.assertTrue(thread.is_alive())
        self.events.clear()
        self._send("B问")
        self.assertEqual(len(self.prompts), 2, "the new prompt never reached the model")
        self.assertFalse(any("排队" in text for text in self._notice_texts()),
                         self._notice_texts())
        self.released.set()
        self.assertTrue(done.wait(5.0))
        self.assertEqual(errors, [])
        # The orphaned turn wrote nothing: only B's exchange is in the history.
        self.assertEqual([m["role"] for m in self.session.conversation_history],
                         ["user", "assistant"])
        self.assertTrue(self.session.conversation_history[-1]["content"].endswith("B问"))


if __name__ == "__main__":
    unittest.main()
