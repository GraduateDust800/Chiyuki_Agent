"""Tests for extended QQ message segment types (video / cards / share / ...).

Mirrors MaiBot's component handling: every non-text segment must end up as
either a structured field on :class:`ParsedMessage` or a readable ``[标记]``
marker in the flattened text — never a bare unknown placeholder.
"""
import json
import unittest
from unittest.mock import patch

from plugins.qq_adapter.i18n import (media_card_named, media_location_named,
                                     media_music_named, media_share_named,
                                     media_video_named)
from plugins.qq_adapter.segment import (ParsedMessage, build_rich_segments,
                                        json_card_text, parse_message,
                                        xml_card_text)


class JsonCardTextTests(unittest.TestCase):
    def test_prompt_and_meta_news(self):
        raw = json.dumps({
            "app": "com.tencent.structmsg",
            "prompt": "[分享]看看这个",
            "meta": {"news": {
                "title": "某篇文章", "desc": "很长的摘要",
                "jumpUrl": "https://example.com/a",
            }},
        }, ensure_ascii=False)
        text = json_card_text(raw)
        self.assertIn("[分享]看看这个", text)
        self.assertIn("某篇文章", text)
        self.assertIn("https://example.com/a", text)

    def test_music_card_meta(self):
        raw = json.dumps({
            "app": "com.tencent.music",
            "meta": {"music": {"title": "歌曲名", "desc": "歌手 - 专辑"}},
        }, ensure_ascii=False)
        text = json_card_text(raw)
        self.assertIn("歌曲名", text)
        self.assertIn("歌手 - 专辑", text)

    def test_invalid_json_returns_empty(self):
        self.assertEqual(json_card_text("not json {"), "")
        self.assertEqual(json_card_text(""), "")
        self.assertEqual(json_card_text(None), "")

    def test_dict_input(self):
        self.assertEqual(
            json_card_text({"prompt": "你好"}), "你好")


class XmlCardTextTests(unittest.TestCase):
    def test_cdata_fields(self):
        raw = ("<msg><title><![CDATA[标题文字]]></title>"
               "<summary><![CDATA[摘要内容]]></summary>"
               "<url>https://example.com/x</url></msg>")
        text = xml_card_text(raw)
        self.assertIn("标题文字", text)
        self.assertIn("摘要内容", text)
        self.assertIn("https://example.com/x", text)

    def test_empty(self):
        self.assertEqual(xml_card_text(""), "")
        self.assertEqual(xml_card_text(None), "")


class ParseMessageNewTypesTests(unittest.TestCase):
    def test_video_segment(self):
        parsed = parse_message([{
            "type": "video",
            "data": {"url": "https://cdn/v.mp4", "file_name": "clip.mp4",
                     "file_size": 1024, "seconds": 12},
        }])
        self.assertEqual(len(parsed.videos), 1)
        video = parsed.videos[0]
        self.assertEqual(video["ref"], "https://cdn/v.mp4")
        self.assertEqual(video["name"], "clip.mp4")
        self.assertEqual(video["seconds"], 12)
        self.assertTrue(parsed.has_media)
        self.assertIn("[视频：clip.mp4]", parsed.text)

    def test_video_without_name(self):
        parsed = parse_message([{"type": "video", "data": {"url": "u"}}])
        self.assertEqual(parsed.text, "[视频]")

    def test_json_card(self):
        raw = json.dumps({
            "prompt": "[分享]链接",
            "meta": {"news": {"title": "T", "jumpUrl": "https://e.com"}},
        }, ensure_ascii=False)
        parsed = parse_message([{"type": "json", "data": {"data": raw}}])
        self.assertEqual(len(parsed.cards), 1)
        card = parsed.cards[0]
        self.assertEqual(card["kind"], "json")
        self.assertIn("[分享]链接", card["text"])
        self.assertIn("[卡片：", parsed.text)

    def test_json_forward_stays_forward(self):
        # com.tencent.multimsg with forward config must NOT become a card.
        raw = json.dumps({
            "app": "com.tencent.multimsg",
            "config": {"forward": 1},
            "meta": {"detail": {"resid": "abc123"}},
        }, ensure_ascii=False)
        parsed = parse_message([{"type": "json", "data": {"data": raw}}])
        self.assertEqual(parsed.cards, [])
        self.assertIn("[合并转发]", parsed.text)

    def test_xml_card(self):
        parsed = parse_message([{
            "type": "xml",
            "data": {"data": "<msg><title><![CDATA[公告]]></title></msg>"},
        }])
        self.assertEqual(parsed.cards[0]["kind"], "xml")
        self.assertIn("[卡片：公告]", parsed.text)

    def test_share_segment(self):
        parsed = parse_message([{
            "type": "share",
            "data": {"url": "https://e.com", "title": "好文",
                     "content": "简介"},
        }])
        self.assertEqual(parsed.cards[0]["kind"], "share")
        self.assertEqual(parsed.cards[0]["url"], "https://e.com")
        self.assertIn("[分享：好文]", parsed.text)

    def test_music_segment(self):
        parsed = parse_message([{
            "type": "music",
            "data": {"type": "163", "title": "歌", "artist": "人"},
        }])
        self.assertEqual(parsed.cards[0]["kind"], "music")
        self.assertIn("[音乐：歌 - 人]", parsed.text)

    def test_location_segment(self):
        parsed = parse_message([{
            "type": "location",
            "data": {"lat": "31.2", "lon": "121.4",
                     "title": "外滩", "address": "上海"},
        }])
        self.assertEqual(parsed.cards[0]["kind"], "location")
        self.assertIn("[位置：外滩（上海）]", parsed.text)

    def test_contact_segment(self):
        parsed = parse_message([{
            "type": "contact", "data": {"type": "qq", "qq": "123"},
        }])
        self.assertEqual(parsed.cards[0]["kind"], "contact")
        self.assertEqual(parsed.cards[0]["id"], "123")
        self.assertIn("[名片]", parsed.text)

    def test_cardimage_is_image(self):
        parsed = parse_message([{
            "type": "cardimage", "data": {"url": "https://cdn/big.png"},
        }])
        self.assertEqual(parsed.images, ["https://cdn/big.png"])
        self.assertIn("[图片]", parsed.text)

    def test_markdown_keeps_content(self):
        parsed = parse_message([{
            "type": "markdown", "data": {"content": "**加粗**"},
        }])
        self.assertEqual(parsed.cards[0]["kind"], "markdown")
        self.assertIn("**加粗**", parsed.text)

    def test_tts_keeps_text(self):
        parsed = parse_message([{"type": "tts", "data": {"text": "朗读内容"}}])
        self.assertIn("朗读内容", parsed.text)


class RichSegmentsNewTypesTests(unittest.TestCase):
    def test_video_rich(self):
        rich = build_rich_segments(parse_message([{
            "type": "video",
            "data": {"url": "https://cdn/v.mp4", "file_name": "v.mp4",
                     "seconds": 5},
        }]))
        self.assertEqual(rich[0]["type"], "video")
        self.assertEqual(rich[0]["ref"], "https://cdn/v.mp4")
        self.assertEqual(rich[0]["seconds"], 5)

    def test_card_rich(self):
        raw = json.dumps({"prompt": "P", "meta": {
            "news": {"title": "T"}}}, ensure_ascii=False)
        rich = build_rich_segments(parse_message(
            [{"type": "json", "data": {"data": raw}}]))
        self.assertEqual(rich[0]["type"], "card")
        self.assertEqual(rich[0]["card_type"], "json")
        self.assertIn("P", rich[0]["text"])

    def test_share_music_location_rich(self):
        rich = build_rich_segments(parse_message([
            {"type": "share", "data": {"url": "https://e.com", "title": "S"}},
            {"type": "music", "data": {"title": "M", "artist": "A"}},
            {"type": "location", "data": {"title": "L", "address": "AD"}},
        ]))
        self.assertEqual([item["type"] for item in rich],
                         ["share", "music", "location"])
        self.assertEqual(rich[0]["url"], "https://e.com")
        self.assertEqual(rich[1]["artist"], "A")
        self.assertEqual(rich[2]["address"], "AD")

    def test_cardimage_rich_is_image(self):
        rich = build_rich_segments(parse_message(
            [{"type": "cardimage", "data": {"url": "https://c/x.png"}}]))
        self.assertEqual(rich[0]["type"], "image")

    def test_annotation_sequence_includes_video(self):
        parsed = parse_message([{"type": "video", "data": {"url": "u"}}])
        kinds = [item["kind"] for item in parsed.media_seq]
        self.assertEqual(kinds, ["video"])


class MediaMarkerHelperTests(unittest.TestCase):
    def test_markers(self):
        self.assertEqual(media_video_named(""), "[视频]")
        self.assertEqual(media_video_named("a.mp4"), "[视频：a.mp4]")
        self.assertEqual(media_card_named(""), "[卡片消息]")
        self.assertEqual(media_card_named("x"), "[卡片：x]")
        self.assertEqual(media_share_named(""), "[分享]")
        self.assertEqual(media_share_named("t"), "[分享：t]")
        self.assertEqual(media_music_named("", ""), "[音乐]")
        self.assertEqual(media_music_named("t"), "[音乐：t]")
        self.assertEqual(media_music_named("t", "a"), "[音乐：t - a]")
        self.assertEqual(media_location_named("", ""), "[位置]")
        self.assertEqual(media_location_named("t"), "[位置：t]")
        self.assertEqual(media_location_named("t", "t"), "[位置：t]")
        self.assertEqual(media_location_named("t", "a"), "[位置：t（a）]")


class QuotedScanNewTypesTests(unittest.TestCase):
    """Quoted-message scanning must not silently drop the new types."""

    def _scan(self, segments):
        from plugins.qq_adapter.quoted import _Collector, _Settings, _scan_segments
        collector = _Collector()
        _scan_segments(segments, collector, _Settings())
        return collector

    def test_json_card_in_quote(self):
        raw = json.dumps({"prompt": "[分享]链接",
                          "meta": {"news": {"title": "T"}}},
                         ensure_ascii=False)
        collector = self._scan([{"type": "json", "data": {"data": raw}}])
        self.assertFalse(collector.has_forward)
        self.assertTrue(any("卡片" in piece for piece in collector.inline))
        self.assertTrue(any("[分享]链接" in piece for piece in collector.inline))

    def test_json_forward_in_quote_still_forward(self):
        raw = json.dumps({
            "app": "com.tencent.multimsg",
            "config": {"forward": 1},
            "meta": {"detail": {"resid": "abc"}},
        }, ensure_ascii=False)
        collector = self._scan([{"type": "json", "data": {"data": raw}}])
        self.assertTrue(collector.has_forward)
        self.assertEqual(collector.forward_refs, [("abc", 1)])

    def test_video_in_quote(self):
        collector = self._scan([
            {"type": "video", "data": {"file_name": "v.mp4"}}])
        self.assertTrue(any("[视频：v.mp4]" in piece for piece in collector.inline))

    def test_xml_share_music_location_in_quote(self):
        collector = self._scan([
            {"type": "xml", "data": {"data": "<msg><title>T</title></msg>"}},
            {"type": "share", "data": {"title": "S"}},
            {"type": "music", "data": {"title": "M", "artist": "A"}},
            {"type": "location", "data": {"title": "L", "address": "AD"}},
        ])
        joined = " | ".join(collector.inline)
        self.assertIn("[卡片：T]", joined)
        self.assertIn("[分享：S]", joined)
        self.assertIn("[音乐：M - A]", joined)
        self.assertIn("[位置：L（AD）]", joined)


class OutboundSendTests(unittest.TestCase):
    """Outbound conversion for the new segment types."""

    def _adapter(self):
        from plugins.qq_adapter.adapter import QQAdapter
        adapter = QQAdapter.__new__(QQAdapter)
        adapter._dialect = None
        adapter._notice_cfg = {"track_mute": False}
        adapter._muted_until = {}
        return adapter

    def _chat(self):
        from plugins.qq_adapter.adapter import ChatContext
        return ChatContext(adapter=None, key="group_1", message_type="group",
                           user_id="2", group_id="1", last_message_id="")

    def test_send_video_builds_video_segment(self):
        adapter = self._adapter()
        captured = []

        def fake_dispatch(chat, segments):
            captured.append(segments)
            return True

        with patch.object(adapter, "_dispatch_segments",
                          side_effect=fake_dispatch), \
             patch.object(adapter, "_iter_media_refs",
                          side_effect=lambda v: [v]):
            self.assertTrue(adapter.send_video(self._chat(), "https://c/v.mp4"))
        self.assertEqual(captured[0][0]["type"], "video")
        self.assertEqual(captured[0][0]["data"]["file"], "https://c/v.mp4")

    def test_send_voice_builds_record_segment(self):
        adapter = self._adapter()
        captured = []
        with patch.object(adapter, "_dispatch_segments",
                          side_effect=lambda c, s: captured.append(s) or True), \
             patch.object(adapter, "_iter_media_refs",
                          side_effect=lambda v: [v]):
            self.assertTrue(adapter.send_voice(self._chat(), "https://c/a.mp3"))
        self.assertEqual(captured[0][0]["type"], "record")

    def test_send_json_serializes_dict(self):
        adapter = self._adapter()
        captured = []
        with patch.object(adapter, "_dispatch_segments",
                          side_effect=lambda c, s: captured.append(s) or True):
            self.assertTrue(adapter.send_json(
                self._chat(), {"app": "com.tencent.structmsg"}))
        payload = json.loads(captured[0][0]["data"]["data"])
        self.assertEqual(payload["app"], "com.tencent.structmsg")

    def test_send_music_custom_requires_title_and_jump(self):
        adapter = self._adapter()
        with patch.object(adapter, "_dispatch_segments",
                          side_effect=lambda c, s: True):
            self.assertFalse(adapter.send_music(
                self._chat(), "custom", "只有标题"))
            self.assertTrue(adapter.send_music(
                self._chat(), "custom", "标题", jump_url="https://e.com"))
            # 平台卡片只需要 id
            self.assertTrue(adapter.send_music(self._chat(), "163", "12345"))

    def test_send_music_custom_segment_fields(self):
        adapter = self._adapter()
        captured = []
        with patch.object(adapter, "_dispatch_segments",
                          side_effect=lambda c, s: captured.append(s) or True):
            adapter.send_music(self._chat(), "custom", "歌", artist="人",
                               jump_url="https://e.com",
                               music_url="https://m", pic="https://p")
        data = captured[0][0]["data"]
        self.assertEqual(data["type"], "custom")
        self.assertEqual(data["artist"], "人")
        self.assertEqual(data["music_url"], "https://m")

    def test_send_share_requires_url_and_title(self):
        adapter = self._adapter()
        with patch.object(adapter, "_dispatch_segments",
                          side_effect=lambda c, s: True):
            self.assertFalse(adapter.send_share(self._chat(), "", "t"))
            self.assertFalse(adapter.send_share(self._chat(), "https://e.com", ""))
            self.assertTrue(adapter.send_share(
                self._chat(), "https://e.com", "标题", content="简介"))

    def test_send_contact_validates_type(self):
        adapter = self._adapter()
        captured = []
        with patch.object(adapter, "_dispatch_segments",
                          side_effect=lambda c, s: captured.append(s) or True):
            self.assertFalse(adapter.send_contact(self._chat(), "bogus", "1"))
            self.assertTrue(adapter.send_contact(self._chat(), "group", "42"))
            self.assertEqual(captured[0][0]["data"]["group_id"], 42)
            self.assertTrue(adapter.send_contact(self._chat(), "qq", "42"))
            self.assertEqual(captured[1][0]["data"]["qq"], 42)


if __name__ == "__main__":
    unittest.main()
