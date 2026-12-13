"""Speech providers for the ``tts`` plugin.

Supported backends, tried in the configured order:

* ``deepseek``          — DeepSeek's native ``/v1/tools/tts`` endpoint
* ``stepfun``           — StepFun ``/audio/speech`` (``stepaudio-3-tts``); emotion
  is carried by the free-form ``instruction`` field, and a cloned voice is just
  another ``voice`` id created by :mod:`plugins.tts.voices`
* ``gpt_sovits``        — a GPT-SoVITS ``api_v2.py`` server (``POST /tts``)
* ``openai``            — OpenAI ``/v1/audio/speech``
* ``openai_compatible`` — any server implementing ``/v1/audio/speech``
* ``local``             — a local OpenAI-compatible server, or a CLI command

A provider whose required settings are empty is skipped.  Failures are logged
and the next provider is tried, so a dead local server never blocks the cloud
one (and vice versa).

An empty ``providers.stepfun.api_key`` is filled from the environment
(``STEPFUN_API_KEY`` / ``STEP_API_KEY``) and then from the WebUI's StepFun model
preset in ``data/models/models.json``, so a working install does not have to
paste the same key twice — the same rule the ``galgame`` plugin uses.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("tts")

import io
import json
import os
import shlex
import subprocess
import tempfile
import time
import wave
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

import requests

from src.logger import get_logger

log = get_logger("tts")


class TTSError(RuntimeError):
    """No provider could produce audio."""


class TTSAbort(TTSError):
    """The caller asked to stop (user pressed stop / a newer turn took over).

    Deliberately *not* treated as a provider failure: falling through to the
    next provider would happily synthesize the audio the caller just cancelled,
    so :func:`synthesize` re-raises it.
    """


# --------------------------------------------------------------------- helpers

def _clean_base(url: str) -> str:
    return str(url or "").strip().rstrip("/")


def _join(base: str, path: str) -> str:
    base = _clean_base(base)
    path = str(path or "").strip()
    if not path:
        return base
    if not path.startswith("/"):
        path = "/" + path
    return base + path


def _app_model(app_config: Any, name: str) -> Any:
    return getattr(app_config, name, None) if app_config is not None else None


# --------------------------------------------------------------- stepfun creds
STEPFUN_DEFAULT_BASE = "https://api.stepfun.com/v1"
STEPFUN_DEFAULT_MODEL = "stepaudio-3-tts"
STEPFUN_DEFAULT_VOICE = "ruanmengnvsheng"
STEPFUN_DEFAULT_CLONE_MODEL = "step-tts-2"


def _model_presets() -> Dict[str, Any]:
    """The WebUI's model-preset store (``data/models/models.json``)."""
    path = Path(__file__).resolve().parents[2] / "data" / "models" / "models.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _stepfun_preset(app_config: Any = None) -> Dict[str, str]:
    """Find a StepFun key in the running config, then in the model presets.

    A ``step-5`` preset pointing at ``api.stepfun.com`` is the normal shape of a
    working install, and its key is the same one ``/audio/speech`` wants; the
    already-loaded main / summary model wins when it points there as well.
    """
    for name in ("main_model", "summary_model"):
        model = _app_model(app_config, name)
        if model is None:
            continue
        base = str(getattr(model, "base_url", "") or "")
        key = str(getattr(model, "api_key", "") or "").strip()
        if key and "stepfun" in base.lower():
            return {"api_key": key, "base_url": base}
    data = _model_presets()
    models = data.get("models") if isinstance(data.get("models"), list) else []
    active = str(data.get("active") or "")
    ordered = sorted(models, key=lambda item: 0 if str(item.get("id") or "") == active else 1)
    for item in ordered:
        if not isinstance(item, dict):
            continue
        base = str(item.get("base_url") or "")
        key = str(item.get("api_key") or "").strip()
        if key and "stepfun" in base.lower():
            return {"api_key": key, "base_url": base}
    return {}


def stepfun_credentials(cfg: Dict[str, Any], app_config: Any = None) -> Dict[str, Any]:
    """Resolve everything a StepFun request needs.

    Order: the provider block → environment → the StepFun model preset →
    defaults.  A partial override (just a key, just a base URL) keeps the other
    values on their own defaults.
    """
    cfg = cfg if isinstance(cfg, dict) else {}
    api_key = str(cfg.get("api_key") or "").strip()
    base_url = _clean_base(cfg.get("base_url"))
    if not api_key:
        api_key = (os.getenv("STEPFUN_API_KEY", "").strip()
                   or os.getenv("STEP_API_KEY", "").strip())
    if not api_key or not base_url:
        preset = _stepfun_preset(app_config)
        api_key = api_key or str(preset.get("api_key") or "").strip()
        base_url = base_url or _clean_base(preset.get("base_url"))
    return {
        "api_key": api_key,
        "base_url": base_url or STEPFUN_DEFAULT_BASE,
        "model": str(cfg.get("model") or "").strip() or STEPFUN_DEFAULT_MODEL,
        "clone_model": (str(cfg.get("clone_model") or "").strip()
                        or STEPFUN_DEFAULT_CLONE_MODEL),
        "timeout": float(cfg.get("timeout") or 60),
    }


def _resolve_key(provider: str, cfg: Dict[str, Any], app_config: Any) -> str:
    if provider == "stepfun":
        return str(stepfun_credentials(cfg, app_config)["api_key"] or "")
    key = str(cfg.get("api_key") or "").strip()
    if key:
        return key
    # DeepSeek TTS shares the account key with the chat models, so reuse the
    # main model key when it points at DeepSeek.
    if provider == "deepseek":
        for name in ("main_model", "summary_model"):
            model = _app_model(app_config, name)
            base = str(getattr(model, "base_url", "") or "")
            if "deepseek" in base and getattr(model, "api_key", ""):
                return str(model.api_key)
    return ""


def _usable(provider: str, cfg: Dict[str, Any], app_config: Any) -> bool:
    if provider == "local" and str(cfg.get("command") or "").strip():
        return True
    if provider == "stepfun":
        creds = stepfun_credentials(cfg, app_config)
        return bool(creds["api_key"] and creds["base_url"])
    if provider == "openai_compatible":
        return bool(_clean_base(cfg.get("base_url")) and _resolve_key(provider, cfg, app_config))
    if provider == "openai":
        return bool(_clean_base(cfg.get("base_url")) and _resolve_key(provider, cfg, app_config))
    if provider == "local":
        return bool(_clean_base(cfg.get("base_url")))
    if provider == "gpt_sovits":
        # ``ref_audio_path`` is mandatory on every ``/tts`` request.  The
        # weights are switched once through the panel, not per call.
        return bool(_clean_base(cfg.get("base_url"))
                    and str(cfg.get("ref_audio_path") or "").strip())
    if provider == "deepseek":
        return bool(_clean_base(cfg.get("base_url")) and _resolve_key(provider, cfg, app_config))
    return bool(_clean_base(cfg.get("base_url")))


def _iter_response(resp: Any, chunk_size: int = 65536):
    """Yield the body piece by piece.

    DeepSeek (and OpenAI) start returning audio long before the whole clip is
    rendered, so the response is consumed incrementally instead of blocking in
    ``resp.content``: the first bytes can arrive in a few hundred ms, and a
    cancelled request stops reading right away.
    """
    reader = getattr(resp, "iter_content", None)
    if callable(reader):
        for chunk in reader(chunk_size):
            if chunk:
                yield chunk
        return
    data = getattr(resp, "content", b"") or b""
    if data:
        yield data


def _expected_length(resp: Any) -> int:
    try:
        return int((getattr(resp, "headers", None) or {}).get("Content-Length") or 0)
    except (TypeError, ValueError):
        return 0


def _post_audio(url: str, headers: Dict[str, str], payload: Dict[str, Any],
                timeout: float, *, should_stop: Optional[Any] = None) -> bytes:
    """POST and drain the streamed audio body into memory.

    ``should_stop`` is polled between chunks so a cancel cuts the transfer
    instead of waiting for audio nobody will hear.
    """
    started = time.monotonic()
    resp = requests.post(url, headers=headers, json=payload, timeout=timeout,
                         stream=True)
    buffer = bytearray()
    first_at = 0.0
    expected = 0
    content_type = ""
    try:
        status = int(getattr(resp, "status_code", 200) or 200)
        if status >= 400:
            detail = str(getattr(resp, "text", "") or "")[:400].replace("\n", " ")
            raise TTSError(f"HTTP {status}: {detail}")
        content_type = (getattr(resp, "headers", None) or {}).get("Content-Type") or ""
        content_type = str(content_type).lower()
        expected = _expected_length(resp)
        for chunk in _iter_response(resp):
            if should_stop is not None and should_stop():
                raise TTSAbort("aborted mid-stream")
            if not buffer:
                first_at = time.monotonic()
                log.debug(_i18n_t("tts_8b6804b552",
                                  "TTS 首个音频分片 %.0f ms"),
                          (first_at - started) * 1000)
            buffer += chunk
    finally:
        closer = getattr(resp, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass
    raw = bytes(buffer)
    if not raw:
        raise TTSError("empty audio response")
    if "json" in content_type or raw[:1] == b"{":
        # Some gateways answer 200 with an error object.
        try:
            data = json.loads(raw.decode("utf-8", "ignore"))
        except Exception:
            data = {}
        message = ""
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                message = str(error.get("message") or "")
            message = message or str(data.get("message") or data.get("msg") or "")
        raise TTSError(message or "provider returned JSON instead of audio")
    # The docs are explicit: a body that stops early means the synthesis
    # failed, so keep the first half of the sentence out of the user's ears.
    if expected and len(raw) < expected:
        raise TTSError(f"truncated audio response ({len(raw)} of {expected} bytes)")
    return raw


def _repair_wav_header(raw: bytes) -> bytes:
    """Fix the streaming placeholder sizes DeepSeek sends.

    The streamed WAV carries ``0xFFFFFFFF`` in the RIFF and ``data`` size
    fields. ``wave`` then reports 2^31-1 frames (and a bogus duration), while
    ffmpeg guesses. Rewriting the real sizes makes every consumer agree.
    """
    if len(raw) < 44 or raw[:4] != b"RIFF":
        return raw
    data = bytearray(raw)
    if data[4:8] == b"\xff\xff\xff\xff":
        data[4:8] = (len(raw) - 8).to_bytes(4, "little")
    index = raw.find(b"data", 12)
    if index >= 0 and raw[index + 4:index + 8] == b"\xff\xff\xff\xff":
        data[index + 4:index + 8] = (len(raw) - index - 8).to_bytes(4, "little")
    return bytes(data)


def _save_audio(raw: bytes, stem: Path, *, pcm_rate: int = 24000) -> Path:
    """Write the provider payload with the right extension."""
    stem = Path(stem)
    stem.parent.mkdir(parents=True, exist_ok=True)
    head = raw[:4]
    if head == b"RIFF":
        raw = _repair_wav_header(raw)
        path = stem.with_suffix(".wav")
    elif head[:3] == b"ID3" or (len(raw) > 1 and raw[0] == 0xFF and raw[1] & 0xE0 == 0xE0):
        path = stem.with_suffix(".mp3")
    elif head == b"OggS":
        path = stem.with_suffix(".ogg")
    elif head == b"fLaC":
        path = stem.with_suffix(".flac")
    elif head[:4] == b"#!AM" or head[:4] == b"#!SI":
        path = stem.with_suffix(".amr")
    else:
        # Raw little-endian 16-bit mono PCM: wrap it into a WAV container.
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(int(pcm_rate or 24000))
            wav.writeframes(raw)
        path = stem.with_suffix(".wav")
        raw = buffer.getvalue()
    path.write_bytes(raw)
    return path


# ------------------------------------------------------------------- providers

def _call_deepseek(cfg: Dict[str, Any], text: str, out_stem: Path,
                   app_config: Any, should_stop: Optional[Any] = None) -> Path:
    if str(cfg.get("transport") or "http").strip().lower() == "websocket":
        return _call_deepseek_ws(cfg, text, out_stem, app_config, should_stop)
    base = _clean_base(cfg.get("base_url") or "https://api.deepseek.com")
    url = _join(base, cfg.get("endpoint") or "/v1/tools/tts")
    headers = {
        "Authorization": f"Bearer {_resolve_key('deepseek', cfg, app_config)}",
        "Content-Type": "application/json",
    }
    fmt = str(cfg.get("format") or "wav").strip().lower()
    payload = {
        "text": text,
        # We already stripped the markup ourselves.
        "filter_markdown": False,
        "format": fmt,
    }
    if cfg.get("voice_id"):
        payload["voice_id"] = str(cfg["voice_id"])
    raw = _post_audio(url, headers, payload, float(cfg.get("timeout") or 120),
                      should_stop=should_stop)
    return _save_audio(raw, out_stem, pcm_rate=24000)


def _ws_url(base: str, path: str) -> str:
    """Turn the HTTP base URL into its WebSocket twin."""
    base = _clean_base(base)
    for prefix, scheme in (("https://", "wss://"), ("http://", "ws://")):
        if base.startswith(prefix):
            return _join(scheme + base[len(prefix):], path)
    if base.startswith(("ws://", "wss://")):
        return _join(base, path)
    return "wss://api.deepseek.com" + _join("", path)


def _text_pieces(text: str, size: int = 120):
    """Cut the script into WebSocket ``text`` events.

    The socket protocol takes text in as many pieces as we like, so the script
    is pushed in sentence-sized bites: the server starts rendering the first
    sentence while the rest is still being written, and a cancel between two
    pieces costs almost nothing.
    """
    text = str(text or "")
    size = max(20, int(size or 120))
    if len(text) <= size:
        if text:
            yield text
        return
    units = []
    buffer = ""
    for char in text:
        buffer += char
        if char in "。！？!?；;，,\n":
            units.append(buffer)
            buffer = ""
    if buffer:
        units.append(buffer)
    piece = ""
    for unit in units:
        if piece and len(piece) + len(unit) > size:
            yield piece
            piece = ""
        piece += unit
        while len(piece) > size:
            yield piece[:size]
            piece = piece[size:]
    if piece:
        yield piece


def _ws_open(url: str, headers: Dict[str, str], timeout: float):
    """Open the socket through ``websockets``'s blocking client.

    Kept in its own function so the transport can be patched in tests without
    the package being installed.
    """
    try:
        from websockets.sync.client import connect
    except Exception as exc:  # pragma: no cover - optional dependency
        raise TTSError(_i18n_t("tts_f57d011858",
                               "未安装 websockets，无法使用 WebSocket 流式合成")) from exc
    return connect(url, additional_headers=headers,
                   open_timeout=min(float(timeout or 30), 30.0),
                   close_timeout=5.0, max_size=None)


def _call_deepseek_ws(cfg: Dict[str, Any], text: str, out_stem: Path,
                      app_config: Any, should_stop: Optional[Any] = None) -> Path:
    """Synthesize over ``wss://…/v1/tools/tts``.

    Binary frames are raw 24 kHz / 16-bit / mono PCM (the socket endpoint has no
    WAV mode), so they are collected into one buffer and wrapped into a WAV
    afterwards.  A ``{"event": "finish", "code": …}`` text frame ends the
    session; anything but ``success`` is an error.
    """
    base = _clean_base(cfg.get("base_url") or "https://api.deepseek.com")
    explicit = str(cfg.get("ws_url") or "").strip()
    url = explicit or _ws_url(base, cfg.get("endpoint") or "/v1/tools/tts")
    query = {"format": "pcm", "filter_markdown": "false"}
    if cfg.get("voice_id"):
        query["voice_id"] = str(cfg["voice_id"])
    url += ("&" if "?" in url else "?") + urlencode(query)
    headers = {"Authorization": f"Bearer {_resolve_key('deepseek', cfg, app_config)}"}
    timeout = float(cfg.get("timeout") or 120)
    chunk_chars = int(cfg.get("ws_chunk_chars") or 120)
    pcm = bytearray()
    code = ""
    message = ""
    try:
        with _ws_open(url, headers, timeout) as ws:
            for piece in _text_pieces(text, chunk_chars):
                if should_stop is not None and should_stop():
                    raise TTSAbort("aborted before the whole script was sent")
                ws.send(json.dumps({"event": "text", "text": piece},
                                   ensure_ascii=False))
            ws.send(json.dumps({"event": "finish_text"}))
            while True:
                if should_stop is not None and should_stop():
                    raise TTSAbort("aborted mid-stream")
                frame = ws.recv()
                if isinstance(frame, (bytes, bytearray)):
                    pcm += frame
                    continue
                try:
                    info = json.loads(frame)
                except Exception:
                    info = {}
                if not isinstance(info, dict):
                    info = {}
                code = str(info.get("code") or "")
                message = str(info.get("message") or "")
                break
    except TTSAbort:
        raise
    except TTSError:
        raise
    except Exception as exc:
        raise TTSError(f"websocket: {exc}") from exc
    if code and code != "success":
        raise TTSError(f"{code}: {message}")
    if not pcm:
        raise TTSError("empty audio response")
    return _save_audio(bytes(pcm), out_stem, pcm_rate=24000)


def _clamp(value: Any, low: float, high: float, fallback: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if number != number:  # NaN
        return fallback
    return max(low, min(high, number))


def _stepfun_payload(cfg: Dict[str, Any], text: str, creds: Dict[str, Any]) -> Dict[str, Any]:
    """Body for ``POST {base}/audio/speech``.

    ``stepaudio-3-tts`` / ``stepaudio-2.5-tts`` reject ``voice_label`` and take
    the acting direction in ``instruction`` instead; older models ignore the
    field, so it is only sent when the model understands it.  The endpoint caps
    ``instruction`` at 500 characters.
    """
    model = str(creds.get("model") or STEPFUN_DEFAULT_MODEL)
    payload: Dict[str, Any] = {
        "model": model,
        "input": text,
        "voice": str(cfg.get("voice") or "").strip() or STEPFUN_DEFAULT_VOICE,
        "response_format": str(cfg.get("response_format") or "mp3").strip().lower(),
        "sample_rate": int(cfg.get("sample_rate") or 24000),
        "speed": _clamp(cfg.get("speed"), 0.5, 2.0, 1.0),
        "volume": _clamp(cfg.get("volume"), 0.0, 2.0, 1.0),
        "text_normalization": str(cfg.get("text_normalization") or "enhanced"),
    }
    instruction = str(cfg.get("instruction") or "").strip()
    if instruction and model.startswith(("stepaudio-2.5", "stepaudio-3")):
        payload["instruction"] = instruction[:480]
    extra = cfg.get("extra") or {}
    if isinstance(extra, dict):
        for key, value in extra.items():
            payload.setdefault(str(key), value)
    return payload


def _call_stepfun(cfg: Dict[str, Any], text: str, out_stem: Path,
                  app_config: Any, should_stop: Optional[Any] = None) -> Path:
    creds = stepfun_credentials(cfg, app_config)
    if not creds["api_key"]:
        raise TTSError(_i18n_t("tts_stepfun_no_key",
                               "StepFun API Key 未配置"))
    url = _join(creds["base_url"], "/audio/speech")
    headers = {
        "Authorization": f"Bearer {creds['api_key']}",
        "Content-Type": "application/json",
    }
    payload = _stepfun_payload(cfg, text, creds)
    raw = _post_audio(url, headers, payload, float(creds["timeout"]),
                      should_stop=should_stop)
    return _save_audio(raw, out_stem, pcm_rate=int(cfg.get("sample_rate") or 24000))


def _openai_payload(cfg: Dict[str, Any], text: str) -> Dict[str, Any]:
    model = str(cfg.get("model") or "tts-1")
    payload: Dict[str, Any] = {
        "model": model,
        "input": text,
        "response_format": str(cfg.get("response_format") or "wav"),
    }
    if cfg.get("voice"):
        payload["voice"] = str(cfg["voice"])
    speed = float(cfg.get("speed") or 0)
    if speed and speed != 1.0:
        payload["speed"] = max(0.25, min(4.0, speed))
    instructions = str(cfg.get("instructions") or "").strip()
    if instructions and ("gpt-4o" in model or "gpt-4.1" in model):
        payload["instructions"] = instructions
    extra = cfg.get("extra") or {}
    if isinstance(extra, dict):
        for key, value in extra.items():
            payload.setdefault(str(key), value)
    return payload


def _call_openai_like(provider: str, cfg: Dict[str, Any], text: str,
                      out_stem: Path, app_config: Any,
                      should_stop: Optional[Any] = None) -> Path:
    base = _clean_base(cfg.get("base_url"))
    url = _join(base, "audio/speech")
    headers = {"Content-Type": "application/json"}
    key = _resolve_key(provider, cfg, app_config)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    payload = _openai_payload(cfg, text)
    raw = _post_audio(url, headers, payload, float(cfg.get("timeout") or 120),
                      should_stop=should_stop)
    return _save_audio(raw, out_stem)


def _gpt_sovits_payload(cfg: Dict[str, Any], text: str) -> Dict[str, Any]:
    """Body for GPT-SoVITS ``api_v2.py`` ``POST /tts``.

    Every request carries its own reference clip; the GPT/SoVITS weights are
    switched once (``/set_gpt_weights`` / ``/set_sovits_weights``) through the
    control panel and stay selected on the server.
    """
    ref_audio = str(cfg.get("ref_audio_path") or "").strip()
    if not ref_audio:
        raise TTSError(_i18n_t("tts_gpt_sovits_no_ref_audio",
                               "GPT-SoVITS 需要先设置参考音频（ref_audio_path）"))
    payload: Dict[str, Any] = {
        "text": text,
        "text_lang": str(cfg.get("text_lang") or "auto").strip().lower(),
        "ref_audio_path": ref_audio,
        "prompt_text": str(cfg.get("prompt_text") or ""),
        "prompt_lang": str(cfg.get("prompt_lang") or "zh").strip().lower(),
        "text_split_method": str(cfg.get("text_split_method") or "cut5"),
        "batch_size": int(cfg.get("batch_size") or 1),
        "media_type": str(cfg.get("media_type") or "wav").strip().lower(),
        "streaming_mode": cfg.get("streaming_mode") or 0,
        "speed_factor": float(cfg.get("speed_factor") or 1.0),
        "top_k": int(cfg.get("top_k") or 15),
        "top_p": float(cfg.get("top_p") or 1.0),
        "temperature": float(cfg.get("temperature") or 1.0),
        "seed": int(cfg.get("seed") if cfg.get("seed") is not None else -1),
    }
    aux = cfg.get("aux_ref_audio_paths") or []
    if isinstance(aux, str):
        aux = [item.strip() for item in aux.split(",") if item.strip()]
    if isinstance(aux, list) and aux:
        payload["aux_ref_audio_paths"] = [str(item) for item in aux]
    extra = cfg.get("extra") or {}
    if isinstance(extra, dict):
        for key, value in extra.items():
            payload.setdefault(str(key), value)
    return payload


def _call_gpt_sovits(cfg: Dict[str, Any], text: str, out_stem: Path,
                     app_config: Any,
                     should_stop: Optional[Any] = None) -> Path:
    base = _clean_base(cfg.get("base_url") or "http://127.0.0.1:9880")
    url = _join(base, cfg.get("endpoint") or "/tts")
    headers = {"Content-Type": "application/json"}
    key = _resolve_key("gpt_sovits", cfg, app_config)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    payload = _gpt_sovits_payload(cfg, text)
    raw = _post_audio(url, headers, payload,
                      float(cfg.get("timeout") or 180),
                      should_stop=should_stop)
    return _save_audio(raw, out_stem,
                       pcm_rate=int(cfg.get("sample_rate") or 32000))


def _call_local_command(cfg: Dict[str, Any], text: str, out_stem: Path) -> Path:
    template = str(cfg.get("command") or "").strip()
    if not template:
        raise TTSError("no local command configured")
    out_stem = Path(out_stem)
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    out_path = out_stem.with_suffix(".wav")
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                     encoding="utf-8") as handle:
        handle.write(text)
        input_path = handle.name
    command = template.format(
        input=shlex.quote(input_path),
        output=shlex.quote(str(out_path)),
        language=shlex.quote(str(cfg.get("language") or "")),
    )
    try:
        proc = subprocess.run(command, shell=True, input=text, text=True,
                              capture_output=True, timeout=300)
        if proc.returncode != 0:
            raise TTSError((proc.stderr or proc.stdout or "command failed").strip()[:300])
    finally:
        try:
            Path(input_path).unlink()
        except OSError:
            pass
    if not out_path.exists() or out_path.stat().st_size < 128:
        raise TTSError("local command produced no audio")
    return out_path


def _dispatch(provider: str, cfg: Dict[str, Any], text: str, out_stem: Path,
              app_config: Any, should_stop: Optional[Any] = None) -> Path:
    if provider == "deepseek":
        return _call_deepseek(cfg, text, out_stem, app_config, should_stop)
    if provider == "stepfun":
        return _call_stepfun(cfg, text, out_stem, app_config, should_stop)
    if provider == "gpt_sovits":
        return _call_gpt_sovits(cfg, text, out_stem, app_config, should_stop)
    if provider in ("openai", "openai_compatible", "local"):
        if provider == "local" and str(cfg.get("command") or "").strip():
            return _call_local_command(cfg, text, out_stem)
        return _call_openai_like(provider, cfg, text, out_stem, app_config,
                                 should_stop)
    raise TTSError(f"unknown provider: {provider}")


def synthesize(config: Dict[str, Any], text: str, out_dir: Path,
               app_config: Any = None, *, out_name: str = "speech",
               debug: bool = False, should_stop: Optional[Any] = None) -> Tuple[Path, str]:
    """Return ``(audio_path, provider_name)``; raises :class:`TTSError`.

    ``should_stop`` is an optional callable polled while the audio streams in;
    when it returns true the transfer is cut and :class:`TTSAbort` is raised
    (no provider fallback: the caller does not want the audio any more).
    """
    providers = (config.get("providers") or {}) if isinstance(config, dict) else {}
    order = [str(name) for name in (providers.get("order") or [])]
    if not order:
        order = ["deepseek", "stepfun", "openai", "openai_compatible",
                 "gpt_sovits", "local"]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    errors = []
    for name in order:
        cfg = providers.get(name) or {}
        if not isinstance(cfg, dict):
            continue
        if not cfg.get("enabled", True):
            continue
        if not _usable(name, cfg, app_config):
            if debug:
                log.debug(_i18n_t("tts_eb4667c1d7", "跳过 TTS 服务商 %s（未配置）"), name)
            continue
        stem = out_dir / f"{out_name}.{name}"
        try:
            path = _dispatch(name, cfg, text, stem, app_config, should_stop)
            if path.stat().st_size < 256:
                raise TTSError("audio too small")
            log.debug(_i18n_t("tts_d77c3ccfdb", "TTS 服务商 %s 合成成功: %s (%d bytes)"),
                      name, path, path.stat().st_size)
            return path, name
        except TTSAbort:
            raise
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            log.warning(_i18n_t("tts_ddef8875b2", "TTS 服务商 %s 失败，尝试下一个: %s"), name, exc)
            continue
    raise TTSError("; ".join(errors) or _i18n_t("tts_1fd04593c6", "没有可用的语音服务商"))
