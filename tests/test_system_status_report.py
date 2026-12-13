"""``/status`` report: adapters, runtime, system, usage and truncation.

The report is assembled from live process state, so these tests use a fake
plugin context with a stub adapter instead of starting OneBot / WebUI. They
pin the safety properties that matter operationally:

* a missing adapter / manager / remote host degrades to one line, never a
  traceback;
* the OneBot probe is read through ``status(probe=True)`` with a fallback for
  an older adapter without that keyword;
* Markdown and plain rendering both contain the requested sections;
* secrets (``api_key``) never appear;
* ``enabled: false`` removes the command again.
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from plugins.system_status import SystemStatusPlugin
from plugins.system_status.config import (DEFAULT_CONFIG, ALL_SECTIONS,
                                          load_config, normalize_sections)
from plugins.qq_adapter.adapter import (summarize_onebot_status,
                                       summarize_onebot_version)
from plugins.system_status.report import collect, collect_adapters, render
from src.commands import CommandRegistry
from src.hooks import HookManager
from src.plugin import PluginContext
from src.tools import ToolRegistry

SECRET = "sk-do-not-leak"


class _PluginManager:
    def __init__(self, plugins):
        self._plugins = plugins

    @property
    def plugins(self):
        # Mirrors the real PluginManager API (a property, not a method).
        return list(self._plugins)

    def list_plugin_states(self):
        return [{"name": p.name, "enabled": True} for p in self._plugins]


class _QQPlugin:
    name = "qq_adapter"

    def __init__(self, status=None):
        self.adapter = SimpleNamespace(status=status or self._status)
        self._calls = []

    def _status(self, probe=False, refresh=True):
        self._calls.append((probe, refresh))
        return {
            "connected": True, "started": True, "mode": "forward",
            "implementation": "llonebot", "implementation_label": "LLOneBot",
            "self_ids": ["123456"],
            "onebot": {
                "online": True, "good": True,
                "app_name": "LLOneBot", "app_version": "5.0",
                "stat": {"message_received": 12, "message_sent": 3},
            },
            "onebot_checked": 1763550000, "onebot_probing": False,
            "onebot_error": None,
        }


def make_ctx(plugins=None, args=None):
    return PluginContext(
        command_registry=CommandRegistry(),
        tool_registry=ToolRegistry(),
        hook_manager=HookManager(),
        app_config=SimpleNamespace(
            main_model=SimpleNamespace(model="deepseek-chat", api_key=SECRET),
            summary_model=SimpleNamespace(model="deepseek-flash"),
            vision_model=None,
        ),
        cli_args=args or SimpleNamespace(
            qq=True, web=False, qq_only=False, no_qq_panel=False,
            qq_panel_host="127.0.0.1", qq_panel_port=6701,
            host="0.0.0.0", port=8080,
        ),
        plugin_manager=_PluginManager(plugins or []),
    )


class AdapterCollectTest(unittest.TestCase):
    def test_qq_uses_the_live_onebot_probe(self):
        qq = _QQPlugin()
        items = collect_adapters(make_ctx([qq]), dict(DEFAULT_CONFIG))
        entry = next(item for item in items if item["name"] == "QQ")
        self.assertEqual(entry["state"], "online")
        joined = "\n".join(entry["lines"])
        self.assertIn("LLOneBot 5.0", joined)
        self.assertIn("收 12 / 发 3", joined)
        self.assertIn("127.0.0.1:6701", joined)
        self.assertEqual(qq._calls, [(True, True)])

    def test_probe_onebot_false_only_reads_the_cache(self):
        qq = _QQPlugin()
        cfg = dict(DEFAULT_CONFIG)
        cfg["probe_onebot"] = False
        collect_adapters(make_ctx([qq]), cfg)
        self.assertEqual(qq._calls, [(False, False)])

    def test_old_adapter_without_probe_kwarg_still_works(self):
        class Legacy:
            name = "qq_adapter"

            def __init__(self):
                self.adapter = SimpleNamespace(
                    status=lambda: {"connected": True, "started": True})

        items = collect_adapters(make_ctx([Legacy()]), dict(DEFAULT_CONFIG))
        entry = next(item for item in items if item["name"] == "QQ")
        self.assertEqual(entry["state"], "online")

    def test_missing_everything_does_not_raise(self):
        items = collect_adapters(make_ctx([]), dict(DEFAULT_CONFIG))
        names = [item["name"] for item in items]
        self.assertIn("QQ", names)
        self.assertIn("WebUI", names)
        self.assertIn("CLI", names)

    def test_hook_adapters_are_merged(self):
        ctx = make_ctx([])
        ctx.hook_manager.on(
            "system:status:adapters",
            lambda **_: [{"name": "Matrix", "state": "online", "detail": "已连接"}],
            owner=SimpleNamespace(name="matrix_adapter"))
        items = collect_adapters(ctx, dict(DEFAULT_CONFIG))
        entry = next(item for item in items if item["name"] == "Matrix")
        self.assertEqual(entry["state"], "online")
        self.assertIn("已连接", entry["lines"])


class OneBotNormaliseTest(unittest.TestCase):
    def test_status_normalised(self):
        data = summarize_onebot_status({"data": {
            "online": True, "good": False,
            "stat": {"message_received": "4", "message_sent": 2,
                     "last_message_time": 1763550000},
        }})
        self.assertTrue(data["online"])
        self.assertFalse(data["good"])
        self.assertEqual(data["stat"]["message_received"], 4)

    def test_missing_fields_stay_none(self):
        data = summarize_onebot_status({"status": "ok"})
        self.assertIsNone(data["online"])
        self.assertIsNone(data["good"])

    def test_version_normalised(self):
        data = summarize_onebot_version({"data": {
            "app_name": "NapCat", "app_version": "4.8.0",
            "protocol_version": "v11"}})
        self.assertEqual(data, {"app_name": "NapCat", "app_version": "4.8.0",
                                "protocol_version": "v11"})


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx([_QQPlugin()])
        self.snapshot = collect(self.ctx, dict(DEFAULT_CONFIG), list(ALL_SECTIONS))

    def test_markdown_has_sections_and_no_secret(self):
        text = render(self.snapshot, dict(DEFAULT_CONFIG), "markdown")
        self.assertIn("## 📊 系统状态", text)
        for title in ("消息适配器", "运行时", "系统", "用量", "远程插件宿主"):
            self.assertIn(f"### {title}", text)
        self.assertNotIn(SECRET, text)

    def test_plain_uses_bracketed_headings(self):
        text = render(self.snapshot, dict(DEFAULT_CONFIG), "plain")
        self.assertIn("【消息适配器】", text)
        self.assertNotIn("### ", text)
        self.assertNotIn("**", text)

    def test_section_selection(self):
        snapshot = collect(self.ctx, dict(DEFAULT_CONFIG), ["usage"])
        self.assertIn("usage", snapshot)
        self.assertNotIn("adapters", snapshot)

    def test_truncation(self):
        cfg = dict(DEFAULT_CONFIG)
        cfg["max_chars"] = 240
        text = render(self.snapshot, cfg, "markdown")
        self.assertLessEqual(len(text), 240)
        self.assertIn("已截断", text)


class ConfigAndCommandTest(unittest.TestCase):
    def test_section_aliases(self):
        self.assertEqual(normalize_sections(["adapter", "系统", "all"]),
                         ["adapters", "system"])
        self.assertEqual(normalize_sections([]), list(ALL_SECTIONS))

    def test_command_registered_and_runs(self):
        ctx = make_ctx([_QQPlugin()])
        plugin = SystemStatusPlugin()
        plugin.on_load(ctx)
        names = [cmd.name for cmd in ctx.command_registry.unique_commands()]
        self.assertIn("status", names)
        output = ctx.command_registry.execute("status", ["adapters"])
        self.assertIn("消息适配器", output)
        self.assertNotIn(SECRET, output)
        # Unknown subcommand points at the usage card instead of crashing.
        unknown = ctx.command_registry.execute("status", ["nope"])
        self.assertIn("未知子命令", unknown)

    def test_disabled_config_unregisters(self):
        ctx = make_ctx([_QQPlugin()])
        plugin = SystemStatusPlugin()
        with mock.patch("plugins.system_status.load_config",
                        return_value={**DEFAULT_CONFIG, "enabled": True}):
            plugin.on_load(ctx)
        self.assertIsNotNone(ctx.command_registry.get("status"))
        with mock.patch("plugins.system_status.load_config",
                        return_value={**DEFAULT_CONFIG, "enabled": False}):
            plugin.on_config_reload(ctx)
        self.assertIsNone(ctx.command_registry.get("status"))


class ConfigLoadTest(unittest.TestCase):
    def test_defaults_and_normalisation(self):
        cfg = load_config()
        self.assertIn("adapters", cfg["sections"])
        self.assertGreaterEqual(cfg["max_chars"], 200)


if __name__ == "__main__":
    unittest.main()
