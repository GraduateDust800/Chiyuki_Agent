"""Strict validation and secret handling for the core config editor."""
from __future__ import annotations

import unittest

from src import core_config_schema as schema


def minimal() -> dict:
    return {
        "language": "zh-CN",
        "thinking_summarize": True,
        "main_model": {"api_key": "sk-main", "base_url": "https://api.example.com/v1",
                       "model": "chat", "params": {"temperature": 0.7}},
        "summary_model": {"api_key": "sk-sum", "base_url": "https://api.example.com/v1",
                          "model": "summary"},
        "vision_model": {"api_key": "sk-vis", "base_url": "https://api.example.com/v1",
                         "model": "vision", "supports_vision": True},
        "tools": {"progressive": {"enabled": True, "index_style": "groups",
                                  "defer": {"strategy": "auto", "threshold_pct": 10}}},
        "remote_plugins": {"enabled": True, "hosts": [
            {"id": "gpu", "host": "192.168.1.5", "port": 8710,
             "token": "secret", "enabled": True},
        ]},
        "command_permissions": {"public": ["help"], "admin": ["clear"]},
    }


class ValidateTest(unittest.TestCase):
    def test_minimal_config_is_valid(self):
        result = schema.validate(minimal())
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["warnings"], [])

    def test_bad_temperature_is_rejected(self):
        data = minimal()
        data["main_model"]["params"]["temperature"] = 9
        result = schema.validate(data)
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"][0]["path"], "main_model.params.temperature")
        self.assertNotIn("{0}", result["errors"][0]["message"])
        self.assertNotIn("{1}", result["errors"][0]["message"])

    def test_unknown_enum_is_rejected(self):
        data = minimal()
        data["tools"]["progressive"]["index_style"] = "magic"
        result = schema.validate(data)
        self.assertFalse(result["ok"])
        self.assertTrue(any(error["path"].endswith("index_style")
                            for error in result["errors"]))

    def test_list_items_are_validated_with_full_paths(self):
        data = minimal()
        data["remote_plugins"]["hosts"][0]["port"] = 0
        result = schema.validate(data)
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"][0]["path"], "remote_plugins.hosts[0].port")

    def test_unknown_top_level_key_is_only_a_warning(self):
        data = minimal()
        data["future_feature"] = {"x": 1}
        result = schema.validate(data)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn("future_feature", result["warnings"][0]["path"])


class DeepThinkingJsonTest(unittest.TestCase):
    """``deep_thinking.params`` is free-form JSON but not unchecked."""

    def run_with(self, block: dict) -> dict:
        data = minimal()
        data["deep_thinking"] = block
        return schema.validate(data)

    def test_valid_param_list_has_no_diagnostics(self):
        result = self.run_with({"enabled": True, "params": [
            {"thinking": {"type": "enabled"}, "budget_tokens": 2048},
            {"enable_thinking": True},
        ]})
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["warnings"], [])

    def test_root_must_be_an_array(self):
        result = self.run_with({"params": {"reasoning_effort": "high"}})
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"][0]["path"], "deep_thinking.params")

    def test_items_must_be_objects(self):
        result = self.run_with({"params": ["high"]})
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"][0]["path"], "deep_thinking.params[0]")

    def test_null_means_not_configured(self):
        result = self.run_with({"enabled": True, "params": None,
                                "disable_params": None})
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["warnings"], [])

    def test_near_miss_key_is_reported(self):
        result = self.run_with({"params": [{"enabled_thinking": True}]})
        self.assertTrue(result["ok"])
        warning = result["warnings"][0]
        self.assertEqual(warning["path"], "deep_thinking.params[0].enabled_thinking")
        self.assertIn("enable_thinking", warning["message"])

    def test_empty_array_and_empty_item_are_warnings(self):
        result = self.run_with({"params": [{}], "disable_params": []})
        self.assertTrue(result["ok"])
        paths = sorted(warning["path"] for warning in result["warnings"])
        self.assertEqual(paths, ["deep_thinking.disable_params",
                                 "deep_thinking.params[0]"])

    def test_enable_thinking_should_be_boolean(self):
        result = self.run_with({"params": [{"enable_thinking": "true"}]})
        self.assertTrue(result["ok"])
        self.assertTrue(any(warning["path"].endswith("enable_thinking")
                            for warning in result["warnings"]))

    def test_unknown_provider_key_is_not_flagged(self):
        result = self.run_with({"params": [{"top_k": 20}]})
        self.assertTrue(result["ok"])
        self.assertEqual(result["warnings"], [])

    def test_pure_anthropic_block_hints_at_budget_tokens(self):
        result = self.run_with({"params": [{"thinking": {"type": "enabled"}}]})
        self.assertTrue(result["ok"])
        self.assertIn("budget_tokens", result["warnings"][0]["message"])

    def test_mixed_thinking_block_is_not_flagged(self):
        result = self.run_with({"params": [
            {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}]})
        self.assertTrue(result["ok"])
        self.assertEqual(result["warnings"], [])


class LegacyDeepThinkingTest(unittest.TestCase):
    """Older editors wrote the deep-thinking keys at the top level."""

    def test_legacy_keys_are_folded_into_the_block(self):
        data = minimal()
        data["enabled"] = True
        data["params"] = [{"reasoning_effort": "high"}]
        migrated = schema.migrate_legacy(data)
        self.assertNotIn("params", migrated)
        self.assertNotIn("enabled", migrated)
        self.assertEqual(migrated["deep_thinking"]["enabled"], True)
        self.assertEqual(migrated["deep_thinking"]["params"],
                         [{"reasoning_effort": "high"}])

    def test_existing_block_wins(self):
        data = minimal()
        data["deep_thinking"] = {"enabled": False}
        data["enabled"] = True
        migrated = schema.migrate_legacy(data)
        self.assertIs(migrated["deep_thinking"]["enabled"], False)
        self.assertNotIn("enabled", migrated)

    def test_migrated_config_validates(self):
        data = minimal()
        data["enabled"] = True
        data["params"] = [{"reasoning_effort": "high"}]
        result = schema.validate(schema.migrate_legacy(data))
        self.assertTrue(result["ok"], result["errors"])

    def test_missing_required_section_is_rejected(self):
        data = minimal()
        del data["summary_model"]
        result = schema.validate(data)
        self.assertFalse(result["ok"])
        self.assertTrue(any(error["path"] == "summary_model" for error in result["errors"]))

    def test_legacy_bool_tools_is_accepted(self):
        data = minimal()
        data["tools"] = True
        result = schema.validate(data)
        self.assertTrue(result["ok"], result["errors"])


class SecretTest(unittest.TestCase):
    def test_sanitize_hides_nested_and_list_secrets(self):
        data = minimal()
        sanitized = schema.sanitize(data)
        self.assertEqual(sanitized["data"]["main_model"]["api_key"], "")
        self.assertEqual(sanitized["data"]["remote_plugins"]["hosts"][0]["token"], "")
        self.assertTrue(sanitized["has_secret"]["main_model.api_key"])
        self.assertTrue(sanitized["has_secret"]["remote_plugins.hosts[0].token"])

    def test_empty_secret_keeps_the_saved_value(self):
        data = minimal()
        sanitized = schema.sanitize(data)["data"]
        merged = schema.merge_secrets(sanitized, data)
        self.assertEqual(merged["main_model"]["api_key"], "sk-main")
        self.assertEqual(merged["remote_plugins"]["hosts"][0]["token"], "secret")

    def test_new_secret_replaces_the_old_one(self):
        data = minimal()
        sanitized = schema.sanitize(data)["data"]
        sanitized["main_model"]["api_key"] = "sk-new"
        merged = schema.merge_secrets(sanitized, data)
        self.assertEqual(merged["main_model"]["api_key"], "sk-new")

    def test_validation_after_merge_keeps_the_config_valid(self):
        data = minimal()
        sanitized = schema.sanitize(data)["data"]
        merged = schema.merge_secrets(sanitized, data)
        self.assertTrue(schema.validate(merged)["ok"])

    def test_host_tokens_follow_their_id_when_a_row_is_removed(self):
        data = minimal()
        data["remote_plugins"]["hosts"].append({
            "id": "cpu", "host": "192.168.1.6", "port": 8710,
            "token": "second", "enabled": True,
        })
        sanitized = schema.sanitize(data)["data"]
        # The editor removed the first host; ids (not indexes) keep tokens right.
        sanitized["remote_plugins"]["hosts"] = [sanitized["remote_plugins"]["hosts"][1]]
        merged = schema.merge_secrets(sanitized, data)
        self.assertEqual(len(merged["remote_plugins"]["hosts"]), 1)
        self.assertEqual(merged["remote_plugins"]["hosts"][0]["id"], "cpu")
        self.assertEqual(merged["remote_plugins"]["hosts"][0]["token"], "second")


if __name__ == "__main__":
    unittest.main()
