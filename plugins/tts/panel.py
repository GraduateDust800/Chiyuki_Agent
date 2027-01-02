"""Self-hosted control panel for the ``tts`` plugin.

Same idea as the QQ adapter's panel: a tiny FastAPI app in a daemon thread,
serving one hand-written page (no build step) plus a JSON API.  It can edit the
plugin config while preserving its comments, probe and switch a GPT-SoVITS
server, scan a local GPT-SoVITS install for weights/voices, and synthesize a
test line so a voice can be auditioned before it is used in chat.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("tts")

import copy
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

import requests

from src.logger import get_logger

from . import config_store, providers, voices as voicelib

log = get_logger("tts")

PANEL_DIR = Path(__file__).parent / "panel_dist"
INDEX_FILE = PANEL_DIR / "index.html"

# Provider names the panel knows how to render; anything else found in the
# config is still listed (order/status) and editable through the raw tab.
KNOWN_PROVIDERS = ("doubao_v3", "doubao", "deepseek", "stepfun", "gpt_sovits", "openai",
                   "openai_compatible", "local")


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


def _msg(resp: Any) -> str:
    """Pull the human-readable message out of a GPT-SoVITS JSON answer."""
    try:
        data = resp.json()
    except Exception:
        return (getattr(resp, "text", "") or "").strip()[:300]
    if not isinstance(data, dict):
        return str(data)[:300]
    message = data.get("message") or data.get("msg") or data.get("detail") or ""
    if not message and isinstance(data.get("Exception"), str):
        message = data["Exception"]
    return str(message or "")[:300]


def _scan_voices(root: str) -> Dict[str, Any]:
    """List weight files and reference clips under a local GPT-SoVITS dir.

    The server resolves these paths on *its own* filesystem, so the result is
    returned relative to ``root``: copy those strings into the panel when the
    server's working directory is that root (the normal ``cd GPT-SoVITS``
    launch).
    """
    base = Path(root).expanduser()
    if not base.is_dir():
        raise ValueError(_i18n_t("tts_panel_dir_missing", "目录不存在: {0}", str(base)))
    groups: Dict[str, list] = {"gpt": [], "sovits": [], "refs": []}
    patterns = {
        "gpt": ("GPT_weights*/*.ckpt", "GPT_weights*/*.pth"),
        "sovits": ("SoVITS_weights*/*.pth", "SoVITS_weights*/*.ckpt"),
        "refs": ("*.wav", "*.mp3", "*.flac", "*.ogg",
                 "ref_audio/*.wav", "ref_audio/*.mp3",
                 "audio/*.wav", "audio/*.mp3",
                 "参考音频/*.wav"),  # i18n: keep
    }
    seen: Dict[str, set] = {key: set() for key in groups}
    for key, globs in patterns.items():
        for pattern in globs:
            try:
                matches = sorted(base.glob(pattern))
            except Exception:
                continue
            for path in matches:
                if not path.is_file():
                    continue
                try:
                    rel = path.relative_to(base).as_posix()
                except ValueError:
                    continue
                if rel in seen[key]:
                    continue
                seen[key].add(rel)
                if len(groups[key]) < 500:
                    groups[key].append(rel)
    return groups


def build_app(plugin: Any, host: str = "127.0.0.1", port: int = 6702,
              audio_dir: Optional[Path] = None) -> Optional[Any]:
    """Build the FastAPI app (separated from the server for tests)."""
    try:
        from fastapi import FastAPI, Request
        from fastapi.responses import FileResponse, JSONResponse, Response
    except Exception as exc:  # pragma: no cover - optional dependency
        log.error(_i18n_t("tts_panel_deps_missing",
                          "语音合成面板启动失败（缺少 fastapi/uvicorn）: {0}",
                          str(exc)))
        return None

    # ``from __future__ import annotations`` stores route annotations as
    # strings resolved against *module* globals.  The FastAPI import above is
    # function-local (so the plugin still loads without fastapi), hence this
    # export -- without it ``request: Request`` is read as a query parameter.
    globals()["Request"] = Request

    audio_dir = Path(audio_dir) if audio_dir else (Path("data") / "plugin_data"
                                                   / "tts" / "panel_audio")
    audio_dir.mkdir(parents=True, exist_ok=True)
    app = FastAPI(title="Chiyuki TTS Panel", docs_url=None, redoc_url=None)

    def _cfg() -> Dict[str, Any]:
        return plugin._ensure_config()

    def _providers() -> Dict[str, Any]:
        return _cfg().get("providers") or {}

    def _app_config() -> Any:
        try:
            return plugin._app_config()
        except Exception:
            return None

    def _data_dir() -> Path:
        paths = getattr(plugin, "_paths", None) or {}
        root = paths.get("root")
        return Path(root) if root else (Path("data") / "plugin_data" / "tts")

    def _json_error(message: str, status: int = 400) -> Any:
        return JSONResponse({"success": False, "error": message},
                            status_code=status,
                            headers={"Cache-Control": "no-store"})

    def _provider_rows() -> list:
        providers_cfg = _providers()
        order = [str(name) for name in providers_cfg.get("order") or []]
        names = list(order)
        for name in KNOWN_PROVIDERS:
            if name not in names:
                names.append(name)
        for name in providers_cfg:
            if name not in ("order",) and name not in names:
                names.append(str(name))
        rows = []
        for name in names:
            item = providers_cfg.get(name) or {}
            if not isinstance(item, dict):
                item = {}
            rows.append({
                "name": name,
                "in_order": name in order,
                "enabled": bool(item.get("enabled", True)),
                "usable": providers._usable(name, item, _app_config()),
                "base_url": str(item.get("base_url") or ""),
                "ready": bool(item.get("ref_audio_path") if name == "gpt_sovits"
                              else True),
            })
        return rows

    @app.get("/")
    def index():
        if not INDEX_FILE.is_file():
            return _json_error(_i18n_t("tts_panel_not_built",
                                       "面板前端未构建: {0}", str(INDEX_FILE)), 503)
        return FileResponse(str(INDEX_FILE), media_type="text/html")

    @app.get("/api/overview")
    def overview(request: Request):
        cfg = _cfg()
        paths = plugin._paths or {}
        cache_dir = paths.get("cache")
        cache_files = 0
        cache_bytes = 0
        if cache_dir is not None and Path(cache_dir).is_dir():
            for path in Path(cache_dir).glob("*"):
                try:
                    if path.is_file():
                        cache_files += 1
                        cache_bytes += path.stat().st_size
                except OSError:
                    continue
        gpt = (_providers().get("gpt_sovits") or {})
        stepfun_cfg = (_providers().get("stepfun") or {})
        stepfun_creds = providers.stepfun_credentials(stepfun_cfg, _app_config())
        return {
            "success": True,
            "enabled": bool(cfg.get("enabled", True)),
            "debug": bool(cfg.get("debug", False)),
            "order": [str(name) for name in (_providers().get("order") or [])],
            "providers": _provider_rows(),
            "auto": bool((cfg.get("trigger") or {}).get("auto", False)),
            "web_button": bool((cfg.get("web") or {}).get("button", True)),
            "gpt_sovits": {
                "base_url": str(gpt.get("base_url") or ""),
                "ref_audio_path": str(gpt.get("ref_audio_path") or ""),
                "text_lang": str(gpt.get("text_lang") or ""),
                "prompt_lang": str(gpt.get("prompt_lang") or ""),
            },
            "stepfun": {
                "ready": bool(stepfun_creds.get("api_key")),
                "base_url": str(stepfun_creds.get("base_url") or ""),
                "model": str(stepfun_creds.get("model") or ""),
                "clone_model": str(stepfun_creds.get("clone_model") or ""),
                "voice": str(stepfun_cfg.get("voice") or ""),
                "cloned": len(voicelib.load_voices(_data_dir())),
            },
            "cache": {"files": cache_files, "bytes": cache_bytes},
            "data_dir": str(paths.get("root") or ""),
            "config_path": str(config_store.config_path()),
            "panel": {"host": host, "port": port,
                      "url": str(request.base_url).rstrip("/")},
            "python": __import__("sys").version.split()[0],
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    @app.get("/api/config")
    def get_config():
        return {"success": True, "config": _masked(config_store.read_effective())}

    @app.post("/api/config")
    async def set_config(request: Request):
        try:
            body = await request.json()
        except Exception:
            return _json_error(_i18n_t("tts_panel_bad_body", "无效的请求体"))
        updates = body.get("updates") if isinstance(body, dict) else None
        try:
            result = config_store.set_values(updates or {})
        except config_store.ConfigStoreError as exc:
            return _json_error(str(exc))
        except Exception as exc:
            return _json_error(str(exc), 500)
        return {"success": True, **result, "config": _masked(config_store.read_effective())}

    @app.get("/api/raw")
    def get_raw():
        try:
            return {"success": True, "text": config_store.read_raw()}
        except config_store.ConfigStoreError as exc:
            return _json_error(str(exc), 404)

    @app.post("/api/raw")
    async def set_raw(request: Request):
        try:
            body = await request.json()
        except Exception:
            return _json_error(_i18n_t("tts_panel_bad_body", "无效的请求体"))
        text = str((body or {}).get("text") or "")
        try:
            backup = config_store.backup()
            result = config_store.write_raw(text)
        except config_store.ConfigStoreError as exc:
            return _json_error(str(exc))
        return {"success": True, **result, "backup": backup}

    @app.post("/api/check")
    async def check(request: Request):
        """Probe a GPT-SoVITS server.

        ``GET /tts`` without parameters answers 400 with a JSON error, which is
        still proof that ``api_v2.py`` is alive -- there is no ``/health``.
        """
        try:
            body = await request.json()
        except Exception:
            body = {}
        base = _clean_base((body or {}).get("base_url")
                           or (_providers().get("gpt_sovits") or {}).get("base_url"))
        if not base:
            return _json_error(_i18n_t("tts_panel_no_base_url", "请先填写 Base URL"))
        started = time.monotonic()
        try:
            resp = requests.get(_join(base, "/tts"), timeout=float(
                (body or {}).get("timeout") or 5))
        except Exception as exc:
            return _json_error(_i18n_t("tts_panel_check_failed",
                                       "连接失败: {0}", str(exc)))
        elapsed = round((time.monotonic() - started) * 1000)
        text = (getattr(resp, "text", "") or "").strip()
        jsonish = text.startswith("{")
        ok = resp.status_code < 500 and jsonish
        return {
            "success": bool(ok),
            "status": resp.status_code,
            "ms": elapsed,
            "message": _msg(resp),
            "base_url": base,
        }

    @app.post("/api/gpt_sovits/weights")
    async def set_weights(request: Request):
        try:
            body = await request.json()
        except Exception:
            return _json_error(_i18n_t("tts_panel_bad_body", "无效的请求体"))
        body = body or {}
        kind = str(body.get("kind") or "gpt").lower()
        endpoint = ("/set_gpt_weights" if kind == "gpt" else "/set_sovits_weights")
        base = _clean_base(body.get("base_url")
                           or (_providers().get("gpt_sovits") or {}).get("base_url"))
        weight = str(body.get("path") or "").strip()
        if not base or not weight:
            return _json_error(_i18n_t("tts_panel_missing_params", "缺少 base_url 或权重路径"))
        try:
            resp = requests.get(_join(base, endpoint),
                                params={"weights_path": weight},
                                timeout=float(body.get("timeout") or 180))
        except Exception as exc:
            return _json_error(_i18n_t("tts_panel_switch_failed",
                                       "切换失败: {0}", str(exc)))
        message = _msg(resp)
        ok = resp.status_code < 400 and "success" in message.lower()
        if ok:
            # Remember the choice so the console shows it next time.
            key = ("gpt_weights" if kind == "gpt" else "sovits_weights")
            try:
                config_store.set_values({f"providers.gpt_sovits.{key}": weight})
            except Exception:
                pass
        return {"success": bool(ok), "status": resp.status_code,
                "message": message, "endpoint": endpoint, "path": weight}

    @app.post("/api/gpt_sovits/ref_audio")
    async def set_ref_audio(request: Request):
        try:
            body = await request.json()
        except Exception:
            return _json_error(_i18n_t("tts_panel_bad_body", "无效的请求体"))
        body = body or {}
        base = _clean_base(body.get("base_url")
                           or (_providers().get("gpt_sovits") or {}).get("base_url"))
        ref = str(body.get("path") or "").strip()
        if not base or not ref:
            return _json_error(_i18n_t("tts_panel_missing_params", "缺少 base_url 或权重路径"))
        try:
            resp = requests.get(_join(base, "/set_refer_audio"),
                                params={"refer_audio_path": ref},
                                timeout=float(body.get("timeout") or 60))
        except Exception as exc:
            return _json_error(_i18n_t("tts_panel_set_ref_failed",
                                       "设置参考音频失败: {0}", str(exc)))
        message = _msg(resp)
        ok = resp.status_code < 400 and "success" in message.lower()
        return {"success": bool(ok), "status": resp.status_code,
                "message": message, "path": ref}

    @app.get("/api/voices")
    def voices(dir: str = ""):
        try:
            groups = _scan_voices(dir)
        except ValueError as exc:
            return _json_error(str(exc))
        return {"success": True, "root": dir, **groups}

    # ---------------------------------------------------------------- stepfun
    # Official + cloned voices, and the two-step clone flow (preview, then keep).
    # The reference clip travels as a ``data:`` URL, the same shape the galgame
    # plugin's voice panel posts, so both UIs can share a recording helper.

    @app.get("/api/stepfun/voices")
    def stepfun_voices(refresh: int = 0):
        try:
            result = voicelib.catalog(_cfg(), _data_dir(), _app_config(),
                                      refresh=bool(refresh))
        except Exception as exc:
            return _json_error(str(exc), 502)
        return {"success": True, **result}

    def _reference(body: Dict[str, Any]) -> Any:
        audio = body.get("audio")
        if isinstance(audio, str) and len(audio) > 16 * 1024 * 1024:
            raise ValueError(_i18n_t("tts_panel_audio_too_big",
                                     "参考音频太大（上限约 12MB）"))
        return audio

    @app.post("/api/stepfun/preview")
    async def stepfun_preview(request: Request):
        try:
            body = await request.json()
        except Exception:
            return _json_error(_i18n_t("tts_panel_bad_body", "无效的请求体"))
        body = body if isinstance(body, dict) else {}
        try:
            audio = _reference(body)
        except ValueError as exc:
            return _json_error(str(exc), 413)
        result = voicelib.preview(
            _cfg(), audio, _app_config(),
            sample_text=str(body.get("sample_text") or ""),
            text=str(body.get("text") or ""),
            voice=str(body.get("voice") or ""))
        if not result.get("ok"):
            return _json_error(str(result.get("error") or "preview failed"), 502)
        raw = result.get("audio") or b""
        name = f"clone_preview_{int(time.time() * 1000)}.wav"
        try:
            (audio_dir / name).write_bytes(raw)
        except OSError as exc:
            return _json_error(str(exc), 500)
        return {"success": True, "url": f"/api/audio/{name}?t={int(time.time())}",
                "file": name, "duration": result.get("duration"),
                "text": result.get("text"), "bytes": len(raw)}

    @app.post("/api/stepfun/clone")
    async def stepfun_clone(request: Request):
        try:
            body = await request.json()
        except Exception:
            return _json_error(_i18n_t("tts_panel_bad_body", "无效的请求体"))
        body = body if isinstance(body, dict) else {}
        try:
            audio = _reference(body)
        except ValueError as exc:
            return _json_error(str(exc), 413)
        result = voicelib.clone(
            _cfg(), _data_dir(), str(body.get("name") or ""), audio,
            _app_config(), text=str(body.get("text") or ""))
        if not result.get("ok"):
            return _json_error(str(result.get("error") or "clone failed"), 502)
        return {"success": True, **result}

    @app.post("/api/stepfun/voice")
    async def stepfun_select(request: Request):
        """Remember which voice the chat pipeline should speak with."""
        try:
            body = await request.json()
        except Exception:
            return _json_error(_i18n_t("tts_panel_bad_body", "无效的请求体"))
        voice = str((body or {}).get("voice") or "").strip()
        try:
            config_store.set_values({"providers.stepfun.voice": voice})
        except config_store.ConfigStoreError as exc:
            return _json_error(str(exc))
        return {"success": True, "voice": voice}

    @app.post("/api/test")
    async def test_synthesis(request: Request):
        try:
            body = await request.json()
        except Exception:
            return _json_error(_i18n_t("tts_panel_bad_body", "无效的请求体"))
        body = body or {}
        text = str(body.get("text") or "").strip()
        if not text:
            return _json_error(_i18n_t("tts_panel_no_text", "请输入要试听的文字"))
        cfg = copy.deepcopy(_cfg())
        providers_cfg = cfg.setdefault("providers", {})
        chosen = str(body.get("provider") or "gpt_sovits").strip()
        overrides = body.get("overrides") or {}
        order = [str(name) for name in providers_cfg.get("order") or []]
        if chosen and chosen != "auto":
            providers_cfg["order"] = [chosen]
        elif not order:
            providers_cfg["order"] = ["gpt_sovits"]
        if chosen and chosen != "auto":
            pcfg = providers_cfg.setdefault(chosen, {})
            if isinstance(pcfg, dict) and isinstance(overrides, dict):
                pcfg.update(overrides)
            if isinstance(pcfg, dict):
                pcfg["enabled"] = True
        started = time.monotonic()
        try:
            path, used = providers.synthesize(
                cfg, text, audio_dir, _app_config(),
                out_name=f"test_{int(time.time() * 1000)}")
        except Exception as exc:
            return _json_error(_i18n_t("tts_panel_test_failed",
                                       "试听合成失败: {0}", str(exc)), 502)
        elapsed = round((time.monotonic() - started) * 1000)
        path = Path(path)
        return {
            "success": True,
            "url": f"/api/audio/{path.name}?t={int(time.time())}",
            "file": path.name,
            "provider": used,
            "ms": elapsed,
            "bytes": path.stat().st_size,
        }

    @app.get("/api/audio/{name}")
    def get_audio(name: str):
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", name or ""):
            return _json_error(_i18n_t("tts_panel_bad_name", "非法文件名"), 404)
        path = (audio_dir / name).resolve()
        try:
            path.relative_to(audio_dir.resolve())
        except ValueError:
            return _json_error(_i18n_t("tts_panel_bad_name", "非法文件名"), 404)
        if not path.is_file():
            return _json_error(_i18n_t("tts_panel_audio_missing", "音频文件不存在"), 404)
        import mimetypes
        media_type, _ = mimetypes.guess_type(str(path))
        return FileResponse(str(path), media_type=media_type or "audio/wav",
                            headers={"Cache-Control": "no-store"})

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    return app


def _masked(value: Any) -> Any:
    """Hide API keys from the panel's JSON (the raw tab still shows the file).

    A masked value never leaves the form unchanged, so a save only writes a
    key back when the admin actually typed a new one.
    """
    if isinstance(value, dict):
        masked = {}
        for key, item in value.items():
            if str(key) == "api_key" and isinstance(item, str) and item:
                masked[key] = "••••••"
            else:
                masked[key] = _masked(item)
        return masked
    if isinstance(value, list):
        return [_masked(item) for item in value]
    return value


def create_panel(plugin: Any, host: str = "127.0.0.1", port: int = 6702,
                 audio_dir: Optional[Path] = None) -> Optional[Any]:
    """Start the panel on a background thread; returns a handle or ``None``."""
    try:
        import uvicorn
    except Exception as exc:  # pragma: no cover - optional dependency
        log.error(_i18n_t("tts_panel_deps_missing",
                          "语音合成面板启动失败（缺少 fastapi/uvicorn）: {0}",
                          str(exc)))
        return None
    app = build_app(plugin, host=host, port=port, audio_dir=audio_dir)
    if app is None:
        return None

    server_config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(server_config)

    def _run():
        try:
            server.run()
        except Exception as exc:  # pragma: no cover - background thread
            log.info(_i18n_t("tts_panel_stopped", "语音合成面板已退出: {0}",
                             str(exc)))

    thread = threading.Thread(target=_run, name="tts-panel", daemon=True)
    thread.start()
    log.info(_i18n_t("tts_panel_started", "语音合成面板已启动: http://{0}:{1}",
                     host, port))
    return PanelHandle(server, thread)


class PanelHandle:
    """Handle for the panel thread (hot reload stops the old instance)."""

    def __init__(self, server: Any, thread: threading.Thread):
        self.server = server
        self.thread = thread

    def stop(self, timeout: float = 5.0) -> None:
        try:
            self.server.should_exit = True
        except Exception:
            pass
        try:
            self.thread.join(timeout)
        except Exception:
            pass
