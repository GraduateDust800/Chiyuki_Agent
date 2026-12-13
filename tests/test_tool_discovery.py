"""Deferred tool discovery: prompt block, ``search_tools``, per-session state.

The contract these tests pin (Cherry Studio's model, with load-on-match):

* only *deferred* tools are described in the system prompt and returned by
  ``search_tools``; everything else is already in the request's ``tools`` list;
* the prompt block is absent when nothing is deferred;
* ``search_tools`` matches names/keywords, groups by owner, and loads the
  matches so the next round advertises them directly;
* a tool the session already loaded (or called directly) is never deferred
  again -- the behaviour this project keeps on purpose;
* meta tools survive restrictive modes and profiles, and nothing changes when
  the feature is disabled.

Run with::

    python -m unittest tests.test_tool_discovery -v
"""
from __future__ import annotations

import sys
import unittest
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.chat import ChatSession  # noqa: E402
from src.modes import Mode  # noqa: E402
from src.profiles import Profile  # noqa: E402
from src.session_context import bind_mode, bind_profile, bind_session  # noqa: E402
from src.tool_discovery import (  # noqa: E402
    DEFAULT_DISCLOSURE,
    TOOL_LOADER_NAME,
    build_tool_section,
    format_tool_index,
    make_tool_loader,
    normalize_disclosure,
)
from src.tools import ToolDef, ToolRegistry  # noqa: E402


class FakePlugin:
    def __init__(self, name: str, available: bool = True):
        self.name = name
        self.available = available


class FakeSession:
    """Stands in for ChatSession where only the discovery API matters."""

    def __init__(self):
        self.loaded = OrderedDict()

    def activate_tools(self, names, limit=None):
        if isinstance(names, str):
            names = [names]
        for name in names:
            self.loaded[name] = None
            self.loaded.move_to_end(name)
        if limit:
            while len(self.loaded) > int(limit):
                self.loaded.popitem(last=False)
        return [name for name in names if name in self.loaded]

    def activated_tool_names(self):
        return list(self.loaded)


def make_tool(name: str, description: str = "说明", params=None, meta=False,
              required=None, defer="auto"):
    return ToolDef(
        name=name,
        description=description,
        parameters={"type": "object", "properties": params or {},
                    "required": list(required or [])},
        handler=lambda **_: "ok",
        meta=meta,
        defer=defer,
    )


def make_registry() -> tuple[ToolRegistry, FakePlugin]:
    registry = ToolRegistry(record_usage=False)
    # ``strategy: all`` pins the old "hide everything but search_tools"
    # behaviour regardless of the token budget, which keeps these tests about
    # discovery itself (the budget gate has its own test module).
    registry.set_disclosure({"progressive": {"defer": {"strategy": "all"}}})
    owner = FakePlugin("demo")
    registry.register(make_tool(
        "read_file", "读取文件内容，可指定起始行",
        {"path": {"type": "string", "description": "文件路径"},
         "limit": {"type": "integer", "description": "行数"}},
        required=["path"],
    ), owner=owner)
    registry.register(make_tool(
        "web_search", "联网搜索资料与最新信息",
        {"query": {"type": "string", "description": "搜索关键词"}},
        required=["query"],
    ), owner=owner)
    registry.register(make_tool(
        "kb_search", "在知识库里检索资料", {"query": {"type": "string"}},
        required=["query"],
    ), owner=owner)
    registry.register(make_tool_loader(registry))
    return registry, owner


def exposed_names(registry: ToolRegistry) -> list[str]:
    return [item["function"]["name"] for item in registry.list_definitions()]


class NormalizeTest(unittest.TestCase):
    def test_defaults_enable_the_feature(self):
        cfg = normalize_disclosure(None)
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["max_search_results"],
                         DEFAULT_DISCLOSURE["max_search_results"])
        self.assertEqual(cfg["always_include"], [])
        self.assertEqual(cfg["index_style"], "groups")
        self.assertEqual(cfg["defer"]["strategy"], "auto")

    def test_bool_shorthand_and_nested_block(self):
        self.assertFalse(normalize_disclosure(False)["enabled"])
        cfg = normalize_disclosure({"enabled": False,
                                    "progressive": {"max_index_tools": 3}})
        self.assertFalse(cfg["enabled"])
        cfg = normalize_disclosure({"progressive": {"enabled": True,
                                                    "max_active_tools": 5}})
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["max_active_tools"], 5)

    def test_clamps_and_list_coercion(self):
        cfg = normalize_disclosure({
            "enabled": "yes",
            "always_include": "read_file, web_search",
            "max_index_tools": -4,
            "max_index_description_chars": 1,
            "max_index_chars": "nope",
            "max_search_results": 999,
            "max_active_tools": 0,
            "include_parameters": "true",
        })
        self.assertTrue(cfg["enabled"])
        self.assertTrue(cfg["include_parameters"])
        self.assertEqual(cfg["always_include"], ["read_file", "web_search"])
        self.assertEqual(cfg["max_index_tools"], 0)
        self.assertEqual(cfg["max_index_description_chars"], 8)
        self.assertEqual(cfg["max_index_chars"],
                         DEFAULT_DISCLOSURE["max_index_chars"])
        self.assertEqual(cfg["max_search_results"], 20)
        self.assertEqual(cfg["max_active_tools"], 1)

    def test_index_style_and_search_schema(self):
        self.assertEqual(
            normalize_disclosure({"index_style": "namespaces"})["index_style"],
            "namespaces")
        self.assertEqual(
            normalize_disclosure({"index_style": "bogus"})["index_style"],
            "groups")
        self.assertTrue(
            normalize_disclosure({"search_schema": True})["search_schema"])

    def test_defer_policy_accepts_bool_and_legacy_key(self):
        self.assertEqual(
            normalize_disclosure({"defer": False})["defer"]["strategy"], "none")
        self.assertEqual(
            normalize_disclosure({"defer_strategy": "all"})["defer"]["strategy"],
            "all")
        cfg = normalize_disclosure({"defer": {"context_window": 8000,
                                              "min_pool_tools": 2}})
        self.assertEqual(cfg["defer"]["context_window"], 8000)
        self.assertEqual(cfg["defer"]["min_pool_tools"], 2)


class IndexTest(unittest.TestCase):
    def test_lines_are_sorted_and_mark_optional_parameters(self):
        registry, _ = make_registry()
        text = format_tool_index(registry.iter_available())
        self.assertIn("- read_file(path, limit?): 读取文件内容，可指定起始行", text)
        self.assertIn("- web_search(query): 联网搜索资料与最新信息", text)
        self.assertNotIn(TOOL_LOADER_NAME, text)
        self.assertLess(text.index("read_file"), text.index("web_search"))

    def test_description_truncated(self):
        registry = ToolRegistry(record_usage=False)
        registry.set_disclosure({})
        registry.register(make_tool("long_tool", "很长的说明" * 50))
        line = format_tool_index(
            registry.iter_available(), {"max_index_description_chars": 20}
        ).splitlines()[0]
        self.assertTrue(line.endswith("…"))
        self.assertLessEqual(len(line), len("- long_tool: ") + 20)

    def test_budget_lists_remaining_names(self):
        registry = ToolRegistry(record_usage=False)
        registry.set_disclosure({})
        for index in range(5):
            registry.register(make_tool(f"tool_{index}", "d"))
        text = format_tool_index(
            registry.iter_available(),
            {"max_index_tools": 2, "max_index_chars": 0},
        )
        self.assertIn("- tool_0: d", text)
        self.assertNotIn("- tool_2: d", text)
        self.assertIn("tool_2, tool_3, tool_4", text)

    def test_section_groups_by_owner_and_has_loading_instructions(self):
        registry, _ = make_registry()
        deferred = registry.iter_searchable()
        text = build_tool_section(deferred, registry.disclosure,
                                  owner_of=registry.owner_name)
        self.assertIn("## Deferred tools", text)
        self.assertIn(TOOL_LOADER_NAME, text)
        self.assertIn("next step", text)
        self.assertIn("**demo** (3 tools)", text)
        self.assertIn("\n- read_file(path, limit?)", text)
        # The block must survive a Markdown renderer: a line starting with a
        # custom tag opens an HTML block, which swallows the tags and collapses
        # every newline into one paragraph.
        for line in text.splitlines():
            self.assertFalse(line.startswith("<"), line)
        self.assertNotIn("<deferred-tools>", text)

    def test_section_keeps_one_bullet_per_line(self):
        registry, _ = make_registry()
        text = build_tool_section(registry.iter_searchable(),
                                  registry.disclosure,
                                  owner_of=registry.owner_name)
        bullets = [line for line in text.splitlines()
                   if line.startswith("- ")]
        self.assertGreaterEqual(len(bullets), 4)  # 2 rules + 3 tools
        for name in ("kb_search", "read_file", "web_search"):
            self.assertTrue(any(line.startswith(f"- {name}(") for line in bullets),
                            name)

    def test_namespaces_style_lists_counts_only(self):
        registry, _ = make_registry()
        cfg = dict(registry.disclosure)
        cfg["index_style"] = "namespaces"
        text = build_tool_section(registry.iter_searchable(), cfg,
                                  owner_of=registry.owner_name)
        self.assertIn("- **demo** (3 tools)", text)
        self.assertNotIn("read_file(", text)
        self.assertNotIn("<namespace", text)

    def test_names_style_is_the_legacy_flat_list(self):
        registry, _ = make_registry()
        cfg = dict(registry.disclosure)
        cfg["index_style"] = "names"
        text = build_tool_section(registry.iter_searchable(), cfg,
                                  owner_of=registry.owner_name)
        self.assertNotIn("<tools>", text)
        self.assertIn("- read_file(path, limit?): 读取文件内容，可指定起始行", text)

    def test_persona_only_wording(self):
        registry, _ = make_registry()
        text = build_tool_section(registry.iter_searchable(),
                                  registry.disclosure, persona_only=True,
                                  owner_of=registry.owner_name)
        self.assertIn("## Internal tools", text)
        self.assertIn("never mention", text)
        self.assertNotIn("## Deferred tools", text)

    def test_empty_and_disabled_render_empty(self):
        registry, _ = make_registry()
        self.assertEqual(build_tool_section([]), "")
        self.assertEqual(
            build_tool_section(registry.iter_searchable(), {"enabled": False}),
            "")


class RegistryDisclosureTest(unittest.TestCase):
    def test_outside_a_session_every_tool_is_exposed(self):
        registry, _ = make_registry()
        self.assertEqual(
            sorted(exposed_names(registry)),
            ["kb_search", "read_file", "web_search"],
        )

    def test_inside_a_session_only_loaded_tools_are_exposed(self):
        registry, _ = make_registry()
        session = FakeSession()
        with bind_session(session):
            self.assertEqual(exposed_names(registry), [TOOL_LOADER_NAME])
            session.activate_tools(["web_search"])
            self.assertEqual(sorted(exposed_names(registry)),
                             [TOOL_LOADER_NAME, "web_search"])
            # Loaded tools are no longer part of the deferred catalogue.
            self.assertNotIn("web_search",
                             [tool.name for tool in registry.iter_deferred()])

    def test_always_include_is_directly_exposed(self):
        registry, _ = make_registry()
        registry.set_disclosure({"progressive": {
            "enabled": True, "always_include": ["read_file"],
            "defer": {"strategy": "all"}}})
        with bind_session(FakeSession()):
            self.assertEqual(sorted(exposed_names(registry)),
                             sorted(["read_file", TOOL_LOADER_NAME]))

    def test_profile_and_mode_filters_still_win_over_loaded_tools(self):
        registry, _ = make_registry()
        session = FakeSession()
        session.activate_tools(["read_file", "web_search"])
        profile = Profile(id="p", plugins=["demo"], tools=["web_search"])
        with bind_session(session), bind_profile(profile):
            # Only web_search survives the profile filter and it is loaded, so
            # nothing is deferred and the doorway is not advertised.
            self.assertEqual(sorted(exposed_names(registry)), ["web_search"])
        daily = Mode(id="daily", name="日常", plugins=["*"],
                     tool_plugins=["demo"])
        with bind_session(session), bind_mode(daily):
            # demo owns every tool here; kb_search is still deferred, so the
            # doorway stays and both loaded tools remain inline.
            self.assertEqual(sorted(exposed_names(registry)),
                             sorted(["read_file", TOOL_LOADER_NAME,
                                     "web_search"]))

    def test_meta_tool_survives_a_restrictive_mode(self):
        registry, _ = make_registry()
        locked = Mode(id="locked", name="Locked", plugins=["*"], tool_plugins=[])
        with bind_mode(locked):
            self.assertEqual([tool.name for tool in registry.iter_available()],
                             [TOOL_LOADER_NAME])
        with bind_mode(locked), bind_session(FakeSession()):
            # Nothing to load either: the doorway itself is not advertised.
            self.assertEqual(exposed_names(registry), [])

    def test_mode_can_inline_its_whole_toolbox(self):
        registry, _ = make_registry()
        chat = Mode(id="chat", name="日常", plugins=["*"], inline_tools=True)
        session = FakeSession()
        with bind_mode(chat), bind_session(session):
            # The mode opts out of deferred exposition: every allowed tool is
            # advertised directly and the ``load_tools`` doorway is hidden
            # because nothing is left to load.
            self.assertEqual(sorted(exposed_names(registry)),
                             ["kb_search", "read_file", "web_search"])
            self.assertEqual(registry.iter_deferred(), [])
        # Unbound turns (admin listing, sub-agents) are unaffected.
        self.assertEqual(sorted(exposed_names(registry)),
                         ["kb_search", "read_file", "web_search"])
        # The flag survives the dict round-trip used by ``/api/admin/modes``
        # and plugin re-registration.
        self.assertTrue(Mode.from_dict(chat.to_dict()).inline_tools)

    def test_list_all_definitions_includes_meta(self):
        registry, _ = make_registry()
        names = [item["function"]["name"]
                 for item in registry.list_all_definitions()]
        self.assertIn(TOOL_LOADER_NAME, names)
        no_meta = [item["function"]["name"]
                   for item in registry.list_all_definitions(include_meta=False)]
        self.assertNotIn(TOOL_LOADER_NAME, no_meta)
        no_meta = [item["function"]["name"]
                   for item in registry.list_all_definitions(include_meta=False)]
        self.assertNotIn(TOOL_LOADER_NAME, no_meta)

    def test_disabled_restores_classic_exposure(self):
        registry, _ = make_registry()
        registry.set_disclosure({"enabled": False})
        with bind_session(FakeSession()):
            self.assertEqual(
                sorted(exposed_names(registry)),
                ["kb_search", "read_file", "web_search"],
            )

    def test_meta_tool_executes_despite_tool_allowlist(self):
        registry, _ = make_registry()
        # The allowlist does not mention ``search_tools``; meta tools must
        # still execute, while the search itself stays inside the allowlist.
        locked = Profile(id="p", plugins=["demo"], tools=["web_search"])
        with bind_profile(locked):
            output = registry.execute(TOOL_LOADER_NAME, {"query": "search"})
        self.assertIn("web_search", output)
        self.assertNotIn("not available", output)


class SearchToolTest(unittest.TestCase):
    def test_name_and_keyword_loading(self):
        registry, _ = make_registry()
        session = FakeSession()
        with bind_session(session):
            output = registry.execute(TOOL_LOADER_NAME, {"query": "web_search"})
            self.assertIn("Loaded for the next step: web_search", output)
            self.assertIn("web_search(query: string) — 联网搜索资料与最新信息",
                          output)
            self.assertEqual(session.activated_tool_names(), ["web_search"])

    def test_verbose_includes_parameter_details(self):
        registry, _ = make_registry()
        session = FakeSession()
        with bind_session(session):
            output = registry.execute(TOOL_LOADER_NAME,
                                      {"query": "web_search", "verbose": True})
        self.assertIn("query (string; required)", output)

    def test_non_verbose_hit_omits_parameter_block(self):
        registry, _ = make_registry()
        session = FakeSession()
        with bind_session(session):
            output = registry.execute(TOOL_LOADER_NAME, {"query": "web_search"})
        self.assertNotIn("query (string; required)", output)
        self.assertIn("web_search(query: string)", output)

    def test_results_are_grouped_by_owner(self):
        registry, _ = make_registry()
        with bind_session(FakeSession()):
            output = registry.execute(TOOL_LOADER_NAME, {"query": "search"})
        self.assertIn("\ndemo\n", output)

    def test_namespace_filter(self):
        registry, _ = make_registry()
        with bind_session(FakeSession()):
            output = registry.execute(TOOL_LOADER_NAME,
                                      {"query": "search",
                                       "namespace": "demo"})
        self.assertIn("web_search", output)
        with bind_session(FakeSession()):
            output = registry.execute(TOOL_LOADER_NAME,
                                      {"query": "search",
                                       "namespace": "nobody"})
        self.assertIn("No tool matched", output)

    def test_owner_only_match_browses_the_domain_instead_of_guessing(self):
        # "demo" only matches the plugin label, not any tool name/description;
        # loading an alphabetical slice of that domain would be a guess.
        registry, _ = make_registry()
        session = FakeSession()
        with bind_session(session):
            output = registry.execute(TOOL_LOADER_NAME, {"query": "demo"})
        self.assertIn("matched the demo domain", output)
        self.assertIn("read_file", output)
        self.assertEqual(session.activated_tool_names(), [])

    def test_chinese_description_search(self):
        registry, _ = make_registry()
        session = FakeSession()
        with bind_session(session):
            output = registry.execute(TOOL_LOADER_NAME, {"query": "搜索 资料"})
        self.assertIn("web_search", output)
        self.assertIn("kb_search", output)

    def test_no_match_lists_deferred_tools(self):
        registry, _ = make_registry()
        session = FakeSession()
        with bind_session(session):
            output = registry.execute(TOOL_LOADER_NAME,
                                      {"query": "quantum_teleport"})
        self.assertIn("No tool matched", output)
        self.assertIn("web_search", output)
        self.assertEqual(session.activated_tool_names(), [])

    def test_query_for_an_inline_tool_says_call_it_directly(self):
        registry, _ = make_registry()
        registry.set_disclosure({"progressive": {
            "enabled": True, "always_include": ["read_file"],
            "defer": {"strategy": "all"}}})
        with bind_session(FakeSession()):
            output = registry.execute(TOOL_LOADER_NAME, {"query": "read_file"})
        self.assertIn("Already in your tool list: read_file", output)
        self.assertIn("Call it directly", output)

    def test_empty_query_browses_without_loading(self):
        registry, _ = make_registry()
        session = FakeSession()
        with bind_session(session):
            output = registry.execute(TOOL_LOADER_NAME, {})
        self.assertIn("Deferred tools", output)
        self.assertIn("read_file", output)
        self.assertEqual(session.activated_tool_names(), [])

    def test_list_query_is_accepted(self):
        registry, _ = make_registry()
        session = FakeSession()
        with bind_session(session):
            output = registry.execute(TOOL_LOADER_NAME,
                                      {"query": ["web_search"]})
        self.assertIn("web_search", output)
        self.assertEqual(session.activated_tool_names(), ["web_search"])

    def test_every_query_in_the_list_is_matched(self):
        registry, _ = make_registry()
        session = FakeSession()
        with bind_session(session):
            output = registry.execute(TOOL_LOADER_NAME, {
                "queries": ["web_search", "read_file"]})
        self.assertIn("web_search", output)
        self.assertIn("read_file", output)
        self.assertEqual(sorted(session.activated_tool_names()),
                         ["read_file", "web_search"])

    def test_schema_advertises_a_query_list(self):
        registry, _ = make_registry()
        tool = registry.get(TOOL_LOADER_NAME)
        self.assertIsNotNone(tool)
        self.assertEqual(tool.name, "load_tools")
        props = tool.parameters["properties"]
        self.assertEqual(props["queries"]["type"], "array")
        self.assertEqual(props["queries"]["items"]["type"], "string")
        # The pre-list spelling is accepted at runtime, not advertised.
        self.assertNotIn("query", props)

    def test_deprecated_python_names_still_resolve(self):
        from src import tool_discovery

        self.assertIs(tool_discovery.search_tools, tool_discovery.load_tools)
        self.assertIs(tool_discovery.SEARCH_TOOL_NAME,
                      tool_discovery.TOOL_LOADER_NAME)

    def test_limit_and_max_active(self):
        registry, _ = make_registry()
        session = FakeSession()
        with bind_session(session):
            output = registry.execute(TOOL_LOADER_NAME,
                                      {"query": "search", "limit": 1})
        self.assertIn("Loaded for the next step: kb_search", output)
        self.assertEqual(len(session.activated_tool_names()), 1)

        # LRU: the session keeps at most two tools.
        session.activate_tools(["read_file"], limit=2)
        session.activate_tools(["web_search"], limit=2)
        self.assertEqual(session.activated_tool_names(),
                         ["read_file", "web_search"])

    def test_search_never_returns_the_meta_tool(self):
        registry, _ = make_registry()
        session = FakeSession()
        with bind_session(session):
            output = registry.execute(TOOL_LOADER_NAME,
                                      {"queries": ["load_tools"]})
        self.assertIn("No tool matched", output)
        self.assertEqual(session.activated_tool_names(), [])

    def test_unbound_session_reports_tools_are_already_inline(self):
        # Outside a conversation every tool is advertised, so the honest answer
        # is "you already have it" -- not a fake load.
        registry, _ = make_registry()
        output = registry.execute(TOOL_LOADER_NAME, {"query": "web_search"})
        self.assertIn("Already in your tool list: web_search", output)
        self.assertNotIn("Loaded for the next step", output)

    def test_disabled_search_reports_disabled(self):
        registry, _ = make_registry()
        registry.set_disclosure({"enabled": False})
        output = registry.execute(TOOL_LOADER_NAME, {"query": "web"})
        self.assertIn("disabled", output)


class FakeMainClient:
    model = "fake-model"
    character_id = "fake-character"
    system_prompt = "persona text"
    supports_vision = False


class FakeProcessor:
    char_delay = 0
    summarize_thinking = True
    thinking_group_size = 4
    terminal_output = False
    i18n = None


def make_chat(registry: ToolRegistry, mode=None) -> ChatSession:
    session = ChatSession(
        FakeMainClient(),
        FakeProcessor(),
        summarizer=None,
        tool_registry=registry,
    )
    if mode is not None:
        session._mode = mode
        session._system_message = session._build_system_message()
    return session


class SystemPromptTest(unittest.TestCase):
    def test_prompt_lists_deferred_tools_and_loading_rule(self):
        registry, _ = make_registry()
        session = make_chat(registry)
        content = session._system_message["content"]
        self.assertIn("## Deferred tools", content)
        self.assertIn("load_tools", content)
        self.assertIn("- read_file(path, limit?)", content)
        self.assertNotIn(f"- {TOOL_LOADER_NAME}", content)

    def test_prompt_omitted_when_disabled(self):
        registry, _ = make_registry()
        registry.set_disclosure({"enabled": False})
        session = make_chat(registry)
        self.assertNotIn("## Deferred tools", session._system_message["content"])

    def test_prompt_omitted_when_nothing_is_deferred(self):
        # Three cheap tools, auto strategy: every shema fits the budget, so the
        # prompt pays nothing and the model sees all tools inline.
        registry, _ = make_registry()
        registry.set_disclosure({
            "progressive": {"defer": {"context_window": 100000}}})
        session = make_chat(registry)
        content = session._system_message["content"]
        self.assertNotIn("## Deferred tools", content)
        self.assertNotIn("load_tools({", content)

    def test_loaded_tool_leaves_the_prompt_block(self):
        registry, _ = make_registry()
        session = make_chat(registry)
        self.assertIn("read_file", session._system_message["content"])
        session.activate_tools(["read_file"])
        session._system_message = session._build_system_message()
        content = session._system_message["content"]
        self.assertNotIn("read_file(", content)
        self.assertIn("web_search", content)

    def test_persona_only_mode_gets_internal_tools_wording(self):
        registry, _ = make_registry()
        mode = Mode(id="daily", name="日常", plugins=["*"], persona_only=True)
        session = make_chat(registry, mode=mode)
        content = session._system_message["content"]
        self.assertIn("## Internal tools", content)
        self.assertNotIn("## Workspace", content)

    def test_prompt_index_follows_mode_filters(self):
        registry, _ = make_registry()
        blocked = Mode(id="blocked", name="Blocked", plugins=["*"],
                       tool_plugins=["nobody"])
        session = make_chat(registry, mode=blocked)
        content = session._system_message["content"]
        self.assertNotIn("## Deferred tools", content)

    def test_directly_used_tool_is_remembered(self):
        registry, _ = make_registry()
        session = make_chat(registry)
        session._remember_used_tool("read_file")
        self.assertEqual(session.activated_tool_names(), ["read_file"])
        session._remember_used_tool(TOOL_LOADER_NAME)
        self.assertEqual(session.activated_tool_names(), ["read_file"])

    def test_clear_resets_loaded_tools(self):
        registry, _ = make_registry()
        session = make_chat(registry)
        session.activate_tools(["read_file"])
        session.reset_tool_discovery()
        self.assertEqual(session.activated_tool_names(), [])


if __name__ == "__main__":
    unittest.main()
