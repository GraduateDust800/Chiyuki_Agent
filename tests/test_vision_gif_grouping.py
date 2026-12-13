"""Regression tests: one animation, one vision request, one description.

Historically ``VisionClient.describe`` looped over the sampled frames and
issued one vision call per frame, so a text-only main model read a stack of
``第 N 帧：…`` captions and lost the motion. These tests pin the current
behaviour: the frames of one animation travel together in a single request
and the model is asked for one overall description.

Run with::

    python -m unittest tests.test_vision_gif_grouping -v
"""

import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from src import vision  # noqa: E402
from src.i18n import get_i18n  # noqa: E402


# --------------------------------------------------------------------------- #
# Fakes standing in for the OpenAI client and the hook manager
# --------------------------------------------------------------------------- #

class _Message:
    def __init__(self, content="", reasoning=None):
        self.content = content
        self.reasoning_content = reasoning


class _Choice:
    def __init__(self, message):
        self.message = message
        self.finish_reason = "stop"


class _Response:
    def __init__(self, text="", reasoning=None):
        self.choices = [_Choice(_Message(text, reasoning))]
        self.usage = None


class _Completions:
    def __init__(self, handler):
        self._handler = handler
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._handler(len(self.calls), kwargs)


class _OpenAI:
    """Drop-in replacement for ``openai.OpenAI`` (no network)."""

    def __init__(self, handler):
        self.chat = types.SimpleNamespace(completions=_Completions(handler))


class _Config:
    api_key = "test-key"
    base_url = "http://vision.invalid/v1"
    model = "test-vision"
    params = {}
    timeout = None


class _Hooks:
    """Emits exactly the ``image:expand`` payload the gif_reader would."""

    def __init__(self, frames=4,
                 text="【GIF 动图】共 6 帧，已抽 4 帧交给视觉模型"):
        self.frames = frames
        self.text = text
        self.emit_calls = []

    def emit(self, name, **kwargs):
        self.emit_calls.append((name, kwargs))
        return [{
            "refs": [f"data:image/jpeg;base64,FRAME{i}" for i in range(self.frames)],
            "text": self.text,
            "kind": "gif",
        }]


class _NoHooks:
    def emit(self, name, **kwargs):
        return []


def _image_parts(kwargs):
    return [part for part in kwargs["messages"][0]["content"]
            if part["type"] == "image_url"]


class VisionGifGroupingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def _client(self, handler, hooks):
        client = vision.VisionClient(
            _Config(), hook_manager=hooks, language="zh-CN", platform="web")
        client.client = _OpenAI(handler)
        return client

    def test_frames_of_one_animation_share_a_single_request(self):
        hooks = _Hooks(frames=4)
        seen = []

        def handler(_n, kwargs):
            seen.append(kwargs)
            return _Response("一只猫从画面左边跳到右边。")

        client = self._client(handler, hooks)
        text = client.describe("https://example.invalid/anim.gif")

        self.assertEqual(len(seen), 1, "frames must be described in one request")
        self.assertEqual(len(_image_parts(seen[0])), 4)
        self.assertIn("整体描述", seen[0]["messages"][0]["content"][-1]["text"])
        self.assertIn("一只猫从画面左边跳到右边", text)
        self.assertIn("交给视觉模型", text)  # gif_reader hint, not "下面给出 N 帧"
        self.assertNotIn("第 1 帧", text)

    def test_a_single_frame_is_not_numbered(self):
        hooks = _Hooks(frames=1)
        client = self._client(lambda n, kw: _Response("只有一张画面。"), hooks)
        text = client.describe("https://example.invalid/one.gif")
        self.assertIn("只有一张画面", text)
        self.assertNotIn("第 1 帧", text)

    def test_multi_image_failure_falls_back_to_the_first_frame(self):
        hooks = _Hooks(frames=3)
        requests = []

        def handler(_n, kwargs):
            images = _image_parts(kwargs)
            requests.append(len(images))
            if len(images) > 1:
                return _Response("")  # endpoint refuses/drops a group request
            return _Response("首帧里有一只猫。")

        client = self._client(handler, hooks)
        text = client.describe("https://example.invalid/anim.gif")

        self.assertEqual(requests[:2], [3, 3])  # group, then thinking-off retry
        self.assertEqual(requests[-1], 1)       # last resort: first frame only
        self.assertIn("首帧里有一只猫", text)
        self.assertNotIn("第 1 帧", text)

    def test_static_image_keeps_one_image_request(self):
        path = Path(self._tmp.name) / "still.png"
        Image.new("RGB", (16, 16), (10, 20, 30)).save(path)
        seen = []

        def handler(_n, kwargs):
            seen.append(kwargs)
            return _Response("一张纯色图片。")

        client = self._client(handler, _NoHooks())
        text = client.describe(str(path))

        self.assertEqual(text, "一张纯色图片。")
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(_image_parts(seen[0])), 1)

    def test_gif_reader_hint_matches_what_the_model_actually_sees(self):
        try:
            from plugins.gif_reader import GifReaderPlugin
            from plugins.gif_reader.config import load_config
            from plugins.gif_reader.decoder import Expansion
        except Exception as exc:  # pragma: no cover - plugin is optional
            self.skipTest(f"gif_reader unavailable: {exc}")

        class _Ctx:
            app_config = types.SimpleNamespace(language="zh-CN")

        plugin = GifReaderPlugin()
        plugin._cfg = load_config()
        plugin._ctx = _Ctx()
        plugin._i18n = get_i18n("zh-CN", plugin_name="gif_reader")
        expansion = Expansion(refs=["a"] * 4, total_frames=10,
                              sampled_frames=4, duration_seconds=2.0,
                              loop_forever=True, kind="gif")

        native = plugin._hint(expansion, "model")
        describe = plugin._hint(expansion, "describe")
        self.assertIn("下面按时间顺序给出", native)
        self.assertIn("交给视觉模型", describe)
        self.assertNotIn("下面按时间顺序给出", describe)


if __name__ == "__main__":
    unittest.main()
