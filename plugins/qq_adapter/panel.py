"""Self-hosted HTTP + static server for the QQ control panel.

Runs a small FastAPI app in a daemon thread alongside the adapter. Serves the
Vite-built Vue SPA from ``panel_dist`` and a JSON API for chats, planner
decisions, QQ tools and global plugins.
"""
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")
import threading
from pathlib import Path
from typing import Any, Optional

from . import avatars, decisions, panel_data
from .i18n import tr

from src.logger import get_logger

log = get_logger("qq_adapter")

PANEL_DIST = Path(__file__).parent / "panel_dist"


def _decode_voice_container(path: Path, suffix: str) -> Optional[bytes]:
    """Turn a stored AMR/SILK voice file into WAV bytes (best effort).

    Voice messages persisted before the adapter learned to decode them are
    still on disk in their raw container, which browsers cannot play. The
    panel decodes them on request so old history stays playable.
    """
    try:
        data = path.read_bytes()
    except Exception:
        return None
    try:
        if suffix == ".silk":
            from plugins.voice_recognition.asr import decode_silk_to_wav
            return decode_silk_to_wav(data)
        from plugins.voice_recognition.asr import decode_amr_to_wav
        return decode_amr_to_wav(data)
    except Exception as exc:
        log.debug(_i18n_t("qq_adapter_9e3509fd5d", "面板语音转码失败 %s: %s"), path.name, exc)
        return None


def create_panel(adapter: Any, plugin_manager: Optional[Any] = None,
                 host: str = "127.0.0.1", port: int = 6701,
                 locked_plugins: Optional[list] = None) -> Optional[threading.Thread]:
    """Start the panel server on a background thread. Returns the thread."""
    try:
        import uvicorn
        from fastapi import FastAPI, Request
        from fastapi.responses import JSONResponse, Response
        from fastapi.staticfiles import StaticFiles
    except Exception as exc:  # pragma: no cover - optional dependency
        log.error(_i18n_t("qq_adapter_602680f538", "面板启动失败（缺少依赖 fastapi/uvicorn）: {0}", (exc)))
        return None

    app = FastAPI(title="Chiyuki QQ Panel")
    locked = {str(n) for n in (locked_plugins or [])}

    def current_adapter() -> Any:
        return adapter() if callable(adapter) else adapter

    def _panel_cfg() -> Any:
        cur = current_adapter()
        cfg = getattr(cur, "config", None) if cur is not None else None
        return (cfg or {}).get("panel", {}) or {}

    def _avatars_enabled() -> bool:
        return bool(_panel_cfg().get("avatars", True))

    def _mention_names() -> dict:
        """Live QQ id -> name cache from the running adapter, if any."""
        cur = current_adapter()
        if cur is None or not hasattr(cur, "mention_names"):
            return {}
        try:
            return cur.mention_names()
        except Exception:
            return {}

    def _planner_info() -> Any:
        """Expose the reply-necessity / planner switches to the panel UI."""
        cur = current_adapter()
        cfg = getattr(cur, "config", None) if cur is not None else None
        cfg = cfg or {}
        trigger = cfg.get("trigger", {}) or {}
        necessity = trigger.get("reply_necessity", {}) or {}
        decision = cfg.get("decision", {}) or {}
        return {
            "enabled": bool(cur is not None),
            "score_enabled": bool(necessity.get("enabled", True)),
            "threshold": int(necessity.get("threshold", 80) or 80),
            "llm_enabled": bool(decision.get("enabled", False)),
            "wait_enabled": bool((decision.get("wait") or {}).get("enabled", False)),
            "require_trigger_in_group": bool(trigger.get("require_trigger_in_group", False)),
            "respond_to_private": bool(trigger.get("respond_to_private", True)),
        }

    @app.get("/api/avatar")
    def get_avatar(kind: str = "user", id: str = "", size: int = 100, refresh: int = 0):
        """Proxy a QQ group/user avatar, cached on disk.

        Runs as a sync endpoint so the blocking HTTP fetch happens on FastAPI's
        threadpool instead of the event loop. Falls back to initials in the UI
        whenever no avatar can be resolved.
        """
        if not _avatars_enabled():
            return JSONResponse({"success": False, "error": tr("qq_panel_avatar_disabled",
                                                   "头像功能已关闭")},
                                status_code=404, headers={"Cache-Control": "no-store"})
        result = avatars.get_avatar(
            kind, id, size=size,
            template=str(_panel_cfg().get("avatar_url_template") or ""),
            refresh=bool(refresh),
        )
        if result is None:
            return JSONResponse({"success": False, "error": tr("qq_panel_avatar_unavailable",
                                                   "头像不可用")},
                                status_code=404, headers={"Cache-Control": "public, max-age=60"})
        data, content_type = result
        return Response(content=data, media_type=content_type,
                        headers={"Cache-Control": "public, max-age=604800"})

    @app.get("/api/media")
    def get_media(name: str = ""):
        """Serve a persisted chat media file (image / sticker / file)."""
        path = panel_data.find_media(name)
        if path is None:
            return JSONResponse({"success": False, "error": tr("qq_panel_file_not_found",
                                                   "文件不存在")},
                                status_code=404, headers={"Cache-Control": "no-store"})
        # Voice bubbles recorded before AMR/SILK decoding existed are stored in
        # the raw container, which no browser can play. Decode on the fly so old
        # history plays too instead of the player silently disappearing.
        suffix = path.suffix.lower()
        if suffix in (".amr", ".silk"):
            decoded = _decode_voice_container(path, suffix)
            if decoded is not None:
                return Response(content=decoded, media_type="audio/wav",
                                headers={"Cache-Control": "public, max-age=604800"})
        import mimetypes
        content_type, _ = mimetypes.guess_type(str(path))
        try:
            data = path.read_bytes()
        except Exception:
            return JSONResponse({"success": False, "error": tr("qq_panel_read_failed", "读取失败")},
                                status_code=500)
        return Response(content=data, media_type=content_type or "application/octet-stream",
                        headers={"Cache-Control": "public, max-age=604800"})

    @app.get("/api/status")
    def get_status():
        cur = current_adapter()
        status = cur.status() if cur is not None else {}
        status["planner"] = _planner_info()
        return {"status": status, "chats": len(panel_data.list_chats())}

    @app.get("/api/chats")
    def get_chats():
        return {"chats": panel_data.list_chats()}

    @app.get("/api/chat")
    def get_chat(key: str):
        chat = panel_data.get_chat(key, extra_names=_mention_names())
        if chat is None:
            return {"success": False, "error": tr("qq_panel_chat_not_found",
                                                            "QQ chat not found")}
        chat["decisions"] = decisions.for_key(key, limit=200)
        chat["planner"] = _planner_info()
        return {"success": True, **chat}

    @app.delete("/api/chat")
    def delete_chat(key: str):
        if not key:
            return {"success": False, "error": tr("qq_panel_missing_key", "缺少 key")}
        cur = current_adapter()
        if cur is not None and hasattr(cur, "delete_chat"):
            cur.delete_chat(key)
            return {"success": True}
        ok = panel_data.delete_chat(key)
        return {"success": ok, "error": None if ok else tr(
            "qq_panel_chat_not_found", "QQ chat not found")}

    @app.get("/api/decisions")
    def get_decisions(limit: int = 100):
        return {"decisions": decisions.recent(limit)}

    @app.post("/api/decisions/clear")
    async def clear_decisions():
        decisions.clear()
        return {"success": True}

    @app.get("/api/tools")
    def get_tools():
        cur = current_adapter()
        return {"tools": cur.tool_states() if cur is not None else []}

    @app.post("/api/tools")
    async def set_tool(request: Request):
        body = await request.json()
        cur = current_adapter()
        if cur is None:
            return {"success": False, "error": tr("qq_panel_adapter_not_running",
                                                            "adapter 未运行")}
        if "disabled" in body and isinstance(body["disabled"], list):
            tools = cur.set_disabled_tools([str(x) for x in body["disabled"]])
        elif "name" in body:
            name = str(body["name"])
            disabled = {t["name"] for t in cur.tool_states() if not t["enabled"]}
            if bool(body.get("enabled")):
                disabled.discard(name)
            else:
                disabled.add(name)
            tools = cur.set_disabled_tools(sorted(disabled))
        else:
            return {"success": False, "error": tr("qq_panel_missing_params", "缺少参数")}
        return {"success": True, "tools": tools}

    @app.get("/api/plugins")
    def get_plugins():
        if plugin_manager is None:
            return {"plugins": []}
        plugins = plugin_manager.list_plugin_states()
        for plugin in plugins:
            plugin["locked"] = plugin["name"] in locked
        return {"plugins": plugins}

    @app.post("/api/plugins")
    async def set_plugin(request: Request):
        if plugin_manager is None:
            return {"success": False, "error": tr("qq_panel_manager_unavailable",
                                                          "plugin_manager 不可用")}
        body = await request.json()
        name = str(body.get("name") or "")
        if not name:
            return {"success": False, "error": tr("qq_panel_missing_plugin_name",
                                                            "缺少插件名")}
        if name in locked and not bool(body.get("enabled")):
            return {"success": False, "error": tr("qq_panel_plugin_locked",
                                         "插件 {name} 受保护，不能禁用", name=name)}
        result = plugin_manager.set_plugin_enabled(name, bool(body.get("enabled")))
        plugins = plugin_manager.list_plugin_states()
        for plugin in plugins:
            plugin["locked"] = plugin["name"] in locked
        return {"success": result.get("ok", False), "error": result.get("error"), "plugins": plugins}

    def _companion_plugin():
        if plugin_manager is None:
            return None
        return next((p for p in plugin_manager.plugins
                     if getattr(p, "name", "") == "waifu_mode"), None)

    @app.get("/api/companion")
    def get_companion():
        plugin = _companion_plugin()
        if plugin is None:
            return {"success": False, "error": _i18n_t("qq_adapter_24885826e0", "陪伴模式插件未加载")}
        return plugin.panel_state()

    @app.post("/api/companion")
    async def save_companion(request: Request):
        plugin = _companion_plugin()
        if plugin is None:
            return {"success": False, "error": _i18n_t("qq_adapter_24885826e0", "陪伴模式插件未加载")}
        try:
            body = await request.json()
            return plugin.save_settings(body.get("settings") or {})
        except ValueError as exc:
            return {"success": False, "error": str(exc)}

    @app.post("/api/companion/trigger")
    async def trigger_companion(request: Request):
        plugin = _companion_plugin()
        if plugin is None:
            return {"success": False, "error": _i18n_t("qq_adapter_24885826e0", "陪伴模式插件未加载")}
        body = await request.json()
        return plugin.trigger_now(str(body.get("key") or ""), str(body.get("text") or ""),
                                  str(body.get("instruction") or ""))

    if PANEL_DIST.is_dir():
        app.mount("/", StaticFiles(directory=str(PANEL_DIST), html=True), name="panel")
    else:
        @app.get("/")
        async def missing_build():
            return JSONResponse({
                "error": tr("qq_panel_not_built", "面板前端未构建"),
                "hint": tr("qq_panel_build_hint",
                           "在 plugins/qq_adapter/panel 下运行 npm install && npm run build"),
                "api": ["/api/status", "/api/chats", "/api/decisions", "/api/tools", "/api/plugins"],
            })

    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)

    def _run():
        try:
            server.run()
        except Exception as exc:  # pragma: no cover - background thread
            log.info(_i18n_t("qq_adapter_bee2d002e8", "面板服务退出: {0}", (exc)))

    thread = threading.Thread(target=_run, name="qq-panel", daemon=True)
    thread.start()
    log.info(_i18n_t("qq_adapter_7011d89e5c", "面板已启动: http://{0}:{1}", (host), (port)))
    return PanelHandle(server, thread)


class PanelHandle:
    """Handle for the panel server thread.

    Hot reload creates a fresh plugin instance while the old one is unloaded;
    without shutting the previous uvicorn server down the new instance cannot
    bind the port and the panel would silently keep serving the old code.
    """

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

