"""Regression tests for eager QQ attachment persistence."""
import asyncio
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from plugins.qq_adapter import adapter as adapter_module
from plugins.qq_adapter.adapter import InboundMessage, QQAdapter
from plugins.qq_adapter.quoted import QuotedContent
from plugins.qq_adapter.segment import ParsedMessage
from src import attachments


class EagerMediaPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.adapter = QQAdapter.__new__(QQAdapter)
        self.adapter._lock = threading.RLock()
        self.adapter._image_files = {}
        self.temp_dir = None

    def test_raw_segments_are_downloaded_without_mutating_url_refs(self):
        raw = [{"type": "image", "data": {"url": "https://cdn/expiring.png"}}]

        def fake_save(ref, name=""):
            path = Path("/tmp") / (name or "image.png")
            return path

        with patch.object(attachments, "save_ref", side_effect=fake_save) as save:
            asyncio.run(self.adapter._persist_media_segments(raw))
        save.assert_called_once()
        self.assertEqual(raw[0]["data"]["url"], "https://cdn/expiring.png")
        self.assertNotIn("file", raw[0]["data"])

    def test_forward_images_have_no_media_limit_and_repeats_share_file(self):
        segments = [{
            "type": "forward",
            "nodes": [{"segments": [
                {"type": "image", "ref": f"https://cdn/{i}.png"}
                for i in range(45)
            ] + [{"type": "image", "ref": "https://cdn/0.png"}]}],
        }]
        with patch.object(self.adapter, "_persist_image",
                          side_effect=lambda ref, name="": f"/tmp/{ref.rsplit('/', 1)[-1]}") as save:
            asyncio.run(self.adapter._persist_media_segments(segments))
        self.assertEqual(save.call_count, 45)
        images = segments[0]["nodes"][0]["segments"]
        self.assertTrue(all(item["file"] for item in images))
        self.assertEqual(images[0]["file"], images[-1]["file"])

    def test_file_and_quote_media_are_cached_eagerly(self):
        msg = InboundMessage(
            post_type="message", message_type="group", user_id="1",
            self_id="2", message_id="3", timestamp=0,
            parsed=ParsedMessage(text="", segments=[
                {"type": "file", "name": "report.pdf", "url": "https://cdn/report.pdf"},
            ]),
            quoted=QuotedContent(images=["https://cdn/quoted.png"]),
            forward_cards=[{"type": "forward", "nodes": [{"segments": [
                {"type": "emoji", "ref": "https://cdn/sticker.gif"},
            ]}]}],
        )
        def fake_persist(ref, name=""):
            filename = name or ref.rsplit("/", 1)[-1]
            self.adapter._image_files[ref] = f"/tmp/{filename}"
            return self.adapter._image_files[ref]

        with patch.object(self.adapter, "_persist_image",
                          side_effect=fake_persist) as save:
            asyncio.run(self.adapter._persist_message_media(msg))
        self.assertEqual(save.call_count, 3)
        self.assertEqual(msg.parsed.segments[0]["file"], "report.pdf")
        rich = self.adapter._attach_quote_card([{"type": "reply"}], msg.quoted)
        self.assertEqual(rich[0]["quote"]["images"], ["quoted.png"])

    def test_expired_http_200_json_is_not_saved_as_an_image(self):
        response = SimpleNamespace(
            content=b'{"retcode":-5503007,"retmsg":"download url has expired"}',
            headers={"Content-Type": "application/json"},
            raise_for_status=lambda: None,
        )
        with patch.object(attachments.requests, "get", return_value=response), \
                patch.object(attachments, "save_bytes") as save:
            self.assertIsNone(attachments.save_ref("https://cdn/expired"))
        save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
