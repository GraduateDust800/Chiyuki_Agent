"""Management WebUI + file server for the sticker library."""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("stickers")

import threading
from pathlib import Path
from typing import Any, Callable, Dict, List
from urllib.parse import quote

from . import store
from .config import FILES_DIR

from src.logger import get_logger

log = get_logger("stickers")

STATIC_DIR = Path(__file__).parent / "static"


def base_url(cfg: Dict[str, Any]) -> str:
    server = cfg.get("server", {}) or {}
    public = str(server.get("public_base_url") or "").strip()
    if public:
        return public.rstrip("/")
    host = str(server.get("host") or "").strip()
    if host in ("", "0.0.0.0", "::"):
        host = "127.0.0.1"
    port = int(server.get("port", 8091) or 8091)
    return f"http://{host}:{port}"


def sticker_url(cfg: Dict[str, Any], record: Dict[str, Any]) -> str:
    filename = str(record.get("file") or "")
    url = f"{base_url(cfg)}/s/{quote(filename)}"
    token = str((cfg.get("server") or {}).get("token") or "")
    if token:
        url = f"{url}?token={quote(token)}"
    return url


def _serialize(cfg: Dict[str, Any], record: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(record)
    data["url"] = sticker_url(cfg, record) if record.get("file") else ""
    if store.local_path(record) is None:
        data["file"] = ""
    return data


def start_server(get_cfg: Callable[[], Dict[str, Any]], host: str, port: int) -> bool:
    try:
        from fastapi import Body, FastAPI, File, HTTPException, Query, UploadFile
        from fastapi.responses import FileResponse, HTMLResponse
        import uvicorn
    except Exception as exc:  # pragma: no cover
        log.warning(_i18n_t("stickers_b0cec8d11b", "缺少依赖，管理服务未启动: {0}", (exc)))
        return False

    app = FastAPI(title="Chiyuki Stickers")

    def _token_ok(cfg: Dict[str, Any], token: str) -> bool:
        expected = str((cfg.get("server") or {}).get("token") or "")
        return (not expected) or token == expected

    @app.get("/s/{filename}")
    async def serve_sticker(filename: str, token: str = ""):
        cfg = get_cfg()
        if not _token_ok(cfg, token):
            raise HTTPException(status_code=403, detail="invalid token")
        path = (FILES_DIR / Path(filename).name).resolve()
        if not path.is_file() or FILES_DIR.resolve() not in path.parents:
            raise HTTPException(status_code=404, detail="not found")
        return FileResponse(str(path))

    @app.get("/", response_class=HTMLResponse)
    async def index():
        page = STATIC_DIR / "index.html"
        if page.is_file():
            return page.read_text(encoding="utf-8")
        return "<html><body><h3>Stickers</h3><p>management page missing</p></body></html>"

    @app.get("/api/stickers")
    async def api_list(query: str = "", limit: int = Query(0, ge=0),
                       kept_only: bool = False):
        cfg = get_cfg()
        if query:
            records = store.find(query, limit, kept_only=kept_only)
        else:
            records = store.list_kept() if kept_only else store.list_all()
        records = sorted(records, key=lambda r: r.get("created_at") or "", reverse=True)
        if limit:
            records = records[:limit]
        return {
            "count": store.count(),
            "kept_count": store.count_kept(),
            "items": [_serialize(cfg, r) for r in records],
        }

    @app.get("/api/stickers/{item_id}")
    async def api_get(item_id: str):
        cfg = get_cfg()
        record = store.get(item_id)
        if not record:
            raise HTTPException(status_code=404, detail="not found")
        return _serialize(cfg, record)

    @app.post("/api/stickers/{item_id}")
    async def api_update(item_id: str, payload: Dict[str, Any] = Body(default={})):
        emotions = payload.get("emotions")
        ok = store.update(
            item_id,
            name=payload.get("name"),
            description=payload.get("description"),
            emotions=emotions if isinstance(emotions, list) else None,
        )
        if not ok:
            raise HTTPException(status_code=404, detail="not found")
        return {"success": True, "item": _serialize(get_cfg(), store.get(item_id))}

    @app.delete("/api/stickers/{item_id}")
    async def api_delete(item_id: str):
        if not store.delete(item_id):
            raise HTTPException(status_code=404, detail="not found")
        return {"success": True}

    @app.post("/api/stickers/{item_id}/keep")
    async def api_keep(item_id: str):
        if not store.set_kept(item_id, True):
            raise HTTPException(status_code=404, detail="not found")
        return {"success": True, "item": _serialize(get_cfg(), store.get(item_id))}

    @app.post("/api/stickers/{item_id}/forget")
    async def api_forget(item_id: str):
        if not store.forget(item_id):
            raise HTTPException(status_code=404, detail="not found")
        return {"success": True, "item": _serialize(get_cfg(), store.get(item_id))}

    @app.post("/api/stickers/{item_id}/ban")
    async def api_ban(item_id: str):
        if not store.set_banned(item_id, True):
            raise HTTPException(status_code=404, detail="not found")
        return {"success": True, "item": _serialize(get_cfg(), store.get(item_id))}

    @app.post("/api/upload")
    async def api_upload(file: UploadFile = File(...)):
        data = await file.read()
        cfg = get_cfg()
        auto = cfg.get("auto_steal", {}) or {}
        record, status = store.add_bytes(
            data,
            name=file.filename or "",
            source="upload",
            allowed_ext=auto.get("allowed_ext"),
            max_items=int(auto.get("max_items", 0) or 0),
            max_bytes=int(auto.get("max_bytes", 0) or 0),
        )
        return {"success": status == "added", "status": status,
                "item": _serialize(cfg, record) if record else None}

    def _run():
        try:
            uvicorn.run(app, host=host, port=port, log_level="warning")
        except Exception as exc:  # pragma: no cover
            log.error(_i18n_t("stickers_548fff8d30", "管理服务异常: {0}", (exc)))

    threading.Thread(target=_run, name="stickers-http", daemon=True).start()
    log.info(_i18n_t("stickers_72f51ad82a", "管理页面已启动 http://{0}:{1}", (host), (port)))
    return True
