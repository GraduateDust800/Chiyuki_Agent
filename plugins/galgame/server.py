"""The galgame's own HTTP frontend.

The plugin is self-contained: it serves a built Vue 3 SPA and a small JSON API
from its own port (``galgame.server.port``, default 8096) instead of mounting
inside the WebUI. That keeps the game an actual *game* — full screen, its own
audio session, its own save slots — and it can be opened in any browser/tablet
on the LAN.

Routes
------
``GET  /``                     the SPA (``plugins/galgame/static``)
``GET  /assets/audio/...``     the sound library (Blue Archive pack or synth)
``GET  /assets/generated/...`` cached AI illustrations
``GET  /api/bootstrap``        config + story + saves + settings + audio map
``GET  /api/story/{id}``       one story document
``POST /api/save``             write a slot
``POST /api/save/delete``      remove a slot
``POST /api/settings``         persist player preferences
``POST /api/free``             one free-talk turn (LLM)
``POST /api/refine``           expand a chosen option into the player's move
``POST /api/suggest``          a few player-side ideas for the current scene
``POST /api/replay``           archive the run that just ended ("场景回顾")
``GET  /api/replays``          archived runs of one story (summaries)
``GET  /api/replay/{s}/{id}``  one archived run (log + scenes)
``POST /api/autodraw``         request a background/sprite (non-blocking)
``GET  /api/autodraw/job/{k}`` poll one generation job
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("galgame")

import json
import socket
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

try:  # FastAPI is optional until the server actually starts
    from fastapi import Request as FastAPIRequest
except Exception:  # pragma: no cover - fastapi missing
    FastAPIRequest = Any  # type: ignore[assignment,misc]

from . import memory as memory_mod
from . import story as story_mod
from .audio import audio_manifest, ensure_audio
from .autodraw import EMOTION_PROMPTS
from .config import AUDIO_DIR, GENERATED_DIR, STATIC_DIR, TTS_DIR, normalise_language
from .store import (delete_replay, delete_save, generated_index, list_replays,
                    list_saves, live_scene, load_replay, load_save, load_settings,
                    pin_scene_assets, save_replay, save_settings, write_save)
from . import store

log = get_logger("galgame")


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def build_app(runtime) -> Any:
    """Build the FastAPI app around a :class:`GalgameRuntime`."""
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import HTMLResponse, JSONResponse
    from fastapi.staticfiles import StaticFiles

    app = FastAPI(title="Nekomiya Chiyuki · Galgame", docs_url=None, redoc_url=None)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    build_assets = STATIC_DIR / "app"
    if build_assets.is_dir():
        app.mount("/app", StaticFiles(directory=str(build_assets)), name="galgame-app")
    if AUDIO_DIR.is_dir():
        app.mount("/assets/audio", StaticFiles(directory=str(AUDIO_DIR)), name="galgame-audio")
    if GENERATED_DIR.is_dir():
        app.mount("/assets/generated", StaticFiles(directory=str(GENERATED_DIR)),
                  name="galgame-generated")
    if TTS_DIR.is_dir():
        app.mount("/assets/tts", StaticFiles(directory=str(TTS_DIR)),
                  name="galgame-tts")

    def _language(payload: Optional[dict] = None, key: str = "ui_language") -> str:
        stored = load_settings(runtime.config)
        value = (payload or {}).get(key) if isinstance(payload, dict) else None
        return normalise_language(value or stored.get(key), "zh" if key == "ui_language" else "ja")

    def _story_id(payload: Optional[dict] = None) -> str:
        wanted = ""
        if isinstance(payload, dict):
            wanted = str(payload.get("story_id") or "")
        return wanted or runtime.story_id()

    @app.get("/api/health")
    async def health():
        return {"ok": True, "plugin": "galgame", "story": runtime.story_id()}

    @app.get("/api/bootstrap")
    async def bootstrap():
        settings = load_settings(runtime.config)
        # The player's last played story, not the plugin's default one: the
        # page opens straight into that script, so its meta (does it offer
        # AI endings? which slots belong to it?) must be the one sent along.
        # Otherwise the first paint reports the *default* story and a save
        # loaded from another script briefly disagrees with the HUD.
        chosen = str(settings.get("story") or "").strip()
        story = runtime.story(chosen if chosen and runtime.find_story(chosen) else "")
        branch_cfg = runtime.config.get("branch") or {}
        suggest_cfg = branch_cfg.get("suggest") or {}
        return {
            "ok": True,
            "character": runtime.public_character(story.get("id")),
            "story": _story_meta(story),
            "stories": runtime.story_list(),
            "settings": settings,
            "saves": list_saves(str(story.get("id") or "")),
            "audio": audio_manifest(runtime.config),
            "autodraw": runtime.autodraw_status(),
            "gallery": generated_index()[:24],
            "llm": runtime.llm_status(),
            "tts": runtime.tts_status(),
            "branch": {
                "enabled": bool(branch_cfg.get("enabled", True)),
                "cg": bool(branch_cfg.get("cg", True)),
                "refine": {
                    "enabled": bool((branch_cfg.get("refine") or {}).get("enabled", True)),
                },
                "suggest": {
                    "enabled": bool(suggest_cfg.get("enabled", True)),
                    "count": max(2, min(4, int(suggest_cfg.get("count") or 3))),
                },
            },
        }

    @app.get("/api/story/{story_id}")
    async def get_story(story_id: str, language: str = ""):
        data = runtime.find_story(story_id)
        if not data:
            return JSONResponse({"ok": False, "error": "story not found"}, status_code=404)
        return {"ok": True, "story": runtime.localize_story(story_id, language), "meta": _story_meta(data),
                "character": runtime.public_character(story_id)}

    @app.get("/api/saves")
    async def get_saves(story_id: str = ""):
        target = str(story_id or "").strip() or runtime.story_id()
        return {"ok": True, "story_id": target, "saves": list_saves(target)}

    @app.post("/api/save")
    async def post_save(request: FastAPIRequest):
        payload = await request.json()
        slot = str(payload.get("slot") or "auto")
        state = payload.get("state") or {}
        if not isinstance(state, dict):
            return JSONResponse({"ok": False, "error": "state must be an object"},
                                status_code=400)
        target = _story_id({"story_id": payload.get("story_id") or state.get("story_id")})
        # A save owns its pictures: pin them out of the trimmer's way first, so
        # the slot still opens after the image cache has rolled over.
        try:
            state = pin_scene_assets(state)
        except Exception as exc:  # pinning is best effort, never blocks a save
            log.warning("固定存档图片失败: %s", exc)  # i18n: keep
        ok = write_save(slot, state, target)
        return {"ok": ok, "story_id": target, "saves": list_saves(target)}

    @app.post("/api/save/load")
    async def post_load(request: FastAPIRequest):
        payload = await request.json()
        target = _story_id(payload)
        data = load_save(str(payload.get("slot") or "auto"), target)
        if data is None:
            return JSONResponse({"ok": False, "error": "empty slot"}, status_code=404)
        return {"ok": True, "save": live_scene(data)}

    @app.post("/api/save/delete")
    async def post_delete(request: FastAPIRequest):
        payload = await request.json()
        target = _story_id(payload)
        ok = delete_save(str(payload.get("slot") or ""), target)
        return {"ok": ok, "story_id": target, "saves": list_saves(target)}

    @app.post("/api/settings")
    async def post_settings(request: FastAPIRequest):
        payload = await request.json()
        patch = payload.get("patch") if isinstance(payload, dict) else None
        return {"ok": True, "settings": save_settings(patch or {})}

    @app.post("/api/free")
    async def post_free(request: FastAPIRequest):
        payload = await request.json()
        node_id = str(payload.get("node_id") or "")
        node = runtime.story_node(_story_id(payload), node_id) or {
            "type": "free", "text": "", "prompt": "", "emotion": "normal",
        }
        history = payload.get("history") or []
        if not isinstance(history, list):
            history = []
        result = runtime.talk(node, history, str(payload.get("text") or ""),
                              _story_id(payload), language=_language(payload))
        return {"ok": True, **result}

    @app.post("/api/branch")
    async def post_branch(request: FastAPIRequest):
        payload = await request.json()
        history = payload.get("history") or []
        if not isinstance(history, list):
            history = []
        try:
            affection = int(payload.get("affection") or 0)
        except (TypeError, ValueError):
            affection = 0
        result = runtime.branch(
            _story_id(payload),
            str(payload.get("node_id") or ""),
            str(payload.get("text") or ""),
            history,
            affection,
            str(payload.get("bg") or ""),
            str(payload.get("bg_prompt") or ""),
            ending_request=bool(payload.get("ending")),
            base_cg=bool(payload.get("cg")),
            since_cg=_as_int(payload.get("since_cg")),
            language=_language(payload),
        )
        if not result.get("ok", True):
            return JSONResponse({"ok": False, "error": result.get("error") or "branch failed"},
                                status_code=400)
        return {"ok": True, **result}

    @app.post("/api/refine")
    async def post_refine(request: FastAPIRequest):
        """Expand the option the player picked into what they actually do."""
        payload = await request.json()
        history = payload.get("history") or []
        if not isinstance(history, list):
            history = []
        try:
            affection = int(payload.get("affection") or 0)
        except (TypeError, ValueError):
            affection = 0
        result = runtime.refine(
            _story_id(payload),
            str(payload.get("node_id") or ""),
            str(payload.get("text") or ""),
            history,
            affection,
            str(payload.get("tone") or ""),
            str(payload.get("bg_prompt") or ""),
            language=_language(payload),
        )
        return {"ok": True, **result}

    @app.post("/api/branch/clear")
    async def post_branch_clear(request: FastAPIRequest):
        payload = await request.json()
        story_id = _story_id(payload)
        return {"ok": runtime.clear_branch(story_id), "story_id": story_id}

    @app.post("/api/suggest")
    async def post_suggest(request: FastAPIRequest):
        """A few player-side ideas for the current scene (free input helper)."""
        payload = await request.json()
        history = payload.get("history") or []
        if not isinstance(history, list):
            history = []
        avoid = payload.get("avoid") or []
        if not isinstance(avoid, list):
            avoid = []
        try:
            affection = int(payload.get("affection") or 0)
        except (TypeError, ValueError):
            affection = 0
        result = runtime.suggest(
            _story_id(payload),
            str(payload.get("node_id") or ""),
            history,
            affection,
            [str(item) for item in avoid if str(item).strip()],
            str(payload.get("bg_prompt") or ""),
            language=_language(payload),
        )
        return {"ok": True, **result}

    # --------------------------------------------------------------- TTS
    @app.get("/api/tts/status")
    async def tts_status():
        return {"ok": True, **runtime.tts_status()}

    @app.get("/api/tts/voices")
    async def tts_voices(refresh: int = 0):
        result = runtime.tts_voices(refresh=bool(refresh))
        return {"ok": True, **result}

    @app.post("/api/tts/speak")
    async def tts_speak(request: FastAPIRequest):
        payload = await request.json()
        result = runtime.speak(
            str(payload.get("text") or ""),
            str(payload.get("emotion") or "normal"),
            str(payload.get("voice") or ""),
            _story_id(payload),
            instruction=str(payload.get("instruction") or ""),
            language=_language(payload, "tts_language"),
        )
        return {"ok": bool(result.get("ok")), **result}

    @app.post("/api/tts/voice")
    async def tts_voice(request: FastAPIRequest):
        payload = await request.json()
        settings = store.save_settings({"tts_voice": str(payload.get("voice") or "")})
        return {"ok": True, "settings": settings}

    @app.post("/api/tts/clone")
    async def tts_clone(request: FastAPIRequest):
        payload = await request.json()
        audio = str(payload.get("audio") or "")
        if len(audio) > 16 * 1024 * 1024:
            return JSONResponse({"ok": False, "error": "参考音频太大（上限约 12MB）"},  # i18n: keep
                                status_code=413)
        result = runtime.clone_voice(str(payload.get("name") or ""), audio,
                                     str(payload.get("text") or ""))
        return {"ok": bool(result.get("ok")), **result}

    @app.post("/api/tts/preview")
    async def tts_preview(request: FastAPIRequest):
        payload = await request.json()
        audio = str(payload.get("audio") or "")
        if len(audio) > 16 * 1024 * 1024:
            return JSONResponse({"ok": False, "error": "参考音频太大（上限约 12MB）"},  # i18n: keep
                                status_code=413)
        result = runtime.preview_voice(str(payload.get("sample_text") or ""), audio,
                                       str(payload.get("text") or ""),
                                       str(payload.get("voice") or ""),
                                       language=_language(payload, "tts_language"))
        return {"ok": bool(result.get("ok")), **result}

    @app.post("/api/autodraw")
    async def post_autodraw(request: FastAPIRequest):
        payload = await request.json()
        kind = str(payload.get("kind") or "bg").lower()
        prompt = str(payload.get("prompt") or "").strip()
        emotion = str(payload.get("emotion") or "").strip().lower()
        story_id = str(payload.get("story_id") or "").strip()
        if kind.startswith("sprite"):
            prompt = runtime.sprite_prompt(emotion or "normal", story_id) if emotion else prompt
            kind = "sprite"
        return {"ok": True,
                **runtime.request_draw(kind, prompt, str(payload.get("scene") or ""),
                                       story_id=story_id, emotion=emotion)}

    @app.get("/api/autodraw/job/{key}")
    async def get_job(key: str):
        job = runtime.draw_job(key)
        if job is None:
            return JSONResponse({"ok": False, "error": "unknown job"}, status_code=404)
        return {"ok": True, "job": job}

    @app.get("/api/autodraw/status")
    async def get_autodraw_status():
        return {"ok": True, **runtime.autodraw_status()}

    @app.get("/api/gallery")
    async def get_gallery():
        return {"ok": True, "items": generated_index()}

    # ------------------------------------------------- finished runs (回顾)
    @app.post("/api/replay")
    async def post_replay(request: FastAPIRequest):
        """Archive the run that just reached its ending ("场景回顾")."""
        payload = await request.json()
        run = payload.get("run") if isinstance(payload, dict) else None
        if not isinstance(run, dict):
            return JSONResponse({"ok": False, "error": "run must be an object"},  # i18n: keep
                                status_code=400)
        target = _story_id({"story_id": payload.get("story_id") or run.get("story_id")})
        cfg = runtime.config.get("replay") or {}
        if not bool(cfg.get("enabled", True)):
            return {"ok": False, "disabled": True, "replays": list_replays(target)}
        run.setdefault("story_title", runtime.story(target).get("title"))
        run.setdefault("character", runtime.public_character(target).get("display_name"))
        if not str(run.get("summary") or "").strip():
            # The rolling 前情提要 doubles as the run's caption.
            run["summary"] = memory_mod.summary_of(target)
        summary = save_replay(target, run, max_keep=_as_int(cfg.get("max_keep")) or 30)
        if not summary:
            return JSONResponse({"ok": False, "error": "empty run"}, status_code=400)  # i18n: keep
        return {"ok": True, "replay": summary, "replays": list_replays(target)}

    @app.get("/api/replays")
    async def get_replays(story_id: str = ""):
        target = str(story_id or "").strip() or runtime.story_id()
        return {"ok": True, "story_id": target, "replays": list_replays(target)}

    @app.get("/api/replay/{story_id}/{replay_id}")
    async def get_replay(story_id: str, replay_id: str):
        data = load_replay(story_id, replay_id)
        if data is None:
            return JSONResponse({"ok": False, "error": "replay not found"},  # i18n: keep
                                status_code=404)
        return {"ok": True, "replay": data}

    @app.post("/api/replay/delete")
    async def post_replay_delete(request: FastAPIRequest):
        payload = await request.json()
        target = _story_id(payload)
        ok = delete_replay(target, str(payload.get("id") or ""))
        return {"ok": ok, "story_id": target, "replays": list_replays(target)}

    @app.get("/", response_class=HTMLResponse)
    async def index():
        index_path = STATIC_DIR / "index.html"
        if index_path.is_file():
            return HTMLResponse(index_path.read_text(encoding="utf-8"))
        return HTMLResponse(_MISSING_BUILD_HTML, status_code=200)

    return app


def _story_meta(story: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": story.get("id"),
        "title": story.get("title"),
        "subtitle": story.get("subtitle"),
        "start": story.get("start"),
        "affection_max": story.get("affection_max"),
        "node_count": len(story.get("nodes") or {}),
        "warnings": story.get("warnings") or [],
        "character": (story.get("character") or {}).get("name") or "",
        "tagline": (story.get("character") or {}).get("tagline") or "",
        "ending": story.get("ending") or {},
    }


_MISSING_BUILD_HTML = (  # i18n: keep
    """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>Galgame · 前端未构建</title>
<style>
 body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
      background:#0b1020;color:#e8e3f5;font-family:system-ui,sans-serif}
 .card{max-width:560px;padding:32px 36px;border-radius:18px;background:#151a2e;
       box-shadow:0 20px 60px rgba(0,0,0,.45);line-height:1.7}
 code{background:#0b1020;padding:2px 6px;border-radius:6px;color:#ffd9a0}
</style></head><body><div class="card">
<h2>前端还没构建喵~</h2>
<p>先在 <code>plugins/galgame/frontend</code> 里执行：</p>
<p><code>npm install &amp;&amp; npm run build</code></p>
<p>构建产物会写到 <code>plugins/galgame/static</code>，刷新本页即可开始游戏。</p>
</div></body></html>
    """
)


def port_is_free(host: str, port: int) -> bool:
    """True when ``host:port`` can be bound right now."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        probe.bind((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def first_free_port(host: str, port: int, span: int = 20) -> int:
    """Return ``port`` or the next free one, so a busy plugin port never kills the game."""
    for candidate in range(int(port), int(port) + max(1, span)):
        if port_is_free(host, candidate):
            return candidate
    return int(port)


class GalgameServer:
    """Run the FastAPI app in a daemon thread (uvicorn, no reload)."""

    def __init__(self, runtime, host: str = "0.0.0.0", port: int = 8096):
        self.runtime = runtime
        self.host = host
        self.port = int(port)
        self._server = None
        self._thread: Optional[threading.Thread] = None
        self._app = None

    @property
    def url(self) -> str:
        shown = self.host if self.host not in ("0.0.0.0", "::") else "127.0.0.1"
        return f"http://{shown}:{self.port}/"

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return True
        try:
            import uvicorn
        except Exception as exc:  # pragma: no cover - optional dependency
            log.warning("galgame 前端需要 fastapi + uvicorn：%s", exc)  # i18n: keep
            return False

        try:
            self._app = build_app(self.runtime)
        except Exception as exc:
            log.error("galgame 前端构建失败：%s", exc)  # i18n: keep
            return False

        wanted = self.port
        free = first_free_port(self.host, wanted)
        if free != wanted:
            log.warning(_i18n_t("galgame_53250308e6", "端口 {0} 已被占用，改用 {1}", (wanted), (free)))
            self.port = free

        config = uvicorn.Config(
            self._app, host=self.host, port=self.port,
            log_level="warning", access_log=False, lifespan="on",
        )
        self._server = uvicorn.Server(config)

        def _run():
            try:
                import asyncio

                asyncio.run(self._server.serve())
            except Exception as exc:  # pragma: no cover - socket conflicts
                log.error("galgame 前端退出：%s", exc)  # i18n: keep

        self._thread = threading.Thread(target=_run, name="galgame-server", daemon=True)
        self._thread.start()
        log.info("galgame 前端已启动: %s", self.url)  # i18n: keep
        return True

    def stop(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            server.should_exit = True
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=3.0)


def ensure_frontend_ready() -> Dict[str, Any]:
    """Small helper used by the CLI command and startup log."""
    index = STATIC_DIR / "index.html"
    return {
        "built": index.is_file(),
        "static_dir": str(STATIC_DIR),
        "audio": ensure_audio(),
    }
