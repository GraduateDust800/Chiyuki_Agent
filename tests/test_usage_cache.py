"""Cache-hit accounting for the admin dashboard / status report.

Prefix caching is invisible unless the provider's counters are read back.
These tests pin the normalisation (:func:`src.usage.extract_cache_tokens`)
and the aggregation that feeds ``/api/admin/stats``:

* DeepSeek official: ``prompt_cache_hit_tokens`` / ``prompt_cache_miss_tokens``
* OpenAI & most gateways: ``prompt_tokens_details.cached_tokens``
* nothing reported  -> ``(0, 0)`` and therefore *no* hit-rate, not 0 %
"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from src.usage import UsageStats, extract_cache_tokens


class ExtractCacheTokensTest(unittest.TestCase):
    def test_deepseek_style(self):
        usage = {
            "prompt_tokens": 9000,
            "completion_tokens": 120,
            "prompt_cache_hit_tokens": 8000,
            "prompt_cache_miss_tokens": 1000,
        }
        self.assertEqual(extract_cache_tokens(usage), (8000, 1000))

    def test_deepseek_miss_derived_from_prompt_tokens(self):
        usage = {"prompt_cache_hit_tokens": 700, "prompt_cache_miss_tokens": 0}
        self.assertEqual(extract_cache_tokens(usage, 1000), (700, 300))

    def test_openai_style_details_dict(self):
        usage = {
            "prompt_tokens": 2000,
            "prompt_tokens_details": {"cached_tokens": 1536},
        }
        self.assertEqual(extract_cache_tokens(usage), (1536, 464))

    def test_openai_explicit_zero_counts_as_reported(self):
        usage = {"prompt_tokens": 500, "prompt_tokens_details": {"cached_tokens": 0}}
        self.assertEqual(extract_cache_tokens(usage), (0, 500))

    def test_openai_style_details_object(self):
        usage = SimpleNamespace(
            prompt_tokens=400,
            prompt_tokens_details=SimpleNamespace(cached_tokens=300),
        )
        self.assertEqual(extract_cache_tokens(usage, 400), (300, 100))

    def test_sdk_object_without_cache_fields_is_unknown(self):
        usage = SimpleNamespace(prompt_tokens=10, completion_tokens=2)
        self.assertEqual(extract_cache_tokens(usage, 10), (0, 0))

    def test_missing_usage_is_unknown(self):
        self.assertEqual(extract_cache_tokens(None), (0, 0))


class UsageAggregationTest(unittest.TestCase):
    def _stats(self) -> UsageStats:
        tmp = Path(tempfile.mkdtemp()) / "usage.json"
        stats = UsageStats(str(tmp))
        stats._stop.set()           # no background flusher for unit tests
        return stats

    def test_hit_rate_in_today_and_models(self):
        stats = self._stats()
        stats.record_request("deepseek-chat", "main")
        stats.record_tokens("deepseek-chat", "main",
                            1000, 100, 900, 100)
        snapshot = stats.snapshot()
        today = snapshot["today"]
        self.assertEqual(today["cache_hit_tokens"], 900)
        self.assertEqual(today["cache_miss_tokens"], 100)
        self.assertEqual(today["cache_tokens"], 1000)
        self.assertAlmostEqual(today["cache_hit_rate"], 0.9, places=4)
        row = snapshot["models"][0]
        self.assertEqual(row["cache_hit_tokens"], 900)
        self.assertAlmostEqual(row["cache_hit_rate"], 0.9, places=4)
        # 缓存 token 是 prompt_tokens 的子集，不能重复计入总量。
        self.assertEqual(today["total_tokens"], 1100)

    def test_no_cache_info_means_no_rate(self):
        stats = self._stats()
        stats.record_tokens("deepseek-chat", "main", 500, 20)
        snapshot = stats.snapshot()
        self.assertIsNone(snapshot["today"]["cache_hit_rate"])
        self.assertEqual(snapshot["today"]["cache_tokens"], 0)
        self.assertIsNone(snapshot["models"][0]["cache_hit_rate"])

    def test_series_point_carries_cache_fields(self):
        stats = self._stats()
        stats.record_tokens("m", "main", 100, 10, 60, 40)
        point = stats.snapshot()["series"][-1]
        self.assertEqual(point["cache_hit_tokens"], 60)
        self.assertEqual(point["cache_miss_tokens"], 40)
        self.assertAlmostEqual(point["cache_hit_rate"], 0.6, places=4)

    def test_old_stats_file_without_cache_fields_still_loads(self):
        tmp = Path(tempfile.mkdtemp()) / "usage.json"
        tmp.write_text(json.dumps({
            "version": 1,
            "created": 1760000000,
            "totals": {
                "counters": {"requests": 3, "prompt_tokens": 300,
                             "completion_tokens": 30},
                "models": {"old-model": {"requests": 3, "errors": 0,
                                         "prompt_tokens": 300,
                                         "completion_tokens": 30}},
                "roles": {}, "platforms": {}, "tools": {},
            },
            "days": {},
        }), encoding="utf-8")
        stats = UsageStats(str(tmp))
        stats._stop.set()
        snapshot = stats.snapshot()
        self.assertEqual(snapshot["totals"]["prompt_tokens"], 300)
        self.assertEqual(snapshot["totals"]["cache_hit_tokens"], 0)


class StreamCacheParsingTest(unittest.TestCase):
    """The main streaming path must forward the provider's cache counters."""

    class _Recorder:
        def __init__(self):
            self.requests = []
            self.tokens = []

        def record_request(self, model, role="main", ok=True):
            self.requests.append((model, role, ok))

        def record_tokens(self, model, role="main", prompt_tokens=0,
                          completion_tokens=0, cache_hit_tokens=0,
                          cache_miss_tokens=0):
            self.tokens.append((model, role, prompt_tokens, completion_tokens,
                                cache_hit_tokens, cache_miss_tokens))

    class _Response:
        status_code = 200
        headers = {}

        def __init__(self, chunks):
            self._chunks = chunks

        def iter_lines(self):
            for chunk in self._chunks:
                yield ("data: " + json.dumps(chunk)).encode()

        def close(self):
            pass

    def _client(self, response):
        from src.models import MainModelClient

        client = MainModelClient.__new__(MainModelClient)
        client.model = "deepseek-chat"
        client.api_key = "k"
        client.base_url = "https://api.deepseek.com/v1"
        client.timeout = 5
        client.max_retries = 0
        client.params = {}
        client.resume_interrupted_stream = False
        client._local = threading.local()
        client._get_session = lambda: SimpleNamespace(post=lambda *a, **k: response)
        return client

    def _run(self, chunks):
        import src.models as models_module

        recorder = self._Recorder()
        original = models_module.usage_stats
        models_module.usage_stats = recorder
        try:
            client = self._client(self._Response(chunks))
            list(client.stream_chat([{"role": "user", "content": "hi"}]))
        finally:
            models_module.usage_stats = original
        return recorder

    def test_deepseek_cache_fields_are_recorded(self):
        recorder = self._run([
            {"choices": [{"delta": {"content": "hi"}}]},
            {"choices": [], "usage": {
                "prompt_tokens": 1000, "completion_tokens": 20,
                "prompt_cache_hit_tokens": 896, "prompt_cache_miss_tokens": 104,
            }},
            {"choices": [], "usage": {}},
        ])
        self.assertEqual(recorder.tokens[-1],
                         ("deepseek-chat", "main", 1000, 20, 896, 104))

    def test_openai_details_are_recorded(self):
        recorder = self._run([
            {"choices": [], "usage": {
                "prompt_tokens": 800, "completion_tokens": 10,
                "prompt_tokens_details": {"cached_tokens": 768},
            }},
        ])
        self.assertEqual(recorder.tokens[-1],
                         ("deepseek-chat", "main", 800, 10, 768, 32))

    def test_provider_without_cache_info_records_zero(self):
        recorder = self._run([
            {"choices": [{"delta": {"content": "ok"}}],
             "usage": {"prompt_tokens": 50, "completion_tokens": 5}},
        ])
        self.assertEqual(recorder.tokens[-1],
                         ("deepseek-chat", "main", 50, 5, 0, 0))


if __name__ == "__main__":
    unittest.main()
