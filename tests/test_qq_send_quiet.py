"""``send_segments(quiet=True)`` must not look like a failure in the log.

The TTS plugin sends a voice as ``base64://`` first and only falls back to a
plain path afterwards.  A discarded attempt is retried right away, so logging it
at ERROR made the log claim a failure for a voice message that was actually
delivered.  The final attempt still logs at ERROR.
"""
from __future__ import annotations

import contextlib
import unittest
from types import SimpleNamespace

from loguru import logger as _loguru

from plugins.qq_adapter import adapter as adapter_mod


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


def _failing_adapter(error: Exception) -> object:
    adapter = object.__new__(adapter_mod.QQAdapter)
    adapter._is_muted = lambda group_id: False

    def _boom(chat, segments):
        raise error

    adapter._dispatch_segments = _boom
    return adapter


_CHAT = SimpleNamespace(message_type="group", group_id="1127922516",
                        user_id="1299168661", key="group:1127922516")
_SEGMENTS = [{"type": "record", "data": {"file": "base64://AAAA"}}]


class QuietSendTest(unittest.TestCase):
    def test_quiet_attempt_logs_a_warning(self):
        adapter = _failing_adapter(RuntimeError("retcode=1200: path not found"))
        with captured() as records:
            ok = adapter.send_segments(_CHAT, _SEGMENTS, quiet=True)
        self.assertFalse(ok)
        self.assertEqual(_levels(records), ["WARNING"])

    def test_final_attempt_still_logs_an_error(self):
        adapter = _failing_adapter(RuntimeError("retcode=1200: path not found"))
        with captured() as records:
            ok = adapter.send_segments(_CHAT, _SEGMENTS)
        self.assertFalse(ok)
        self.assertEqual(_levels(records), ["ERROR"])

    def test_success_is_silent(self):
        adapter = object.__new__(adapter_mod.QQAdapter)
        adapter._is_muted = lambda group_id: False
        adapter._dispatch_segments = lambda chat, segments: True
        with captured() as records:
            self.assertTrue(adapter.send_segments(_CHAT, _SEGMENTS))
        self.assertEqual(records, [])


if __name__ == "__main__":
    unittest.main()
