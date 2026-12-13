"""Integration tests for the self-service profile endpoints (avatar + name).

Builds the real ASGI app like ``tests.test_web_auth_api`` and drives it with
``TestClient``: ``PATCH /api/auth/me``, the avatar upload/delete pair and the
authenticated ``GET /api/avatars/<uid>`` route.

Run with::

    python -m unittest tests.test_web_profile_api -v
"""

import base64
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Smallest valid 1x1 transparent PNG, used as the uploaded avatar.
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
MAX_AVATAR_BYTES = 2 * 1024 * 1024


class ProfileApiTest(unittest.TestCase):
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
        cls._tmp.cleanup()

    def setUp(self):
        from fastapi.testclient import TestClient

        self.client = TestClient(self.app)
        self._counter = getattr(self, "_counter", 0) + 1
        ProfileApiTest._counter = self._counter

    # ---------------------------------------------------------------- helpers

    def _register(self, client=None, name=None):
        client = client or self.client
        name = name or f"prof{self._counter}"
        response = client.post("/api/auth/register",
                               json={"username": name, "password": "password1"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["account"]

    def _upload(self, data=PNG_1X1, filename="me.png",
                mime="image/png", client=None):
        client = client or self.client
        return client.post("/api/auth/me/avatar",
                           files={"file": (filename, data, mime)})

    # ------------------------------------------------------------------ tests

    def test_01_update_display_name(self):
        account = self._register()
        response = self.client.patch("/api/auth/me",
                                     json={"display_name": "新的昵称"})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["account"]["display_name"], "新的昵称")
        # The fresh account object is what the SPA reloads after saving.
        status = self.client.get("/api/auth/status").json()
        self.assertEqual(status["account"]["display_name"], "新的昵称")
        # An empty value falls back to the username instead of blanking it.
        cleared = self.client.patch("/api/auth/me", json={"display_name": ""})
        self.assertEqual(cleared.json()["account"]["display_name"],
                         account["username"])

    def test_02_avatar_upload_serve_replace_delete(self):
        account = self._register()
        uid = account["uid"]
        self.assertEqual(account["avatar"], "")

        uploaded = self._upload()
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        avatar = uploaded.json()["account"]["avatar"]
        self.assertEqual(avatar, f"{uid}.png")
        self.assertTrue(uploaded.json()["account"]["avatar_updated_at"])

        served = self.client.get(f"/api/avatars/{uid}")
        self.assertEqual(served.status_code, 200, served.text)
        self.assertTrue(served.headers["content-type"].startswith("image/png"))
        self.assertEqual(served.content, PNG_1X1)
        self.assertIn("max-age", served.headers.get("cache-control", ""))

        # Replacing with another format must not leave the old file behind.
        gif = b"GIF89a" + b"\x00" * 32
        replaced = self._upload(data=gif, filename="me.gif", mime="image/gif")
        self.assertEqual(replaced.status_code, 200, replaced.text)
        self.assertEqual(replaced.json()["account"]["avatar"], f"{uid}.gif")
        self.assertEqual(len(list(self.store.avatars_dir.glob(f"{uid}.*"))), 1)

        removed = self.client.delete("/api/auth/me/avatar")
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual(removed.json()["account"]["avatar"], "")
        self.assertEqual(self.client.get(f"/api/avatars/{uid}").status_code, 404)

    def test_03_avatar_rejects_bad_input(self):
        self._register()

        not_an_image = self._upload(data=b"<html>nope</html>",
                                    filename="x.png", mime="image/png")
        self.assertEqual(not_an_image.status_code, 400, not_an_image.text)
        self.assertEqual(not_an_image.json()["code"], "avatar_bad_type")

        oversized = self._upload(data=PNG_1X1 + b"\x00" * MAX_AVATAR_BYTES,
                                 filename="big.png")
        self.assertEqual(oversized.status_code, 413, oversized.text)
        self.assertEqual(oversized.json()["code"], "avatar_too_large")

        empty = self._upload(data=b"", filename="empty.png")
        self.assertEqual(empty.status_code, 400, empty.text)
        self.assertEqual(empty.json()["code"], "empty_file")

    def test_04_avatar_requires_login(self):
        from fastapi.testclient import TestClient

        anon = TestClient(self.app)
        self.assertEqual(anon.get("/api/avatars/whatever").status_code, 401)
        self.assertEqual(self._upload(client=anon).status_code, 401)
        self.assertEqual(anon.patch("/api/auth/me",
                                    json={"display_name": "x"}).status_code, 401)

    def test_05_store_cleans_avatar_on_delete(self):
        account = self.store.create(f"del{self._counter}", "password1",
                                    role="user")
        updated = self.store.set_avatar(account["uid"], PNG_1X1, ".png")
        self.assertIsNotNone(updated)
        self.assertEqual(updated["avatar"], f"{account['uid']}.png")
        on_disk = self.store.avatar_path(account["uid"])
        self.assertIsNotNone(on_disk)
        self.assertTrue(on_disk.exists())

        self.assertTrue(self.store.delete(account["uid"]))
        self.assertFalse(on_disk.exists())
        self.assertIsNone(self.store.avatar_path(account["uid"]))

    def test_06_avatar_path_cannot_escape_directory(self):
        account = self._register()
        # Simulate a tampered accounts.json entry.
        records = self.store._read()
        for record in records:
            if record["uid"] == account["uid"]:
                record["avatar"] = "../auth_secret"
        self.store._write(records)
        self.assertIsNone(self.store.avatar_path(account["uid"]))


if __name__ == "__main__":
    unittest.main()
