"""Tests for the WebUI's inline HTML artifact preview endpoint.

``GET /api/artifacts/html`` is what makes skills such as ``html-artifacts``
usable from the WebUI: the skill writes a self-contained ``.html`` file on the
server's disk, and the browser fetches it here to render it in a sandboxed
iframe.

Run with::

    python -m unittest tests.test_web_artifacts_api -v
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PROJECT_ROOT = Path(__file__).resolve().parents[1]

SAMPLE_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'>"
    "<title>Artifact</title></head><body><h1>你好，千雪</h1></body></html>"
)


class WebArtifactApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        base = Path(cls._tmp.name)
        cls.base = base

        from plugins.web_ui import storage
        from plugins.web_ui.session_manager import SessionManager
        from plugins.web_ui import server as web_server
        from src import web_accounts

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
        cls.sm = sm
        cls.app = web_server.create_server(
            sm, host="127.0.0.1", port=0, no_browser=True,
            auth_config={"enabled": True, "allow_registration": False},
            auth_enabled=True,
        )

        cls.admin = cls.store.create("artadmin", "password1", role="admin")
        cls.plain = cls.store.create("artuser", "password1", role="user")

        # One artifact inside the admin's reach, one for the plain user's own
        # workspace, and one that the plain user must not be able to read.
        cls.outside = base / "outside-artifact.html"
        cls.outside.write_text(SAMPLE_HTML, encoding="utf-8")

        cls.plain_root = Path(sm.default_root_for(cls.plain["uid"]))
        cls.plain_root.mkdir(parents=True, exist_ok=True)
        cls.own = cls.plain_root / "own-artifact.html"
        cls.own.write_text(SAMPLE_HTML, encoding="utf-8")

        cls.not_html = base / "notes.txt"
        cls.not_html.write_text("just text", encoding="utf-8")

        cls.too_big = base / "huge-artifact.html"
        cls.too_big.write_text("x" * (8 * 1024 * 1024 + 1), encoding="utf-8")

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

    # ---------------------------------------------------------------- helpers

    def client_as(self, username, password="password1"):
        from fastapi.testclient import TestClient

        client = TestClient(self.app)
        response = client.post("/api/auth/login",
                               json={"username": username, "password": password})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["success"])
        return client

    # ------------------------------------------------------------------ tests

    def test_01_reads_html_for_admin(self):
        client = self.client_as("artadmin")
        response = client.get("/api/artifacts/html",
                              params={"path": str(self.outside)})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["name"], "outside-artifact.html")
        self.assertIn("你好，千雪", body["content"])
        self.assertEqual(body["size"], len(SAMPLE_HTML.encode("utf-8")))

    def test_02_requires_login(self):
        from fastapi.testclient import TestClient

        anonymous = TestClient(self.app)
        response = anonymous.get("/api/artifacts/html",
                                 params={"path": str(self.outside)})
        self.assertEqual(response.status_code, 401)

    def test_03_rejects_non_html(self):
        client = self.client_as("artadmin")
        body = client.get("/api/artifacts/html",
                          params={"path": str(self.not_html)}).json()
        self.assertFalse(body["success"])
        self.assertEqual(body["code"], "not_html")

    def test_04_missing_file_and_missing_path(self):
        client = self.client_as("artadmin")
        missing = client.get("/api/artifacts/html",
                             params={"path": str(self.base / "nope.html")}).json()
        self.assertFalse(missing["success"])
        self.assertEqual(missing["code"], "not_found")

        empty = client.get("/api/artifacts/html", params={"path": ""}).json()
        self.assertFalse(empty["success"])
        self.assertEqual(empty["code"], "missing_path")

    def test_05_oversized_file_is_refused(self):
        client = self.client_as("artadmin")
        body = client.get("/api/artifacts/html",
                          params={"path": str(self.too_big)}).json()
        self.assertFalse(body["success"])
        self.assertEqual(body["code"], "too_large")

    def test_06_plain_user_confined_to_workspace(self):
        client = self.client_as("artuser")

        own = client.get("/api/artifacts/html", params={"path": str(self.own)})
        self.assertEqual(own.status_code, 200, own.text)
        self.assertTrue(own.json()["success"])

        blocked = client.get("/api/artifacts/html",
                             params={"path": str(self.outside)})
        self.assertEqual(blocked.status_code, 403, blocked.text)
        self.assertEqual(blocked.json()["code"], "forbidden")

    def test_07_path_traversal_stays_inside_workspace(self):
        client = self.client_as("artuser")
        sneaky = str(self.plain_root / ".." / ".." / "outside-artifact.html")
        blocked = client.get("/api/artifacts/html", params={"path": sneaky})
        self.assertEqual(blocked.status_code, 403, blocked.text)


if __name__ == "__main__":
    unittest.main()
