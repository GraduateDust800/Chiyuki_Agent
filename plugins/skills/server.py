"""技能库独立管理页面（FastAPI + 静态 HTML）。"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("skills")

import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from src.logger import get_logger

log = get_logger("skills")

STATIC_DIR = Path(__file__).parent / "static"


def start_server(get_ref: Callable[[], Tuple[Any, Dict[str, Any]]],
                 host: str, port: int, token: str = "") -> Optional[threading.Thread]:
    try:
        from fastapi import Body, FastAPI, HTTPException
        from fastapi.responses import HTMLResponse
        import uvicorn
    except Exception as exc:  # pragma: no cover
        log.warning(_i18n_t("skills_b0cec8d11b", "缺少依赖，管理服务未启动: {0}", (exc)))
        return None

    def _check(tok: str) -> None:
        if token and tok != token:
            raise HTTPException(status_code=403, detail="invalid token")

    app = FastAPI(title="Chiyuki Skills")

    def _manager():
        manager, _cfg = get_ref()
        if manager is None:
            raise HTTPException(status_code=503, detail="skills not ready")
        return manager

    @app.get("/", response_class=HTMLResponse)
    async def index():
        page = STATIC_DIR / "index.html"
        if page.is_file():
            return page.read_text(encoding="utf-8")
        return "<html><body><h3>Skills</h3><p>management page missing</p></body></html>"

    @app.get("/api/stats")
    async def stats(token: str = ""):
        _check(token)
        return _manager().stats()

    @app.get("/api/skills")
    async def list_skills(token: str = ""):
        _check(token)
        return {"skills": _manager().list_skills()}

    @app.get("/api/skills/{skill_id}")
    async def get_skill(skill_id: str, token: str = ""):
        _check(token)
        result = _manager().load(skill_id)
        if not result.get("success"):
            raise HTTPException(status_code=404, detail=result.get("error", "not found"))
        return result

    @app.post("/api/skills")
    async def save_skill(payload: Dict[str, Any] = Body(default={}), token: str = ""):
        _check(token)
        return _manager().save_skill(
            payload.get("name", ""), payload.get("content", ""),
            description=payload.get("description", ""),
            overwrite=bool(payload.get("overwrite", False)),
        )

    @app.delete("/api/skills/{skill_id}")
    async def remove_skill(skill_id: str, token: str = ""):
        _check(token)
        result = _manager().remove(skill_id)
        if not result.get("success"):
            raise HTTPException(status_code=404, detail=result.get("error", "not found"))
        return result

    @app.post("/api/skills/install")
    async def install_skill(payload: Dict[str, Any] = Body(default={}), token: str = ""):
        _check(token)
        source = payload.get("source", "")
        if not source:
            raise HTTPException(status_code=400, detail="source is required")
        result = _manager().install(
            source,
            kind=payload.get("kind", "auto"),
            skill_id=payload.get("name") or payload.get("id") or "",
            subdir=payload.get("subdir", ""),
            overwrite=bool(payload.get("overwrite", False)),
            enable=bool(payload.get("enable", True)),
            draft=bool(payload.get("draft", False)),
        )
        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error", "install failed"))
        return result

    @app.get("/api/installs")
    async def list_installs(token: str = ""):
        _check(token)
        return {"installs": _manager().list_installs()}

    @app.post("/api/skills/{skill_id}/uninstall")
    async def uninstall_skill(skill_id: str, token: str = "",
                              backup: bool = True):
        _check(token)
        result = _manager().uninstall(skill_id, backup=backup)
        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error", "uninstall failed"))
        return result

    @app.post("/api/skills/{skill_id}/enable")
    async def enable_skill(skill_id: str, token: str = ""):
        _check(token)
        return _manager().set_enabled(skill_id, True)

    @app.post("/api/skills/{skill_id}/disable")
    async def disable_skill(skill_id: str, token: str = ""):
        _check(token)
        return _manager().set_enabled(skill_id, False)

    # ------------------------------------------------------------------ drafts

    @app.get("/api/drafts")
    async def list_drafts(token: str = ""):
        _check(token)
        return {"drafts": _manager().list_drafts()}

    @app.get("/api/drafts/{skill_id}")
    async def get_draft(skill_id: str, token: str = ""):
        _check(token)
        result = _manager().get_draft(skill_id)
        if not result.get("success"):
            raise HTTPException(status_code=404, detail=result.get("error", "not found"))
        return result

    @app.post("/api/drafts")
    async def create_draft(payload: Dict[str, Any] = Body(default={}), token: str = ""):
        _check(token)
        return _manager().create_draft(
            payload.get("name", ""), payload.get("description", ""),
            payload.get("content", ""))

    @app.put("/api/drafts/{skill_id}")
    async def edit_draft(skill_id: str, payload: Dict[str, Any] = Body(default={}),
                         token: str = ""):
        _check(token)
        return _manager().edit_draft(
            skill_id, payload.get("content", ""), file=payload.get("file", "SKILL.md"))

    @app.post("/api/drafts/{skill_id}/publish")
    async def publish_draft(skill_id: str, token: str = ""):
        _check(token)
        result = _manager().publish_draft(skill_id)
        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error", "publish failed"))
        return result

    @app.delete("/api/drafts/{skill_id}")
    async def delete_draft(skill_id: str, token: str = ""):
        _check(token)
        return _manager().delete_draft(skill_id)

    def _run():
        try:
            uvicorn.run(app, host=host, port=port, log_level="warning")
        except Exception as exc:  # pragma: no cover
            log.error(_i18n_t("skills_548fff8d30", "管理服务异常: {0}", (exc)))

    thread = threading.Thread(target=_run, name="skills-http", daemon=True)
    thread.start()
    log.info(_i18n_t("skills_72f51ad82a", "管理页面已启动 http://{0}:{1}", (host), (port)))
    return thread
