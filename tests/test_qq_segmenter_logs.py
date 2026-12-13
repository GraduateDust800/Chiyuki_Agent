"""The smart segmenter must not shout ERROR for its designed fallback.

``分段模型返回无法解析: ''`` was logged at ERROR whenever the segmentation
model answered with an empty body (upstream truncation / rate limit), even
though the code immediately fell back to rule-based segmentation and the reply
went out fine.  Falling back is normal operation, so it is a WARNING now, and an
empty body gets its own message so it is not confused with a prose answer.

The project logs through loguru (``src.logger.Logger``), so these tests attach a
sink instead of using ``assertLogs``.
"""
from __future__ import annotations

import contextlib
import unittest

from loguru import logger as _loguru

from plugins.qq_adapter.segmenter import ReplySegmenter


@contextlib.contextmanager
def captured(tag: str = "qq_adapter"):
    records = []
    sink_id = _loguru.add(
        lambda message: records.append(message.record),
        level="DEBUG", format="{message}")
    try:
        yield records
    finally:
        _loguru.remove(sink_id)
    records[:] = [r for r in records if r["extra"].get("tag") == tag]


def _levels(records):
    return [record["level"].name for record in records]


class _FakeClient:
    def __init__(self, reply):
        self.reply = reply
        self.calls = 0

    def summarize(self, system_prompt, user_prompt, **kwargs):
        self.calls += 1
        return self.reply


def _segmenter(reply):
    return ReplySegmenter(_FakeClient(reply), {})


class SegmenterFallbackTest(unittest.TestCase):
    def test_empty_reply_falls_back_without_error(self):
        segmenter = _segmenter("")
        with captured() as records:
            result = segmenter.segment("第一句。第二句。")
        self.assertIsNone(result)
        self.assertEqual(_levels(records), ["WARNING"])
        self.assertIn("空内容", records[0]["message"])

    def test_unparsable_reply_falls_back_without_error(self):
        segmenter = _segmenter("我觉得这段话不用分段。")
        with captured() as records:
            self.assertIsNone(segmenter.segment("第一句。第二句。"))
        self.assertEqual(_levels(records), ["WARNING"])

    def test_valid_json_is_used(self):
        segmenter = _segmenter(
            '{"segment": true, "segments": ["第一句。", "第二句。"]}')
        with captured() as records:
            self.assertEqual(segmenter.segment("第一句。第二句。"),
                             ["第一句。", "第二句。"])
        self.assertEqual(records, [])

    def test_no_split_answer_keeps_one_message(self):
        segmenter = _segmenter('{"segment": false, "segments": []}')
        self.assertEqual(segmenter.segment("第一句。第二句。"), ["第一句。第二句。"])

    def test_altered_text_falls_back(self):
        segmenter = _segmenter('{"segment": true, "segments": ["改过的话。"]}')
        with captured() as records:
            self.assertIsNone(segmenter.segment("第一句。第二句。"))
        self.assertNotIn("ERROR", _levels(records))


if __name__ == "__main__":
    unittest.main()
