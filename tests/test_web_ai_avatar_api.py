"""Integration tests for the shared AI avatar endpoints and legacy migration.

Run with::

    python -m unittest tests.test_web_ai_avatar_api -v
"""

import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
GIF_BYTES = b"GIF89a" + b"\x00" * 32


class AiAvatarApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        base = Path(cls._tmp.name)

        from plugins.web_ui import storage, server as web_server
        from plugins.web_ui.session_manager import SessionManager
        from src import web_accounts

        cls._saved_storage = {
            "data": storage.DATA_DIR,
            "sessions": storage.SESSIONS_DIR,
            "index": storage.INDEX_PATH,
            "users": storage.USERS_DIR,
        }
        storage.DATA_DIR = base / "web_data"
        storage.SESSIONS_DIR = base / "web_data" / "sessions"
        storage.INDEX_PATH = storage.DATA_DIR / "index.json"
        storage.USERS_DIR = storage.DATA_DIR / "users"
        storage.ensure_user_dirs(None)

        cls._legacy_avatars = base / "legacy_avatars"
        cls._legacy_avatars.mkdir()
        (cls._legacy_avatars / "legacy-ai.png").write_bytes(PNG_1X1)
        cls._legacy_config = base / "config.json"
        cls._legacy_config.write_text(json.dumps({
            "auth": {"registration_code": "secret-code"},
            "avatar": {
                "ai": {"type": "image", "value": "legacy-ai.png"},
                "user": {"type": "image", "value": "legacy-user.png"},
            },
        }), encoding="utf-8")

        cls._saved_paths = (web_server.CONFIG_PATH, web_server.AVATARS_DIR)
        web_server.CONFIG_PATH = cls._legacy_config
        web_server.AVATARS_DIR = cls._legacy_avatars

        cls.store = web_accounts.AccountStore(base / "accounts")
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
        cls.web_server = web_server

    @classmethod
    def tearDownClass(cls):
        from plugins.web_ui import storage
        from src import web_accounts

        os.environ.pop("CHIYUKI_WEBUI_NO_SERVE", None)
        saved = cls._saved_storage
        storage.DATA_DIR = saved["data"]
        storage.SESSIONS_DIR = saved["sessions"]
        storage.INDEX_PATH = saved["index"]
        storage.USERS_DIR = saved["users"]
        cls.web_server.CONFIG_PATH, cls.web_server.AVATARS_DIR = cls._saved_paths
        web_accounts._default_store = None
        cls._tmp.cleanup()

    def setUp(self):
        from fastapi.testclient import TestClient

        self.client = TestClient(self.app)

    def _register(self):
        counter = getattr(AiAvatarApiTest, "_reg_counter", 0) + 1
        AiAvatarApiTest._reg_counter = counter
        name = f"aiowner{counter}"
        response = self.client.post("/api/auth/register",
                                    json={"username": name, "password": "password1"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["account"]

    def test_01_legacy_avatar_migrated_and_web_config_cleaned(self):
        self._register()
        status = self.client.get("/api/auth/status").json()
        self.assertTrue(status["ai_avatar"]["url"])
        image = self.client.get(status["ai_avatar"]["url"])
        self.assertEqual(image.status_code, 200, image.text)
        self.assertEqual(image.content, PNG_1X1)
        self.assertEqual(self.client.get("/api/ai-avatar/image").content, PNG_1X1)

        web_config = self.web_server._load_web_config()
        self.assertNotIn("auth", web_config)
        self.assertNotIn("avatar", web_config)

    def test_02_upload_replace_delete_and_no_remigrate(self):
        self._register()
        uploaded = self.client.post(
            "/api/ai-avatar", files={"file": ("ai.png", PNG_1X1, "image/png")})
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        info = uploaded.json()["ai_avatar"]
        self.assertTrue(info["url"])
        self.assertEqual(self.client.get(info["url"]).content, PNG_1X1)
        self.assertEqual(self.client.get("/api/auth/status").json()["ai_avatar"]["url"],
                         info["url"])

        replaced = self.client.post(
            "/api/ai-avatar", files={"file": ("ai.gif", GIF_BYTES, "image/gif")})
        self.assertEqual(replaced.status_code, 200, replaced.text)
        self.assertNotEqual(replaced.json()["ai_avatar"]["url"], info["url"])
        images = [p for p in self.store.avatars_dir.glob("ai_avatar.*")
                  if p.suffix != ".json"]
        self.assertEqual(len(images), 1)
        self.assertTrue(images[0].name.endswith(".gif"))

        removed = self.client.delete("/api/ai-avatar")
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertEqual(removed.json()["ai_avatar"]["url"], "")
        self.assertEqual(self.client.get("/api/ai-avatar/image").status_code, 404)
        self.assertEqual(self.client.get("/api/auth/status").json()["ai_avatar"]["url"], "")

        # A deleted avatar must never be re-imported from legacy config.
        self.web_server._migrate_legacy_ai_avatar(self.store.avatars_dir)
        self.assertEqual(self.client.get("/api/ai-avatar/image").status_code, 404)

    def test_03_validation_and_auth_required(self):
        self._register()
        bad = self.client.post(
            "/api/ai-avatar", files={"file": ("x.png", b"<html>nope</html>", "image/png")})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json()["code"], "avatar_bad_type")

        big = self.client.post(
            "/api/ai-avatar",
            files={"file": ("big.png", PNG_1X1 + b"\x00" * (2 * 1024 * 1024), "image/png")})
        self.assertEqual(big.status_code, 413)
        self.assertEqual(big.json()["code"], "avatar_too_large")

        from fastapi.testclient import TestClient
        anon = TestClient(self.app)
        self.assertEqual(anon.get("/api/ai-avatar/image").status_code, 401)
        self.assertEqual(anon.post(
            "/api/ai-avatar", files={"file": ("ai.png", PNG_1X1, "image/png")}).status_code, 401)
        self.assertEqual(anon.delete("/api/ai-avatar").status_code, 401)


if __name__ == "__main__":
    unittest.main()
