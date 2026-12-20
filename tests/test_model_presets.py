"""Named model presets and the ``/model`` command.

Covers the contract the WebUI admin section and chat command share:

* the manager seeds itself from the three model roles in ``config.json``;
* follow mode uses the session's profile model when present, otherwise the
  global config.json model; explicit selections are persisted overlays that
  never rewrite it and can be hot-applied to a live client;
* profile main models become read-only presets and ``/model`` switches only
  the active conversation;
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.config import ModelConfig
from src.model_presets import ModelPresetManager, make_model_command
from src.models import MainModelClient


class ModelPresetTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.config_path = root / "config.json"
        self.store_path = root / "models.json"
        self.profiles_path = root / "profiles.json"
        self.config_path.write_text(json.dumps({
            "main_model": {
                "api_key": "key-main",
                "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-flash",
                "params": {"temperature": 1},
                "supports_vision": True,
                "timeout": [10, 600],
                "max_retries": 5,
                "system_prompt": "persona",
                "character_id": "chiyuki",
            },
            "summary_model": {
                "api_key": "key-summary",
                "base_url": "https://api.siliconflow.cn/v1",
                "model": "deepseek-ai/DeepSeek-V3",
                "params": {},
            },
            "vision_model": {
                "api_key": "key-vision",
                "base_url": "https://api.siliconflow.cn/v1",
                "model": "Qwen/Qwen3.8-27B",
                "supports_vision": True,
            },
        }, ensure_ascii=False), encoding="utf-8")
        self.manager = ModelPresetManager(
            str(self.store_path), str(self.config_path), str(self.profiles_path))
        self.client = MainModelClient(ModelConfig(
            api_key="key-main",
            base_url="https://api.deepseek.com/v1",
            model="deepseek-flash",
            system_prompt="persona",
            character_id="chiyuki",
        ))

    def tearDown(self):
        self._tmp.cleanup()

    def test_seeds_from_configured_roles(self):
        self.assertEqual([p.id for p in self.manager.list_presets()],
                         ["main", "summary", "vision"])
        self.assertEqual(self.manager.active_id, "follow_config")
        self.assertEqual(self.manager.active().id, "main")
        self.assertEqual(self.manager.get("main").provider, "DeepSeek")
        self.assertEqual(self.manager.public_payload()["model_presets"][0]["id"],
                         "follow_config")
        follow = self.manager.payload()["models"][0]
        self.assertEqual(follow["id"], "follow_config")
        self.assertEqual(follow["model"], "deepseek-flash")
        self.assertTrue(follow["read_only"])

    def test_follow_config_survives_restart(self):
        self.manager.activate("follow_config", self.client)
        fresh = ModelPresetManager(
            str(self.store_path), str(self.config_path), str(self.profiles_path))
        self.assertEqual(fresh.active_id, "follow_config")
        fresh.apply_active(self.client)
        self.assertEqual(self.client.model, "deepseek-flash")

    def test_activate_hot_applies_without_changing_config(self):
        original = self.config_path.read_text(encoding="utf-8")
        preset = self.manager.activate("vision", self.client)
        self.assertEqual(preset.id, "vision")
        self.assertEqual(self.client.model, "Qwen/Qwen3.8-27B")
        self.assertEqual(self.client.base_url, "https://api.siliconflow.cn/v1")
        self.assertEqual(self.client.api_key, "key-vision")
        self.assertTrue(self.client.supports_vision)
        # Persona belongs to the session, not the model preset.
        self.assertEqual(self.client.system_prompt, "persona")
        self.assertEqual(self.client.character_id, "chiyuki")

        self.assertEqual(self.config_path.read_text(encoding="utf-8"), original)
        restored = self.manager.activate("follow_config", self.client)
        self.assertEqual(restored.model, "deepseek-flash")
        self.assertEqual(self.manager.active_id, "follow_config")
        self.assertEqual(self.client.model, "deepseek-flash")

    def test_config_is_follow_target_and_explicit_overlay_survives_restart(self):
        self.manager.activate("vision", self.client)
        fresh = ModelPresetManager(
            str(self.store_path), str(self.config_path), str(self.profiles_path))
        fresh.apply_active(self.client)
        self.assertEqual(fresh.active_id, "vision")
        self.assertEqual(self.client.model, "Qwen/Qwen3.8-27B")

        # Editing config.json directly (or via the old "模型设置" panel) wins
        # on the next reload and is represented in the switcher.
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        raw["main_model"].update({
            "api_key": "key-other",
            "base_url": "http://127.0.0.1:8000/v1",
            "model": "manual-model",
        })
        self.config_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        fresh.reload()
        self.assertEqual(fresh.active_id, "vision")
        fresh.activate("follow_config", self.client)
        self.assertEqual(self.client.model, "manual-model")
        self.assertEqual(self.client.base_url, "http://127.0.0.1:8000/v1")

    def test_profile_models_are_merged_and_read_only(self):
        self.profiles_path.write_text(json.dumps({"profiles": [{
            "id": "Work", "name": "工作",
            "main_model": {"model": "profile-model", "params": {"temperature": 0.2}},
        }]}, ensure_ascii=False), encoding="utf-8")
        self.manager.reload()
        preset = self.manager.get("profile-work")
        self.assertIsNotNone(preset)
        self.assertEqual(preset.model, "profile-model")
        self.assertEqual(preset.api_key, "key-main")
        self.assertEqual(preset.base_url, "https://api.deepseek.com/v1")
        self.assertEqual(preset.params, {"temperature": 0.2})
        self.assertEqual(preset.source, "profile")
        self.assertTrue(preset.read_only)
        ids = [p["id"] for p in self.manager.public_payload()["model_presets"]]
        self.assertIn("profile-work", ids)
        with self.assertRaises(ValueError):
            self.manager.delete(preset.id)
        with self.assertRaises(ValueError):
            self.manager.upsert({"id": preset.id, "model": "changed"})

    def test_public_payload_never_exposes_keys_and_notifies(self):
        seen = []
        unsubscribe = self.manager.subscribe(seen.append)
        try:
            self.manager.activate("vision", self.client)
        finally:
            unsubscribe()
        self.assertTrue(seen)
        self.assertEqual(seen[-1]["active_model_id"], "vision")
        self.assertNotIn("api_key", seen[-1]["model_presets"][0])
        self.assertNotIn("key-vision", repr(seen[-1]))

    def test_command_lists_and_switches(self):
        handler = make_model_command(self.manager)
        listing = handler(["list"])
        self.assertIn("follow_config", listing)
        self.assertIn("main", listing)
        self.assertIn("vision", listing)

        result = handler(["deepseek-flash"])
        self.assertIn("deepseek-flash", result)
        self.assertEqual(self.manager.active_id, "main")

    def test_command_bare_help_get_current_and_aliases(self):
        handler = make_model_command(self.manager)
        # Bare ``/model`` shows the multilingual subcommand overview.
        help_text = handler([])
        self.assertIn("list", help_text)
        self.assertIn("get_current", help_text)

        # ``get_current`` and its aliases report the effective model.
        self.assertEqual(handler(["get_current"]), handler(["now"]))
        self.assertIn("deepseek-flash", handler(["cur"]))

        # ``ls`` behaves like ``list``.
        self.assertIn("vision", handler(["ls"]))

        # An unknown token still resolves to a model switch.
        self.assertIn("Qwen/Qwen3.8-27B", handler(["vision"]))

    def test_command_switch_is_per_session(self):
        from types import SimpleNamespace
        from src.model_presets import FOLLOW_CONFIG_ID

        session = SimpleNamespace(model_preset_id=FOLLOW_CONFIG_ID,
                                  main_client=self.client)

        def select(pid):
            preset = self.manager.get(pid)
            session.model_preset_id = pid
            return preset

        session.set_model_preset = select
        session._effective_main_client = lambda: self.client
        original = self.config_path.read_text(encoding="utf-8")
        with patch("src.session_context.get_active_session", return_value=session):
            result = make_model_command(self.manager)(["vision"])
            self.assertIn("当前会话", result)
            self.assertEqual(session.model_preset_id, "vision")
            self.assertEqual(self.manager.active_id, FOLLOW_CONFIG_ID)
            result = make_model_command(self.manager)(["跟随配置"])
            self.assertIn("跟随配置", result)
            self.assertEqual(session.model_preset_id, FOLLOW_CONFIG_ID)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), original)

    def test_chat_session_follows_profile_then_explicit_override(self):
        from types import SimpleNamespace
        from src.chat import ChatSession

        profile = SimpleNamespace(
            main_model={"model": "profile-live", "params": {"temperature": 0.4}},
            persona=None,
            signature=lambda: ("profile",),
        )
        profiles = SimpleNamespace(resolve=lambda umo: profile)
        with patch("src.model_presets.get_model_manager", return_value=self.manager):
            session = ChatSession(self.client, None, None, profile_manager=profiles)
            self.assertEqual(session.model_preset_id, "follow_config")
            self.assertEqual(session._effective_main_client().model, "profile-live")
            session.set_model_preset("vision")
            explicit = session._effective_main_client()
            self.assertEqual(explicit.model, "Qwen/Qwen3.8-27B")
            self.assertEqual(explicit.params, {})
            session.set_model_preset("follow_config")
            self.assertEqual(session._effective_main_client().model, "profile-live")
            self.assertEqual(session._effective_main_client().params, {"temperature": 0.4})
            self.assertEqual(self.client.model, "deepseek-flash")

    def test_follow_config_falls_back_to_global_when_profile_has_no_model(self):
        from types import SimpleNamespace
        from src.chat import ChatSession
        from src.profiles import Profile

        profile = Profile(id="work", name="工作", main_model=None)
        profiles = SimpleNamespace(resolve=lambda umo: profile)
        with patch("src.model_presets.get_model_manager", return_value=self.manager):
            session = ChatSession(self.client, None, None, profile_manager=profiles)
            self.assertEqual(session._effective_main_client().model, "deepseek-flash")
            status = session.effective_model()
            self.assertEqual(status["source"], "config")
            self.assertEqual(status["profile_id"], "work")
            self.assertNotIn("api_key", status)

            # A partial profile override still inherits the global model name.
            profile.main_model = {"params": {"temperature": 0.3}}
            self.assertEqual(session._effective_main_client().model, "deepseek-flash")
            self.assertEqual(session._effective_main_client().params, {"temperature": 0.3})
            self.assertEqual(session.effective_model()["source"], "profile")

            profile.main_model = {"model": "profile-only"}
            self.assertEqual(session._effective_main_client().model, "profile-only")
            status = session.effective_model()
            self.assertEqual(status["source"], "profile")
            self.assertEqual(status["model"], "profile-only")
            self.assertEqual(status["profile_name"], "工作")
            self.assertEqual(status["selection_id"], "follow_config")

    def test_crud(self):
        preset = self.manager.upsert({
            "id": "local",
            "name": "Local",
            "provider": "LAN",
            "model": "local-model",
            "base_url": "http://127.0.0.1:8000/v1",
            "api_key": "k",
            "params": {"temperature": 0.2},
        })
        self.assertEqual(preset.id, "local")
        self.assertIs(self.manager.find("local-model"), preset)
        self.assertTrue(self.manager.delete("local"))
        self.assertIsNone(self.manager.get("local"))


if __name__ == "__main__":
    unittest.main()
