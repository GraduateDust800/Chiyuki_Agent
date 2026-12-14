"""Tests for the shared image-generation client payload mapping."""
from __future__ import annotations

from plugins.image_gen.client import ImageClient


class _FakeResponse:
    status_code = 200
    text = ""

    def json(self):
        return {"data": [{"url": "http://example.test/ok.png"}]}


class _FakeHttpxClient:
    def __init__(self, seen):
        self.seen = seen

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, json=None, headers=None):
        self.seen.append(json)
        return _FakeResponse()


def _capture_payload(monkeypatch, **auth):
    import plugins.image_gen.client as client_mod

    seen = []
    monkeypatch.setattr(client_mod.httpx, "Client",
                        lambda *a, **kw: _FakeHttpxClient(seen))
    client = ImageClient(api_key="k", **auth)
    client.generate("a quiet room", image_size="1344x768")
    return seen[0]


def test_ark_seedream_sends_size_instead_of_image_size(monkeypatch):
    payload = _capture_payload(
        monkeypatch,
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        model="doubao-seedream-5-0-flash-260915",
    )
    assert payload["size"] == "1344x768"
    assert "image_size" not in payload
    assert payload["model"] == "doubao-seedream-5-0-flash-260915"


def test_other_providers_keep_using_image_size(monkeypatch):
    payload = _capture_payload(
        monkeypatch,
        base_url="https://api.siliconflow.cn/v1",
        model="Kwai-Kolors/Kolors",
    )
    assert payload["image_size"] == "1344x768"
    assert "size" not in payload
