"""Integration smoke test for the WebUI account endpoints.

Builds the real ASGI app (``create_server`` in test mode, no uvicorn) against a
throwaway data directory, then walks the auth flows with ``TestClient``.

Run with::

    python -m unittest tests.test_web_auth_api -v
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data" / "plugin_data" / "Web"


class WebAuthApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        base = Path(cls._tmp.name)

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
        cls.app = web_server.create_server(
            sm, host="127.0.0.1", port=0, no_browser=True,
            auth_config={"enabled": True, "allow_registration": True},
            auth_enabled=True,
        )
        cls.sm = sm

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

    def setUp(self):
        from fastapi.testclient import TestClient

        self.client = TestClient(self.app)
        self._counter = getattr(self, "_counter", 0) + 1
        WebAuthApiTest._counter = self._counter

    # ---------------------------------------------------------------- helpers

    def _register(self, name, password, client=None):
        client = client or self.client
        return client.post("/api/auth/register",
                           json={"username": name, "password": password})

    def _login(self, name, password, client=None):
        client = client or self.client
        return client.post("/api/auth/login",
                           json={"username": name, "password": password})

    # ------------------------------------------------------------------ tests

    def test_01_first_account_gets_admin_and_cookie(self):
        response = self._register(f"admin{self._counter}", "password1")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["account"]["role"], "admin")
        self.assertIn("chiyuki_auth", response.cookies)
        # The cookie must not leak the password hash.
        self.assertNotIn("password", body["account"])

    def test_02_unauth_api_rejected(self):
        self.assertEqual(self.client.get("/api/sessions").status_code, 401)
        status = self.client.get("/api/auth/status").json()
        self.assertTrue(status["enabled"])
        self.assertFalse(status["authenticated"])

    def test_03_login_and_session_access(self):
        name = f"user{self._counter}"
        self._register(name, "password1")
        self.client.post("/api/auth/logout")
        self.assertEqual(self.client.get("/api/sessions").status_code, 401)

        response = self._login(name, "password1")
        self.assertTrue(response.json()["success"])
        self.assertEqual(self.client.get("/api/sessions").status_code, 200)

    def test_04_wrong_password(self):
        name = f"pw{self._counter}"
        self._register(name, "password1")
        self.client.post("/api/auth/logout")
        body = self._login(name, "nope-nope").json()
        self.assertFalse(body["success"])
        self.assertEqual(body["code"], "invalid_credentials")

    def test_05_non_admin_cannot_reach_admin_api(self):
        name = f"plain{self._counter}"
        self._register(name, "password1")   # not the first account -> user role
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 403)
        self.assertEqual(self.client.get("/api/auth/accounts").status_code, 403)

    def test_06_sessions_are_isolated(self):
        from fastapi.testclient import TestClient

        admin_client = TestClient(self.app)
        user_client = TestClient(self.app)
        admin_name = f"owner{self._counter}a"
        user_name = f"owner{self._counter}b"
        self._register(admin_name, "password1", admin_client)
        self._register(user_name, "password1", user_client)

        created = admin_client.post("/api/sessions", json={"name": "admin-chat"})
        self.assertEqual(created.status_code, 200, created.text)
        sid = created.json()["session_id"]

        mine = [s["id"] for s in admin_client.get("/api/sessions").json()["sessions"]]
        theirs = [s["id"] for s in user_client.get("/api/sessions").json()["sessions"]]
        self.assertIn(sid, mine)
        self.assertNotIn(sid, theirs)
        # Direct access by id is refused for the other account.
        self.assertEqual(
            user_client.get(f"/api/sessions/{sid}/history").status_code, 404)
        self.assertEqual(
            user_client.delete(f"/api/sessions/{sid}").status_code, 404)

    def test_07_admin_can_list_and_create_accounts(self):
        from fastapi.testclient import TestClient

        admin_client = TestClient(self.app)
        self._register(f"boss{self._counter}", "password1", admin_client)
        # First account in a fresh app would be admin; later ones are users, so
        # promote it directly through the store.
        accounts = self.store.list_accounts()
        boss = next(a for a in accounts if a["username"].startswith("boss"))
        self.store.update(boss["uid"], role="admin")

        listed = admin_client.get("/api/auth/accounts")
        self.assertEqual(listed.status_code, 200)
        created = admin_client.post("/api/auth/accounts", json={
            "username": f"made{self._counter}", "password": "password2"})
        self.assertEqual(created.status_code, 200, created.text)
        self.assertTrue(created.json()["success"])

    def test_08_login_throttle_returns_429(self):
        name = f"brute{self._counter}"
        self._register(name, "password1")
        self.client.post("/api/auth/logout")
        statuses = [self._login(name, "wrong-pass").status_code for _ in range(5)]
        self.assertNotIn(429, statuses)          # first five are plain failures
        blocked = self._login(name, "password1")
        self.assertEqual(blocked.status_code, 429, blocked.text)
        self.assertEqual(blocked.json()["code"], "too_many_attempts")

    def test_09_resolve_enabled_switch(self):
        from plugins.web_ui import auth as web_auth

        self.assertTrue(web_auth.resolve_enabled(False, {"enabled": True}))
        self.assertFalse(web_auth.resolve_enabled(True, {"enabled": True}))
        self.assertFalse(web_auth.resolve_enabled(False, {"enabled": False}))
        self.assertTrue(web_auth.resolve_enabled(False, {}))


if __name__ == "__main__":
    unittest.main()
