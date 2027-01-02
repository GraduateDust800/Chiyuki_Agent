"""Unit tests for voice_recognition LLM post-correction."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from plugins.voice_recognition import asr
from plugins.voice_recognition import llm_fix
from plugins.voice_recognition.config import DEFAULT_CONFIG, load_config


class _Resp:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload

    def close(self):
        pass


def _chat_payload(content):
    return {"choices": [{"message": {"content": content}}]}


def _app_config():
    return SimpleNamespace(summary_model=SimpleNamespace(
        base_url="https://summary.example/v1", api_key="sk-summary", model="summary-llm"))


class LLMFixTest(unittest.TestCase):
    def test_default_enabled_and_load_config(self):
        self.assertTrue(DEFAULT_CONFIG["llm_fix"]["enabled"])
        cfg = load_config(Path("/nonexistent/voice_config.yaml"))
        self.assertTrue(cfg["llm_fix"]["enabled"])

    def test_parse_fixed_text_variants(self):
        self.assertEqual(llm_fix.parse_fixed_text('{"text": "你好，世界"}'), "你好，世界")
        self.assertEqual(
            llm_fix.parse_fixed_text('```json\n{"corrected_text": "测试"}\n```'), "测试")
        self.assertEqual(
            llm_fix.parse_fixed_text('结果如下：\n{"text": "OK"}\n以上'), "OK")
        self.assertEqual(llm_fix.parse_fixed_text("not json"), "")
        self.assertEqual(llm_fix.parse_fixed_text('{"text": ""}'), "")

    def test_fix_text_uses_summary_fallback_and_json_format(self):
        seen = {}

        def post(url, headers=None, json=None, timeout=None):
            seen["url"] = url
            seen["headers"] = headers
            seen["json"] = json
            seen["timeout"] = timeout
            return _Resp(payload=_chat_payload('{"text": "我们去吃饭吧"}'))

        with mock.patch.object(llm_fix.requests, "post", side_effect=post):
            out = llm_fix.fix_text("我们去赤饭吧", {"enabled": True}, _app_config(), language="zh")

        self.assertEqual(out, "我们去吃饭吧")
        self.assertEqual(seen["url"], "https://summary.example/v1/chat/completions")
        self.assertEqual(seen["headers"]["Authorization"], "Bearer sk-summary")
        self.assertEqual(seen["json"]["model"], "summary-llm")
        self.assertEqual(seen["json"]["response_format"], {"type": "json_object"})
        self.assertIn("我们去赤饭吧", seen["json"]["messages"][1]["content"])

    def test_fix_text_retries_without_rejected_fields(self):
        calls = []

        def post(url, headers=None, json=None, timeout=None):
            calls.append(dict(json))
            if "response_format" in json or "thinking" in json:
                return _Resp(status_code=400, text="response_format and thinking unsupported")
            return _Resp(payload=_chat_payload('{"text": "修好了"}'))

        with mock.patch.object(llm_fix.requests, "post", side_effect=post):
            out = llm_fix.fix_text("修号了", {"enabled": True}, _app_config())

        self.assertEqual(out, "修好了")
        self.assertEqual(len(calls), 3)
        self.assertNotIn("thinking", calls[-1])
        self.assertNotIn("response_format", calls[-1])

    def test_fix_text_fallbacks_on_errors(self):
        app_cfg = _app_config()
        with mock.patch.object(llm_fix.requests, "post",
                               return_value=_Resp(status_code=500, text="boom")):
            self.assertEqual(llm_fix.fix_text("原文", {"enabled": True}, app_cfg), "原文")
        with mock.patch.object(llm_fix.requests, "post",
                               return_value=_Resp(payload=_chat_payload("plain prose"))):
            self.assertEqual(llm_fix.fix_text("原文", {"enabled": True}, app_cfg), "原文")
        with mock.patch.object(llm_fix.requests, "post", side_effect=RuntimeError("net down")):
            self.assertEqual(llm_fix.fix_text("原文", {"enabled": True}, app_cfg), "原文")
        # 无可用端点时也不发请求
        with mock.patch.object(llm_fix.requests, "post") as post_mock:
            self.assertEqual(llm_fix.fix_text("原文", {"enabled": True}), "原文")
            post_mock.assert_not_called()


class TranscriberLLMFixIntegrationTest(unittest.TestCase):
    class _FakeASR(asr.BaseASR):
        def __init__(self):
            self.calls = 0

        def transcribe_bytes(self, data, filename, language="", prompt=""):
            self.calls += 1
            return "同音错字"

    def test_cache_separates_fix_on_and_off(self):
        fake_asr = self._FakeASR()
        fix_calls = []

        def fake_fix(text, cfg, app_config=None, language=""):
            fix_calls.append(text)
            return "同音错字（已修）"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cache_file = tmp_path / "cache.json"
            with mock.patch.object(asr, "read_source", return_value=(b"fake-audio", "a.wav")), \
                    mock.patch.object(asr, "normalize_audio", side_effect=lambda d, f, **kw: (d, f)), \
                    mock.patch("plugins.voice_recognition.llm_fix.fix_text", side_effect=fake_fix):
                tr_on = asr.Transcriber(
                    fake_asr, cache_file, {"enabled": True}, tmp_dir=tmp_path,
                    decode_silk=False, decode_amr=False,
                    llm_fix_cfg={"enabled": True}, app_config=_app_config())
                self.assertEqual(tr_on.transcribe("a.wav"), "同音错字（已修）")
                # 第二次命中校对缓存，不再调用 LLM
                self.assertEqual(tr_on.transcribe("a.wav"), "同音错字（已修）")
                self.assertEqual(len(fix_calls), 1)

                # 关闭开关后不返回缓存里的校对版，而是原始转写
                tr_off = asr.Transcriber(
                    fake_asr, cache_file, {"enabled": True}, tmp_dir=tmp_path,
                    decode_silk=False, decode_amr=False,
                    llm_fix_cfg={"enabled": False}, app_config=_app_config())
                self.assertEqual(tr_off.transcribe("a.wav"), "同音错字")
                self.assertEqual(len(fix_calls), 1)


if __name__ == "__main__":
    unittest.main()
