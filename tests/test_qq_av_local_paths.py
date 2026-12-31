"""Local audio/video paths exposed to QQ multimodal observers."""
import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from plugins.qq_adapter.adapter import InboundMessage, QQAdapter
from plugins.qq_adapter.segment import ParsedMessage, parse_message


class QQAVLocalPathTests(unittest.TestCase):
    def setUp(self):
        self.adapter = QQAdapter.__new__(QQAdapter)
        self.adapter._lock = threading.RLock()
        self.adapter._image_files = {}
        self.adapter._attachment_files = {}
        self.adapter._av_local_files = {}
        self.adapter._record_files = {}
        self.adapter._voice_text = {}
        self.adapter._dbg = lambda *args, **kwargs: None
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def message(self, raw):
        return InboundMessage(
            post_type="message", message_type="group", user_id="1",
            self_id="2", message_id="3", timestamp=0,
            parsed=parse_message(raw),
        )

    def test_video_is_cached_and_event_has_absolute_local_path(self):
        msg = self.message([{"type": "video", "data": {
            "url": "https://cdn/clip.mp4", "file_name": "clip.mp4",
        }}])
        cached = self.root / "clip_cached.mp4"
        cached.write_bytes(b"video")
        emitted = []
        self.adapter._hook_manager = SimpleNamespace(
            emit=lambda name, **kwargs: emitted.append((name, kwargs)))

        with patch("plugins.qq_adapter.adapter.attachments.save_ref",
                   return_value=cached) as save:
            asyncio.run(self.adapter._persist_message_media(msg))
            self.adapter._emit_media_event(msg)

        video = msg.parsed.videos[0]
        self.assertEqual(video["local_path"], str(cached.resolve()))
        self.assertTrue(Path(video["local_path"]).is_absolute())
        self.assertEqual(video["file"], cached.name)
        self.assertEqual(msg.parsed.segments[0]["data"]["local_path"],
                         str(cached.resolve()))
        payload = emitted[0][1]["media"]
        self.assertEqual(payload["videos"][0]["local_path"], str(cached.resolve()))
        self.assertEqual(payload["media"][0]["kind"], "video")
        self.assertEqual(payload["media"][0]["source"], str(cached.resolve()))
        save.assert_called_once_with("https://cdn/clip.mp4", "")

    def test_unresolved_file_id_does_not_fake_a_local_path(self):
        msg = self.message([{"type": "video", "data": {
            "file": "QQ_FILE_ID", "file_name": "clip.mp4",
        }}])
        asyncio.run(self.adapter._persist_message_media(msg))
        video = msg.parsed.videos[0]
        self.assertEqual(video["local_path"], "")
        self.assertEqual(video["ref"], "QQ_FILE_ID")

    def test_file_id_is_resolved_through_onebot_before_caching(self):
        msg = self.message([{"type": "video", "data": {
            "file": "QQ_FILE_ID", "file_name": "clip.mp4",
        }}])
        cached = self.root / "resolved.mp4"
        cached.write_bytes(b"video")

        class OneBot:
            async def call_action_async(self, action, params):
                self.action = action
                return {"data": {"url": "https://cdn/resolved.mp4"}}

        self.adapter._onebot = OneBot()
        with patch.object(self.adapter, "_persist_image", return_value=str(cached)):
            asyncio.run(self.adapter._persist_av_metadata(
                msg.parsed, group_id="123", message_type="group"))
        self.assertEqual(msg.parsed.videos[0]["local_path"], str(cached.resolve()))
        self.assertEqual(self.adapter._onebot.action, "get_file")

    def test_voice_transcription_prefers_verified_local_file(self):
        audio = self.root / "voice.wav"
        audio.write_bytes(b"RIFF")
        record = {"ref": "https://cdn/voice.silk", "url": "https://cdn/voice.silk",
                  "path": "", "file": "id", "file_id": "id", "id": "id",
                  "seconds": 2, "local_path": str(audio)}
        msg = self.message([])
        msg.parsed.records = [record]
        msg.user_id = "1"
        msg.group_id = "2"
        calls = []
        hook = SimpleNamespace(
            has=lambda name: True,
            emit=lambda name, **kwargs: calls.append(kwargs) or ["识别文本"],
        )
        self.adapter._hook_manager = hook
        asyncio.run(self.adapter._prepare_voices("group:2", [msg]))
        media = calls[0]["media"]
        self.assertEqual(media["ref"], str(audio))
        self.assertEqual(media["local_path"], str(audio))
        self.assertEqual(self.adapter._voice_text[record["ref"]], "识别文本")

    def test_model_text_contains_only_real_local_paths(self):
        audio = self.root / "voice.wav"
        audio.write_bytes(b"voice")
        msg = self.message([{"type": "record", "data": {"file": "remote-id"}}])
        msg.parsed.text = "[语音][视频：clip.mp4]"
        msg.parsed.records = [{"ref": "remote-id", "local_path": str(audio)}]
        msg.parsed.videos = [{"name": "clip.mp4", "local_path": "/remote/napcat/clip.mp4"}]
        text = self.adapter._message_text_for_model(msg)
        self.assertIn(str(audio), text)
        self.assertNotIn("/remote/napcat/clip.mp4", text)


if __name__ == "__main__":
    unittest.main()
