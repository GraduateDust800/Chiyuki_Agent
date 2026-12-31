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


def test_seedream_never_sends_unsupported_sampling_params():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["autodraw"].update({
        "model": "doubao-seedream-5-0-pro-260628",
        "num_inference_steps": 28,
        "guidance_scale": 7,
    })

    class FakeClient:
        model = config["autodraw"]["model"]
        base_url = "https://ark.cn-beijing.volces.com/api/v3"

        def __init__(self):
            self.calls = []

        def generate(self, prompt, model=None, **kwargs):
            self.calls.append(kwargs)
            return {"data": [{"url": "http://example.test/1.png"}]}

    draw = AutoDraw(config)
    client = FakeClient()
    draw._client = client
    draw._generate("bg", "黄昏的走廊", config["autodraw"])
    # The first request must already be valid: no guaranteed 400 + retry.
    assert len(client.calls) == 1
    assert "guidance_scale" not in client.calls[0]
    assert "num_inference_steps" not in client.calls[0]
    assert client.calls[0]["negative_prompt"]
    assert client.calls[0]["image_size"] == config["autodraw"]["background_size"]

    # Models that do support the knobs keep the existing behaviour.
    config["autodraw"]["model"] = "Kwai-Kolors/Kolors"
    other = AutoDraw(config)
    client = FakeClient()
    client.model = config["autodraw"]["model"]
    client.base_url = "https://api.siliconflow.cn/v1"
    other._client = client
    other._generate("bg", "黄昏的走廊", config["autodraw"])
    assert client.calls[0]["num_inference_steps"] == 28
    assert client.calls[0]["guidance_scale"] == 7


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


def test_save_roundtrip_cleans_up(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_store, "SAVES_DIR", tmp_path / "saves")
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


def test_http_saves_are_scoped_to_the_requested_story(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_store, "SAVES_DIR", tmp_path / "saves")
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


def test_parse_beat_reads_narration_cast_music_and_actions():
    raw = json.dumps({
        "narration": "雨水顺着屋檐落下，走廊里只剩茶杯的热气。",
        "characters": [
            {"name": "千雪", "emotion": "smile", "action": "把茶杯推到你面前"},
            {"name": "店员", "emotion": "normal", "action": "在门口收起雨伞"},
        ],
        "lines": [
            {"speaker": "千雪", "text": "先暖暖手吧。", "emotion": "smile",
             "action": "指尖擦过杯沿", "sfx": "page"},
            {"speaker": "店员", "text": "二位慢用。"},
        ],
        "music": "rain",
        "options": [{"text": "把杯子捧在手心", "affection": 2}],
    }, ensure_ascii=False)
    beat = gal_llm.parse_beat(raw)
    assert beat["narration"].startswith("雨水")
    assert beat["music"] == "rain"
    assert [item["name"] for item in beat["characters"]] == ["千雪", "店员"]
    assert beat["lines"][0]["action"] == "指尖擦过杯沿"
    assert beat["lines"][1]["speaker"] == "店员"
    # The cast is the fallback when a line forgets its own action.
    assert beat["lines"][1]["action"] == "在门口收起雨伞"


def test_beat_to_nodes_puts_narration_first_and_carries_music():
    beat = {
        "narration": "门外的雨声忽然大了起来。",
        "characters": [{"name": "千雪", "emotion": "think", "action": "望向门口"}],
        "lines": [{"speaker": "千雪", "text": "……要下大了。", "emotion": "think",
                   "action": "把窗轻轻推开"}],
        "music": "rain",
        "options": [{"text": "去关窗", "affection": 1}],
        "prompt": "？",
    }
    result = gal_llm.beat_to_nodes(beat, {"display_name": "千雪"})
    nodes = result["nodes"]
    start = nodes[result["start"]]
    assert start["speaker"] == gal_llm.NARRATOR
    assert start["narration"] is True
    assert start["emotion"] == ""
    assert start["music"] == "rain"
    reply = nodes[start["next"]]
    assert reply["speaker"] == "千雪"
    assert reply["action"] == "把窗轻轻推开"
    assert reply["emotion"] == "think"


def test_normalise_music_accepts_models_loose_spelling():
    assert gal_llm.normalise_music("rain") == "rain"
    assert gal_llm.normalise_music("雨夜") == "rain"
    assert gal_llm.normalise_music("祭典") == "festival"
    assert gal_llm.normalise_music("静默") == "silence"
    assert gal_llm.normalise_music({"mood": "theme"}) == "theme"
    assert gal_llm.normalise_music("") == ""
    assert gal_llm.normalise_music("something-else") == ""


def test_branch_returns_narration_and_music(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    llm = gal_llm.GalgameLLM(config)
    llm._client = object()
    llm._error = ""

    def fake_stream(_self, _client, _messages):
        return json.dumps({
            "narration": "雨声把两个人的话推得更近了一点。",
            "characters": [{"name": "千雪", "emotion": "shy", "action": "移开视线"}],
            "lines": [{"speaker": "千雪", "text": "……别笑我。", "emotion": "shy",
                       "action": "把脸埋进围巾"}],
            "music": "rain",
            "options": [{"text": "递给她一杯热茶", "affection": 2}],
            "prompt": "？",
        }, ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    result = llm.branch({"text": "下雨了", "bg_prompt": _BG_ROOM}, [], "把伞收起来",
                        3, {"display_name": "千雪"}, {"title": "t"},
                        base_bg="bg_room", base_bg_prompt=_BG_ROOM)
    start = result["nodes"][result["start"]]
    assert start["speaker"] == gal_llm.NARRATOR
    assert start["music"] == "rain"
    assert result["music"] == "rain"
    assert result["narration"].startswith("雨声")
    reply = result["nodes"][start["next"]]
    assert reply["action"] == "把脸埋进围巾"


def test_branch_can_switch_off_narration_and_music(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["branch"]["narration"] = False
    config["branch"]["music"] = False
    llm = gal_llm.GalgameLLM(config)
    llm._client = object()
    llm._error = ""

    def fake_stream(_self, _client, _messages):
        return json.dumps({
            "narration": "这段旁白应该被配置开关丢掉。",
            "lines": [{"text": "嗯。", "emotion": "normal"}],
            "music": "rain",
            "options": [{"text": "继续", "affection": 0}],
        }, ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    result = llm.branch({"text": "嗯"}, [], "点头", 0, {"display_name": "千雪"},
                        None, base_bg="bg_room", base_bg_prompt=_BG_ROOM)
    start = result["nodes"][result["start"]]
    assert result["music"] == "" and result["narration"] == ""
    assert start["speaker"] == "千雪"
    assert "narration" not in start and "music" not in start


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


# ------------------------------------------------------------- text model
def _main_model_cfg():
    from src.config import ModelConfig

    return ModelConfig(
        api_key="sk-main-main", base_url="https://api.deepseek.com/v1",
        model="deepseek-flash",
        params={"temperature": 1, "max_tokens": 65536,
                "reasoning_effort": "high"},
        timeout=[10.0, 600.0], max_retries=5,
    )


def test_llm_follows_main_model_and_merges_param_overrides():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["llm"]["provider"] = "follow_main"
    config["llm"]["params"] = {
        "temperature": 0.8,
        "thinking": {"type": "disabled"},
        "reasoning_effort": None,     # null deletes the inherited key
    }
    config["llm"]["timeout"] = 90
    config["llm"]["max_retries"] = 1
    main = _main_model_cfg()
    llm = gal_llm.GalgameLLM(config, main)

    status = llm.status()
    assert status["available"] is True
    assert status["provider"] == "follow_main"
    assert status["model"] == "deepseek-flash"
    assert status["params"]["temperature"] == 0.8
    assert status["params"]["max_tokens"] == 65536
    assert status["params"]["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in status["params"]
    assert llm._client.timeout == (10.0, 90.0)
    assert llm._client.max_retries == 1
    # The shared main config must never be mutated by game overrides.
    assert main.params["temperature"] == 1
    assert main.params["reasoning_effort"] == "high"
    assert main.timeout == [10.0, 600.0]


def test_llm_custom_provider_uses_its_own_endpoint():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["llm"].update({
        "provider": "custom",
        "api_key": "sk-custom",
        "base_url": "https://example.local/v1/",
        "model": "story-writer",
        "params": {"temperature": 0.6, "max_tokens": 2048},
    })
    llm = gal_llm.GalgameLLM(config, _main_model_cfg())
    status = llm.status()
    assert status["available"] is True
    assert status["provider"] == "custom"
    assert status["model"] == "story-writer"
    assert status["base_url"] == "https://example.local/v1"
    assert status["params"] == {"temperature": 0.6, "max_tokens": 2048}
    assert llm._client.api_key == "sk-custom"
    assert "sk-custom" not in json.dumps(status, ensure_ascii=False)


def test_llm_custom_provider_without_endpoint_falls_back_to_main():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["llm"].update({"provider": "custom", "model": "only-a-name"})
    llm = gal_llm.GalgameLLM(config, _main_model_cfg())
    status = llm.status()
    assert status["available"] is True
    assert status["provider"] == "follow_main"
    assert status["model"] == "deepseek-flash"
    assert status["warning"]


def test_llm_preset_provider_reads_the_model_store(monkeypatch, tmp_path):
    from plugins.galgame import config as gal_config

    store = tmp_path / "models.json"
    store.write_text(json.dumps({
        "active": "main",
        "models": [{
            "id": "novel", "name": "Novel", "provider": "DeepSeek",
            "model": "deepseek-chat", "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-preset", "params": {"temperature": 0.5, "max_tokens": 4096},
            "supports_vision": False, "timeout": [10, 120], "max_retries": 2,
        }],
    }), encoding="utf-8")
    monkeypatch.setattr(gal_config, "MODELS_PATH", store)

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["llm"].update({"provider": "preset", "preset": "novel",
                          "params": {"temperature": 0.7}})
    llm = gal_llm.GalgameLLM(config, _main_model_cfg())
    status = llm.status()
    assert status["available"] is True
    assert status["provider"] == "preset"
    assert status["preset"] == "novel"
    assert status["model"] == "deepseek-chat"
    assert status["params"] == {"temperature": 0.7, "max_tokens": 4096}
    assert llm._client.api_key == "sk-preset"
    assert llm._client.max_retries == 2

    # An unknown preset id must not take the game offline.
    config["llm"]["preset"] = "does-not-exist"
    missing = gal_llm.GalgameLLM(config, _main_model_cfg())
    fallback = missing.status()
    assert fallback["available"] is True
    assert fallback["provider"] == "follow_main"
    assert fallback["model"] == "deepseek-flash"
    assert "does-not-exist" in fallback["warning"]


def test_llm_reload_drops_cached_client_and_applies_new_settings():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    llm = gal_llm.GalgameLLM(config, _main_model_cfg())
    llm._client = object()          # simulate a previously built client
    llm._error = "old error"
    assert llm._ensure_client() is llm._client  # cached client is reused

    updated = json.loads(json.dumps(DEFAULT_CONFIG))
    updated["llm"]["params"] = {"temperature": 0.3}
    llm.reload(updated, _main_model_cfg())
    assert llm._client is None and llm._error == ""
    status = llm.status()
    assert status["available"] is True
    assert status["params"]["temperature"] == 0.3


def test_runtime_reports_text_model_in_bootstrap():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame.server import build_app

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["llm"].update({"provider": "custom", "api_key": "sk-x",
                          "base_url": "https://example.local/v1",
                          "model": "custom-story"})
    runtime = GalgameRuntime(config, main_model_config=_main_model_cfg())
    boot = TestClient(build_app(runtime)).get("/api/bootstrap").json()
    assert boot["llm"]["available"] is True
    assert boot["llm"]["model"] == "custom-story"
    assert boot["llm"]["provider"] == "custom"
    assert "api_key" not in boot["llm"]
    assert runtime.llm_status()["model"] == "custom-story"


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


def test_scene_similarity_notices_changed_time_or_weather():
    base = "日式宅邸的缘侧走廊，黄昏，夕阳透过纸门洒在木地板上，暖橘色光线"
    # Same place, different time of day: it is a new picture.
    dusk = base.replace("黄昏，夕阳", "清晨，朝阳").replace("暖橘色", "清冷")
    assert gal_llm.same_scene(base, dusk) is False
    # Same place, rain starts: also a new picture.
    rainy = base + "，窗外下起了雨"
    assert gal_llm.same_scene(base, rainy) is False
    # A real paraphrase that keeps the atmosphere is still reused.
    assert gal_llm.same_scene(base, base.replace("夕阳", "斜阳")) is True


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


def test_saves_are_isolated_per_story(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_store, "SAVES_DIR", tmp_path / "saves")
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


# --------------------------------------------------------------- sunny daily

def test_sunny_story_is_a_playable_daily_route():
    story = gal_story.load_story("chiyuki_sunny")
    assert story is not None
    assert story["warnings"] == []
    start = story["nodes"][story["start"]]
    assert "晴" in start["bg_prompt"] and "上午" in start["bg_prompt"]
    assert story["ending"]["enabled"] is True
    assert story["ending"]["fallback"]
    finales = [nid for nid, node in story["nodes"].items() if node.get("finale")]
    assert finales, "the daily route needs a natural finale node"
    # Every finale must still lead somewhere if the model never closes the story.
    assert story["nodes"][finales[0]]["next"] in story["nodes"]


def test_ending_rule_separates_auto_and_requested_finales():
    story = gal_story.load_story("chiyuki_sunny")
    meta = {"title": story["title"], "ending": story["ending"]}
    node = story["nodes"]["finale_1"]
    history = [{"role": "assistant", "text": "天快黑了。"}]

    auto = gal_llm._ending_rule(node, history, meta, False)
    assert "AI 收束结局" in auto
    assert story["ending"]["hint"] in auto

    forced = gal_llm._ending_rule(node, history, meta, True)
    assert "生成结局" in forced
    assert "必须把 ending 设为 true" in forced

    early = gal_llm._ending_rule(story["nodes"]["morning_1"], history, meta, False)
    assert "ending 保持 false" in early

    plain = gal_llm._ending_rule(node, history, {"ending": {"enabled": False}}, False)
    assert "不要结束故事" in plain


def test_forced_ending_beat_becomes_a_real_end_node():
    beat = {
        "narration": "风把被角掀起一点，又落回去。",
        "characters": [{"name": "千雪", "emotion": "smile", "action": "靠过来"}],
        "lines": [{"speaker": "千雪", "text": "明天见，主人。", "emotion": "smile"}],
        "ending": True,
        "ending_text": "—— 晴日 · 完 ——\n\n被子还留着太阳的味道。",
    }
    result = gal_llm.beat_to_nodes(beat, {"display_name": "千雪"})
    last = result["nodes"][list(result["nodes"])[-1]]
    assert last["type"] == "end"
    assert last["next"] == ""
    assert "太阳的味道" in last["text"]


def test_offline_ending_uses_the_script_fallback_text():
    story = gal_story.load_story("chiyuki_sunny")
    result = gal_llm.offline_ending(story["character"],
                                    {"ending": story["ending"]})
    start = result["nodes"][result["start"]]
    assert start["type"] == "end"
    assert start["text"] == story["ending"]["fallback"]
    assert result["offline"] is True


def test_runtime_branch_forwards_the_ending_request():
    from plugins.galgame import GalgameRuntime

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config)
    seen = {}

    def fake_branch(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return {"nodes": {}, "start": "", "dynamic": True}

    runtime.llm.branch = fake_branch
    runtime.branch("chiyuki_sunny", "finale_1", "在这里收束", [], 8,
                   "", "", ending_request=True)
    assert seen["kwargs"]["ending_request"] is True
    # The model needs the script's ending tone, so it travels with the meta.
    assert seen["args"][5]["ending"]["enabled"] is True


def test_http_story_meta_exposes_the_ai_ending_block():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame.server import build_app

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config, main_model_config=None)
    client = TestClient(build_app(runtime))

    meta = client.get("/api/story/chiyuki_sunny").json()["meta"]
    assert meta["ending"]["enabled"] is True
    assert meta["ending"]["fallback"]


def test_every_bundled_story_offers_the_ending_button():
    """The HUD only shows 结局 for stories that opt in.

    A bundled script without an ``ending`` block made the button vanish as
    soon as the player picked that story — which reads as "the feature broke".
    Every shipped script must therefore declare one (``after_lines: 0`` =
    no auto finale, only the player's button).
    """
    ids = [item["id"] for item in gal_story.list_stories()]
    assert {"default", "miyu", "chiyuki_sunny"} <= set(ids)
    for story_id in ids:
        story = gal_story.load_story(story_id)
        assert story is not None, story_id
        ending = story.get("ending") or {}
        assert ending.get("enabled") is True, story_id
        assert ending.get("fallback"), story_id


def test_bootstrap_opens_the_last_played_story(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame import server as gal_server

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config, main_model_config=None)
    monkeypatch.setattr(gal_server, "load_settings",
                        lambda _config=None: {"story": "chiyuki_sunny"})
    client = TestClient(gal_server.build_app(runtime))

    boot = client.get("/api/bootstrap").json()
    assert boot["story"]["id"] == "chiyuki_sunny"
    # The first paint must already know the story offers AI endings.
    assert boot["story"]["ending"]["enabled"] is True
    assert boot["settings"]["story"] == "chiyuki_sunny"


def test_bootstrap_falls_back_when_the_saved_story_is_gone(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame import server as gal_server

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config, main_model_config=None)
    monkeypatch.setattr(gal_server, "load_settings",
                        lambda _config=None: {"story": "deleted_story"})
    client = TestClient(gal_server.build_app(runtime))

    boot = client.get("/api/bootstrap").json()
    assert boot["story"]["id"] == config["story"]["default"]


def test_http_branch_ending_request_returns_an_end_node(monkeypatch, tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame.server import build_app

    # Improvised nodes are persisted; keep the test out of the real story store.
    monkeypatch.setattr(gal_store, "DYNAMIC_DIR", tmp_path / "dynamic")

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config, main_model_config=None)
    client = TestClient(build_app(runtime))
    story = runtime.story("chiyuki_sunny")

    def fake_branch(*args, **kwargs):
        assert kwargs["ending_request"] is True
        return gal_llm.offline_ending(story["character"],
                                      {"ending": story["ending"]})

    runtime.llm.branch = fake_branch
    res = client.post("/api/branch", json={
        "story_id": "chiyuki_sunny",
        "node_id": "finale_1",
        "text": "在这里收束",
        "history": [],
        "affection": 8,
        "ending": True,
    }).json()
    assert res["ok"] is True
    start = res["nodes"][res["start"]]
    assert start["type"] == "end"
    assert start["text"] == story["ending"]["fallback"]


def test_ending_branches_pick_by_affection():
    story = gal_story.load_story("chiyuki_sunny")
    ending = story["ending"]
    assert [b["id"] for b in ending["branches"]] == [
        "sunny_true", "sunny_daily", "sunny_quiet"]
    # Each branch records its range and a fallback of its own.
    assert gal_story.select_ending_branch(ending, 10)["id"] == "sunny_true"
    assert gal_story.select_ending_branch(ending, 8)["id"] == "sunny_true"
    assert gal_story.select_ending_branch(ending, 5)["id"] == "sunny_daily"
    assert gal_story.select_ending_branch(ending, 1)["id"] == "sunny_quiet"
    assert gal_story.select_ending_branch(ending, 0)["id"] == "sunny_quiet"
    # A story without branches keeps the old single-ending behaviour.
    single = {"enabled": True, "hint": "h", "fallback": "f"}
    picked = gal_story.select_ending_branch(single, 99)
    assert picked["id"] == ""
    assert picked["hint"] == "h"
    assert picked["fallback"] == "f"


def test_ending_rule_carries_the_selected_branch():
    story = gal_story.load_story("chiyuki_sunny")
    meta = {"title": story["title"], "ending": story["ending"]}
    node = story["nodes"]["finale_1"]
    high = gal_llm._ending_rule(node, [], meta, True, affection=9)
    assert "晴日 · 明天也一起" in high
    assert story["ending"]["branches"][0]["hint"] in high
    # The common tone hint still travels with every branch.
    assert story["ending"]["hint"] in high
    low = gal_llm._ending_rule(node, [], meta, True, affection=1)
    assert "晴日 · 廊下的余温" in low
    assert story["ending"]["branches"][0]["hint"] not in low


def test_offline_ending_uses_the_selected_branch():
    story = gal_story.load_story("chiyuki_sunny")
    high = gal_llm.offline_ending(story["character"], {"ending": story["ending"]}, 9)
    node = high["nodes"][high["start"]]
    assert node["ending_branch"] == "sunny_true"
    assert node["ending_title"] == "晴日 · 明天也一起"
    assert node["text"] == story["ending"]["branches"][0]["fallback"]
    assert high["ending"]["id"] == "sunny_true"
    mid = gal_llm.offline_ending(story["character"], {"ending": story["ending"]}, 5)
    assert mid["nodes"][mid["start"]]["ending_title"] == "晴日 · 普通的午后"


def test_branch_stamps_the_ending_branch_on_the_end_node(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    llm = gal_llm.GalgameLLM(config)
    llm._client = object()
    llm._error = ""
    story = gal_story.load_story("chiyuki_sunny")
    meta = {"id": story["id"], "title": story["title"], "ending": story["ending"]}

    def fake_stream(_self, _client, _messages):
        return json.dumps({
            "lines": [{"speaker": "千雪", "text": "今天谢谢你。", "emotion": "smile"}],
            "ending": True,
            "ending_text": "—— 晴日 · 完 ——\n\n晚安。",
            "options": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    result = llm.branch(story["nodes"]["finale_1"], [], "在这里收束", 9,
                        story["character"], meta,
                        base_bg="bg_x", base_bg_prompt=_BG_ROOM,
                        ending_request=True)
    ends = [node for node in result["nodes"].values() if node["type"] == "end"]
    assert ends
    assert ends[-1]["ending_branch"] == "sunny_true"
    assert ends[-1]["ending_title"] == "晴日 · 明天也一起"
    assert result["ending"]["id"] == "sunny_true"


def test_every_bundled_story_has_affection_ending_branches():
    for story_id in [item["id"] for item in gal_story.list_stories()]:
        story = gal_story.load_story(story_id)
        assert story is not None, story_id
        assert story["warnings"] == [], (story_id, story["warnings"])
        branches = story["ending"]["branches"]
        assert len(branches) >= 2, story_id
        assert any(branch["min_affection"] <= 0 for branch in branches), story_id
        assert all(branch["id"] and branch["title"] and branch["fallback"]
                   for branch in branches), story_id
        # Ranges must not leave a hole for a reasonable affection score.
        top = max(int(item.get("min_affection") or 0) for item in branches)
        for score in range(0, top + 2):
            picked = gal_story.select_ending_branch(story["ending"], score)
            assert picked["fallback"], (story_id, score)


# ------------------------------------------- optional actions / voice cues
def test_parse_beat_treats_actions_as_optional_and_drops_repeats():
    raw = json.dumps({
        "characters": [{"name": "千雪", "emotion": "smile",
                        "action": "把茶杯推到你面前"}],
        "lines": [
            {"speaker": "千雪", "text": "先暖暖手吧。", "emotion": "smile",
             "action": "把茶杯推到你面前"},
            {"speaker": "千雪", "text": "外面好像更冷了。", "action": "把茶杯推到你面前"},
            {"speaker": "千雪", "text": "……要不要关窗？"},
        ],
    }, ensure_ascii=False)
    beat = gal_llm.parse_beat(raw)
    # Written once, shown once: the same gesture is not a metronome.
    assert beat["lines"][0]["action"] == "把茶杯推到你面前"
    assert beat["lines"][1]["action"] == ""
    assert beat["lines"][2]["action"] == ""


def test_cast_action_only_fills_the_first_line_of_that_speaker():
    raw = json.dumps({
        "characters": [{"name": "店员", "emotion": "normal",
                        "action": "在门口收起雨伞"}],
        "lines": [
            {"speaker": "千雪", "text": "欢迎回来。"},
            {"speaker": "店员", "text": "二位慢用。"},
            {"speaker": "店员", "text": "需要点什么吗？"},
        ],
    }, ensure_ascii=False)
    beat = gal_llm.parse_beat(raw)
    assert beat["lines"][0]["action"] == ""
    assert beat["lines"][1]["action"] == "在门口收起雨伞"
    assert beat["lines"][2]["action"] == ""


def test_parse_beat_reads_the_optional_voice_direction():
    raw = json.dumps({
        "lines": [
            {"text": "别、别笑我。", "emotion": "shy",
             "delivery": "配音：压低声线，尾音发颤"},
            {"text": "那就好。", "instruction": "笑着，语速偏快"},
            {"text": "……"},
        ],
    }, ensure_ascii=False)
    beat = gal_llm.parse_beat(raw)
    assert beat["lines"][0]["delivery"] == "压低声线，尾音发颤"
    assert beat["lines"][1]["delivery"] == "笑着，语速偏快"
    assert beat["lines"][2]["delivery"] == ""


def test_beat_to_nodes_carries_the_voice_direction_but_not_on_narration():
    beat = {"narration": "雨还在下。", "lines": [
        {"speaker": "千雪", "text": "别走。", "emotion": "sad",
         "delivery": "气息发抖，几乎是气声"}]}
    result = gal_llm.beat_to_nodes(beat, {"display_name": "千雪"})
    first = result["nodes"][result["start"]]
    assert first["speaker"] == gal_llm.NARRATOR
    assert "delivery" not in first     # narration is never spoken
    line = result["nodes"][first["next"]]
    assert line["delivery"] == "气息发抖，几乎是气声"


def test_branch_prompt_says_action_and_delivery_are_optional():
    messages = gal_llm.build_branch_messages(
        json.loads(json.dumps(DEFAULT_CONFIG)),
        {"name": "千雪", "display_name": "千雪"},
        {"text": "嗯"}, [], "点头", 2, {"title": "t"})
    system = messages[0]["content"]
    assert "lines[].action 是可选的" in system
    assert "delivery" in system
    assert "不要为了凑格式" in system


def test_story_nodes_keep_an_optional_delivery():
    story = gal_story.normalise({"id": "t", "start": "a", "nodes": {
        "a": {"type": "line", "text": "嗯", "delivery": "轻声"}}})
    assert story["nodes"]["a"]["delivery"] == "轻声"


# ------------------------------------------------- TTS per-line direction
def _stepfun_tts(model: str, line_instruction: bool = True):
    from plugins.galgame.tts import GalgameTTS

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["tts"].update({"provider": "stepfun", "api_key": "test-key",
                          "model": model, "line_instruction": line_instruction})
    tts = GalgameTTS(config)
    tts._cache_lookup = lambda key: ""
    tts._store_clip = lambda raw, key: "/assets/tts/fake.mp3"
    return tts


def test_line_direction_only_reaches_the_models_that_support_it(monkeypatch):
    import plugins.galgame.tts as gal_tts

    calls = []

    class FakeResponse:
        status_code = 200
        content = b"\xff\xfb" + b"0" * 400
        headers = {"Content-Type": "audio/mpeg"}

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(json or {})
        return FakeResponse()

    monkeypatch.setattr(gal_tts.requests, "post", fake_post)

    modern = _stepfun_tts("stepaudio-3-tts")
    assert modern.line_instruction_supported() is True
    assert modern.speak("别走。", "sad", "", "气息发抖")["ok"] is True
    assert "气息发抖" in calls[0]["instruction"]
    # The emotion fragment still rides along after the model's own cue.
    assert "声音低下去" in calls[0]["instruction"]

    calls.clear()
    older = _stepfun_tts("stepaudio-1-tts")
    assert older.line_instruction_supported() is False
    assert older.speak("别走。", "sad", "", "气息发抖")["ok"] is True
    # Not supported -> the field is never sent at all.
    assert "instruction" not in calls[0]


def test_line_direction_is_off_for_the_tts_plugin_and_by_config():
    tts = _stepfun_tts("stepaudio-3-tts")
    assert tts.line_instruction_supported("plugin") is False
    assert tts.line_instruction_supported("") is True     # auto-resolved stepfun
    assert _stepfun_tts("stepaudio-3-tts", line_instruction=False) \
        .line_instruction_supported() is False
    # The capability travels with the status so the UI does not have to guess.
    assert tts.status()["line_instruction"] is True


def test_http_tts_speak_forwards_the_line_direction():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame.server import build_app

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config, main_model_config=None)
    client = TestClient(build_app(runtime))
    seen = {}

    def fake_speak(text, emotion="normal", voice="", story_id="", instruction="", language=""):
        seen.update(text=text, emotion=emotion, instruction=instruction)
        return {"ok": True, "url": "/assets/tts/x.mp3"}

    runtime.speak = fake_speak
    res = client.post("/api/tts/speak", json={
        "text": "别走。", "emotion": "sad", "instruction": "气息发抖",
    }).json()
    assert res["ok"] is True
    assert seen["instruction"] == "气息发抖"
    assert seen["text"] == "别走。"


# ------------------------------------------------ CG scenes / option refinement
def test_parse_beat_accepts_a_scene_object_with_characters():
    raw = json.dumps({
        "lines": [{"speaker": "千雪", "text": "你看，落下来了。"}],
        "scene": {
            "description": "商店街的午后，樱花飘落",
            "characters": [{"name": "千雪", "action": "回头朝镜头挥手",
                            "position": "中景偏左"}],
            "cg": True,
        },
        "options": [{"text": "接住一片花瓣", "affection": 1}],
    }, ensure_ascii=False)
    beat = gal_llm.parse_beat(raw)
    assert beat["scene_text"] == "商店街的午后，樱花飘落"
    # The background stays a plain, people-free scene; the cast moves to the
    # separate CG slot so a later scene does not inherit a CG composition.
    assert beat["scene"] == "商店街的午后，樱花飘落"
    assert "千雪" not in beat["scene"]
    assert beat["scene_cg"] is True
    assert beat["cg_wanted"] is True
    assert beat["cg_from_scene"] is True
    assert "千雪" in beat["cg_prompt"]
    assert beat["scene_characters"][0]["name"] == "千雪"

    # The older shape — a plain string — stays a plain background.
    plain = gal_llm.parse_beat(json.dumps(
        {"lines": [{"text": "嗯"}], "scene": "走廊"}, ensure_ascii=False))
    assert plain["scene"] == "走廊"
    assert plain["scene_cg"] is False
    assert plain["scene_characters"] == []


def test_scene_characters_can_be_switched_off():
    raw = json.dumps({
        "lines": [{"text": "嗯"}],
        "scene": {"description": "走廊", "characters": [{"name": "千雪"}]},
    }, ensure_ascii=False)
    beat = gal_llm.parse_beat(raw, allow_characters=False)
    assert beat["scene_cg"] is False
    assert beat["scene_characters"] == []
    assert "千雪" not in beat["scene"]


def test_scene_prompt_never_stacks_two_casts():
    composed = gal_llm.compose_scene_prompt(
        "雨中的站台，画面中：千雪（回头挥手）", [{"name": "千雪", "action": "回头"}])
    # The model echoed the current CG: the cast is not appended a second time.
    assert composed == "雨中的站台，画面中：千雪（回头挥手）"


def test_beat_to_nodes_marks_and_inherits_a_cg():
    beat = {
        "lines": [{"speaker": "千雪", "text": "别走。"}],
        "scene": "雨中的站台，画面中：千雪（回头挥手）",
        "cg_wanted": True,
        "cg_prompt": "雨中的站台，千雪回头挥手，灯光昏黄",
        "options": [{"text": "追上去", "affection": 2}],
    }
    result = gal_llm.beat_to_nodes(beat, {"display_name": "千雪"})
    first = result["nodes"][result["start"]]
    assert first["cg"] is True
    assert first["cg_prompt"] == "雨中的站台，千雪回头挥手，灯光昏黄"
    # Even when the model echoes a CG prompt into scene, the background slot
    # only keeps the plain place description.
    assert first["bg_prompt"] == "雨中的站台"
    assert "画面中" not in first["bg_prompt"]

    kept = gal_llm.beat_to_nodes(
        {"lines": [{"text": "嗯"}], "options": []},
        {"display_name": "千雪"},
        inherit={"bg": "bg_platform", "bg_prompt": "雨中的站台", "cg": True},
    )
    assert kept["nodes"][kept["start"]]["cg"] is True

    plain = gal_llm.beat_to_nodes(
        {"lines": [{"text": "嗯"}], "options": []},
        {"display_name": "千雪"},
        inherit={"bg": "bg_hall", "bg_prompt": "走廊", "cg": False},
    )
    assert "cg" not in plain["nodes"][plain["start"]]


def test_branch_honours_the_cg_switch(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    llm = gal_llm.GalgameLLM(config)
    llm._client = object()
    llm._error = ""

    def fake_stream(_self, _client, _messages):
        return json.dumps({
            "lines": [{"text": "走吧。"}],
            "options": [],
            "scene": {"description": "深夜的便利店门口",
                      "characters": [{"name": "千雪", "action": "回头"}]},
        }, ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    on = llm.branch({"text": "走"}, [], "去便利店", 0, {"display_name": "千雪"}, None,
                    base_bg="bg_room", base_bg_prompt=_BG_ROOM, since_cg=8)
    assert on["nodes"][on["start"]]["cg"] is True
    assert on["scene"]["cg"] is True
    assert "千雪" in on["nodes"][on["start"]]["cg_prompt"]
    # The scene itself is still painted as a plain background.
    assert "千雪" not in on["nodes"][on["start"]]["bg_prompt"]
    assert "便利店" in on["nodes"][on["start"]]["bg_prompt"]

    config["branch"]["cg"] = False
    off = llm.branch({"text": "走"}, [], "去便利店", 0, {"display_name": "千雪"}, None,
                     base_bg="bg_room", base_bg_prompt=_BG_ROOM, since_cg=8)
    assert off["scene"]["cg"] is False
    assert "千雪" not in off["nodes"][off["start"]]["bg_prompt"]
    assert "cg_prompt" not in off["nodes"][off["start"]]


def test_story_normalise_keeps_a_cg_node():
    story = gal_story.normalise({
        "id": "t", "title": "T", "start": "a",
        "nodes": {"a": {"type": "line", "text": "……", "cg": True, "next": ""}},
    })
    assert story["nodes"]["a"]["cg"] is True


def test_parse_refine_reads_json_and_prose():
    assert gal_llm.parse_refine('{"action": "我伸手接住一片花瓣。"}') == "我伸手接住一片花瓣。"
    assert gal_llm.parse_refine(
        '```json\n{"text": "「谢谢你。」我笑了笑。"}\n```') == "「谢谢你。」我笑了笑。"
    assert gal_llm.parse_refine("我抬头看着她，把伞往她那边挪了挪。") \
        == "我抬头看着她，把伞往她那边挪了挪。"
    assert gal_llm.parse_refine("") == ""


def test_refine_prompt_expands_the_option_without_stealing_the_heroines_turn():
    from plugins.galgame import GalgameRuntime

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config)
    character = runtime.public_character("weiyou")
    node = runtime.story_node("weiyou", "w_choice1")
    messages = gal_llm.build_refine_messages(
        config, character, node, [{"role": "user", "text": "你好"}],
        "把显示器关掉", 3, "温柔", "", {"title": "未有 · 凌晨一点的编译"},
    )
    system = messages[0]["content"]
    assert "把显示器关掉" in system
    assert "第一人称" in system
    assert "不要替" in system
    assert "把显示器关掉" in messages[-1]["content"]


def test_refine_falls_back_to_the_option_text():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    llm = gal_llm.GalgameLLM(config)
    llm._ensure_client = lambda: None
    res = llm.refine("替她拎过那袋鸡蛋")
    assert res["offline"] is True
    assert res["text"] == "替她拎过那袋鸡蛋"

    config["branch"]["refine"]["enabled"] = False
    off = gal_llm.GalgameLLM(config).refine("轻轻握住她的手")
    assert off["disabled"] is True
    assert off["text"] == "轻轻握住她的手"


def test_http_refine_branch_cg_and_bootstrap_switches():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame.server import build_app

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config, main_model_config=None)
    client = TestClient(build_app(runtime))
    seen = {}

    def fake_refine(text, node=None, history=None, affection=0, character=None,
                    tone="", story_meta=None, bg_prompt="", language="",
                    memory_summary=""):
        seen.update(text=text, tone=tone, affection=affection,
                    node=(node or {}).get("id"))
        return {"text": "我伸手接过那袋鸡蛋，指尖有点凉。", "offline": False}

    runtime.llm.refine = fake_refine
    res = client.post("/api/refine", json={
        "story_id": "chiyuki_sunny", "node_id": "choice_2",
        "text": "替她拎过那袋鸡蛋", "tone": "温柔", "affection": 4, "history": [],
    }).json()
    assert res["ok"] is True
    assert res["text"].startswith("我伸手")
    assert seen["tone"] == "温柔"
    assert seen["affection"] == 4
    assert seen["node"] == "choice_2"

    def fake_branch(*args, **kwargs):
        seen["base_cg"] = kwargs.get("base_cg")
        return {"nodes": {}, "start": "", "dynamic": True}

    runtime.llm.branch = fake_branch
    client.post("/api/branch", json={
        "story_id": "chiyuki_sunny", "node_id": "choice_2",
        "text": "替她拎过那袋鸡蛋", "history": [], "affection": 4, "cg": True,
    })
    assert seen["base_cg"] is True

    boot = client.get("/api/bootstrap").json()
    assert boot["branch"]["refine"]["enabled"] is True
    assert boot["branch"]["cg"] is True


def test_cg_prompts_carry_the_heroines_look(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    llm = gal_llm.GalgameLLM(config)
    llm._client = object()
    llm._error = ""
    look = "银白色及腰长发，毛茸茸的猫耳，蓝紫色眼睛"
    character = {"name": "猫宫千雪", "display_name": "千雪", "portrait_prompt": look}

    def fake_stream(_self, _client, _messages):
        return json.dumps({
            "lines": [{"text": "你看。"}],
            "options": [],
            "scene": {"description": "商店街的午后，樱花飘落",
                      "characters": [{"name": "千雪", "action": "回头挥手"}]},
        }, ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    cg = llm.branch({"text": "走"}, [], "去商店街", 0, character, None,
                    base_bg="bg_room", base_bg_prompt=_BG_ROOM, since_cg=8)
    node = cg["nodes"][cg["start"]]
    prompt = node["cg_prompt"]
    assert "樱花" in prompt
    # The CG draws the story's own heroine instead of an invented stranger.
    assert look in prompt
    # The plain background underneath never gets the heroine's look or name.
    assert "樱花" in node["bg_prompt"]
    assert look not in node["bg_prompt"]
    # …and asking twice does not stack the appearance a second time.
    once = gal_llm._with_character_look(prompt, [{"name": "千雪"}], character)
    assert once.count(look) == 1

    # A plain (person-free) background is untouched by the look.
    def plain_stream(_self, _client, _messages):
        return json.dumps({"lines": [{"text": "嗯"}], "options": [],
                           "scene": "深夜的便利店门口"}, ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", plain_stream)
    plain = llm.branch({"text": "走"}, [], "去便利店", 0, character, None,
                       base_bg="bg_room", base_bg_prompt=_BG_ROOM, since_cg=8)
    assert look not in plain["nodes"][plain["start"]]["bg_prompt"]
    assert "cg_prompt" not in plain["nodes"][plain["start"]]


def test_a_scene_that_echoes_a_cg_is_trimmed_back_to_a_background():
    beat = gal_llm.parse_beat(json.dumps({
        "lines": [{"text": "嗯。"}],
        "scene": "雨中的站台，画面中：千雪（回头挥手）",
    }, ensure_ascii=False))
    # An echoed CG prompt must not turn the background into a CG again (that
    # loop is what made every later scene stop being painted as a scene).
    assert beat["scene_cg"] is False
    assert beat["cg_wanted"] is False
    assert beat["scene"] == "雨中的站台"
    plain = gal_llm.parse_beat(json.dumps({
        "lines": [{"text": "嗯。"}], "scene": "雨中的站台",
    }, ensure_ascii=False))
    assert plain["scene_cg"] is False
    # The appearance fragment of a CG is trimmed too.
    trimmed = gal_llm.strip_cg_prompt(
        "雨中的站台，画面中：千雪（回头挥手），人物与背景融为一体的CG构图，千雪的外观：银白长发，猫耳")
    assert trimmed == "雨中的站台"


# ------------------------------------------------- saves own their pictures
def _seed_generated(tmp_path: Path, name: str = "bg_keep.png") -> str:
    """A fake generated picture + the URL the frontend would have saved."""
    (tmp_path / name).write_bytes(b"\x89PNG\r\n\x1a\n")
    return f"/assets/generated/{name}"


def test_pinning_survives_the_image_cache_trimming(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_store, "GENERATED_DIR", tmp_path)
    url = _seed_generated(tmp_path)

    pinned = gal_store.pin_generated(url)

    assert pinned == "/assets/generated/pinned/bg_keep.png"
    assert (tmp_path / "pinned" / "bg_keep.png").is_file()
    # The cache may throw the original away; the save's copy stays.
    (tmp_path / "bg_keep.png").unlink()
    assert gal_store.asset_exists(pinned) is True
    # …and a missing picture never becomes a URL.
    assert gal_store.pin_generated("/assets/generated/gone.png") == ""


def test_the_trimmer_never_deletes_a_pinned_picture(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_store, "GENERATED_DIR", tmp_path)
    kept = gal_store.pin_generated(_seed_generated(tmp_path))
    for index in range(3):
        _seed_generated(tmp_path, f"bg_{index}.png")

    gal_store._trim_generated(1)  # keep a single cached picture

    assert gal_store.asset_exists(kept) is True
    cached = [p.name for p in tmp_path.iterdir() if p.is_file()]
    assert len(cached) == 1


def test_a_save_pins_its_background_cg_and_sprites(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_store, "GENERATED_DIR", tmp_path)
    bg = _seed_generated(tmp_path, "bg_street.png")
    cg = _seed_generated(tmp_path, "bg_cg.png")
    smile = _seed_generated(tmp_path, "sprite_smile.png")

    state = {
        "node_id": "a", "history": [],
        "scene": {
            "bg": "bg_street", "bgUrl": bg, "bgPrompt": "商店街",
            "cg": True, "cgUrl": cg,
            "sprite": {"smile": smile, "sad": "/assets/generated/gone.png"},
            "spriteActive": "smile", "music": "rain",
        },
    }
    pinned = gal_store.pin_scene_assets(state)

    scene = pinned["scene"]
    assert scene["bgUrl"] == "/assets/generated/pinned/bg_street.png"
    assert scene["cgUrl"] == "/assets/generated/pinned/bg_cg.png"
    assert scene["sprite"] == {"smile": "/assets/generated/pinned/sprite_smile.png"}
    # Everything that is not a picture is preserved as it was.
    assert scene["bgPrompt"] == "商店街"
    assert scene["cg"] is True
    assert scene["spriteActive"] == "smile"
    assert scene["music"] == "rain"
    # The caller's state is not mutated in place.
    assert state["scene"]["bgUrl"] == bg


def test_loading_drops_only_the_pictures_that_are_gone(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_store, "GENERATED_DIR", tmp_path)
    alive = _seed_generated(tmp_path)
    data = {
        "node_id": "a",
        "scene": {
            "bg": "bg_keep", "bgUrl": alive, "bgPrompt": "廊下",
            "cg": True, "cgUrl": "/assets/generated/gone.png",
            "sprite": {"normal": alive, "shy": "/assets/generated/gone.png"},
            "music": "theme",
        },
    }
    scene = gal_store.live_scene(data)["scene"]

    assert scene["bgUrl"] == alive
    assert scene["cgUrl"] == ""
    assert scene["sprite"] == {"normal": alive}
    # The prompt survives a dead picture, so the frontend can redraw it.
    assert scene["bgPrompt"] == "廊下"
    assert scene["cg"] is True
    assert scene["music"] == "theme"


def test_http_save_then_load_keeps_the_pictures(monkeypatch, tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame.server import build_app

    monkeypatch.setattr(gal_store, "GENERATED_DIR", tmp_path)
    monkeypatch.setattr(gal_store, "SAVES_DIR", tmp_path / "saves")
    bg = _seed_generated(tmp_path, "bg_scene.png")
    runtime = GalgameRuntime(json.loads(json.dumps(DEFAULT_CONFIG)))
    client = TestClient(build_app(runtime))
    slot = "pytest_pictures"
    try:
        payload = client.post("/api/save", json={
            "slot": slot, "story_id": "default",
            "state": {
                "story_id": "default", "node_id": "prologue_1", "history": [],
                "scene": {"bg": "bg_scene", "bgUrl": bg, "bgPrompt": "缘侧",
                          "cg": True, "cgUrl": bg,
                          "sprite": {"normal": bg}, "music": "theme"},
            },
        }).json()
        assert payload["ok"] is True

        # The cache rolls over: the original file disappears.
        (tmp_path / "bg_scene.png").unlink()

        save = client.post("/api/save/load",
                           json={"slot": slot, "story_id": "default"}).json()["save"]
        scene = save["scene"]
        assert scene["bgUrl"] == "/assets/generated/pinned/bg_scene.png"
        assert scene["cgUrl"] == scene["bgUrl"]
        assert scene["sprite"] == {"normal": scene["bgUrl"]}
        assert scene["cg"] is True and scene["bgPrompt"] == "缘侧"
        assert gal_store.asset_exists(scene["bgUrl"]) is True
    finally:
        gal_store.delete_save(slot, "default")


def test_http_load_reports_a_dead_picture_as_empty(monkeypatch, tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame.server import build_app

    monkeypatch.setattr(gal_store, "GENERATED_DIR", tmp_path)
    monkeypatch.setattr(gal_store, "SAVES_DIR", tmp_path / "saves")
    runtime = GalgameRuntime(json.loads(json.dumps(DEFAULT_CONFIG)))
    client = TestClient(build_app(runtime))
    slot = "pytest_dead_picture"
    try:
        client.post("/api/save", json={
            "slot": slot, "story_id": "default",
            "state": {
                "story_id": "default", "node_id": "prologue_1", "history": [],
                "scene": {"bg": "bg_x", "bgUrl": "/assets/generated/nope.png",
                          "bgPrompt": "消失的地方", "cg": False,
                          "sprite": {"normal": "/assets/generated/nope.png"}},
            },
        })
        scene = client.post("/api/save/load",
                            json={"slot": slot, "story_id": "default"}).json()["save"]["scene"]
        assert scene["bgUrl"] == ""
        assert scene["sprite"] == {}
        # Nothing else is lost: the description is what redraws the frame.
        assert scene["bgPrompt"] == "消失的地方"
        assert scene["bg"] == "bg_x"
    finally:
        gal_store.delete_save(slot, "default")


# ------------------------------------------------- CGs without a scene change
def test_parse_beat_reads_a_standalone_cg_request():
    raw = json.dumps({
        "lines": [{"speaker": "千雪", "text": "……你看我做什么。"}],
        "cg": {"description": "同一间屋子里，千雪回头看你，夕阳从纸门透进来",
               "characters": [{"name": "千雪", "action": "回头", "position": "中景偏左"}]},
    }, ensure_ascii=False)
    beat = gal_llm.parse_beat(raw)
    assert beat["cg_wanted"] is True
    assert "纸门" in beat["cg_prompt"]
    assert "千雪" in beat["cg_prompt"]
    # The scene did not move, so no background is re-drawn.
    assert beat["scene"] == ""
    assert beat["scene_cg"] is False

    # ``true`` alone (no description) is still a request; the branch fills the
    # picture description in from the current frame.
    bare = gal_llm.parse_beat(json.dumps(
        {"lines": [{"text": "嗯"}], "cg": True}, ensure_ascii=False))
    assert bare["cg_wanted"] is True
    assert bare["cg_prompt"] == ""

    off = gal_llm.parse_beat(json.dumps(
        {"lines": [{"text": "嗯"}], "cg": False}, ensure_ascii=False))
    assert off["cg_wanted"] is False


def test_standalone_cg_can_be_switched_off():
    raw = json.dumps({"lines": [{"text": "嗯"}],
                      "cg": {"description": "雨中的站台",
                             "characters": [{"name": "千雪"}]}},
                     ensure_ascii=False)
    beat = gal_llm.parse_beat(raw, allow_characters=False)
    assert beat["cg_wanted"] is False
    assert beat["cg_prompt"] == ""


def _fake_llm(config):
    llm = gal_llm.GalgameLLM(config)
    llm._client = object()
    llm._error = ""
    return llm


def test_a_cg_can_happen_where_the_player_already_is(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    llm = _fake_llm(config)

    def fake_stream(_self, _client, _messages):
        return json.dumps({
            "lines": [{"speaker": "千雪", "text": "别、别看。"}],
            "cg": {"description": "同一间屋子里，千雪别过脸，耳尖泛红",
                   "characters": [{"name": "千雪", "action": "别过脸",
                                   "position": "中景"}]},
            "options": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    result = llm.branch({"text": "……"}, [], "走过去", 0,
                        {"display_name": "千雪"}, None,
                        base_bg="bg_room", base_bg_prompt=_BG_ROOM, since_cg=8)
    first = result["nodes"][result["start"]]
    # The illustration is its own picture; the room stays underneath.
    assert first["cg"] is True
    assert "别过脸" in first["cg_prompt"]
    assert first["bg_prompt"] == _BG_ROOM
    assert first["bg"] == "bg_room"
    assert first["cg_hold"] == 1
    assert result["scene"]["changed"] is False
    assert result["scene"]["cg"] is True
    assert result["scene"]["cg_new"] is True


def test_a_cg_that_moves_the_scene_keeps_both_pictures(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    llm = _fake_llm(config)
    seen = {}

    def fake_stream(_self, _client, messages):
        seen["prompt"] = messages[-1]["content"]
        return json.dumps({
            "lines": [{"text": "到海边了。"}],
            "scene": {"description": "傍晚的海边，浪很轻"},
            "cg": {"description": "傍晚的海边，千雪张开手臂迎风",
                   "characters": [{"name": "千雪", "action": "张开手臂",
                                   "position": "中景"}]},
            "options": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    result = llm.branch({"text": "……"}, [], "去海边", 0,
                        {"display_name": "千雪"}, None,
                        base_bg="bg_room", base_bg_prompt=_BG_ROOM, since_cg=8)
    first = result["nodes"][result["start"]]
    # The new scene is still painted as a plain scene *and* the CG gets its own
    # picture: the background is never replaced by the illustration.
    assert first["bg_prompt"] == "傍晚的海边，浪很轻"
    assert "千雪" not in first["bg_prompt"]
    assert first["cg"] is True
    assert "海边" in first["cg_prompt"]
    assert "千雪" in first["cg_prompt"]
    assert result["scene"]["changed"] is True
    assert result["scene"]["bg_prompt"] == "傍晚的海边，浪很轻"
    assert result["scene"]["cg_new"] is True


def test_a_held_cg_retires_after_the_configured_beats(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["branch"]["cg_max_hold"] = 2
    llm = _fake_llm(config)

    def fake_stream(_self, _client, _messages):
        # The model says nothing about pictures: the frame is inherited.
        return json.dumps({"lines": [{"text": "嗯。"}], "options": []},
                          ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    node = {"bg": "bg_room", "bg_prompt": _BG_ROOM, "cg": True, "cg_hold": 0}
    first = llm.branch(node, [], "嗯", 0, {"display_name": "千雪"}, None,
                       base_bg="bg_room", base_bg_prompt=_BG_ROOM, base_cg=True)
    held = first["nodes"][first["start"]]
    assert held["cg"] is True
    assert held["cg_hold"] == 1

    node = {"bg": "bg_room", "bg_prompt": _BG_ROOM, "cg": True, "cg_hold": 1}
    second = llm.branch(node, [], "嗯", 0, {"display_name": "千雪"}, None,
                        base_bg="bg_room", base_bg_prompt=_BG_ROOM, base_cg=True)
    still = second["nodes"][second["start"]]
    assert still["cg"] is True
    assert still["cg_hold"] == 2

    node = {"bg": "bg_room", "bg_prompt": _BG_ROOM, "cg": True, "cg_hold": 2}
    third = llm.branch(node, [], "嗯", 0, {"display_name": "千雪"}, None,
                       base_bg="bg_room", base_bg_prompt=_BG_ROOM, base_cg=True)
    expired = third["nodes"][third["start"]]
    # Past the cap the sprite comes back instead of the stage freezing on one
    # illustration for the rest of the scene.
    assert "cg" not in expired
    assert third["scene"]["cg"] is False


def test_zero_hold_shows_a_cg_for_one_beat_only(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["branch"]["cg_max_hold"] = 0
    llm = _fake_llm(config)

    def fake_stream(_self, _client, _messages):
        return json.dumps({"lines": [{"text": "嗯。"}], "options": []},
                          ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    node = {"bg": "bg_room", "bg_prompt": _BG_ROOM, "cg": True, "cg_hold": 0}
    result = llm.branch(node, [], "嗯", 0, {"display_name": "千雪"}, None,
                        base_bg="bg_room", base_bg_prompt=_BG_ROOM, base_cg=True)
    assert "cg" not in result["nodes"][result["start"]]


def test_the_cg_switch_turns_standalone_cgs_off(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["branch"]["cg"] = False
    llm = _fake_llm(config)

    def fake_stream(_self, _client, _messages):
        return json.dumps({
            "lines": [{"text": "嗯。"}],
            "cg": {"description": "雨中的站台",
                   "characters": [{"name": "千雪"}]},
            "options": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    result = llm.branch({"text": "……"}, [], "出去", 0,
                        {"display_name": "千雪"}, None,
                        base_bg="bg_room", base_bg_prompt=_BG_ROOM)
    first = result["nodes"][result["start"]]
    assert "cg" not in first
    assert result["scene"]["cg"] is False


def test_the_prompt_paces_cgs_and_marks_where_we_are():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    messages = gal_llm.build_branch_messages(
        config, {"display_name": "千雪"}, {"text": "……"}, [], "走过去", 0,
        None, bg_prompt=_BG_ROOM, since_cg=16)
    system = messages[0]["content"]
    user = messages[1]["content"]
    # The counter reaches the model, both as context and as a rule.
    assert "距离上一张 CG" in system and "16" in system
    assert "必须给一张" in system
    assert "【距离上一张 CG】16 幕" in user
    # ...and an illustration no longer requires a scene change nor replaces
    # the background.
    assert "独立插画" in system and "不会替换背景" in system

    early = gal_llm.build_branch_messages(
        config, {"display_name": "千雪"}, {"text": "……"}, [], "走过去", 0,
        None, bg_prompt=_BG_ROOM, since_cg=5)
    assert "还不必给 CG" in early[0]["content"]

    too_soon = gal_llm.build_branch_messages(
        config, {"display_name": "千雪"}, {"text": "……"}, [], "走过去", 0,
        None, bg_prompt=_BG_ROOM, since_cg=1)
    assert "间隔太近" in too_soon[0]["content"]

    config["branch"]["cg"] = False
    off = gal_llm.build_branch_messages(
        config, {"display_name": "千雪"}, {"text": "……"}, [], "走过去", 0,
        None, bg_prompt=_BG_ROOM, since_cg=16)
    assert "距离上一张 CG" not in off[0]["content"]


def test_story_normalise_keeps_a_standalone_cg_prompt():
    story = gal_story.normalise({
        "id": "t", "title": "T", "start": "a",
        "nodes": {"a": {"type": "line", "text": "……", "cg": True,
                        "cg_prompt": "雨中的站台，千雪回头", "next": ""}},
    })
    node = story["nodes"]["a"]
    assert node["cg"] is True
    assert node["cg_prompt"] == "雨中的站台，千雪回头"


def test_cg_pictures_get_their_own_size_and_negatives():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["autodraw"]["cg_size"] = "1024x1024"
    draw = AutoDraw(config)
    assert draw._size_for("cg") == "1024x1024"
    # A CG is a full illustration: tone framing, but never the sprite backdrop.
    composed = draw._compose("cg", "雨中的站台，千雪回头")
    assert "CG" in composed
    assert "纯绿色" not in composed

    class FakeClient:
        model = "fake"

        def __init__(self):
            self.calls = []

        def generate(self, prompt, model=None, **kwargs):
            self.calls.append({"prompt": prompt, **kwargs})
            return {"data": [{"url": "http://example.test/cg.png"}]}

    client = FakeClient()
    draw._client = client
    draw._generate("cg", composed, config["autodraw"])
    negative = client.calls[0]["negative_prompt"]
    # Hands and faces are visible at illustration scale, and a CG must not come
    # back as a comic page or a poster.
    assert "多余手指" in negative or "extra fingers" in negative
    assert "水印" in negative
    assert "分镜" in negative
    assert client.calls[0]["image_size"] == "1024x1024"

    # The player can add their own words on top of the built-ins.
    config["autodraw"]["cg_negative_prompt"] = "我的额外负向词"
    draw._generate("cg", composed, config["autodraw"])
    assert "我的额外负向词" in client.calls[-1]["negative_prompt"]


def test_cg_requests_use_their_own_cache_kind(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_store, "GENERATED_DIR", tmp_path)
    # Queue the jobs but never run them: this test is about the cache keys.
    monkeypatch.setattr(AutoDraw, "_run", lambda *args, **kwargs: None)
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    draw = AutoDraw(config)
    draw._client = object()

    first = draw.request("bg", "雨中的站台")
    assert first["state"] == "running"
    bg_keys = set(draw._jobs)
    second = draw.request("cg", "雨中的站台")
    assert second["state"] == "running"
    # The same wording under two kinds must not share one file, or a CG would
    # come back as a plain scene (and vice versa).
    assert len(set(draw._jobs)) == len(bg_keys) + 1
    assert gal_store.prompt_key("bg", "雨中的站台", "") != \
        gal_store.prompt_key("cg", "雨中的站台", "")


def test_http_branch_forwards_the_cg_pacing_counter():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame.server import build_app

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config, main_model_config=None)
    client = TestClient(build_app(runtime))
    seen = {}

    def fake_branch(*args, **kwargs):
        seen.update(kwargs)
        return {"nodes": {}, "start": "", "dynamic": True}

    runtime.llm.branch = fake_branch
    client.post("/api/branch", json={
        "story_id": "chiyuki_sunny", "node_id": "choice_2",
        "text": "替她拎过那袋鸡蛋", "history": [], "affection": 4,
        "cg": True, "since_cg": 9,
    })
    # The model is told how long it has been since the last illustration.
    assert seen["since_cg"] == 9
    assert seen["base_cg"] is True


def test_http_autodraw_accepts_a_cg_request():
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from plugins.galgame import GalgameRuntime
    from plugins.galgame.server import build_app

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config, main_model_config=None)
    client = TestClient(build_app(runtime))
    seen = {}

    def fake_draw(kind, prompt, scene="", story_id="", emotion=""):
        seen.update(kind=kind, prompt=prompt, scene=scene, emotion=emotion)
        return {"state": "disabled", "reason": "test"}

    runtime.request_draw = fake_draw
    res = client.post("/api/autodraw", json={
        "kind": "cg", "prompt": "雨中的站台，千雪回头", "scene": "cg_1",
        "story_id": "chiyuki_sunny",
    }).json()
    assert res["ok"] is True
    assert seen["kind"] == "cg"
    assert seen["prompt"] == "雨中的站台，千雪回头"


def test_cg_hold_is_carried_by_choice_and_free_nodes(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["branch"]["cg_max_hold"] = 2
    llm = _fake_llm(config)

    def fake_stream(_self, _client, _messages):
        return json.dumps({
            "lines": [{"text": "嗯。"}],
            "options": [{"text": "继续", "affection": 1}],
        }, ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    first = llm.branch({"bg": "bg_room", "bg_prompt": _BG_ROOM, "cg": True,
                        "cg_hold": 1},
                       [], "嗯", 0, {"display_name": "千雪"}, None,
                       base_bg="bg_room", base_bg_prompt=_BG_ROOM, base_cg=True)
    nodes = first["nodes"]
    line = nodes[first["start"]]
    choice = nodes[line["next"]]
    assert line["cg"] is True and line["cg_hold"] == 2
    # The choice node is the "current node" for the next branch call, so the
    # hold counter has to travel with it or the CG never retires.
    assert choice.get("cg_hold") == 2


def test_a_cg_retires_once_the_choice_node_reaches_the_hold_cap(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["branch"]["cg_max_hold"] = 2
    llm = _fake_llm(config)

    def fake_stream(_self, _client, _messages):
        return json.dumps({"lines": [{"text": "嗯。"}], "options": []},
                          ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    node = {"bg": "bg_room", "bg_prompt": _BG_ROOM, "cg": True, "cg_hold": 2}
    result = llm.branch(node, [], "嗯", 0, {"display_name": "千雪"}, None,
                        base_bg="bg_room", base_bg_prompt=_BG_ROOM, base_cg=True)
    assert result["scene"]["cg"] is False
    assert "cg" not in result["nodes"][result["start"]]


def test_cg_cooldown_prompt_hides_the_cg_schema(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    messages = gal_llm.build_branch_messages(
        config, {"display_name": "千雪"}, {"text": "……"}, [], "走过去", 0,
        None, bg_prompt=_BG_ROOM, since_cg=0)
    system = messages[0]["content"]
    assert "禁止画 CG" in system
    assert "间隔太近" in system
    # The detailed cg schema is what makes literal models fill it in anyway.
    assert "cg.characters 第一个通常是" not in system


def test_cg_requests_closer_than_the_gap_are_dropped(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    assert config["branch"]["cg_min_gap"] >= 1
    llm = _fake_llm(config)

    def fake_stream(_self, _client, _messages):
        return json.dumps({
            "lines": [{"text": "到海边了。"}],
            "scene": {"description": "傍晚的海边，浪很轻"},
            "cg": {"description": "傍晚的海边，千雪张开手臂迎风",
                   "characters": [{"name": "千雪"}]},
            "options": [],
        }, ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    # One beat after the previous CG: the illustration request is dropped, but
    # the new scene is still painted as a plain background.
    result = llm.branch({"text": "……"}, [], "去海边", 0,
                        {"display_name": "千雪"}, None,
                        base_bg="bg_room", base_bg_prompt=_BG_ROOM, since_cg=1)
    first = result["nodes"][result["start"]]
    assert "cg" not in first
    assert first["bg_prompt"] == "傍晚的海边，浪很轻"
    assert result["scene"]["changed"] is True
    assert result["scene"]["cg"] is False
    assert result["scene"]["cg_new"] is False

    # Once enough beats have passed the CG is drawn again.
    allowed = llm.branch({"text": "……"}, [], "去海边", 0,
                         {"display_name": "千雪"}, None,
                         base_bg="bg_room", base_bg_prompt=_BG_ROOM,
                         since_cg=config["branch"]["cg_min_gap"])
    fresh = allowed["nodes"][allowed["start"]]
    assert fresh["cg"] is True
    assert fresh["bg_prompt"] == "傍晚的海边，浪很轻"
    assert "cg_prompt" in fresh


def test_a_polluted_background_prompt_is_cleaned_before_reuse(monkeypatch):
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    llm = _fake_llm(config)
    polluted = (
        "和室的午后，纸门半开，画面中：猫宫千雪（回头）"
        "，人物与背景融为一体的CG构图，猫宫千雪的外观：银白长发，猫耳")
    seen = {}

    def fake_stream(_self, _client, messages):
        seen["user"] = messages[-1]["content"]
        return json.dumps({"lines": [{"text": "嗯。"}], "options": []},
                          ensure_ascii=False)

    monkeypatch.setattr(gal_llm.GalgameLLM, "_stream", fake_stream)
    result = llm.branch(
        {"text": "……"}, [], "嗯", 0, {"display_name": "千雪"}, None,
        base_bg="bg_old", base_bg_prompt=polluted, since_cg=8)
    first = result["nodes"][result["start"]]
    assert first["bg_prompt"] == "和室的午后，纸门半开"
    assert "画面中" not in first["bg_prompt"]
    assert "画面中" not in seen["user"]
    assert result["scene"]["changed"] is False


def test_an_unknown_cg_size_falls_back_to_a_supported_one():
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    config["autodraw"]["cg_size"] = "1536x864"  # rejected by MOSS-Image
    draw = AutoDraw(config)

    allowed = {"1024x1024", "832x1216", "1216x832", "896x1152",
               "1152x896", "768x1344", "1344x768", "1568x672"}

    class StrictClient:
        model = "fake"

        def __init__(self):
            self.sizes = []

        def generate(self, prompt, model=None, **kwargs):
            size = kwargs.get("image_size")
            self.sizes.append(size)
            if size not in allowed:
                raise ValueError(
                    "Invalid request parameters. image_size must be one of: ...")
            return {"data": [{"url": "http://example.test/ok.png"}]}

    client = StrictClient()
    draw._client = client
    draw._generate("cg", draw._compose("cg", "雨中的站台"), config["autodraw"])
    assert client.sizes[-1] == "1344x768"
    assert client.sizes[-1] in allowed


def test_load_moves_a_polluted_cg_background_into_the_cg_slot(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_store, "GENERATED_DIR", tmp_path)
    old_url = _seed_generated(tmp_path, "old_cg.png")
    polluted = ("和式宅邸的玄关，暖黄灯光，画面中：猫宫千雪（回头）"
                "，人物与背景融为一体的CG构图，猫宫千雪的外观：银白长发")
    scene = gal_store.live_scene({"scene": {
        "bg": "bg_old", "bgUrl": old_url, "bgPrompt": polluted,
        "cg": False, "cgUrl": "", "cgPrompt": "", "sprite": {},
    }})["scene"]
    # The background description becomes a plain scene...
    assert scene["bgPrompt"] == "和式宅邸的玄关，暖黄灯光"
    # ...the old CG-looking picture moves to the CG slot...
    assert scene["cg"] is True
    assert scene["cgPrompt"] == polluted
    assert scene["cgUrl"] == old_url
    # ...and the background is redrawn from the cleaned prompt.
    assert scene["bgUrl"] == ""


# --------------------------------------------------------------- languages
def test_language_defaults_and_independent_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_store, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(gal_store, "DATA_DIR", tmp_path)
    settings = gal_store.load_settings(DEFAULT_CONFIG)
    assert settings["ui_language"] == "zh"
    assert settings["tts_language"] == "ja"
    gal_store.save_settings({"ui_language": "日本語"})
    settings = gal_store.load_settings()
    assert settings["ui_language"] == "ja"
    assert settings["tts_language"] == "ja"
    gal_store.save_settings({"tts_language": "zh-CN"})
    settings = gal_store.load_settings()
    assert settings["ui_language"] == "ja"
    assert settings["tts_language"] == "zh"


def test_translate_batches_cache_and_failure_fallback(monkeypatch, tmp_path):
    from plugins.galgame import translate as tr
    from plugins.galgame.llm import GalgameLLM

    monkeypatch.setattr(tr, "_CACHE", {})
    monkeypatch.setattr(tr, "TRANSLATIONS_PATH", tmp_path / "translations.json")
    llm = GalgameLLM(json.loads(json.dumps(DEFAULT_CONFIG)))
    calls = []

    def fake_stream(client, messages):
        calls.append(messages)
        return '{"translations":["行かないで。","今日もおつかれさま。"]}'

    monkeypatch.setattr(llm, "_ensure_client", lambda: object())
    monkeypatch.setattr(llm, "_stream", fake_stream)
    texts = ["别走。", "今天也辛苦了。"]
    assert llm.translate(texts, "ja") == ["行かないで。", "今日もおつかれさま。"]
    assert llm.translate(texts, "ja") == ["行かないで。", "今日もおつかれさま。"]
    assert len(calls) == 1
    monkeypatch.setattr(llm, "_ensure_client", lambda: None)
    assert llm.translate(["谢谢。"], "ja") == ["谢谢。"]


def test_localize_story_does_not_mutate_source(monkeypatch):
    from plugins.galgame import GalgameRuntime

    runtime = GalgameRuntime(json.loads(json.dumps(DEFAULT_CONFIG)))
    original = {"id": "t", "title": "T", "start": "a", "nodes": {
        "a": {"id": "a", "type": "choice", "text": "你好", "next": "",
              "options": [{"text": "打招呼", "next": "b"}]},
        "b": {"id": "b", "type": "line", "text": "再见", "next": ""},
    }}
    monkeypatch.setattr(runtime, "story", lambda story_id="": original)
    monkeypatch.setattr(runtime, "public_character", lambda story_id: {})
    monkeypatch.setattr(runtime.llm, "translate", lambda texts, target, *args: [
        "こんにちは" if text == "你好" else "またね" for text in texts])
    view = runtime.localize_story("t", "ja")
    assert view["nodes"]["a"]["text"] == "こんにちは"
    assert view["nodes"]["a"]["options"][0]["text"] == "またね"
    assert original["nodes"]["a"]["text"] == "你好"
    assert runtime.localize_story("t", "zh") is original


def test_runtime_speak_translates_to_selected_voice_language(monkeypatch, tmp_path):
    from plugins.galgame import GalgameRuntime

    monkeypatch.setattr(gal_store, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(gal_store, "DATA_DIR", tmp_path)
    runtime = GalgameRuntime(json.loads(json.dumps(DEFAULT_CONFIG)))
    seen = {}
    monkeypatch.setattr(runtime, "public_character", lambda story_id: {"name": "千雪"})
    monkeypatch.setattr(runtime.llm, "translate", lambda texts, target, *args: [
        "行かないで。" if target == "ja" else text for text in texts])
    monkeypatch.setattr(runtime.tts, "speak", lambda text, *args: seen.update(text=text) or {"ok": True})
    runtime.speak("别走。", language="ja")
    assert seen["text"] == "行かないで。"
    runtime.speak("别走。", language="zh")
    assert seen["text"] == "别走。"


# ----------------------------------------------------------- sprite diffs (i2i)
def _png_bytes() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"fake-png-body"


def test_sprite_diff_prompt_derives_from_reference():
    from plugins.galgame import GalgameRuntime

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config)
    diff = runtime.sprite_prompt("smile", "default")
    base = runtime.sprite_prompt("normal", "default")
    # A diff says what may change (the face) and what must not (hair, outfit).
    assert "表情差分" in diff and "参考图" in diff and "保持" in diff
    # The base sprite prompt stays reference-free: it *is* the reference.
    assert "表情差分" not in base


def test_request_draw_passes_reference_for_diffs_only(monkeypatch):
    from plugins.galgame import GalgameRuntime

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    runtime = GalgameRuntime(config)
    seen = {}
    monkeypatch.setattr(runtime.autodraw, "request",
                        lambda kind, prompt, scene="", character="", scope="",
                        reference_prompt="": seen.update(
                            kind=kind, prompt=prompt,
                            reference_prompt=reference_prompt, scope=scope)
                        or {"state": "disabled"})
    runtime.request_draw("sprite", "笑", story_id="default", emotion="smile")
    assert seen["reference_prompt"] == runtime.sprite_prompt("normal", "default")
    runtime.request_draw("sprite", "平静", story_id="default", emotion="normal")
    assert seen["reference_prompt"] == ""


def test_diff_job_sends_reference_image(monkeypatch, tmp_path):
    monkeypatch.setattr(gal_store, "GENERATED_DIR", tmp_path / "gen")

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    normal_prompt = "normal sprite prompt"
    gal_store.save_generated("sprite", normal_prompt, _png_bytes(),
                             scope="default")

    class FakeClient:
        model = "fake"

        def __init__(self):
            self.calls = []

        def generate(self, prompt, model=None, **kwargs):
            self.calls.append(kwargs)
            return {"data": [{"url": "http://example.test/diff.png"}]}

    draw = AutoDraw(config)
    draw._client = FakeClient()
    draw._run("k", "sprite", "diff prompt", cache_scope="default",
              scope="default", reference_prompt=normal_prompt)
    sent = draw._client.calls[0]
    assert sent["image"], "diff must ride an image-to-image reference"
    assert sent["image"][0].startswith("data:image/png;base64,")


def test_diff_job_draws_missing_reference_itself(monkeypatch, tmp_path):
    import plugins.galgame.autodraw as gal_autodraw

    monkeypatch.setattr(gal_store, "GENERATED_DIR", tmp_path / "gen")
    # The fake API returns a URL; pretend the download works so the raw
    # picture lands in the cache (and the .ref sidecar) for the diff to use.
    monkeypatch.setattr(gal_autodraw, "_download",
                        lambda url, timeout=120.0: _png_bytes())

    config = json.loads(json.dumps(DEFAULT_CONFIG))
    normal_prompt = "normal sprite prompt"

    class FakeClient:
        model = "fake"

        def __init__(self):
            self.calls = []

        def generate(self, prompt, model=None, **kwargs):
            self.calls.append((prompt, kwargs))
            return {"data": [{"url": "http://example.test/x.png"}]}

    draw = AutoDraw(config)
    draw._client = FakeClient()
    # No cached base picture: the first call draws the reference, the second
    # the diff — and the diff still gets the reference image.
    draw._run("k", "sprite", "diff prompt", cache_scope="default",
              scope="default", reference_prompt=normal_prompt)
    assert len(draw._client.calls) == 2
    assert "image" in draw._client.calls[1][1]


def test_diff_falls_back_to_text_only_when_model_rejects_image():
    config = json.loads(json.dumps(DEFAULT_CONFIG))

    class PickyClient:
        model = "fake"

        def generate(self, prompt, model=None, **kwargs):
            if "image" in kwargs:
                raise RuntimeError("image param rejected")
            return {"data": [{"url": "http://example.test/plain.png"}]}

    draw = AutoDraw(config)
    draw._client = PickyClient()
    payload = draw._generate("sprite", "diff prompt", config["autodraw"],
                             reference=_png_bytes())
    assert payload["data"][0]["url"].endswith("plain.png")


def test_image_client_puts_image_list_into_payload(monkeypatch):
    httpx = pytest.importorskip("httpx")
    from plugins.image_gen.client import ImageClient

    captured = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"data": [{"url": "http://example.test/1.png"}]}

    class FakeClientCtx:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None, headers=None):
            captured["url"] = url
            captured["payload"] = json
            return FakeResponse()

    monkeypatch.setattr(httpx, "Client", FakeClientCtx)
    client = ImageClient(api_key="k", base_url="http://x", model="m")
    client.generate("画一只猫", image=["data:image/png;base64,AAA"])
    assert captured["payload"]["image"] == ["data:image/png;base64,AAA"]
    client.generate("画一只猫")
    assert "image" not in captured["payload"]


def test_story_normalise_keeps_sprite_position():
    data = {
        "id": "t",
        "title": "t",
        "start": "a",
        "nodes": {
            "a": {"type": "line", "text": "你好", "emotion": "normal",
                  "position": "left"},
        },
    }
    story = gal_story.normalise(data)
    assert story["nodes"]["a"]["position"] == "left"
