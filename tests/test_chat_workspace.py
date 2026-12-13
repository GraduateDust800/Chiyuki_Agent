"""Tests for per-conversation workspaces (``src/chat_workspace.py``).

Run with::

    python -m unittest tests.test_chat_workspace -v
"""

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.chat_workspace import ChatWorkspaceStore, safe_dir_name  # noqa: E402


class ChatWorkspaceStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.root = self.base / "workspaces"
        self.shared = self.base / "shared"
        self.store = ChatWorkspaceStore(
            str(self.root),
            store_path=str(self.base / "workspaces.json"),
            shared_root=str(self.shared),
        )

    def tearDown(self):
        self._tmp.cleanup()

    # ----------------------------------------------------------------- layout

    def test_safe_dir_name(self):
        self.assertEqual(safe_dir_name("group:1127922516"), "group_1127922516")
        self.assertEqual(safe_dir_name("private:1299168661"), "private_1299168661")
        self.assertEqual(safe_dir_name("a/b:c d"), "a_b_c_d")
        self.assertEqual(safe_dir_name(""), "unknown")

    def test_per_chat_defaults_are_distinct_and_created(self):
        group = self.store.path_for("group:111")
        private = self.store.path_for("private:222")
        self.assertNotEqual(group, private)
        self.assertEqual(group, os.path.join(str(self.root), "group_111"))
        self.assertEqual(private, os.path.join(str(self.root), "private_222"))
        self.assertTrue(os.path.isdir(group))
        self.assertTrue(os.path.isdir(private))

    def test_create_false_does_not_touch_disk(self):
        path = self.store.path_for("group:333", create=False)
        self.assertFalse(os.path.exists(path))

    def test_shared_mode_uses_shared_root(self):
        store = ChatWorkspaceStore(
            str(self.root), mode="shared", shared_root=str(self.shared))
        self.assertEqual(store.path_for("group:1"), str(self.shared))
        self.assertEqual(store.path_for("private:2"), str(self.shared))

    # --------------------------------------------------------------- switching

    def test_override_persists_across_reload(self):
        target = self.base / "project"
        self.store.set("group:111", str(target))
        self.assertTrue(os.path.isdir(target))

        reloaded = ChatWorkspaceStore(
            str(self.root), store_path=str(self.base / "workspaces.json"))
        self.assertTrue(reloaded.is_override("group:111"))
        self.assertEqual(reloaded.path_for("group:111", create=False), str(target))

    def test_relative_target_lands_under_root(self):
        path = self.store.set("group:111", "my-project")
        self.assertEqual(path, os.path.join(str(self.root), "my-project"))

    def test_reset_restores_default(self):
        self.store.set("group:111", "other")
        path = self.store.reset("group:111")
        self.assertFalse(self.store.is_override("group:111"))
        self.assertEqual(path, os.path.join(str(self.root), "group_111"))

    def test_custom_paths_can_be_forbidden(self):
        locked = ChatWorkspaceStore(
            str(self.root),
            store_path=str(self.base / "locked.json"),
            allow_custom=False,
        )
        with self.assertRaises(ValueError):
            locked.resolve_target("../outside")
        with self.assertRaises(ValueError):
            locked.resolve_target("/tmp/somewhere-else")
        # Inside the root is still fine.
        self.assertTrue(locked.resolve_target("inside").startswith(str(self.root)))

    def test_custom_paths_allowed_by_default(self):
        target = self.base / "elsewhere"
        path = self.store.set("group:111", str(target))
        self.assertEqual(path, str(target))
        self.assertTrue(os.path.isdir(target))

    # ------------------------------------------------------------------- views

    def test_list_dirs_marks_overrides(self):
        self.store.path_for("group:1")
        self.store.path_for("group:2")
        outside = self.base / "outside"
        self.store.set("group:3", str(outside))

        entries = {entry["name"]: entry for entry in self.store.list_dirs()}
        self.assertIn("group_1", entries)
        self.assertIn("group_2", entries)
        self.assertEqual(entries["outside"]["chats"], ["group:3"])
        self.assertFalse(entries["outside"]["inside_root"])

    def test_snapshot_reports_configuration(self):
        snap = self.store.snapshot()
        self.assertEqual(snap["mode"], "per_chat")
        self.assertEqual(snap["root"], str(self.root))
        self.assertEqual(snap["shared_root"], str(self.shared))


class QQWorkspaceWrapperTest(unittest.TestCase):
    """The QQ wrapper turns ``config.yaml``'s ``workspace`` block into a store."""

    def test_build_honours_config(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        from plugins.qq_adapter import workspace as qq_ws

        cfg = {
            "workspace": {
                "mode": "shared",
                "root": str(Path(tmp.name) / "root"),
                "shared_root": str(Path(tmp.name) / "shared"),
                "allow_custom": False,
            }
        }
        store = qq_ws.build(cfg)
        self.assertEqual(store.mode, "shared")
        self.assertEqual(store.shared_root, str(Path(tmp.name).resolve() / "shared"))
        self.assertFalse(store.allow_custom)

    def test_build_defaults_match_documented_layout(self):
        from plugins.qq_adapter import workspace as qq_ws

        store = qq_ws.build({})
        self.assertEqual(store.mode, "per_chat")
        self.assertEqual(store.root, str(qq_ws.DEFAULT_ROOT.resolve()))
        self.assertTrue(store.path_for("group:123", create=False).endswith("group_123"))


class QQWorkspaceCommandTest(unittest.TestCase):
    """``/workspace`` drives the session manager end to end."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)

        from plugins.qq_adapter.commands import register_commands
        from plugins.qq_adapter.session import QQSessionManager
        from src.commands import CommandRegistry
        from src.session_context import bind_session

        self.bind_session = bind_session
        self.store = ChatWorkspaceStore(
            str(base / "ws"), store_path=str(base / "ws.json"))
        self.manager = QQSessionManager(
            None, None, None, None, None, workspace_store=self.store)

        adapter = types.SimpleNamespace(sessions=self.manager)
        plugin = types.SimpleNamespace(adapter=adapter)
        ctx = types.SimpleNamespace(command_registry=CommandRegistry())
        register_commands(ctx, plugin)
        self.registry = ctx.command_registry

        # A live "session" for group 111, like ``get_session`` would create.
        self.key = "group:111"
        self.live = types.SimpleNamespace(
            workspace=self.manager.workspace_for(self.key))
        self.manager._sessions[self.key] = self.live
        self.session = types.SimpleNamespace(umo=f"qq:{self.key}")

    def run_cmd(self, *args):
        with self.bind_session(self.session):
            status, output = self.registry.execute_detailed(
                "workspace", [str(a) for a in args])
        self.assertEqual(status, "ok")
        return output or ""

    def test_status_shows_per_chat_directory(self):
        out = self.run_cmd()
        self.assertIn("工作区", out)
        self.assertIn(self.store.path_for(self.key, create=False), out)

    def test_use_switches_and_applies_to_live_session(self):
        out = self.run_cmd("use", "shared-project")
        expected = str(Path(self.store.root) / "shared-project")
        self.assertIn(expected, out)
        self.assertEqual(self.live.workspace, expected)
        self.assertTrue(os.path.isdir(expected))

    def test_new_creates_a_directory(self):
        out = self.run_cmd("new", "bot-lab")
        expected = str(Path(self.store.root) / "bot-lab")
        self.assertIn(expected, out)
        self.assertTrue(os.path.isdir(expected))
        self.assertEqual(self.manager.workspace_for(self.key), expected)

    def test_reset_returns_to_own_directory(self):
        self.run_cmd("use", "somewhere-else")
        out = self.run_cmd("reset")
        default = os.path.join(self.store.root, "group_111")
        self.assertIn(default, out)
        self.assertEqual(self.manager.workspace_for(self.key), default)

    def test_list_marks_current_directory(self):
        out = self.run_cmd("list")
        self.assertIn("group_111", out)
        self.assertIn("当前", out)

    def test_switch_by_explicit_chat_key(self):
        other = "group:222222"
        self.manager._sessions[other] = types.SimpleNamespace(
            workspace=self.manager.workspace_for(other))
        out = self.run_cmd("use", other, "shared-x")
        self.assertIn("群 222222", out)
        self.assertEqual(
            self.manager.workspace_for(other),
            os.path.join(self.store.root, "shared-x"))
        # The sending chat is untouched.
        self.assertEqual(
            self.manager.workspace_for("group:111"),
            os.path.join(self.store.root, "group_111"))


class ChatSessionWorkspaceTest(unittest.TestCase):
    """Switching a live session's workspace rebuilds the advertised path."""

    def test_switch_rebuilds_system_prompt(self):
        from src.chat import ChatSession
        from src.commands import CommandRegistry

        class MainClientStub:
            character_id = "test"
            system_prompt = "you are a test character"
            model = "test-model"

            def __getattr__(self, name):  # unknown attributes read as None
                return None

        with tempfile.TemporaryDirectory() as tmp:
            first = os.path.join(tmp, "group_123")
            second = os.path.join(tmp, "shared")
            os.makedirs(first)
            os.makedirs(second)

            session = ChatSession(
                MainClientStub(), None, None, CommandRegistry(),
                workspace=first, umo="qq:group:123")
            self.assertIn(first, str(session._system_message))

            session.workspace = second
            self.assertEqual(session.workspace, second)
            self.assertIn(second, str(session._system_message))


if __name__ == "__main__":
    unittest.main()
