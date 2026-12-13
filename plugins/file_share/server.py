"""Standalone HTTP server that serves files shared with the WebUI user.

Routes
------
``GET /``           Vue 3 file browser (built into ``static/``), or a small
                    inline directory list when the frontend has not been built.
``GET /api/files``  JSON listing used by the browser page.
``GET /f/{name}``   Raw file download (supports an optional ``token``).
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("file_share")

import mimetypes
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import quote, urlencode

try:  # starlette ships with fastapi; imported eagerly so the annotation below
    from starlette.requests import Request  # resolves under PEP 563
except Exception:  # pragma: no cover - optional dependency
    Request = None  # type: ignore[assignment]

from . import store
from .config import SERVED_DIR

from src.logger import get_logger

log = get_logger("file_share")

STATIC_DIR = Path(__file__).resolve().parent / "static"


def base_url(cfg: Dict[str, Any]) -> str:
    server = cfg.get("server", {}) or {}
    public = str(server.get("public_base_url") or "").strip()
    if public:
        return public.rstrip("/")
    host = str(server.get("host") or "").strip()
    if host in ("", "0.0.0.0", "::"):
        host = "127.0.0.1"
    port = int(server.get("port", 8090) or 8090)
    return f"http://{host}:{port}"


def file_url(cfg: Dict[str, Any], name: str, size: Optional[int] = None,
             mime: str = "", kind: str = "", relative: bool = False,
             display_name: str = "", inline: bool = False) -> str:
    """Build a download URL.

    ``name`` MUST be the real filename inside ``SERVED_DIR`` — it becomes the
    URL path. ``display_name`` (optional) is the pretty label carried in the
    ``name`` query parameter, so a link can point at a sanitised path like
    ``report_.pdf`` while still reading ``报告（终稿）.pdf`` in the UI.

    Extra query parameters (``dfile`` / ``name`` / ``size`` / ``mime``) let the
    WebUI recognise the link as a hosted file and render a rich card without a
    second request. Unknown params are ignored by the serving route.

    ``relative=True`` returns ``/f/...`` instead of an absolute URL. The file
    browser page uses relative links so it keeps working no matter which host
    (127.0.0.1, LAN IP, reverse proxy) the user opened it from.

    ``inline=True`` asks the serving route to skip ``Content-Disposition:
    attachment``. Media (audio/video) needs it: Safari refuses to play a media
    resource served as an attachment, and the WebUI speaker button feeds the
    URL straight into ``<audio>``.
    """
    label = display_name or name
    params: Dict[str, str] = {"dfile": "1", "name": label}
    token = str((cfg.get("server") or {}).get("token") or "")
    if token:
        params["token"] = token
    if size is not None:
        params["size"] = str(int(size))
    if mime:
        params["mime"] = mime
    if kind:
        params["kind"] = kind
    if inline:
        params["inline"] = "1"
    path = f"/f/{quote(name, safe='')}?{urlencode(params)}"
    return path if relative else f"{base_url(cfg)}{path}"


def _token_ok(cfg: Dict[str, Any], token: str) -> bool:
    expected = str((cfg.get("server") or {}).get("token") or "")
    return (not expected) or token == expected


def resolve_served(name: str) -> Optional[Path]:
    """Map a requested URL path segment to a real file in ``SERVED_DIR``.

    Older links (and any link built from an unsanitised filename) can name a
    file that was stored under its sanitised name — e.g. ``报告（终稿）.pdf``
    lives on disk as ``报告_终稿_.pdf``. Trying the sanitised form alongside
    the literal name keeps those links working instead of returning 404.
    """
    wanted = (name or "").strip()
    # A URL path segment never legitimately contains a separator; rejecting
    # them here also stops ``/f/../etc/passwd`` from "falling back" onto an
    # unrelated served file called ``passwd``.
    if not wanted or "/" in wanted or "\\" in wanted or wanted in (".", ".."):
        return None
    path = store.safe_join(SERVED_DIR, wanted)
    if path is not None:
        return path
    sanitised = store.safe_name(wanted)
    if sanitised and sanitised != wanted:
        path = store.safe_join(SERVED_DIR, sanitised)
        if path is not None:
            return path
    # Last resort: compare normalised names (a display name may have dropped
    # or swapped punctuation in ways ``safe_name`` alone cannot predict).
    try:
        for candidate in SERVED_DIR.iterdir():
            if candidate.is_file() and store.safe_name(candidate.name) == sanitised:
                return candidate
    except OSError:
        pass
    return None


def _collect_files(cfg: Dict[str, Any], relative: bool = True) -> Dict[str, Any]:
    """Scan the served directory and return the JSON payload for the UI."""
    files = []
    if SERVED_DIR.is_dir():
        for path in SERVED_DIR.iterdir():
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
            except OSError:
                continue
            mime, _ = mimetypes.guess_type(path.name)
            is_image = store.is_image(path.name, cfg)
            files.append({
                "name": path.name,
                "url": file_url(
                    cfg, path.name, size=stat.st_size, mime=mime or "",
                    kind="image" if is_image else "file",
                    relative=relative,
                    inline=bool(mime) and mime.startswith(("audio/", "video/")),
                ),
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                "mime": mime or "",
                "kind": "image" if is_image else "file",
                "ext": path.suffix.lower(),
            })
    files.sort(key=lambda item: item["mtime"], reverse=True)
    total_size = sum(int(item["size"]) for item in files)
    images = sum(1 for item in files if item["kind"] == "image")
    return {
        "files": files,
        "stats": {
            "count": len(files),
            "images": images,
            "total_size": total_size,
            "latest_mtime": files[0]["mtime"] if files else None,
        },
        "generated_at": time.time(),
    }


def _fallback_page(cfg: Dict[str, Any]) -> str:
    """Minimal page used when ``static/index.html`` is missing."""
    rows = []
    try:
        if SERVED_DIR.is_dir():
            for path in sorted(SERVED_DIR.iterdir(),
                               key=lambda p: p.stat().st_mtime, reverse=True):
                if not path.is_file():
                    continue
                size = path.stat().st_size
                rows.append(
                    "<li><a href=\"{url}\">{name}</a>"
                    "<span class=\"meta\">{size}</span></li>".format(
                        url=file_url(cfg, path.name, relative=True),
                        name=_escape(path.name),
                        size=_fmt_size(size),
                    )
                )
    except OSError:
        rows = []
    body = "".join(rows) or _i18n_t("file_share_03673763f0", "<li class=\"empty\">还没有共享文件。</li>")
    return _i18n_t("file_share_d26d7f7f84", "<!doctype html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"utf-8\">\n<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<title>文件共享 · Chiyuki Agent</title>\n<style>\n  :root {{ color-scheme: light dark; }}\n  body {{ margin:0; padding:48px 20px; font-family:-apple-system,BlinkMacSystemFont,\"Segoe UI\",\"Noto Sans CJK SC\",\"PingFang SC\",\"Microsoft YaHei\",sans-serif;\n         background:#f4f7fb; color:#1b1c1d; }}\n  main {{ max-width:760px; margin:0 auto; background:#fff; border-radius:20px; padding:28px 30px;\n          box-shadow:0 12px 40px rgba(60,150,202,.10); }}\n  h1 {{ font-size:22px; margin:0 0 6px; }}\n  p  {{ color:#5c6670; font-size:13px; line-height:1.7; margin:0 0 20px; }}\n  ul {{ list-style:none; padding:0; margin:0; }}\n  li {{ display:flex; justify-content:space-between; gap:16px; padding:12px 4px;\n        border-bottom:1px solid rgba(27,28,29,.08); font-size:14px; }}\n  li:last-child {{ border-bottom:0; }}\n  a {{ color:#2f86bd; text-decoration:none; overflow-wrap:anywhere; }}\n  a:hover {{ text-decoration:underline; }}\n  .meta {{ color:#8a949e; font-size:12px; flex-shrink:0; }}\n  .empty {{ color:#8a949e; justify-content:center; }}\n  code {{ background:#eef4f9; border-radius:6px; padding:1px 6px; font-size:12px; }}\n</style>\n</head>\n<body>\n<main>\n  <h1>Chiyuki 文件共享</h1>\n  <p>前端界面尚未构建。请在 <code>plugins/file_share/web</code> 执行\n     <code>npm install &amp;&amp; npm run build</code> 后刷新本页。</p>\n  <ul>{0}</ul>\n</main>\n</body>\n</html>", (body))


def _escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _fmt_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def create_app(get_cfg: Callable[[], Dict[str, Any]]):
    from fastapi import FastAPI, HTTPException
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
    from fastapi.staticfiles import StaticFiles

    app = FastAPI(title="Chiyuki File Share", docs_url=None, redoc_url=None)

    @app.get("/f/{name}")
    async def get_file(name: str, request: Request, token: str = "", inline: int = 0):
        cfg = get_cfg()
        if not _token_ok(cfg, token):
            raise HTTPException(status_code=403, detail="invalid token")
        path = resolve_served(name)
        if path is None:
            raise HTTPException(status_code=404, detail="not found")
        # The ``name`` query parameter is only a display label; it never picks
        # the file and is cleaned before it reaches Content-Disposition.
        download_name = store.clean_display_name(
            request.query_params.get("name") or "", path.name)
        # Never render uploaded HTML/JS in this origin: the response is always
        # an attachment. Images stay displayable because <img> ignores
        # Content-Disposition. ``inline=1`` is reserved for safe media types.
        if inline:
            mime, _ = mimetypes.guess_type(path.name)
            if mime and (mime.startswith("image/") or mime.startswith("video/")
                         or mime.startswith("audio/") or mime == "application/pdf"):
                return FileResponse(str(path), media_type=mime)
        return FileResponse(str(path), filename=download_name)

    @app.get("/api/files")
    async def api_files(token: str = "") -> JSONResponse:
        # The page shell itself is public, but the listing follows the same
        # optional token rule as downloads — otherwise a token-protected share
        # would still leak every file name to the LAN.
        if not _token_ok(get_cfg(), token):
            raise HTTPException(status_code=403, detail="invalid token")
        payload = _collect_files(get_cfg(), relative=True)
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        index_file = STATIC_DIR / "index.html"
        if index_file.is_file():
            try:
                html = index_file.read_text(encoding="utf-8")
            except OSError:
                html = _fallback_page(get_cfg())
            return HTMLResponse(html, headers={"Cache-Control": "no-store"})
        return HTMLResponse(_fallback_page(get_cfg()))

    assets = STATIC_DIR / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="file-share-assets")

    return app


def start_server(get_cfg: Callable[[], Dict[str, Any]], host: str, port: int) -> None:
    try:
        import uvicorn
    except Exception as exc:  # pragma: no cover - optional deps
        log.warning(_i18n_t("file_share_a00f4f15a3", "缺少依赖，文件服务器未启动: {0}", (exc)))
        return
    try:
        app = create_app(get_cfg)
    except Exception as exc:  # pragma: no cover - optional deps
        log.warning(_i18n_t("file_share_a00f4f15a3", "缺少依赖，文件服务器未启动: {0}", (exc)))
        return

    def _run():
        try:
            uvicorn.run(app, host=host, port=port, log_level="warning")
        except Exception as exc:  # pragma: no cover
            log.error(_i18n_t("file_share_cf63d6de51", "文件服务器异常: {0}", (exc)))

    thread = threading.Thread(target=_run, name="file-share-http", daemon=True)
    thread.start()
    log.info(_i18n_t("file_share_09f2f1af11", "文件服务器已启动 http://{0}:{1}", (host), (port)))
