"""Tests for image-to-image input handling and local output storage."""
from __future__ import annotations

import base64
from pathlib import Path

import pytest

import plugins.image_gen.client as client_mod
import plugins.image_gen.store as store_mod
from plugins.image_gen import ImageGenPlugin
from plugins.image_gen.client import ImageClient, ImageGenError, resolve_image_ref

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x11" * 20


class _FakeResponse:
    status_code = 200
    text = ""

    def __init__(self, body=None):
        self._body = body or {"data": [{"url": "http://example.test/out.png"}]}

    def json(self):
        return self._body


class _FakeHttpxClient:
    def __init__(self, seen, body=None, **kwargs):
        self.seen = seen
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, json=None, headers=None):
        self.seen.append((url, json))
        return _FakeResponse(self._body)


def _make_client(monkeypatch, tmp_path, body=None):
    seen = []
    monkeypatch.setattr(
        client_mod.httpx, "Client",
        lambda *a, **kw: _FakeHttpxClient(seen, body=body, **kw),
    )
    client = ImageClient(
        api_key="k",
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        model="doubao-seedream-5-0-flash-260915",
    )
    return client, seen


def test_local_path_string_becomes_data_uri(monkeypatch, tmp_path):
    img = tmp_path / "ref.png"
    img.write_bytes(PNG_BYTES)
    client, seen = _make_client(monkeypatch, tmp_path)

    # Passing a bare string must not iterate over characters of the path.
    client.generate("turn into watercolor", image=str(img))
    payload = seen[0][1]
    expected = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode()
    assert payload["image"] == [expected]


def test_relative_path_and_file_uri(monkeypatch, tmp_path):
    img = tmp_path / "ref.jpg"
    img.write_bytes(JPEG_BYTES)
    monkeypatch.chdir(tmp_path)

    ref_rel = resolve_image_ref("ref.jpg")
    assert ref_rel.startswith("data:image/jpeg;base64,")
    assert ref_rel == resolve_image_ref(img.as_uri())


def test_remote_url_and_data_uri_passthrough(tmp_path):
    assert resolve_image_ref("https://example.com/a.png") == "https://example.com/a.png"
    uri = "data:image/png;base64,AAAA"
    assert resolve_image_ref(uri) == uri


def test_multiple_images_mix_local_and_remote(monkeypatch, tmp_path):
    img = tmp_path / "ref.png"
    img.write_bytes(PNG_BYTES)
    client, seen = _make_client(monkeypatch, tmp_path)

    client.generate("merge styles", image=[str(img), "https://example.com/b.png"])
    payload = seen[0][1]
    assert payload["image"][0].startswith("data:image/png;base64,")
    assert payload["image"][1] == "https://example.com/b.png"


def test_missing_local_file_raises_before_http(monkeypatch, tmp_path):
    client, seen = _make_client(monkeypatch, tmp_path)
    with pytest.raises(ImageGenError, match="参考图不存在"):
        client.generate("edit", image=str(tmp_path / "nope.png"))
    assert seen == []


def test_input_size_limit_enforced(tmp_path):
    img = tmp_path / "big.png"
    img.write_bytes(PNG_BYTES)
    with pytest.raises(ImageGenError, match="超过大小上限"):
        resolve_image_ref(str(img), max_bytes=4)


def test_invalid_data_uri_rejected():
    with pytest.raises(ImageGenError, match="data URI"):
        resolve_image_ref("data:image/png;base64,")


def test_tool_schema_exposes_image():
    from src.tools import ToolRegistry

    plugin = ImageGenPlugin()
    registry = ToolRegistry()

    class _Cmds:
        def register(self, *a, **kw):
            pass

    class _Ctx:
        tool_registry = registry
        command_registry = _Cmds()

    plugin._ctx = _Ctx()
    plugin._register(registry)
    tool = registry.get("generate_image")
    props = tool.to_openai_format()["function"]["parameters"]["properties"]
    assert "image" in props
    dumped = str(props["image"])
    assert "string" in dumped and "array" in dumped


def test_end_to_end_i2i_saves_output_locally(monkeypatch, tmp_path):
    src_img = tmp_path / "input.png"
    src_img.write_bytes(PNG_BYTES)
    out_bytes = JPEG_BYTES + b"generated"
    b64_out = base64.b64encode(out_bytes).decode()

    monkeypatch.setattr(store_mod, "IMAGES_DIR", tmp_path / "generated")
    client, seen = _make_client(
        monkeypatch, tmp_path,
        body={"data": [{"b64_json": b64_out}], "seed": 42},
    )

    plugin = ImageGenPlugin()
    plugin._client = client
    plugin._cfg = {
        "defaults": {},
        "delivery": {"send_to_qq": False, "max_bytes": 0},
        "input": {"max_bytes": 1024 * 1024},
        "api": {"timeout": 10},
    }
    result = plugin._tool_generate(prompt="改成蓝色背景", image=str(src_img))
    payload = seen[0][1]
    assert payload["image"][0].startswith("data:image/png;base64,")
    # Tool result no longer only points at the remote URL.
    assert "本地保存路径：" in result

    files = list((tmp_path / "generated").iterdir())
    assert len(files) == 1
    assert files[0].read_bytes() == out_bytes
    assert str(files[0]) in result
