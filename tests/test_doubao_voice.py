"""Unit tests for the Ark Agent Plan Doubao TTS and ASR providers."""
import base64
import gzip
import io
import json
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from plugins.tts import providers
from plugins.voice_recognition import asr
from plugins.voice_recognition import doubao


def _server_response(payload, *, sequence=1, last=False):
    body = gzip.compress(json.dumps(payload).encode("utf-8"))
    flags = 0b0011 if last else 0b0001
    return (bytes((0x11, (0b1001 << 4) | flags, 0x11, 0))
            + struct.pack(">i", -sequence if last else sequence)
            + struct.pack(">I", len(body)) + body)


def _wav(rate=24000, frames=2400):
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x01\x00" * frames)
    return output.getvalue()


class DoubaoTTSTest(unittest.TestCase):
    def test_agent_plan_jsonl_audio_and_payload(self):
        audio = b"ID3" + b"\x03" * 400
        lines = [
            json.dumps({"code": 0, "data": base64.b64encode(audio[:100]).decode()}).encode(),
            json.dumps({"code": 0, "data": base64.b64encode(audio[100:]).decode()}).encode(),
            json.dumps({"code": 20000000, "message": "OK"}).encode(),
        ]
        seen = {}

        class Response:
            status_code = 200
            text = ""

            def iter_lines(self):
                return iter(lines)

            def close(self):
                pass

        def post(url, **kwargs):
            seen["url"] = url
            seen.update(kwargs)
            return Response()

        config = {"providers": {"order": ["doubao"], "doubao": {
            "enabled": True,
            "base_url": providers.DOUBAO_DEFAULT_URL,
            "api_key": "test-key", "resource_id": "seed-tts-2.0",
            "speaker": "zh_female_vv_uranus_bigtts", "language": "ja",
            "format": "mp3", "sample_rate": 24000,
        }}}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                providers.requests, "post", side_effect=post):
            path, provider = providers.synthesize(config, "こんにちは", Path(tmp))
            self.assertEqual(path.read_bytes(), audio)
        self.assertEqual(provider, "doubao")
        self.assertEqual(seen["headers"]["X-Api-Key"], "test-key")
        self.assertEqual(seen["headers"]["X-Api-Resource-Id"], "seed-tts-2.0")
        params = seen["json"]["req_params"]
        self.assertEqual(params["text"], "こんにちは")
        self.assertEqual(params["audio_params"]["explicit_language"], "ja")


class DoubaoASRTest(unittest.TestCase):
    def test_binary_protocol_round_trip(self):
        request = doubao.build_full_request({"audio": {"format": "pcm"}}, 1)
        self.assertEqual(request[:4], b"\x11\x11\x11\x00")
        sequence, size = struct.unpack(">iI", request[4:12])
        self.assertEqual(sequence, 1)
        payload = json.loads(gzip.decompress(request[12:12 + size]))
        self.assertEqual(payload["audio"]["format"], "pcm")

        parsed = doubao.parse_response(_server_response(
            {"result": {"text": "你好"}}, sequence=2, last=True))
        self.assertTrue(parsed["is_last"])
        self.assertEqual(doubao.response_text(parsed["payload"]), "你好")

    def test_transcribe_converts_audio_and_sends_negative_last_packet(self):
        class FakeSocket:
            def __init__(self):
                self.sent = []
                self.responses = [
                    _server_response({}, sequence=1),
                    _server_response({"result": {"text": "语音测试"}},
                                     sequence=2, last=True),
                ]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def send(self, data):
                self.sent.append(data)

            def recv(self, timeout=None):
                return self.responses.pop(0)

        socket = FakeSocket()
        client = doubao.DoubaoASR({"api_key": "test-key"})
        with mock.patch.object(client, "_connect", return_value=socket):
            text = client.transcribe_bytes(_wav(), "voice.wav", language="zh")
        self.assertEqual(text, "语音测试")
        self.assertEqual(len(socket.sent), 2)
        full_payload = json.loads(gzip.decompress(socket.sent[0][12:]))
        self.assertEqual(full_payload["audio"]["rate"], 16000)
        self.assertEqual(full_payload["audio"]["language"], "zh-CN")
        audio_packet = socket.sent[1]
        self.assertEqual(audio_packet[1] & 0x0F, 0b0011)
        self.assertEqual(struct.unpack(">i", audio_packet[4:8])[0], -2)
        # 0.1 s at 24 kHz becomes 1600 PCM samples at 16 kHz.
        compressed_size = struct.unpack(">I", audio_packet[8:12])[0]
        pcm = gzip.decompress(audio_packet[12:12 + compressed_size])
        self.assertEqual(len(pcm), 3200)

    def test_provider_uses_agent_plan_fallback_key(self):
        backend = asr.create_asr({
            "provider": "doubao", "doubao": {"api_key": ""},
        }, fallback_base_url="https://ark.cn-beijing.volces.com/api/plan/v3",
           fallback_api_key="plan-key")
        self.assertIsInstance(backend, doubao.DoubaoASR)
        self.assertEqual(backend.api_key, "plan-key")
        self.assertTrue(backend.configured)


if __name__ == "__main__":
    unittest.main()
