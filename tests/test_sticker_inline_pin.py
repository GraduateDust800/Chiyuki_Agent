"""Inline ``[Sticker:关键词]`` bubbles must keep the same image after a reload.

History only stores the keyword, so the WebUI asks ``/api/stickers/inline`` for
an image on every render. That used to be ``random.choice`` over every match of
the keyword, which meant a page refresh shuffled all past stickers. The server
now pins the first resolution per bubble key (session / reply / ordinal /
keyword) in ``inline_pins.json``; these tests cover that pin logic.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugins.stickers import store


class InlinePinTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.files = self.dir / "files"
        self.files.mkdir()
        self.items = []
        for item_id in ("aaaa", "bbbb", "cccc"):
            (self.files / f"{item_id}.png").write_bytes(b"img")
            self.items.append({
                "id": item_id,
                "file": f"{item_id}.png",
                "kept": True,
                "banned": False,
                "name": "",
                "description": "",
                "emotions": ["开心"],
            })
        self.pins_path = self.dir / "inline_pins.json"
        self._patches = [
            mock.patch.object(store, "DATA_DIR", self.dir),
            mock.patch.object(store, "FILES_DIR", self.files),
            mock.patch.object(store, "INLINE_PINS_PATH", self.pins_path),
            mock.patch.object(store, "find", self._find),
            mock.patch.object(store, "get", self._get),
            mock.patch.object(store, "list_kept", lambda: list(self.items)),
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self._patches):
            patch.stop()
        self._tmp.cleanup()

    def _find(self, query: str, limit: int = 0, *, kept_only: bool = False):
        query = (query or "").strip().lower()
        items = [it for it in self.items if not kept_only or it["kept"]]
        return [it for it in items if not query or query in " ".join(it["emotions"])]

    def _get(self, item_id: str):
        return next((it for it in self.items if it["id"] == item_id), None)

    def _pins(self) -> dict:
        if not self.pins_path.exists():
            return {}
        return json.loads(self.pins_path.read_text(encoding="utf-8"))["pins"]

    def test_same_key_returns_the_same_sticker(self):
        seen = {store.pick_inline("开心", "s1:0:0:开心")["id"] for _ in range(20)}
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(self._pins()), 1)

    def test_different_bubbles_get_their_own_pin(self):
        picks = [
            store.pick_inline("开心", key)["id"]
            for key in ("s1:0:0:开心", "s1:1:0:开心", "s1:1:1:开心")
        ]
        # Each bubble gets its own entry; two bubbles may roll the same image.
        self.assertEqual(len(self._pins()), 3)
        self.assertTrue(all(pick in {it["id"] for it in self.items} for pick in picks))
        # Re-resolving each bubble is still stable.
        again = [
            store.pick_inline("开心", key)["id"]
            for key in ("s1:0:0:开心", "s1:1:0:开心", "s1:1:1:开心")
        ]
        self.assertEqual(again, picks)

    def test_unmatched_keyword_returns_none_and_keeps_no_pin(self):
        self.assertIsNone(store.pick_inline("摸摸头", "s1:0:0:摸摸头"))
        self.assertEqual(self._pins(), {})

    def test_without_key_it_still_resolves_something(self):
        records = [store.pick_inline("开心") for _ in range(5)]
        self.assertTrue(all(record is not None for record in records))

    def test_dropped_sticker_is_replaced(self):
        first = store.pick_inline("开心", "s1:0:0:开心")
        self.assertIsNotNone(first)
        # The pinned sticker leaves the library (取消收藏 / 删图) -> re-pick once.
        for item in self.items:
            if item["id"] == first["id"]:
                item["kept"] = False
        second = store.pick_inline("开心", "s1:0:0:开心")
        self.assertIsNotNone(second)
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(self._pins()[next(iter(self._pins()))], second["id"])


if __name__ == "__main__":
    unittest.main()
