"""Workspace-digest isolation between QQ chats and WebUI accounts.

``context_compactor`` caches digests **per workspace path**. This test pins the
two properties that make the feature safe:

* a QQ group / private chat only sees digests from chats in *its own* workspace
  (each chat has its own directory by default);
* WebUI sessions are indexed per account (``Web/users/<uid>/index.json``) and
  still share digests when they genuinely share a workspace path.

Run with::

    python -m unittest tests.test_workspace_digest_isolation -v
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import plugins.context_compactor as compactor  # noqa: E402
from plugins.qq_adapter import workspace as qq_ws  # noqa: E402
from src.chat_workspace import ChatWorkspaceStore  # noqa: E402


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class WorkspaceDigestIsolationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)

        self.web = self.base / "Web"
        self.qq_data = self.base / "data" / "plugin_data" / "qq_adapter"
        self.project = self.base / "projects" / "chiyuki"
        self.project.mkdir(parents=True)

        # ---- WebUI: two accounts, both on the project workspace -----------
        self._write_web_account("u1", "s1")
        self._write_web_account("u2", "s2")

        # ---- QQ: per-chat workspaces (default layout) ---------------------
        self.qq_root = self.base / "qq-workspaces"
        self.qq_store = ChatWorkspaceStore(
            str(self.qq_root),
            store_path=str(self.base / "qq-workspaces.json"),
            create=False,
        )
        self._write_qq_session("group:111", 1)
        self._write_qq_session("group:222", 2)
        self._write_qq_session("private:333", 3)

        self._patches = [
            mock.patch.object(compactor, "_PROJECT_ROOT", self.base),
            mock.patch.object(compactor, "_WEB_DATA_DIR", self.web),
            mock.patch.object(qq_ws, "_STORE", self.qq_store),
        ]
        for patcher in self._patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.plugin = compactor.ContextCompactorPlugin()

    # ------------------------------------------------------------- fixtures

    def _write_web_account(self, uid: str, sid: str) -> None:
        root = self.web / "users" / uid
        _write(root / "index.json", {"sessions": [{
            "id": sid,
            "name": f"session-{sid}",
            "updated_at": "2026-11-16T10:00:00",
            "message_count": 2,
            "workspace_id": "w1",
        }]})
        _write(root / "workspaces.json", {"workspaces": [{
            "id": "w1",
            "name": "chiyuki",
            "path": str(self.project),
            "is_default": True,
        }]})
        _write(root / "sessions" / f"{sid}.json", {"history": [
            {"role": "user", "content": f"hello from {sid}"},
        ]})

    def _write_qq_session(self, key: str, index: int) -> None:
        path = self.qq_data / "sessions" / f"{key.replace(':', '_')}.json"
        _write(path, {
            "key": key,
            "updated_at": f"2026-11-16T0{index}:00:00",
            "history": [{"role": "user", "content": f"message in {key}"}],
        })

    def _ids(self, workspace: str, current: str, platforms=("web", "qq")) -> list:
        entries = self.plugin._workspace_sessions(
            workspace, current, {"platforms": list(platforms), "max_sessions": 12})
        return [entry["id"] for entry in entries]

    # ----------------------------------------------------------------- tests

    def test_umo_keeps_qq_chat_identity(self):
        self.assertEqual(compactor._split_umo("qq:group:111"),
                         ("qq", "group:111"))
        self.assertEqual(compactor._split_umo("web:session:abc"),
                         ("web", "abc"))

    def test_each_qq_chat_is_its_own_workspace(self):
        ws111 = self.qq_store.path_for("group:111", create=False)
        ws222 = self.qq_store.path_for("group:222", create=False)
        self.assertNotEqual(ws111, ws222)

        # Alone in its directory: no sibling sessions, so no digest injected.
        self.assertEqual(self._ids(ws111, "group:111"), [])
        # A chat pointed at another chat's directory sees exactly that chat.
        self.assertEqual(self._ids(ws111, "group:222"), ["group:111"])

    def test_sharing_a_directory_shares_the_digest(self):
        ws111 = self.qq_store.path_for("group:111", create=False)
        self.qq_store.set("group:222", ws111)
        entries = self._ids(ws111, "group:111")
        self.assertEqual(entries, ["group:222"])

    def test_web_accounts_are_indexed_and_shared_by_workspace(self):
        project = str(self.project)
        self.assertEqual(
            sorted(self._ids(project, "s9", platforms=("web",))), ["s1", "s2"])

    def test_qq_chat_in_project_workspace_sees_web_sessions(self):
        # ``/workspace use <project>`` is the documented way to join the
        # WebUI project workspace; then digests are legitimately shared.
        self.qq_store.set("private:333", str(self.project))
        ids = self._ids(str(self.project), "private:333")
        self.assertIn("s1", ids)
        self.assertIn("s2", ids)

    def test_qq_records_respect_platform_gate(self):
        ws111 = self.qq_store.path_for("group:111", create=False)
        self.assertEqual(self._ids(ws111, "group:222", platforms=("web",)), [])
        self.assertEqual(self._ids(ws111, "group:222"), ["group:111"])


if __name__ == "__main__":
    unittest.main()
