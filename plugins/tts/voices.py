"""StepFun voice library for the ``tts`` plugin.

The StepFun open platform exposes a catalogue of official voices and lets an
account create its own by uploading a reference recording.  A cloned voice is
then just another ``voice`` id for :mod:`plugins.tts.providers`, so the chat
pipeline and this library need no shared state beyond the config file.

Endpoints used here (all under ``providers.stepfun.base_url``):

* ``GET  /audio/system_voices``        official voices for a model
* ``GET  /audio/voices``               this account's cloned voices
* ``POST /files``                      upload a reference clip (``purpose=storage``)
* ``POST /audio/voices``               create a clone from that file
* ``POST /audio/voices/preview``       audition a clone before keeping it

This mirrors the implementation in the ``galgame`` plugin, so one StepFun
account can drive both the visual novel and read-aloud replies.  The returned
voice ids are remembered in ``<data_dir>/voices.json`` (name + id), which is
what makes the panel's list survive a restart even when the API briefly fails.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t

_i18n_t = _i18n_make_t("tts")

import base64
import binascii
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from src.logger import get_logger

from . import providers

log = get_logger("tts")

#: Reference clips must be 5~18 seconds (StepFun's documented limits).  The tail
#: is cut rather than rejected: nobody stops recording at exactly 18 s.
MIN_REFERENCE_SECONDS = 5.0
MAX_REFERENCE_SECONDS = 18.0
#: A browser recording base64-inflates by ~33%, so 12 MB of audio stays well
#: under the panel's JSON body limit.
MAX_REFERENCE_BYTES = 12 * 1024 * 1024
#: Official voice lists are large and change slowly.
VOICE_CACHE_TTL = 6 * 3600

_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_LOCK = threading.RLock()
_STORE_LOCK = threading.RLock()
_VOICE_CACHE: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}


# --------------------------------------------------------------------- helpers

def _latin_name(name: str) -> bool:
    """True for pure-Latin names, so Chinese ones sort first."""
    text = str(name or "").strip()
    return bool(text) and not _CJK_RE.search(text)


def stepfun_block(cfg: Dict[str, Any]) -> Dict[str, Any]:
    block = ((cfg or {}).get("providers") or {}).get("stepfun") or {}
    return block if isinstance(block, dict) else {}


def credentials(cfg: Dict[str, Any], app_config: Any = None) -> Dict[str, Any]:
    return providers.stepfun_credentials(stepfun_block(cfg), app_config)


def decode_audio(payload: Any) -> bytes:
    """Accept ``data:audio/...;base64,XXX``, a naked base64 blob, or bytes."""
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload)
    raw = str(payload or "").strip()
    if raw.startswith("data:"):
        _, _, raw = raw.partition(",")
    raw = re.sub(r"\s+", "", raw)
    if not raw:
        return b""
    try:
        return base64.b64decode(raw, validate=False)
    except (binascii.Error, ValueError):
        return b""


def _headers(creds: Dict[str, Any]) -> Dict[str, str]:
    key = str(creds.get("api_key") or "")
    if not key:
        raise RuntimeError(_i18n_t("tts_stepfun_no_key", "StepFun API Key 未配置"))
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def _error_message(status: int, raw: bytes, content_type: str = "") -> str:
    message = ""
    try:
        data = json.loads(raw.decode("utf-8", "ignore"))
    except Exception:
        data = None
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "")
        message = message or str(data.get("message") or data.get("msg") or "")
    elif not message:
        message = raw.decode("utf-8", "ignore")[:300]
    return f"HTTP {status}: {message}".strip() if status >= 400 else message


def _get_json(url: str, creds: Dict[str, Any], params: Dict[str, Any],
              timeout: float = 30.0) -> Tuple[int, Any]:
    resp = requests.get(url, headers=_headers(creds), params=params,
                        timeout=float(timeout))
    try:
        data = resp.json() if resp.content else {}
    except Exception:
        data = {}
    return int(getattr(resp, "status_code", 0) or 0), data


# ------------------------------------------------------------- local voice store

def store_path(data_dir: Path) -> Path:
    return Path(data_dir) / "voices.json"


def load_voices(data_dir: Path) -> List[Dict[str, Any]]:
    """Locally remembered clones (id + friendly name)."""
    path = store_path(data_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    items = data.get("voices") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict) and item.get("id")]


def save_voice(data_dir: Path, entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    voice_id = str((entry or {}).get("id") or "").strip()
    with _STORE_LOCK:
        voices = load_voices(data_dir)
        if not voice_id:
            return voices
        record = {
            "id": voice_id,
            "name": str(entry.get("name") or voice_id).strip(),
            "model": str(entry.get("model") or ""),
            "created_at": str(entry.get("created_at")
                             or time.strftime("%Y-%m-%dT%H:%M:%S")),
        }
        voices = [item for item in voices if str(item.get("id")) != voice_id]
        voices.insert(0, record)
        path = store_path(data_dir)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"voices": voices}, ensure_ascii=False,
                                      indent=2), encoding="utf-8")
            tmp.replace(path)
        except Exception as exc:
            log.warning(_i18n_t("tts_voice_store_failed",
                                "保存音色列表失败: %s"), exc)
        return voices


# ------------------------------------------------------------------- catalogue

def system_voices(cfg: Dict[str, Any], app_config: Any = None,
                  refresh: bool = False) -> List[Dict[str, Any]]:
    """Official voices for the configured model (cached for a few hours)."""
    creds = credentials(cfg, app_config)
    if not creds.get("api_key"):
        return []
    model = str(creds.get("model") or providers.STEPFUN_DEFAULT_MODEL)
    cache_key = f"{creds['base_url']}|{model}"
    now = time.time()
    with _LOCK:
        hit = _VOICE_CACHE.get(cache_key)
    if hit and not refresh and now - hit[0] < VOICE_CACHE_TTL:
        return list(hit[1])
    try:
        status, data = _get_json(
            f"{str(creds['base_url']).rstrip('/')}/audio/system_voices",
            creds, {"model": model}, timeout=min(float(creds["timeout"]), 30.0))
    except Exception as exc:
        log.warning(_i18n_t("tts_voice_list_failed",
                            "获取官方音色失败: %s"), exc)
        return []
    if status >= 400 or not isinstance(data, dict):
        log.warning(_i18n_t("tts_voice_list_http",
                            "获取官方音色失败: HTTP %s"), status)
        return []
    details = data.get("voices-details") or {}
    items: List[Dict[str, Any]] = []
    for voice_id in data.get("voices") or []:
        detail = details.get(voice_id) if isinstance(details, dict) else {}
        detail = detail if isinstance(detail, dict) else {}
        items.append({
            "id": str(voice_id),
            "name": str(detail.get("voice-name") or voice_id),
            "description": str(detail.get("voice-description") or ""),
            "scene": str(detail.get("recommended_scene") or ""),
            "source": "system",
        })
    # Chinese names first: the list is long, and an alphabetical Latin block in
    # front would push every usable voice below the fold.
    items.sort(key=lambda item: (_latin_name(item["name"]), item["name"]))
    with _LOCK:
        _VOICE_CACHE[cache_key] = (now, items)
    return items


def cloned_voices(cfg: Dict[str, Any], data_dir: Path,
                  app_config: Any = None) -> List[Dict[str, Any]]:
    """This account's clones, merged with the locally remembered names."""
    creds = credentials(cfg, app_config)
    local = {str(item.get("id")): item for item in load_voices(data_dir)}
    if not creds.get("api_key"):
        return []
    remote: List[Dict[str, Any]] = []
    try:
        status, data = _get_json(
            f"{str(creds['base_url']).rstrip('/')}/audio/voices", creds,
            {"limit": 100, "order": "desc"}, timeout=min(float(creds["timeout"]), 30.0))
    except Exception as exc:
        log.warning(_i18n_t("tts_clone_list_failed",
                            "获取复刻音色失败: %s"), exc)
        status, data = 0, {}
    if status < 400 and isinstance(data, dict):
        for item in data.get("data") or []:
            if isinstance(item, dict) and item.get("id"):
                remote.append({"id": str(item["id"]),
                               "created_at": int(item.get("created_at") or 0)})
    merged: List[Dict[str, Any]] = []
    for item in remote:
        local_item = local.get(item["id"]) or {}
        merged.append({
            "id": item["id"],
            "name": str(local_item.get("name") or item["id"]),
            "created_at": item.get("created_at") or 0,
            "source": "cloned",
        })
    # Locally remembered clones the API no longer lists (deleted remotely).
    known = {entry["id"] for entry in merged}
    for voice_id, item in local.items():
        if voice_id not in known:
            merged.append({"id": voice_id, "name": str(item.get("name") or voice_id),
                           "source": "cloned"})
    return merged


def catalog(cfg: Dict[str, Any], data_dir: Path, app_config: Any = None,
            refresh: bool = False) -> Dict[str, Any]:
    """Everything the panel needs to render the voice library."""
    creds = credentials(cfg, app_config)
    if not creds.get("api_key"):
        return {
            "available": False,
            "model": creds.get("model"),
            "clone_model": creds.get("clone_model"),
            "base_url": creds.get("base_url"),
            "voices": [],
            "error": _i18n_t("tts_stepfun_no_key", "StepFun API Key 未配置"),
        }
    voices = (system_voices(cfg, app_config, refresh=refresh)
              + cloned_voices(cfg, data_dir, app_config))
    error = ""
    if not voices:
        # A key is configured but neither endpoint answered: say so instead of
        # rendering an empty list that looks like "no voices exist".
        error = _i18n_t("tts_voice_list_empty",
                        "没有取到音色列表（检查网络与 API Key）")
    return {
        "available": True,
        "model": creds.get("model"),
        "clone_model": creds.get("clone_model"),
        "base_url": creds.get("base_url"),
        "voices": voices,
        "error": error,
    }


# --------------------------------------------------------------- clone/preview

def _to_wav(data: bytes) -> Tuple[bytes, float]:
    """Normalise a browser recording / uploaded file into a 24 kHz mono WAV."""
    if not data:
        raise RuntimeError(_i18n_t("tts_voice_no_audio", "没有收到参考音频"))
    if len(data) > MAX_REFERENCE_BYTES:
        raise RuntimeError(_i18n_t("tts_voice_audio_too_big",
                                   "参考音频太大了（上限约 12MB）"))
    import shutil
    import subprocess
    import tempfile

    src_ext = ".wav"
    head = data[:4]
    if head[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        src_ext = ".mp3"
    elif head == b"OggS":
        src_ext = ".ogg"
    elif head == b"fLaC":
        src_ext = ".flac"
    with tempfile.TemporaryDirectory(prefix="tts-voice-") as tmp:
        src = Path(tmp) / f"input{src_ext}"
        dst = Path(tmp) / "ref.wav"
        src.write_bytes(data)
        if not shutil.which("ffmpeg"):
            raise RuntimeError(_i18n_t("tts_voice_no_ffmpeg",
                                       "本机没有 ffmpeg，无法转换录音"))
        proc = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
             "-t", str(MAX_REFERENCE_SECONDS), "-ar", "24000", "-ac", "1",
             "-acodec", "pcm_s16le", str(dst)],
            capture_output=True, text=True, timeout=120,
        )
        if proc.returncode != 0 or not dst.is_file():
            raise RuntimeError(_i18n_t(
                "tts_voice_convert_failed", "参考音频转换失败：{0}",
                (proc.stderr or "ffmpeg").strip()[:240]))
        wav = dst.read_bytes()
    return wav, _wav_duration(wav)


def _wav_duration(wav: bytes) -> float:
    import io
    import wave

    try:
        with wave.open(io.BytesIO(wav), "rb") as handle:
            frames = handle.getnframes()
            rate = handle.getframerate() or 24000
            return frames / float(rate) if rate else 0.0
    except Exception:
        return 0.0


def _check_duration(duration: float) -> str:
    if duration and duration < MIN_REFERENCE_SECONDS:
        return _i18n_t("tts_voice_ref_short",
                       "参考音频只有 {0:.1f} 秒，官方要求 5~18 秒", duration)
    if duration > MAX_REFERENCE_SECONDS + 0.05:
        return _i18n_t("tts_voice_ref_long",
                       "参考音频 {0:.1f} 秒太长，请控制在 18 秒内", duration)
    return ""


def _upload(creds: Dict[str, Any], data: bytes, filename: str) -> str:
    if not data:
        raise RuntimeError(_i18n_t("tts_voice_no_audio", "没有收到参考音频"))
    resp = requests.post(
        f"{str(creds['base_url']).rstrip('/')}/files",
        headers={"Authorization": f"Bearer {creds['api_key']}"},
        data={"purpose": "storage"},
        files={"file": (filename, data, "audio/wav")},
        timeout=float(creds["timeout"]),
    )
    if resp.status_code >= 400:
        raise RuntimeError(_error_message(resp.status_code, resp.content or b""))
    try:
        payload = resp.json()
    except Exception:
        raise RuntimeError(_i18n_t("tts_voice_upload_not_json",
                                   "上传接口返回了非 JSON 响应"))
    file_id = str((payload or {}).get("id") or "")
    if not file_id:
        raise RuntimeError(_i18n_t("tts_voice_upload_no_id",
                                   "上传接口没有返回 file_id"))
    return file_id


def preview(cfg: Dict[str, Any], audio: Any, app_config: Any = None,
            sample_text: str = "", text: str = "",
            voice: str = "") -> Dict[str, Any]:
    """Audition a reference recording before it is committed to the library.

    Returns the synthesized clip inline (``result["audio"]``) so the caller can
    decide where to store it — the panel keeps it under its own audio dir, and
    nothing is written into the plugin's cache.
    """
    creds = credentials(cfg, app_config)
    if not creds.get("api_key"):
        return {"ok": False,
                "error": _i18n_t("tts_stepfun_no_key", "StepFun API Key 未配置")}
    sample = (str(sample_text or "").strip()[:50]
              or _i18n_t("tts_voice_sample_default", "今天天气不错，我们去散步吧。"))
    data = decode_audio(audio)
    try:
        wav, duration = _to_wav(data)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    problem = _check_duration(duration)
    if problem:
        return {"ok": False, "error": problem, "duration": duration}
    try:
        file_id = _upload(creds, wav, "preview.wav")
        payload: Dict[str, Any] = {
            "model": creds["model"],
            "file_id": file_id,
            "sample_text": str(sample_text or "").strip()[:50] or sample,
            "response_format": "wav",
        }
        if str(text or "").strip():
            payload["text"] = str(text).strip()[:300]
        if str(creds["model"]).startswith(("stepaudio-2.5", "stepaudio-3")):
            instruction = str(stepfun_block(cfg).get("instruction") or "").strip()
            if instruction:
                payload["instruction"] = instruction[:480]
        resp = requests.post(
            f"{str(creds['base_url']).rstrip('/')}/audio/voices/preview",
            headers=_headers(creds), json=payload,
            timeout=max(float(creds["timeout"]), 120.0),
        )
        body = resp.json() if resp.content else {}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}
    if resp.status_code >= 400 or not isinstance(body, dict):
        return {"ok": False,
                "error": _error_message(resp.status_code, resp.content or b"")}
    raw = decode_audio(str(body.get("sample_audio") or ""))
    if not raw:
        return {"ok": False,
                "error": _i18n_t("tts_voice_preview_empty",
                                 "试听接口没有返回音频")}
    return {"ok": True, "audio": raw, "duration": duration,
            "text": str(body.get("sample_text") or sample),
            "clone_model": creds["clone_model"]}


def clone(cfg: Dict[str, Any], data_dir: Path, name: str, audio: Any,
          app_config: Any = None, text: str = "") -> Dict[str, Any]:
    """Create a voice from a reference clip and remember it locally."""
    creds = credentials(cfg, app_config)
    if not creds.get("api_key"):
        return {"ok": False,
                "error": _i18n_t("tts_stepfun_no_key", "StepFun API Key 未配置")}
    data = decode_audio(audio)
    try:
        wav, duration = _to_wav(data)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    problem = _check_duration(duration)
    if problem:
        return {"ok": False, "error": problem, "duration": duration}
    try:
        file_id = _upload(creds, wav, "reference.wav")
        payload: Dict[str, Any] = {"model": creds["clone_model"], "file_id": file_id}
        if str(text or "").strip():
            payload["text"] = str(text).strip()[:300]
        resp = requests.post(
            f"{str(creds['base_url']).rstrip('/')}/audio/voices",
            headers=_headers(creds), json=payload,
            timeout=max(float(creds["timeout"]), 120.0),
        )
        body = resp.json() if resp.content else {}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}
    if resp.status_code >= 400 or not isinstance(body, dict) or not body.get("id"):
        return {"ok": False,
                "error": _error_message(resp.status_code, resp.content or b"")}
    voice = {
        "id": str(body["id"]),
        "name": (str(name or "").strip()
                 or _i18n_t("tts_voice_default_name", "我的音色 {0}",
                            len(load_voices(data_dir)) + 1)),
        "model": str(creds["clone_model"]),
    }
    save_voice(data_dir, voice)
    with _LOCK:
        _VOICE_CACHE.clear()
    return {"ok": True, "voice": voice, "duration": duration,
            "duplicated": bool(body.get("duplicated"))}
