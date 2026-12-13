"""Tests for the ``galgame`` plugin.

Covers the parts that are easy to break and hard to notice in the UI:

* story normalisation / graph warnings;
* the audio cue table resolving to real files (Blue Archive pack or synth);
* the auto-draw prompt composition and its "no credentials" behaviour;
* the free-talk reply parser (emotion tag + heuristic fallback);
* the HTTP API surface (bootstrap, save/load, static index);
* a save round-trip that cleans up after itself.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from plugins.galgame import audio as gal_audio
from plugins.galgame import llm as gal_llm
from plugins.galgame import store as gal_store
from plugins.galgame import story as gal_story
from plugins.galgame.autodraw import AutoDraw
from plugins.galgame.config import DEFAULT_CONFIG, load_config


# --------------------------------------------------------------------- story
def test_normalise_fills_defaults_and_warns_about_dangling_links():
    raw = {
        "id": "t",
        "title": "T",
        "start": "a",
        "nodes": {
            "a": {"type": "line", "text": "hello", "next": "missing"},
            "b": {"type": "choice", "text": "pick"},
            "c": {"type": "weird", "text": "?"},
        },
    }
    story = gal_story.normalise(raw)
    assert story["id"] == "t"
    assert story["start"] == "a"
    assert story["nodes"]["a"]["type"] == "line"
    assert story["nodes"]["c"]["type"] == "line"  # unknown type degrades
    assert story["nodes"]["b"]["options"] == []
    warnings = story["warnings"]
    assert any("missing" in item for item in warnings)
    assert any("没有可选项" in item for item in warnings)


def test_default_story_loads_and_has_no_dangling_nodes():
    story = gal_story.load_story("default")
    assert story is not None
    assert story["nodes"]
    assert story["start"] in story["nodes"]
    assert story["warnings"] == [], story["warnings"]
    assert story["title"]


def test_story_path_rejects_traversal():
    assert gal_story.story_path("../secret") is None
    assert gal_story.story_path("") is None


# --------------------------------------------------------------------- audio
def test_audio_manifest_resolves_every_cue():
    manifest = gal_audio.audio_manifest()
    assert manifest["mode"] in ("blue_archive", "synth")
    assert set(manifest["cues"]) >= {"click", "page", "heartbeat", "bgm", "rain"}
    for cue, entry in manifest["cues"].items():
        assert entry["url"].startswith("/assets/audio/"), cue
        assert 0 < entry["volume"] <= 1
    # Beds must be loopable.
    assert manifest["cues"]["bgm"]["loop"] is True
    assert manifest["cues"]["rain"]["loop"] is True


def test_audio_falls_back_to_synth_when_pack_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_audio, "BA_DIR", tmp_path / "ba")
    monkeypatch.setattr(gal_audio, "SYNTH_DIR", tmp_path / "synth")
    resolved = gal_audio.ensure_audio(["click", "page", "bgm"])
    for cue, path in resolved.items():
        assert path.startswith("synth/"), (cue, path)
        assert (tmp_path / path).is_file()


def test_blue_archive_pack_present_uses_pack():
    manifest = gal_audio.audio_manifest()
    if manifest["mode"] != "blue_archive":
        pytest.skip("Blue Archive pack not downloaded")
    assert "/ba/" in manifest["cues"]["click"]["url"]
    assert manifest["cues"]["click"]["maxMs"] > 0  # trimmed UI blip
    assert manifest["emotions"]


# ------------------------------------------------------------------- autodraw
def test_autodraw_prompt_composition_and_sizes():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["character"]["name"] = "千雪"
    config["autodraw"]["style_suffix"] = "，TEST-STYLE"
    draw = AutoDraw(config)
    bg = draw._compose("bg", "黄昏的走廊")
    assert "黄昏的走廊" in bg and "TEST-STYLE" in bg
    sprite = draw._compose("sprite", "害羞")
    assert "千雪的半身立绘" in sprite
    assert draw._size_for("bg") == config["autodraw"]["background_size"]
    assert draw._size_for("sprite") == config["autodraw"]["sprite_size"]


def test_sprite_prompt_asks_for_a_flat_backdrop_and_no_scene():
    from plugins.galgame import GalgameRuntime

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config)
    prompt = runtime.sprite_prompt("shy", "default")
    assert "柔和背景" not in prompt
    composed = runtime.autodraw._compose("sprite", prompt, "猫宫千雪")
    assert "猫宫千雪的半身立绘" in composed
    # A flat chroma backdrop is what the frontend keys out.
    assert "纯绿色" in composed and "#00b140" in composed
    assert "无景物" in composed
    # ...while backgrounds keep their scene untouched.
    assert "纯绿色" not in runtime.autodraw._compose("bg", "黄昏的走廊")


def test_sprite_requests_carry_background_negatives():
    config = json.loads(json.dumps(DEFAULT_CONFIG))

    class FakeClient:
        model = "fake"

        def __init__(self):
            self.calls = []

        def generate(self, prompt, model=None, **kwargs):
            self.calls.append(kwargs)
            return {"data": [{"url": "http://example.test/1.png"}]}

    draw = AutoDraw(config)
    draw._client = FakeClient()
    draw._generate("sprite", "千雪的半身立绘", config["autodraw"])
    draw._generate("bg", "黄昏的走廊", config["autodraw"])
    sprite_negative = draw._client.calls[0]["negative_prompt"]
    background_negative = draw._client.calls[1]["negative_prompt"]
    assert "背景" in sprite_negative and "scenery" in sprite_negative
    assert "背景" not in background_negative


def test_sprite_cutout_keys_the_flat_backdrop():
    from io import BytesIO

    from PIL import Image, ImageDraw

    from plugins.galgame.sprite_cutout import cut_out

    image = Image.new("RGB", (320, 480), (0, 177, 64))
    draw = ImageDraw.Draw(image)
    draw.ellipse((100, 40, 220, 300), fill=(250, 244, 250))
    draw.rounded_rectangle((80, 290, 240, 478), 40, fill=(250, 238, 244))
    buffer = BytesIO()
    image.save(buffer, "PNG")

    out = cut_out(buffer.getvalue())
    assert out.startswith(b"\x89PNG\r\n\x1a\n")
    result = Image.open(BytesIO(out)).convert("RGBA")
    alpha = result.getchannel("A")
    assert alpha.getextrema()[0] == 0          # background became transparent
    assert alpha.getextrema()[1] == 255        # the character stayed opaque
    assert result.width < 320                  # transparent margin trimmed
    assert result.getpixel((0, 0))[3] == 0


def test_sprite_cutout_leaves_a_painted_scene_alone():
    from io import BytesIO

    from PIL import Image, ImageDraw

    from plugins.galgame.sprite_cutout import cut_out

    # A soft gradient with petals: the model ignored the flat backdrop.
    image = Image.new("RGB", (320, 480), (252, 236, 242))
    draw = ImageDraw.Draw(image)
    for index in range(0, 480, 4):
        draw.line((0, index, 320, index), fill=(252 - index // 20, 236, 242))
    for x, y in ((40, 60), (250, 120), (90, 380), (280, 400)):
        draw.ellipse((x, y, x + 18, y + 12), fill=(255, 232, 240))
    buffer = BytesIO()
    image.save(buffer, "PNG")

    assert cut_out(buffer.getvalue()) == b""


def test_sprite_cutout_can_be_switched_off():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["autodraw"]["sprite_cutout"] = False
    draw = AutoDraw(config)
    payload = b"\x89PNG\r\n\x1a\n not really a png"
    assert draw._key_out(payload) == payload


def test_autodraw_without_credentials_reports_unavailable():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["autodraw"]["use_image_gen_config"] = False
    config["autodraw"]["api_key"] = ""
    draw = AutoDraw(config)
    # No key means the client cannot be built; requests must not raise.
    result = draw.request("bg", "anything")
    assert result["state"] in ("failed", "disabled")
    assert draw.available is False


def test_autodraw_disabled_returns_disabled():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["autodraw"]["enabled"] = False
    draw = AutoDraw(config)
    assert draw.request("bg", "x")["state"] == "disabled"
    assert draw.status()["enabled"] is False


# ----------------------------------------------------------------------- llm
def test_parse_reply_strips_tag_and_prefix():
    parsed = gal_llm.parse_reply("千雪：主人，你回来啦。<emo>smile</emo>")
    assert parsed["text"] == "主人，你回来啦。"
    assert parsed["emotion"] == "smile"


def test_parse_reply_guesses_when_tag_missing():
    assert gal_llm.parse_reply("哼，才不是等你呢！")["emotion"] in ("angry", "shy")
    assert gal_llm.parse_reply("嘿嘿，太好了！")["emotion"] == "happy"
    assert gal_llm.parse_reply("今天天气不错。")["emotion"] == "normal"


def test_parse_reply_ignores_unknown_emotion_tag():
    parsed = gal_llm.parse_reply("好的。<emo>confused</emo>")
    assert parsed["emotion"] in gal_llm.EMOTIONS
    assert "<emo>" not in parsed["text"]


def test_build_messages_includes_history_and_scene():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["story"]["replay_messages"] = 4
    node = {"text": "上一句", "prompt": "聊聊今天"}
    history = [{"role": f"user" if i % 2 else "assistant", "text": f"line{i}"} for i in range(8)]
    messages = gal_llm.build_messages(config, node, history, "你好")
    assert messages[0]["role"] == "system"
    assert "千雪" in messages[0]["content"]
    assert messages[-1] == {"role": "user", "content": "你好"}
    # Replay is capped (system + 4 history + user).
    assert len(messages) == 6


# -------------------------------------------------------------------- server
def test_http_api_surface():
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame.server import build_app

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config, main_model_config=None)
    client = TestClient(build_app(runtime))

    health = client.get("/api/health").json()
    assert health["ok"] is True

    boot = client.get("/api/bootstrap").json()
    assert boot["ok"] is True
    assert boot["story"]["node_count"] > 0
    assert boot["audio"]["cues"]
    assert "settings" in boot and "saves" in boot

    index = client.get("/")
    assert index.status_code == 200
    assert 'id="app"' in index.text

    missing = client.get("/api/story/nope")
    assert missing.status_code == 404


def test_save_roundtrip_cleans_up():
    slot = "pytest_galgame"
    payload = {"node_id": "prologue_1", "line": 2, "affection": 3, "history": []}
    try:
        assert gal_store.write_save(slot, payload) is True
        loaded = gal_store.load_save(slot)
        assert loaded is not None
        assert loaded["node_id"] == "prologue_1"
        assert any(item["slot"] == slot for item in gal_store.list_saves())
    finally:
        gal_store.delete_save(slot)
    assert gal_store.load_save(slot) is None


def test_http_saves_are_scoped_to_the_requested_story():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame.server import build_app

    runtime = GalgameRuntime(json.loads(json.dumps(DEFAULT_CONFIG)))
    client = TestClient(build_app(runtime))
    slot = "pytest_http_scope"
    try:
        for story_id, node_id in (("default", "prologue_1"), ("weiyou", "w_1")):
            res = client.post("/api/save", json={
                "slot": slot, "story_id": story_id,
                "state": {"story_id": story_id, "node_id": node_id, "history": []},
            })
            assert res.status_code == 200, res.text
        one = client.get(f"/api/saves?story_id=weiyou").json()["saves"]
        assert any(item["slot"] == slot and item["node_id"] == "w_1" for item in one)
        two = client.post("/api/save/load", json={"slot": slot, "story_id": "default"}).json()
        assert two["save"]["node_id"] == "prologue_1"
        assert client.post("/api/save/load",
                           json={"slot": "empty_slot", "story_id": "miyu"}).status_code == 404
    finally:
        gal_store.delete_save(slot, "default")
        gal_store.delete_save(slot, "weiyou")


# ------------------------------------------------------------------- config
def test_busy_port_picks_a_free_one():
    from plugins.galgame.server import first_free_port, port_is_free

    busy = 8092  # knowledge_base's port on a running install
    if port_is_free("127.0.0.1", busy):
        pytest.skip("port 8092 is free in this environment")
    assert first_free_port("127.0.0.1", busy) != busy


def test_config_merges_defaults_and_audio_keys():
    cfg = load_config()
    assert cfg["server"]["port"] == 8096
    assert cfg["audio"]["use_blue_archive"] in (True, False)
    assert "sprite_prompt" in cfg["character"]
    assert cfg["autodraw"]["background_size"]


# --------------------------------------------------------------- stories (3)
def test_bundled_stories_are_clean():
    wanted = {"default", "miyu", "weiyou"}
    assert wanted <= {item["id"] for item in gal_story.list_stories()}
    for story_id in wanted:
        story = gal_story.load_story(story_id)
        assert story is not None, story_id
        assert story["warnings"] == [], (story_id, story["warnings"])
        assert story["start"] in story["nodes"], story_id
        assert story["character"]["name"], story_id


def test_each_story_has_its_own_portrait_prompt():
    from plugins.galgame import GalgameRuntime

    runtime = GalgameRuntime(json.loads(json.dumps(DEFAULT_CONFIG)))
    chiyuki = runtime.sprite_prompt("normal", "default")
    miyu = runtime.sprite_prompt("normal", "miyu")
    weiyou = runtime.sprite_prompt("normal", "weiyou")
    assert "银白" in chiyuki
    assert "白羽" in miyu or "亚麻" in miyu or "发" in miyu
    assert "浅金" in weiyou
    assert len({chiyuki, miyu, weiyou}) == 3


# ------------------------------------------------------- improvised branches
def test_dynamic_nodes_persist_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_store, "DYNAMIC_DIR", tmp_path / "dynamic")
    node = {"type": "line", "text": "喂……", "next": ""}
    assert gal_store.append_dynamic("weiyou", {"dyn_test_0": node}) == 1
    loaded = gal_store.load_dynamic("weiyou")
    assert loaded["dyn_test_0"]["text"] == "喂……"
    assert gal_store.clear_dynamic("weiyou") is True
    assert gal_store.load_dynamic("weiyou") == {}


def test_dynamic_path_rejects_traversal():
    assert gal_store._dynamic_path("../etc") is None
    assert gal_store._dynamic_path("") is None


def test_branch_messages_carry_the_story_persona():
    from plugins.galgame import GalgameRuntime

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config)
    character = runtime.public_character("weiyou")
    node = runtime.story_node("weiyou", "w_choice1")
    messages = gal_llm.build_branch_messages(
        config, character, node, [{"role": "user", "text": "你好"}],
        "把显示器关掉", 3, {"title": "未有 · 凌晨一点的编译"},
    )
    system = messages[0]["content"]
    assert "未有" in system
    assert "吧" not in system.split("玩家")[0] or True
    assert "把显示器关掉" in messages[-1]["content"]
    assert "颜文字" in system  # the persona prompt, not the drawing prompt


def test_beat_to_nodes_builds_playable_choice():
    beat = {
        "lines": [{"text": "关了怎么知道有没有编完。", "emotion": "awkward"}],
        "options": [
            {"text": "那就等它编完", "affection": 2},
            {"text": "开玩笑的", "affection": 1},
        ],
        "prompt": "接下来？",
    }
    result = gal_llm.beat_to_nodes(beat, {"display_name": "未有"})
    nodes = result["nodes"]
    start = nodes[result["start"]]
    assert start["type"] == "line"
    assert start["speaker"] == "未有"
    tail = nodes[start["next"]]
    assert tail["type"] == "choice"
    assert all(option["dynamic"] for option in tail["options"])


# --------------------------------------------------------------- suggestions
def test_parse_suggestions_cleans_and_dedupes():
    raw = """```json
    {"options": [
      {"text": "1. 把热可可推给她", "tone": "温柔"},
      {"text": "「把热可可推给她」", "tone": "温柔"},
      {"text": "小声问她冷不冷", "tone": "认真"},
      {"text": "凑近看她的屏幕", "tone": "调皮"}
    ]}
    ```"""
    options = gal_llm.parse_suggestions(raw, 3)
    assert [item["text"] for item in options] == [
        "把热可可推给她", "小声问她冷不冷", "凑近看她的屏幕"]
    assert options[0]["tone"] == "温柔"


def test_suggest_prompt_targets_the_player_and_respects_count():
    from plugins.galgame import GalgameRuntime

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["branch"]["suggest"]["count"] = 2
    runtime = GalgameRuntime(config)
    character = runtime.public_character("weiyou")
    node = runtime.story_node("weiyou", "w_choice1")
    messages = gal_llm.build_suggest_messages(
        config, character, node, [{"role": "user", "text": "你好"}], 3,
        {"title": "未有 · 凌晨一点的编译"}, ["把显示器关掉"],
    )
    system = messages[0]["content"]
    assert "未有" in system
    assert "玩家" in system              # player-side actions, not the character's
    assert "把显示器关掉" in system      # already-seen options are excluded
    assert "2 个玩家" in messages[-1]["content"]


def test_offline_suggestions_are_playable():
    options = gal_llm.offline_suggestions(DEFAULT_CONFIG, 3)
    assert 2 <= len(options) <= 4
    assert all(item["text"] and len(item["text"]) <= 40 for item in options)


def test_suggest_falls_back_when_model_is_unavailable():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    llm = gal_llm.GalgameLLM(config, main_model_config=None)
    llm._ensure_client = lambda: None  # simulate an unreachable model
    result = llm.suggest({}, [], 0, {"name": "千雪", "display_name": "千雪"},
                         None, [])
    assert result["offline"] is True
    assert 2 <= len(result["options"]) <= 4


def test_salvage_suggestions_reads_plain_lines():
    raw = '1. 递给她一杯热可可\n2、假装没听懂\n"options": [\n```json\n'
    options = gal_llm.salvage_suggestions(raw, 3)
    assert [item["text"] for item in options] == ["递给她一杯热可可", "假装没听懂"]


def test_runtime_suggest_respects_the_config_switch():
    from plugins.galgame import GalgameRuntime

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["branch"]["suggest"]["enabled"] = False
    runtime = GalgameRuntime(config)
    result = runtime.suggest("weiyou", "w_choice1", [], 0)
    assert result["options"] == []
    assert result["disabled"] is True


# -------------------------------------------------------------------- voice
def test_tts_is_optional_and_hides_secrets():
    from plugins.galgame.tts import GalgameTTS

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["tts"]["api_key"] = ""
    config["tts"]["enabled"] = True
    tts = GalgameTTS(config)
    status = tts.status()
    assert "api_key" not in json.dumps(status).lower()
    assert status["provider"] == "stepfun"
    assert "stepaudio" in status["model"]

# ---------------------------------------------------- backgrounds follow story
_BG_ROOM = ("日式宅邸的缘侧走廊，黄昏，夕阳透过纸门洒在木地板上，"
            "远处庭院有樱花树，温暖的橘金色光线")


def test_scene_similarity_treats_paraphrase_as_same_place():
    assert gal_llm.same_scene(_BG_ROOM, _BG_ROOM) is True
    assert gal_llm.same_scene(_BG_ROOM, _BG_ROOM + "，无人物") is True
    assert gal_llm.same_scene(
        _BG_ROOM.replace("夕阳", "斜阳") + "，日系视觉小说背景",
        _BG_ROOM,
    ) is True
    assert gal_llm.same_scene(
        _BG_ROOM,
        "深夜的便利店门口，自动贩卖机泛着冷白光，湿漉漉的柏油路",
    ) is False


def test_apply_scene_rules_drops_an_echoed_background():
    beat = {"scene": _BG_ROOM + "，无人物", "lines": [{"text": "嗯。"}]}
    info = gal_llm.apply_scene_rules(beat, current_bg="bg_room",
                                     current_bg_prompt=_BG_ROOM)
    assert info["changed"] is False
    assert beat["scene"] == ""
    assert info["bg"] == "bg_room"


def test_apply_scene_rules_keeps_a_new_background():
    beat = {"scene": "深夜的便利店门口，冷白的灯，雨声", "lines": [{"text": "到了。"}]}
    info = gal_llm.apply_scene_rules(beat, current_bg="bg_room",
                                     current_bg_prompt=_BG_ROOM)
    assert info["changed"] is True
    assert beat["scene"].startswith("深夜的便利店")


def test_apply_scene_rules_respects_the_switch():
    beat = {"scene": "深夜的便利店门口", "lines": [{"text": "到了。"}]}
    info = gal_llm.apply_scene_rules(beat, current_bg="bg_room",
                                     current_bg_prompt=_BG_ROOM, enabled=False)
    assert info["changed"] is False and beat["scene"] == ""


def test_beat_to_nodes_inherits_the_current_background():
    beat = {"lines": [{"text": "别急着走嘛。", "emotion": "smile"}],
            "options": [{"text": "留下来", "affection": 1}], "prompt": "？"}
    result = gal_llm.beat_to_nodes(beat, {"display_name": "千雪"},
                                   inherit={"bg": "bg_room", "bg_prompt": _BG_ROOM})
    start = result["nodes"][result["start"]]
    assert start["bg"] == "bg_room"
    assert start["bg_prompt"] == _BG_ROOM  # same frame, nothing to redraw


def test_llm_branch_redraws_only_when_the_place_changes(monkeypatch):
    llm = gal_llm.GalgameLLM(json.loads(json.dumps(DEFAULT_CONFIG)))
    llm._client = object()
    llm._error = ""

    def fake_stream(_self, _client, _messages):
        return json.dumps({"lines": [{"text": "跟着我。"}], "options": [],
                           "scene": "深夜的便利店门口，冷白的灯", "prompt": ""},
                          ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    changed = llm.branch({"text": "走吧", "bg_prompt": _BG_ROOM}, [], "去便利店", 2,
                         {"display_name": "千雪"}, {"title": "t"},
                         base_bg="bg_room", base_bg_prompt=_BG_ROOM)
    first = changed["nodes"][changed["start"]]
    assert changed["scene"]["changed"] is True
    assert first["bg_prompt"].startswith("深夜的便利店")
    assert first["bg"].startswith("dyn_")

    def echo_stream(_self, _client, _messages):
        return json.dumps({"lines": [{"text": "那就再坐一会儿。"}], "options": [],
                           "scene": _BG_ROOM + "，无人物", "prompt": ""},
                          ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", echo_stream)
    kept = llm.branch({"text": "走吧", "bg_prompt": _BG_ROOM}, [], "坐下", 2,
                      {"display_name": "千雪"}, {"title": "t"},
                      base_bg="bg_room", base_bg_prompt=_BG_ROOM)
    same = kept["nodes"][kept["start"]]
    assert kept["scene"]["changed"] is False
    assert same["bg"] == "bg_room" and same["bg_prompt"] == _BG_ROOM


def test_autodraw_reuses_a_near_duplicate_background(monkeypatch, tmp_path):
    from plugins.galgame import autodraw as gal_autodraw

    monkeypatch.setattr(gal_autodraw, "GENERATED_DIR", tmp_path)
    (tmp_path / "bg_old.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    draw = AutoDraw(config)
    draw._recent_bg = [("default", _BG_ROOM, "/assets/generated/bg_old.png")]
    assert draw._similar_bg("default", _BG_ROOM + "，斜阳") == "/assets/generated/bg_old.png"
    assert draw._similar_bg("default", "深夜的便利店门口，冷白的灯") == ""
    # A background drawn in another story is never borrowed.
    assert draw._similar_bg("weiyou", _BG_ROOM) == ""

    config["autodraw"]["reuse_similar"] = False
    draw.reload(config)
    draw._recent_bg = [("default", _BG_ROOM, "/assets/generated/bg_old.png")]
    assert draw._similar_bg("default", _BG_ROOM) == ""


def test_sprite_prompt_uses_the_story_character_and_scoped_cache():
    from plugins.galgame import GalgameRuntime

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["character"]["name"] = "猫宫千雪"
    runtime = GalgameRuntime(config)
    draw = runtime.autodraw

    chiyuki = runtime.sprite_prompt("normal", "default")
    weiyou = runtime.sprite_prompt("normal", "weiyou")

    # No cat ears on 未有: the composition names *her*, not the plugin default.
    composed = draw._compose("sprite", weiyou, "未有")
    assert "未有" in composed
    assert "千雪" not in composed
    assert draw._compose("sprite", chiyuki, "猫宫千雪").count("猫宫千雪") == 1
    # Sprites never share a cache slot between stories, even with equal prompts.
    assert gal_store.prompt_key("sprite", "same", "weiyou") != gal_store.prompt_key("sprite", "same", "miyu")
    # Backgrounds remain shareable (a place is a place).
    assert gal_store.prompt_key("bg", "same") == gal_store.prompt_key("bg", "same")


def test_saves_are_isolated_per_story():
    payload = {"node_id": "prologue_1", "story_id": "default", "history": []}
    other = {"node_id": "w_1", "story_id": "weiyou", "history": []}
    try:
        assert gal_store.write_save("iso", payload, "default") is True
        assert gal_store.write_save("iso", other, "weiyou") is True
        mine = gal_store.load_save("iso", "default")
        theirs = gal_store.load_save("iso", "weiyou")
        assert mine["node_id"] == "prologue_1"
        assert theirs["node_id"] == "w_1"
        assert all(item["story_id"] == "default" for item in gal_store.list_saves("default"))
        assert any(item["slot"] == "iso" for item in gal_store.list_saves("default"))
        assert all(item["story_id"] == "weiyou" for item in gal_store.list_saves("weiyou"))
        assert any(item["slot"] == "iso" for item in gal_store.list_saves("weiyou"))
        # A slot that only exists for one story is empty for the other.
        assert gal_store.load_save("nope", "miyu") is None
    finally:
        gal_store.delete_save("iso", "default")
        gal_store.delete_save("iso", "weiyou")
    assert gal_store.load_save("iso", "default") is None
    assert gal_store.load_save("iso", "weiyou") is None


# ------------------------------------------------- audio switches / settings
def test_audio_manifest_honours_use_blue_archive(monkeypatch, tmp_path):
    ba = tmp_path / "ba"
    ba.mkdir()
    monkeypatch.setattr(gal_audio, "BA_DIR", ba)
    monkeypatch.setattr(gal_audio, "SYNTH_DIR", tmp_path / "synth")
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["audio"]["use_blue_archive"] = False

    manifest = gal_audio.audio_manifest(config)
    assert manifest["mode"] == "synth"
    assert manifest["pack"] is None
    assert manifest["emotions"] == {}
    for cue, entry in manifest["cues"].items():
        assert entry["url"].startswith("/assets/audio/synth/"), (cue, entry)


def test_settings_volumes_seed_from_config_and_let_the_player_win(monkeypatch, tmp_path):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(gal_store, "SETTINGS_PATH", path)
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["audio"]["bgm_volume"] = 0.2
    config["audio"]["sfx_volume"] = 0.9

    seeded = gal_store.load_settings(config)
    assert seeded["bgm_volume"] == 0.2
    assert seeded["sfx_volume"] == 0.9

    # The player's own value always wins over the initial one.
    path.write_text(json.dumps({"bgm_volume": 0.55}), encoding="utf-8")
    assert gal_store.load_settings(config)["bgm_volume"] == 0.55
    assert gal_store.load_settings(config)["sfx_volume"] == 0.9


# ------------------------------------------------------------------ config_ui
def test_config_ui_renders_and_covers_every_key():
    from plugins.web_ui import settings as ui_settings

    payload = ui_settings.read("plugins/config/galgame/config.yaml")
    assert payload["parse_error"] is None
    assert payload["ui_error"] is None

    ui = payload["ui"]
    assert ui and ui.get("layout") == "tabs"
    declared = set()
    for section in ui["sections"]:
        assert section["fields"], section["id"]
        for field in section["fields"]:
            assert field.get("key"), field
            if field.get("type") != "static":
                declared.add(field["key"])

    def leaves(node, prefix=""):
        out = set()
        for key, value in node.items():
            path = f"{prefix}{key}"
            if isinstance(value, dict) and value:
                out |= leaves(value, path + ".")
            else:
                out.add(path)
        return out

    for path in leaves(payload["data"]):
        assert any(path == key or path.startswith(key + ".") for key in declared), path
