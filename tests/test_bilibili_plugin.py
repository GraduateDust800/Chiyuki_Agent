"""Offline tests for the ``bilibili`` plugin.

Nothing here touches the network: the interesting logic is *what* to download
(quality/codec/audio selection, small ``VideoQuality`` enums are cheap to fake),
how file names are sanitised, and how a user supplied reference is parsed.  The
integration path (play-url → CDN → ffmpeg) is exercised by hand; these tests pin
the decisions that are easy to break silently.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest import mock

from bilibili_api.video import AudioQuality, AudioStreamDownloadURL, VideoCodecs, \
    VideoQuality, VideoStreamDownloadURL

from plugins.bilibili import config as bili_config
from plugins.bilibili import download, api


def _video_stream(quality: VideoQuality, codec: VideoCodecs = VideoCodecs.AVC,
                  bandwidth: int = 1000) -> VideoStreamDownloadURL:
    return VideoStreamDownloadURL(
        url="https://example.invalid/video.m4s",
        video_quality=quality,
        video_codecs=codec,
        backup_url=[],
        bandwidth=bandwidth,
        codecs="avc1.64001f" if codec is VideoCodecs.AVC else "hev1.1.6",
        frame_rate=30.0,
        scale=(1920, 1080),
        sar=(1, 1),
        mime_type="video/mp4",
        segment_base_initialization="",
        segment_base_index_range="",
    )


def _audio_stream(quality: AudioQuality) -> AudioStreamDownloadURL:
    return AudioStreamDownloadURL(
        url="https://example.invalid/audio.m4s",
        audio_quality=quality,
        backup_url=[],
        bandwidth=192000,
        codecs="mp4a.40.2",
        mime_type="audio/mp4",
        segment_base_initialization="",
        segment_base_index_range="",
    )


class QualityConfigTest(unittest.TestCase):
    def test_aliases(self):
        cases = {
            "1080P": "1080p",
            "720": "720p",
            "2160": "4k",
            "4K": "4k",
            "1080p+": "1080p+",
            "best": "best",
            "": "best",
            "whatever": "best",
        }
        for raw, expected in cases.items():
            self.assertEqual(bili_config.normalize_quality(raw), expected, raw)

    def test_default_config_is_complete(self):
        cfg = bili_config.load_config()
        self.assertTrue(cfg["enabled"])
        self.assertIn("quality", cfg["download"])
        self.assertIn("ffmpeg", cfg["download"])
        self.assertEqual(cfg["download"]["codec"], "avc")
        # A missing user file must not change the shape of the config.
        self.assertIsInstance(cfg["login"], dict)

    def test_download_dir_override_is_created(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "clips"
            resolved = bili_config.download_dir({"download": {"dir": str(target)}})
            self.assertEqual(resolved, target)
            self.assertTrue(target.is_dir())


class SelectVideoStreamTest(unittest.TestCase):
    def setUp(self):
        self.streams = [
            _video_stream(VideoQuality._1080P, VideoCodecs.AV1),
            _video_stream(VideoQuality._1080P, VideoCodecs.HEV),
            _video_stream(VideoQuality._1080P, VideoCodecs.AVC),
            _video_stream(VideoQuality._720P, VideoCodecs.AVC),
            _video_stream(VideoQuality._480P, VideoCodecs.AVC),
        ]

    def test_prefers_requested_codec(self):
        picked = download.select_video_stream(self.streams, "1080p", "avc")
        self.assertIs(picked.video_quality, VideoQuality._1080P)
        self.assertIs(picked.video_codecs, VideoCodecs.AVC)

    def test_never_exceeds_requested_quality(self):
        picked = download.select_video_stream(self.streams, "720p", "auto")
        self.assertIs(picked.video_quality, VideoQuality._720P)

    def test_best_uses_highest_available(self):
        picked = download.select_video_stream(self.streams, "best", "avc")
        self.assertIs(picked.video_quality, VideoQuality._1080P)

    def test_missing_quality_falls_back_to_best_available(self):
        picked = download.select_video_stream(self.streams, "4k", "auto")
        self.assertIs(picked.video_quality, VideoQuality._1080P)

    def test_special_quality_never_leaks_into_a_normal_request(self):
        streams = [_video_stream(VideoQuality.HDR, VideoCodecs.HEV),
                   _video_stream(VideoQuality._720P, VideoCodecs.AVC)]
        picked = download.select_video_stream(streams, "best", "avc")
        self.assertIs(picked.video_quality, VideoQuality._720P)

    def test_unknown_codec_falls_back_to_same_quality(self):
        picked = download.select_video_stream(self.streams, "1080p", "auto")
        self.assertIs(picked.video_quality, VideoQuality._1080P)
        # Compatibility-first order: AVC wins over HEVC/AV1.
        self.assertIs(picked.video_codecs, VideoCodecs.AVC)

    def test_no_video_stream(self):
        self.assertIsNone(download.select_video_stream([], "best", "avc"))


class SelectAudioStreamTest(unittest.TestCase):
    def test_respects_ceiling(self):
        streams = [_audio_stream(AudioQuality._64K),
                   _audio_stream(AudioQuality._132K),
                   _audio_stream(AudioQuality._192K)]
        picked = download.select_audio_stream(streams, "132k")
        self.assertIs(picked.audio_quality, AudioQuality._132K)

    def test_defaults_to_best_when_requested_missing(self):
        streams = [_audio_stream(AudioQuality._64K)]
        picked = download.select_audio_stream(streams, "192k")
        self.assertIs(picked.audio_quality, AudioQuality._64K)

    def test_no_audio_stream(self):
        self.assertIsNone(download.select_audio_stream([], "192k"))


class FileNameTest(unittest.TestCase):
    def test_illegal_characters_are_replaced(self):
        self.assertEqual(download.safe_name('a/b:c*?"<>|d'), "a_b_c______d")

    def test_trailing_dots_and_spaces_are_trimmed(self):
        self.assertEqual(download.safe_name("  name...  "), "name")

    def test_empty_name_gets_a_fallback(self):
        self.assertEqual(download.safe_name("   "), "bilibili")

    def test_long_names_are_cut(self):
        self.assertLessEqual(len(download.safe_name("字" * 200, max_length=80)), 80)

    def test_page_suffix_is_appended(self):
        stem = download._final_stem("{title}", {"title": "标题", "bvid": "BV1"}, "P2", 2)
        self.assertTrue(stem.endswith("_P2"))

    def test_template_placeholders(self):
        stem = download._final_stem("{bvid}_{page}", {"title": "标题", "bvid": "BV1x"}, "P2", 2)
        self.assertEqual(stem, "BV1x_2")

    def test_broken_template_falls_back_to_title(self):
        stem = download._final_stem("{nope}", {"title": "标题", "bvid": "BV1"}, "P1", 1)
        self.assertEqual(stem, "标题")


class ParseTargetTest(unittest.TestCase):
    def test_bvid(self):
        self.assertEqual(api.parse_target("BV1xx411c7mD")["bvid"], "BV1xx411c7mD")

    def test_url_with_page(self):
        parsed = api.parse_target("https://www.bilibili.com/video/BV1xx411c7mD?p=3")
        self.assertEqual(parsed["bvid"], "BV1xx411c7mD")
        self.assertEqual(parsed["page"], 3)

    def test_av_number(self):
        parsed = api.parse_target("av170001")
        self.assertEqual(parsed["aid"], 170001)

    def test_short_link_is_expanded(self):
        with mock.patch.object(api, "_expand_short_url",
                               return_value="https://www.bilibili.com/video/BV1xx411c7mD?p=2"):
            parsed = api.parse_target("https://b23.tv/abcdefg")
        self.assertEqual(parsed["bvid"], "BV1xx411c7mD")
        self.assertEqual(parsed["page"], 2)

    def test_garbage_is_rejected(self):
        with self.assertRaises(api.BiliError):
            api.parse_target("hello there")

    def test_empty_is_rejected(self):
        with self.assertRaises(api.BiliError):
            api.parse_target("")


class PluginRegistrationTest(unittest.TestCase):
    def _load_plugin(self):
        from src.commands import CommandRegistry
        from src.hooks import HookManager
        from src.plugin import PluginContext
        from src.tools import ToolRegistry
        from plugins.bilibili import BilibiliPlugin

        ctx = PluginContext(command_registry=CommandRegistry(),
                            tool_registry=ToolRegistry(),
                            hook_manager=HookManager())
        plugin = BilibiliPlugin()
        plugin.on_load(ctx)
        return plugin, ctx

    def test_every_tool_has_a_handler(self):
        plugin, ctx = self._load_plugin()
        try:
            definitions = ctx.tool_registry.list_definitions()
            names = {item["function"]["name"] for item in definitions if isinstance(item, dict)}
            self.assertGreaterEqual(len(names), 19)
            for name in names:
                self.assertTrue(name.startswith("bili_"), name)
                handler = getattr(plugin, "_tool_" + name[len("bili_"):], None)
                self.assertTrue(callable(handler), name)
        finally:
            plugin.on_unload(ctx)

    def test_download_tool_declares_live_output_and_enum(self):
        plugin, ctx = self._load_plugin()
        try:
            tool = ctx.tool_registry.get("bili_download")
            self.assertIsNotNone(tool)
            properties = tool.parameters["properties"]
            self.assertIn("live_output", properties)
            self.assertEqual(properties["kind"]["enum"], ["video", "audio"])
        finally:
            plugin.on_unload(ctx)

    def test_bad_target_returns_an_error_envelope(self):
        plugin, ctx = self._load_plugin()
        try:
            payload = json.loads(plugin._tool_video_info("not a video"))
            self.assertFalse(payload["success"])
            self.assertIn("error", payload)
        finally:
            plugin.on_unload(ctx)

    def test_delivery_without_send_file_is_a_noop(self):
        plugin, ctx = self._load_plugin()
        try:
            self.assertEqual(plugin._deliver(["/tmp/whatever.mp4"]), [])
        finally:
            plugin.on_unload(ctx)


class FakeResponse:
    """Minimal stand-in for ``httpx.Response`` used by the login flow."""

    def __init__(self, payload, set_cookie=None):
        self._payload = payload
        self.headers = mock.Mock()
        self.headers.get_list = lambda name: list(set_cookie or [])

    def json(self):
        return self._payload


class FakeClient:
    """Routes requests by URL prefix; records every call."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, params=None, headers=None, **kwargs):
        self.calls.append((url, params, headers))
        for prefix, handler in self.routes.items():
            if url.startswith(prefix):
                return handler(params, headers) if callable(handler) else handler
        raise AssertionError("unexpected request to " + url)

    def close(self):
        pass


GENERATE = {"code": 0,
            "data": {"url": "https://account.bilibili.com/x?qrcode_key=K",
                     "qrcode_key": "K"}}
NAV_OK = {"code": 0, "data": {"isLogin": True, "uname": "猫猫", "mid": 4242}}


class LoginFlowTest(unittest.TestCase):
    """The scan -> confirmed -> credential path used to fake success silently."""

    def setUp(self):
        import tempfile
        from plugins.bilibili import api, login
        self.login = login
        self.api = api
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.tmp = Path(self._dir.name)

        original = api.CREDENTIAL_PATH
        api.CREDENTIAL_PATH = self.tmp / "credential.json"
        self.addCleanup(lambda: setattr(api, "CREDENTIAL_PATH", original))

    def _session(self, routes):
        """Build a session whose QR code has already been generated.

        ``start()`` calls ``_reset()`` internally, which drops any injected
        client, so the fake client must be installed *after* it runs.
        """
        session = self.login.LoginSession()
        started = session.start({"login": {"qrcode_path": str(self.tmp / "qr.png")}})
        assert started["status"] == "qrcode_ready", started
        client = FakeClient(routes)
        session._client = client
        return session, client

    def _routes(self, poll, nav=None):
        return {
            self.login._GENERATE_URL: lambda p, h: FakeResponse(GENERATE),
            self.login._POLL_URL: poll,
            self.login._NAV_URL: nav or (lambda p, h: FakeResponse(NAV_OK)),
        }

    def test_cookies_from_set_cookie_headers_are_accepted(self):
        """B站可能只通过 Set-Cookie 下发 cookie，这条路必须能走通。"""
        polls = [
            FakeResponse({"code": 0, "data": {"code": 86101, "url": "", "refresh_token": ""}}),
            FakeResponse({"code": 0, "data": {"code": 0, "url": "", "refresh_token": "tok-123"}},
                         set_cookie=["SESSDATA=sess%2Cabc; Path=/; HttpOnly",
                                     "bili_jct=JCT1; Path=/",
                                     "DedeUserID=4242; Path=/",
                                     "buvid3=BUVID3X; Path=/"]),
        ]
        session, _ = self._session(self._routes(lambda p, h: polls.pop(0)))
        self.assertEqual(session.check()["status"], "scanning")
        result = session.check()
        self.assertEqual(result["status"], "done", result)
        saved = json.loads(self.api.CREDENTIAL_PATH.read_text())
        self.assertEqual(saved["sessdata"], "sess%2Cabc")
        self.assertEqual(saved["bili_jct"], "JCT1")
        self.assertEqual(saved["buvid3"], "BUVID3X")
        self.assertEqual(saved["ac_time_value"], "tok-123")

    def test_legacy_url_cookies_still_work(self):
        link = ("https://passport.biligame.com/crossDomain?DedeUserID=777"
                "&SESSDATA=SESS&bili_jct=J&buvid3=B3&buvid4=B4")
        session, _ = self._session(self._routes(lambda p, h: FakeResponse(
            {"code": 0, "data": {"code": 0, "url": link, "refresh_token": "rt"}})))
        result = session.check()
        self.assertEqual(result["status"], "done", result)
        saved = json.loads(self.api.CREDENTIAL_PATH.read_text())
        self.assertEqual(saved["sessdata"], "SESS")
        self.assertEqual(saved["dedeuserid"], "777")

    def test_no_cookie_is_a_failure_not_a_fake_success(self):
        session, _ = self._session(self._routes(lambda p, h: FakeResponse(
            {"code": 0, "data": {"code": 0, "url": "", "refresh_token": ""}})))
        result = session.check()
        self.assertEqual(result["status"], "failed")
        self.assertFalse(self.api.CREDENTIAL_PATH.exists())

    def test_nav_rejection_blocks_saving(self):
        session, _ = self._session(self._routes(
            lambda p, h: FakeResponse(
                {"code": 0, "data": {"code": 0, "url": "", "refresh_token": "rt"}},
                set_cookie=["SESSDATA=dead; Path=/"]),
            nav=lambda p, h: FakeResponse({"code": -101, "data": {"isLogin": False}}),
        ))
        result = session.check()
        self.assertEqual(result["status"], "failed")
        self.assertFalse(self.api.CREDENTIAL_PATH.exists())


if __name__ == "__main__":
    unittest.main()
