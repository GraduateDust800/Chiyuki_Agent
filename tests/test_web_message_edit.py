"""Integration test for editing prompts and switching reply versions.

Builds the real WebUI ASGI app against a throwaway data directory and drives
the socket handlers directly (the socket layer is stubbed, the turn pipeline is
real except for the model call).

Run with::

    python -m unittest tests.test_web_message_edit -v
"""

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class WebMessageEditTest(unittest.TestCase):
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

        async def fake_emit(event, data=None, to=None, room=None, **kwargs):
            self.events.append((event, data))

        async def fake_enter_room(sid, room, namespace=None):
            return None

        self.sio.emit = fake_emit
        self.sio.enter_room = fake_enter_room

        self.sid = f"test-{id(self)}"
        self.session_id = self.sm.create_session("edit-test")
        s = self.sm.get_session(self.session_id)
        s._begin_turn = lambda message: None
        s._finish_turn = lambda *a, **k: None
        s.pending_resume = None
        s._process_with_history = self._fake_model
        self.session = s
        self.answers = []

    def tearDown(self):
        self.sio.emit = self._saved_emit
        self.sio.enter_room = self._saved_enter

    def _fake_model(self, message, history, *args, **kwargs):
        answer = f"回答:{message}"
        self.answers.append(answer)
        return answer

    def _fake_model_with_timeline(self, message, history, callbacks=None, **kwargs):
        """Simulate a complete model/tool round without calling a real model."""
        callbacks = callbacks or {}
        callbacks["thinking:start"]({})
        callbacks["thinking:summary_chunk"]({"step": 1, "text": "检查输入"})
        callbacks["thinking:block"]({
            "step": 1, "block": "hidden raw reasoning", "summary": "检查输入",
        })
        callbacks["thinking:end"]({})
        callbacks["tool:streaming"]({"id": "call-1", "name": "echo"})
        callbacks["tool:args"]({"id": "call-1", "text": '{"text":"hello"}'})
        callbacks["tool:ready"]({"id": "call-1", "name": "echo"})
        callbacks["tool:exec"]({
            "id": "call-1", "name": "echo", "arguments": {"text": "hello"},
        })
        callbacks["tool:result"]({
            "id": "call-1", "name": "echo", "output": "工具结果:hello",
        })
        answer = f"回答:{message}"
        self.answers.append(answer)
        if callbacks.get("answer:chunk"):
            callbacks["answer:start"]({})
            callbacks["answer:chunk"]({"text": answer})
            callbacks["answer:end"]({})
        return answer

    def _call(self, event, data):
        handler = self.sio.handlers["/"][event]
        asyncio.run(handler(self.sid, data))

    def _seed(self):
        """Two finished turns, as a reloaded conversation would look."""
        self.session.conversation_history.extend([
            {"role": "user", "content": "第一问", "display": "第一问"},
            {"role": "assistant", "content": "第一答"},
            {"role": "user", "content": "第二问", "display": "第二问"},
            {"role": "assistant", "content": "第二答"},
        ])

    # ------------------------------------------------------------------ tests

    def test_edit_last_turn_replaces_prompt_and_answer(self):
        self._seed()
        self._call("edit_message", {
            "session_id": self.session_id, "turn_index": 1, "text": "改过的第二问",
        })
        history = self.session.conversation_history
        self.assertEqual(len(history), 4)
        self.assertEqual(history[2]["content"], "改过的第二问")
        self.assertEqual(history[2]["display"], "改过的第二问")
        self.assertEqual(history[3]["content"], "回答:改过的第二问")
        self.assertEqual(len(history[2]["replies"]), 1)

        complete = [d for e, d in self.events if e == "message:complete"]
        self.assertTrue(complete)
        info = complete[-1]["versions"]
        self.assertEqual(info[-1]["versions"], 1)

    def test_edit_older_turn_truncates_later_turns(self):
        self._seed()
        self._call("edit_message", {
            "session_id": self.session_id, "turn_index": 0, "text": "新第一问",
        })
        history = self.session.conversation_history
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["content"], "新第一问")
        self.assertEqual(history[1]["content"], "回答:新第一问")

    def test_regenerate_keeps_previous_reply_as_version(self):
        self._seed()
        self._call("regenerate", {"session_id": self.session_id, "turn_index": 1})
        history = self.session.conversation_history
        self.assertEqual(len(history), 4)
        self.assertEqual(history[3]["content"], "回答:第二问")
        self.assertEqual([v["content"] for v in history[2]["replies"]],
                         ["第二答", "回答:第二问"])
        self.assertEqual(history[2]["reply_index"], 1)

        complete = [d for e, d in self.events if e == "message:complete"]
        self.assertEqual(complete[-1]["versions"][-1]["versions"], 2)

    def test_regenerate_older_turn_keeps_only_its_own_reply(self):
        self._seed()
        self._call("regenerate", {"session_id": self.session_id, "turn_index": 0})
        history = self.session.conversation_history
        self.assertEqual(len(history), 2)
        self.assertEqual([v["content"] for v in history[0]["replies"]],
                         ["第一答", "回答:第一问"])

    def test_select_version_swaps_content_and_emits(self):
        self._seed()
        self._call("regenerate", {"session_id": self.session_id, "turn_index": 1})
        self.events.clear()
        self._call("select_version", {
            "session_id": self.session_id, "assistant_index": 1, "version_index": 0,
        })
        history = self.session.conversation_history
        self.assertEqual(history[3]["content"], "第二答")
        self.assertEqual(history[2]["reply_index"], 0)
        changed = [d for e, d in self.events if e == "version:changed"]
        self.assertTrue(changed)
        self.assertEqual(changed[-1]["content"], "第二答")
        self.assertEqual(changed[-1]["versions"], 2)

        # Switching back restores the regenerated answer.
        self._call("select_version", {
            "session_id": self.session_id, "assistant_index": 1, "version_index": 1,
        })
        self.assertEqual(self.session.conversation_history[3]["content"], "回答:第二问")

    def test_full_web_timeline_is_persisted_with_user_and_assistant_messages(self):
        from plugins.web_ui import storage

        # Also cover non-streaming turns: their final answer has no live chunks.
        self.sm.set_session_stream(self.session_id, False, None)
        self.session._process_with_history = self._fake_model_with_timeline
        self._call("send_message", {
            "session_id": self.session_id,
            "message": "请记录这一轮",
            "display": "请记录这一轮",
            "attachments": [],
            "images": [],
        })

        history = self.session.conversation_history
        self.assertEqual([m["role"] for m in history], ["user", "assistant"])
        self.assertEqual(history[0]["content"], "请记录这一轮")
        self.assertEqual(history[1]["content"], self.answers[-1])
        complete = [data for event, data in self.events if event == "message:complete"]
        self.assertTrue(complete)
        self.assertEqual(complete[-1]["content"], self.answers[-1])
        web = history[1]["web"]
        self.assertEqual(web["thinking"]["blocks"], [
            {"step": 1, "raw": "检查输入"},
        ])
        self.assertFalse(web["thinking"]["active"])
        self.assertTrue(web["thinking"]["done"])
        self.assertEqual([p["type"] for p in web["parts"]], ["tool", "answer"])
        tool, answer = web["parts"]
        self.assertEqual(tool["args"], {"text": "hello"})
        self.assertEqual(tool["output"], "工具结果:hello")
        self.assertEqual(tool["status"], "done")
        self.assertEqual(answer["text"], self.answers[-1])

        # What the browser receives after a restart is the same complete record.
        stored = storage.load_session_data(self.session_id, None)
        self.assertEqual(stored["history"], history)

    def test_reply_versions_keep_and_restore_their_own_web_timeline(self):
        old_web = {
            "thinking": {
                "active": False, "done": True, "elapsed_ms": 12,
                "blocks": [{"step": 1, "raw": "旧思考"}],
            },
            "parts": [{
                "type": "tool", "id": "old-call", "name": "old_tool",
                "args": {}, "output": "旧工具结果", "status": "done",
            }],
        }
        self.session.conversation_history.extend([
            {"role": "user", "content": "问题"},
            {"role": "assistant", "content": "旧回答", "web": old_web},
        ])
        self.session._process_with_history = self._fake_model_with_timeline
        self._call("regenerate", {"session_id": self.session_id, "turn_index": 0})

        user, assistant = self.session.conversation_history
        self.assertEqual(user["replies"][0]["web"], old_web)
        self.assertEqual(
            user["replies"][1]["web"]["thinking"]["blocks"][0]["raw"],
            "检查输入",
        )

        self._call("select_version", {
            "session_id": self.session_id, "assistant_index": 0, "version_index": 0,
        })
        self.assertEqual(assistant["content"], "旧回答")
        self.assertEqual(assistant["web"], old_web)
        changed = [d for e, d in self.events if e == "version:changed"]
        self.assertEqual(changed[-1]["web"], old_web)

        self._call("select_version", {
            "session_id": self.session_id, "assistant_index": 0, "version_index": 1,
        })
        self.assertEqual(assistant["content"], "回答:问题")
        self.assertEqual(assistant["web"]["parts"][0]["output"], "工具结果:hello")

    def test_unknown_index_is_reported_and_history_untouched(self):
        self._seed()
        before = [dict(m) for m in self.session.conversation_history]
        self._call("regenerate", {"session_id": self.session_id, "turn_index": 9})
        self.assertEqual(self.session.conversation_history, before)
        errors = [d for e, d in self.events if e == "error"]
        self.assertTrue(errors)

    def test_edited_history_still_feeds_the_model(self):
        """UI-only keys (``replies``) must never reach the model payload."""
        self._seed()
        self._call("regenerate", {"session_id": self.session_id, "turn_index": 1})
        entry = self.session.conversation_history[2]
        self.assertIn("replies", entry)
        model_history = [
            {k: v for k, v in m.items()
             if k in ("role", "content", "name", "tool_calls", "tool_call_id")}
            for m in self.session.conversation_history
        ]
        self.assertFalse(any("replies" in m for m in model_history))


if __name__ == "__main__":
    unittest.main()
