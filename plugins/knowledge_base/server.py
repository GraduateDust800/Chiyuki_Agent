"""知识库独立管理页面（FastAPI + 静态 HTML），不依赖核心 WebUI。"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("knowledge_base")

import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import quote

from src.logger import get_logger

log = get_logger("knowledge_base")

STATIC_DIR = Path(__file__).parent / "static"


def start_server(get_ref: Callable[[], Tuple[Any, Dict[str, Any]]],
                 host: str, port: int, token: str = "") -> Optional[threading.Thread]:
    try:
        from fastapi import Body, FastAPI, File, HTTPException, Query, UploadFile
        from fastapi.responses import HTMLResponse, JSONResponse
        import uvicorn
    except Exception as exc:  # pragma: no cover
        log.warning(_i18n_t("knowledge_base_b0cec8d11b", "缺少依赖，管理服务未启动: {0}", (exc)))
        return None

    def _check(tok: str) -> None:
        if token and tok != token:
            raise HTTPException(status_code=403, detail="invalid token")

    app = FastAPI(title="Chiyuki Knowledge Base")

    def _store():
        store, _cfg = get_ref()
        if store is None:
            raise HTTPException(status_code=503, detail="knowledge base not ready")
        return store

    @app.get("/", response_class=HTMLResponse)
    async def index():
        page = STATIC_DIR / "index.html"
        if page.is_file():
            return page.read_text(encoding="utf-8")
        return "<html><body><h3>Knowledge Base</h3><p>management page missing</p></body></html>"

    @app.get("/api/stats")
    async def stats(token: str = ""):
        _check(token)
        return _store().stats()

    @app.get("/api/files")
    async def list_files(token: str = ""):
        _check(token)
        return {"files": _store().list_files()}

    @app.get("/api/files/{name:path}")
    async def read_file(name: str, start: int = 1, lines: int = 400, token: str = ""):
        _check(token)
        result = _store().read_lines(name, start=start, lines=lines)
        if not result.get("success"):
            raise HTTPException(status_code=404, detail=result.get("error", "not found"))
        return result

    @app.post("/api/files")
    async def add_file(payload: Dict[str, Any] = Body(default={}), token: str = ""):
        _check(token)
        name = str(payload.get("name") or "").strip()
        content = str(payload.get("content") or "")
        if not name:
            raise HTTPException(status_code=400, detail="name required")
        return _store().add_text(name, content, overwrite=bool(payload.get("overwrite")))

    @app.post("/api/upload")
    async def upload(file: UploadFile = File(...), token: str = ""):
        _check(token)
        data = await file.read()
        result = _store().add_bytes(file.filename or "upload.md", data,
                                    overwrite=False)
        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error", "upload failed"))
        return result

    @app.put("/api/files/{name:path}")
    async def update_file(name: str, payload: Dict[str, Any] = Body(default={}),
                          token: str = ""):
        _check(token)
        content = str(payload.get("content") or "")
        return _store().add_text(name, content, overwrite=True)

    @app.delete("/api/files/{name:path}")
    async def delete_file(name: str, token: str = ""):
        _check(token)
        result = _store().remove(name)
        if not result.get("success"):
            raise HTTPException(status_code=404, detail=result.get("error", "not found"))
        return result

    @app.get("/api/search")
    async def search(q: str = Query(""), top_k: int = Query(8, ge=1, le=50),
                     token: str = ""):
        _check(token)
        if not q.strip():
            return {"results": []}
        return {"results": _store().search(q, top_k=top_k, min_score=0)}

    @app.post("/api/reindex")
    async def reindex(token: str = ""):
        _check(token)
        return _store().reindex(force=True)

    @app.get("/api/download/{name:path}")
    async def download(name: str, token: str = ""):
        _check(token)
        from fastapi.responses import FileResponse
        store = _store()
        record = store.get_file(name)
        if not record:
            raise HTTPException(status_code=404, detail="not found")
        path = store.files_dir / record["name"]
        if not path.is_file():
            raise HTTPException(status_code=404, detail="not found")
        return FileResponse(str(path), filename=record["name"])

    def _run():
        try:
            uvicorn.run(app, host=host, port=port, log_level="warning")
        except Exception as exc:  # pragma: no cover
            log.error(_i18n_t("knowledge_base_548fff8d30", "管理服务异常: {0}", (exc)))

    thread = threading.Thread(target=_run, name="kb-http", daemon=True)
    thread.start()
    log.info(_i18n_t("knowledge_base_72f51ad82a", "管理页面已启动 http://{0}:{1}", (host), (port)))
    return thread
