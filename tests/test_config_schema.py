"""Config auto-generation from bundled plugin schemas.

Run with::

    python -m unittest tests.test_config_schema -v
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import config_schema  # noqa: E402

SCHEMA_YAML = """\
title: 演示插件
description: |
  用于测试配置生成。
  第二行说明。
fields:
  enabled:
    type: boolean
    default: true
    description: 是否启用插件
  greeting:
    type: string
    default: hello world
    description: 问候语
  count:
    type: integer
    default: 3
  ratio:
    type: number
    default: 0.5
  note:
    type: string
    default: |
      第一行
      第二行
  hosts:
    type: array
    items: {type: string}
    default: [a.example, b.example]
  server:
    type: object
    description: 服务端设置
    fields:
      host:
        type: string
        default: 0.0.0.0
      port:
        type: integer
        default: 8094
      token:
        type: string
        default: ""
  quoted:
    type: string
    default: "true"
  bare_scalar: 42
"""


def _plugin(root: Path, name: str, schema: str,
            filename: str = "config.schema.yaml") -> Path:
    plugin_dir = root / "plugins" / name
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
    (plugin_dir / filename).write_text(schema, encoding="utf-8")
    return plugin_dir


class ConfigSchemaGenerationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.plugins = self.base / "plugins"
        self.config_root = self.base / "plugins" / "config"
        self.addCleanup(self._tmp.cleanup)

    def _ensure(self, **kwargs):
        return config_schema.ensure_plugin_configs(
            self.plugins, self.config_root, **kwargs)

    # ------------------------------------------------------------- generation

    def test_generates_commented_yaml_from_schema(self):
        _plugin(self.base, "demo", SCHEMA_YAML)
        reports = self._ensure()
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report["status"], "created")
        target = Path(report["target"])
        self.assertTrue(target.is_file())
        text = target.read_text(encoding="utf-8")

        self.assertIn("# demo — 演示插件", text)
        self.assertIn("# 是否启用插件", text)
        self.assertIn("# 服务端设置", text)
        self.assertIn("自动生成", text)

        import yaml

        data = yaml.safe_load(text)
        self.assertEqual(data["enabled"], True)
        self.assertEqual(data["greeting"], "hello world")
        self.assertEqual(data["count"], 3)
        self.assertEqual(data["ratio"], 0.5)
        self.assertEqual(data["note"], "第一行\n第二行\n")
        self.assertEqual(data["hosts"], ["a.example", "b.example"])
        self.assertEqual(data["server"], {"host": "0.0.0.0", "port": 8094,
                                          "token": ""})
        self.assertEqual(data["quoted"], "true")
        self.assertEqual(data["bare_scalar"], 42)

    def test_existing_file_is_never_overwritten(self):
        _plugin(self.base, "demo", SCHEMA_YAML)
        target = self.config_root / "demo" / "config.yaml"
        target.parent.mkdir(parents=True)
        target.write_text("enabled: false\n# user edit\n", encoding="utf-8")

        reports = self._ensure()
        self.assertEqual(reports[0]["status"], "exists")
        self.assertEqual(target.read_text(encoding="utf-8"),
                         "enabled: false\n# user edit\n")

    def test_dry_run_does_not_touch_disk(self):
        _plugin(self.base, "demo", SCHEMA_YAML)
        reports = self._ensure(dry_run=True)
        self.assertEqual(reports[0]["status"], "created")
        self.assertFalse((self.config_root / "demo" / "config.yaml").exists())

    def test_json_target_is_supported(self):
        schema = json.dumps({
            "title": "json plugin",
            "file": "config.json",
            "fields": {
                "enabled": {"type": "boolean", "default": True},
                "name": {"type": "string", "default": "x"},
            },
        })
        _plugin(self.base, "jsonplug", schema, filename="config.schema.json")
        reports = self._ensure()
        target = Path(reports[0]["target"])
        self.assertEqual(target.name, "config.json")
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")),
                         {"enabled": True, "name": "x"})

    def test_config_dir_alias_is_used(self):
        schema = "fields:\n  enabled: {type: boolean, default: true}\n"
        _plugin(self.base, "web_ui", schema)
        reports = self._ensure()
        target = Path(reports[0]["target"])
        self.assertEqual(target.parent.name, "web")

    def test_schema_can_declare_the_config_dir(self):
        schema = ("config_dir: custom_dir\n"
                  "fields:\n  enabled: {type: boolean, default: true}\n")
        _plugin(self.base, "demo", schema)
        reports = self._ensure()
        self.assertEqual(Path(reports[0]["target"]).parent.name, "custom_dir")

    # ----------------------------------------------------------------- errors

    def test_bad_schema_is_reported_and_others_still_generate(self):
        _plugin(self.base, "broken", "- just\n- a\n- list\n")
        _plugin(self.base, "good", SCHEMA_YAML)
        reports = {r["plugin"]: r for r in self._ensure()}
        self.assertEqual(reports["broken"]["status"], "error")
        self.assertTrue(reports["broken"]["error"])
        self.assertEqual(reports["good"]["status"], "created")

    def test_plugin_without_schema_is_skipped(self):
        plugin_dir = self.plugins / "plain"
        plugin_dir.mkdir(parents=True)
        (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
        reports = self._ensure()
        self.assertEqual([(r["plugin"], r["status"]) for r in reports],
                         [("plain", "no-schema")])

    def test_path_traversal_target_is_rejected(self):
        schema = ("file: ../../escape.yaml\n"
                  "fields:\n  enabled: {type: boolean, default: true}\n")
        _plugin(self.base, "demo", schema)
        reports = self._ensure()
        self.assertEqual(reports[0]["status"], "error")
        self.assertFalse((self.base / "escape.yaml").exists())

    # -------------------------------------------------------------- rendering

    def test_rendered_yaml_matches_schema_defaults(self):
        import yaml

        schema = config_schema.load_schema(
            _plugin(self.base, "demo", SCHEMA_YAML) / "config.schema.yaml")
        rendered = config_schema.render_config(schema, "demo")
        self.assertEqual(config_schema.schema_defaults(schema),
                         yaml.safe_load(rendered))

    def test_find_schema_prefers_config_schema(self):
        plugin_dir = _plugin(self.base, "demo", SCHEMA_YAML)
        (plugin_dir / "schema.yaml").write_text("fields: {}\n", encoding="utf-8")
        self.assertEqual(config_schema.find_schema(plugin_dir).name,
                         "config.schema.yaml")

    def test_freeform_object_default_is_kept(self):
        import yaml

        schema = config_schema.load_schema(
            _plugin(self.base, "free",
                    "fields:\n  extra:\n    type: object\n    default: {a: 1}\n")
            / "config.schema.yaml")
        self.assertEqual(yaml.safe_load(config_schema.render_config(schema)),
                         {"extra": {"a": 1}})

    def test_root_array_schema_generates_a_json_list(self):
        schema = json.dumps({
            "title": "list plugin",
            "file": "config.json",
            "root": "array",
            "default": [],
            "items": {"type": "object", "fields": {"name": {"type": "string"}}},
        })
        _plugin(self.base, "listplug", schema, filename="config.schema.json")
        reports = self._ensure()
        target = Path(reports[0]["target"])
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), [])

    def test_root_array_requires_a_list_default(self):
        schema = json.dumps({"root": "array", "default": {"not": "a list"}})
        _plugin(self.base, "badlist", schema, filename="config.schema.json")
        reports = self._ensure()
        self.assertEqual(reports[0]["status"], "error")


if __name__ == "__main__":
    unittest.main()
