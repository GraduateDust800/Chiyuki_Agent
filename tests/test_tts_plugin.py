"""Unit tests for the standalone ``tts`` plugin.

No network: provider calls are exercised through a fake ``requests.post`` that
returns a tiny in-memory WAV.  The tests pin the parts that are easy to break
silently — markup stripping, chunking, provider fallback and the SILK header.
"""
from __future__ import annotations

import base64
import copy
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from typing import Optional
from unittest import mock

from plugins.tts import audio, llm, providers, text as textlib, voices as voicelib
from plugins.tts.config import DEFAULT_CONFIG, load_config


def _wav_bytes(seconds: float = 0.1, rate: int = 24000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * int(rate * seconds))
    return buffer.getvalue()


class _FakeResponse:
    """Stand-in for ``requests.Response`` with a streamed body.

    ``requests.post`` is now called with ``stream=True``, so the fake exposes
    ``iter_content`` the way the real object does: the provider is expected to
    drain it chunk by chunk instead of touching ``.content``.
    """

    def __init__(self, content: bytes, status: int = 200,
                 content_type: str = "audio/wav",
                 content_length: Optional[int] = None,
                 chunk_size: int = 7, on_chunk=None):
        self.content = content
        self.status_code = status
        self.headers = {"Content-Type": content_type}
        if content_length is not None:
            self.headers["Content-Length"] = str(content_length)
        self.text = content.decode("utf-8", "ignore")
        self.closed = False
        self._chunk_size = max(1, int(chunk_size))
        self._on_chunk = on_chunk
        self.chunks_read = 0

    def iter_content(self, chunk_size: int = 1):
        # Never hand back more than the forced size, so tests can watch the
        # consumer drain a large body in many reads.
        size = max(1, min(int(chunk_size or self._chunk_size), self._chunk_size))
        for start in range(0, len(self.content), size):
            self.chunks_read += 1
            if self._on_chunk is not None:
                self._on_chunk(self.chunks_read)
            yield self.content[start:start + size]

    def json(self):
        return json.loads(self.content.decode("utf-8", "ignore") or "{}")

    def close(self):
        self.closed = True


class TextPrepTest(unittest.TestCase):
    """``text.strip_markup`` / chunkers: what reaches the speaker."""

    def test_markdown_structure_is_flattened(self):
        raw = "# 标题\n- 项目一\n- 项目二\n\n**加粗** 和 [链接](https://x.y) 还有 `代码` \U0001F600"
        self.assertEqual(textlib.strip_markup(raw),
                         "标题 项目一 项目二 加粗 和 链接 还有 代码")

    def test_fenced_blocks_are_dropped_whole(self):
        raw = "```Quote\ntitle: 出处\n```\n她笑着说。"
        self.assertEqual(textlib.strip_markup(raw), "她笑着说。")

    def test_actions_are_removed_by_default(self):
        self.assertEqual(textlib.strip_markup("她笑着说。（叹气）*挥手*"),
                         "她笑着说。")

    def test_actions_can_be_kept(self):
        self.assertEqual(
            textlib.strip_markup("她笑着说。（叹气）*挥手*", remove_actions=False),
            "她笑着说。（叹气）挥手")

    def test_sticker_and_media_markers_are_dropped(self):
        self.assertEqual(textlib.strip_markup("[Sticker:开心] 你好呀 [图片]"),
                         "你好呀")

    def test_finish_adds_terminal_punctuation_once(self):
        self.assertEqual(textlib.finish("你好呀"), "你好呀。")
        self.assertEqual(textlib.finish("你好呀。"), "你好呀。")
        self.assertEqual(textlib.finish('  \u201c引号\u201d '), "引号。")

    def test_language_name_falls_back_to_the_code(self):
        self.assertEqual(textlib.language_name("ja"), "日语")
        self.assertEqual(textlib.language_name("xx"), "xx")
        self.assertEqual(textlib.language_name(""), "日语")

    def test_split_sentences_keeps_short_fragments_together(self):
        text = "第一句话在这里呀真好啊。第二句话在这里呀也不错。"
        self.assertEqual(textlib.split_sentences(text, max_chars=170,
                                                 min_chars=8, max_segments=3),
                         ["第一句话在这里呀真好啊。", "第二句话在这里呀也不错。"])

    def test_normalize_segments_folds_the_tail_into_the_last_part(self):
        parts = textlib.normalize_segments(
            ["一。", "二三。", "四五六七八九十。"], max_chars=170,
            max_segments=2, min_chars=4)
        self.assertEqual(parts, ["一。二三。", "四五六七八九十。"])

    def test_split_for_voice_cuts_long_runs(self):
        parts = textlib.split_for_voice("甲" * 30 + "。" + "乙" * 10 + "。",
                                        max_chars=20, max_segments=0)
        self.assertEqual(parts, ["甲" * 20, "甲" * 10 + "。", "乙" * 10 + "。"])

    def test_truncate_prefers_a_sentence_end(self):
        text = "第一句很好。第二句也很好。第三句也不错。"
        self.assertEqual(textlib.truncate(text, 12), "第一句很好。")


class ProviderTest(unittest.TestCase):
    """Provider selection, payload shape and the WAV/MP3 sniffing."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name)
        self._orig_post = providers.requests.post
        self.addCleanup(lambda: setattr(providers.requests, "post",
                                        self._orig_post))

    @staticmethod
    def _deepseek(**overrides) -> dict:
        cfg = {"enabled": True, "base_url": "https://api.deepseek.com",
               "endpoint": "/v1/tools/tts", "api_key": "secret",
               "voice_id": "stella", "format": "wav"}
        cfg.update(overrides)
        return {"providers": {"order": ["deepseek"], "deepseek": cfg}}

    def test_deepseek_payload_keeps_our_own_markdown_filtering(self):
        seen = {}

        def fake_post(url, headers=None, json=None, timeout=None, stream=False):
            seen.update({"url": url, "json": json, "headers": headers})
            return _FakeResponse(_wav_bytes())

        providers.requests.post = fake_post
        providers.synthesize(self._deepseek(), "你好呀", self.out)
        self.assertEqual(seen["url"], "https://api.deepseek.com/v1/tools/tts")
        self.assertEqual(seen["json"]["text"], "你好呀")
        self.assertEqual(seen["json"]["voice_id"], "stella")
        self.assertEqual(seen["json"]["format"], "wav")
        self.assertFalse(seen["json"]["filter_markdown"])
        self.assertEqual(seen["headers"]["Authorization"], "Bearer secret")

    def test_raw_pcm_is_wrapped_into_a_wav(self):
        pcm = b"\x01\x00" * 500
        providers.requests.post = lambda *a, **k: _FakeResponse(
            pcm, content_type="audio/pcm")
        path, provider = providers.synthesize(self._deepseek(format="pcm"),
                                              "你好呀", self.out)
        self.assertEqual(provider, "deepseek")
        self.assertEqual(path.suffix, ".wav")
        with wave.open(str(path), "rb") as handle:
            self.assertEqual(handle.getframerate(), 24000)
            self.assertEqual(handle.getsampwidth(), 2)
            self.assertEqual(handle.getnchannels(), 1)
            self.assertEqual(handle.getnframes(), 500)

    def test_streaming_wav_placeholder_sizes_are_repaired(self):
        raw = bytearray(_wav_bytes(0.05))
        raw[4:8] = b"\xff\xff\xff\xff"
        index = raw.find(b"data")
        raw[index + 4:index + 8] = b"\xff\xff\xff\xff"
        providers.requests.post = lambda *a, **k: _FakeResponse(bytes(raw))
        path, _provider = providers.synthesize(self._deepseek(), "你好呀",
                                               self.out)
        with wave.open(str(path), "rb") as handle:
            self.assertLess(handle.getnframes(), 100000)
            self.assertGreater(handle.getnframes(), 0)

    def test_json_error_body_is_never_saved_as_audio(self):
        body = json.dumps({"error": {"message": "quota exceeded"}}).encode()
        providers.requests.post = lambda *a, **k: _FakeResponse(
            body, content_type="application/json")
        with self.assertRaises(providers.TTSError) as ctx:
            providers.synthesize(self._deepseek(), "你好呀", self.out)
        self.assertIn("quota", str(ctx.exception))
        self.assertEqual(list(self.out.glob("*")), [])

    def test_http_error_reports_the_detail(self):
        providers.requests.post = lambda *a, **k: _FakeResponse(b"nope", 500)
        with self.assertRaises(providers.TTSError):
            providers.synthesize(self._deepseek(), "你好呀", self.out)

    def test_fallback_moves_on_to_the_next_provider(self):
        cfg = self._deepseek()
        cfg["providers"]["order"] = ["deepseek", "openai"]
        cfg["providers"]["openai"] = {"enabled": True,
                                      "base_url": "https://api.openai.com/v1",
                                      "api_key": "k", "model": "tts-1",
                                      "voice": "alloy",
                                      "response_format": "wav"}
        calls = []

        def fake_post(url, headers=None, json=None, timeout=None, stream=False):
            calls.append(url)
            if "deepseek" in url:
                return _FakeResponse(b"boom", 503)
            return _FakeResponse(_wav_bytes())

        providers.requests.post = fake_post
        path, provider = providers.synthesize(cfg, "你好呀", self.out)
        self.assertEqual(provider, "openai")
        self.assertEqual(len(calls), 2)
        self.assertTrue(path.exists())

    def test_unconfigured_provider_is_skipped(self):
        cfg = {"providers": {"order": ["openai"],
                             "openai": {"enabled": True, "base_url": "",
                                        "api_key": "", "model": ""}}}
        with self.assertRaises(providers.TTSError):
            providers.synthesize(cfg, "你好呀", self.out)

    def test_openai_payload_is_clamped_and_extended(self):
        payload = providers._openai_payload(
            {"model": "gpt-4o-mini-tts", "voice": "alloy",
             "response_format": "mp3", "speed": 9.0,
             "instructions": "gentle", "extra": {"lang": "ja"}}, "こんにちは")
        self.assertEqual(payload["model"], "gpt-4o-mini-tts")
        self.assertEqual(payload["input"], "こんにちは")
        self.assertEqual(payload["response_format"], "mp3")
        self.assertEqual(payload["speed"], 4.0)
        self.assertEqual(payload["instructions"], "gentle")
        self.assertEqual(payload["lang"], "ja")


class AudioTest(unittest.TestCase):
    """Conversion helpers, including the ones that need optional packages."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_compatible_wav_is_copied_not_re_encoded(self):
        src = self.dir / "in.wav"
        src.write_bytes(_wav_bytes(0.05))
        dst = self.dir / "out.wav"
        audio.to_wav(src, dst, rate=24000, channels=1)
        self.assertEqual(src.read_bytes(), dst.read_bytes())

    def test_duration_comes_from_the_header(self):
        src = self.dir / "in.wav"
        src.write_bytes(_wav_bytes(0.25))
        self.assertAlmostEqual(audio.duration_seconds(src), 0.25, places=2)

    def test_mp3_for_swallows_conversion_errors(self):
        self.assertIsNone(audio.mp3_for(self.dir / "missing.wav",
                                        self.dir / "out.mp3"))

    def test_silk_without_pilk_raises_a_readable_error(self):
        src = self.dir / "in.wav"
        src.write_bytes(_wav_bytes())
        with mock.patch.dict(sys.modules, {"pilk": None}):
            with self.assertRaises(RuntimeError) as ctx:
                audio.to_silk(src, self.dir / "out.silk")
        self.assertIn("pilk", str(ctx.exception))

    def test_silk_encoder_gets_the_expected_parameters(self):
        src = self.dir / "in.wav"
        src.write_bytes(_wav_bytes(0.1))
        dst = self.dir / "out.silk"
        calls = {}

        class FakeEncoder:
            def __init__(self, **kwargs):
                calls["init"] = kwargs

            def encode(self, pcm_path, out_path, tencent=False):
                calls["encode"] = {"tencent": tencent, "out": out_path}
                Path(out_path).write_bytes(b"#!SILK_V3" + b"\x00" * 64)

        fake = type("Pilk", (), {"SilkEncoder": FakeEncoder})
        with mock.patch.dict(sys.modules, {"pilk": fake}):
            audio.to_silk(src, dst, rate=24000)
        self.assertEqual(calls["init"]["pcm_rate"], 24000)
        self.assertTrue(calls["encode"]["tencent"])
        self.assertTrue(dst.exists())


class _FakeAdapter:
    """Minimal QQ adapter: records what the plugin would have sent."""

    def __init__(self, ok: bool = True):
        self.ok = ok
        self.sent: list = []

    def current_chat(self):
        return {"type": "group", "id": 1}

    def send_segments(self, chat, segments, quiet=False):
        self.sent.append({"chat": chat, "segments": segments, "quiet": quiet})
        return self.ok


class DeliveryTest(unittest.TestCase):
    """``speak``: one voice message per part, links when there is no chat."""

    def setUp(self):
        from types import SimpleNamespace

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._orig_post = providers.requests.post
        providers.requests.post = lambda *a, **k: _FakeResponse(_wav_bytes(0.2))
        self.addCleanup(lambda: setattr(providers.requests, "post",
                                        self._orig_post))
        self.namespace = SimpleNamespace
        self.adapter = _FakeAdapter()

    def _plugin(self, adapter=True, **audio_cfg):
        from plugins.tts import TTSPlugin

        plugin = TTSPlugin()
        plugin._ctx = self.namespace(
            plugin_manager=(self.namespace(
                plugins=[self.namespace(name="qq_adapter",
                                        _adapter=self.adapter)])
                if adapter else None),
            app_config=None)
        cfg = _hermetic_config(plugin, self.root)
        cfg.setdefault("audio", {}).update(audio_cfg)
        # The record conversion (SILK / MP3) is a separate concern, tested
        # above; delivery only cares that *something* playable is uploaded.
        plugin._record_file = lambda path: path
        return plugin

    def test_each_part_becomes_a_voice_message(self):
        plugin = self._plugin()
        result = plugin.speak("第一段话在这里呀真好啊。第二段话在这里呀也不错。",
                              force_mode="direct")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["segments"], 2)
        self.assertEqual(result["sent"], "qq")
        self.assertEqual(len(self.adapter.sent), 2)
        for sent in self.adapter.sent:
            self.assertEqual(sent["segments"][0]["type"], "record")
            self.assertEqual(sent["chat"], {"type": "group", "id": 1})

    def test_without_a_chat_the_parts_become_links(self):
        plugin = self._plugin(adapter=False)
        result = plugin.speak("第一段话在这里呀真好啊。", force_mode="direct")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["sent"], "link")
        self.assertEqual(self.adapter.sent, [])
        self.assertIn("url", result["items"][0])

    def test_send_failure_is_reported(self):
        self.adapter.ok = False
        plugin = self._plugin()
        result = plugin.speak("第一段话在这里呀真好啊。", force_mode="direct")
        self.assertFalse(result["success"])
        self.assertTrue(result["error"])

    def test_pipeline_can_be_switched_off(self):
        plugin = self._plugin(pipeline=False)
        calls: list = []
        original = plugin._synthesize

        def counting(chunk, tag="speech", language="", should_stop=None):
            calls.append(chunk)
            return original(chunk, tag=tag, language=language,
                            should_stop=should_stop)

        plugin._synthesize = counting
        result = plugin.speak("第一段话在这里呀真好啊。第二段话在这里呀也不错。",
                              force_mode="direct")
        self.assertTrue(result["success"], result)
        self.assertEqual(len(calls), 2)

    def test_disabled_plugin_refuses_to_speak(self):
        plugin = self._plugin()
        plugin._ensure_config()["enabled"] = False
        result = plugin.speak("你好呀。", force_mode="direct")
        self.assertFalse(result["success"])


class PipelineTest(unittest.TestCase):
    """``audio.pipeline``: part 1 is delivered while part 2 is still made."""

    def setUp(self):
        from types import SimpleNamespace

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._orig_post = providers.requests.post
        providers.requests.post = lambda *a, **k: _FakeResponse(_wav_bytes(0.2))
        self.addCleanup(lambda: setattr(providers.requests, "post",
                                        self._orig_post))
        self.namespace = SimpleNamespace
        self.adapter = _FakeAdapter()

    def _plugin(self, pipeline=True):
        from plugins.tts import TTSPlugin

        plugin = TTSPlugin()
        plugin._ctx = self.namespace(
            plugin_manager=self.namespace(
                plugins=[self.namespace(name="qq_adapter",
                                        _adapter=self.adapter)]),
            app_config=None)
        cfg = _hermetic_config(plugin, self.root)
        cfg.setdefault("audio", {})["pipeline"] = pipeline
        plugin._record_file = lambda path: path
        return plugin

    def test_first_part_is_sent_before_the_second_is_ready(self):
        plugin = self._plugin()
        real = plugin._synthesize
        gate = threading.Event()
        calls: list = []

        def slow(chunk, tag="speech", language="", should_stop=None):
            calls.append(chunk)
            if len(calls) == 2:
                gate.wait(5)
            return real(chunk, tag=tag, language=language,
                        should_stop=should_stop)

        plugin._synthesize = slow
        holder: dict = {}

        def run():
            holder["result"] = plugin.speak(
                "第一段话在这里呀真好啊。第二段话在这里呀也不错。",
                force_mode="direct")

        worker = threading.Thread(target=run)
        worker.start()
        try:
            for _ in range(500):
                if self.adapter.sent:
                    break
                time.sleep(0.01)
            # Part 1 is already uploaded while part 2 is still in the encoder.
            self.assertEqual(len(self.adapter.sent), 1)
            self.assertEqual(len(calls), 2)
        finally:
            gate.set()
            worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertTrue(holder["result"]["success"], holder["result"])
        self.assertEqual(len(self.adapter.sent), 2)

    def test_a_failing_part_is_reported_once(self):
        plugin = self._plugin()

        def broken(chunk, tag="speech", language="", should_stop=None):
            raise providers.TTSError("boom")

        plugin._synthesize = broken
        result = plugin.speak("第一段话在这里呀真好啊。", force_mode="direct")
        self.assertFalse(result["success"])
        self.assertIn("boom", result["error"])
        self.assertEqual(self.adapter.sent, [])


class ConfigTest(unittest.TestCase):
    """``load_config`` must never depend on the shipped file alone."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_user_values_win_over_the_defaults(self):
        path = self.dir / "config.yaml"
        path.write_text("text:\n  mode: direct\nweb:\n  stream: false\n",
                        encoding="utf-8")
        cfg = load_config(path)
        self.assertEqual(cfg["text"]["mode"], "direct")
        self.assertFalse(cfg["web"]["stream"])
        # untouched defaults survive the merge
        self.assertEqual(cfg["text"]["llm"]["max_segments"],
                         DEFAULT_CONFIG["text"]["llm"]["max_segments"])

    def test_config_ui_block_is_ignored(self):
        path = self.dir / "config.yaml"
        path.write_text("config_ui:\n  title: nope\n", encoding="utf-8")
        self.assertNotIn("config_ui", load_config(path))

    def test_broken_yaml_falls_back_to_the_defaults(self):
        path = self.dir / "config.yaml"
        path.write_text("text: [unclosed\n", encoding="utf-8")
        self.assertEqual(load_config(path)["text"]["mode"],
                         DEFAULT_CONFIG["text"]["mode"])

    def test_stepfun_defaults_match_the_shipped_config_and_the_webui_form(self):
        import yaml

        from plugins.tts.config import _CONFIG_PATH

        if not _CONFIG_PATH.exists():
            self.skipTest(
                "plugins/config/tts/config.yaml is a local (git-ignored) file")
        shipped = yaml.safe_load(_CONFIG_PATH.read_text(encoding="utf-8"))
        stepfun = shipped["providers"]["stepfun"]
        if str(stepfun.get("api_key") or "").strip():
            self.skipTest(
                "local config carries a real credential, not the pristine template")
        self.assertEqual(sorted(stepfun),
                         sorted(DEFAULT_CONFIG["providers"]["stepfun"]))
        self.assertEqual(stepfun, DEFAULT_CONFIG["providers"]["stepfun"])
        self.assertIn("stepfun", shipped["providers"]["order"])
        self.assertIn("stepfun", DEFAULT_CONFIG["providers"]["order"])

        keys = set()

        def walk(fields):
            for field in fields or []:
                if "key" in field:
                    keys.add(field["key"])
                walk(field.get("fields") or [])
                for tab in field.get("tabs") or []:
                    walk(tab.get("fields") or [])

        for section in shipped["config_ui"]["sections"]:
            walk(section.get("fields") or [])
        for key in DEFAULT_CONFIG["providers"]["stepfun"]:
            self.assertIn("providers.stepfun." + key, keys)

    def test_relative_data_dir_is_anchored_to_the_project(self):
        from plugins.tts.config import resolve_paths

        paths = resolve_paths({"data_dir": "data/plugin_data/tts_test"})
        self.assertTrue(paths["root"].is_absolute())
        self.assertEqual(paths["root"].name, "tts_test")


class LLMSegmentTest(unittest.TestCase):
    """The rewrite model answers a JSON array; prose and fences must survive."""

    def setUp(self):
        self._orig_post = llm.requests.post
        self.addCleanup(lambda: setattr(llm.requests, "post", self._orig_post))

    def _config(self, **overrides):
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["text"]["llm"].update({
            "base_url": "https://llm.test/v1", "api_key": "k",
            "model": "rewrite-test", "segments": True, "stream": False,
        })
        cfg["text"]["llm"].update(overrides)
        return cfg

    def _serve(self, content: str):
        class Response:
            status_code = 200
            text = ""

            def json(self):
                return {"choices": [{"message": {"content": content}}]}

        llm.requests.post = lambda *a, **k: Response()

    def test_json_array_becomes_one_part_per_element(self):
        self._serve('["おはよう。", "げんき？"]')
        self.assertEqual(llm.rewrite_segments(self._config(), "早上好。"),
                         ["おはよう。", "げんき？"])

    def test_prose_answer_is_a_single_part(self):
        self._serve("おはよう、げんき？")
        self.assertEqual(llm.rewrite_segments(self._config(), "早上好呀。"),
                         ["おはよう、げんき？"])

    def test_code_fence_is_stripped(self):
        self._serve('```json\n["一。", "二。"]\n```')
        self.assertEqual(llm.rewrite_segments(self._config(), "一。二。"),
                         ["一。", "二。"])

    def test_dict_with_a_segments_key_is_understood(self):
        self._serve('{"segments": ["一。", "二。"]}')
        self.assertEqual(llm.rewrite_segments(self._config(), "一。二。"),
                         ["一。", "二。"])

    def test_max_chars_caps_the_whole_script(self):
        self._serve('["あ" * 100, "い" * 100]')
        parts = llm.rewrite_segments(self._config(max_chars=60), "长文。")
        self.assertLessEqual(sum(len(part) for part in parts), 60)

    def test_missing_credentials_are_reported(self):
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["text"]["llm"].update({"base_url": "", "api_key": "", "model": ""})
        with self.assertRaises(llm.RewriteError):
            llm.rewrite_segments(cfg, "你好呀。", app_config=None)

    def test_prompt_carries_the_reply_and_the_segment_instruction(self):
        seen = {}
        self._serve('["一。"]')
        posts = []
        llm.requests.post = lambda *a, **k: (posts.append(k.get("json")),
                                             type("R", (), {
                                                 "status_code": 200,
                                                 "text": "",
                                                 "json": lambda self=None: {
                                                     "choices": [{
                                                         "message": {
                                                             "content": '["一。"]'}}]},
                                             })())[1]
        llm.rewrite_segments(self._config(), "原始回复内容。")
        prompt = posts[0]["messages"][0]["content"]
        self.assertIn("原始回复内容", prompt)
        self.assertIn("JSON", prompt)
        self.assertFalse(posts[0]["stream"])


class WebButtonTest(unittest.TestCase):
    """``web_speak`` behind the little speaker under an assistant bubble."""

    def setUp(self):
        from types import SimpleNamespace

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._orig_post = providers.requests.post
        providers.requests.post = lambda *a, **k: _FakeResponse(_wav_bytes())
        self.addCleanup(lambda: setattr(providers.requests, "post",
                                        self._orig_post))
        self.namespace = SimpleNamespace

    def _plugin(self, **web):
        from plugins.tts import TTSPlugin

        plugin = TTSPlugin()
        plugin._ctx = self.namespace(plugin_manager=None, app_config=None)
        cfg = _hermetic_config(plugin, self.root)
        cfg.setdefault("web", {}).update(web)
        # ``direct`` keeps the rewrite (and its LLM call) out of the tests.
        cfg.setdefault("text", {})["mode"] = "direct"
        return plugin

    def test_status_reports_what_the_button_needs(self):
        status = self._plugin(max_chars=500).web_status()
        self.assertTrue(status["enabled"])
        self.assertEqual(status["mode"], "direct")
        self.assertEqual(status["max_chars"], 500)
        self.assertTrue(status["stream"])

    def test_button_switch_hides_the_button(self):
        self.assertFalse(self._plugin(button=False).web_status()["enabled"])

    def test_speak_returns_playable_urls(self):
        result = self._plugin().web_speak("第一段话在这里呀真好啊。",
                                          mode="direct")
        self.assertTrue(result["success"], result)
        self.assertTrue(result["urls"])
        self.assertTrue(result["url"])
        self.assertEqual(result["segments"], len(result["urls"]))

    def test_empty_text_is_refused(self):
        self.assertFalse(self._plugin().web_speak("   ")["success"])

    def test_overlong_reply_is_refused_instead_of_synthesized(self):
        plugin = self._plugin(max_chars=10)
        result = plugin.web_speak("一二三四五六七八九十十一。", mode="direct")
        self.assertFalse(result["success"])
        self.assertIn("10", result["error"])

    def test_mode_follows_the_shared_setting_or_overrides_it(self):
        self.assertEqual(self._plugin()._web_mode(), "")
        self.assertEqual(self._plugin(mode="direct")._web_mode(), "direct")
        self.assertEqual(self._plugin(mode="llm")._web_mode(), "llm")


class _FakeShare:
    """Stands in for the ``file_share`` plugin so tests can prove it is idle."""

    name = "file_share"

    def __init__(self):
        self.calls = []

    def publish(self, path, name=""):
        self.calls.append(path)
        return {"url": "http://share.test/f/whatever"}


class _FakePluginManager:
    def __init__(self, plugins):
        self.plugins = list(plugins)


class MediaPublishTest(unittest.TestCase):
    """Read-aloud audio lives on the plugin's own server, not in ``file_share``.

    Every synthesised sentence used to be copied into
    ``file_share/served/``, where it showed up in that plugin's file browser
    next to real deliverables.  These tests pin the new layout down.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.directory = self.root / "web_audio"
        self.cfg = {"media": {
            "enabled": True, "host": "0.0.0.0", "port": 8092,
            "public_base_url": "http://tts.test:8092", "token": "",
            "keep_seconds": 86400, "keep_count": 10,
            "fallback_file_share": True,
        }}

    def _source(self, name="web0_abc.mp3", data=b"ID3fake-audio"):
        path = self.root / "out" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def _plugin(self, share=None):
        from types import SimpleNamespace

        from plugins.tts import TTSPlugin

        plugin = TTSPlugin()
        plugin._ctx = SimpleNamespace(
            plugin_manager=_FakePluginManager([share] if share else []),
            app_config=None)
        cfg = _hermetic_config(plugin, self.root)
        cfg["media"].update(self.cfg["media"])
        return plugin

    # ---------------------------------------------------------------- publish
    def test_publish_returns_a_url_on_the_private_server(self):
        from plugins.tts import media as medialib

        url = medialib.publish(self.cfg, self._source(), self.directory)
        self.assertEqual(url, "http://tts.test:8092/v/web0_abc.mp3")
        self.assertTrue((self.directory / "web0_abc.mp3").is_file())

    def test_publish_reuses_the_file_instead_of_growing_it(self):
        from plugins.tts import media as medialib

        source = self._source()
        first = medialib.publish(self.cfg, source, self.directory)
        second = medialib.publish(self.cfg, source, self.directory)
        self.assertEqual(first, second)
        self.assertEqual(len(list(self.directory.iterdir())), 1)

    def test_token_is_carried_in_the_url(self):
        from plugins.tts import media as medialib

        cfg = {"media": dict(self.cfg["media"], token="s3cret")}
        url = medialib.publish(cfg, self._source(), self.directory)
        self.assertIn("token=s3cret", url)

    def test_base_url_falls_back_to_localhost(self):
        from plugins.tts import media as medialib

        cfg = {"media": {"host": "0.0.0.0", "port": 8092}}
        self.assertEqual(medialib.base_url(cfg), "http://127.0.0.1:8092")

    # ------------------------------------------------------------------ prune
    def test_prune_drops_expired_and_excess_files(self):
        from plugins.tts import media as medialib

        self.directory.mkdir(parents=True, exist_ok=True)
        old = self.directory / "old.mp3"
        old.write_bytes(b"x")
        fresh = self.directory / "fresh.mp3"
        fresh.write_bytes(b"y")
        os.utime(old, (1, 1))
        cfg = {"media": {"keep_seconds": 3600, "keep_count": 10}}
        medialib.prune(cfg, self.directory)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())

    def test_prune_keeps_only_the_newest_count(self):
        from plugins.tts import media as medialib

        self.directory.mkdir(parents=True, exist_ok=True)
        for index in range(5):
            path = self.directory / f"part{index}.mp3"
            path.write_bytes(b"x")
            os.utime(path, (1000 + index, 1000 + index))
        medialib.prune({"media": {"keep_seconds": 0, "keep_count": 2}},
                       self.directory)
        self.assertEqual(sorted(p.name for p in self.directory.iterdir()),
                         ["part3.mp3", "part4.mp3"])

    # ---------------------------------------------------------------- resolve
    def test_resolve_refuses_traversal_and_foreign_types(self):
        from plugins.tts import media as medialib

        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / "ok.mp3").write_bytes(b"x")
        (self.directory / "notes.txt").write_bytes(b"x")
        self.assertIsNotNone(medialib.resolve(self.directory, "ok.mp3"))
        self.assertIsNone(medialib.resolve(self.directory, "../config.json"))
        self.assertIsNone(medialib.resolve(self.directory, ".hidden.mp3"))
        self.assertIsNone(medialib.resolve(self.directory, "notes.txt"))

    # ------------------------------------------------------------------- http
    def test_http_route_serves_audio_and_404s_the_rest(self):
        from fastapi.testclient import TestClient

        from plugins.tts import media as medialib

        medialib.publish(self.cfg, self._source(), self.directory)
        app = medialib.create_app(lambda: self.cfg, self.directory)
        client = TestClient(app)

        response = client.get("/v/web0_abc.mp3")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"ID3fake-audio")
        self.assertTrue(response.headers["content-type"].startswith("audio/"))
        self.assertEqual(client.get("/v/missing.mp3").status_code, 404)
        self.assertEqual(client.get("/v/config.json").status_code, 404)
        self.assertTrue(client.get("/healthz").json()["ok"])

    def test_http_route_enforces_the_token(self):
        from fastapi.testclient import TestClient

        from plugins.tts import media as medialib

        cfg = {"media": dict(self.cfg["media"], token="s3cret")}
        medialib.publish(cfg, self._source(), self.directory)
        client = TestClient(medialib.create_app(lambda: cfg, self.directory))
        self.assertEqual(client.get("/v/web0_abc.mp3").status_code, 403)
        self.assertEqual(
            client.get("/v/web0_abc.mp3", params={"token": "s3cret"}).status_code,
            200)

    # ------------------------------------------------------- plugin integration
    def test_button_urls_come_from_the_plugin_own_server(self):
        share = _FakeShare()
        plugin = self._plugin(share)
        source = self._source()
        plugin._synthesize = lambda *a, **k: (source, "openai_compatible")
        plugin._media_thread = object()  # the server is "running"

        result = plugin.web_speak("你好呀。", mode="direct")
        self.assertTrue(result["success"], result)
        self.assertTrue(result["url"].startswith("http://tts.test:8092/v/"))
        self.assertEqual(share.calls, [],
                         "read-aloud audio must not be copied into file_share")

    def test_file_share_is_only_a_fallback(self):
        share = _FakeShare()
        plugin = self._plugin(share)
        source = self._source()
        plugin._synthesize = lambda *a, **k: (source, "openai_compatible")
        plugin._media_thread = None  # the server could not start

        url = plugin._publish_audio(source)
        self.assertEqual(url, "http://share.test/f/whatever")
        self.assertEqual(len(share.calls), 1)

    def test_fallback_can_be_switched_off(self):
        share = _FakeShare()
        plugin = self._plugin(share)
        plugin._ensure_config().setdefault("media", {})["fallback_file_share"] = False
        plugin._media_thread = None
        self.assertEqual(plugin._publish_audio(self._source()), "")
        self.assertEqual(share.calls, [])


def _hermetic_config(plugin, root: Path) -> dict:
    """Pin a fake provider so tests never depend on ``config.yaml`` on disk.

    The shipped file is user-editable: it may list only ``deepseek`` with a
    blank key (the plugin then borrows the main model's key), which made these
    tests fail for reasons that had nothing to do with the code under test.
    ``enabled`` is pinned for the same reason: the shipped config turns the
    plugin off, which is a product decision, not what these tests pin.
    """
    cfg = plugin._ensure_config()
    cfg["enabled"] = True
    providers_cfg = cfg.setdefault("providers", {})
    providers_cfg["order"] = ["openai_compatible"]
    providers_cfg.setdefault("openai_compatible", {}).update({
        "enabled": True,
        "base_url": "https://tts.test/v1",
        "api_key": "test-key",
        "model": "tts-1",
        "voice": "alloy",
        "response_format": "wav",
    })
    for name in ("deepseek", "openai", "local"):
        providers_cfg.setdefault(name, {})["enabled"] = False
    web_cfg = cfg.setdefault("web", {})
    web_cfg["mode"] = "follow"
    web_cfg["max_chars"] = 1200
    # The shipped config may turn streaming off; the tests pin the defaults so
    # a local setting cannot change what is being asserted.
    web_cfg["stream"] = True
    web_cfg["button"] = True
    # No LLM rewrite inside tests (it would hit the mocked HTTP client).
    cfg.setdefault("text", {})["mode"] = "direct"
    paths = {"root": root, "cache": root / "cache",
             "tmp": root / "tmp", "out": root / "out",
             "media": root / "web_audio"}
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    plugin._paths = paths
    return cfg




class StreamSegmentsTest(unittest.TestCase):
    """``text.stream_segments``: parts leave as soon as they are decided.

    Streaming only pays off if a part is handed over *before* the producer is
    asked for the next piece, which is what these tests pin down.
    """

    def test_first_part_leaves_before_the_next_one_is_produced(self):
        seen = []

        def pieces():
            seen.append("first")
            yield "第一段话在这里。"
            seen.append("second")
            yield "第二段话在这里。"

        got = []
        for chunk in textlib.stream_segments(pieces(), max_chars=170,
                                             max_segments=3, min_chars=1):
            got.append((chunk, list(seen)))
        self.assertEqual(got[0], ("第一段话在这里。", ["first"]))
        self.assertEqual([chunk for chunk, _ in got],
                         ["第一段话在这里。", "第二段话在这里。"])

    def test_tiny_fragments_wait_for_the_floor(self):
        chunks = list(textlib.stream_segments(["嗯。", "好的呀。"], min_chars=6,
                                              max_segments=0))
        self.assertEqual(chunks, ["嗯。好的呀。"])

    def test_tail_folds_into_the_reserved_last_part(self):
        chunks = list(textlib.stream_segments(["一。", "二。", "三。", "四。"],
                                              max_segments=2, min_chars=1))
        self.assertEqual(chunks, ["一。", "二。三。四。"])

    def test_overlong_piece_is_split_before_it_is_yielded(self):
        chunks = list(textlib.stream_segments(["甲。" * 40], max_chars=20,
                                              max_segments=0, min_chars=0))
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 20 for chunk in chunks))

    def test_missing_punctuation_is_added_while_streaming(self):
        self.assertEqual(list(textlib.stream_segments(["你好呀"], min_chars=0,
                                                     max_segments=0)),
                         ["你好呀。"])


class StreamingRewriteTest(unittest.TestCase):
    """``text.llm.stream``: the JSON array is read as SSE.

    The point is overlap: part 1 must be usable while the model is still
    writing part 2, and a gateway that ignores ``stream`` must still work.
    """

    def setUp(self):
        self._orig_post = llm.requests.post
        self.addCleanup(lambda: setattr(llm.requests, "post", self._orig_post))
        self.posts = []

    def _config(self, **overrides):
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["text"]["llm"].update({
            "base_url": "https://llm.test/v1",
            "api_key": "k",
            "model": "rewrite-test",
            "stream": True,
        })
        cfg["text"]["llm"].update(overrides)
        return cfg

    def _serve(self, body):
        """``body`` is a list or a generator of SSE lines."""

        class Response:
            status_code = 200
            text = ""

            def iter_lines(self, decode_unicode=False):
                for line in body:
                    yield line

            def close(self):
                pass

        def fake_post(url, headers=None, json=None, timeout=None, stream=False):
            self.posts.append({"json": json, "stream": stream})
            return Response()

        llm.requests.post = fake_post

    @staticmethod
    def _sse(piece: str) -> str:
        return "data: " + json.dumps(
            {"choices": [{"delta": {"content": piece}}]}, ensure_ascii=False)

    def test_parts_arrive_before_the_array_finishes(self):
        seen: list = []
        pieces = ['["おはよう。"', ', "げんき？"', "]"]

        def lines():
            for piece in pieces:
                seen.append(piece)
                yield self._sse(piece)
            seen.append("done")
            yield "data: [DONE]"

        self._serve(lines())
        got = []
        for part in llm.iter_segments(self._config(), "早上好。", stream=True):
            got.append((part, list(seen)))
        self.assertEqual(got[0], ("おはよう。", ['["おはよう。"']))
        self.assertEqual([part for part, _ in got], ["おはよう。", "げんき？"])
        self.assertTrue(self.posts[0]["stream"])

    def test_prose_over_stream_still_becomes_one_part(self):
        def lines():
            yield self._sse("おはよう、")
            yield self._sse("げんき？")
            yield "data: [DONE]"

        self._serve(lines())
        parts = list(llm.iter_segments(self._config(), "早上好呀。"))
        self.assertEqual(parts, ["おはよう、げんき？"])

    def test_gateway_ignoring_stream_still_parses_the_json(self):
        body = json.dumps({"choices": [{"message": {
            "content": '["一。", "二。"]'}}]}, ensure_ascii=False)
        self._serve([body])
        parts = list(llm.iter_segments(self._config(), "第一句。第二句。"))
        self.assertEqual(parts, ["一。", "二。"])

    def test_truncated_array_flushes_the_unfinished_part(self):
        self._serve([self._sse('["一。", "二段目の途中')])
        parts = list(llm.iter_segments(self._config(), "第一句。第二句。"))
        self.assertEqual(parts, ["一。", "二段目の途中"])

    def test_stream_off_uses_the_blocking_request(self):
        class Response:
            status_code = 200
            text = ""

            def json(self):
                return {"choices": [{"message": {"content": '["一。"]'}}]}

        def fake_post(url, headers=None, json=None, timeout=None, stream=False):
            self.posts.append({"json": json, "stream": stream})
            return Response()

        llm.requests.post = fake_post
        parts = list(llm.iter_segments(self._config(stream=False),
                                       "第一句。", stream=True))
        self.assertEqual(parts, ["一。"])
        self.assertFalse(self.posts[0]["stream"])


class WebStreamTest(unittest.TestCase):
    """The WebUI speaker streams too: part 1 plays while part 2 is made.

    The generic bridge answers one JSON body per request, so the plugin hands
    out a token and the page polls it; the work itself happens in a worker
    thread.
    """

    def setUp(self):
        from types import SimpleNamespace

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._orig_post = providers.requests.post
        providers.requests.post = lambda *a, **k: _FakeResponse(_wav_bytes())
        self.addCleanup(lambda: setattr(providers.requests, "post",
                                        self._orig_post))
        self.namespace = SimpleNamespace

    def _plugin(self, **web):
        from plugins.tts import TTSPlugin

        plugin = TTSPlugin()
        plugin._ctx = self.namespace(plugin_manager=None, app_config=None)
        cfg = _hermetic_config(plugin, self.root)
        cfg.setdefault("web", {}).update(web)
        cfg.setdefault("text", {})["mode"] = "direct"
        return plugin

    def _wait(self, plugin, token, timeout=10.0):
        deadline = time.time() + timeout
        cursor = 0
        items: list = []
        poll = {"done": False}
        while time.time() < deadline:
            poll = plugin.web_stream_poll(token=token, cursor=cursor)
            self.assertTrue(poll["success"], poll)
            items.extend(poll["items"])
            cursor = poll["cursor"]
            if poll["done"]:
                return {**poll, "items": items}
            time.sleep(0.01)
        self.fail("stream did not finish")

    def test_status_reports_the_stream_switch(self):
        self.assertTrue(self._plugin().web_status()["stream"])
        self.assertFalse(self._plugin(stream=False).web_status()["stream"])

    def test_every_part_is_published_and_pollable(self):
        plugin = self._plugin()
        started = plugin.web_speak_stream("第一段话在这里呀真好啊。第二段话在这里呀也不错。",
                                          mode="direct")
        self.assertTrue(started["success"], started)
        self.assertTrue(started["token"])
        poll = self._wait(plugin, started["token"])
        self.assertEqual(len(poll["items"]), 2)
        self.assertTrue(all(item["url"] for item in poll["items"]))
        self.assertEqual(poll["segments"], 2)
        self.assertIn("第一段话在这里呀真好啊", poll["script"])
        self.assertIn("第二段话在这里呀也不错", poll["script"])

    def test_poll_returns_only_the_new_items(self):
        plugin = self._plugin()
        started = plugin.web_speak_stream("第一段话在这里呀真好啊。第二段话在这里呀也不错。",
                                          mode="direct")
        first = self._wait(plugin, started["token"])
        # Polling with the returned cursor must not repeat anything.
        again = plugin.web_stream_poll(token=started["token"],
                                       cursor=first["cursor"])
        self.assertEqual(again["items"], [])

    def test_unknown_token_is_reported(self):
        plugin = self._plugin()
        poll = plugin.web_stream_poll(token="nope", cursor=0)
        self.assertFalse(poll["success"])
        self.assertTrue(poll["error"])

    def test_cancel_aborts_the_part_in_flight(self):
        plugin = self._plugin()
        gate = threading.Event()
        calls: list = []
        real = plugin._synthesize

        def slow(chunk, tag="speech", language="", should_stop=None):
            calls.append(chunk)
            gate.wait(5)
            return real(chunk, tag=tag, language=language,
                        should_stop=should_stop)

        plugin._synthesize = slow
        started = plugin.web_speak_stream(
            "第一段话在这里呀真好啊。第二段话在这里呀也不错。第三段话在这里呀还可以。", mode="direct")
        token = started["token"]
        for _ in range(400):
            if calls:
                break
            time.sleep(0.01)
        self.assertEqual(len(calls), 1)
        plugin.web_stream_cancel(token=token)
        gate.set()
        poll = self._wait(plugin, token)
        self.assertTrue(poll["done"])
        # The part still streaming is dropped quietly: the listener pressed
        # stop, the listener gets silence, not an error toast.
        self.assertEqual(poll["error"], "")
        self.assertEqual(poll["items"], [])

    def test_stream_reuses_the_cached_script(self):
        plugin = self._plugin()
        calls: list = []
        original = plugin._iter_segments

        def counting(text, language="", force_mode=None):
            calls.append(text)
            return original(text, language=language, force_mode=force_mode)

        plugin._iter_segments = counting
        for _ in range(2):
            started = plugin.web_speak_stream("你好呀。", mode="direct")
            self._wait(plugin, started["token"])
        self.assertEqual(len(calls), 1)

    def test_stream_respects_the_same_guards_as_the_button(self):
        plugin = self._plugin(button=False)
        result = plugin.web_speak_stream("你好呀。", mode="direct")
        self.assertFalse(result["success"])
        self.assertNotIn("token", result)



class _FakeSocket:
    """Minimal stand-in for ``websockets.sync.client.ClientConnection``."""

    def __init__(self, frames):
        self.sent = []
        self.closed = False
        self._frames = list(frames)

    def send(self, payload):
        self.sent.append(json.loads(payload))

    def recv(self):
        if not self._frames:
            raise ConnectionError("socket ran out of frames")
        return self._frames.pop(0)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False

    def text_events(self):
        return [item["text"] for item in self.sent if item.get("event") == "text"]


class _FakeConnector:
    """Records the URL/headers of every socket opened."""

    def __init__(self, socket):
        self.socket = socket
        self.calls = []

    def __call__(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "timeout": timeout})
        return self.socket


class StreamedDownloadTest(unittest.TestCase):
    """The HTTP endpoint already streams audio; read it that way.

    ``resp.content`` waits for the last byte of the clip.  Draining
    ``iter_content`` instead means the first frames land immediately, a cancel
    cuts the transfer, and a body that stops early is a failure rather than a
    short clip the user hears as a sentence that is suddenly over.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name)
        self._orig_post = providers.requests.post
        self.addCleanup(lambda: setattr(providers.requests, "post",
                                        self._orig_post))

    def _config(self) -> dict:
        return {
            "providers": {
                "order": ["deepseek"],
                "deepseek": {"enabled": True,
                             "base_url": "https://api.deepseek.com",
                             "endpoint": "/v1/tools/tts",
                             "api_key": "secret",
                             "voice_id": "stella",
                             "format": "wav"},
            }
        }

    def test_body_is_read_in_chunks_and_the_response_is_closed(self):
        payload = _wav_bytes(0.05)
        resp = _FakeResponse(payload, chunk_size=13)
        posts = []

        def fake_post(url, headers=None, json=None, timeout=None, stream=False):
            posts.append(stream)
            return resp

        providers.requests.post = fake_post
        path, provider = providers.synthesize(self._config(), "はい", self.out)
        self.assertEqual(provider, "deepseek")
        self.assertEqual(posts, [True])
        self.assertGreater(resp.chunks_read, 1)
        self.assertTrue(resp.closed)
        self.assertEqual(path.read_bytes(), payload)

    def test_cancel_cuts_the_stream_and_never_falls_back(self):
        resp = _FakeResponse(_wav_bytes(0.5), chunk_size=8)
        providers.requests.post = lambda *a, **k: resp
        seen = {"calls": 0}

        def should_stop():
            seen["calls"] += 1
            return seen["calls"] > 2

        with self.assertRaises(providers.TTSAbort):
            providers.synthesize(self._config(), "はい", self.out,
                                 should_stop=should_stop)
        # Stopped after a couple of chunks instead of draining the whole clip.
        self.assertLess(resp.chunks_read, len(resp.content) // 8)
        self.assertTrue(resp.closed)

    def test_abort_is_not_treated_as_a_provider_failure(self):
        cfg = self._config()
        cfg["providers"]["order"] = ["deepseek", "openai"]
        cfg["providers"]["openai"] = {"enabled": True,
                                      "base_url": "https://api.openai.com/v1",
                                      "api_key": "secret"}
        calls = []

        def fake_post(url, headers=None, json=None, timeout=None, stream=False):
            calls.append(url)
            return _FakeResponse(_wav_bytes(), chunk_size=8)

        providers.requests.post = fake_post
        with self.assertRaises(providers.TTSAbort):
            providers.synthesize(cfg, "はい", self.out, should_stop=lambda: True)
        # No second provider was asked for the audio the caller just cancelled.
        self.assertEqual(len(calls), 1)

    def test_truncated_body_is_an_error_not_a_short_clip(self):
        payload = _wav_bytes(0.4)
        resp = _FakeResponse(payload[:120], content_length=len(payload))
        providers.requests.post = lambda *a, **k: resp
        with self.assertRaises(providers.TTSError) as ctx:
            providers.synthesize(self._config(), "はい", self.out)
        self.assertIn("truncated", str(ctx.exception))
        self.assertEqual(list(self.out.glob("*.wav")), [])


class WebSocketTransportTest(unittest.TestCase):
    """``wss://…/v1/tools/tts``: text goes out in pieces, PCM comes back."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name)
        self._orig_open = providers._ws_open
        self._orig_post = providers.requests.post
        self.addCleanup(lambda: setattr(providers, "_ws_open", self._orig_open))
        self.addCleanup(lambda: setattr(providers.requests, "post",
                                        self._orig_post))

        def no_http(*_args, **_kwargs):
            raise AssertionError("HTTP endpoint must not be used")

        providers.requests.post = no_http

    def _config(self, **deepseek) -> dict:
        cfg = {"enabled": True,
               "base_url": "https://api.deepseek.com",
               "endpoint": "/v1/tools/tts",
               "api_key": "secret",
               "voice_id": "stella",
               "format": "wav",
               "transport": "websocket"}
        cfg.update(deepseek)
        return {"providers": {"order": ["deepseek"], "deepseek": cfg}}

    def _connect(self, frames, **config):
        socket = _FakeSocket(frames)
        connector = _FakeConnector(socket)
        providers._ws_open = connector
        return socket, connector, self._config(**config)

    @staticmethod
    def _finish(code: str = "success", message: str = "") -> str:
        return json.dumps({"event": "finish", "code": code, "message": message})

    def test_pcm_frames_are_wrapped_into_a_wav(self):
        pcm = b"\x01\x00" * 480
        socket, connector, cfg = self._connect([pcm, self._finish()])
        path, provider = providers.synthesize(cfg, "こんにちは。", self.out)
        self.assertEqual(provider, "deepseek")
        self.assertEqual(path.suffix, ".wav")
        self.assertEqual(socket.text_events(), ["こんにちは。"])
        self.assertEqual(socket.sent[-1], {"event": "finish_text"})
        with wave.open(str(path), "rb") as handle:
            self.assertEqual(handle.getframerate(), 24000)
            self.assertEqual(handle.getnchannels(), 1)
            self.assertAlmostEqual(handle.getnframes(), 480, places=0)
        url = connector.calls[0]["url"]
        self.assertTrue(url.startswith("wss://api.deepseek.com/v1/tools/tts?"))
        self.assertIn("format=pcm", url)
        self.assertIn("voice_id=stella", url)
        self.assertEqual(connector.calls[0]["headers"]["Authorization"],
                         "Bearer secret")
        self.assertTrue(socket.closed)

    def test_long_script_is_pushed_in_sentence_sized_pieces(self):
        socket, _connector, cfg = self._connect(
            [b"\x00\x00" * 200, self._finish()], ws_chunk_chars=20)
        text = "第一句话在这里呀。第二句话也在这里。第三句话还在前面。"
        providers.synthesize(cfg, text, self.out)
        pieces = socket.text_events()
        self.assertGreater(len(pieces), 1)
        self.assertEqual("".join(pieces), text)
        self.assertTrue(all(len(piece) <= 20 for piece in pieces))

    def test_error_code_fails_without_writing_audio(self):
        _socket, _connector, cfg = self._connect(
            [self._finish("content_filter", "Content Exists Risk")])
        with self.assertRaises(providers.TTSError) as ctx:
            providers.synthesize(cfg, "はい", self.out)
        self.assertIn("content_filter", str(ctx.exception))
        self.assertEqual(list(self.out.glob("*.wav")), [])

    def test_cancel_stops_pushing_text(self):
        socket, _connector, cfg = self._connect(
            [b"\x00\x00" * 100, self._finish()], ws_chunk_chars=20)
        should_stop = lambda: len(socket.text_events()) > 0
        with self.assertRaises(providers.TTSAbort):
            providers.synthesize(cfg, "第一句话在这里。第二句话也在这里。第三句话还在。",
                                 self.out, should_stop=should_stop)
        self.assertEqual(len(socket.text_events()), 1)

    def test_ws_url_is_derived_from_the_http_base(self):
        self.assertEqual(providers._ws_url("https://api.deepseek.com", "/v1/tools/tts"),
                         "wss://api.deepseek.com/v1/tools/tts")
        self.assertEqual(providers._ws_url("http://127.0.0.1:9000/", "/v1/tools/tts"),
                         "ws://127.0.0.1:9000/v1/tools/tts")

    def test_explicit_ws_url_wins(self):
        socket, connector, cfg = self._connect(
            [b"\x00\x00" * 400, self._finish()],
            ws_url="wss://proxy.example/tts")
        providers.synthesize(cfg, "はい", self.out)
        self.assertTrue(connector.calls[0]["url"].startswith("wss://proxy.example/tts?"))


class WebStreamAbortTest(unittest.TestCase):
    """Pressing stop mid-stream ends the session quietly, not with an error."""

    def setUp(self):
        from types import SimpleNamespace

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.namespace = SimpleNamespace

    def _plugin(self):
        from plugins.tts import TTSPlugin

        plugin = TTSPlugin()
        plugin._ctx = self.namespace(plugin_manager=None, app_config=None)
        cfg = _hermetic_config(plugin, self.root)
        cfg.setdefault("text", {})["mode"] = "direct"
        return plugin

    def test_aborted_synthesis_reports_no_error(self):
        plugin = self._plugin()

        def aborted(chunk, tag="speech", language="", should_stop=None):
            raise providers.TTSAbort("stopped")

        plugin._synthesize = aborted
        started = plugin.web_speak_stream("第一段话在这里呀真好啊。第二段话在这里呀也不错。", mode="direct")
        token = started["token"]
        for _ in range(400):
            poll = plugin.web_stream_poll(token=token, cursor=0)
            if poll.get("done"):
                break
            time.sleep(0.01)
        self.assertTrue(poll["done"])
        self.assertEqual(poll["error"], "")
        self.assertEqual(poll["items"], [])



class ThinkingLatencyTest(unittest.TestCase):
    """The rewrite must not think before it answers.

    A reasoning model spends seconds on ``reasoning_content`` while the visible
    answer stays empty, and nothing can be spoken before that text arrives.  The
    request therefore disables thinking, and a gateway that does not know the
    field is retried without it instead of falling back to direct reading.
    """

    def setUp(self):
        self._orig_post = llm.requests.post
        self.addCleanup(lambda: setattr(llm.requests, "post", self._orig_post))
        self.posts = []

    def _config(self, **overrides):
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["text"]["llm"].update({
            "base_url": "https://llm.test/v1",
            "api_key": "k",
            "model": "rewrite-test",
        })
        cfg["text"]["llm"].update(overrides)
        return cfg

    @staticmethod
    def _sse(piece: str) -> str:
        return "data: " + json.dumps(
            {"choices": [{"delta": {"content": piece}}]}, ensure_ascii=False)

    def _serve(self, body, reject_first: str = ""):
        """Answer ``body``; when ``reject_first`` is set the 1st call is a 400."""

        class Response:
            def __init__(self, status, text):
                self.status_code = status
                self.text = text

            def iter_lines(self, decode_unicode=False):
                for line in body:
                    yield line

            def json(self):
                return {"choices": [{"message": {"content": '["一。"]'}}]}

            def close(self):
                pass

        def fake_post(url, headers=None, json=None, timeout=None, stream=False):
            self.posts.append({"json": json, "stream": stream})
            if reject_first and len(self.posts) == 1:
                return Response(400, reject_first)
            return Response(200, "")

        llm.requests.post = fake_post

    def test_thinking_is_disabled_by_default(self):
        self._serve([self._sse('["おはよう。"]'), "data: [DONE]"])
        list(llm.iter_segments(self._config(), "早上好。"))
        self.assertEqual(self.posts[0]["json"]["thinking"], {"type": "disabled"})

    def test_thinking_can_be_turned_back_on(self):
        self._serve([self._sse('["おはよう。"]'), "data: [DONE]"])
        list(llm.iter_segments(self._config(thinking=True), "早上好。"))
        self.assertEqual(self.posts[0]["json"]["thinking"], {"type": "enabled"})

    def test_streaming_retries_without_the_field_when_rejected(self):
        self._serve(
            [self._sse('["おはよう。"]'), "data: [DONE]"],
            reject_first="Unrecognized request argument supplied: thinking")
        parts = list(llm.iter_segments(self._config(), "早上好。"))
        self.assertEqual(parts, ["おはよう。"])
        self.assertEqual(len(self.posts), 2)
        self.assertNotIn("thinking", self.posts[1]["json"])
        self.assertTrue(self.posts[1]["stream"])

    def test_blocking_request_retries_without_the_field_when_rejected(self):
        self._serve(
            [json.dumps({"choices": [{"message": {"content": '["一。"]'}}]},
                        ensure_ascii=False)],
            reject_first="invalid parameter: thinking is not supported")
        parts = list(llm.iter_segments(self._config(stream=False), "第一句。"))
        self.assertEqual(parts, ["一。"])
        self.assertEqual(len(self.posts), 2)
        self.assertNotIn("thinking", self.posts[1]["json"])
        self.assertFalse(self.posts[1]["stream"])

    def test_unrelated_400_is_not_retried(self):
        class Response:
            status_code = 400
            text = "insufficient balance"

            def iter_lines(self, decode_unicode=False):
                return iter(())

            def json(self):
                return {}

            def close(self):
                pass

        def fake_post(url, headers=None, json=None, timeout=None, stream=False):
            self.posts.append({"json": json, "stream": stream})
            return Response()

        llm.requests.post = fake_post
        with self.assertRaises(llm.RewriteError):
            list(llm.iter_segments(self._config(), "早上好。"))
        # Both attempts (the SSE one and the blocking fallback) kept the field:
        # only a *thinking* complaint justifies dropping it.
        self.assertTrue(all("thinking" in post["json"] for post in self.posts))

    def test_defaults_ship_with_thinking_off(self):
        self.assertFalse(DEFAULT_CONFIG["text"]["llm"]["thinking"])
        self.assertEqual(DEFAULT_CONFIG["text"]["llm"]["first_segment_chars"], 40)


class FastStartTest(unittest.TestCase):
    """Part 1 is cut short so playback starts about a second after the click."""

    def test_first_part_is_cut_at_a_sentence_end(self):
        parts = list(textlib.stream_segments(
            ["あ。いい。うう。"], max_chars=170, max_segments=3,
            min_chars=1, first_chars=4))
        self.assertEqual(parts, ["あ。", "いい。うう。"])

    def test_no_sentence_boundary_means_no_cut(self):
        parts = list(textlib.stream_segments(
            ["あああああ"], max_chars=170, max_segments=3,
            min_chars=1, first_chars=4))
        self.assertEqual(parts, ["あああああ。"])

    def test_single_voice_cap_is_never_split(self):
        parts = list(textlib.stream_segments(
            ["あ。いい。うう。"], max_chars=170, max_segments=1,
            min_chars=1, first_chars=4))
        self.assertEqual(parts, ["あ。いい。うう。"])

    def test_nothing_is_lost(self):
        source = "あ。いい。うう。ええ。おお。"
        parts = list(textlib.stream_segments(
            [source], max_chars=170, max_segments=0,
            min_chars=1, first_chars=4))
        self.assertEqual("".join(parts), source)
        self.assertEqual(parts[0], "あ。")

    def test_zero_keeps_the_old_behaviour(self):
        parts = list(textlib.stream_segments(
            ["あ。いい。うう。"], max_chars=170, max_segments=3,
            min_chars=1, first_chars=0))
        self.assertEqual(parts, ["あ。いい。うう。"])

    def test_short_first_part_is_left_alone(self):
        parts = list(textlib.stream_segments(
            ["あ。", "いい。うう。ええ。"], max_chars=170, max_segments=0,
            min_chars=1, first_chars=40))
        self.assertEqual(parts, ["あ。", "いい。うう。ええ。"])


class _Chat:
    """Stand-in for the adapter's ``ChatContext`` (only ``key`` matters here)."""

    def __init__(self, key: str = "group:1"):
        self.key = key
        self.message_type = "group"
        self.group_id = 1
        self.user_id = 2


class _HookAdapter(_FakeAdapter):
    """Adapter that reports ``qq:reply_sent``, like the real QQ one."""

    REPLY_SENT_HOOK = "qq:reply_sent"

    def __init__(self, ok: bool = True):
        super().__init__(ok)
        self.sent_at = None

    def current_chat(self):
        return _Chat()

    def last_reply_sent(self, key):
        return self.sent_at


class AfterReplyOrderTest(unittest.TestCase):
    """The automatic voice must come *after* the reply text, never inside it."""

    def setUp(self):
        from types import SimpleNamespace

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._orig_post = providers.requests.post
        providers.requests.post = lambda *a, **k: _FakeResponse(_wav_bytes(0.2))
        self.addCleanup(lambda: setattr(providers.requests, "post",
                                        self._orig_post))
        self.namespace = SimpleNamespace
        self.adapter = _HookAdapter()
        self.spoken: list = []

    def _plugin(self, **trigger):
        from plugins.tts import TTSPlugin

        plugin = TTSPlugin()
        plugin._ctx = self.namespace(
            plugin_manager=self.namespace(
                plugins=[self.namespace(name="qq_adapter",
                                        _adapter=self.adapter)]),
            app_config=None)
        cfg = _hermetic_config(plugin, self.root)
        cfg["trigger"].update({"auto": True, "min_chars": 0, "max_chars": 0,
                               "delay": 0, "after_reply": True,
                               "reply_timeout": 60.0})
        cfg["trigger"].update(trigger)
        plugin._record_file = lambda path: path
        # Delivery itself is covered above; here only the *ordering* matters.
        plugin._auto_speak = lambda chat, text, delay: self.spoken.append(text)
        self.addCleanup(plugin._cancel_pending_auto)
        return plugin

    def _wait(self, predicate, timeout: float = 2.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False

    def test_the_voice_waits_for_the_text(self):
        plugin = self._plugin()
        plugin._on_message_after(answer="要朗读的回复呀，真好啊。")
        # Queued, nothing spoken: the reply text has not been sent yet.
        self.assertEqual(self.spoken, [])
        self.assertIn("group:1", plugin._pending_auto)
        plugin._on_reply_sent(key="group:1", answer="要朗读的回复呀，真好啊。")
        self.assertTrue(self._wait(lambda: self.spoken))
        self.assertEqual(self.spoken, ["要朗读的回复呀，真好啊。"])
        self.assertEqual(plugin._pending_auto, {})

    def test_another_reply_does_not_release_the_queue(self):
        plugin = self._plugin()
        plugin._on_message_after(answer="要朗读的回复呀，真好啊。")
        plugin._on_reply_sent(key="group:1", answer="完全不同的另一条回复。")
        self.assertEqual(self.spoken, [])
        self.assertIn("group:1", plugin._pending_auto)

    def test_a_never_sent_reply_is_not_read_out_on_timeout(self):
        plugin = self._plugin()
        plugin._on_message_after(answer="要朗读的回复呀，真好啊。")
        self.adapter.sent_at = None  # the adapter delivered nothing
        plugin._after_reply_timeout("group:1")
        time.sleep(0.05)
        self.assertEqual(self.spoken, [])
        self.assertEqual(plugin._pending_auto, {})

    def test_a_delivered_reply_speaks_on_timeout(self):
        plugin = self._plugin()
        plugin._on_message_after(answer="要朗读的回复呀，真好啊。")
        self.adapter.sent_at = time.monotonic()
        plugin._after_reply_timeout("group:1")
        self.assertTrue(self._wait(lambda: self.spoken))

    def test_delay_only_mode_still_works(self):
        plugin = self._plugin(after_reply=False)
        plugin._on_message_after(answer="要朗读的回复呀，真好啊。")
        self.assertTrue(self._wait(lambda: self.spoken))
        self.assertEqual(plugin._pending_auto, {})

    def test_an_adapter_without_the_hook_uses_the_delay(self):
        self.adapter = _FakeAdapter()
        plugin = self._plugin()
        plugin._on_message_after(answer="要朗读的回复呀，真好啊。")
        self.assertTrue(self._wait(lambda: self.spoken))
        self.assertEqual(plugin._pending_auto, {})

    def test_no_reply_sentinel_is_never_queued(self):
        plugin = self._plugin()
        plugin._on_message_after(answer="[NO_REPLY]")
        self.assertEqual(plugin._pending_auto, {})
        self.assertEqual(self.spoken, [])

    def test_a_new_turn_replaces_the_stale_job(self):
        plugin = self._plugin()
        plugin._on_message_after(answer="第一条要朗读的回复呀。")
        plugin._on_message_after(answer="第二条要朗读的回复呀。")
        self.assertEqual(len(plugin._pending_auto), 1)
        plugin._on_reply_sent(key="group:1", answer="第二条要朗读的回复呀。")
        self.assertTrue(self._wait(lambda: self.spoken))
        self.assertEqual(self.spoken, ["第二条要朗读的回复呀。"])

    def test_on_load_wires_the_hook_and_the_event_releases_the_job(self):
        from src.hooks import HookManager
        from plugins.tts import TTSPlugin

        class _Registries:
            def register(self, *args, **kwargs):
                return None

        hooks = HookManager()
        plugin = TTSPlugin()
        plugin._ctx = self.namespace(
            plugin_manager=self.namespace(
                plugins=[self.namespace(name="qq_adapter",
                                        _adapter=self.adapter)]),
            app_config=None, hook_manager=hooks,
            tool_registry=_Registries(), command_registry=_Registries())
        plugin.on_load(plugin._ctx)
        cfg = _hermetic_config(plugin, self.root)
        cfg["trigger"].update({"auto": True, "min_chars": 0, "max_chars": 0,
                               "delay": 0, "after_reply": True,
                               "reply_timeout": 60.0})
        plugin._auto_speak = lambda chat, text, delay: self.spoken.append(text)
        self.addCleanup(plugin._cancel_pending_auto)

        self.assertTrue(hooks.has("qq:reply_sent"))
        plugin._on_message_after(answer="要朗读的回复呀，真好啊。")
        self.assertEqual(self.spoken, [])
        hooks.emit("qq:reply_sent", key="group:1",
                   answer="要朗读的回复呀，真好啊。")
        self.assertTrue(self._wait(lambda: self.spoken))
        self.assertEqual(self.spoken, ["要朗读的回复呀，真好啊。"])


class ReplySentHookTest(unittest.TestCase):
    """``qq_adapter`` side: the signal, its payload and the delivery record."""

    def _adapter(self):
        from plugins.qq_adapter.adapter import QQAdapter

        adapter = object.__new__(QQAdapter)
        adapter._lock = threading.RLock()
        adapter._last_reply_sent = {}
        adapter._hook_manager = None
        return adapter

    def test_the_hook_fires_with_a_plain_payload(self):
        from src.hooks import HookManager

        adapter = self._adapter()
        hooks = HookManager()
        calls: list = []
        hooks.on("qq:reply_sent", lambda **kw: calls.append(kw))
        adapter._hook_manager = hooks
        adapter._notify_reply_sent("group:1", "答案在这里呀。", _Chat())
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["key"], "group:1")
        self.assertEqual(calls[0]["answer"], "答案在这里呀。")
        # A hook may be forwarded to a remote host: nothing unpicklable.
        self.assertEqual(set(calls[0]),
                         {"key", "answer", "message_type", "group_id", "user_id"})

    def test_delivery_is_recorded_even_without_listeners(self):
        adapter = self._adapter()
        adapter._notify_reply_sent("group:1", "答案。", None)
        self.assertIsNotNone(adapter.last_reply_sent("group:1"))
        self.assertIsNone(adapter.last_reply_sent("group:2"))

    def test_the_event_name_is_discoverable(self):
        from plugins.qq_adapter.adapter import QQAdapter

        self.assertEqual(QQAdapter.REPLY_SENT_HOOK, "qq:reply_sent")
        self.assertEqual(getattr(_HookAdapter(), "REPLY_SENT_HOOK"), "qq:reply_sent")


class GPTSoVITSProviderTest(unittest.TestCase):
    """GPT-SoVITS ``api_v2.py``: POST /tts carrying the reference clip."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name)
        self._orig_post = providers.requests.post
        self.addCleanup(lambda: setattr(providers.requests, "post",
                                        self._orig_post))
        self.calls = []

    def _config(self, **overrides) -> dict:
        cfg = {
            "enabled": True,
            "base_url": "http://127.0.0.1:9880",
            "endpoint": "/tts",
            "ref_audio_path": "ref_audio/ja.wav",
            "prompt_text": "こんにちは。",
            "prompt_lang": "ja",
            "text_lang": "ja",
            "text_split_method": "cut5",
            "media_type": "wav",
            "speed_factor": 1.1,
        }
        cfg.update(overrides)
        return {"providers": {"order": ["gpt_sovits"], "gpt_sovits": cfg}}

    def _serve(self):
        def fake_post(url, headers=None, json=None, timeout=None, stream=False):
            self.calls.append({"url": url, "headers": headers, "json": json,
                               "timeout": timeout, "stream": stream})
            return _FakeResponse(_wav_bytes())
        providers.requests.post = fake_post

    def test_payload_carries_reference_audio_and_languages(self):
        self._serve()
        path, provider = providers.synthesize(self._config(), "こんにちは。",
                                              self.out)
        self.assertEqual(provider, "gpt_sovits")
        self.assertEqual(path.suffix, ".wav")
        call = self.calls[0]
        self.assertEqual(call["url"], "http://127.0.0.1:9880/tts")
        self.assertTrue(call["stream"])
        self.assertEqual(call["json"]["text"], "こんにちは。")
        self.assertEqual(call["json"]["ref_audio_path"], "ref_audio/ja.wav")
        self.assertEqual(call["json"]["prompt_lang"], "ja")
        self.assertEqual(call["json"]["text_lang"], "ja")
        self.assertEqual(call["json"]["text_split_method"], "cut5")
        self.assertEqual(call["json"]["media_type"], "wav")
        self.assertAlmostEqual(call["json"]["speed_factor"], 1.1)

    def test_missing_reference_audio_is_skipped(self):
        self._serve()
        cfg = self._config(ref_audio_path="")
        with self.assertRaises(providers.TTSError):
            providers.synthesize(cfg, "こんにちは。", self.out)
        # Never asked the server for a request that cannot succeed.
        self.assertEqual(self.calls, [])

    def test_aux_refs_and_extra_fields_are_merged(self):
        self._serve()
        cfg = self._config(aux_ref_audio_paths=["ref_audio/b.wav"],
                           extra={"sample_steps": 32, "repetition_penalty": 1.3})
        providers.synthesize(cfg, "你好。", self.out)
        payload = self.calls[0]["json"]
        self.assertEqual(payload["aux_ref_audio_paths"], ["ref_audio/b.wav"])
        self.assertEqual(payload["sample_steps"], 32)
        self.assertAlmostEqual(payload["repetition_penalty"], 1.3)

    def test_raw_pcm_uses_the_configured_sample_rate(self):
        def fake_post(url, headers=None, json=None, timeout=None, stream=False):
            return _FakeResponse(b"\x01\x00" * 320, content_type="audio/pcm")
        providers.requests.post = fake_post
        path, _provider = providers.synthesize(
            self._config(media_type="raw", sample_rate=32000), "你好。", self.out)
        with wave.open(str(path), "rb") as handle:
            self.assertEqual(handle.getframerate(), 32000)
            self.assertEqual(handle.getnframes(), 320)

    def test_authorization_header_is_optional(self):
        self._serve()
        providers.synthesize(self._config(api_key="tok"), "你好。", self.out)
        self.assertEqual(self.calls[0]["headers"].get("Authorization"),
                         "Bearer tok")


class StepfunProviderTest(unittest.TestCase):
    """StepFun ``POST /audio/speech``: voice, format and the ``instruction`` rule."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name)
        self._orig_post = providers.requests.post
        self.addCleanup(lambda: setattr(providers.requests, "post",
                                        self._orig_post))
        self.calls = []

    def _config(self, **overrides) -> dict:
        cfg = {
            "enabled": True,
            "base_url": "https://api.stepfun.com/v1",
            "api_key": "sk-step",
            "model": "stepaudio-3-tts",
            "voice": "yuanqishaonv",
            "response_format": "mp3",
            "sample_rate": 24000,
            "speed": 1.0,
            "volume": 1.0,
            "instruction": "温柔一点，语速自然。",
        }
        cfg.update(overrides)
        return {"providers": {"order": ["stepfun"], "stepfun": cfg}}

    def _serve(self):
        def fake_post(url, headers=None, json=None, timeout=None, stream=False):
            self.calls.append({"url": url, "headers": headers, "json": json})
            return _FakeResponse(b"ID3" + b"\x00" * 600, content_type="audio/mpeg")

        providers.requests.post = fake_post

    def test_payload_carries_the_voice_format_and_instruction(self):
        self._serve()
        path, provider = providers.synthesize(self._config(), "你好呀", self.out)
        self.assertEqual(provider, "stepfun")
        self.assertEqual(path.suffix, ".mp3")
        call = self.calls[0]
        self.assertEqual(call["url"], "https://api.stepfun.com/v1/audio/speech")
        self.assertEqual(call["headers"]["Authorization"], "Bearer sk-step")
        payload = call["json"]
        self.assertEqual(payload["input"], "你好呀")
        self.assertEqual(payload["voice"], "yuanqishaonv")
        self.assertEqual(payload["response_format"], "mp3")
        self.assertEqual(payload["sample_rate"], 24000)
        self.assertEqual(payload["text_normalization"], "enhanced")
        self.assertEqual(payload["instruction"], "温柔一点，语速自然。")

    def test_older_models_never_receive_the_instruction_field(self):
        self._serve()
        providers.synthesize(self._config(model="stepaudio-1-tts"), "你好呀",
                             self.out)
        self.assertNotIn("instruction", self.calls[0]["json"])

    def test_instruction_is_capped_at_the_documented_limit(self):
        self._serve()
        providers.synthesize(self._config(instruction="温" * 900), "你好呀",
                             self.out)
        self.assertLessEqual(len(self.calls[0]["json"]["instruction"]), 480)

    def test_speed_and_volume_are_clamped(self):
        self._serve()
        providers.synthesize(self._config(speed=9, volume=-3), "你好呀", self.out)
        payload = self.calls[0]["json"]
        self.assertEqual(payload["speed"], 2.0)
        self.assertEqual(payload["volume"], 0.0)

    def test_extra_fields_are_merged_without_overriding_the_payload(self):
        self._serve()
        providers.synthesize(self._config(extra={"voice": "hijack", "seed": 7}),
                             "你好呀", self.out)
        payload = self.calls[0]["json"]
        self.assertEqual(payload["voice"], "yuanqishaonv")
        self.assertEqual(payload["seed"], 7)

    def test_model_preset_key_is_reused_when_the_block_is_empty(self):
        preset = {"active": "step-5",
                  "models": [{"id": "step-5",
                              "base_url": "https://api.stepfun.com/v1",
                              "api_key": "preset-key"}]}
        with mock.patch.object(providers, "_model_presets", lambda: preset):
            self._serve()
            providers.synthesize(self._config(api_key=""), "你好呀", self.out)
        self.assertEqual(self.calls[0]["headers"]["Authorization"],
                         "Bearer preset-key")

    def test_credentials_prefer_block_then_environment_then_preset(self):
        preset = {"models": [{"id": "x", "base_url": "https://api.stepfun.com/v1",
                              "api_key": "preset-key"}]}
        with mock.patch.object(providers, "_model_presets", lambda: preset):
            with mock.patch.dict(os.environ, {"STEPFUN_API_KEY": "env-key"}):
                self.assertEqual(
                    providers.stepfun_credentials({"api_key": "block-key"})["api_key"],
                    "block-key")
                self.assertEqual(providers.stepfun_credentials({})["api_key"],
                                 "env-key")
            with mock.patch.dict(os.environ, {"STEPFUN_API_KEY": "",
                                              "STEP_API_KEY": ""}):
                self.assertEqual(providers.stepfun_credentials({})["api_key"],
                                 "preset-key")


class StepfunVoiceLibraryTest(unittest.TestCase):
    """Official voices, cloned voices and the clone/preview flow."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self._orig_post = voicelib.requests.post
        self._orig_get = voicelib.requests.get
        self.addCleanup(lambda: setattr(voicelib.requests, "post", self._orig_post))
        self.addCleanup(lambda: setattr(voicelib.requests, "get", self._orig_get))
        self.posted = []

    def _config(self, **overrides) -> dict:
        cfg = {"enabled": True, "api_key": "sk-step",
               "base_url": "https://api.stepfun.com/v1",
               "model": "stepaudio-3-tts", "voice": "yuanqishaonv",
               "clone_model": "step-tts-2", "timeout": 60}
        cfg.update(overrides)
        return {"providers": {"order": ["stepfun"], "stepfun": cfg}}

    def _no_credentials(self):
        return (mock.patch.object(providers, "_model_presets", lambda: {}),
                mock.patch.dict(os.environ, {"STEPFUN_API_KEY": "",
                                             "STEP_API_KEY": ""}))

    def test_catalog_without_credentials_explains_why(self):
        preset_patch, env_patch = self._no_credentials()
        with preset_patch, env_patch:
            result = voicelib.catalog({"providers": {"stepfun": {}}}, self.dir)
        self.assertFalse(result["available"])
        self.assertTrue(result["error"])

    def test_system_voices_are_sorted_with_chinese_names_first(self):
        class Response:
            status_code = 200
            content = b"{}"

            def json(self):
                return {
                    "voices": ["voice_b", "voice_a"],
                    "voices-details": {
                        "voice_b": {"voice-name": "Alice"},
                        "voice_a": {"voice-name": "千雪"},
                    },
                }

        voicelib.requests.get = lambda *a, **k: Response()
        voices = voicelib.system_voices(self._config(), refresh=True)
        self.assertEqual([item["id"] for item in voices], ["voice_a", "voice_b"])

    def test_clone_normalises_the_clip_and_remembers_the_voice(self):
        def fake_post(url, headers=None, json=None, data=None, files=None,
                      timeout=None, **kwargs):
            self.posted.append(url)
            if url.endswith("/files"):
                return _FakeResponse(b'{"id": "file_1"}',
                                     content_type="application/json")
            return _FakeResponse(b'{"id": "voice_1", "duplicated": false}',
                                 content_type="application/json")

        voicelib.requests.post = fake_post
        result = voicelib.clone(self._config(), self.dir, "千雪",
                                _wav_bytes(6.0))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["voice"]["id"], "voice_1")
        stored = voicelib.load_voices(self.dir)
        self.assertEqual(stored[0]["id"], "voice_1")
        self.assertEqual(stored[0]["name"], "千雪")
        self.assertEqual(len(self.posted), 2)

    def test_short_reference_is_rejected_before_any_upload(self):
        def fake_post(*a, **k):
            self.posted.append("called")
            return _FakeResponse(b"{}", content_type="application/json")

        voicelib.requests.post = fake_post
        result = voicelib.clone(self._config(), self.dir, "太短",
                                _wav_bytes(2.0))
        self.assertFalse(result["ok"])
        self.assertIn("5", result["error"])
        self.assertEqual(self.posted, [])

    def test_preview_returns_the_audio_inline(self):
        sample = base64.b64encode(_wav_bytes(0.3)).decode("ascii")
        body = json.dumps({"sample_audio": sample, "sample_text": "你好"}).encode()

        def fake_post(url, headers=None, json=None, data=None, files=None,
                      timeout=None, **kwargs):
            if url.endswith("/files"):
                return _FakeResponse(b'{"id": "file_1"}',
                                     content_type="application/json")
            return _FakeResponse(body, content_type="application/json")

        voicelib.requests.post = fake_post
        result = voicelib.preview(self._config(), _wav_bytes(6.0),
                                  sample_text="你好")
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["audio"].startswith(b"RIFF"))
        self.assertEqual(result["text"], "你好")

    def test_local_store_keeps_the_newest_voice_first(self):
        voicelib.save_voice(self.dir, {"id": "a", "name": "A"})
        voicelib.save_voice(self.dir, {"id": "b", "name": "B"})
        voicelib.save_voice(self.dir, {"id": "a", "name": "A2"})
        stored = voicelib.load_voices(self.dir)
        self.assertEqual([item["id"] for item in stored], ["a", "b"])
        self.assertEqual(stored[0]["name"], "A2")


class ConfigStoreTest(unittest.TestCase):
    """Panel saves must keep comments and the ``config_ui`` block alive."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "config.yaml"
        self.path.write_text(
            "# keep me\n"
            "enabled: true\n"
            "text:\n  mode: llm\n"
            "providers:\n  order: [deepseek]\n"
            "config_ui:\n  title: 语音合成\n  sections: []\n",
            encoding="utf-8")
        from plugins.tts import config_store
        self.store = config_store

    def _data(self) -> dict:
        import yaml
        return yaml.safe_load(self.path.read_text(encoding="utf-8"))

    def test_nested_values_are_written_while_comments_and_ui_survive(self):
        self.store.set_values({
            "providers.gpt_sovits.base_url": "http://127.0.0.1:9880",
            "providers.gpt_sovits.ref_audio_path": "ref.wav",
        }, self.path)
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("# keep me", text)
        self.assertIn("config_ui", text)
        data = self._data()
        self.assertEqual(data["providers"]["gpt_sovits"]["ref_audio_path"],
                         "ref.wav")
        self.assertEqual(data["providers"]["order"], ["deepseek"])
        self.assertEqual(data["config_ui"]["title"], "语音合成")

    def test_config_ui_is_not_writable_from_the_panel(self):
        with self.assertRaises(self.store.ConfigStoreError):
            self.store.set_values({"config_ui.title": "hacked"}, self.path)

    def test_empty_update_is_rejected(self):
        with self.assertRaises(self.store.ConfigStoreError):
            self.store.set_values({}, self.path)

    def test_broken_raw_yaml_never_replaces_the_file(self):
        before = self.path.read_text(encoding="utf-8")
        with self.assertRaises(self.store.ConfigStoreError):
            self.store.write_raw("text: [unclosed\n", self.path)
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)

    def test_backup_copies_the_current_file(self):
        backup = self.store.backup(self.path)
        self.assertTrue(backup)
        self.assertTrue(Path(backup).is_file())
        self.assertIn("# keep me", Path(backup).read_text(encoding="utf-8"))


class PanelApiTest(unittest.TestCase):
    """The panel's JSON API, exercised through FastAPI's test client."""

    def setUp(self):
        from types import SimpleNamespace
        from fastapi.testclient import TestClient
        from plugins.tts import panel as panel_mod

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.audio = Path(self._tmp.name) / "panel_audio"
        self.audio.mkdir()
        self.config = copy.deepcopy(DEFAULT_CONFIG)
        self.config["providers"]["order"] = ["gpt_sovits"]
        self.config["providers"]["gpt_sovits"]["ref_audio_path"] = "ref.wav"
        plugin = SimpleNamespace(
            _paths={"root": Path(self._tmp.name), "cache": Path(self._tmp.name)},
            _ensure_config=lambda: self.config,
            _app_config=lambda: None,
        )
        self.panel_mod = panel_mod
        app = panel_mod.build_app(plugin, audio_dir=self.audio)
        self.assertIsNotNone(app)
        self.client = TestClient(app)

    def test_overview_reports_providers_and_order(self):
        data = self.client.get("/api/overview").json()
        self.assertTrue(data["success"])
        self.assertEqual(data["order"], ["gpt_sovits"])
        names = [row["name"] for row in data["providers"]]
        self.assertIn("gpt_sovits", names)
        row = next(row for row in data["providers"] if row["name"] == "gpt_sovits")
        self.assertTrue(row["usable"])

    def test_config_endpoint_returns_effective_config(self):
        data = self.client.get("/api/config").json()
        self.assertTrue(data["success"])
        self.assertEqual(data["config"]["providers"]["gpt_sovits"]["text_lang"],
                         "auto")

    def test_api_keys_are_masked_in_the_response(self):
        self.config["providers"]["deepseek"]["api_key"] = "sk-secret"
        with mock.patch.object(self.panel_mod.config_store, "read_effective",
                               lambda: self.config):
            data = self.client.get("/api/config").json()
        self.assertEqual(data["config"]["providers"]["deepseek"]["api_key"],
                         "••••••")

    def test_config_patch_goes_through_the_comment_preserving_store(self):
        seen = {}

        def fake_set(updates, path=None):
            seen.update(updates)
            return {"changed": sorted(updates)}

        with mock.patch.object(self.panel_mod.config_store, "set_values", fake_set), \
                mock.patch.object(self.panel_mod.config_store, "read_effective",
                                  lambda: self.config):
            data = self.client.post("/api/config", json={
                "updates": {"providers.order": ["deepseek", "gpt_sovits"]}
            }).json()
        self.assertTrue(data["success"], data)
        self.assertEqual(seen["providers.order"], ["deepseek", "gpt_sovits"])

    def test_test_endpoint_serves_the_generated_audio(self):
        target = self.audio / "test_demo.gpt_sovits.wav"
        target.write_bytes(_wav_bytes(0.2))

        def fake_synthesize(config, text, out_dir, app_config, **kwargs):
            return target, "gpt_sovits"

        with mock.patch.object(self.panel_mod.providers, "synthesize",
                               fake_synthesize):
            data = self.client.post("/api/test", json={"text": "こんにちは"}).json()
        self.assertTrue(data["success"], data)
        self.assertEqual(data["provider"], "gpt_sovits")
        self.assertTrue(data["url"].startswith("/api/audio/"))
        audio = self.client.get(data["url"])
        self.assertEqual(audio.status_code, 200)
        self.assertGreater(len(audio.content), 100)

    def test_missing_directory_is_reported(self):
        response = self.client.get("/api/voices",
                                   params={"dir": str(Path(self._tmp.name) / "nope")})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])

    def test_audio_path_traversal_is_blocked(self):
        response = self.client.get("/api/audio/..%2Fconfig.yaml")
        self.assertEqual(response.status_code, 404)

    def _no_stepfun_key(self):
        return mock.patch.object(
            self.panel_mod.providers, "stepfun_credentials",
            lambda *a, **k: {"api_key": "", "base_url": "https://api.stepfun.com/v1",
                             "model": "stepaudio-3-tts",
                             "clone_model": "step-tts-2", "timeout": 60})

    def test_stepfun_voice_list_explains_missing_credentials(self):
        with self._no_stepfun_key():
            data = self.client.get("/api/stepfun/voices").json()
        self.assertTrue(data["success"])
        self.assertFalse(data["available"])
        self.assertTrue(data["error"])

    def test_stepfun_voice_selection_goes_through_the_config_store(self):
        seen = {}

        def fake_set(updates, path=None):
            seen.update(updates)
            return {"changed": sorted(updates)}

        with mock.patch.object(self.panel_mod.config_store, "set_values", fake_set):
            data = self.client.post("/api/stepfun/voice",
                                    json={"voice": "voice_1"}).json()
        self.assertTrue(data["success"], data)
        self.assertEqual(seen["providers.stepfun.voice"], "voice_1")

    def test_stepfun_preview_saves_a_playable_clip(self):
        with mock.patch.object(self.panel_mod.voicelib, "preview",
                               lambda *a, **k: {"ok": True,
                                                "audio": _wav_bytes(0.3),
                                                "duration": 6.0,
                                                "text": "你好"}):
            data = self.client.post(
                "/api/stepfun/preview",
                json={"audio": "data:audio/wav;base64,AAAA"}).json()
        self.assertTrue(data["success"], data)
        self.assertAlmostEqual(data["duration"], 6.0)
        response = self.client.get(data["url"])
        self.assertEqual(response.status_code, 200)
        self.assertIn(response.headers["content-type"].split(";")[0],
                      ("audio/wav", "audio/x-wav"))

    def test_stepfun_clone_returns_the_new_voice(self):
        with mock.patch.object(self.panel_mod.voicelib, "clone",
                               lambda *a, **k: {"ok": True,
                                                "voice": {"id": "v1", "name": "n"}}):
            data = self.client.post(
                "/api/stepfun/clone",
                json={"name": "n", "audio": "data:audio/wav;base64,AAAA"}).json()
        self.assertTrue(data["success"], data)
        self.assertEqual(data["voice"]["id"], "v1")

    def test_stepfun_reference_limit_is_enforced(self):
        response = self.client.post(
            "/api/stepfun/clone",
            json={"audio": "x" * (16 * 1024 * 1024 + 1)})
        self.assertEqual(response.status_code, 413)


if __name__ == "__main__":
    unittest.main()
