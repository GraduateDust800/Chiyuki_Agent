"""Dedicated HTTP server that serves WebUI read-aloud audio.

The speaker button under an assistant bubble needs a URL an ``<audio>`` element
can fetch.  That URL used to come from ``file_share``: every synthesised
sentence was copied into ``data/plugin_data/file_share/served/`` and therefore
turned up in the file browser next to genuine deliverables (generated music,
reports, screenshots ...), where a dozen playbacks easily buried them.  A
read-aloud segment is a short-lived playback artefact, not something the user
wants to browse or keep, so it gets its own directory, its own server and an
automatic expiry.

Routes::

    GET /v/{name}    raw audio (Range-capable, so ``<audio>`` can seek)
    GET /healthz     ``{"ok": true, ...}`` for smoke tests

There is deliberately no listing route: the playback directory is a cache, not
a library.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("tts")

import mimetypes
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import quote, urlencode

from src.logger import get_logger

log = get_logger("tts")

#: A path segment we are willing to hand to the filesystem.  Audio files are
#: named by the synthesiser (hex digests + a tag), so nothing legitimate needs
#: a separator, a dot prefix or a percent sign.
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}")

#: Only these are ever served; the directory also holds nothing else.
_MEDIA_SUFFIXES = {".mp3", ".wav", ".ogg", ".m4a", ".opus", ".flac", ".silk"}


def base_url(cfg: Dict[str, Any]) -> str:
    """Public base of the playback server (``http://host:port``)."""
    server = cfg.get("media") or {}
    public = str(server.get("public_base_url") or "").strip()
    if public:
        return public.rstrip("/")
    host = str(server.get("host") or "").strip()
    if host in ("", "0.0.0.0", "::"):
        host = "127.0.0.1"
    port = int(server.get("port", 6703) or 6703)
    return f"http://{host}:{port}"


def media_url(cfg: Dict[str, Any], name: str) -> str:
    """URL for a file already sitting in the playback directory."""
    params: Dict[str, str] = {}
    token = str((cfg.get("media") or {}).get("token") or "")
    if token:
        params["token"] = token
    path = f"/v/{quote(name, safe='')}"
    if params:
        path = f"{path}?{urlencode(params)}"
    return f"{base_url(cfg)}{path}"


def resolve(directory: Path, name: str) -> Optional[Path]:
    """Map a URL segment to a real file inside ``directory`` (or ``None``)."""
    wanted = (name or "").strip()
    if not _SAFE_NAME.fullmatch(wanted):
        return None
    if Path(wanted).suffix.lower() not in _MEDIA_SUFFIXES:
        return None
    try:
        target = (Path(directory) / wanted).resolve()
        base = Path(directory).resolve()
    except OSError:
        return None
    if target.parent != base or not target.is_file():
        return None
    return target


def _clear(directory: Path) -> None:
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass


def _place(source: Path, directory: Path) -> Path:
    """Hard-link (or copy) ``source`` into the playback directory."""
    _clear(directory)
    target = directory / source.name
    try:
        if target.exists():
            if target.stat().st_size == source.stat().st_size:
                return target
            target = directory / f"{source.stem}_{int(time.time() * 1000)}{source.suffix}"
        try:
            os.link(source, target)
        except OSError:
            # Different filesystem, or a source on a read-only mount.
            shutil.copy2(source, target)
    except OSError:
        raise
    return target


def prune(cfg: Dict[str, Any], directory: Path) -> None:
    """Drop playback files that are too old or beyond the configured count."""
    media_cfg = cfg.get("media") or {}
    try:
        keep_seconds = float(media_cfg.get("keep_seconds", 86400) or 0)
    except (TypeError, ValueError):
        keep_seconds = 86400.0
    try:
        keep_count = int(media_cfg.get("keep_count", 500) or 0)
    except (TypeError, ValueError):
        keep_count = 500
    now = time.time()
    try:
        entries = [path for path in Path(directory).iterdir() if path.is_file()]
    except OSError:
        return
    entries.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    for index, path in enumerate(entries):
        drop = False
        try:
            if keep_seconds and now - path.stat().st_mtime > keep_seconds:
                drop = True
            elif keep_count and index >= keep_count:
                drop = True
        except OSError:
            continue
        if drop:
            try:
                path.unlink()
            except OSError:
                pass


def publish(cfg: Dict[str, Any], source: Path, directory: Path) -> str:
    """Expose ``source`` for browser playback; returns a URL or ``""``."""
    try:
        source = Path(source)
        if not source.is_file():
            return ""
    except OSError:
        return ""
    target = _place(source, Path(directory))
    prune(cfg, Path(directory))
    return media_url(cfg, target.name)


def _token_ok(cfg: Dict[str, Any], token: str) -> bool:
    expected = str((cfg.get("media") or {}).get("token") or "")
    return (not expected) or token == expected


def create_app(get_cfg: Callable[[], Dict[str, Any]], directory: Path) -> Optional[Any]:
    """Build the FastAPI app (separated from the server for tests)."""
    try:
        from fastapi import FastAPI, HTTPException
        from fastapi.responses import FileResponse, JSONResponse
    except Exception as exc:  # pragma: no cover - optional dependency
        log.error(_i18n_t("tts_0d709504ae", "语音文件服务器启动失败: {0}", str(exc)))
        return None

    directory = Path(directory)
    _clear(directory)
    app = FastAPI(title="Chiyuki TTS Media", docs_url=None, redoc_url=None)

    @app.get("/v/{name}")
    async def get_audio(name: str, token: str = "", inline: int = 1):
        if not _token_ok(get_cfg(), token):
            raise HTTPException(status_code=403, detail="invalid token")
        path = resolve(directory, name)
        if path is None:
            raise HTTPException(status_code=404,
                                detail=_i18n_t("tts_0014a6db87", "语音文件不存在"))
        media_type, _ = mimetypes.guess_type(path.name)
        # ``inline`` is ignored on purpose: this server only ever exposes
        # audio, and a media resource served as an attachment cannot be played
        # by Safari.  FileResponse handles Range, which ``<audio>`` needs.
        return FileResponse(str(path), media_type=media_type or "audio/mpeg",
                            headers={"Cache-Control": "no-store"})

    @app.get("/healthz")
    async def healthz():
        files = 0
        try:
            files = sum(1 for path in directory.iterdir() if path.is_file())
        except OSError:
            pass
        return JSONResponse({"ok": True, "files": files,
                             "dir": str(directory)},
                            headers={"Cache-Control": "no-store"})

    return app


class MediaHandle:
    """Handle for the playback thread (hot reload stops the old instance)."""

    def __init__(self, server: Any, thread: threading.Thread, directory: Path):
        self.server = server
        self.thread = thread
        self.directory = directory

    def alive(self) -> bool:
        return self.thread.is_alive()

    def stop(self, timeout: float = 5.0) -> None:
        try:
            self.server.should_exit = True
        except Exception:
            pass
        try:
            self.thread.join(timeout)
        except Exception:
            pass


def start_server(get_cfg: Callable[[], Dict[str, Any]], host: str, port: int,
                 directory: Path) -> Optional[MediaHandle]:
    """Start the playback server on a background thread."""
    try:
        import uvicorn
    except Exception as exc:  # pragma: no cover - optional dependency
        log.error(_i18n_t("tts_0d709504ae", "语音文件服务器启动失败: {0}", str(exc)))
        return None
    app = create_app(get_cfg, directory)
    if app is None:
        return None
    try:
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port,
                                               log_level="warning"))
    except Exception as exc:
        log.error(_i18n_t("tts_0d709504ae", "语音文件服务器启动失败: {0}", str(exc)))
        return None

    def _run() -> None:
        try:
            server.run()
        except Exception as exc:  # pragma: no cover - background thread
            log.info(_i18n_t("tts_3cd02a325f", "语音文件服务器已停止: {0}", str(exc)))

    thread = threading.Thread(target=_run, name="tts-media", daemon=True)
    thread.start()
    # ``start_server`` returning a handle means "urls may be handed out", so a
    # busy port must be detected here: uvicorn exits the thread on EADDRINUSE
    # and a dead URL would then reach ``<audio>`` and 404.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if getattr(server, "started", False):
            break
        if not thread.is_alive():
            break
        time.sleep(0.02)
    if not getattr(server, "started", False):
        log.error(_i18n_t("tts_0d709504ae", "语音文件服务器启动失败: {0}",
                          _i18n_t("tts_ab66e83f09", "端口 {0}:{1} 已被占用",
                                  host, port)))
        return None
    log.info(_i18n_t("tts_e7c1ead627", "语音文件服务器已启动 http://{0}:{1}"),
             host, port)
    return MediaHandle(server, thread, Path(directory))
