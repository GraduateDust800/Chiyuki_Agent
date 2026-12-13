"""Download links must point at files that actually exist.

A model may pass a pretty display name (``报告（终稿）.pdf``) to ``send_file``.
The copy on disk is sanitised (``报告_终稿_.pdf``), so building the URL from
the display name produced links that 404'd. These tests pin the split between
the stored path (URL) and the display label (query string / card title), and
the fallback that repairs links built from unsanitised names.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import plugins.file_share as fs_plugin
import plugins.file_share.server as fs_server
from plugins.file_share import store


class FileUrlTest(unittest.TestCase):
    def test_path_uses_stored_name_query_uses_display(self):
        url = fs_server.file_url(
            {"server": {"port": 8090}}, "报告_终稿_.pdf",
            display_name="报告（终稿）.pdf", relative=True)
        parts = urlsplit(url)
        self.assertEqual(unquote(parts.path), "/f/报告_终稿_.pdf")
        self.assertEqual(parse_qs(parts.query)["name"], ["报告（终稿）.pdf"])

    def test_display_defaults_to_stored(self):
        url = fs_server.file_url({"server": {}}, "a b.txt", relative=True)
        self.assertTrue(url.startswith("/f/a%20b.txt?"))
        self.assertIn("name=a+b.txt", url)


class ResolveServedTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        (self.dir / "告诉我_你是怎么作曲的.mp4").write_bytes(b"x")
        self._orig = fs_server.SERVED_DIR
        fs_server.SERVED_DIR = self.dir
        self.addCleanup(setattr, fs_server, "SERVED_DIR", self._orig)

    def test_exact_name(self):
        self.assertIsNotNone(fs_server.resolve_served("告诉我_你是怎么作曲的.mp4"))

    def test_sanitised_fallback_repairs_old_links(self):
        # Full-width comma never survives safe_name; the old link used it.
        got = fs_server.resolve_served("告诉我，你是怎么作曲的.mp4")
        self.assertIsNotNone(got)
        self.assertEqual(got.name, "告诉我_你是怎么作曲的.mp4")

    def test_traversal_and_missing_still_404(self):
        self.assertIsNone(fs_server.resolve_served("../secret.txt"))
        self.assertIsNone(fs_server.resolve_served("nope.pdf"))


class PublishTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self._orig = fs_plugin.SERVED_DIR
        fs_plugin.SERVED_DIR = self.dir
        self.addCleanup(setattr, fs_plugin, "SERVED_DIR", self._orig)

    def test_display_name_never_becomes_the_path(self):
        src_dir = self.dir / "src"
        src_dir.mkdir()
        src = src_dir / "告诉我，你是怎么作曲的.mp4"
        src.write_bytes(b"video")
        plugin = fs_plugin.FileSharePlugin()
        plugin._cfg = {"max_bytes": 0, "proxy_urls": True,
                       "image_extensions": [".png"],
                       "server": {"port": 8090}}
        info = plugin.publish(str(src), "告诉我，你是怎么作曲的_千雪特供版.mp4")

        stored = Path(unquote(urlsplit(info["url"]).path))
        self.assertTrue(stored.name)
        # The URL path must name an existing file...
        self.assertTrue((self.dir / stored.name).is_file())
        # ...while the label keeps the pretty name for the UI.
        self.assertEqual(info["name"], "告诉我，你是怎么作曲的_千雪特供版.mp4")
        self.assertEqual(store.safe_name(stored.name), stored.name)

    def test_no_display_name_keeps_source_label(self):
        src_dir = self.dir / "src"
        src_dir.mkdir()
        src = src_dir / "kawaii.mp3"
        src.write_bytes(b"audio")
        plugin = fs_plugin.FileSharePlugin()
        plugin._cfg = {"max_bytes": 0, "proxy_urls": True,
                       "image_extensions": [".png"],
                       "server": {"port": 8090}}
        info = plugin.publish(str(src))
        self.assertEqual(info["name"], "kawaii.mp3")
        self.assertEqual(Path(unquote(urlsplit(info["url"]).path)).name, "kawaii.mp3")


if __name__ == "__main__":
    unittest.main()
