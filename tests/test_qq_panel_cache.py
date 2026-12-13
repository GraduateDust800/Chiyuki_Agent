"""Caching used by the QQ panel must stay correct, not just fast.

Rendering a chat used to re-parse every transcript and the whole sticker index
for each image segment, which blocked the panel's event loop and made the whole
page hang. These tests pin the cache invariants that replaced that work.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugins.qq_adapter import panel_data
from plugins.stickers import store as sticker_store


class StickerIndexCacheTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.index = self.dir / "index.json"
        self.index.write_text(json.dumps({"items": [{"id": "a"}]}), encoding="utf-8")
        self._patches = [
            mock.patch.object(sticker_store, "INDEX_PATH", self.index),
            mock.patch.object(sticker_store, "DATA_DIR", self.dir),
        ]
        for patcher in self._patches:
            patcher.start()
        sticker_store._index_cache.update({"sig": None, "data": None})

    def tearDown(self):
        for patcher in self._patches:
            patcher.stop()
        sticker_store._index_cache.update({"sig": None, "data": None})
        self._tmp.cleanup()

    def test_repeated_reads_reuse_parsed_index(self):
        first = sticker_store._load_index()
        second = sticker_store._load_index()
        self.assertIs(first, second)

    def test_save_keeps_cache_in_sync(self):
        index = sticker_store._load_index()
        index["items"].append({"id": "b"})
        sticker_store._save_index(index)
        loaded = sticker_store._load_index()
        self.assertEqual([item["id"] for item in loaded["items"]], ["a", "b"])

    def test_external_edit_is_detected(self):
        sticker_store._load_index()
        self.index.write_text(json.dumps({"items": [{"id": "c"}]}), encoding="utf-8")
        stat = self.index.stat()
        os.utime(self.index, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
        loaded = sticker_store._load_index()
        self.assertEqual([item["id"] for item in loaded["items"]], ["c"])


class ChatCacheTest(unittest.TestCase):
    def setUp(self):
        panel_data._chat_cache.clear()

    def test_builder_runs_once_per_signature(self):
        calls = []

        def builder(path, names, settings):
            calls.append(path)
            return {"key": "group:1", "messages": [1]}

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "group_1.json"
            path.write_text("{}", encoding="utf-8")
            first = panel_data._cached_chat(path, {"1": "a"}, {"enabled": True}, builder)
            second = panel_data._cached_chat(path, {"1": "a"}, {"enabled": True}, builder)
            self.assertIs(first, second)
            self.assertEqual(len(calls), 1)

            panel_data._cached_chat(path, {"1": "b"}, {"enabled": True}, builder)
            self.assertEqual(len(calls), 2, "成员名变化应重建")

            stat = path.stat()
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
            panel_data._cached_chat(path, {"1": "b"}, {"enabled": True}, builder)
            self.assertEqual(len(calls), 3, "文件更新应重建")

    def test_get_chat_returns_isolated_history(self):
        fake = {
            "key": "group:42",
            "kind": "group",
            "target_id": "42",
            "name": "G",
            "message_count": 1,
            "updated_at": "",
            "preview": "",
            "messages": [{"role": "user", "content": "hi"}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            chats = Path(tmp)
            (chats / "group_42.json").write_text("{}", encoding="utf-8")
            with mock.patch.object(panel_data.chatlog, "CHATS_DIR", chats), \
                    mock.patch.object(panel_data, "_chat_from_log", return_value=fake):
                first = panel_data.get_chat("group:42")
                first["history"].append({"role": "user", "content": "mutated"})
                second = panel_data.get_chat("group:42")
                self.assertEqual(len(second["history"]), 1)
                self.assertNotIn("planner", second)


if __name__ == "__main__":
    unittest.main()
