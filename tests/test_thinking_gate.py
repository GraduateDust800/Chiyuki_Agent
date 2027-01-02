"""Thinking-gate plugin + request-param fallback tests."""

from __future__ import annotations

import copy
import json
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "plugins"))

from src.models import MainModelClient  # noqa: E402
from thinking_gate.classifier import parse_decision  # noqa: E402
from thinking_gate.config import DEFAULT_CONFIG  # noqa: E402
import thinking_gate  # noqa: E402


class _Response:
    def __init__(self, status=200, detail="", chunks=None):
        self.status_code = status
        self.headers = {}
        self._detail = detail
        self._chunks = list(chunks or [])
        self.text = detail

    def iter_lines(self):
        for chunk in self._chunks:
            yield ("data: " + json.dumps(chunk)).encode()
        yield b"data: [DONE]"

    def json(self):
        if self._detail:
            return {"error": {"message": self._detail}}
        return {}

    def close(self):
        pass


class _Session:
    def __init__(self, responses):
        self._responses = list(responses)
        self.posts = []

    def post(self, url, **kwargs):
        self.posts.append(kwargs.get("json"))
        return self._responses.pop(0)

    def close(self):
        pass


def _client(responses, params=None):
    client = MainModelClient.__new__(MainModelClient)
    client.model = "deepseek-flash"
    client.api_key = "k"
    client.base_url = "https://api.test/v1"
    client.timeout = 5
    client.max_retries = 0
    client.params = dict(params or {})
    client.resume_interrupted_stream = False
    client._local = threading.local()
    session = _Session(responses)
    client._get_session = lambda: session
    client._discard_session = lambda: None
    client._sleep_backoff = lambda *a, **k: None
    return client, session


class ParamFallbackTest(unittest.TestCase):
    def test_next_param_shape_is_tried_when_one_is_rejected(self):
        ok = _Response(200, chunks=[
            {"choices": [{"delta": {"content": "好"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        ])
        client, session = _client([
            _Response(400, "Unrecognized request argument supplied: thinking"),
            ok,
        ])
        list(client.stream_chat(
            [{"role": "user", "content": "hi"}],
            thinking={"type": "enabled"},
            extra_body_fallbacks=[{"enable_thinking": True}],
        ))
        self.assertEqual(len(session.posts), 2)
        self.assertNotIn("thinking", session.posts[1])
        self.assertEqual(session.posts[1]["enable_thinking"], True)

    def test_rejected_field_is_dropped_when_no_fallback_exists(self):
        ok = _Response(200, chunks=[
            {"choices": [{"delta": {"content": "好"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        ])
        client, session = _client([
            _Response(400, "invalid parameter: thinking is not supported"),
            ok,
        ], params={"thinking": {"type": "enabled"}, "reasoning_effort": "high"})
        list(client.stream_chat([{"role": "user", "content": "hi"}]))
        self.assertEqual(len(session.posts), 2)
        self.assertNotIn("thinking", session.posts[1])

    def test_unrelated_400_is_not_retried(self):
        client, session = _client([_Response(400, "insufficient balance")])
        with self.assertRaises(Exception):
            list(client.stream_chat([{"role": "user", "content": "hi"}]))
        self.assertEqual(len(session.posts), 1)

    def test_none_candidate_removes_a_baked_in_param(self):
        ok = _Response(200, chunks=[
            {"choices": [{"delta": {"content": "好"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        ])
        client, session = _client([ok], params={"reasoning_effort": "high"})
        list(client.stream_chat(
            [{"role": "user", "content": "hi"}],
            thinking={"type": "disabled"},
            reasoning_effort=None,
        ))
        self.assertNotIn("reasoning_effort", session.posts[0])
        self.assertEqual(session.posts[0]["thinking"], {"type": "disabled"})


class DecisionParsingTest(unittest.TestCase):
    def test_common_shapes(self):
        self.assertTrue(parse_decision('{"need_thinking": true}'))
        self.assertFalse(parse_decision('```json\n{"needs_thinking": false}\n```'))
        self.assertTrue(parse_decision('说明：{"thinking": "yes", "reason": "x"}'))
        self.assertIsNone(parse_decision("无法判断"))


class PromptFramingTest(unittest.TestCase):
    """The classifier must treat the user message as quoted material."""

    def _classify_payload(self, message="叫我干嘛，圣诞快乐倒是先说一声啊。"):
        captured = {}

        class _Resp:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {
                    "content": '{"need_thinking": false, "reason": "闲聊"}'}}]}

            def close(self):
                pass

        def _fake_post(url, headers, payload, timeout):
            captured["payload"] = payload
            return _Resp()

        cfg = copy.deepcopy(DEFAULT_CONFIG)["classifier"]
        cfg.update({"base_url": "https://api.test/v1", "model": "m",
                    "cache_seconds": 0})
        with patch("thinking_gate.classifier._post", _fake_post):
            thinking_gate.classifier.classify(
                message, cfg, None, history=[
                    {"role": "assistant", "content": "主人今天想我了吗喵～"},
                    {"role": "user", "content": "在吗"},
                ])
        return captured["payload"]

    def test_message_is_quoted_and_declared_non_addressable(self):
        payload = self._classify_payload()
        system = payload["messages"][0]["content"]
        user = payload["messages"][1]["content"]
        # the message is delimited, not passed raw as the whole prompt
        self.assertIn("<<<\n叫我干嘛，圣诞快乐倒是先说一声啊。\n>>>", user)
        # the prompt explicitly says the material is not addressed to the model
        self.assertIn("不是发给你的", user)
        self.assertIn("不要回应", system)
        # persona-flavoured history is present but clearly labelled
        self.assertIn("assistant:", user)

    def test_json_output_is_requested_with_fallback_path(self):
        payload = self._classify_payload()
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["temperature"], 0)


class PluginDecisionTest(unittest.TestCase):
    def _plugin(self, **overrides):
        plugin = thinking_gate.ThinkingGatePlugin()
        plugin._ctx = SimpleNamespace(
            app_config=SimpleNamespace(deep_thinking={"enabled": True}))
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["classifier"]["cache_seconds"] = 0
        cfg.update(overrides)
        plugin._cfg = cfg
        return plugin

    def test_needs_thinking_returns_enable_params(self):
        plugin = self._plugin()
        with patch.object(thinking_gate, "classify", return_value=(True, "x")):
            result = plugin._on_before_request(
                message="证明一下这个定理", session=SimpleNamespace(umo="t"))
        self.assertIsInstance(result, list)
        self.assertEqual(result[0]["thinking"], {"type": "enabled"})

    def test_simple_message_returns_disable_params(self):
        plugin = self._plugin()
        with patch.object(thinking_gate, "classify", return_value=(False, "x")):
            result = plugin._on_before_request(
                message="早上好", session=SimpleNamespace(umo="t"))
        self.assertEqual(result[0]["thinking"], {"type": "disabled"})
        self.assertIsNone(result[0]["reasoning_effort"])

    def test_core_switch_must_also_be_on(self):
        plugin = self._plugin()
        plugin._ctx = SimpleNamespace(
            app_config=SimpleNamespace(deep_thinking={"enabled": False}))
        with patch.object(thinking_gate, "classify", return_value=(True, "x")):
            self.assertIsNone(plugin._on_before_request(
                message="证明一下", session=SimpleNamespace(umo="t")))

    def test_force_patterns_skip_the_classifier(self):
        plugin = self._plugin(always_think_patterns=["证明"])
        with patch.object(thinking_gate, "classify") as mocked:
            result = plugin._on_before_request(
                message="请证明它", session=SimpleNamespace(umo="t"))
        mocked.assert_not_called()
        self.assertEqual(result[0]["thinking"], {"type": "enabled"})

    def test_on_error_inherit_returns_none(self):
        plugin = self._plugin(on_error="inherit")
        with patch.object(thinking_gate, "classify", return_value=(None, "boom")):
            self.assertIsNone(plugin._on_before_request(
                message="复杂问题", session=SimpleNamespace(umo="t")))

    def test_plugin_config_is_preferred_before_core_params(self):
        plugin = self._plugin(thinking_params=[{"my_vendor_flag": True}])
        plugin._ctx = SimpleNamespace(app_config=SimpleNamespace(
            deep_thinking={"enabled": True, "params": [{"core_flag": True}]}))
        result = plugin._param_candidates(True)
        self.assertEqual(result[0], {"my_vendor_flag": True})
        self.assertIn({"core_flag": True}, result)


class DecisionLoggingTest(unittest.TestCase):
    def _plugin(self, **overrides):
        plugin = thinking_gate.ThinkingGatePlugin()
        plugin._ctx = SimpleNamespace(
            app_config=SimpleNamespace(deep_thinking={"enabled": True}))
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["classifier"]["cache_seconds"] = 0
        cfg.update(overrides)
        plugin._cfg = cfg
        return plugin

    def test_llm_decision_logs_reason_model_latency_and_params(self):
        from thinking_gate.classifier import ClassifyResult

        plugin = self._plugin()
        result = ClassifyResult(
            True, "需要多步推理", raw='{"need_thinking": true, "reason": "需要多步推理"}',
            model="test-flash", elapsed_ms=123.4)
        with patch.object(thinking_gate, "classify", return_value=result), \
                patch.object(thinking_gate, "log") as fake_log:
            plugin._on_before_request(
                message="证明这个定理", platform="web",
                session=SimpleNamespace(umo="web:1"))
        lines = [str(call.args[0]) for call in fake_log.info.call_args_list]
        joined = "\n".join(lines)
        self.assertIn("决策[llm]", joined)
        self.assertIn("需要多步推理", joined)
        self.assertIn("test-flash", joined)
        self.assertIn("123ms", joined)
        self.assertIn("thinking", joined)

    def test_raw_json_only_logged_when_enabled(self):
        from thinking_gate.classifier import ClassifyResult

        plugin = self._plugin(log_raw_response=False)
        result = ClassifyResult(False, "闲聊", raw='{"need_thinking": false}',
                                model="m", elapsed_ms=10)
        with patch.object(thinking_gate, "classify", return_value=result), \
                patch.object(thinking_gate, "log") as fake_log:
            plugin._on_before_request(message="早上好")
        self.assertFalse(any("原始返回" in str(c.args[0])
                             for c in fake_log.info.call_args_list))

        plugin._cfg["log_raw_response"] = True
        with patch.object(thinking_gate, "classify", return_value=result), \
                patch.object(thinking_gate, "log") as fake_log:
            plugin._on_before_request(message="早上好")
        self.assertTrue(any("原始返回" in str(c.args[0])
                            for c in fake_log.info.call_args_list))

    def test_cache_hit_is_logged_with_cache_source(self):
        plugin = self._plugin()
        plugin._cfg["classifier"]["cache_seconds"] = 60
        with patch.object(thinking_gate, "classify",
                          return_value=(False, "闲聊")) as mocked, \
                patch.object(thinking_gate, "log") as fake_log:
            session = SimpleNamespace(umo="web:1")
            plugin._on_before_request(message="早上好", session=session)
            plugin._on_before_request(message="早上好", session=session)
        self.assertEqual(mocked.call_count, 1)
        self.assertTrue(any("决策[cache]" in str(c.args[0])
                            for c in fake_log.info.call_args_list))

    def test_rule_and_error_paths_are_logged(self):
        plugin = self._plugin(always_think_patterns=["证明"])
        with patch.object(thinking_gate, "log") as fake_log:
            plugin._on_before_request(message="请证明它")
        self.assertTrue(any("决策[rule]" in str(c.args[0])
                            for c in fake_log.info.call_args_list))

        plugin = self._plugin()
        with patch.object(thinking_gate, "classify",
                          return_value=(None, "HTTP 500")), \
                patch.object(thinking_gate, "log") as fake_log:
            plugin._on_before_request(message="复杂问题")
        self.assertTrue(any("on_error=disabled" in str(c.args[0])
                            for c in fake_log.info.call_args_list))

    def test_log_decisions_false_silences_info_logs(self):
        plugin = self._plugin(log_decisions=False)
        with patch.object(thinking_gate, "classify",
                          return_value=(True, "需要")), \
                patch.object(thinking_gate, "log") as fake_log:
            plugin._on_before_request(message="证明它")
        fake_log.info.assert_not_called()

    def test_classify_extracts_reason_and_keeps_tuple_unpacking(self):
        from thinking_gate.classifier import classify

        class _Resp:
            status_code = 200
            text = ""

            def json(self):
                return {"choices": [{"message": {
                    "content": '{"need_thinking": false, "reason": "简单寒暄"}'}}]}

            def close(self):
                pass

        cfg = copy.deepcopy(DEFAULT_CONFIG)["classifier"]
        cfg.update({"base_url": "https://api.test/v1", "model": "m"})
        with patch("thinking_gate.classifier._post", return_value=_Resp()):
            result = classify("早上好", cfg)
        decision, reason = result
        self.assertFalse(decision)
        self.assertEqual(reason, "简单寒暄")
        self.assertEqual(result.model, "m")
        self.assertIn("need_thinking", result.raw)


class ChatParamNormalizationTest(unittest.TestCase):
    def test_envelope_and_list_are_flattened(self):
        from src.chat import ChatSession

        candidates = ChatSession._normalize_model_request_params([
            {"params": {"thinking": {"type": "enabled"}},
             "fallbacks": [{"enable_thinking": True}]},
            [{"reasoning_effort": "high"}],
        ])
        self.assertEqual(candidates, [
            {"thinking": {"type": "enabled"}},
            {"enable_thinking": True},
            {"reasoning_effort": "high"},
        ])


class ChatHookIntegrationTest(unittest.TestCase):
    def test_hook_params_reach_stream_chat_once_per_turn(self):
        from src.chat import ChatSession
        from src.hooks import HookManager

        class Client:
            character_id = "p"
            system_prompt = "s"
            model = "m"
            supports_vision = False
            supports_cancel = False

            def __init__(self):
                self.calls = []

            def stream_chat(self, messages=None, cancel_event=None, **kwargs):
                self.calls.append({"messages": messages, **kwargs})
                return iter(())

        class Processor:
            terminal_output = False
            step_counter = 0
            summary_context = ""

            def process(self, stream):
                return SimpleNamespace(final_answer="ok", tool_calls=[],
                                       full_reasoning="")

        client = Client()
        session = ChatSession(
            client, Processor(), None, None, None, None, HookManager(),
            show_thinking=False, workspace="/tmp",
        )
        session.hook_manager.on(
            "model:before_request",
            lambda **_: {"params": {"thinking": {"type": "enabled"}},
                         "fallbacks": [{"enable_thinking": True}]},
        )
        answer = session._continue_loop(
            [{"role": "user", "content": "hi"}], Processor())
        self.assertEqual(answer, "ok")
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0]["thinking"], {"type": "enabled"})
        self.assertEqual(client.calls[0]["extra_body_fallbacks"],
                         [{"enable_thinking": True}])
        self.assertEqual(client.calls[0]["messages"],
                         [{"role": "user", "content": "hi"}])


if __name__ == "__main__":
    unittest.main()
