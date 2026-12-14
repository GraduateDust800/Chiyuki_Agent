"""Character voice for the ``galgame`` plugin.

Two backends, one interface:

* **StepFun TTS** — ``POST {base}/audio/speech`` with ``stepaudio-3-tts``
  (see *语音合成* in the StepFun docs). Emotion is carried by the model's
  ``instruction`` field, because ``stepaudio-2.5-tts`` / ``stepaudio-3-tts``
  reject ``voice_label``. Voice cloning follows the documented flow:
  ``POST /files`` (``purpose=storage``) → ``POST /audio/voices``; a preview
  takes the same upload and calls ``POST /audio/voices/preview``.
* **The existing ``tts`` plugin** — its provider chain (DeepSeek / GPT-SoVITS /
  OpenAI-compatible / local command) is reused unchanged, so an install that
  already reads replies aloud can voice the game too.

Synthesized clips are cached on disk by a hash of ``model + voice + text +
instruction``: replaying a save or re-reading a line costs nothing, and a line
shared by two branches is only ever paid for once.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from src.logger import get_logger

from . import store
from .config import TTS_DIR, tts_credentials, normalise_language
from . import store, normalise_language
from . import store

log = get_logger("galgame")

#: Stage directions look like ``（尾巴轻轻晃了一下）`` — they must not be read.
_PAREN_RE = re.compile(r"[（(][^（）()]{0,120}[）)]")
_TAG_RE = re.compile(r"<[^>]{0,40}>")
_MARKDOWN_RE = re.compile(r"[*_`#>\[\]]")
_SPACE_RE = re.compile(r"[ \t\u3000]+")
_MAX_TTS_CHARS = 900

_VOICE_CACHE_TTL = 6 * 3600
_CJK_RE = re.compile(r"[\u3400-\u9fff]")

#: StepFun TTS models that accept a free-form ``instruction`` (语气 / 语速 /
#: 气息). Older models reject the field, so it is never sent to them.
INSTRUCTION_MODELS = ("stepaudio-2.5", "stepaudio-3")


def supports_instruction(model: str) -> bool:
    """True when this StepFun TTS model understands a natural-language cue."""
    name = str(model or "").strip().lower()
    return bool(name) and name.startswith(INSTRUCTION_MODELS)



def _latin_name(name: str) -> bool:
    """True for pure-Latin display names, so Chinese ones sort first."""
    text = str(name or "").strip()
    return bool(text) and not _CJK_RE.search(text)


def clean_script(text: str) -> str:
    """Strip everything a voice actor should not pronounce."""
    body = str(text or "")
    body = _PAREN_RE.sub("", body)
    body = _TAG_RE.sub("", body)
    body = _MARKDOWN_RE.sub("", body)
    body = body.replace("\r", "\n")
    body = _SPACE_RE.sub(" ", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    if len(body) > _MAX_TTS_CHARS:
        cut = body[:_MAX_TTS_CHARS]
        # Do not chop a sentence in half if a natural stop is close by.
        stop = max(cut.rfind("。"), cut.rfind("！"), cut.rfind("？"))
        body = cut[: stop + 1] if stop > _MAX_TTS_CHARS * 0.6 else cut
    return body


def _decode_audio(payload: str) -> bytes:
    """Accept ``data:audio/...;base64,XXX`` or a naked base64 blob."""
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


def _ext_of(data: bytes) -> str:
    head = data[:4]
    if head == b"RIFF":
        return ".wav"
    if head[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return ".mp3"
    if head == b"OggS":
        return ".ogg"
    if head == b"fLaC":
        return ".flac"
    return ".mp3"


class GalgameTTS:
    """Thread-safe TTS façade with an on-disk clip cache."""

    def __init__(self, config: Dict[str, Any]):
        self._config = config or {}
        self._lock = threading.RLock()
        self._inflight: Dict[str, threading.Event] = {}
        self._status_cache: Dict[str, Any] = {}
        self._voice_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
        self._error = ""
        self._prepare_dirs()

    # ------------------------------------------------------------------ setup
    def _prepare_dirs(self) -> None:
        try:
            TTS_DIR.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

    def reload(self, config: Dict[str, Any]) -> None:
        with self._lock:
            self._config = config or {}
            self._status_cache = {}
            self._voice_cache = {}
            self._error = ""

    def _block(self) -> Dict[str, Any]:
        return self._config.get("tts") or {}

    def _creds(self) -> Dict[str, Any]:
        return tts_credentials(self._config)

    def _mode(self) -> str:
        mode = str(self._block().get("provider") or "auto").strip().lower()
        return mode if mode in ("auto", "stepfun", "plugin") else "auto"

    def _resolve_provider(self) -> str:
        """Return ``stepfun``, ``plugin`` or ``""`` (nothing usable)."""
        if not bool(self._block().get("enabled", True)):
            return ""
        mode = self._mode()
        if mode == "plugin":
            return "plugin" if self._plugin_available() else ""
        if mode == "stepfun":
            return "stepfun" if self._creds().get("api_key") else ""
        if self._creds().get("api_key"):
            return "stepfun"
        return "plugin" if self._plugin_available() else ""

    def _plugin_available(self) -> bool:
        try:
            from plugins.tts.config import load_config as load_tts_config

            cfg = load_tts_config()
            providers = (cfg.get("providers") or {}).get("order") or []
            return bool(providers)
        except Exception:
            return False

    # ----------------------------------------------------------------- status
    @property
    def available(self) -> bool:
        return bool(self._resolve_provider())

    def status(self) -> Dict[str, Any]:
        block = self._block()
        provider = self._resolve_provider()
        creds = self._creds()
        cloned = len(store.load_voices())
        error = ""
        if not provider:
            if not bool(block.get("enabled", True)):
                error = "语音已在配置中关闭"  # i18n: keep
            elif self._mode() == "stepfun":
                error = "StepFun API Key 未配置"  # i18n: keep
            else:
                error = "没有可用的语音服务（StepFun Key 或 tts 插件）"  # i18n: keep
        return {
            "available": bool(provider),
            "enabled": bool(block.get("enabled", True)),
            "provider": provider,
            "mode": self._mode(),
            "model": creds.get("model") if provider == "stepfun" else "tts-plugin",
            "clone_model": creds.get("clone_model") if provider == "stepfun" else "",
            "base_url": creds.get("base_url") if provider == "stepfun" else "",
            "voice": str(block.get("voice") or ""),
            "auto_play": bool(block.get("auto_play", True)),
            "language": normalise_language(store.load_settings(self._config).get("tts_language"), "ja"),
            "language": normalise_language(store.load_settings(self._config).get("tts_language"), "ja"),
            "clone_supported": provider == "stepfun",
            "line_instruction": self.line_instruction_supported(provider),
            "cloned_voices": cloned,
            "cache": self._cache_stats(),
            "error": error,
        }

    def _cache_stats(self) -> Dict[str, Any]:
        try:
            files = [p for p in TTS_DIR.glob("tts_*") if p.is_file()]
        except Exception:
            return {"files": 0, "bytes": 0}
        return {"files": len(files), "bytes": sum(p.stat().st_size for p in files)}

    # ------------------------------------------------------------- synthesize
    def speak(self, text: str, emotion: str = "normal", voice: str = "",
              instruction: str = "") -> Dict[str, Any]:
        provider = self._resolve_provider()
        script = clean_script(text)
        if not script:
            return {"ok": False, "error": "没有可朗读的台词", "provider": provider}  # i18n: keep
        if not provider:
            return {"ok": False, "error": self.status().get("error") or "语音不可用",  # i18n: keep
                    "provider": ""}

        block = self._block()
        chosen_voice = str(voice or block.get("voice") or "").strip()
        # A per-line direction is only meaningful on a model that understands
        # instructions; everywhere else it is dropped rather than ignored
        # halfway down the stack.
        if instruction and not self.line_instruction_supported(provider):
            log.debug("galgame 当前语音服务不支持逐句配音指示，已忽略")  # i18n: keep
            instruction = ""
        full_instruction = self._instruction(emotion, instruction)
        key = self._cache_key(provider, chosen_voice, script, full_instruction)

        cached = self._cache_lookup(key)
        if cached:
            return {"ok": True, "url": cached, "provider": provider,
                    "cached": True, "text": script}

        gate = None
        with self._lock:
            running = self._inflight.get(key)
            if running is None:
                gate = threading.Event()
                self._inflight[key] = gate
            else:
                gate = None
                wait_for = running
        if gate is None:
            # Another request is already synthesizing this exact line.
            wait_for.wait(timeout=float(block.get("timeout") or 60) + 5)
            cached = self._cache_lookup(key)
            if cached:
                return {"ok": True, "url": cached, "provider": provider,
                        "cached": True, "text": script}
            return {"ok": False, "error": "同一句语音生成超时", "provider": provider}  # i18n: keep

        try:
            if provider == "stepfun":
                url = self._speak_stepfun(script, chosen_voice, full_instruction, key)
            else:
                url = self._speak_plugin(script, key)
            return {"ok": True, "url": url, "provider": provider,
                    "cached": False, "text": script,
                    "voice": chosen_voice}
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            log.warning("galgame 语音合成失败 (%s): %s", provider, message)  # i18n: keep
            return {"ok": False, "error": message[:300], "provider": provider}
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            gate.set()

    def _instruction(self, emotion: str, extra: str = "") -> str:
        """Compose the natural-language direction for one line.

        Three layers, in order: the global voice of the game, the line's own
        direction (written by the model), then the per-emotion fragment.
        """
        block = self._block()
        base = str(block.get("instruction") or "").strip()
        table = block.get("emotion_instructions") or {}
        fragment = str(table.get(str(emotion or "normal").lower()) or "").strip()
        line = str(extra or "").strip()
        parts = [part for part in (base, line, fragment) if part]
        # stepaudio-3-tts caps instruction at 500 characters.
        return "".join(parts)[:480]

    def line_instruction_supported(self, provider: str = "") -> bool:
        """Whether a *per-line* voice direction can actually be honoured.

        Only the StepFun TTS models in :data:`INSTRUCTION_MODELS` accept an
        ``instruction``; the ``tts`` plugin chain has no such field, so a
        directive would be silently ignored there. The model decides, not the
        prompt — a script written for a capable model still works elsewhere.
        """
        provider = provider or self._resolve_provider()
        if provider != "stepfun":
            return False
        if not bool(self._block().get("line_instruction", True)):
            return False
        return supports_instruction(self._creds().get("model") or "")

    def _cache_key(self, provider: str, voice: str, text: str, instruction: str) -> str:
        creds = self._creds()
        model = creds.get("model") if provider == "stepfun" else "tts-plugin"
        digest = hashlib.sha1(
            f"{provider}|{model}|{voice}|{instruction}|{text}".encode("utf-8")
        ).hexdigest()[:20]
        return f"tts_{digest}"

    def _cache_lookup(self, key: str) -> str:
        for path in TTS_DIR.glob(f"{key}.*"):
            if path.is_file() and path.stat().st_size > 256:
                return f"/assets/tts/{path.name}"
        return ""

    def _store_clip(self, raw: bytes, key: str) -> str:
        if not raw or len(raw) < 256:
            raise RuntimeError("语音接口返回了空音频")  # i18n: keep
        ext = _ext_of(raw)
        path = TTS_DIR / f"{key}{ext}"
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(raw)
        tmp.replace(path)
        self._trim_cache(int(self._block().get("cache_max") or 0))
        return f"/assets/tts/{path.name}"

    def _trim_cache(self, max_files: int) -> None:
        if not max_files or max_files <= 0:
            return
        files = sorted(
            (p for p in TTS_DIR.glob("tts_*") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
        )
        for path in files[: max(0, len(files) - max_files)]:
            try:
                path.unlink()
            except OSError:
                pass

    # -------------------------------------------------------------- stepfun
    def _headers(self) -> Dict[str, str]:
        key = self._creds().get("api_key")
        if not key:
            raise RuntimeError("StepFun API Key 未配置")  # i18n: keep
        return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def _speak_stepfun(self, text: str, voice: str, instruction: str, key: str) -> str:
        creds = self._creds()
        block = self._block()
        base = str(creds["base_url"]).rstrip("/")
        payload: Dict[str, Any] = {
            "model": creds["model"],
            "input": text,
            "voice": voice or self._block().get("voice") or "ruanmengnvsheng",
            "response_format": str(block.get("response_format") or "mp3"),
            "sample_rate": int(block.get("sample_rate") or 24000),
            "speed": float(block.get("speed") or 1.0),
            "volume": float(block.get("volume") or 1.0),
            "text_normalization": "enhanced",
        }
        if instruction and supports_instruction(creds["model"]):
            payload["instruction"] = instruction
        resp = requests.post(
            f"{base}/audio/speech",
            headers=self._headers(),
            json=payload,
            timeout=float(creds.get("timeout") or 60),
        )
        raw = resp.content or b""
        content_type = str(resp.headers.get("Content-Type") or "").lower()
        if resp.status_code >= 400:
            raise RuntimeError(self._error_message(resp.status_code, raw, content_type))
        if "json" in content_type or raw[:1] == b"{":
            raise RuntimeError(self._error_message(resp.status_code, raw, content_type)
                               or "语音接口返回了 JSON")  # i18n: keep
        return self._store_clip(raw, key)

    def _speak_plugin(self, text: str, key: str) -> str:
        from plugins.tts.config import load_config as load_tts_config
        from plugins.tts.providers import synthesize

        block = self._block()
        limit = int(block.get("plugin_max_chars") or 180)
        script = text
        if limit > 0 and len(script) > limit:
            script = script[:limit]
        path, _provider = synthesize(
            load_tts_config(), script, TTS_DIR, app_config=None, out_name=key,
        )
        if not path.is_file() or path.stat().st_size < 256:
            raise RuntimeError("tts 插件没有产生音频")  # i18n: keep
        return f"/assets/tts/{path.name}"

    @staticmethod
    def _error_message(status: int, raw: bytes, content_type: str) -> str:
        message = ""
        try:
            data = json.loads(raw.decode("utf-8", "ignore"))
            if isinstance(data, dict):
                error = data.get("error")
                if isinstance(error, dict):
                    message = str(error.get("message") or "")
                message = message or str(data.get("message") or data.get("msg") or "")
        except Exception:
            message = raw.decode("utf-8", "ignore")[:300]
        return f"HTTP {status}: {message}".strip() if status >= 400 else message

    # ----------------------------------------------------------------- voices
    def system_voices(self, refresh: bool = False) -> List[Dict[str, Any]]:
        creds = self._creds()
        model = creds.get("model") or "stepaudio-3-tts"
        now = time.time()
        with self._lock:
            hit = self._voice_cache.get(model)
        if hit and not refresh and now - hit[0] < _VOICE_CACHE_TTL:
            return list(hit[1])
        if not creds.get("api_key"):
            return []
        base = str(creds["base_url"]).rstrip("/")
        try:
            resp = requests.get(
                f"{base}/audio/system_voices",
                headers={"Authorization": f"Bearer {creds['api_key']}"},
                params={"model": model},
                timeout=float(creds.get("timeout") or 30),
            )
            data = resp.json() if resp.content else {}
        except Exception as exc:
            log.warning("获取官方音色失败: %s", exc)  # i18n: keep
            return []
        if resp.status_code >= 400 or not isinstance(data, dict):
            log.warning("获取官方音色失败: HTTP %s", resp.status_code)  # i18n: keep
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
        # Chinese names first: the list is long, and an alphabetical Latin
        # block in front would push every usable voice below the fold.
        items.sort(key=lambda item: (_latin_name(item["name"]), item["name"]))
        with self._lock:
            self._voice_cache[model] = (now, items)
        return items

    def cloned_voices(self) -> List[Dict[str, Any]]:
        creds = self._creds()
        if not creds.get("api_key"):
            return []
        base = str(creds["base_url"]).rstrip("/")
        remote: List[Dict[str, Any]] = []
        try:
            resp = requests.get(
                f"{base}/audio/voices",
                headers={"Authorization": f"Bearer {creds['api_key']}"},
                params={"limit": 100, "order": "desc"},
                timeout=float(creds.get("timeout") or 30),
            )
            data = resp.json() if resp.content else {}
            if resp.status_code < 400 and isinstance(data, dict):
                for item in data.get("data") or []:
                    if isinstance(item, dict) and item.get("id"):
                        remote.append({"id": str(item["id"]),
                                       "created_at": int(item.get("created_at") or 0)})
        except Exception as exc:
            log.warning("获取复刻音色失败: %s", exc)  # i18n: keep
        local = {str(item.get("id")): item for item in store.load_voices()}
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
        for voice_id, item in local.items():
            if voice_id not in {m["id"] for m in merged}:
                merged.append({"id": voice_id, "name": str(item.get("name") or voice_id),
                               "source": "cloned"})
        return merged

    def voices(self, refresh: bool = False) -> Dict[str, Any]:
        provider = self._resolve_provider()
        if provider != "stepfun":
            return {"available": False, "provider": provider, "voices": [],
                    "clone_supported": False,
                    "error": "" if provider == "plugin" else self.status().get("error")}
        return {
            "available": True,
            "provider": "stepfun",
            "model": self._creds().get("model"),
            "clone_supported": True,
            "voices": self.system_voices(refresh) + self.cloned_voices(),
        }

    def clone_voice(self, name: str, audio: Any, text: str = "") -> Dict[str, Any]:
        if self._resolve_provider() != "stepfun":
            return {"ok": False, "error": "音色克隆需要 StepFun 作为语音服务"}  # i18n: keep
        data = _decode_audio(audio) if isinstance(audio, str) else bytes(audio or b"")
        if not data:
            return {"ok": False, "error": "没有收到参考音频"}  # i18n: keep
        try:
            wav, duration = self._to_wav(data)
        except Exception as exc:
            return {"ok": False, "error": f"参考音频转换失败：{exc}"}  # i18n: keep
        if duration < 5.0:
            return {"ok": False, "error": f"参考音频只有 {duration:.1f} 秒，官方要求 5~18 秒"}
        if duration > 20:
            return {"ok": False, "error": f"参考音频 {duration:.1f} 秒太长，请控制在 18 秒内"}
        try:
            file_id = self._upload(wav, "reference.wav")
            creds = self._creds()
            payload = {
                "model": creds.get("clone_model") or "step-tts-2",
                "file_id": file_id,
            }
            if str(text or "").strip():
                payload["text"] = str(text).strip()[:300]
            resp = requests.post(
                f"{str(creds['base_url']).rstrip('/')}/audio/voices",
                headers=self._headers(), json=payload,
                timeout=float(creds.get("timeout") or 120),
            )
            data_json = resp.json() if resp.content else {}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:300]}
        if resp.status_code >= 400 or not isinstance(data_json, dict) or not data_json.get("id"):
            return {"ok": False,
                    "error": self._error_message(resp.status_code, resp.content or b"", "")}
        voice = {
            "id": str(data_json["id"]),
            "name": str(name or "").strip() or f"我的音色 {len(store.load_voices()) + 1}",  # i18n: keep
            "model": str(creds.get("clone_model") or ""),
        }
        store.save_voice(voice)
        with self._lock:
            self._voice_cache.clear()
        return {"ok": True, "voice": voice,
                "duplicated": bool(data_json.get("duplicated"))}

    def preview(self, sample_text: str, audio: Any = "", text: str = "",
                voice: str = "") -> Dict[str, Any]:
        """Audition a voice clone before committing it to the library."""
        if self._resolve_provider() != "stepfun":
            return {"ok": False, "error": "试听需要 StepFun 作为语音服务"}  # i18n: keep
        sample = str(sample_text or "").strip()[:50] or "今天天气不错，我们去散步吧。"  # i18n: keep
        data = _decode_audio(audio) if isinstance(audio, str) else bytes(audio or b"")
        if not data:
            return {"ok": False, "error": "没有收到参考音频"}  # i18n: keep
        try:
            wav, duration = self._to_wav(data)
        except Exception as exc:
            return {"ok": False, "error": f"参考音频转换失败：{exc}"}  # i18n: keep
        if duration < 5.0:
            return {"ok": False, "error": f"参考音频只有 {duration:.1f} 秒，官方要求 5~18 秒"}
        creds = self._creds()
        try:
            file_id = self._upload(wav, "preview.wav")
            payload: Dict[str, Any] = {
                "model": creds.get("model") or "stepaudio-3-tts",
                "file_id": file_id,
                "sample_text": sample,
                "response_format": "wav",
            }
            if str(text or "").strip():
                payload["text"] = str(text).strip()[:300]
            if supports_instruction(creds.get("model") or ""):
                payload["instruction"] = self._instruction("normal")
            resp = requests.post(
                f"{str(creds['base_url']).rstrip('/')}/audio/voices/preview",
                headers=self._headers(), json=payload,
                timeout=float(creds.get("timeout") or 120),
            )
            data_json = resp.json() if resp.content else {}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:300]}
        if resp.status_code >= 400 or not isinstance(data_json, dict):
            return {"ok": False,
                    "error": self._error_message(resp.status_code, resp.content or b"", "")}
        audio_b64 = str(data_json.get("sample_audio") or "")
        raw = _decode_audio(audio_b64)
        if not raw:
            return {"ok": False, "error": "试听接口没有返回音频"}  # i18n: keep
        key = f"tts_preview_{hashlib.sha1(raw).hexdigest()[:16]}"
        try:
            url = self._store_clip(raw, key)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "url": url, "text": str(data_json.get("sample_text") or sample)}

    def _upload(self, data: bytes, filename: str) -> str:
        creds = self._creds()
        if not data:
            raise RuntimeError("音频为空")  # i18n: keep
        resp = requests.post(
            f"{str(creds['base_url']).rstrip('/')}/files",
            headers={"Authorization": f"Bearer {creds['api_key']}"},
            data={"purpose": "storage"},
            files={"file": (filename, data, "audio/wav")},
            timeout=float(creds.get("timeout") or 120),
        )
        if resp.status_code >= 400:
            raise RuntimeError(self._error_message(resp.status_code, resp.content or b"", ""))
        try:
            payload = resp.json()
        except Exception:
            raise RuntimeError("上传接口返回了非 JSON 响应")  # i18n: keep
        file_id = str((payload or {}).get("id") or "")
        if not file_id:
            raise RuntimeError("上传接口没有返回 file_id")  # i18n: keep
        return file_id

    # ------------------------------------------------------------------ audio
    def _to_wav(self, data: bytes) -> Tuple[bytes, float]:
        """Normalise any browser recording into a 24 kHz mono WAV.

        18 s is StepFun's upper bound for a reference clip, so the tail is cut
        rather than rejected (people rarely stop recording at exactly 18 s).
        """
        if not data:
            raise RuntimeError("音频为空")  # i18n: keep
        try:
            import imageio_ffmpeg  # noqa: F401
        except Exception:
            pass
        if not shutil.which("ffmpeg"):
            raise RuntimeError("本机没有 ffmpeg，无法转换录音")  # i18n: keep
        with tempfile.TemporaryDirectory(prefix="galgame-tts-") as tmp:
            src = Path(tmp) / f"input{_ext_of(data)}"
            dst = Path(tmp) / "out.wav"
            src.write_bytes(data)
            proc = subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
                 "-t", "18", "-ar", "24000", "-ac", "1", "-acodec", "pcm_s16le",
                 str(dst)],
                capture_output=True, text=True, timeout=120,
            )
            if proc.returncode != 0 or not dst.is_file():
                raise RuntimeError((proc.stderr or "ffmpeg 转换失败").strip()[:240])
            wav = dst.read_bytes()
        duration = self._wav_duration(wav)
        return wav, duration

    @staticmethod
    def _wav_duration(wav: bytes) -> float:
        try:
            import wave

            with wave.open(io.BytesIO(wav), "rb") as handle:
                frames = handle.getnframes()
                rate = handle.getframerate() or 24000
                return frames / float(rate) if rate else 0.0
        except Exception:
            return 0.0

    # ------------------------------------------------------------------ misc
    def test_line(self, voice: str = "") -> Dict[str, Any]:
        block = self._block()
        sample = str(block.get("test_text") or "主人，今天也一起看樱花吧，喵~")  # i18n: keep
        return self.speak(sample, "smile", voice or str(block.get("voice") or ""))


def wav_silence(seconds: float = 5.0) -> bytes:
    """A tiny helper used by tests / the panel to build a valid reference clip."""
    import wave

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(24000)
        handle.writeframes(b"\x00\x00" * int(24000 * max(0.1, seconds)))
    return buffer.getvalue()
