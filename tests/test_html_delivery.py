"""HTML artifact delivery on QQ.

QQ cannot open an ``.html`` document, so ``src.media_delivery.deliver_file``
renders it to a PNG (headless Chromium) and/or attaches the source file,
depending on ``file_share.html.qq_delivery``.

Run with::

    python -m unittest tests.test_html_delivery -v
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _FakeChat:
    message_type = "private"
    user_id = "1299168661"
    group_id = None


class _FakeAdapter:
    def __init__(self, image_ok=True, file_ok=True):
        self.image_ok = image_ok
        self.file_ok = file_ok
        self.images = []
        self.files = []

    def current_chat(self):
        return _FakeChat()

    def send_image(self, chat, image, name=None):
        self.images.append((str(image), name))
        return self.image_ok

    def send_file(self, chat, file, name=None):
        self.files.append((str(file), name))
        return self.file_ok


class _FakeFileShare:
    name = "file_share"

    def __init__(self, mode="both", shot_dir=None):
        self.mode = mode
        self.shot_dir = Path(shot_dir) if shot_dir else None

    def html_options(self):
        return {"mode": self.mode, "width": 1280, "max_height": 20000,
                "wait_ms": 0, "timeout": 5, "scale": 1}

    def screenshot_dir(self):
        return self.shot_dir


class _FakeQQPlugin:
    name = "qq_adapter"

    def __init__(self, adapter):
        self._adapter = adapter


class _FakePluginManager:
    def __init__(self, plugins):
        self.plugins = plugins


class HtmlDeliveryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.html = self.base / "report.html"
        self.html.write_text(
            "<!doctype html><html><body><h1>报告</h1></body></html>",
            encoding="utf-8",
        )

    def tearDown(self):
        self._tmp.cleanup()

    def _manager(self, mode="both", adapter=None, shot_dir=None):
        adapter = adapter or _FakeAdapter()
        pm = _FakePluginManager([
            _FakeQQPlugin(adapter),
            _FakeFileShare(mode, shot_dir or self.base),
        ])
        return pm, adapter

    def _patch_render(self, ok=True, calls=None):
        from src import media_delivery

        original = media_delivery.render_html_screenshot

        def _fake(html_path, out_path, **kwargs):
            if calls is not None:
                calls.append(kwargs)
            if not ok:
                raise RuntimeError("boom")
            out = Path(out_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            return out

        media_delivery.render_html_screenshot = _fake
        self.addCleanup(setattr, media_delivery, "render_html_screenshot", original)

    # ------------------------------------------------------------------ modes

    def test_both_sends_screenshot_then_file(self):
        from src import media_delivery

        pm, adapter = self._manager("both")
        self._patch_render()
        result = media_delivery.deliver_file(pm, self.html, "报告.html")

        self.assertEqual(result["kind"], "qq")
        self.assertEqual(len(adapter.images), 1)
        self.assertEqual(len(adapter.files), 1)
        shot = Path(adapter.images[0][0])
        self.assertEqual(shot.suffix, ".png")
        self.assertTrue(shot.is_file())
        self.assertIn("截图", result["text"])
        self.assertIn("源文件", result["text"])

    def test_screenshot_only(self):
        from src import media_delivery

        pm, adapter = self._manager("screenshot")
        self._patch_render()
        result = media_delivery.deliver_file(pm, self.html)

        self.assertEqual(len(adapter.images), 1)
        self.assertEqual(adapter.files, [])
        self.assertIn("截图", result["text"])

    def test_file_only_skips_render(self):
        from src import media_delivery

        pm, adapter = self._manager("file")
        calls = []
        self._patch_render(calls=calls)
        result = media_delivery.deliver_file(pm, self.html)

        self.assertEqual(calls, [])
        self.assertEqual(adapter.images, [])
        self.assertEqual(len(adapter.files), 1)
        self.assertIn(".html", result["text"])

    def test_screenshot_failure_falls_back_to_file(self):
        from src import media_delivery

        pm, adapter = self._manager("screenshot")
        self._patch_render(ok=False)
        result = media_delivery.deliver_file(pm, self.html)

        self.assertEqual(adapter.images, [])
        self.assertEqual(len(adapter.files), 1)
        self.assertIn("失败", result["text"])

    def test_image_send_failure_falls_back_in_screenshot_mode(self):
        from src import media_delivery

        adapter = _FakeAdapter(image_ok=False)
        pm, adapter = self._manager("screenshot", adapter=adapter)
        self._patch_render()
        result = media_delivery.deliver_file(pm, self.html)

        self.assertEqual(len(adapter.images), 1)
        self.assertEqual(len(adapter.files), 1)
        self.assertIn("改为发送", result["text"])

    def test_unknown_mode_falls_back_to_both(self):
        from src import media_delivery

        pm, adapter = self._manager("weird-value")
        self.assertEqual(media_delivery._html_options(pm)["mode"], "both")

    def test_non_html_file_is_untouched(self):
        from src import media_delivery

        pdf = self.base / "report.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        pm, adapter = self._manager("both")
        result = media_delivery.deliver_file(pm, pdf)

        self.assertEqual(adapter.images, [])
        self.assertEqual(len(adapter.files), 1)
        self.assertEqual(result["text"], "已发送")


class FileShareHtmlConfigTest(unittest.TestCase):
    def test_yaml_and_defaults(self):
        from plugins.file_share.config import load_config

        cfg = load_config()
        html = cfg.get("html") or {}
        self.assertEqual(html.get("qq_delivery"), "both")
        self.assertGreaterEqual(int(html.get("screenshot_width", 0)), 320)

    def test_plugin_html_options_alias(self):
        from plugins.file_share import FileSharePlugin

        plugin = FileSharePlugin()
        plugin._cfg = {
            "html": {
                "qq_delivery": "OFF",
                "screenshot_width": 10,          # clamped to 320
                "screenshot_timeout": "nope",    # falls back to default
            }
        }
        opts = plugin.html_options()
        self.assertEqual(opts["mode"], "file")
        self.assertEqual(opts["width"], 320)
        self.assertEqual(opts["timeout"], 30)

    def test_plugin_html_options_image_alias(self):
        from plugins.file_share import FileSharePlugin

        plugin = FileSharePlugin()
        plugin._cfg = {"html": {"qq_delivery": "image"}}
        self.assertEqual(plugin.html_options()["mode"], "screenshot")

    def test_missing_section_uses_defaults(self):
        from plugins.file_share import FileSharePlugin

        plugin = FileSharePlugin()
        plugin._cfg = {}
        opts = plugin.html_options()
        self.assertEqual(opts["mode"], "both")

    def test_config_ui_has_html_section(self):
        import yaml

        path = PROJECT_ROOT / "plugins" / "config" / "file_share" / "config.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        ids = [s.get("id") for s in (data.get("config_ui") or {}).get("sections", [])]
        self.assertIn("html", ids)


class AutoSendHookTest(unittest.TestCase):
    """``tool:after_exec`` auto-delivery for freshly written HTML files.

    The dedupe window lives in ``src.media_delivery`` (shared with
    ``image_gen``), so the tests reset it there rather than on the plugin.
    """

    @staticmethod
    def _reset_deliveries():
        from src import media_delivery

        media_delivery._RECENT_DELIVERIES.clear()

    def setUp(self):
        from plugins import file_share as fs

        self.fs = fs
        self._reset_deliveries()
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.html = self.base / "deck.html"
        self.html.write_text("<!doctype html><html><body>x</body></html>",
                             encoding="utf-8")

    def tearDown(self):
        self._reset_deliveries()
        self._tmp.cleanup()

    def _plugin(self, mode="both", auto_send=True, adapter=None):
        from plugins.file_share import FileSharePlugin

        plugin = FileSharePlugin()
        plugin._cfg = {"html": {"qq_delivery": mode, "auto_send": auto_send,
                                "screenshot_wait_ms": 0, "screenshot_timeout": 5}}
        plugin._ctx = None
        adapter = adapter or _FakeAdapter()
        plugin._find_qq_adapter = lambda: adapter
        return plugin, adapter

    def test_shell_output_triggers_delivery(self):
        from src import media_delivery

        original = media_delivery.render_html_screenshot

        def _fake(html_path, out_path, **kwargs):
            out = Path(out_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            return out

        media_delivery.render_html_screenshot = _fake
        self.addCleanup(setattr, media_delivery, "render_html_screenshot",
                        original)

        plugin, adapter = self._plugin()
        plugin._on_tool_after_exec(
            name="execute_shell",
            output=f"wrote artifact\n{self.html}\n",
        )
        self.assertEqual(len(adapter.images), 1)
        self.assertEqual(len(adapter.files), 1)

    def test_other_tools_are_ignored(self):
        plugin, adapter = self._plugin()
        plugin._on_tool_after_exec(name="write_file", output=str(self.html))
        self.assertEqual(adapter.images, [])
        self.assertEqual(adapter.files, [])

    def test_stale_file_is_ignored(self):
        import os

        old = 1_600_000_000
        os.utime(self.html, (old, old))
        plugin, adapter = self._plugin()
        plugin._on_tool_after_exec(name="execute_shell", output=str(self.html))
        self.assertEqual(adapter.images, [])
        self.assertEqual(adapter.files, [])

    def test_auto_send_can_be_disabled(self):
        plugin, adapter = self._plugin(auto_send=False)
        plugin._on_tool_after_exec(name="execute_shell", output=str(self.html))
        self.assertEqual(adapter.images, [])
        self.assertEqual(adapter.files, [])

    def test_no_qq_chat_means_no_delivery(self):
        class _NoChatAdapter(_FakeAdapter):
            def current_chat(self):
                return None

        plugin, adapter = self._plugin(adapter=_NoChatAdapter())
        plugin._on_tool_after_exec(name="execute_shell", output=str(self.html))
        self.assertEqual(adapter.images, [])

    def test_explicit_send_after_auto_send_does_not_duplicate(self):
        from src import media_delivery

        original = media_delivery.render_html_screenshot
        media_delivery.render_html_screenshot = lambda p, o, **k: Path(o)
        self.addCleanup(setattr, media_delivery, "render_html_screenshot",
                        original)

        plugin, adapter = self._plugin()
        plugin._on_tool_after_exec(name="execute_shell", output=str(self.html))
        # Simulate the model still calling send_file for the same artifact.
        media_delivery.mark_delivered(self.html)
        message = plugin._tool_send_file(str(self.html))
        self.assertEqual(len(adapter.images), 1)
        self.assertEqual(len(adapter.files), 1)
        self.assertIn("自动发送", message)

    def test_paths_are_extracted_and_newest_wins(self):
        import time

        other = self.base / "older.html"
        other.write_text("<html></html>", encoding="utf-8")
        old = time.time() - 5
        import os
        os.utime(other, (old, old))
        plugin, adapter = self._plugin()
        paths = plugin._html_paths_from_output(
            f"built {other}\nand {self.html}", plugin.html_options())
        self.assertEqual(paths[0].name, "deck.html")


class HtmlRenderTest(unittest.TestCase):
    """Real headless-Chromium render (skipped when unavailable)."""

    def test_renders_png(self):
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception:
            self.skipTest("playwright 未安装")

        from src.html_render import (default_screenshot_path, is_html_file,
                                     render_html_screenshot)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            html = base / "demo.html"
            html.write_text(
                "<!doctype html><html><head><meta charset='utf-8'>"
                "<style>body{margin:0;background:#111;color:#fff}</style></head>"
                "<body><h1>千雪</h1><script>document.body.insertAdjacentHTML("
                "'beforeend','<p id=x>JS</p>')</script></body></html>",
                encoding="utf-8",
            )
            self.assertTrue(is_html_file(html))
            self.assertFalse(is_html_file(base / "demo.png"))

            out = default_screenshot_path(html, base)
            try:
                render_html_screenshot(html, out, width=640, wait_ms=0, timeout=30)
            except Exception as exc:  # browser binary missing etc.
                self.skipTest(f"chromium 不可用: {exc}")

            self.assertTrue(out.is_file())
            self.assertGreater(out.stat().st_size, 1000)
            self.assertTrue(out.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))


if __name__ == "__main__":
    unittest.main()
