"""自学习独立管理页面（FastAPI + 静态 HTML）。"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("self_learning")

import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from src.logger import get_logger

log = get_logger("self_learning")

STATIC_DIR = Path(__file__).parent / "static"


def start_server(get_ref: Callable[[], Tuple[Any, Dict[str, Any], Any]],
                 host: str, port: int, token: str = "") -> Optional[threading.Thread]:
    try:
        from fastapi import Body, FastAPI, HTTPException, Query
        from fastapi.responses import HTMLResponse
        import uvicorn
    except Exception as exc:  # pragma: no cover
        log.warning(_i18n_t("self_learning_b0cec8d11b", "缺少依赖，管理服务未启动: {0}", (exc)))
        return None

    def _check(tok: str) -> None:
        if token and tok != token:
            raise HTTPException(status_code=403, detail="invalid token")

    app = FastAPI(title="Chiyuki Self-Learning")

    def _store():
        store, _cfg, _learner = get_ref()
        if store is None:
            raise HTTPException(status_code=503, detail="self_learning not ready")
        return store

    @app.get("/", response_class=HTMLResponse)
    async def index():
        page = STATIC_DIR / "index.html"
        if page.is_file():
            return page.read_text(encoding="utf-8")
        return "<html><body><h3>Self-Learning</h3><p>management page missing</p></body></html>"

    @app.get("/api/stats")
    async def stats(token: str = ""):
        _check(token)
        return _store().stats()

    @app.get("/api/items")
    async def items(kind: str = Query("profile"), scope: str = "",
                    status: str = "", query: str = "", limit: int = 300,
                    token: str = ""):
        _check(token)
        return {"items": _store().list_items(
            kind, scope=scope or None, status=status or None,
            query=query, limit=max(1, min(limit, 1000)))}

    @app.post("/api/items/{kind}/{item_id}/status")
    async def set_status(kind: str, item_id: int,
                         payload: Dict[str, Any] = Body(default={}), token: str = ""):
        _check(token)
        status = str(payload.get("status") or "approved")
        if not _store().set_status(kind, item_id, status):
            raise HTTPException(status_code=404, detail="not found")
        return {"success": True}

    @app.delete("/api/items/{kind}/{item_id}")
    async def delete_item(kind: str, item_id: int, token: str = ""):
        _check(token)
        if not _store().delete(kind, item_id):
            raise HTTPException(status_code=404, detail="not found")
        return {"success": True}

    @app.get("/api/jargon/candidates")
    async def jargon_candidates(scope: str = "", query: str = "",
                                limit: int = 30, token: str = ""):
        _check(token)
        _store_obj, _cfg, learner = get_ref()
        if learner is None:
            raise HTTPException(status_code=503, detail="learner not ready")
        return {"candidates": learner.jargon_candidates(
            scope, top_k=max(1, min(limit, 100)), query=query)}

    @app.post("/api/decay")
    async def decay(token: str = ""):
        _check(token)
        _store_obj, _cfg, learner = get_ref()
        if learner is None:
            raise HTTPException(status_code=503, detail="learner not ready")
        return {"success": True, "result": learner.run_decay(force=True)}

    @app.post("/api/learn")
    async def learn(token: str = ""):
        _check(token)
        _store_obj, _cfg, learner = get_ref()
        if learner is None:
            raise HTTPException(status_code=503, detail="learner not ready")
        return {"success": True, "queued_scopes": learner.flush_all_now()}

    @app.post("/api/clear")
    async def clear(payload: Dict[str, Any] = Body(default={}), token: str = ""):
        _check(token)
        kind = payload.get("kind") or None
        scope = payload.get("scope") or None
        return {"success": True, "removed": _store().clear(kind, scope)}

    def _run():
        try:
            uvicorn.run(app, host=host, port=port, log_level="warning")
        except Exception as exc:  # pragma: no cover
            log.error(_i18n_t("self_learning_548fff8d30", "管理服务异常: {0}", (exc)))

    thread = threading.Thread(target=_run, name="self-learning-http", daemon=True)
    thread.start()
    log.info(_i18n_t("self_learning_72f51ad82a", "管理页面已启动 http://{0}:{1}", (host), (port)))
    return thread
