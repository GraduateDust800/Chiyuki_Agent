"""Tests for the galgame story-authoring tools.

The assistant writes stories through ``plugins.galgame.authoring`` (exposed as
``galgame_*`` tools). These tests pin the guarantees that make that safe and
useful:

* the guide's template is itself a valid, warning-free story;
* custom stories live in ``data/plugin_data/galgame/stories/`` and bundled
  stories are read-only;
* partial updates (metadata / nodes) merge correctly and invalidate the
  runtime cache;
* validation reports dangling links, unreachable nodes and dead ends;
* deleting a story clears its improvised-branch cache;
* selecting a story persists the choice and returns the game URL;
* the tools are registered independently of the ``open_galgame`` switch.
"""
from __future__ import annotations

import json

import pytest

from plugins.galgame import GalgameRuntime, authoring
from plugins.galgame import store as gal_store
from plugins.galgame import story as gal_story
from plugins.galgame.config import DEFAULT_CONFIG


def _runtime():
    return GalgameRuntime(json.loads(json.dumps(DEFAULT_CONFIG)))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(gal_story, "USER_STORY_DIR", tmp_path / "stories")
    monkeypatch.setattr(gal_store, "DYNAMIC_DIR", tmp_path / "dynamic")
    monkeypatch.setattr(gal_store, "DATA_DIR", tmp_path)
    monkeypatch.setattr(gal_store, "SETTINGS_PATH", tmp_path / "settings.json")
    runtime = _runtime()
    return runtime, tmp_path


def _mini_story(story_id="mine", **overrides):
    story = {
        "id": story_id,
        "title": "测试剧本",
        "subtitle": "副标题",
        "start": "a",
        "affection_max": 12,
        "character": {"name": "千雪", "persona": "温柔。"},
        "ending": {
            "enabled": True,
            "hint": "温柔收束",
            "branches": [
                {"id": "good", "title": "好", "min_affection": 5,
                 "hint": "好结局", "fallback": "好结局文字"},
                {"id": "plain", "title": "普通", "min_affection": 0,
                 "max_affection": 4, "hint": "普通结局", "fallback": "普通结局文字"},
            ],
        },
        "nodes": {
            "a": {"type": "line", "speaker": "千雪", "emotion": "smile",
                  "text": "你好喵~", "next": "c"},
            "c": {"type": "choice", "text": "做什么？",
                  "options": [{"text": "握手", "affection": 2, "next": "b"}],
                  "allow_custom": True},
            "b": {"type": "line", "speaker": "千雪", "text": "嗯。",
                  "next": "e"},
            "e": {"type": "end", "text": "—— 完 ——"},
        },
    }
    story.update(overrides)
    return story


def test_guide_template_is_a_valid_story():
    payload = authoring.guide("all")
    assert payload["ok"] is True
    assert set(payload["sections"]) >= {"quickstart", "nodes", "character",
                                        "ending", "art", "audio", "template"}
    template = json.loads(authoring.guide("template")["guide"])
    normalised = gal_story.normalise(template)
    assert normalised["nodes"]
    assert normalised["warnings"] == [], normalised["warnings"]
    analysis = authoring.analyse_story(normalised)
    assert analysis["unreachable"] == []
    assert analysis["dead_ends"] == []
    assert authoring.guide("nope")["ok"] is False


def test_write_story_creates_custom_and_protects_bundled(env):
    runtime, tmp_path = env
    result = authoring.write_story(runtime, _mini_story())
    assert result["ok"] is True, result
    assert result["created"] is True
    assert result["warnings"] == []
    path = tmp_path / "stories" / "mine.json"
    assert path.is_file()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["id"] == "mine"
    assert saved["title"] == "测试剧本"
    # The runtime cache is invalidated so the new story is immediately usable.
    assert runtime.find_story("mine") is not None
    # A bundled id can never be overwritten.
    blocked = authoring.write_story(runtime, _mini_story(story_id="default"))
    assert blocked["ok"] is False
    assert "内置" in blocked["error"]
    assert gal_story.load_story("default")["title"] != "测试剧本"
    # Invalid ids are rejected; existing custom ids need overwrite=true.
    assert authoring.write_story(runtime, _mini_story(story_id="../evil"))["ok"] is False
    again = authoring.write_story(runtime, _mini_story(), overwrite=False)
    assert again["ok"] is False
    assert "overwrite" in again["error"]


def test_write_story_accepts_json_text_and_fixes_start(env):
    runtime, _ = env
    story = _mini_story()
    story["start"] = "missing"
    result = authoring.write_story(runtime, "```json\n" + json.dumps(story,
                                                                   ensure_ascii=False) + "\n```")
    assert result["ok"] is True, result
    assert result["start"] in story["nodes"]
    assert "auto_start" in result
    # character / ending supplied as JSON strings are still parsed.
    story2 = _mini_story(story_id="mine2")
    story2["character"] = json.dumps({"name": "千雪"}, ensure_ascii=False)
    assert authoring.write_story(runtime, story2)["ok"] is True
    raw = gal_story.load_raw_story("mine2")
    assert raw["character"]["name"] == "千雪"


def test_add_nodes_merges_deletes_and_updates_start(env):
    runtime, _ = env
    authoring.write_story(runtime, _mini_story())
    # Add new nodes (list form with ids) and overwrite an existing one.
    nodes = [
        {"id": "b", "type": "line", "speaker": "千雪", "text": "改过了。",
         "next": "e"},
        {"id": "x", "type": "line", "speaker": "千雪", "text": "新节点。",
         "next": "e"},
    ]
    result = authoring.add_nodes(runtime, "mine", nodes)
    assert result["ok"] is True, result
    assert result["added"] == 2 and result["removed"] == 0
    assert result["node_count"] == 5
    raw = gal_story.load_raw_story("mine")
    assert raw["nodes"]["b"]["text"] == "改过了。"
    assert raw["nodes"]["x"]["next"] == "e"
    # A null value deletes the node; removing the start node re-points start.
    result = authoring.add_nodes(runtime, "mine", {"x": None, "a": None})
    assert result["ok"] is True, result
    assert result["removed"] == 2
    assert "a" not in gal_story.load_raw_story("mine")["nodes"]
    assert result["start"] in {"b", "c", "e"}
    # Bundled stories remain read-only and unknown custom ones report missing.
    assert authoring.add_nodes(runtime, "default", {"a": None})["ok"] is False
    assert authoring.add_nodes(runtime, "ghost", {"a": None})["ok"] is False


def test_update_story_merges_metadata_and_sections(env):
    runtime, _ = env
    authoring.write_story(runtime, _mini_story())
    result = authoring.update_story(runtime, "mine", {
        "title": "新标题",
        "character": {"display_name": "小雪", "voice": "v1"},
        "ending": {"after_lines": 8, "fallback": "离线结语"},
    })
    assert result["ok"] is True, result
    raw = gal_story.load_raw_story("mine")
    assert raw["title"] == "新标题"
    # character merged field by field, untouched fields kept.
    assert raw["character"]["display_name"] == "小雪"
    assert raw["character"]["name"] == "千雪"
    assert raw["character"]["persona"] == "温柔。"
    assert raw["ending"]["after_lines"] == 8
    assert raw["ending"]["fallback"] == "离线结语"
    assert raw["ending"]["branches"]  # branches are kept unless replaced
    # A whole-story payload routes its nodes through the merge path.
    result = authoring.update_story(runtime, "mine", {
        "id": "mine",
        "nodes": {"z": {"type": "line", "text": "追加", "next": "e"}},
    })
    assert result["ok"] is True, result
    assert "z" in gal_story.load_raw_story("mine")["nodes"]
    assert authoring.update_story(runtime, "default", {"title": "x"})["ok"] is False


def test_read_story_summary_and_full(env):
    runtime, _ = env
    authoring.write_story(runtime, _mini_story())
    summary = authoring.read_story(runtime, "mine", "summary")
    assert summary["ok"] is True
    assert summary["node_count"] == 4
    by_id = {node["id"]: node for node in summary["nodes"]}
    assert by_id["c"]["type"] == "choice"
    assert by_id["c"]["options"][0]["text"] == "握手"
    assert summary["ending"]["enabled"] is True
    assert summary["builtin"] is False
    full = authoring.read_story(runtime, "mine", "full")
    assert full["story"]["nodes"]["a"]["text"] == "你好喵~"
    assert authoring.read_story(runtime, "ghost")["ok"] is False


def test_validate_reports_warnings_unreachable_and_dead_ends(env):
    runtime, _ = env
    story = _mini_story(story_id="broken")
    story["nodes"]["orphan"] = {"type": "line", "text": "没人到达"}
    story["nodes"]["dangling_choice"] = {
        "type": "choice", "text": "选吧",
        "options": [{"text": "没有目标"},
                    {"text": "去 nowhere", "next": "nowhere"}],
    }
    story["nodes"]["a"]["next"] = "dangling_choice"
    authoring.write_story(runtime, story)
    result = authoring.validate_story(runtime, "broken")
    assert result["ok"] is True
    assert any("未知节点 nowhere" in item for item in result["warnings"])
    assert any("没有目标" in item for item in result["warnings"])
    assert "orphan" in result["analysis"]["unreachable"]
    assert "orphan" in result["analysis"]["dead_ends"]
    assert result["analysis"]["node_types"]["choice"] == 2
    # Bundled stories validate cleanly.
    clean = authoring.validate_story(runtime, "default")
    assert clean["ok"] is True and clean["warnings"] == []


def test_list_stories_marks_builtin_and_custom(env):
    runtime, _ = env
    authoring.write_story(runtime, _mini_story())
    payload = authoring.list_stories(runtime)
    by_id = {item["id"]: item for item in payload["stories"]}
    assert by_id["default"]["builtin"] is True
    assert by_id["mine"]["builtin"] is False
    assert by_id["mine"]["nodes"] == 4
    assert sum(1 for item in payload["stories"] if item["active"]) == 1


def test_delete_story_removes_custom_and_improvised_cache(env):
    runtime, tmp_path = env
    authoring.write_story(runtime, _mini_story())
    gal_store.append_dynamic("mine", {"dyn_1": {"type": "line", "text": "即兴"}})
    assert (tmp_path / "dynamic" / "mine.json").is_file()
    result = authoring.delete_story(runtime, "mine")
    assert result["ok"] is True
    assert not (tmp_path / "stories" / "mine.json").is_file()
    assert not (tmp_path / "dynamic" / "mine.json").is_file()
    assert authoring.delete_story(runtime, "default")["ok"] is False
    assert authoring.delete_story(runtime, "mine")["ok"] is False


def test_play_story_persists_selection_and_returns_url(env):
    runtime, _ = env
    authoring.write_story(runtime, _mini_story())
    runtime.url = lambda: "http://127.0.0.1:8096/"
    result = authoring.play_story(runtime, "mine")
    assert result["ok"] is True, result
    assert "http://127.0.0.1:8096/" in result["message"]
    settings = gal_store.load_settings(runtime.config)
    assert settings["story"] == "mine"
    assert runtime.story_id() == "mine"
    assert authoring.play_story(runtime, "ghost")["ok"] is False


def test_authoring_tools_register_independently_of_open_galgame(env):
    from src.commands import CommandRegistry
    from src.plugin import PluginContext
    from src.tools import ToolRegistry

    runtime, _ = env
    plugin = authoring_module_plugin()
    plugin._runtime = runtime
    plugin._ctx = PluginContext(CommandRegistry(), ToolRegistry(record_usage=False), None)

    registry = ToolRegistry(record_usage=False)
    plugin._register_commands(registry, expose_tools=False, expose_story_tools=True)
    names = set(registry.names())
    expected = {
        "galgame_story_guide", "galgame_list_stories", "galgame_read_story",
        "galgame_write_story", "galgame_update_story", "galgame_add_nodes",
        "galgame_validate_story", "galgame_delete_story", "galgame_play_story",
    }
    assert expected <= names
    assert "open_galgame" not in names
    # Handlers are wired and return JSON text.
    payload = json.loads(plugin._tool_story_guide("template"))
    assert payload["ok"] is True
    written = json.loads(plugin._tool_write_story(story=_mini_story()))
    assert written["ok"] is True, written
    listed = json.loads(plugin._tool_list_stories())
    assert any(item["id"] == "mine" for item in listed["stories"])
    updated = json.loads(plugin._tool_update_story(story_id="mine", title="改标题"))
    assert updated["ok"] is True
    nodes = json.loads(plugin._tool_add_nodes(
        story_id="mine", nodes={"q": {"type": "line", "text": "q", "next": "e"}}))
    assert nodes["ok"] is True
    read = json.loads(plugin._tool_read_story(story_id="mine", detail="summary"))
    assert read["title"] == "改标题"
    validated = json.loads(plugin._tool_validate_story(story_id="mine"))
    assert validated["ok"] is True
    played = json.loads(plugin._tool_play_story(story_id="mine"))
    assert played["ok"] is True
    deleted = json.loads(plugin._tool_delete_story(story_id="mine"))
    assert deleted["ok"] is True

    # Turning the authoring switch off hides every authoring tool.
    registry_off = ToolRegistry(record_usage=False)
    plugin._register_commands(registry_off, expose_tools=True,
                              expose_story_tools=False)
    off_names = set(registry_off.names())
    assert "open_galgame" in off_names
    assert not (expected & off_names)
    # Without a runtime the handlers report a clean error instead of raising.
    plugin._runtime = None
    missing = json.loads(plugin._tool_list_stories())
    assert missing["ok"] is False


def authoring_module_plugin():
    from plugins.galgame import GalgamePlugin

    return GalgamePlugin()
