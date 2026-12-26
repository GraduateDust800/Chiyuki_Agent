"""The QQ planner gets a read-only tool catalogue, never tool definitions.

The planner must keep returning one JSON verdict: handing it OpenAI tool
schemas would start a tool-use loop and break ``_extract_json``. These tests
pin the compromise:

* the catalogue lists only tools from plugins enabled in the current config,
  after the chat's profile / execution mode / remote-availability filters;
* it is compressed (one line per tool, bounded description and total length);
* it reaches the planner through the *system prompt*, and
  ``SummaryModelClient.summarize`` is still called without ``tools=``.

Run with::

    python -m unittest tests.test_qq_planner_tool_catalog -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.modes import Mode  # noqa: E402
from src.profiles import Profile  # noqa: E402
from src.tools import ToolDef, ToolRegistry  # noqa: E402

from plugins.qq_adapter.decider import ReplyDecider  # noqa: E402
from plugins.qq_adapter.tool_catalog import (  # noqa: E402
    DEFAULT_TOOL_CATALOG,
    ToolCatalog,
    build_tool_catalog,
    collect_tools,
    format_tool_catalog,
    normalize_catalog_config,
)


class FakePlugin:
    def __init__(self, name: str, available: bool = True):
        self.name = name
        self.available = available


def make_tool(name: str, description: str = "说明", params=None) -> ToolDef:
    return ToolDef(
        name=name,
        description=description,
        parameters={"type": "object", "properties": params or {}},
        handler=lambda **_: "ok",
    )


def make_registry() -> tuple[ToolRegistry, FakePlugin, FakePlugin, FakePlugin]:
    registry = ToolRegistry(record_usage=False)
    alpha, beta = FakePlugin("alpha"), FakePlugin("beta")
    offline = FakePlugin("offline", available=False)
    registry.register(make_tool("alpha_search", "搜索资料", {"query": {}}), owner=alpha)
    registry.register(make_tool("alpha_image", "生成图片", {}), owner=alpha)
    registry.register(make_tool("beta_memory", "读写记忆", {"content": {}}), owner=beta)
    registry.register(make_tool("offline_thing", "离线插件工具"), owner=offline)
    # Core tool (owner=None) must be excluded by source="plugins".
    registry.register(make_tool("core_tool", "核心工具"))
    return registry, alpha, beta, offline


class FormatCatalogTest(unittest.TestCase):
    def test_lines_parameters_and_sorted(self):
        registry, *_ = make_registry()
        tools = collect_tools(
            registry, cfg={"enabled": True, "source": "all", "only_enabled_plugins": False},
        )
        text = format_tool_catalog(tools, {"enabled": True, "source": "all"})
        self.assertIn("【主模型可用工具（只读清单）】", text)
        self.assertIn("不能调用", text)
        names = [line for line in text.splitlines() if line.startswith("- ")]
        self.assertEqual(names[0], "- alpha_image: 生成图片")
        self.assertIn("- alpha_search(query): 搜索资料", names)
        self.assertLess(text.index("alpha_image"), text.index("beta_memory"))

    def test_description_truncated(self):
        registry = ToolRegistry(record_usage=False)
        registry.register(make_tool("long_tool", "很长的说明" * 50), owner=FakePlugin("p"))
        tools = collect_tools(registry, cfg={"enabled": True})
        text = format_tool_catalog(
            tools, {"enabled": True, "max_description_chars": 20})
        line = [l for l in text.splitlines() if l.startswith("- ")][0]
        self.assertTrue(line.endswith("…"))
        self.assertLessEqual(len(line), len("- long_tool: ") + 20)

    def test_max_tools_lists_remaining_names(self):
        registry = ToolRegistry(record_usage=False)
        owner = FakePlugin("p")
        for i in range(5):
            registry.register(make_tool(f"tool_{i}", "d"), owner=owner)
        tools = collect_tools(registry, cfg={"enabled": True})
        text = format_tool_catalog(tools, {"enabled": True, "max_tools": 2})
        self.assertIn("- tool_0: d", text)
        self.assertIn("- tool_1: d", text)
        self.assertNotIn("- tool_2: d", text)
        self.assertIn("其余可用工具：tool_2、tool_3、tool_4", text)

    def test_max_chars_budget(self):
        registry = ToolRegistry(record_usage=False)
        owner = FakePlugin("p")
        for i in range(40):
            registry.register(make_tool(f"tool_{i}", "d"), owner=owner)
        tools = collect_tools(registry, cfg={"enabled": True})
        text = format_tool_catalog(
            tools, {"enabled": True, "max_chars": 600, "max_tools": 0})
        self.assertLessEqual(len(text), 600)

    def test_priority_patterns_come_first(self):
        registry = ToolRegistry(record_usage=False)
        owner = FakePlugin("p")
        for name in ("aaa_tool", "web_search", "zzz_tool"):
            registry.register(make_tool(name, "d"), owner=owner)
        tools = collect_tools(registry, cfg={"enabled": True})
        text = format_tool_catalog(
            tools, {"enabled": True, "priority": ["web_*"], "max_tools": 1})
        self.assertIn("- web_search: d", text)
        self.assertNotIn("- aaa_tool: d", text)
        self.assertIn("其余可用工具：aaa_tool、zzz_tool", text)

    def test_exclude_glob(self):
        registry, *_ = make_registry()
        tools = collect_tools(
            registry,
            cfg={"enabled": True, "only_enabled_plugins": False, "exclude": ["alpha_*"]},
        )
        names = {tool.name for tool in tools}
        self.assertNotIn("alpha_search", names)
        self.assertIn("beta_memory", names)

    def test_disabled_renders_empty(self):
        registry, *_ = make_registry()
        self.assertEqual(format_tool_catalog(collect_tools(registry), {"enabled": False}), "")
        self.assertEqual(build_tool_catalog(registry, cfg={"enabled": False}).text, "")


class CollectCatalogTest(unittest.TestCase):
    def test_only_enabled_plugins_filter(self):
        registry, *_ = make_registry()
        result = build_tool_catalog(
            registry,
            cfg={"enabled": True, "only_enabled_plugins": True},
            plugin_states={"alpha": True, "beta": False, "offline": True},
        )
        self.assertIn("alpha_search", result.text)
        self.assertNotIn("beta_memory", result.text)
        # Offline hosts are already filtered by the registry itself.
        self.assertNotIn("offline_thing", result.text)
        # Core tools are not "plugin-provided".
        self.assertNotIn("core_tool", result.text)

    def test_profile_plugin_allowlist(self):
        registry, *_ = make_registry()
        profile = Profile(id="p1", plugins=["alpha"])
        result = build_tool_catalog(
            registry, profile=profile,
            cfg={"enabled": True, "only_enabled_plugins": False},
        )
        self.assertIn("alpha_search", result.text)
        self.assertNotIn("beta_memory", result.text)

    def test_mode_tool_allowlist(self):
        registry, *_ = make_registry()
        mode = Mode(id="daily", name="日常", plugins=["*"], tools=["alpha_image"])
        result = build_tool_catalog(
            registry, mode=mode,
            cfg={"enabled": True, "only_enabled_plugins": False},
        )
        self.assertIn("alpha_image", result.text)
        self.assertNotIn("alpha_search", result.text)
        self.assertNotIn("beta_memory", result.text)

    def test_mode_tool_plugins_source(self):
        registry, *_ = make_registry()
        mode = Mode(id="mcp", name="MCP", plugins=["*"], tool_plugins=["beta"])
        result = build_tool_catalog(
            registry, mode=mode,
            cfg={"enabled": True, "only_enabled_plugins": False},
        )
        self.assertIn("beta_memory", result.text)
        self.assertNotIn("alpha_search", result.text)

    def test_source_plugins_excludes_core(self):
        registry, *_ = make_registry()
        result = build_tool_catalog(
            registry, cfg={"enabled": True, "only_enabled_plugins": False})
        self.assertNotIn("core_tool", result.text)
        result_all = build_tool_catalog(
            registry, cfg={"enabled": True, "source": "all", "only_enabled_plugins": False})
        self.assertIn("core_tool", result_all.text)

    def test_missing_plugin_state_is_conservative(self):
        registry, *_ = make_registry()
        result = build_tool_catalog(
            registry, cfg={"enabled": True, "only_enabled_plugins": True},
            plugin_states={"alpha": True},
        )
        self.assertIn("alpha_search", result.text)
        self.assertNotIn("beta_memory", result.text)


class RegistryParityTest(unittest.TestCase):
    def test_iter_available_matches_definitions(self):
        registry, *_ = make_registry()
        names = [tool.name for tool in registry.iter_available()]
        defined = [item["function"]["name"] for item in registry.list_definitions()]
        self.assertEqual(names, defined)

    def test_core_tool_included_without_plugin_filter(self):
        registry, *_ = make_registry()
        names = {tool.name for tool in registry.iter_available()}
        self.assertIn("core_tool", names)
        self.assertNotIn("offline_thing", names)


class NormalizeConfigTest(unittest.TestCase):
    def test_defaults_and_clamps(self):
        cfg = normalize_catalog_config(None)
        self.assertEqual(cfg["enabled"], DEFAULT_TOOL_CATALOG["enabled"])
        cfg = normalize_catalog_config({
            "enabled": "yes",
            "max_tools": -3,
            "max_description_chars": 2,
            "max_chars": "nope",
            "exclude": "qq_*",
            "source": "weird",
        })
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["max_tools"], 0)
        self.assertEqual(cfg["max_description_chars"], 8)
        self.assertEqual(cfg["max_chars"], DEFAULT_TOOL_CATALOG["max_chars"])
        self.assertEqual(cfg["exclude"], ["qq_*"])
        self.assertEqual(cfg["source"], "plugins")

    def test_bool_shorthand(self):
        self.assertTrue(normalize_catalog_config(True)["enabled"])


class FakeSummary:
    def __init__(self, reply: str = '{"reply": false}'):
        self.reply = reply
        self.calls: list = []

    def summarize(self, system_prompt, user_prompt, temperature=None,
                  max_tokens=None, **kwargs):
        self.calls.append({
            "system": system_prompt, "user": user_prompt,
            "temperature": temperature, "max_tokens": max_tokens, "extra": kwargs,
        })
        return self.reply


CATALOG = "【主模型可用工具（只读清单）】\n- web_search(query): 搜索"


class DeciderCatalogTest(unittest.TestCase):
    def test_catalog_appended_to_system_prompt(self):
        client = FakeSummary()
        decider = ReplyDecider(
            client,
            {"enabled": True, "system_prompt": "SYS", "tool_catalog": {"enabled": True}},
            persona="PERSONA",
        )
        decider.decide([], [], "QQ群", "", CATALOG)
        call = client.calls[0]
        self.assertEqual(
            call["system"],
            "SYS\n\n【角色设定】\nPERSONA\n\n" + CATALOG + "\n\n" + decider.format_spec,
        )
        # Still a plain summarise call: no OpenAI tool definitions.
        self.assertNotIn("tools", call["extra"])
        self.assertEqual(call["extra"], {})
        self.assertNotIn("tools", client.calls[0])

    def test_catalog_omitted_when_disabled(self):
        client = FakeSummary()
        decider = ReplyDecider(
            client, {"enabled": True, "system_prompt": "SYS",
                     "tool_catalog": {"enabled": False}})
        decider.decide([], [], "QQ群", "", CATALOG)
        self.assertEqual(client.calls[0]["system"], "SYS\n\n" + decider.format_spec)

    def test_catalog_ignored_when_planner_never_got_one(self):
        client = FakeSummary()
        decider = ReplyDecider(
            client, {"enabled": True, "system_prompt": "SYS",
                     "tool_catalog": {"enabled": True}})
        decider.decide([], [], "QQ群", "")
        self.assertEqual(client.calls[0]["system"], "SYS\n\n" + decider.format_spec)


class AdapterCatalogHookTest(unittest.TestCase):
    def _adapter(self, registry, profile, mode, states, decider):
        from plugins.qq_adapter.adapter import QQAdapter

        adapter = QQAdapter.__new__(QQAdapter)
        adapter._tool_registry = registry
        adapter._dbg = lambda *a, **k: None
        adapter._profile_planner = lambda key: (profile, {})
        adapter.sessions = SimpleNamespace(
            get_session=lambda key: SimpleNamespace(profile=profile, active_mode=mode),
            plugin_states=lambda: states,
        )
        return adapter

    def test_builds_for_current_profile_and_plugin_state(self):
        registry, *_ = make_registry()
        profile = Profile(id="p1", plugins=["alpha", "beta"])
        mode = Mode(id="build", name="Build", plugins=["*"])
        decider = SimpleNamespace(tool_catalog_cfg=normalize_catalog_config(
            {"enabled": True, "only_enabled_plugins": True}))
        adapter = self._adapter(
            registry, profile, mode,
            {"alpha": True, "beta": False, "offline": True}, decider)
        text = adapter._planner_tool_catalog("group:1", decider)
        self.assertIn("alpha_search", text)
        self.assertNotIn("beta_memory", text)
        self.assertNotIn("core_tool", text)

    def test_empty_when_disabled(self):
        registry, *_ = make_registry()
        decider = SimpleNamespace(tool_catalog_cfg=normalize_catalog_config(
            {"enabled": False}))
        adapter = self._adapter(registry, None, None, {}, decider)
        self.assertEqual(adapter._planner_tool_catalog("group:1", decider), "")

    def test_empty_without_registry(self):
        decider = SimpleNamespace(tool_catalog_cfg=normalize_catalog_config(
            {"enabled": True}))
        adapter = self._adapter(None, None, None, {}, decider)
        self.assertEqual(adapter._planner_tool_catalog("group:1", decider), "")


if __name__ == "__main__":
    unittest.main()
