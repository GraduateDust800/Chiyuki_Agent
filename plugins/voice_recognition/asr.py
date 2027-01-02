"""语音识别后端：OpenAI 兼容 Whisper API / 本地 faster-whisper。

统一入口 :class:`Transcriber` 负责读取音频来源（http / file / data URI /
本地路径）、把 QQ 的 SILK v3 语音本地解码成 WAV、调用后端、按内容哈希缓存结果。

QQ 的 ``record`` 语音有两种常见形态：

* **SILK v3**（腾讯版带 ``\\x02#!SILK_V3`` 魔数），用 ``pilk`` 解码；
* **AMR-NB**（``#!AMR\\n``，LLOneBot / NapCat 转码后常见），用系统
  ``libopencore-amrnb`` 解码（ctypes 调用，无需 ffmpeg）。

``/audio/transcriptions`` 无法直接识别这两种容器（直接送会返回 400/500），
且浏览器也放不了，所以统一先本地解码成 WAV。缺失解码依赖时语音会退回
``[语音]``。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("voice_recognition")

import base64
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

import requests

from src.logger import get_logger

log = get_logger("voice_recognition")


class ASRError(RuntimeError):
    pass


# --------------------------------------------------------------------- source


def _guess_ext(name: str, content_type: str = "") -> str:
    suffix = Path(str(name or "").split("?")[0]).suffix.lower()
    if suffix and len(suffix) <= 6:
        return suffix
    ctype = (content_type or "").split(";")[0].strip().lower()
    mapping = {
        "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/wav": ".wav",
        "audio/x-wav": ".wav", "audio/ogg": ".ogg", "audio/opus": ".opus",
        "audio/m4a": ".m4a", "audio/x-m4a": ".m4a", "audio/aac": ".aac",
        "audio/flac": ".flac", "audio/webm": ".webm", "audio/amr": ".amr",
        "video/mp4": ".mp4",
    }
    return mapping.get(ctype, ".mp3")


# ------------------------------------------------------------- silk decoding
# QQ 的 record 语音是 SILK v3（腾讯在标准 SILK 前加了 0x02 魔数），
# OpenAI 兼容的 /audio/transcriptions 接口不认这种容器，必须先本地解码成
# WAV 再送识别。这里用 pilk（pip 包，内置 SILK 编解码）完成解码。

_SILK_MAGICS = (b"\x02#!SILK_V3", b"#!SILK_V3", b"#!SILK")
_AMR_MAGICS = (b"#!AMR",)


def sniff_audio_container(data: bytes) -> str:
    """粗判音频容器类型：``'silk'`` / ``'amr'`` / ``'amr-wb'`` / ``''``（未知或已是通用格式）。"""
    head = bytes(data[:16])
    if head.startswith(_SILK_MAGICS):
        return "silk"
    if head.startswith(b"#!AMR-WB"):
        return "amr-wb"
    if head.startswith(_AMR_MAGICS):
        return "amr"
    return ""


def _pcm_to_wav(pcm: bytes, rate: int, channels: int = 1, width: int = 2) -> bytes:
    """把裸 PCM 包一层 WAV 头。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as fh:
        fh.setnchannels(channels)
        fh.setsampwidth(width)
        fh.setframerate(rate)
        fh.writeframes(pcm)
    return buf.getvalue()


def decode_silk_to_wav(data: bytes, sample_rate: int = 24000) -> bytes:
    """把 SILK v3 字节解码成 WAV 字节。

    QQ/腾讯（``\\x02#!SILK_V3``）与标准（``#!SILK_V3``）两种魔数都能处理。
    """
    try:
        import pilk
    except ImportError as exc:  # pragma: no cover - 依赖缺失时给出明确指引
        raise ASRError(
            _i18n_t("voice_recognition_2d1cf502b1", "QQ 语音是 SILK 编码，需要 pilk 解码；请运行: uv pip install pilk")
        ) from exc

    silk_path = pcm_path = None
    try:
        fd, silk_path = tempfile.mkstemp(suffix=".silk")
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        fd, pcm_path = tempfile.mkstemp(suffix=".pcm")
        os.close(fd)
        pilk.decode(silk_path, pcm_path, pcm_rate=sample_rate)
        with open(pcm_path, "rb") as fh:
            pcm = fh.read()
    except Exception as exc:
        raise ASRError(_i18n_t("voice_recognition_bec4383859", "SILK 解码失败: {0}", (exc))) from exc
    finally:
        for path in (silk_path, pcm_path):
            if path:
                try:
                    os.unlink(path)
                except OSError:
                    pass

    if not pcm:
        raise ASRError(_i18n_t("voice_recognition_4054607675", "SILK 解码结果为空"))
    return _pcm_to_wav(pcm, rate=sample_rate)


# -------------------------------------------------------------- amr decoding
# LLOneBot / NapCat 常把 QQ 语音转成 AMR-NB（``#!AMR\n``）。浏览器不支持 AMR，
# OpenAI 兼容的转写接口也大多不接受它，所以统一解码成 8kHz WAV。
# 这里用系统的 libopencore-amrnb（Arch 包 opencore-amr），无需 ffmpeg。

# 每个 AMR-NB 帧的总字节数（含 1 字节 TOC），按 TOC 里的 FT 字段索引。
_AMR_NB_FRAME_SIZES = {
    0: 13,   # 4.75 kbps
    1: 14,   # 5.15 kbps
    2: 16,   # 5.90 kbps
    3: 18,   # 6.70 kbps
    4: 20,   # 7.40 kbps
    5: 21,   # 7.95 kbps
    6: 27,   # 10.2 kbps
    7: 32,   # 12.2 kbps
    8: 6,    # SID（静音描述帧）
    15: 1,   # No data
}

_AMR_LIB_CANDIDATES = ("libopencore-amrnb.so.0", "libopencore-amrnb.so")
_amr_lib = None
_amr_lib_lock = threading.Lock()


def _load_amr_lib():
    """惰性加载 libopencore-amrnb 并声明用到的函数签名。"""
    global _amr_lib
    if _amr_lib is not None:
        return _amr_lib
    with _amr_lib_lock:
        if _amr_lib is not None:
            return _amr_lib
        import ctypes

        last_exc: Optional[Exception] = None
        lib = None
        for name in _AMR_LIB_CANDIDATES:
            try:
                lib = ctypes.CDLL(name)
                break
            except OSError as exc:
                last_exc = exc
        if lib is None:
            raise ASRError(
                _i18n_t("voice_recognition_e7d828fa48", "AMR 解码需要 libopencore-amrnb（Arch: pacman -S opencore-amr）")
            ) from last_exc
        lib.Decoder_Interface_init.restype = ctypes.c_void_p
        lib.Decoder_Interface_Decode.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_short),
            ctypes.POINTER(ctypes.c_short), ctypes.c_int,
        ]
        lib.Decoder_Interface_exit.argtypes = [ctypes.c_void_p]
        _amr_lib = lib
        return lib


def _resample_pcm16(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    """16bit 单声道 PCM 线性插值重采样。"""
    import array
    import sys

    if not pcm or src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate:
        return pcm
    src = array.array("h")
    src.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":  # WAV 是小端
        src.byteswap()
    n_src = len(src)
    if n_src < 2:
        return pcm
    n_dst = max(1, int(round(n_src * dst_rate / src_rate)))
    out = array.array("h", bytes(2 * n_dst))
    ratio = src_rate / dst_rate
    last = n_src - 1
    for i in range(n_dst):
        pos = i * ratio
        j = int(pos)
        if j >= last:
            out[i] = src[last]
        else:
            frac = pos - j
            out[i] = int(src[j] + (src[j + 1] - src[j]) * frac)
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


def ensure_min_wav_rate(data: bytes, min_rate: int = 16000) -> bytes:
    """把采样率低于 ``min_rate`` 的 16bit WAV 重采样上来，其它情况原样返回。

    有些转写模型（如 SiliconFlow 的 ``XingChenGSR-V1.0``）只吃 16k 以上的
    WAV，遇到 8kHz（AMR-NB 解码结果）直接返回 HTTP 500 且错误体为空，很难排查。
    """
    if not min_rate:
        return data
    try:
        with wave.open(io.BytesIO(data), "rb") as fh:
            rate = fh.getframerate()
            channels = fh.getnchannels()
            width = fh.getsampwidth()
            pcm = fh.readframes(fh.getnframes())
    except Exception:
        return data
    if rate >= min_rate or width != 2 or not pcm:
        return data
    if channels > 1:  # 多声道先混成单声道
        import array
        import sys

        src = array.array("h")
        src.frombytes(pcm[: len(pcm) // 2 * 2])
        if sys.byteorder == "big":
            src.byteswap()
        mono = array.array("h", bytes(2 * (len(src) // channels)))
        for i in range(len(mono)):
            total = 0
            base = i * channels
            for c in range(channels):
                total += src[base + c]
            mono[i] = int(total / channels)
        if sys.byteorder == "big":
            mono.byteswap()
        pcm = mono.tobytes()
    resampled = _resample_pcm16(pcm, rate, min_rate)
    log.debug(_i18n_t("voice_recognition_3a79c1d82a", "WAV 采样率 %d -> %d 重采样 (%d -> %d 字节)"),
              rate, min_rate, len(pcm), len(resampled))
    return _pcm_to_wav(resampled, rate=min_rate)


def decode_amr_to_wav(data: bytes, sample_rate: int = 16000) -> bytes:
    """把 AMR-NB 字节解码成单声道 WAV 字节。

    AMR-NB 原始就是 8kHz；默认重采样到 16kHz，避免只接受 ≥16k 的
    转写模型直接 500。
    """
    import ctypes

    raw = bytes(data or b"")
    if raw.startswith(b"#!AMR-WB"):
        raise ASRError(_i18n_t("voice_recognition_f2fc71aa77", "暂不支持 AMR-WB（宽带）语音"))
    if not raw.startswith(b"#!AMR"):
        raise ASRError(_i18n_t("voice_recognition_3d1d76e97d", "不是 AMR-NB 音频"))

    lib = _load_amr_lib()
    state = lib.Decoder_Interface_init()
    if not state:
        raise ASRError(_i18n_t("voice_recognition_f7b0fca9fa", "AMR 解码器初始化失败"))
    pcm = bytearray()
    try:
        offset = 6  # 跳过 "#!AMR\n"
        total = len(raw)
        while offset < total:
            toc = raw[offset]
            mode = (toc >> 3) & 0x0F
            size = _AMR_NB_FRAME_SIZES.get(mode)
            if size is None or offset + size > total:
                break
            frame = raw[offset:offset + size]
            offset += size
            if mode == 15:  # no-data 帧：补 20ms 静音
                pcm += b"\x00" * 320
                continue
            buf = (ctypes.c_short * ((size + 1) // 2))()
            ctypes.memmove(buf, frame, size)
            out = (ctypes.c_short * 160)()
            lib.Decoder_Interface_Decode(state, buf, out, 0)
            pcm += ctypes.string_at(out, 320)
    except Exception as exc:
        raise ASRError(_i18n_t("voice_recognition_26667bf764", "AMR 解码失败: {0}", (exc))) from exc
    finally:
        try:
            lib.Decoder_Interface_exit(state)
        except Exception:
            pass

    if not pcm:
        raise ASRError(_i18n_t("voice_recognition_6bfea977fe", "AMR 解码结果为空"))
    target = int(sample_rate or 8000)
    if target != 8000:
        pcm = _resample_pcm16(bytes(pcm), 8000, target)
    return _pcm_to_wav(bytes(pcm), rate=target)


def normalize_audio(data: bytes, filename: str, decode_silk: bool = True,
                    silk_sample_rate: int = 24000,
                    decode_amr: bool = True, amr_sample_rate: int = 16000,
                    min_sample_rate: int = 16000) -> Tuple[bytes, str]:
    """按需把 QQ 语音（SILK / AMR）转成通用 WAV，其它格式原样返回。

    ``min_sample_rate`` 会把采样率偏低的 WAV（AMR 解码、网页上传等）
    重采样上来，兼容只接受 ≥16k 的转写模型；设 0 关闭。
    """
    container = sniff_audio_container(data)
    if container == "silk" and decode_silk:
        wav = decode_silk_to_wav(data, sample_rate=silk_sample_rate)
        stem = Path(str(filename or "voice")).stem or "voice"
        log.debug(_i18n_t("voice_recognition_9a220d0a6f", "SILK 解码完成: %s -> %s.wav (%d 字节)"), filename, stem, len(wav))
        return ensure_min_wav_rate(wav, min_sample_rate), f"{stem}.wav"
    if container == "amr" and decode_amr:
        wav = decode_amr_to_wav(data, sample_rate=amr_sample_rate)
        stem = Path(str(filename or "voice")).stem or "voice"
        log.debug(_i18n_t("voice_recognition_6598ae9a4b", "AMR 解码完成: %s -> %s.wav (%d 字节)"), filename, stem, len(wav))
        return ensure_min_wav_rate(wav, min_sample_rate), f"{stem}.wav"
    if container == "amr-wb":
        log.debug(_i18n_t("voice_recognition_58414e030e", "暂不支持 AMR-WB，保持原样: %s"), filename)
    return ensure_min_wav_rate(data, min_sample_rate), filename


# ------------------------------------------------------- original audio source
# 腾讯多媒体下载链接（``multimedia.nt.qq.com.cn/download?...``）默认带
# ``format=amr``，服务端会先把原始 SILK 转码成 8kHz / 5.15kbps 的 AMR-NB。
# 那种音频只有 300~3400Hz 带宽，后台播放和识别都很糊。
# 把 ``format=amr`` 去掉就能拿回原始 SILK（通常 24kHz），音质好得多，
# 所以这里优先请求原始音频，失败或不是音频时再退回带 format 的链接。

_prefer_original_audio = True


def set_prefer_original_audio(enabled: bool) -> None:
    """开关“优先取原始 SILK”行为（配置项 ``asr.prefer_original``）。"""
    global _prefer_original_audio
    _prefer_original_audio = bool(enabled)


def prefer_original_audio() -> bool:
    return _prefer_original_audio


_AMR_FORMAT_RE = re.compile(r"([?&])format=amr(?:&|$)", re.IGNORECASE)


def drop_amr_format(url: str) -> str:
    """去掉腾讯语音下载链接里的 ``format=amr``，拿回原始 SILK。

    只对 ``qq.com`` 域名生效，其它链接原样返回，避免破坏第三方 URL
    中恰好也带 ``format=amr`` 的情况。
    """
    value = str(url or "")
    if not value or not _AMR_FORMAT_RE.search(value):
        return value
    host = urlparse(value).netloc.lower()
    if "qq.com" not in host:
        return value
    # 匹配会连带吃掉后面的 &，替换时把分隔符补回来，末尾多余的 ?/& 再裁掉
    cleaned = _AMR_FORMAT_RE.sub(lambda m: m.group(1), value)
    return cleaned.rstrip("?&")


def _looks_like_audio_response(resp: Any) -> bool:
    """判断一次 HTTP 响应是不是真音频（防止把 JSON 错误体当成音频）。"""
    if resp is None or not getattr(resp, "ok", False):
        return False
    body = bytes(getattr(resp, "content", b"") or b"")
    if len(body) < 16:
        return False
    ctype = str(getattr(resp, "headers", {}).get("content-type", "")).lower()
    if "json" in ctype:
        return False
    head = body[:16]
    if head[:1] in (b"{", b"["):
        return False
    return True


def _extension_for_payload(data: bytes, fallback: str = "audio") -> str:
    container = sniff_audio_container(data)
    if container == "silk":
        return ".silk"
    if container in ("amr", "amr-wb"):
        return ".amr"
    if data[:4] == b"RIFF":
        return ".wav"
    return Path(str(fallback or "")).suffix or ".mp3"


def fetch_audio(url: str, timeout: float = 60) -> Tuple[bytes, str]:
    """下载语音，优先拿原始 SILK，失败再退回原链接。返回 ``(bytes, name)``。"""
    ref = str(url or "").strip()
    name = Path(urlparse(ref).path).name or "audio"
    stem = Path(name).stem or "audio"
    # 腾讯的下载地址路径固定是 /download，拿不到有意义的名字
    if stem.lower() in ("download", "audio", "voice"):
        stem = "voice"
    original = drop_amr_format(ref) if _prefer_original_audio else ref
    if original != ref:
        try:
            resp = requests.get(original, timeout=timeout)
            if _looks_like_audio_response(resp):
                body = resp.content
                log.debug(_i18n_t("voice_recognition_1329f6a71f", "取到原始语音 %s (%d 字节)，跳过 format=amr 转码"),
                          original[:120], len(body))
                return body, stem + _extension_for_payload(body, name)
            log.debug(_i18n_t("voice_recognition_c5ba06c966", "原始语音不可用 (HTTP %s)，回退 format=amr: %s"),
                      getattr(resp, "status_code", "?"), original[:120])
        except Exception as exc:  # 网络异常也退回原链接
            log.debug(_i18n_t("voice_recognition_fc9ecbcdc1", "请求原始语音失败: %s"), exc)
    resp = requests.get(ref, timeout=timeout)
    resp.raise_for_status()
    body = resp.content
    return body, stem + _extension_for_payload(body, name)


def read_source(source: str, tmp_dir: Optional[Path] = None) -> Tuple[bytes, str]:
    """把任意音频引用读成 ``(bytes, filename)``。"""
    ref = str(source or "").strip()
    if not ref:
        raise ASRError(_i18n_t("voice_recognition_4602e12d40", "音频来源为空"))
    if ref.startswith("data:"):
        header, _, payload = ref.partition(",")
        raw = base64.b64decode(payload, validate=False)
        ctype = header[5:].split(";")[0]
        return raw, "audio" + _guess_ext("", ctype)
    if ref.startswith(("http://", "https://")):
        return fetch_audio(ref)
    if ref.startswith("file://"):
        ref = urlparse(ref).path
    path = Path(ref).expanduser()
    if path.is_file():
        return path.read_bytes(), path.name
    raise ASRError(_i18n_t("voice_recognition_178c7ce37d", "无法读取音频: {0}", (source[:120])))


# ------------------------------------------------------------------- backends


class BaseASR:
    @property
    def configured(self) -> bool:
        return True

    def transcribe_bytes(self, data: bytes, filename: str,
                         language: str = "", prompt: str = "") -> str:
        raise NotImplementedError

    def close(self) -> None:
        pass


class NullASR(BaseASR):
    @property
    def configured(self) -> bool:
        return False

    def transcribe_bytes(self, data: bytes, filename: str,
                         language: str = "", prompt: str = "") -> str:
        return ""


class OpenAICompatibleASR(BaseASR):
    def __init__(self, config: Dict[str, Any]):
        self.base_url = str(config.get("base_url") or "").rstrip("/")
        self.api_key = str(config.get("api_key") or "")
        self.model = str(config.get("model") or "whisper-1")
        self.timeout = float(config.get("timeout", 120.0) or 120.0)
        self.response_format = str(config.get("response_format") or "json")
        self._session = requests.Session()

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model)

    def transcribe_bytes(self, data: bytes, filename: str,
                         language: str = "", prompt: str = "") -> str:
        if not self.configured:
            raise ASRError(_i18n_t("voice_recognition_b0b9d7be9e", "ASR 未配置 base_url/model"))
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        form: Dict[str, Any] = {"model": self.model}
        if language:
            form["language"] = language
        if prompt:
            form["prompt"] = prompt
        if self.response_format:
            form["response_format"] = self.response_format
        files = {"file": (filename or "audio.mp3", data)}
        try:
            resp = self._session.post(f"{self.base_url}/audio/transcriptions",
                                      headers=headers, data=form, files=files,
                                      timeout=self.timeout)
        except Exception as exc:
            raise ASRError(_i18n_t("voice_recognition_1a69a8b6a5", "ASR 请求失败: {0}", (exc))) from exc
        if resp.status_code >= 400:
            # 服务端的错误体（如 {"code":20012,"message":"Model does not exist"}）
            # 比裸的 "400 Bad Request" 有用得多，直接带进日志。
            detail = (resp.text or "").strip()[:500]
            raise ASRError(
                _i18n_t("voice_recognition_023d473f92", "ASR 请求失败: HTTP {0} {1}", (resp.status_code), (detail or resp.reason)))
        try:
            payload = resp.json()
        except Exception:
            return resp.text.strip()
        if isinstance(payload, dict):
            return str(payload.get("text") or payload.get("result") or "").strip()
        return str(payload).strip()

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:
            pass


class LocalWhisperASR(BaseASR):
    def __init__(self, config: Dict[str, Any]):
        self.model_name = str(config.get("model") or "small")
        self.device = str(config.get("device") or "cpu")
        self.compute_type = str(config.get("compute_type") or "int8")
        self.download_root = str(config.get("download_root") or "") or None
        self._model = None
        self._lock = threading.Lock()

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise ASRError(
                _i18n_t("voice_recognition_571f6748ab", "未安装 faster-whisper，请运行: uv pip install faster-whisper")
            ) from exc
        self._model = WhisperModel(self.model_name, device=self.device,
                                   compute_type=self.compute_type,
                                   download_root=self.download_root)

    def transcribe_bytes(self, data: bytes, filename: str,
                         language: str = "", prompt: str = "") -> str:
        with self._lock:
            self._ensure_loaded()
        import tempfile
        suffix = Path(filename or "audio.mp3").suffix or ".mp3"
        fd, path = tempfile.mkstemp(suffix=suffix)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            segments, _info = self._model.transcribe(
                path, language=language or None,
                initial_prompt=prompt or None, vad_filter=True)
            return "".join(seg.text for seg in segments).strip()
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def close(self) -> None:
        self._model = None


def create_asr(config: Dict[str, Any], fallback_base_url: str = "",
               fallback_api_key: str = "") -> BaseASR:
    provider = str(config.get("provider") or "openai").lower()
    if provider == "off":
        return NullASR()
    if provider == "local":
        return LocalWhisperASR(dict(config.get("local", {}) or {}))
    if provider == "doubao":
        from .doubao import DoubaoASR
        doubao_cfg = dict(config.get("doubao", {}) or {})
        fallback_base = str(fallback_base_url or "").lower()
        if (not doubao_cfg.get("api_key") and "ark" in fallback_base
                and "/api/plan/" in fallback_base):
            doubao_cfg["api_key"] = fallback_api_key
        return DoubaoASR(doubao_cfg)
    openai_cfg = dict(config.get("openai", {}) or {})
    if not openai_cfg.get("base_url"):
        openai_cfg["base_url"] = fallback_base_url
    if not openai_cfg.get("api_key"):
        openai_cfg["api_key"] = fallback_api_key
    return OpenAICompatibleASR(openai_cfg)


# ------------------------------------------------------------------ transcriber


class Transcriber:
    """带缓存的转写入口。线程安全。"""

    def __init__(self, asr: BaseASR, cache_path: Path, cache_cfg: Dict[str, Any],
                 tmp_dir: Optional[Path] = None, debug: bool = False,
                 decode_silk: bool = True, silk_sample_rate: int = 24000,
                 decode_amr: bool = True, amr_sample_rate: int = 16000,
                 min_sample_rate: int = 16000,
                 llm_fix_cfg: Optional[Dict[str, Any]] = None,
                 app_config: Any = None):
        from . import llm_fix

        self.asr = asr
        self.cache_path = Path(cache_path)
        self.tmp_dir = Path(tmp_dir) if tmp_dir else None
        self.debug = debug
        self.llm_fix_cfg = dict(llm_fix_cfg or {})
        self.app_config = app_config
        self._llm_fix = llm_fix
        self.decode_silk = bool(decode_silk)
        self.silk_sample_rate = int(silk_sample_rate or 24000)
        self.decode_amr = bool(decode_amr)
        self.amr_sample_rate = int(amr_sample_rate or 16000)
        self.min_sample_rate = int(min_sample_rate or 0)
        self.cache_enabled = bool((cache_cfg or {}).get("enabled", True))
        self.max_items = int((cache_cfg or {}).get("max_items", 500) or 500)
        self._lock = threading.RLock()
        self._cache: Dict[str, str] = {}
        self._load_cache()

    def _load_cache(self) -> None:
        try:
            if self.cache_path.is_file():
                data = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._cache = {str(k): str(v) for k, v in data.items()}
        except Exception:
            self._cache = {}

    def _save_cache(self) -> None:
        if not self.cache_enabled:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            items = list(self._cache.items())
            if self.max_items and len(items) > self.max_items:
                items = items[-self.max_items:]
                self._cache = dict(items)
            self.cache_path.write_text(
                json.dumps(self._cache, ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception:
            pass

    @property
    def configured(self) -> bool:
        return getattr(self.asr, "configured", True)

    def transcribe(self, source: str, language: str = "", prompt: str = "") -> str:
        log.debug(_i18n_t("voice_recognition_5f8ef3e3e2", "读取音频来源: %s"), str(source)[:200])
        data, filename = read_source(source, self.tmp_dir)
        digest = hashlib.sha1(data).hexdigest()
        # LLM 校对开关/模型/提示词变化时使用不同缓存键，避免关掉开关后仍返回旧的校对结果。
        fix_on = self._llm_fix.is_enabled(self.llm_fix_cfg, self.app_config)
        cache_key = (f"{digest}:llmfix:{self._llm_fix.cache_fingerprint(self.llm_fix_cfg, self.app_config)}"
                     if fix_on else digest)
        log.debug(_i18n_t("voice_recognition_40f5751566", "音频 %s 大小=%d 字节"), digest[:12], len(data))
        if self.cache_enabled:
            with self._lock:
                cached = self._cache.get(cache_key)
            if cached is not None:
                log.debug(_i18n_t("voice_recognition_edb28aed18", "命中转写缓存 %s: %s"), digest[:12], cached)
                return cached
        # QQ 语音是 SILK / AMR，接口不认；在缓存未命中的情况下先本地解码成 WAV。
        data, filename = normalize_audio(
            data, filename, decode_silk=self.decode_silk,
            silk_sample_rate=self.silk_sample_rate,
            decode_amr=self.decode_amr,
            amr_sample_rate=self.amr_sample_rate,
            min_sample_rate=self.min_sample_rate)
        log.debug(_i18n_t("voice_recognition_5405f9d1fe", "调用 ASR 后端 (provider=%s, file=%s)"),
                  type(self.asr).__name__, filename)
        text = self.asr.transcribe_bytes(data, filename, language=language, prompt=prompt)
        text = (text or "").strip()
        log.debug(_i18n_t("voice_recognition_2e21ec52dc", "ASR 返回: %r"), text)
        if text and fix_on:
            text = self._llm_fix.fix_text(text, self.llm_fix_cfg,
                                          self.app_config, language=language)
        if self.cache_enabled and text:
            with self._lock:
                self._cache[cache_key] = text
                self._save_cache()
        return text

    def close(self) -> None:
        try:
            self.asr.close()
        except Exception:
            pass
