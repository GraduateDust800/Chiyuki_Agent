"""Doubao ASR 2.0 through the Volcengine Ark Agent Plan WebSocket API.

The Agent Plan endpoint uses the SAUC binary protocol, not OpenAI's
``/audio/transcriptions`` API.  Audio is converted to 16 kHz mono PCM and sent
in 200 ms gzip-compressed packets; JSON responses use the same compression.
"""
from __future__ import annotations

import array
import gzip
import io
import json
import struct
import subprocess
import sys
import time
import uuid
import wave
from typing import Any, Dict, Optional

from .asr import ASRError, _resample_pcm16
from src.logger import get_logger

log = get_logger("voice_recognition")

DEFAULT_WS_URL = "wss://openspeech.bytedance.com/api/v3/plan/sauc/bigmodel_nostream"
DEFAULT_RESOURCE_ID = "volc.seedasr.sauc.duration"

_FULL_CLIENT_REQUEST = 0b0001
_AUDIO_ONLY_REQUEST = 0b0010
_FULL_SERVER_RESPONSE = 0b1001
_SERVER_ERROR_RESPONSE = 0b1111
_POS_SEQUENCE = 0b0001
_NEG_WITH_SEQUENCE = 0b0011


def _gzip_packet(message_type: int, flags: int, serialization: int,
                 payload: bytes, sequence: int) -> bytes:
    """Build one version-1 SAUC request packet."""
    header = bytes((0x11, (message_type << 4) | flags,
                    (serialization << 4) | 0b0001, 0))
    compressed = gzip.compress(payload)
    return (header + struct.pack(">i", sequence)
            + struct.pack(">I", len(compressed)) + compressed)


def build_full_request(payload: Dict[str, Any], sequence: int = 1) -> bytes:
    return _gzip_packet(
        _FULL_CLIENT_REQUEST, _POS_SEQUENCE, 0b0001,
        json.dumps(payload, ensure_ascii=False).encode("utf-8"), sequence,
    )


def build_audio_request(pcm: bytes, sequence: int, is_last: bool = False) -> bytes:
    flags = _NEG_WITH_SEQUENCE if is_last else _POS_SEQUENCE
    return _gzip_packet(_AUDIO_ONLY_REQUEST, flags, 0, pcm,
                        -sequence if is_last else sequence)


def parse_response(message: bytes) -> Dict[str, Any]:
    """Parse a binary SAUC server frame into a small response dictionary."""
    raw = bytes(message)
    if len(raw) < 8:
        raise ASRError("豆包 ASR 返回了过短的数据帧")
    header_size = (raw[0] & 0x0F) * 4
    if header_size < 4 or len(raw) < header_size:
        raise ASRError("豆包 ASR 返回了无效的数据帧头")
    message_type = raw[1] >> 4
    flags = raw[1] & 0x0F
    serialization = raw[2] >> 4
    compression = raw[2] & 0x0F
    payload = raw[header_size:]
    sequence: Optional[int] = None
    event: Optional[int] = None
    if flags & 0x01:
        if len(payload) < 4:
            raise ASRError("豆包 ASR 数据帧缺少序号")
        sequence = struct.unpack(">i", payload[:4])[0]
        payload = payload[4:]
    if flags & 0x04:
        if len(payload) < 4:
            raise ASRError("豆包 ASR 数据帧缺少事件号")
        event = struct.unpack(">i", payload[:4])[0]
        payload = payload[4:]
    code = 0
    if message_type == _FULL_SERVER_RESPONSE:
        if len(payload) < 4:
            raise ASRError("豆包 ASR 数据帧缺少响应长度")
        size = struct.unpack(">I", payload[:4])[0]
        payload = payload[4:]
    elif message_type == _SERVER_ERROR_RESPONSE:
        if len(payload) < 8:
            raise ASRError("豆包 ASR 错误帧格式无效")
        code, size = struct.unpack(">iI", payload[:8])
        payload = payload[8:]
    else:
        raise ASRError(f"豆包 ASR 返回了未知消息类型: {message_type}")
    if size != len(payload):
        raise ASRError(f"豆包 ASR 数据帧长度不符: {size} != {len(payload)}")
    if compression == 0b0001 and payload:
        try:
            payload = gzip.decompress(payload)
        except Exception as exc:
            raise ASRError("豆包 ASR 响应解压失败") from exc
    body: Any = None
    if payload:
        if serialization == 0b0001:
            try:
                body = json.loads(payload.decode("utf-8"))
            except Exception as exc:
                raise ASRError("豆包 ASR 响应 JSON 解析失败") from exc
        else:
            body = payload.decode("utf-8", "replace")
    return {
        "code": code,
        "sequence": sequence,
        "event": event,
        "is_last": bool(flags & 0x02),
        "payload": body,
    }


def response_text(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    result = payload.get("result")
    if isinstance(result, dict):
        text = str(result.get("text") or "").strip()
        if text:
            return text
        utterances = result.get("utterances")
        if isinstance(utterances, list):
            return "".join(str(item.get("text") or "") for item in utterances
                           if isinstance(item, dict)).strip()
    return str(payload.get("text") or "").strip()


def _mono_pcm16(pcm: bytes, channels: int) -> bytes:
    if channels == 1:
        return pcm
    src = array.array("h")
    src.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        src.byteswap()
    mono = array.array("h", bytes(2 * (len(src) // channels)))
    for index in range(len(mono)):
        base = index * channels
        mono[index] = int(sum(src[base:base + channels]) / channels)
    if sys.byteorder == "big":
        mono.byteswap()
    return mono.tobytes()


def _ffmpeg_pcm16(data: bytes, timeout: float) -> bytes:
    command = [
        "ffmpeg", "-v", "error", "-i", "pipe:0", "-ac", "1", "-ar", "16000",
        "-acodec", "pcm_s16le", "-f", "s16le", "pipe:1",
    ]
    try:
        proc = subprocess.run(command, input=data, capture_output=True,
                              timeout=max(10.0, min(timeout, 120.0)), check=False)
    except FileNotFoundError as exc:
        raise ASRError("豆包 ASR 转换音频需要 ffmpeg（Arch: pacman -S ffmpeg）") from exc
    except Exception as exc:
        raise ASRError(f"豆包 ASR 音频转换失败: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()[:300]
        raise ASRError(f"豆包 ASR 音频转换失败: {detail or 'ffmpeg error'}")
    return proc.stdout


def prepare_pcm16(data: bytes, filename: str = "", timeout: float = 120.0) -> bytes:
    """Return mono signed-16-bit little-endian PCM at exactly 16 kHz."""
    if not data:
        raise ASRError("豆包 ASR 收到空音频")
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            channels = wav.getnchannels()
            width = wav.getsampwidth()
            rate = wav.getframerate()
            pcm = wav.readframes(wav.getnframes())
        if channels < 1 or width != 2:
            raise ValueError("not 16-bit PCM WAV")
        pcm = _mono_pcm16(pcm, channels)
        pcm = _resample_pcm16(pcm, rate, 16000)
    except Exception:
        # MP3/Ogg and non-PCM WAV are accepted by the generic transcriber too;
        # normalize those through ffmpeg before using the PCM-only request.
        pcm = _ffmpeg_pcm16(data, timeout)
    if not pcm:
        raise ASRError("豆包 ASR 音频转换结果为空")
    return pcm


def _language_code(language: str) -> str:
    value = str(language or "").strip()
    if not value or value.lower() == "auto":
        return ""
    return {
        "zh": "zh-CN", "zh-cn": "zh-CN", "en": "en-US", "en-us": "en-US",
        "ja": "ja-JP", "ja-jp": "ja-JP", "ko": "ko-KR", "ko-kr": "ko-KR",
        "yue": "yue-CN", "yue-cn": "yue-CN", "es": "es-MX", "pt": "pt-BR",
        "de": "de-DE", "fr": "fr-FR", "it": "it-IT", "ru": "ru-RU",
    }.get(value.lower(), value)


class DoubaoASR:
    def __init__(self, config: Dict[str, Any]):
        self.ws_url = str(config.get("ws_url") or DEFAULT_WS_URL).strip()
        self.api_key = str(config.get("api_key") or "").strip()
        self.resource_id = str(config.get("resource_id") or DEFAULT_RESOURCE_ID).strip()
        self.model = str(config.get("model") or "bigmodel").strip()
        self.timeout = float(config.get("timeout") or 120.0)
        self.segment_ms = max(100, min(200, int(config.get("segment_ms") or 200)))
        self.realtime = bool(config.get("realtime", False))
        self.enable_itn = bool(config.get("enable_itn", True))
        self.enable_punc = bool(config.get("enable_punc", True))
        self.enable_ddc = bool(config.get("enable_ddc", False))

    @property
    def configured(self) -> bool:
        return bool(self.ws_url and self.api_key and self.resource_id and self.model)

    def _connect(self, headers: Dict[str, str]):
        try:
            from websockets.sync.client import connect
        except ImportError as exc:
            raise ASRError("豆包 ASR 需要 websockets，请运行: uv pip install websockets") from exc
        return connect(
            self.ws_url, additional_headers=headers,
            open_timeout=min(self.timeout, 30.0), close_timeout=5.0,
            max_size=10 * 1024 * 1024,
        )

    def _request_payload(self, language: str, prompt: str) -> Dict[str, Any]:
        audio: Dict[str, Any] = {
            "format": "pcm", "codec": "raw", "rate": 16000,
            "bits": 16, "channel": 1,
        }
        code = _language_code(language)
        if code:
            audio["language"] = code
        request: Dict[str, Any] = {
            "model_name": self.model,
            "enable_itn": self.enable_itn,
            "enable_punc": self.enable_punc,
            "enable_ddc": self.enable_ddc,
            "show_utterances": True,
            "result_type": "full",
        }
        if not code:
            request["enable_auto_lang"] = True
        if prompt:
            request["corpus"] = {
                "context": json.dumps({
                    "context_type": "dialog_ctx",
                    "context_data": [{"text": prompt}],
                }, ensure_ascii=False),
            }
        return {"user": {"uid": "chiyuki-agent"}, "audio": audio, "request": request}

    @staticmethod
    def _raise_server_error(response: Dict[str, Any]) -> None:
        code = int(response.get("code") or 0)
        if not code:
            return
        payload = response.get("payload")
        if isinstance(payload, dict):
            detail = payload.get("message") or payload.get("msg") or payload
        else:
            detail = payload or "unknown error"
        raise ASRError(f"豆包 ASR 请求失败: {code} {detail}")

    def transcribe_bytes(self, data: bytes, filename: str,
                         language: str = "", prompt: str = "") -> str:
        if not self.configured:
            raise ASRError("豆包 ASR 未配置 ws_url/api_key/resource_id")
        pcm = prepare_pcm16(data, filename, self.timeout)
        request_id = str(uuid.uuid4())
        headers = {
            "X-Api-Key": self.api_key,
            "X-Api-Resource-Id": self.resource_id,
            "X-Api-Request-Id": request_id,
            "X-Api-Connect-Id": request_id,
            "X-Api-Sequence": "-1",
        }
        chunk_size = 16000 * 2 * self.segment_ms // 1000
        latest_text = ""
        try:
            with self._connect(headers) as ws:
                ws.send(build_full_request(self._request_payload(language, prompt), 1))
                ack = parse_response(ws.recv(timeout=self.timeout))
                self._raise_server_error(ack)
                latest_text = response_text(ack.get("payload")) or latest_text
                chunks = [pcm[offset:offset + chunk_size]
                          for offset in range(0, len(pcm), chunk_size)]
                for index, chunk in enumerate(chunks):
                    sequence = index + 2
                    ws.send(build_audio_request(
                        chunk, sequence, is_last=index == len(chunks) - 1))
                    if self.realtime and index < len(chunks) - 1:
                        time.sleep(self.segment_ms / 1000.0)
                while True:
                    response = parse_response(ws.recv(timeout=self.timeout))
                    self._raise_server_error(response)
                    latest_text = response_text(response.get("payload")) or latest_text
                    if response.get("is_last"):
                        break
        except ASRError:
            raise
        except Exception as exc:
            raise ASRError(f"豆包 ASR WebSocket 请求失败: {exc}") from exc
        return latest_text.strip()

    def close(self) -> None:
        pass
