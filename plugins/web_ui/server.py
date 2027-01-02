from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("web_ui")

import asyncio
import copy
import json
import mimetypes
import os
import platform
import queue
import re
import threading
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from src import attachments, interaction, lifecycle, web_accounts
from src.commands import COMMAND_DENIED, COMMAND_DISABLED, COMMAND_OK, parse_command
from src.permissions import ROLE_ADMIN, bind_role
from src.session_context import bind_mode, bind_profile, bind_session
from src.usage import usage_stats

from src.logger import get_logger

log = get_logger("web_ui")

STATIC_DIR = Path(__file__).parent / "static"
CONFIG_PATH = Path(__file__).parent.parent / "config" / "web" / "config.json"


AVATARS_DIR = Path(__file__).parent.parent / "config" / "web" / "avatars"
UPLOADS_DIR = attachments.UPLOADS_DIR

MAX_ATTACHMENTS = 10
MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024

# Inline HTML previews (``/api/artifacts/html``). Self-contained artifacts are
# small by design; anything above this is almost certainly not an artifact.
ARTIFACT_MAX_BYTES = 8 * 1024 * 1024

# Stop button timing (seconds). The first press is a soft stop: the model
# stream is cut and the tool that is already running is given
# ``STOP_GRACE_SECONDS`` to finish on its own. A tool that ignores the request
# is then killed (hard stop) and, if it *still* will not return, the turn is
# detached from the session so the composer unlocks immediately -- a tool that
# cannot be killed from Python must never leave the stop button spinning.
STOP_GRACE_SECONDS = float(os.environ.get("CHIYUKI_WEBUI_STOP_GRACE", "2") or 2)
STOP_KILL_WAIT_SECONDS = float(
    os.environ.get("CHIYUKI_WEBUI_STOP_KILL_WAIT", "1.5") or 1.5)

_TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".py", ".js", ".ts", ".tsx", ".jsx", ".vue",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".csv", ".tsv",
    ".html", ".htm", ".css", ".scss", ".xml", ".sh", ".bash", ".zsh",
    ".java", ".c", ".h", ".cpp", ".hpp", ".go", ".rs", ".rb", ".php",
    ".sql", ".log", ".env", ".gitignore", ".c", ".m", ".lua", ".r",
}


def _is_text_file(filename: str, content_type: str) -> bool:
    if content_type and content_type.startswith("text/"):
        return True
    if content_type in ("application/json", "application/xml",
                        "application/javascript", "application/x-yaml"):
        return True
    return Path(filename).suffix.lower() in _TEXT_EXTENSIONS


def _bytes_to_data_uri(data: bytes, content_type: str) -> str:
    return attachments.bytes_to_data_uri(data, content_type)


def _path_to_data_uri(path: Path) -> Optional[str]:
    return attachments.path_to_data_uri(path)


def _sanitize_attachment(rec: Any) -> Optional[Dict[str, Any]]:
    """Validate a client-echoed attachment record before it is persisted.

    The download URL is rebuilt from the stored id instead of trusting the
    client's ``url`` so a crafted payload can never inject a ``javascript:``
    link into a later history replay.
    """
    if not isinstance(rec, dict):
        return None
    fid = Path(str(rec.get("id") or "")).name
    if not fid or not (UPLOADS_DIR / fid).is_file():
        return None
    name = str(rec.get("name") or fid)
    mime = str(rec.get("mime") or "")
    try:
        size = int(rec.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    kind = "image" if str(rec.get("kind")) == "image" else "file"
    url = f"/api/files/{quote(fid)}?name={quote(name)}"
    if mime:
        url += f"&mime={quote(mime)}"
    return {"id": fid, "name": name, "size": size, "mime": mime,
            "url": url, "kind": kind}


def _attachment_record(path: Path, name: str, mime: str = "",
                       public_name: str = "") -> Dict[str, Any]:
    """Describe a persisted upload so the frontend can render a file card.

    ``id`` doubles as the download route key; ``url`` is same-origin so the
    browser's ``download`` attribute and progress work without CORS.
    """
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    display = public_name or name or path.name
    fid = path.name
    resolved_mime = mime or (mimetypes.guess_type(display)[0] or "application/octet-stream")
    url = f"/api/files/{quote(fid)}?name={quote(display)}"
    if resolved_mime:
        url += f"&mime={quote(resolved_mime)}"
    return {
        "id": fid,
        "name": display,
        "size": size,
        "mime": resolved_mime,
        "url": url,
        "kind": "image" if attachments.is_image(display, resolved_mime) else "file",
    }


def _sent_files_from_parts(parts: List[dict]) -> List[dict]:
    """Extract delivered-file metadata from completed ``send_file`` parts.

    The ``file_share`` tool answers with ``{success, message, files: [...]}`` on
    the WebUI and the browser appends those records to the end of the assistant
    bubble. The records are also copied onto the assistant history entry so
    delivered files remain available independently of the tool-card timeline.
    """
    files: List[dict] = []
    seen = set()
    for part in parts or []:
        if part.get("type") != "tool" or part.get("name") != "send_file":
            continue
        if part.get("status") != "done":
            continue
        output = part.get("output")
        if not isinstance(output, str) or not output.lstrip().startswith("{"):
            continue
        try:
            data = json.loads(output)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("success") is False:
            continue
        for item in data.get("files") or []:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if not isinstance(url, str) or not url or url in seen:
                continue
            seen.add(url)
            size = item.get("size")
            files.append({
                "name": str(item.get("name") or "file"),
                "url": url,
                "size": int(size) if isinstance(size, (int, float)) else None,
                "mime": str(item.get("mime") or ""),
                "kind": "image" if item.get("kind") == "image" else "file",
            })
    return files


MAX_AVATAR_BYTES = web_accounts.MAX_AVATAR_BYTES

_AVATAR_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", ".png", "image/png"),
    (b"\xff\xd8\xff", ".jpg", "image/jpeg"),
    (b"GIF87a", ".gif", "image/gif"),
    (b"GIF89a", ".gif", "image/gif"),
)

# AI avatar lives alongside account avatars (not in the plugin config file)
# and is edited from the WebUI profile dialog. The stem is not a valid account
# uid (underscore) so it can never collide with a user's ``<uid>.<ext>``.
AI_AVATAR_STEM = "ai_avatar"
_AI_AVATAR_META = "ai_avatar.json"


def _detect_avatar_type(data: bytes) -> Optional[Tuple[str, str]]:
    """Sniff the image type so the saved file is always a real image.

    The client-declared MIME type is ignored: an ``<img>`` pointing at an
    uploaded ``.png`` must never be able to serve HTML or SVG script.
    """
    if not data:
        return None
    for signature, ext, mime in _AVATAR_SIGNATURES:
        if data.startswith(signature):
            return ext, mime
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return None


def _ai_avatar_meta_path(avatars_dir: Path) -> Path:
    return avatars_dir / _AI_AVATAR_META


def _ai_avatar_file(avatars_dir: Path) -> Optional[Path]:
    """Current AI avatar file on disk, or ``None`` when none is set."""
    try:
        meta = json.loads(_ai_avatar_meta_path(avatars_dir).read_text(encoding="utf-8"))
        name = str(meta.get("filename") or "")
    except Exception:
        return None
    if not name or name.startswith(".") or "/" in name or "\\" in name:
        return None
    path = avatars_dir / name
    try:
        return path if path.is_file() else None
    except OSError:
        return None


def _ai_avatar_info(avatars_dir: Path) -> Dict[str, str]:
    path = _ai_avatar_file(avatars_dir)
    if path is None:
        return {"url": "", "updated_at": ""}
    try:
        stamp = f"{path.stat().st_mtime_ns}"
    except OSError:
        stamp = ""
    url = f"/api/ai-avatar/image?v={quote(stamp)}" if stamp else "/api/ai-avatar/image"
    return {"url": url, "updated_at": stamp}


def _write_ai_avatar_meta(avatars_dir: Path, filename: str) -> None:
    avatars_dir.mkdir(parents=True, exist_ok=True)
    tmp = _ai_avatar_meta_path(avatars_dir).with_suffix(".tmp")
    tmp.write_text(json.dumps({"filename": filename}, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(_ai_avatar_meta_path(avatars_dir))


def _migrate_legacy_ai_avatar(avatars_dir: Path) -> None:
    """Import ``avatar.ai`` from the legacy plugin config once.

    A marker file (``ai_avatar.json``) records that migration (or an explicit
    user deletion) already happened so removing the AI avatar never brings the
    old config-file image back.
    """
    meta_path = _ai_avatar_meta_path(avatars_dir)
    if meta_path.exists():
        return
    filename = ""
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
        legacy = (config.get("avatar") or {}).get("ai") or {}
        value = str(legacy.get("value") or "") if legacy.get("type") == "image" else ""
        # Only local bare filenames under AVATARS_DIR can be migrated.
        if value and "/" not in value and "\\" not in value \
                and not value.startswith(("http://", "https://", "data:")):
            src = AVATARS_DIR / value
            if src.is_file():
                data = src.read_bytes()
                detected = _detect_avatar_type(data)
                if detected and len(data) <= MAX_AVATAR_BYTES:
                    avatars_dir.mkdir(parents=True, exist_ok=True)
                    ext = detected[0]
                    target = avatars_dir / f"{AI_AVATAR_STEM}{ext}"
                    tmp = target.with_name(target.name + ".tmp")
                    tmp.write_bytes(data)
                    tmp.replace(target)
                    filename = target.name
    except Exception as exc:
        log.warning(f"迁移旧版 AI 头像失败 (legacy AI avatar migration failed): {exc}")
    _write_ai_avatar_meta(avatars_dir, filename)


def _save_ai_avatar(avatars_dir: Path, data: bytes, ext: str) -> Dict[str, str]:
    avatars_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{AI_AVATAR_STEM}{ext}"
    target = avatars_dir / filename
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(target)
    for old in avatars_dir.glob(f"{AI_AVATAR_STEM}.*"):
        if old.name not in (filename, _AI_AVATAR_META):
            try:
                old.unlink()
            except OSError:
                pass
    _write_ai_avatar_meta(avatars_dir, filename)
    return _ai_avatar_info(avatars_dir)


def _clear_ai_avatar(avatars_dir: Path) -> Dict[str, str]:
    for old in avatars_dir.glob(f"{AI_AVATAR_STEM}.*"):
        if old.name != _AI_AVATAR_META:
            try:
                old.unlink()
            except OSError:
                pass
    _write_ai_avatar_meta(avatars_dir, "")
    return _ai_avatar_info(avatars_dir)


def _load_web_config():
    if CONFIG_PATH.exists():
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
            # Never ship the account section to the browser: it may contain the
            # registration code, and the frontend has its own auth endpoints.
            config.pop("auth", None)
            # Avatars are managed via account/profile storage, not plugin config.
            config.pop("avatar", None)
            return config
        except Exception:
            pass
    return {}


def _annotate_web_user(message: str, username: str) -> str:
    """Prefix the turn with a user marker so memory can scope per WebUI user."""
    name = (username or "").strip()
    if not name:
        return message
    return f"<web_user>{name}</web_user>\n{message}"


_RANGE_RE = re.compile(r"^\s*(\d+)\s*([smhd]?)\s*$", re.IGNORECASE)


def _parse_range_seconds(value: str, default: int = 86400) -> int:
    """Parse a dashboard range like ``24h`` / ``7d`` / ``3600`` into seconds."""
    raw = str(value or "").strip()
    match = _RANGE_RE.match(raw)
    if not match:
        return default
    amount = int(match.group(1))
    unit = (match.group(2) or "s").lower()
    seconds = amount * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    return max(60, min(seconds, 90 * 86400))


def _state_payload(session_manager, is_running=None, owner=None) -> dict:
    """Everything the client needs to render the sidebar in one message.

    ``owner`` scopes the payload to one account: sessions, workspaces and the
    default workspace are all filtered, so two accounts on the same port never
    see each other's conversations.

    ``is_running`` stamps every session with a live ``running`` flag. The client
    cannot infer it on its own: a tab that was opened after a turn had already
    started never saw that turn's streamed events, so it would render the
    session as idle.
    """
    sessions = session_manager.list_sessions(owner)
    if is_running is not None:
        for item in sessions:
            item['running'] = bool(is_running(item['id']))
    payload = {
        'workspaces': session_manager.workspace_summaries(owner),
        'sessions': sessions,
        'default_workspace_id': session_manager.default_workspace_id(owner),
    }
    # The mode selector needs the full registry even before a session exists,
    # and every session carries its own ``mode`` field in ``sessions`` above.
    try:
        payload.update(session_manager.modes_payload())
    except Exception:
        payload.update({'modes': [], 'default_mode_id': 'build'})
    # Model presets are browser-safe summaries (no API keys): the composer
    # model selector uses them, while the admin API serves the full records.
    try:
        from src.model_presets import get_model_manager

        manager = get_model_manager()
        manager.reload()
        payload.update(manager.public_payload())
    except Exception:
        payload.update({'model_presets': [], 'active_model_id': ''})
    return payload


# --------------------------------------------------------------------------
# Message versions / turn rewriting
#
# The client addresses a user turn by its ordinal among the ``user`` entries
# (``turn_index``) and an assistant reply by its ordinal among the ``assistant``
# entries (``assistant_index``). ``replies`` on the *user* entry is the version
# list for that turn: every regenerate appends the new answer there, so the UI
# can flip between them without touching the rest of the conversation.
# --------------------------------------------------------------------------

def _user_turn_positions(history: List[dict]) -> List[int]:
    """History indexes of every ``user`` entry, in order."""
    return [i for i, m in enumerate(history)
            if isinstance(m, dict) and m.get('role') == 'user']


def _reply_slot(history: List[dict], user_idx: int) -> Optional[int]:
    """Index of the assistant reply that belongs to the user entry at ``user_idx``.

    ``None`` when the turn never produced a reply (stopped or still running) or
    the next user message comes first.
    """
    for i in range(user_idx + 1, len(history)):
        entry = history[i]
        if not isinstance(entry, dict):
            continue
        role = entry.get('role')
        if role == 'user':
            return None
        if role == 'assistant':
            return i
    return None


def _reply_record(assistant_entry: dict) -> dict:
    """Browser-facing snapshot of one reply, including its full turn timeline."""
    record = {
        'content': str(assistant_entry.get('content') or ''),
        'attachments': list(assistant_entry.get('attachments') or []),
    }
    web = assistant_entry.get('web')
    if isinstance(web, dict):
        record['web'] = copy.deepcopy(web)
    return record


def _reply_versions(user_entry: Any) -> List[dict]:
    """Normalize the stored reply versions of a user history entry."""
    raw = user_entry.get('replies') if isinstance(user_entry, dict) else None
    versions: List[dict] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                versions.append(_reply_record(item))
            elif isinstance(item, str):
                versions.append({'content': item, 'attachments': []})
    return versions


def _version_index(user_entry: Any, count: int) -> int:
    """Clamp the stored ``reply_index`` into ``[0, count)``."""
    if count <= 0:
        return 0
    try:
        index = int(user_entry.get('reply_index'))
    except (TypeError, ValueError, AttributeError):
        index = count - 1
    return max(0, min(index, count - 1))


# Older versions are dropped once a turn has been regenerated this many times;
# every version is a full reply, so an unbounded list would bloat the session
# file (and every history payload).
MAX_REPLY_VERSIONS = 20


def _remember_reply(user_entry: dict, assistant_entry: dict) -> None:
    """Append a freshly generated reply to the turn's version list and select it."""
    versions = _reply_versions(user_entry)
    versions.append(_reply_record(assistant_entry))
    if len(versions) > MAX_REPLY_VERSIONS:
        versions = versions[len(versions) - MAX_REPLY_VERSIONS:]
    user_entry['replies'] = versions
    user_entry['reply_index'] = len(versions) - 1


def _select_reply(history: List[dict], assistant_ordinal: int,
                  version_index: int) -> Optional[dict]:
    """Point the conversation at one stored version of an assistant reply.

    ``assistant_ordinal`` is the reply's position among assistant entries
    (what the client counts); the returned ``assistant_index`` keeps that
    meaning so the client can patch the right bubble. Returns ``None`` when the
    indexes do not resolve.
    """
    positions = [i for i, m in enumerate(history)
                 if isinstance(m, dict) and m.get('role') == 'assistant']
    if assistant_ordinal < 0 or assistant_ordinal >= len(positions):
        return None
    assistant_index = positions[assistant_ordinal]
    assistant = history[assistant_index]
    user_idx = None
    for i in range(assistant_index - 1, -1, -1):
        entry = history[i]
        if isinstance(entry, dict) and entry.get('role') == 'user':
            user_idx = i
            break
    if user_idx is None:
        return None
    user_entry = history[user_idx]
    versions = _reply_versions(user_entry)
    if not versions:
        # Legacy conversation: the single stored reply is the version list.
        versions = [_reply_record(assistant)]
        user_entry['replies'] = versions
        user_entry['reply_index'] = 0
    if version_index < 0 or version_index >= len(versions):
        return None
    chosen = versions[version_index]
    assistant['content'] = chosen.get('content') or ''
    attachments = list(chosen.get('attachments') or [])
    if attachments:
        assistant['attachments'] = attachments
    else:
        assistant.pop('attachments', None)
    web = chosen.get('web')
    if isinstance(web, dict):
        assistant['web'] = copy.deepcopy(web)
    else:
        assistant.pop('web', None)
    user_entry['reply_index'] = version_index
    return {
        'assistant_index': assistant_ordinal,
        'version_index': version_index,
        'versions': len(versions),
        'content': assistant['content'],
        'attachments': attachments,
        # ``None`` explicitly clears the previous version's timeline.
        'web': copy.deepcopy(web) if isinstance(web, dict) else None,
    }


def _history_version_info(history: List[dict]) -> List[dict]:
    """Version metadata for every assistant entry, keyed by assistant ordinal.

    Sent with ``message:complete`` so a bubble that streamed in this tab can
    grow its version switcher without reloading the whole conversation.
    """
    info: List[dict] = []
    ordinal = -1
    for i, entry in enumerate(history or []):
        if not isinstance(entry, dict) or entry.get('role') != 'assistant':
            continue
        ordinal += 1
        user_entry = None
        for j in range(i - 1, -1, -1):
            prev = history[j]
            if isinstance(prev, dict) and prev.get('role') == 'user':
                user_entry = prev
                break
        versions = _reply_versions(user_entry)
        info.append({
            'index': ordinal,
            'versions': len(versions) if versions else 0,
            'vindex': _version_index(user_entry, len(versions)) if versions else 0,
        })
    return info


def _flatten_prompt(content: Any) -> str:
    """Plain prompt text of a history ``content`` (string or multimodal list)."""
    if isinstance(content, list):
        content = next(
            (c.get('text', '') for c in content
             if isinstance(c, dict) and c.get('type') == 'text'),
            '',
        )
    return (content or '').strip()


def create_server(session_manager, host='0.0.0.0', port=8080, no_browser=False,
                  i18n: Optional[Any] = None, plugin_manager: Optional[Any] = None,
                  vision: Optional[Any] = None, main_supports_vision: bool = False,
                  auth_config: Optional[dict] = None, auth_enabled: bool = True):
    import socketio
    from fastapi import FastAPI, Request, File, UploadFile, HTTPException
    from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
    from fastapi.staticfiles import StaticFiles

    from . import settings as settings_api
    from . import personas as personas_api
    from .auth import AuthManager, LOCAL_ACCOUNT

    sio = socketio.AsyncServer(async_mode='asgi', cors_allowed_origins=None)
    app = FastAPI(title="Chiyuki WebUI")

    # ------------------------------------------------------------- accounts
    # ``auth`` decides who may talk to this port; ``_sid_accounts`` remembers
    # which account a socket belongs to so every handler can scope its data.
    auth = AuthManager(auth_config, enabled=auth_enabled)
    _migrate_legacy_ai_avatar(auth.store.avatars_dir)
    _sid_accounts: Dict[str, dict] = {}
    _sid_lock = threading.Lock()

    def _owner_room(owner: Optional[str]) -> str:
        return f"user:{owner or 'legacy'}"

    def _account_of(sid: str) -> Optional[dict]:
        with _sid_lock:
            return _sid_accounts.get(sid)

    def _owner_of(sid: str) -> Optional[str]:
        account = _account_of(sid)
        return account.get("uid") if account else None

    def _request_owner(request) -> Optional[str]:
        account = auth.account_from_request(request)
        if account is None:
            return None
        return account.get("uid")

    def _require_admin(request) -> bool:
        if not auth.enabled:
            return True
        return auth.is_admin(auth.account_from_request(request))

    _AUTH_ERRORS = {
        "invalid_credentials": _i18n_t("web_ui_51d8be6e80", "用户名或密码不正确 (invalid username or password)"),
        "too_many_attempts": _i18n_t("web_ui_87699dcdfa", "尝试次数过多，请稍后再试 (too many attempts)"),
        "registration_closed": _i18n_t("web_ui_924754380d", "注册已关闭，请联系管理员 (registration closed)"),
        "invalid_code": _i18n_t("web_ui_53f7cdd0b6", "邀请码不正确 (invalid registration code)"),
        "auth_disabled": _i18n_t("web_ui_3e23c7da41", "账号系统已关闭 (accounts are disabled)"),
        "unauthorized": _i18n_t("web_ui_e882d4c071", "请先登录 (login required)"),
        "forbidden": _i18n_t("web_ui_02061581c4", "需要管理员权限 (admin only)"),
    }

    def _auth_error(code: str, status_code: int = 200) -> JSONResponse:
        return JSONResponse({
            "success": False, "code": code,
            "error": _AUTH_ERRORS.get(code, code),
        }, status_code=status_code)

    PUBLIC_API_PREFIXES = ("/api/auth/",)
    ADMIN_PREFIXES = ("/api/admin/", "/api/memory/", "/api/remote-artifacts/")
    ADMIN_GET_PATHS = {
        "/api/settings/config", "/api/settings/global", "/api/settings/plugins",
        "/api/settings/plugins/manage",
    }
    ADMIN_POST_PATHS = {"/api/settings/config", "/api/settings/config/parse",
                        "/api/settings/general", "/api/settings/plugins/manage",
                        "/api/settings/plugins/reload"}

    @app.middleware("http")
    async def _auth_middleware(request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)

        is_public = any(path.startswith(prefix) for prefix in PUBLIC_API_PREFIXES)
        account = auth.account_from_request(request)
        if auth.enabled and account is None and not is_public:
            response = _auth_error("unauthorized", 401)
            return response

        needs_admin = path.startswith(ADMIN_PREFIXES) or path in ADMIN_GET_PATHS
        if request.method not in ("GET", "HEAD", "OPTIONS") \
                and path in ADMIN_POST_PATHS:
            needs_admin = True
        if needs_admin and auth.enabled and not auth.is_admin(account):
            return _auth_error("forbidden", 403)

        # Cheap CSRF gate: a browser always sends Origin on a cross-site POST,
        # so a mismatch means the request did not come from our own page.
        if auth.enabled and request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin:
                host = request.headers.get("host", "")
                if origin.split("://", 1)[-1] != host:
                    return _auth_error("forbidden", 403)

        try:
            request.state.account = account
        except Exception:
            pass
        return await call_next(request)

    # In-flight ``ask_user`` questions, keyed by a per-question id. The agent
    # turn blocks on ``event`` while the client answers via ``ask:answer``.
    _pending_asks: Dict[str, Dict[str, Any]] = {}
    _asks_lock = threading.Lock()

    # Signals that the effective mode registry changed (a plugin was loaded /
    # reloaded / disabled, or an admin edited a mode). The socket server loop
    # is captured on the first client connect because ``create_server`` itself
    # runs before uvicorn starts the event loop.
    _mode_loop: Dict[str, Any] = {"loop": None}

    def _broadcast_modes(payload: Dict[str, Any]) -> None:
        loop = _mode_loop.get("loop")
        if loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(
                sio.emit('modes:updated', payload), loop)
        except Exception as exc:
            log.debug(f"modes:updated emit failed: {exc}")

    mode_manager = getattr(session_manager, "_mode_manager", None)
    if mode_manager is not None:
        try:
            mode_manager.subscribe(_broadcast_modes)
        except Exception:
            log.exception(_i18n_t("web_ui_bf2bbb6d81", "订阅模式变更失败"))

    # The same live-update channel for the composer's model selector: any
    # switch (/model, admin panel, socket selector) broadcasts the active
    # preset to every open tab without leaking API keys.
    _model_loop: Dict[str, Any] = {"loop": None}

    def _broadcast_models(payload: Dict[str, Any]) -> None:
        loop = _model_loop.get("loop")
        if loop is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(
                sio.emit('models:updated', payload), loop)
        except Exception as exc:
            log.debug(f"models:updated emit failed: {exc}")

    try:
        from src.model_presets import get_model_manager

        get_model_manager().subscribe(_broadcast_models)
    except Exception:
        log.exception(_i18n_t("web_ui_6a1e4f3c72", "订阅模型变更失败"))

    # Abort flags for running turns, keyed by session id. The worker thread
    # polls its event between stream chunks. The stop button's *first* press
    # deliberately leaves this alone (it cancels through the turn token, so the
    # running tool is not killed); the *second* press -- and ``/stop`` -- set it
    # for the immediate, everything-dies stop.
    _abort_events: Dict[str, threading.Event] = {}
    _abort_lock = threading.Lock()

    # The turn currently streaming into each session. The stop button uses it
    # to *detach* a turn whose tool refuses to end (``_abandon_stream``): the
    # session is unlocked at once, while the orphaned worker keeps running in
    # the background and every late event / answer it produces is discarded.
    _streams: Dict[str, Dict[str, Any]] = {}
    _streams_lock = threading.Lock()

    def _new_stream_state(session_id: str) -> Dict[str, Any]:
        """Bookkeeping for one streamed turn (shared with its worker)."""
        return {"session_id": session_id, "abandoned": False}

    # Sessions that currently have a turn in flight (ref-counted). Lets
    # ``switch_session`` tell a client that just navigated to the session to
    # show the processing state, even if it missed the streamed events.
    _running_turns: Dict[str, int] = {}
    _running_lock = threading.Lock()

    def _running_inc(session_id: str):
        with _running_lock:
            _running_turns[session_id] = _running_turns.get(session_id, 0) + 1

    def _running_dec(session_id: str):
        with _running_lock:
            left = _running_turns.get(session_id, 0) - 1
            if left > 0:
                _running_turns[session_id] = left
            else:
                _running_turns.pop(session_id, None)

    def _is_running(session_id: str) -> bool:
        with _running_lock:
            return _running_turns.get(session_id, 0) > 0

    # ------------------------------------------------------------------ queue
    # Prompts typed while a turn is running. The composer stays usable and the
    # message is parked here (bounded, oldest first), but it no longer waits for
    # the running turn to finish on its own: parking a prompt *preempts* that
    # turn (``_interrupt_turns``), which ends right after the tool call it was
    # executing completes. The parked prompts are then sent immediately by
    # ``_drain_queue`` - so a long tool chain never makes the user wait just to
    # add a thought. The model still sees one prompt at a time instead of two
    # interleaved streams.
    _queues: Dict[str, List[Dict[str, Any]]] = {}
    _queue_lock = threading.Lock()

    def _queue_limit() -> int:
        try:
            return int(settings_api.get_queue_settings().get("max_pending", 5))
        except Exception:
            return 5

    def _queue_batch() -> bool:
        try:
            return bool(settings_api.get_queue_settings().get("batch", True))
        except Exception:
            return True

    def _queue_items(session_id: str) -> List[Dict[str, Any]]:
        """Public view of the queue (safe to serialize to the client)."""
        with _queue_lock:
            items = _queues.get(session_id) or []
            return [
                {
                    "id": item["id"],
                    "text": item.get("display") or item.get("message") or "",
                    "attachments": list(item.get("attachments") or []),
                }
                for item in items
            ]

    def _queue_add(session_id: str, item: Dict[str, Any]) -> Tuple[bool, int, int]:
        """Append one pending prompt. Returns ``(ok, size, limit)``."""
        limit = _queue_limit()
        with _queue_lock:
            items = _queues.setdefault(session_id, [])
            if len(items) >= limit:
                return False, len(items), limit
            items.append(item)
            return True, len(items), limit

    def _queue_take(session_id: str) -> Optional[List[Dict[str, Any]]]:
        """Pop the next unit of work: every item when batching, else the first."""
        with _queue_lock:
            items = _queues.get(session_id)
            if not items:
                _queues.pop(session_id, None)
                return None
            if _queue_batch():
                taken = list(items)
                _queues.pop(session_id, None)
                return taken
            taken = [items.pop(0)]
            if not items:
                _queues.pop(session_id, None)
            return taken

    def _queue_has(session_id: str, item_id: str) -> bool:
        """Whether a parked prompt is still waiting (not taken by a drain)."""
        with _queue_lock:
            return any(item.get("id") == item_id
                       for item in (_queues.get(session_id) or ()))

    def _queue_remove(session_id: str, item_id: str) -> bool:
        with _queue_lock:
            items = _queues.get(session_id)
            if not items:
                return False
            for index, item in enumerate(items):
                if item.get("id") == item_id:
                    items.pop(index)
                    if not items:
                        _queues.pop(session_id, None)
                    return True
        return False

    def _queue_clear(session_id: str) -> int:
        with _queue_lock:
            items = _queues.pop(session_id, None) or []
            return len(items)

    async def _emit_queue(session_id: str, to: Optional[str] = None) -> None:
        """Push the queue of a session to every tab watching it."""
        payload = {
            'session_id': session_id,
            'items': _queue_items(session_id),
            'max': _queue_limit(),
        }
        try:
            if to:
                # The sender may not have joined the room yet (first prompt of
                # a brand-new session), so always answer it directly as well.
                await sio.emit('queue:updated', payload, to=to)
            await sio.emit('queue:updated', payload, room=_session_room(session_id))
        except Exception as exc:  # never let a UI notification break a turn
            log.debug(f"queue:updated emit failed: {exc}")

    def _merge_queue_payload(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Fold queued prompts into one turn payload, preserving their order."""
        if len(items) == 1:
            only = items[0]
            return {
                'message': only.get('message') or '',
                'display': only.get('display') or only.get('message') or '',
                'attachments': list(only.get('attachments') or []),
                'image_ids': list(only.get('image_ids') or []),
            }
        attachments: List[Dict[str, Any]] = []
        image_ids: List[str] = []
        for item in items:
            attachments.extend(item.get('attachments') or [])
            image_ids.extend(item.get('image_ids') or [])
        return {
            'message': "\n\n".join(str(item.get('message') or '') for item in items),
            'display': "\n".join(
                str(item.get('display') or item.get('message') or '') for item in items
            ),
            'attachments': attachments[:MAX_ATTACHMENTS],
            'image_ids': image_ids,
        }

    # A send handler owns its session from the first prompt until the pending
    # queue is empty, so a message typed in the tiny gap between two turns can
    # never start a second, interleaved turn. ``_is_running`` alone is not
    # enough: it is false for the few milliseconds between ``_running_dec`` of
    # one turn and ``_running_inc`` of the next one.
    #
    # The owner is a token, not a flag: the stop button can release a turn that
    # was detached (its worker is still stuck on a tool), and that worker must
    # not release -- or drain for -- whoever claimed the session afterwards.
    _turn_owners: Dict[str, str] = {}
    _turn_owner_lock = threading.Lock()

    def _claim_turn(session_id: str) -> Optional[str]:
        with _turn_owner_lock:
            if _turn_owners.get(session_id):
                return None
            token = uuid.uuid4().hex
            _turn_owners[session_id] = token
            return token

    def _claim_or_queue(session_id: str, item: Dict[str, Any],
                        s: Optional[Any] = None) -> Dict[str, Any]:
        """Claim the session for a new turn, or park the prompt in its queue.

        Both decisions are made under one lock: a prompt can never be appended
        to the queue *after* the current owner already checked it was empty
        (which would strand it until the next unrelated turn).

        Parking a prompt preempts the running turn (see
        :meth:`_interrupt_active_turns`): it ends at its next safe boundary
        instead of running to completion, and the queue is drained right after.
        """
        with _turn_owner_lock:
            if _turn_owners.get(session_id) or _is_running(session_id):
                ok, size, limit = _queue_add(session_id, item)
                if ok and s is not None:
                    _interrupt_active_turns(s, session_id, item.get("id"))
                return {"claimed": False, "ok": ok, "size": size, "limit": limit}
            token = uuid.uuid4().hex
            _turn_owners[session_id] = token
            return {"claimed": True, "token": token}

    def _release_turn(session_id: str, token: Optional[str] = None) -> None:
        """Give up ownership; with ``token`` only if it is still ours."""
        with _turn_owner_lock:
            if token is None or _turn_owners.get(session_id) == token:
                _turn_owners.pop(session_id, None)

    def _release_turn_and_pending(session_id: str,
                                  token: Optional[str] = None) -> bool:
        """Release ownership, reporting whether prompts slipped in meanwhile."""
        with _turn_owner_lock:
            if token is None or _turn_owners.get(session_id) == token:
                _turn_owners.pop(session_id, None)
            with _queue_lock:
                return bool(_queues.get(session_id))

    def _release_session_asks(session_id: str) -> None:
        """Release every pending ``ask_user`` question of a session.

        The blocked tool resumes immediately with an empty answer instead of
        sitting out its full timeout, and the live card is marked as answered so
        a late click cannot submit anything into a turn that no longer exists.
        """
        released: List[str] = []
        with _asks_lock:
            for ask_id, entry in list(_pending_asks.items()):
                owner = entry.get('session_id')
                if owner != session_id:
                    continue
                _pending_asks.pop(ask_id, None)
                entry['holder']['answer'] = ''
                entry['event'].set()
                released.append(ask_id)
        if not released:
            return
        with _live_lock:
            for live in _live_turns.values():
                for part in live.get('parts', []):
                    if part.get('type') == 'ask' and part.get('id') in released:
                        part['answered'] = True
                        part['answer'] = ''

    def _stop_session_turns(session_id: str, s,
                            drop_queue: bool = True) -> int:
        """Stop everything a session is doing right now.

        ``request_stop`` cuts the main-model stream, terminates tools that
        registered a cancellation hook (``execute_shell`` kills its process
        group) and releases pending questions; ``_abort_events`` keeps older
        stop paths working. Prompts parked in the pending queue are dropped too
        - "stop" must not immediately fire them - unless ``drop_queue`` is
        false: the stop button uses that when it escalates on its own, because
        a prompt typed *after* the press is new intent and must run once the
        session unlocks (the press already dropped everything older).
        """
        with _abort_lock:
            event = _abort_events.get(session_id)
        if event is not None:
            event.set()
        count = 0
        request_stop = getattr(s, 'request_stop', None)
        if callable(request_stop):
            try:
                count = int(request_stop() or 0)
            except Exception:
                log.exception("request_stop failed")
                count = 0
        if drop_queue:
            _queue_clear(session_id)
        _release_session_asks(session_id)
        return count

    def _soft_stop_session_turns(session_id: str, s) -> int:
        """First press of the stop button: end the turn at its next boundary.

        Unlike ``_stop_session_turns`` this never kills anything: the tool that
        is executing finishes its call and only the round that would follow it
        is dropped (``ChatSession.soft_stop_turns``).

        This is only the *first* step of the stop button: ``abort_message``
        keeps waiting for the stream afterwards, kills what is still running
        once the grace expires and detaches the turn if even that does not end
        it -- so a stuck tool can never leave the session locked.

        The frontend's ``_abort_events`` entry is deliberately *not* set here:
        :class:`~src.cancellation.TurnCancel` treats that raw event as a hard
        cancel and would fire every registered killer, undoing the softness.
        """
        soft = getattr(s, 'soft_stop_turns', None)
        if not callable(soft):
            # A session object without the soft-stop API: keep the old,
            # hard-stop behaviour rather than leaving the button dead.
            return _stop_session_turns(session_id, s)
        try:
            count = int(soft() or 0)
        except Exception:
            log.exception("soft_stop_turns failed")
            return 0
        if count:
            _release_session_asks(session_id)
        return count

    def _abandon_stream(session_id: str) -> Optional[List[Dict[str, Any]]]:
        """Detach the running turn from its session; unlock the composer now.

        Called when the stop button has already asked for a stop, killed what it
        could, and the turn *still* has not ended -- a tool that ignores every
        killer (an in-process blocking call) cannot be interrupted from here.
        Rather than leaving the session "generating" forever (new prompts queue
        up, the stop button never goes away), the turn is orphaned: the session
        is released as if it had finished, while the worker keeps running in the
        background and everything it produces afterwards is discarded
        (``_stream_turn`` checks ``abandoned`` before every emit and before
        committing history).

        Returns the tool parts that were still running, so the caller can tell
        the browser they were terminated, or ``None`` when there was nothing to
        detach.
        """
        with _streams_lock:
            state = _streams.pop(session_id, None)
            if state is None or state.get("abandoned"):
                return None
            state["abandoned"] = True
        with _abort_lock:
            event = _abort_events.pop(session_id, None)
        if event is not None:
            event.set()
        pending_tools: List[Dict[str, Any]] = []
        with _live_lock:
            live = _live_turns.get(session_id) or {}
            for part in live.get('parts') or []:
                if (part.get('type') == 'tool'
                        and part.get('status') in ('streaming', 'queued', 'running')):
                    pending_tools.append({"id": part.get('id'),
                                          "name": part.get('name')})
        _live_finish(session_id)
        _running_dec(session_id)
        _release_session_asks(session_id)
        # The orphaned worker still holds the session's owner token: free it so
        # the next prompt can start. Its own ``finally`` compares tokens, so it
        # will not release whoever claimed the session afterwards.
        _release_turn(session_id)
        return pending_tools

    async def _wait_stream_end(session_id: str, timeout: float) -> bool:
        """Wait (briefly) for the session's streamed turn to finish unwinding.

        The stream registry -- not ``ChatSession.is_generating`` -- is the
        authoritative signal here: a *detached* turn keeps its session token
        alive until the stuck tool finally returns, so ``is_generating`` would
        still report ``True`` for a session that is already usable again.
        """
        deadline = time.monotonic() + max(float(timeout or 0), 0.0)
        while True:
            with _streams_lock:
                streaming = session_id in _streams
            if not streaming:
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.05)

    def _interrupt_active_turns(s, session_id: str,
                                item_id: Optional[str] = None) -> int:
        """Preempt a running turn for a prompt that just arrived.

        Unlike ``_stop_session_turns`` this is a *soft* stop: the model stream
        is aborted and no further tool round is started, but the tool call that
        is already executing is allowed to finish (a message typed mid-``ls``
        must not lose the command's side effect). The queued prompt is then sent
        by ``_drain_queue`` as soon as the cut turn returns.

        A blocked ``ask_user`` of this session is released with an empty answer:
        the user chose to send a new prompt instead of answering, and keeping
        the tool blocked for its full timeout would defeat the preemption.

        ``item_id`` guards the edge where a drain already picked this prompt up
        between queueing it and getting here: the only turn left to interrupt
        would be the one answering it, so it is left alone.
        """
        if item_id is not None and not _queue_has(session_id, item_id):
            return 0
        interrupt = getattr(s, 'interrupt_turns', None)
        if not callable(interrupt):
            return 0
        try:
            count = int(interrupt() or 0)
        except Exception:
            log.exception("interrupt_turns failed")
            return 0
        if count:
            _release_session_asks(session_id)
        return count

    def _prepare_process_exit() -> None:
        """做 ``main()`` 在 uvicorn 退出后本来会做的收尾工作。

        重启 / 关闭走的是 ``os.execv`` / ``os._exit``，``atexit`` 不会执行，
        所以这里显式停掉会话任务（顺带杀掉工具子进程）、触发
        ``app:shutdown``、卸载插件并停掉远程宿主。
        """
        cleanup = lifecycle.cleanup_runtime(
            hooks=getattr(session_manager, "_hook_manager", None),
            plugins=plugin_manager,
            sessions=session_manager.sessions_snapshot,
        )
        cleanup()

    def _sessions_payload(owner=None) -> list:
        """Session summaries stamped with the live ``running`` flag."""
        sessions = session_manager.list_sessions(owner)
        with _running_lock:
            for item in sessions:
                item['running'] = _running_turns.get(item['id'], 0) > 0
        return sessions

    def _state_for(owner=None) -> dict:
        return _state_payload(session_manager, _is_running, owner)

    async def _emit_sessions_updated(owner=None) -> None:
        """Push a session list to its owner's tabs only.

        ``owner`` may be ``None`` (legacy store). Passing the sentinel
        ``session_manager.known_owners()`` result is handled by the loop below.
        """
        try:
            await sio.emit('sessions:updated',
                           {'sessions': _sessions_payload(owner)},
                           room=_owner_room(owner))
        except Exception as exc:
            log.debug(f"sessions:updated emit failed: {exc}")

    async def _emit_sessions_to_all() -> None:
        for owner in session_manager.known_owners():
            await _emit_sessions_updated(owner)

    async def _emit_state_updated(owner=None) -> None:
        try:
            await sio.emit('state:updated', _state_for(owner),
                           room=_owner_room(owner))
        except Exception as exc:
            log.debug(f"state:updated emit failed: {exc}")

    async def _emit_workspaces_updated(owner=None) -> None:
        try:
            await sio.emit('workspaces:updated',
                           {'workspaces': session_manager.workspace_summaries(owner)},
                           room=_owner_room(owner))
        except Exception as exc:
            log.debug(f"workspaces:updated emit failed: {exc}")

    async def _broadcast_busy(session_id: str) -> None:
        """Tell the session's owner whether it has a turn in flight.

        Room-scoped to the account that owns the conversation: the sidebar of
        *that* account shows every one of its sessions, another account must
        not even learn this session id exists.
        """
        try:
            await sio.emit('session:busy', {
                'session_id': session_id,
                'running': _is_running(session_id),
            }, room=_owner_room(session_manager.owner_of(session_id)))
        except Exception as exc:  # never let a UI notification break a turn
            log.debug(f"session:busy emit failed: {exc}")

    # Live turn state, keyed by session id. A client that refreshes (or opens
    # another tab) mid-turn receives this snapshot through ``session:switched``
    # so it can rebuild the partial thinking / tool / answer blocks instead of
    # showing an empty conversation until the turn completes. Stream events are
    # broadcast to a per-session room rather than the originating socket, so a
    # reconnected client keeps receiving them.
    _live_turns: Dict[str, Dict[str, Any]] = {}
    _live_lock = threading.RLock()
    _live_emit_locks: Dict[str, asyncio.Lock] = {}

    def _session_room(session_id: str) -> str:
        return f"session:{session_id}"

    def _live_emit_lock(session_id: str) -> asyncio.Lock:
        lock = _live_emit_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            _live_emit_locks[session_id] = lock
        return lock

    def _live_start(session_id: str, user_text: Optional[str],
                    attachments: Optional[List[dict]] = None,
                    append_user: bool = True) -> None:
        _live_emit_lock(session_id)
        with _live_lock:
            _live_turns[session_id] = {
                "user": ({"text": user_text or "", "attachments": list(attachments or [])}
                         if user_text is not None else None),
                "append_user": bool(append_user),
                "started_at": int(time.time() * 1000),
                "thinking_active": False,
                "thinking_done": False,
                "thinking_started_at": None,
                "thinking_elapsed_ms": 0,
                "blocks": {},
                "parts": [],
                "answer_id": None,
            }

    def _live_apply(session_id: str, event: str, payload: dict) -> None:
        """Fold one streamed event into the session's live snapshot."""
        with _live_lock:
            live = _live_turns.get(session_id)
            if live is None:
                return
            parts = live["parts"]
            if event == "thinking:start":
                live["thinking_active"] = True
                live["thinking_done"] = False
                if live["thinking_started_at"] is None:
                    live["thinking_started_at"] = int(time.time() * 1000)
            elif event == "thinking:summary_chunk":
                step = int(payload.get("step") or 0)
                live["blocks"][step] = live["blocks"].get(step, "") + (payload.get("text") or "")
                live["thinking_active"] = True
                if live["thinking_started_at"] is None:
                    live["thinking_started_at"] = int(time.time() * 1000)
            elif event == "thinking:block":
                step = int(payload.get("step") or 0)
                live["blocks"][step] = payload.get("summary") or live["blocks"].get(step, "")
            elif event == "thinking:end":
                live["thinking_active"] = False
                live["thinking_done"] = True
                if live["thinking_started_at"] is not None:
                    live["thinking_elapsed_ms"] += int(time.time() * 1000) - live["thinking_started_at"]
                    live["thinking_started_at"] = None
            elif event == "answer:start":
                last = parts[-1] if parts else None
                if not last or last.get("type") != "answer" or last.get("text"):
                    answer_id = uuid.uuid4().hex
                    parts.append({"type": "answer", "id": answer_id, "text": ""})
                    live["answer_id"] = answer_id
                else:
                    live["answer_id"] = last["id"]
            elif event == "answer:chunk":
                if live["answer_id"] is None or not parts or parts[-1].get("type") != "answer":
                    answer_id = uuid.uuid4().hex
                    parts.append({"type": "answer", "id": answer_id, "text": ""})
                    live["answer_id"] = answer_id
                parts[-1]["text"] += payload.get("text") or ""
            elif event == "tool:streaming":
                # The name may be announced more than once while it streams in
                # fragments, so update the existing placeholder instead of
                # stacking a new card per fragment.
                tool_id = str(payload.get("id") or "")
                name = payload.get("name") or ""
                existing = next(
                    (p for p in reversed(parts)
                     if p.get("type") == "tool" and p.get("id") == tool_id),
                    None,
                )
                if existing is not None:
                    if name:
                        existing["name"] = name
                else:
                    parts.append({
                        "type": "tool",
                        "id": tool_id,
                        "name": name,
                        "args": None,
                        "status": "streaming",
                    })
            elif event == "tool:args":
                # Raw argument JSON streams in deltas. Keep the accumulated
                # text on the part so a client that reconnects mid-call can
                # still render the preview it missed.
                tool_id = str(payload.get("id") or "")
                text = payload.get("text") or ""
                for part in reversed(parts):
                    if part.get("type") == "tool" and part.get("id") == tool_id:
                        part["args_raw"] = (part.get("args_raw") or "") + text
                        break
            elif event == "tool:ready":
                # The model finished this call's arguments, but the executor may
                # not have reached it yet (tools of one round run one at a time).
                # ``queued`` is what the card shows instead of the misleading
                # "Receiving…" the streaming placeholder would otherwise keep.
                tool_id = str(payload.get("id") or "")
                for part in reversed(parts):
                    if part.get("type") == "tool" and part.get("id") == tool_id:
                        if part.get("status") == "streaming":
                            part["status"] = "queued"
                        if payload.get("name"):
                            part["name"] = payload["name"]
                        break
            elif event == "tool:exec":
                tool_id = str(payload.get("id") or "")
                # Upgrade an existing streaming / queued placeholder if present.
                upgraded = False
                for part in reversed(parts):
                    if part.get("type") == "tool" and part.get("id") == tool_id and part.get("status") in ("streaming", "queued"):
                        # The executor always knows the final name — prefer it
                        # over whatever partial name the stream had revealed.
                        if payload.get("name"):
                            part["name"] = payload["name"]
                        part["args"] = payload.get("arguments")
                        # The parsed arguments now supersede the raw streamed
                        # text; drop the preview buffer to keep the snapshot
                        # small.
                        part.pop("args_raw", None)
                        part["status"] = "running"
                        upgraded = True
                        break
                if not upgraded:
                    parts.append({
                        "type": "tool",
                        "id": tool_id,
                        "name": payload.get("name") or "",
                        "args": payload.get("arguments"),
                        "status": "running",
                    })
            elif event == "tool:result":
                tool_id = str(payload.get("id") or "")
                for part in reversed(parts):
                    if part.get("type") == "tool" and part.get("id") == tool_id:
                        if payload.get("name"):
                            part["name"] = payload["name"]
                        part["output"] = payload.get("output") or ""
                        part["status"] = "done"
                        # The final payload supersedes the live feed.
                        part.pop("output_live", None)
                        break
            elif event == "tool:output":
                # Progressive output of a running tool. Without a call id the
                # target is the newest running card -- tools execute one at a
                # time per turn, so that is the call that produced the chunk.
                tool_id = str(payload.get("id") or "")
                text = payload.get("text") or ""
                for part in reversed(parts):
                    if part.get("type") != "tool":
                        continue
                    hit = (part.get("id") == tool_id
                           and part.get("status") != "done") if tool_id \
                        else (part.get("status") == "running")
                    if hit:
                        part["output_live"] = (part.get("output_live") or "") + text
                        break
            elif event == "ask:start":
                parts.append({
                    "type": "ask",
                    "id": str(payload.get("id") or ""),
                    "question": payload.get("question") or "",
                    "options": list(payload.get("options") or []),
                    "multi": bool(payload.get("multi")),
                    "answered": False,
                    "answer": "",
                })

    def _live_snapshot_locked(session_id: str) -> Optional[dict]:
        live = _live_turns.get(session_id)
        if live is None:
            return None
        active = bool(live["thinking_active"])
        elapsed = live["thinking_elapsed_ms"]
        started = live["thinking_started_at"]
        if active and started is not None:
            elapsed += int(time.time() * 1000) - started
        return {
            "user": copy.deepcopy(live["user"]),
            "append_user": live["append_user"],
            "started_at": live["started_at"],
            "thinking": {
                "active": active,
                "done": bool(live["thinking_done"]) and not active,
                "elapsed_ms": elapsed,
                "blocks": [
                    {"step": step, "raw": live["blocks"][step]}
                    for step in sorted(live["blocks"])
                ],
            },
            "parts": copy.deepcopy(live["parts"]),
        }

    def _live_switch_state(session_id: str, history: list) -> tuple:
        """Snapshot the live turn and history atomically for ``switch_session``."""
        with _live_lock:
            return _live_snapshot_locked(session_id), list(history)

    def _live_web_record(session_id: str, answer: str) -> Optional[dict]:
        """Capture everything the WebUI showed for a completed assistant turn.

        ``conversation_history`` intentionally keeps only model-facing text.
        The UI-only ``web`` field stores the displayed thinking summaries, all
        tool arguments/results, questions and intermediate/final answer parts.
        ``ChatSession`` strips this field before sending history to the model.
        """
        with _live_lock:
            snapshot = _live_snapshot_locked(session_id)
        if snapshot is None:
            return None
        parts = copy.deepcopy(snapshot.get('parts') or [])
        # Non-streaming sessions deliberately emitted no answer events. Add the
        # canonical final answer after the captured thinking/tool timeline.
        if answer and not any(part.get('type') == 'answer' for part in parts):
            parts.append({
                'type': 'answer', 'id': uuid.uuid4().hex, 'text': answer,
            })
        thinking = copy.deepcopy(snapshot.get('thinking') or {})
        thinking['active'] = False
        thinking['done'] = bool(thinking.get('done') or thinking.get('blocks'))
        return {'thinking': thinking, 'parts': parts}

    def _live_commit(session_id: str, record) -> None:
        """Finish the live turn and append its final history entries atomically.

        The worker flushes all pending stream events before calling this, so a
        client that switches during the commit either sees the live snapshot
        with the old history, or the new history without the live turn — never
        both (which would duplicate the turn).
        """
        with _live_lock:
            _live_turns.pop(session_id, None)
            record()

    def _live_finish(session_id: str) -> None:
        with _live_lock:
            _live_turns.pop(session_id, None)

    def _live_sent_files(session_id: str) -> List[dict]:
        """Files this turn already delivered (read from the live snapshot)."""
        with _live_lock:
            live = _live_turns.get(session_id)
            return _sent_files_from_parts((live or {}).get("parts") or [])

    # Compaction notifications travel through the hook bus (plugins emit
    # ``context:compacted``); this listener forwards them to the socket of the
    # turn running on the same worker thread so the browser can show the
    # generated summary immediately.
    _turn_notify = threading.local()

    def _on_context_compacted(summary: str = "", removed: int = 0,
                              remaining: int = 0, **_kwargs):
        emit_safe = getattr(_turn_notify, "emit", None)
        if emit_safe is None:
            return
        emit_safe('context:compacted', {
            'session_id': getattr(_turn_notify, 'session_id', None),
            'summary': summary or '',
            'removed': int(removed or 0),
            'remaining': int(remaining or 0),
        })

    # Live output of a tool that streams while it runs (``execute_shell`` with
    # ``live_output: true``). The hook fires on the turn's worker thread, so the
    # same thread-local emitter routes the chunk to the browser tab watching
    # that turn. ``call_id`` is what lets the card tell which tool it belongs to
    # -- two shells in one round share the socket but not a card.
    def _on_tool_live_output(text: str = "", call_id: str = "", **_kwargs):
        emit_safe = getattr(_turn_notify, "emit", None)
        if emit_safe is None or not text:
            return
        emit_safe('tool:output', {
            'session_id': getattr(_turn_notify, 'session_id', None),
            'id': call_id or '',
            'text': text,
        })

    if plugin_manager is not None:
        hook_manager = getattr(getattr(plugin_manager, "ctx", None), "hook_manager", None)
        if hook_manager is not None:
            # ``owner=object()`` keeps the listener ungated by per-session
            # profile plugin allowlists (it is a UI notification, not a
            # capability).
            hook_manager.on('context:compacted', _on_context_compacted,
                            owner=object())
            hook_manager.on('tool:live_output', _on_tool_live_output,
                            owner=object())

    def _reload_web_i18n_if_changed() -> None:
        """Reload WebUI translations when the JSON file changed on disk.

        ``get_i18n`` caches instances for the whole process; without this a
        wording fix in ``plugins/i18n/web_ui/*.json`` would only show up after
        restarting the bot. Reloading on page load keeps it a plain refresh.
        """
        if i18n is None:
            return
        path = getattr(i18n, "_path", None)
        catalog_stamp = getattr(i18n, "catalog_stamp", None)
        try:
            stamp = catalog_stamp() if callable(catalog_stamp) else (
                path.stat().st_mtime if path is not None else None)
        except OSError:
            return
        if stamp is None or getattr(i18n, "_file_stamp", None) == stamp:
            return
        try:
            i18n.reload()
            setattr(i18n, "_file_stamp", stamp)
        except Exception as exc:  # pragma: no cover - defensive
            log.warning(_i18n_t("web_ui_22187a9840", "WebUI 翻译重载失败: %s"), exc)

    # -------------------------------------------------------------- accounts
    # Uploaded files are shared by name in the uploads directory; this index
    # remembers which account created each one so a download cannot be used to
    # read another account's attachment. Files predating accounts have no entry
    # and stay readable (single-user deployments keep working).
    UPLOADS_OWNERS_PATH = Path(__file__).resolve().parents[2] / "data" \
        / "plugin_data" / "Web" / "uploads_owners.json"
    _uploads_owner_lock = threading.Lock()

    def _load_uploads_owners() -> Dict[str, str]:
        try:
            return json.loads(UPLOADS_OWNERS_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_uploads_owners(mapping: Dict[str, str]) -> None:
        try:
            UPLOADS_OWNERS_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = UPLOADS_OWNERS_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(mapping, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(UPLOADS_OWNERS_PATH)
        except Exception:
            pass

    def _set_upload_owner(file_id: str, owner: Optional[str]) -> None:
        if not file_id:
            return
        with _uploads_owner_lock:
            mapping = _load_uploads_owners()
            mapping[file_id] = owner or ""
            # Keep the index from growing without bound.
            if len(mapping) > 20000:
                mapping = dict(list(mapping.items())[-10000:])
            _save_uploads_owners(mapping)

    def _upload_allowed(file_id: str, account: Optional[dict]) -> bool:
        if not auth.enabled or auth.is_admin(account):
            return True
        if not file_id:
            return False
        with _uploads_owner_lock:
            mapping = _load_uploads_owners()
        owner = (account or {}).get("uid")
        if file_id not in mapping:
            # Pre-account upload: readable by admins only.
            return auth.is_admin(account)
        return mapping.get(file_id, "") == (owner or "")

    def _client_ip(request) -> str:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return getattr(getattr(request, "client", None), "host", "") or ""

    def _prompt_username(sid: Optional[str],
                         session_id: Optional[str] = None) -> str:
        """Name injected into the turn so memory scopes per account.

        With accounts enabled this is the unique account name; without them it
        keeps the old behaviour (the ``web.user.name`` config value).
        """
        account = _account_of(sid) if sid else None
        if account and not account.get("legacy"):
            return str(account.get("username") or "")
        if session_id:
            owner = session_manager.owner_of(session_id)
            if owner:
                record = auth.store.find(owner)
                if record:
                    return str(record.get("username") or "")
        return settings_api.get_web_username()

    def _auth_result(account: Optional[dict], code: str,
                     status_code: int = 200) -> JSONResponse:
        if account is None:
            return _auth_error(code, status_code)
        return JSONResponse({"success": True, "account": account})

    @app.get("/api/auth/status")
    async def auth_status(request: Request):
        account = auth.account_from_request(request)
        payload = auth.status(account)
        payload["ai_avatar"] = _ai_avatar_info(auth.store.avatars_dir)
        if account:
            auth.note_seen(account.get("uid"))
        return payload

    @app.get("/api/auth/me")
    async def auth_me(request: Request):
        account = auth.account_from_request(request)
        return {"authenticated": bool(account), "account": account or None,
                "enabled": auth.enabled}

    @app.post("/api/auth/login")
    async def auth_login(request: Request):
        try:
            body = await request.json()
        except Exception:
            return _auth_error("invalid_credentials", 400)
        account, code = auth.login(
            str(body.get("username") or ""), str(body.get("password") or ""),
            _client_ip(request))
        if account is None:
            return _auth_error(code, 429 if code == "too_many_attempts" else 200)
        response = _auth_result(account, "")
        auth.set_login_cookie(response, account)
        return response

    @app.post("/api/auth/register")
    async def auth_register(request: Request):
        try:
            body = await request.json()
        except Exception:
            return _auth_error("invalid_credentials", 400)
        first_account = not auth.store.has_accounts()
        account, code = auth.register(
            str(body.get("username") or ""), str(body.get("password") or ""),
            str(body.get("code") or ""), _client_ip(request))
        if account is None:
            return _auth_error(code, 429 if code == "too_many_attempts" else 200)
        if first_account:
            # The very first account inherits whatever the single-user WebUI
            # had: sessions, workspaces and their files.
            try:
                session_manager.claim_legacy(account["uid"])
            except Exception as exc:
                log.exception(_i18n_t("web_ui_2fe1051e4d", "认领旧版 WebUI 数据失败: %s"), exc)
        response = _auth_result(account, "")
        auth.set_login_cookie(response, account)
        return response

    @app.post("/api/auth/logout")
    async def auth_logout():
        response = JSONResponse({"success": True})
        auth.clear_login_cookie(response)
        return response

    @app.post("/api/auth/password")
    async def auth_change_password(request: Request):
        account = auth.account_from_request(request)
        if account is None:
            return _auth_error("unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _auth_error("invalid_credentials", 400)
        old = str(body.get("old_password") or "")
        new = str(body.get("new_password") or "")
        stored = auth.store.find(account["uid"])
        if stored is None or not web_accounts.verify_password(old, stored.get("password", "")):
            return _auth_error("invalid_credentials", 403)
        try:
            ok = auth.store.set_password(account["uid"], new)
        except web_accounts.AccountError as exc:
            return JSONResponse({"success": False, "code": "weak_password",
                                 "error": str(exc)}, status_code=400)
        if not ok:
            return _auth_error("invalid_credentials", 400)
        # Password change bumps ``pwd_ver``, so reissue the cookie for this
        # browser instead of logging the user out of the tab they are in.
        fresh = auth.store.find(account["uid"])
        response = JSONResponse({"success": True})
        if fresh:
            auth.set_login_cookie(response, web_accounts.public_account(fresh))
        return response

    # -------------------------------------------------------------- my profile

    @app.patch("/api/auth/me")
    async def auth_update_me(request: Request):
        """Self-service profile update: display name (and nothing else)."""
        account = auth.account_from_request(request)
        if account is None or not account.get("uid"):
            return _auth_error("unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _auth_error("invalid_credentials", 400)
        fields = {}
        if "display_name" in body:
            fields["display_name"] = str(body.get("display_name") or "")
        try:
            updated = (auth.store.update(account["uid"], **fields)
                       if fields else auth.store.find(account["uid"]))
        except web_accounts.AccountError as exc:
            return JSONResponse({"success": False, "code": "invalid_account",
                                 "error": str(exc)}, status_code=400)
        if updated is None:
            return _auth_error("invalid_credentials", 400)
        return {"success": True, "account": web_accounts.public_account(updated)}

    @app.post("/api/auth/me/avatar")
    async def auth_upload_avatar(request: Request, file: UploadFile = File(...)):
        """Upload a profile picture for the logged-in account."""
        account = auth.account_from_request(request)
        if account is None or not account.get("uid"):
            return _auth_error("unauthorized", 401)
        data = await file.read(MAX_AVATAR_BYTES + 1)
        if not data:
            return JSONResponse({"success": False, "code": "empty_file",
                                 "error": _i18n_t("web_ui_7e3e2046db", "头像文件为空 (empty avatar)")},
                                status_code=400)
        if len(data) > MAX_AVATAR_BYTES:
            return JSONResponse(
                {"success": False, "code": "avatar_too_large",
                 "error": _i18n_t("web_ui_72a742601b", "头像不能超过 2 MB (avatar must be <= 2 MB)")},
                status_code=413)
        detected = _detect_avatar_type(data)
        if detected is None:
            return JSONResponse(
                {"success": False, "code": "avatar_bad_type",
                 "error": _i18n_t("web_ui_838862caf0", "仅支持 PNG / JPEG / GIF / WebP "
                          "(unsupported image type)")},
                status_code=400)
        try:
            updated = auth.store.set_avatar(account["uid"], data, detected[0])
        except web_accounts.AccountError as exc:
            return JSONResponse({"success": False, "code": "avatar_rejected",
                                 "error": str(exc)}, status_code=400)
        if updated is None:
            return _auth_error("invalid_credentials", 400)
        return {"success": True, "account": web_accounts.public_account(updated)}

    @app.delete("/api/auth/me/avatar")
    async def auth_delete_avatar(request: Request):
        account = auth.account_from_request(request)
        if account is None or not account.get("uid"):
            return _auth_error("unauthorized", 401)
        updated = auth.store.clear_avatar(account["uid"])
        if updated is None:
            return _auth_error("invalid_credentials", 400)
        return {"success": True, "account": web_accounts.public_account(updated)}

    @app.get("/api/avatars/{uid}")
    async def account_avatar(uid: str, request: Request):
        """Serve an account's avatar to logged-in users (never public)."""
        if auth.enabled and auth.account_from_request(request) is None:
            return _auth_error("unauthorized", 401)
        path = auth.store.avatar_path(uid)
        if path is None:
            raise HTTPException(status_code=404)
        media_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        headers = {"Cache-Control": "private, max-age=86400"}
        try:
            stat = path.stat()
            headers["ETag"] = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        except OSError:
            pass
        return FileResponse(str(path), media_type=media_type, headers=headers)

    # ---------------------------------------------------------- AI avatar

    def _check_ai_avatar_upload(data: bytes):
        if not data:
            return JSONResponse(
                {"success": False, "code": "empty_file",
                 "error": _i18n_t("web_ui_7e3e2046db", "头像文件为空 (empty avatar)")},
                status_code=400)
        if len(data) > MAX_AVATAR_BYTES:
            return JSONResponse(
                {"success": False, "code": "avatar_too_large",
                 "error": _i18n_t("web_ui_72a742601b", "头像不能超过 2 MB (avatar must be <= 2 MB)")},
                status_code=413)
        detected = _detect_avatar_type(data)
        if detected is None:
            return JSONResponse(
                {"success": False, "code": "avatar_bad_type",
                 "error": _i18n_t("web_ui_838862caf0", "仅支持 PNG / JPEG / GIF / WebP "
                          "(unsupported image type)")},
                status_code=400)
        return detected

    @app.get("/api/ai-avatar/image")
    async def ai_avatar_image(request: Request):
        """Serve the AI avatar to logged-in users."""
        if auth.enabled and auth.account_from_request(request) is None:
            return _auth_error("unauthorized", 401)
        path = _ai_avatar_file(auth.store.avatars_dir)
        if path is None:
            raise HTTPException(status_code=404)
        media_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        headers = {"Cache-Control": "private, max-age=86400"}
        try:
            stat = path.stat()
            headers["ETag"] = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        except OSError:
            pass
        return FileResponse(str(path), media_type=media_type, headers=headers)

    @app.post("/api/ai-avatar")
    async def ai_avatar_upload(request: Request, file: UploadFile = File(...)):
        """Upload a new AI avatar from the profile dialog (shared by all users)."""
        if auth.account_from_request(request) is None:
            return _auth_error("unauthorized", 401)
        data = await file.read(MAX_AVATAR_BYTES + 1)
        checked = _check_ai_avatar_upload(data)
        if not isinstance(checked, tuple):
            return checked
        info = _save_ai_avatar(auth.store.avatars_dir, data, checked[0])
        await sio.emit("ai_avatar:updated", {"ai_avatar": info})
        return {"success": True, "ai_avatar": info}

    @app.delete("/api/ai-avatar")
    async def ai_avatar_delete(request: Request):
        if auth.account_from_request(request) is None:
            return _auth_error("unauthorized", 401)
        info = _clear_ai_avatar(auth.store.avatars_dir)
        await sio.emit("ai_avatar:updated", {"ai_avatar": info})
        return {"success": True, "ai_avatar": info}

    @app.get("/api/auth/accounts")
    async def auth_list_accounts(request: Request):
        if not _require_admin(request):
            return _auth_error("forbidden", 403)
        return {"success": True, "accounts": auth.list_accounts(),
                "settings": auth.config}

    @app.post("/api/auth/accounts")
    async def auth_create_account(request: Request):
        if not _require_admin(request):
            return _auth_error("forbidden", 403)
        try:
            body = await request.json()
        except Exception:
            return _auth_error("invalid_credentials", 400)
        try:
            account = auth.create_account(
                str(body.get("username") or ""), str(body.get("password") or ""),
                str(body.get("role") or web_accounts.ROLE_USER),
                str(body.get("display_name") or ""))
        except web_accounts.AccountError as exc:
            return JSONResponse({"success": False, "code": "invalid_account",
                                 "error": str(exc)}, status_code=400)
        return {"success": True, "account": account,
                "accounts": auth.list_accounts()}

    @app.patch("/api/auth/accounts/{uid}")
    async def auth_update_account(uid: str, request: Request):
        if not _require_admin(request):
            return _auth_error("forbidden", 403)
        try:
            body = await request.json()
        except Exception:
            return _auth_error("invalid_credentials", 400)
        fields = {k: body[k] for k in ("role", "disabled", "display_name")
                  if k in body}
        try:
            if "password" in body and body["password"]:
                auth.store.set_password(uid, str(body["password"]))
            account = auth.store.update(uid, **fields) if fields else auth.store.find(uid)
        except web_accounts.AccountError as exc:
            return JSONResponse({"success": False, "code": "invalid_account",
                                 "error": str(exc)}, status_code=400)
        if account is None:
            return JSONResponse({"success": False, "code": "not_found",
                                 "error": "account not found"}, status_code=404)
        return {"success": True, "account": web_accounts.public_account(account),
                "accounts": auth.list_accounts()}

    @app.delete("/api/auth/accounts/{uid}")
    async def auth_delete_account(uid: str, request: Request):
        if not _require_admin(request):
            return _auth_error("forbidden", 403)
        actor = auth.account_from_request(request) or {}
        if actor.get("uid") == uid:
            return JSONResponse({"success": False, "code": "self_delete",
                                 "error": _i18n_t("web_ui_742b1e20bc", "不能删除当前登录的账号 "
                                          "(cannot delete the account you are using)")},
                                status_code=400)
        try:
            ok = auth.store.delete(uid)
        except web_accounts.AccountError as exc:
            return JSONResponse({"success": False, "code": "last_admin",
                                 "error": str(exc)}, status_code=400)
        if ok:
            try:
                session_manager.purge_owner(uid)
            except Exception:
                log.exception(_i18n_t("web_ui_ac46099857", "清理账号 %s 的数据失败"), uid)
        return {"success": bool(ok), "accounts": auth.list_accounts()}

    @app.post("/api/auth/settings")
    async def auth_update_settings(request: Request):
        if not _require_admin(request):
            return _auth_error("forbidden", 403)
        try:
            body = await request.json()
        except Exception:
            return _auth_error("invalid_credentials", 400)
        try:
            saved = settings_api.set_auth_config(body)
        except Exception as exc:
            return JSONResponse({"success": False, "code": "invalid_config",
                                 "error": str(exc)}, status_code=400)
        auth.refresh(saved)
        return {"success": True, "settings": auth.config}

    @app.get("/")
    async def index(request: Request):
        # The SPA is produced by the Vite project in ``web/`` and emitted to
        # ``static/dist``. ``index.html`` is served dynamically so the runtime
        # config and translations can be injected before the bundle loads; the
        # hashed assets under ``/static/dist/assets`` are served statically.
        built_index = STATIC_DIR / "dist" / "index.html"
        index_path = built_index if built_index.exists() else STATIC_DIR / "index.html"
        if not index_path.exists():
            return HTMLResponse(
                "<h1>Chiyuki WebUI</h1>"
                "<p>Frontend build not found. Run <code>bash scripts/fetch_webui.sh</code> "
                "from the project root (needs Node.js ≥ 20) to fetch the frontend "
                "source and build it.</p>"
            )

        content = index_path.read_text(encoding='utf-8')

        extra_head = ''
        web_config = _load_web_config()
        extra_head += (
            f'  <script>window.CHIYUKI_CONFIG = '
            f'{json.dumps(web_config, ensure_ascii=False)};</script>\n'
        )

        # Inject i18n translations into frontend
        if i18n:
            _reload_web_i18n_if_changed()
            translations = json.dumps(i18n.get_all(), ensure_ascii=False)
            fallbacks = json.dumps(i18n.get_fallbacks(), ensure_ascii=False)
            i18n_script = (
                f'<script>window.CHIYUKI_I18N = {translations};'
                f'window.CHIYUKI_I18N_FALLBACKS = {fallbacks};'
                f'window.CHIYUKI_LANG = {json.dumps(i18n.language)};</script>'
            )
            extra_head += f'  {i18n_script}\n'

        # User overrides. They load after the hashed bundle stylesheet: the
        # custom script is deferred so it runs after the module bundle, which
        # keeps the documented "runs after the app" guarantee.
        custom_css = STATIC_DIR / "custom-style.css"
        if custom_css.exists():
            extra_head += '  <link rel="stylesheet" href="/static/custom-style.css">\n'

        if extra_head:
            content = content.replace('</head>', extra_head + '</head>')

        custom_js = STATIC_DIR / "custom-script.js"
        if custom_js.exists():
            content = content.replace(
                '</body>',
                '  <script defer src="/static/custom-script.js"></script>\n</body>',
            )

        # The entry document is rebuilt on every deploy and references
        # content-hashed assets. Without this header a phone browser happily
        # keeps the previous HTML (and therefore the previous bundle) forever,
        # so a front-end fix appears not to have shipped at all.
        return HTMLResponse(content, headers={
            'Cache-Control': 'no-store, no-cache, must-revalidate, max-age=0',
            'Pragma': 'no-cache',
            'Expires': '0',
        })

    @app.get("/api/sessions")
    async def list_sessions(request: Request):
        return {"sessions": _sessions_payload(_request_owner(request))}

    @app.post("/api/sessions")
    async def create_api_session(request: Request):
        body = await request.json()
        name = body.get('name', None)
        owner = _request_owner(request)
        digest = body.get('workspace_digest')
        sid = session_manager.create_session(
            name, workspace_id=body.get('workspace_id'), owner=owner,
            workspace_digest=None if digest is None else bool(digest))
        meta = session_manager.get_meta(sid, owner) or {}
        return {
            "session_id": sid,
            "name": meta.get('name'),
            "workspace_digest": meta.get('workspace_digest', True),
        }

    @app.delete("/api/sessions/{session_id}")
    async def delete_api_session(session_id: str, request: Request):
        owner = _request_owner(request)
        if not session_manager.has_session(session_id) \
                or session_manager.get_meta(session_id, owner) is None:
            raise HTTPException(status_code=404, detail="session not found")
        _queue_clear(session_id)
        session_manager.delete_session(session_id, owner)
        return {"success": True}

    @app.get("/api/sessions/{session_id}/history")
    async def get_session_history(session_id: str, request: Request):
        owner = _request_owner(request)
        if session_manager.get_meta(session_id, owner) is None:
            raise HTTPException(status_code=404, detail="session not found")
        history = session_manager.get_history(session_id, owner)
        return {"history": history}

    @app.post("/api/sessions/{session_id}/clear")
    async def clear_session_history(session_id: str, request: Request):
        owner = _request_owner(request)
        if session_manager.get_meta(session_id, owner) is None:
            raise HTTPException(status_code=404, detail="session not found")
        _queue_clear(session_id)
        session_manager.clear_history(session_id, owner)
        return {"success": True}

    @app.post("/api/sessions/{session_id}/workspace_digest")
    async def set_session_workspace_digest(session_id: str, request: Request):
        """Toggle the ``<workspace_sessions>`` background block of a session."""
        owner = _request_owner(request)
        body = await request.json()
        meta = session_manager.get_meta(session_id, owner)
        if meta is None:
            raise HTTPException(status_code=404, detail="session not found")
        enabled = bool(body.get("enabled", not meta.get("workspace_digest", True)))
        ok = session_manager.set_session_workspace_digest(session_id, enabled, owner)
        return {"success": ok, "workspace_digest": enabled}

    @app.post("/api/sessions/{session_id}/rename")
    async def rename_api_session(session_id: str, request: Request):
        body = await request.json()
        name = body.get('name', '').strip()
        owner = _request_owner(request)
        if name and session_manager.get_meta(session_id, owner) is not None:
            session_manager.rename_session(session_id, name, owner)
            return {"success": True, "name": name}
        error_msg = "Name cannot be empty"
        if i18n:
            error_msg = i18n.t("name_cannot_empty")
        return {"success": False, "error": error_msg}

    # ------------------------------------------------------------ workspaces

    @app.get("/api/workspaces")
    async def list_api_workspaces(request: Request):
        return {"workspaces": session_manager.workspace_summaries(_request_owner(request))}

    @app.post("/api/workspaces")
    async def create_api_workspace(request: Request):
        body = await request.json()
        path = (body.get('path') or '').strip()
        name = body.get('name')
        owner = _request_owner(request)
        if not path:
            return {"success": False, "error": "path is required", "code": "empty-path"}
        try:
            record = session_manager.create_workspace(path, name, owner=owner)
        except FileNotFoundError:
            return {"success": False, "code": "not-found", "error": f"Path does not exist: {path}"}
        except NotADirectoryError:
            return {"success": False, "code": "not-a-directory", "error": f"Not a directory: {path}"}
        except ValueError:
            return {"success": False, "code": "empty-path", "error": "path is required"}
        return {"success": True, "workspace": record}

    @app.patch("/api/workspaces/{workspace_id}")
    async def update_api_workspace(workspace_id: str, request: Request):
        body = await request.json()
        owner = _request_owner(request)
        ok = True
        if 'name' in body:
            ok = session_manager.rename_workspace(
                workspace_id, body.get('name') or '', owner=owner)
            if not ok:
                return {"success": False, "code": "name-conflict",
                        "error": "Workspace name is blank or already in use"}
        if 'path' in body:
            ok = session_manager.update_workspace_path(
                workspace_id, body.get('path') or '', owner=owner)
            if not ok:
                return {"success": False, "code": "invalid-path",
                        "error": "Path is missing, not a directory, or already used by another workspace"}
        return {"success": ok}

    @app.delete("/api/workspaces/{workspace_id}")
    async def delete_api_workspace(workspace_id: str, request: Request,
                                   delete_sessions: bool = False):
        owner = _request_owner(request)
        ok = session_manager.delete_workspace(
            workspace_id, delete_sessions=delete_sessions, owner=owner)
        if not ok:
            return {"success": False, "code": "not-removable",
                    "error": "Workspace not found or the default workspace cannot be removed"}
        return {"success": True, "state": _state_payload(session_manager, _is_running, owner)}

    @app.get("/api/fs/dirs")
    async def browse_dirs(request: Request, path: str = "", show_hidden: bool = False):
        """Directory listing for the workspace picker (read-only, no file access).

        A non-admin account is confined to its own workspace root: the picker
        must not become a way to browse the server's filesystem.
        """
        account = auth.account_from_request(request)
        owner = (account or {}).get("uid")
        is_admin = (not auth.enabled) or auth.is_admin(account)
        root = None
        if auth.enabled and not is_admin:
            root = session_manager.default_root_for(owner)

        raw = (path or '').strip()
        if not raw:
            target = root or str(Path.home())
        else:
            target = os.path.abspath(os.path.expanduser(raw))
        if root:
            root_abs = os.path.abspath(root)
            if target != root_abs and not target.startswith(root_abs + os.sep):
                target = root_abs

        if not os.path.isdir(target):
            fallback = root or str(Path.home())
            return {
                "success": False,
                "code": "not-a-directory",
                "error": f"Not a directory: {target}",
                "path": fallback,
            }

        entries = []
        try:
            with os.scandir(target) as it:
                for entry in it:
                    name = entry.name
                    if not show_hidden and name.startswith('.'):
                        continue
                    try:
                        if not entry.is_dir(follow_symlinks=True):
                            continue
                    except OSError:
                        continue
                    entries.append({
                        "name": name,
                        "path": os.path.join(target, name),
                        "is_symlink": entry.is_symlink(),
                    })
        except PermissionError:
            return {"success": False, "code": "permission-denied",
                    "error": f"Permission denied: {target}", "path": target}

        entries.sort(key=lambda e: e["name"].lower())
        parent = os.path.dirname(target) if os.path.dirname(target) != target else None
        if root:
            root_abs = os.path.abspath(root)
            if target == root_abs:
                parent = None
            home = root_abs
        else:
            home = str(Path.home())

        return {
            "success": True,
            "path": target,
            "parent": parent,
            "name": os.path.basename(target) or target,
            "home": home,
            "entries": entries[:500],
            "truncated": len(entries) > 500,
        }

    # ------------------------------------------------------- html artifacts

    @app.get("/api/artifacts/html")
    async def read_html_artifact(request: Request, path: str = ""):
        """Return a local HTML file so the chat can preview it in an iframe.

        Skills such as ``html-artifacts`` write a self-contained ``.html`` file
        on the server's disk and open it in *that* machine's browser — useless
        when the user is on a phone or another computer. The WebUI instead
        fetches the file here and renders it in a sandboxed ``<iframe>``.

        Only ``.html``/``.htm`` files are readable, non-admin accounts stay
        inside their own workspace root, and the payload is capped so a huge
        file cannot stall the chat.
        """
        account = auth.account_from_request(request)
        owner = (account or {}).get("uid")
        is_admin = (not auth.enabled) or auth.is_admin(account)

        raw = (path or "").strip()
        if not raw:
            return {"success": False, "code": "missing_path",
                    "error": _i18n_t("web_ui_c677fc13b7", "缺少文件路径 (missing path)")}
        try:
            target = os.path.realpath(os.path.expanduser(raw))
        except Exception:
            return {"success": False, "code": "invalid_path",
                    "error": _i18n_t("web_ui_191e2fcb11", "无效的路径: {0}", (raw))}

        if os.path.splitext(target)[1].lower() not in {".html", ".htm"}:
            return {"success": False, "code": "not_html",
                    "error": _i18n_t("web_ui_993369e494", "只支持预览 .html/.htm 文件")}

        if not is_admin:
            root = os.path.realpath(session_manager.default_root_for(owner))
            if target != root and not target.startswith(root + os.sep):
                return JSONResponse(
                    {"success": False, "code": "forbidden",
                     "error": _i18n_t("web_ui_b8ce945ed4", "只能预览自己工作区内的文件")},
                    status_code=403,
                )

        def _read():
            if not os.path.isfile(target):
                return None, None, None
            size = os.path.getsize(target)
            if size > ARTIFACT_MAX_BYTES:
                return size, None, None
            with open(target, "r", encoding="utf-8", errors="replace") as fh:
                return size, fh.read(), os.path.getmtime(target)

        try:
            size, content, mtime = await asyncio.to_thread(_read)
        except OSError as exc:
            return {"success": False, "code": "read_failed", "error": str(exc)}

        if size is None:
            return {"success": False, "code": "not_found",
                    "error": _i18n_t("web_ui_e5950fd7f2", "文件不存在: {0}", (target)), "path": target}
        if content is None:
            return {"success": False, "code": "too_large",
                    "error": _i18n_t("web_ui_0ded347d62", "文件过大（上限 {0} MB）", (ARTIFACT_MAX_BYTES // (1024 * 1024))),
                    "path": target, "size": size}

        return {
            "success": True,
            "path": target,
            "name": os.path.basename(target),
            "size": size,
            "mtime": mtime,
            "content": content,
        }

    # ---------------------------------------------------------- attachments

    @app.post("/api/attachments")
    async def upload_attachments(request: Request,
                                 files: List[UploadFile] = File(...)):
        """Turn uploaded files/images into a prompt block (+ native image ids).

        Every upload is persisted under ``UPLOADS_DIR`` and described by an
        ``attachments`` record the frontend renders as a downloadable file card.
        Text is inlined into the prompt; images are handed to the vision-capable
        main model (or transcribed); binary/oversized files are referenced by
        path so the agent can inspect them with ``read_file``.
        """
        upload_owner = _request_owner(request)
        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        blocks: List[str] = []
        image_ids: List[str] = []
        skipped: List[str] = []
        saved_paths: List[str] = []
        records: List[Dict[str, Any]] = []
        loop = asyncio.get_running_loop()

        for upload in files[:MAX_ATTACHMENTS]:
            raw = await upload.read()
            name = (upload.filename or "file").strip() or "file"
            ctype = upload.content_type or ""
            mime = ctype or (mimetypes.guess_type(name)[0] or "")

            # Persist first: the UI's download button and history replay both
            # need a stable, servable copy regardless of how the model sees it.
            saved = None
            try:
                saved = attachments.save_bytes(raw, name)
                saved_paths.append(str(saved))
                records.append(_attachment_record(saved, name, mime, public_name=name))
                _set_upload_owner(saved.name, upload_owner)
            except Exception:
                saved = None

            # Oversized uploads can't be inlined, but the saved copy still lets
            # the agent locate and inspect them.
            if len(raw) > MAX_ATTACHMENT_BYTES:
                if saved is not None:
                    blocks.append(
                        _i18n_t("web_ui_d057b5331b", "[{0}]\n[文件](超出内联大小限制，已保存到本地：{1})\n[提示](可用 read_file 读取该路径查看内容)", (name), (saved))
                    )
                else:
                    skipped.append(name)
                continue

            if ctype.startswith("image/"):
                # The vision-capable main model sees it natively; otherwise the
                # dedicated vision model transcribes it for a text-only model.
                if main_supports_vision and saved is not None:
                    image_ids.append(saved.name)
                    blocks.append(_i18n_t("web_ui_69e8900667", "[{0}]\n[图片](已作为图片附件提供)", (name)))
                elif vision is not None:
                    data_uri = _bytes_to_data_uri(raw, ctype or "image/png")
                    desc = await loop.run_in_executor(None, vision.describe, data_uri)
                    blocks.append(_i18n_t("web_ui_1641b6b10f", "[{0}]\n[图片：{1}]", (name), (desc)) if desc else _i18n_t("web_ui_61053213bf", "[{0}]\n[图片]", (name)))
                else:
                    blocks.append(_i18n_t("web_ui_ac1ac96f8c", "[{0}]\n[图片](未配置视觉模型)", (name)))
            elif _is_text_file(name, ctype):
                try:
                    content = raw.decode("utf-8")
                except UnicodeDecodeError:
                    content = raw.decode("utf-8", "replace")
                blocks.append(f"[{name}]\n{content}")
            else:
                # Cannot inline (binary / unsupported) -> reference the saved
                # path so the agent can read it.
                if saved is not None:
                    blocks.append(
                        _i18n_t("web_ui_7fe90be174", "[{0}]\n[文件](不支持内联，已保存到本地：{1})\n[提示](可用 read_file 读取该路径查看内容)", (name), (saved))
                    )
                else:
                    skipped.append(name)

        text = ""
        if blocks:
            text = "<file_contents>\n" + "\n\n".join(blocks) + "\n</file_contents>"
        return {"success": True, "text": text, "images": image_ids,
                "skipped": skipped, "saved_paths": saved_paths,
                "attachments": records}

    @app.get("/api/files/{file_id}")
    async def download_file(request: Request, file_id: str, name: str = "", mime: str = ""):
        """Serve a previously uploaded file for download/preview.

        ``file_id`` is the stored filename; only its basename is honoured so a
        crafted id can never escape ``UPLOADS_DIR``. ``name`` restores the
        original display name in the Content-Disposition header.
        """
        safe = Path(file_id).name
        if not safe or safe != file_id:
            raise HTTPException(status_code=400, detail="invalid file id")
        if not _upload_allowed(safe, auth.account_from_request(request)):
            raise HTTPException(status_code=404, detail="file not found")
        path = UPLOADS_DIR / safe
        if not path.is_file():
            raise HTTPException(status_code=404, detail="file not found")
        media_type = mime or mimetypes.guess_type(name or safe)[0] or None
        return FileResponse(str(path), media_type=media_type,
                            filename=name or safe)

    @app.get("/api/stickers/inline")
    async def inline_sticker(q: str = "", k: str = ""):
        """Resolve an inline ``[Sticker:关键词]`` marker to its image.

        Chat replies keep the marker in history (so the model remembers what it
        sent); the browser turns matching markers into their own sticker bubble
        and loads the image from here. ``allow_random=False`` keeps an
        unmatched keyword from sending an unrelated sticker.

        ``k`` identifies the bubble (session / turn / reply / ordinal /
        keyword). The first resolution is pinned server-side so the same bubble
        keeps the same image across reloads instead of picking another random
        match of the keyword every time.
        """
        query = (q or "").strip()
        if not query:
            raise HTTPException(status_code=404, detail="missing sticker query")
        try:
            from plugins.stickers import store as sticker_store
            record = sticker_store.pick_inline(query, k)
            path = sticker_store.local_path(record) if record else None
        except Exception as exc:
            log.debug(f"inline sticker lookup failed: {exc}")
            path = None
        if path is None:
            raise HTTPException(status_code=404, detail="sticker not found")
        media_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        return FileResponse(
            str(path), media_type=media_type,
            headers={"Cache-Control": "private, max-age=3600"},
        )

    # ------------------------------------------------------------- settings

    @app.get("/api/settings/plugins")
    async def settings_plugins():
        # Plugin *config files* only; core.json lives in the Global section.
        return settings_api.list_entries(plugin_manager, include_core=False)

    @app.get("/api/settings/global")
    async def settings_global():
        return {"success": True, **settings_api.list_global()}

    @app.get("/api/settings/general")
    async def settings_general_get():
        return {"success": True, **settings_api.get_general()}

    @app.post("/api/settings/general")
    async def settings_general_set(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        try:
            result = settings_api.set_general(
                web_username=body.get("web_username"),
                thinking_summarize=body.get("thinking_summarize"),
                queue_max=body.get("queue_max"),
                queue_batch=body.get("queue_batch"),
            )
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        if body.get("thinking_summarize") is not None:
            session_manager.set_thinking_summarize(bool(body.get("thinking_summarize")))
        return {"success": True, **result}

    # ------------------------------------------------------ plugin management

    _LOCKED_PLUGINS = {"web_ui"}

    def _plugin_states():
        if plugin_manager is None:
            return []
        states = plugin_manager.list_plugin_states()
        for state in states:
            state["locked"] = state["name"] in _LOCKED_PLUGINS
        return states

    @app.get("/api/settings/plugins/manage")
    async def settings_plugins_manage():
        return {"success": True, "plugins": _plugin_states()}

    @app.post("/api/settings/plugins/manage")
    async def settings_plugins_set(request: Request):
        if plugin_manager is None:
            return {"success": False, "error": _i18n_t("web_ui_413427649b", "插件管理器不可用")}
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        name = str(body.get("name") or "")
        if not name:
            return {"success": False, "error": _i18n_t("web_ui_7d48f2d2e4", "缺少插件名")}
        if name in _LOCKED_PLUGINS and not bool(body.get("enabled")):
            return {"success": False, "error": _i18n_t("web_ui_51d23f8605", "插件 {0} 受保护，不能禁用", (name))}
        result = plugin_manager.set_plugin_enabled(name, bool(body.get("enabled")))
        return {"success": result.get("ok", False), "error": result.get("error"),
                "plugins": _plugin_states()}

    @app.post("/api/settings/plugins/reload")
    async def settings_plugins_reload(request: Request):
        if plugin_manager is None:
            return {"success": False, "error": _i18n_t("web_ui_413427649b", "插件管理器不可用")}
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        name = str(body.get("name") or "")
        if not name:
            return {"success": False, "error": _i18n_t("web_ui_7d48f2d2e4", "缺少插件名")}
        if name in _LOCKED_PLUGINS:
            return {"success": False, "error": _i18n_t("web_ui_dbd521d7cf", "插件 {0} 受保护，不能重载", (name))}
        try:
            result = plugin_manager.reload_plugin(name)
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        return {"success": result.get("ok", False), "error": result.get("error"),
                "plugins": _plugin_states()}

    # ---------------------------------------------------- plugin web API bridge
    #
    # Independent plugins stay independent: instead of WebUI hard-coding one
    # route per plugin, any loaded plugin method named ``web_<method>`` is
    # reachable at ``/api/plugin-api/<plugin>/<method>``.  GET maps the query
    # string, POST maps a JSON body to keyword arguments, and a dict result is
    # returned as-is (``success`` defaults to true).  A plugin that is not
    # loaded -- disabled, or not installed -- simply answers 404, which is what
    # lets the frontend hide its UI without knowing anything about plugins.

    @app.api_route("/api/plugin-api/{name}/{method}", methods=["GET", "POST"])
    async def plugin_api_call(name: str, method: str, request: Request):
        if plugin_manager is None:
            raise HTTPException(status_code=404, detail="plugin host unavailable")
        plugin = next((p for p in plugin_manager.plugins
                       if getattr(p, "name", "") == name), None)
        handler = (getattr(plugin, f"web_{method}", None)
                   if plugin is not None else None)
        if not callable(handler):
            raise HTTPException(status_code=404,
                                detail=f"plugin api not found: {name}.{method}")
        # Companion session APIs are account-scoped just like session history.
        if name == "waifu_mode" and method.startswith("session_"):
            body_payload = await request.json() if request.method == "POST" else dict(request.query_params)
            target_sid = str(body_payload.get("session_id") or "")
            account = getattr(request.state, "account", None) or {}
            owner = account.get("uid")
            if not target_sid or not session_manager._owned(target_sid, owner):
                return JSONResponse({"success": False, "error": _i18n_t(
                    "web_ui_0ec889667d", "会话不存在或无权访问")}, status_code=403)
        payload: Dict[str, Any] = {}
        if request.method == "POST":
            try:
                body = await request.json()
                payload = body if isinstance(body, dict) else {}
            except Exception:
                payload = {}
        else:
            payload = dict(request.query_params)
        try:
            # Synthesis (and any LLM rewrite in front of it) blocks for
            # seconds: keep the event loop free for the streaming chat.
            result = await asyncio.to_thread(handler, **payload)
        except TypeError as exc:
            return JSONResponse({"success": False, "error": str(exc)},
                                status_code=400)
        except Exception as exc:
            log.exception(_i18n_t("web_ui_3f6161bbc2",
                                  "插件接口 %s.%s 调用失败"), name, method)
            return JSONResponse({"success": False, "error": str(exc)},
                                status_code=500)
        if isinstance(result, dict):
            return {"success": result.get("success", True), **result}
        return {"success": True, "data": result}

    # ------------------------------------------------- remote plugin hosts

    def _remote_manager():
        try:
            from src.remote import get_remote_manager

            return get_remote_manager()
        except Exception:
            return None

    @app.get("/api/admin/remote-hosts")
    async def remote_hosts_list():
        manager = _remote_manager()
        if manager is None:
            return {"success": True, "enabled": False, "hosts": []}
        return {"success": True, "enabled": True, "hosts": manager.states()}

    @app.post("/api/admin/remote-hosts/reconnect")
    async def remote_hosts_reconnect(request: Request):
        manager = _remote_manager()
        if manager is None:
            return {"success": False, "error": _i18n_t("web_ui_d2edeb01f8", "未配置远程插件")}
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        host_id = str(body.get("id") or "").strip()
        if not host_id:
            return {"success": False, "error": _i18n_t("web_ui_94fbe38635", "缺少主机 id")}
        result = manager.reconnect(host_id)
        return {"success": bool(result.get("ok")), "error": result.get("error"),
                "message": result.get("message"), "hosts": manager.states()}

    @app.post("/api/admin/remote-hosts/reload")
    async def remote_hosts_reload(request: Request):
        manager = _remote_manager()
        if manager is None:
            return {"success": False, "error": _i18n_t("web_ui_d2edeb01f8", "未配置远程插件")}
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        host_id = str(body.get("id") or "").strip()
        if not host_id:
            return {"success": False, "error": _i18n_t("web_ui_94fbe38635", "缺少主机 id")}
        result = manager.refresh_host(host_id)
        return {"success": bool(result.get("ok")), "error": result.get("error"),
                "hosts": manager.states()}

    @app.get("/api/remote-artifacts/{host_id}/{file_id}")
    async def remote_artifact(host_id: str, file_id: str):
        """Serve a file downloaded from a remote plugin host.

        Both path segments are reduced to their basename and compared, so a
        crafted path cannot escape ``data/remote_artifacts``.
        """
        safe_host = Path(host_id).name
        safe_file = Path(file_id).name
        if safe_host != host_id or safe_file != file_id:
            raise HTTPException(status_code=400, detail="invalid artifact id")
        path = Path("data") / "remote_artifacts" / safe_host / safe_file
        if not path.is_file():
            raise HTTPException(status_code=404, detail="artifact not found")
        media_type = mimetypes.guess_type(safe_file)[0] or None
        return FileResponse(str(path), media_type=media_type, filename=safe_file)

    # ------------------------------------------------------- admin dashboard

    CORE_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config.json"
    _MODEL_EDITABLE = {
        "api_key", "base_url", "model", "supports_vision", "character_id",
        "system_prompt", "params", "timeout", "max_retries",
        "resume_interrupted_stream",
    }

    def _project_version() -> str:
        try:
            import tomllib
            data = tomllib.loads(
                (Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8")
            )
            return str((data.get("project") or {}).get("version") or "0.0.0")
        except Exception:
            return "0.0.0"

    def _read_core_config() -> Dict[str, Any]:
        try:
            raw = json.loads(CORE_CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
        # Older builds wrote the deep-thinking block's keys at the top level;
        # fold them back so the editor always sees the real layout.
        try:
            from src.core_config_schema import migrate_legacy
            raw = migrate_legacy(raw)
        except Exception:
            pass
        return raw if isinstance(raw, dict) else {}

    def _write_core_config(data: Dict[str, Any]) -> None:
        tmp = CORE_CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(CORE_CONFIG_PATH)

    def _model_summary(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        raw = raw if isinstance(raw, dict) else {}
        key = str(raw.get("api_key") or "")
        params = raw.get("params") if isinstance(raw.get("params"), dict) else {}
        return {
            "configured": bool(raw.get("model")),
            "model": str(raw.get("model") or ""),
            "base_url": str(raw.get("base_url") or ""),
            "api_key": key,
            "has_key": bool(key),
            "supports_vision": bool(raw.get("supports_vision", False)),
            "character_id": str(raw.get("character_id") or ""),
            "system_prompt": str(raw.get("system_prompt") or ""),
            "params": params,
            "timeout": raw.get("timeout"),
            "max_retries": raw.get("max_retries"),
        }

    def _models_payload() -> Dict[str, Any]:
        core = _read_core_config()
        return {
            "main": _model_summary(core.get("main_model")),
            "summary": _model_summary(core.get("summary_model")),
            "vision": _model_summary(core.get("vision_model")),
        }

    def _apply_main_model(fields: Dict[str, Any]) -> None:
        """Push edited main-model fields onto the live client (no restart)."""
        client = getattr(session_manager, "_main_client", None)
        if client is None:
            return
        for attr in ("api_key", "base_url", "model", "system_prompt", "character_id"):
            if fields.get(attr) is not None and attr in fields:
                try:
                    setattr(client, attr, fields[attr])
                except Exception:
                    pass
        if isinstance(fields.get("params"), dict):
            client.params = fields["params"]
        if "supports_vision" in fields:
            try:
                client.supports_vision = bool(fields["supports_vision"])
            except Exception:
                pass
        if "max_retries" in fields:
            try:
                client.max_retries = max(0, int(fields["max_retries"]))
            except (TypeError, ValueError):
                pass
        try:
            client.base_url = str(client.base_url).rstrip("/")
        except Exception:
            pass
        # An explicit global preset is an overlay over config.json. Keep it
        # applied when the operator edits the underlying configured model.
        try:
            from src.model_presets import FOLLOW_CONFIG_ID, get_model_manager

            manager = get_model_manager()
            if manager.active_id != FOLLOW_CONFIG_ID:
                preset = manager.active()
                if preset is not None:
                    manager.apply(preset, client)
        except Exception:
            pass

    @app.get("/api/admin/overview")
    async def admin_overview():
        plugin_states = _plugin_states() if plugin_manager is not None else []
        enabled = sum(1 for p in plugin_states if p.get("enabled"))
        sessions = session_manager.list_sessions()
        ws = session_manager.workspace_summaries()

        memory_info: Dict[str, Any] = {"enabled": False}
        plugin = _memory_plugin()
        if plugin is not None:
            try:
                memory_info = {"enabled": True, **plugin.web_stats()}
            except Exception:
                memory_info = {"enabled": True}

        persona_data = personas_api.list_personas()
        return {
            "success": True,
            "app": {
                "name": "Chiyuki Agent",
                "version": _project_version(),
                "python": platform.python_version(),
                "platform": f"{platform.system()} {platform.release()}",
                "project_root": str(Path(__file__).resolve().parents[2]),
                "config_path": str(CORE_CONFIG_PATH),
                "language": getattr(i18n, "language", "en") if i18n else "en",
            },
            "models": _models_payload(),
            "plugins": {
                "total": len(plugin_states),
                "enabled": enabled,
                "disabled": len(plugin_states) - enabled,
            },
            "sessions": {
                "total": len(sessions),
                "messages": sum(int(s.get("message_count") or 0) for s in sessions),
            },
            "workspaces": {"total": len(ws)},
            "memory": memory_info,
            "personas": {
                "total": len(persona_data["personas"]),
                "active": persona_data.get("active"),
            },
        }

    # ------------------------------------------------------- update checking
    #
    # The About page asks GitHub for a newer release/tag/commit, renders the
    # changelog as Markdown, and (after the operator confirms) runs
    # ``scripts/self_update.sh`` in a background thread. Restarting stays a
    # separate, explicit step so the update log can be read first.

    from src import updater as update_api

    @app.get("/api/admin/update/check")
    async def admin_update_check(force: bool = False):
        return await asyncio.to_thread(update_api.check_update, bool(force))

    @app.get("/api/admin/update/status")
    async def admin_update_status():
        return {"success": True, **update_api.update_status()}

    @app.post("/api/admin/update/apply")
    async def admin_update_apply(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        result = update_api.start_update(str((body or {}).get("from_version") or ""))
        if not result.get("ok"):
            return {"success": False, "error": result.get("error")}
        return {"success": True, **update_api.update_status()}

    # ------------------------------------------------------- core config editor
    #
    # ``config.json`` is edited through a code-defined schema (not the YAML
    # ``config_ui`` used by plugins). The server validates the posted object
    # again; a bad value never reaches the disk.

    from src import core_config_schema as core_schema

    def _core_config_payload(data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        raw = _read_core_config() if data is None else data
        checked = core_schema.validate(raw)
        sanitized = core_schema.sanitize(raw)
        return {
            "success": True,
            "path": "config.json",
            "schema": core_schema.schema_payload(),
            "data": sanitized["data"],
            "has_secret": sanitized["has_secret"],
            "unknown_keys": core_schema.unknown_top_keys(raw),
            "errors": checked["errors"],
            "warnings": checked["warnings"],
        }

    @app.get("/api/admin/core-config")
    async def admin_core_config_get():
        return _core_config_payload()

    @app.post("/api/admin/core-config")
    async def admin_core_config_set(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        submitted = (body or {}).get("data")
        if not isinstance(submitted, dict):
            return {"success": False, "error": _i18n_t("web_ui_3670a9d821", "无效的字段")}

        old = _read_core_config()
        merged = core_schema.merge_secrets(submitted, old)
        checked = core_schema.validate(merged)
        if not checked["ok"]:
            return {
                "success": False,
                "error": _i18n_t("web_ui_core_invalid", "配置校验未通过，请检查标红的字段"),
                "errors": checked["errors"],
                "warnings": checked["warnings"],
                "data": core_schema.sanitize(merged)["data"],
                "has_secret": core_schema.sanitize(merged)["has_secret"],
            }

        try:
            _write_core_config(merged)
        except Exception as exc:
            return {"success": False, "error": str(exc)}

        # Main-model edits apply without a restart; the rest is read at startup
        # or on the next plugin reload.
        main = merged.get("main_model")
        if isinstance(main, dict):
            _apply_main_model({key: main.get(key) for key in _MODEL_EDITABLE if key in main})
            try:
                from src.model_presets import get_model_manager as _get_model_manager
                _get_model_manager().refresh()
            except Exception:
                pass
        if "language" in merged:
            try:
                from src.i18n import set_language, clear_cache
                set_language(str(merged.get("language") or ""))
                clear_cache()
            except Exception:
                pass
        note = _i18n_t("web_ui_core_saved", "核心配置已保存；标有“重启生效”的项会在下次启动时应用")
        return {"success": True, "note": note, **_core_config_payload(merged)}

    @app.get("/api/admin/stats")
    async def admin_stats(range: str = "24h"):
        """仪表盘统计：请求 / Token / 消息趋势与排行。"""
        seconds = _parse_range_seconds(range)
        data = usage_stats.snapshot(seconds)
        data["range"] = range
        return data

    # --------------------------------------------------------- system control

    #: 日志预览最多读这么多字节，避免一次请求把整份日志（可能几十 MB）拉进内存。
    _LOG_TAIL_BYTES = 512 * 1024

    def _read_log_tail(path: Path, lines: int) -> Optional[Dict[str, Any]]:
        try:
            size = path.stat().st_size
        except OSError:
            return None
        try:
            with path.open("rb") as fh:
                if size > _LOG_TAIL_BYTES:
                    fh.seek(size - _LOG_TAIL_BYTES)
                    fh.readline()          # 丢掉可能被截断的第一行
                data = fh.read()
        except OSError:
            return None
        text = data.decode("utf-8", errors="replace")
        tail = text.splitlines()[-max(1, lines):]
        return {
            "path": str(path),
            "size": size,
            "lines": tail,
            "mtime": int(path.stat().st_mtime) if path.exists() else None,
        }

    @app.get("/api/admin/system/state")
    async def admin_system_state():
        """轻量运行状态；前端重启后轮询它判断服务是否已恢复。"""
        from src.logger import get_log_file

        payload = dict(lifecycle.state())
        payload.update({
            "success": True,
            "version": _project_version(),
            "python": platform.python_version(),
            "platform": f"{platform.system()} {platform.release()}",
            "project_root": str(Path(__file__).resolve().parents[2]),
            "config_path": str(CORE_CONFIG_PATH),
            "log_file": get_log_file() or "",
        })
        return payload

    @app.post("/api/admin/system/restart")
    async def admin_system_restart():
        """原地重启进程；返回后约 1 秒开始收尾并 ``execv``。"""
        ok = lifecycle.request_restart(
            _prepare_process_exit, delay=1.2, reason="webui")
        if not ok:
            return {"success": False, "error": _i18n_t("web_ui_55c5e1e8fe", "已有重启或关闭操作正在进行")}
        return {"success": True, **lifecycle.state()}

    @app.post("/api/admin/system/shutdown")
    async def admin_system_shutdown():
        ok = lifecycle.request_shutdown(
            _prepare_process_exit, delay=1.2, reason="webui")
        if not ok:
            return {"success": False, "error": _i18n_t("web_ui_55c5e1e8fe", "已有重启或关闭操作正在进行")}
        return {"success": True, **lifecycle.state()}

    @app.get("/api/admin/system/logs")
    async def admin_system_logs(lines: int = 300):
        """本次运行写出的日志尾部（默认 300 行，最多 2000 行）。"""
        from src.logger import get_log_file

        try:
            wanted = max(20, min(int(lines), 2000))
        except (TypeError, ValueError):
            wanted = 300
        raw_path = get_log_file()
        if not raw_path:
            return {
                "success": False,
                "error": _i18n_t("web_ui_01de310c14", "文件日志已禁用（启动时使用了 --no-log-file）"),
                "path": "",
            }
        path = Path(raw_path)
        tail = _read_log_tail(path, wanted)
        if tail is None:
            return {
                "success": False,
                "error": _i18n_t("web_ui_8b0c390cb8", "日志文件不存在或尚未创建"),
                "path": str(path),
            }
        return {"success": True, **tail}

    @app.get("/api/admin/models")
    async def admin_models_get():
        return {"success": True, "models": _models_payload()}

    @app.post("/api/admin/models")
    async def admin_models_set(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        role = str(body.get("role") or "")
        if role not in ("main", "summary", "vision"):
            return {"success": False, "error": _i18n_t("web_ui_f9208068c2", "未知的模型角色")}
        fields = body.get("fields") or {}
        if not isinstance(fields, dict):
            return {"success": False, "error": _i18n_t("web_ui_3670a9d821", "无效的字段")}

        clean = {k: v for k, v in fields.items() if k in _MODEL_EDITABLE}
        # An empty api_key means "keep the saved key".
        if clean.get("api_key") == "":
            clean.pop("api_key", None)

        core = _read_core_config()
        key = f"{role}_model"
        model = core.get(key)
        model = dict(model) if isinstance(model, dict) else {}
        model.update(clean)
        core[key] = model
        try:
            _write_core_config(core)
        except Exception as exc:
            return {"success": False, "error": str(exc)}

        if role == "main":
            _apply_main_model(clean)
            get_model_manager().refresh()
        note = _i18n_t("web_ui_81f3843500", "已写入 config.json")
        note += _i18n_t("web_ui_074a7890ba", "，主模型已热更新") if role == "main" else _i18n_t("web_ui_7a4a8a0dda", "，重启后生效")
        return {"success": True, "models": _models_payload(), "note": note}

    # ------------------------------------------------------- model presets

    from src.model_presets import get_model_manager

    def _model_presets():
        return get_model_manager()

    def _live_main_client():
        return getattr(session_manager, "_main_client", None)

    @app.get("/api/admin/model-presets")
    async def admin_model_presets_get():
        manager = _model_presets()
        manager.reload()
        return {"success": True, **manager.payload()}

    @app.post("/api/admin/model-presets")
    async def admin_model_presets_upsert(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        if not isinstance(body, dict):
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        manager = _model_presets()
        try:
            preset = manager.upsert(body)
            # Saving the preset that is currently in use also re-applies it, so
            # an edited active model takes effect without a restart.
            if manager.active_id == preset.id:
                preset = manager.activate(preset.id, _live_main_client())
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "model": preset.to_dict(), **manager.payload()}

    @app.delete("/api/admin/model-presets/{model_id}")
    async def admin_model_presets_delete(model_id: str):
        try:
            manager = _model_presets()
            deleted = manager.delete(model_id)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        if not deleted:
            return {"success": False, "error": _i18n_t("web_ui_2f8ab0a28e", "模型不存在")}
        if manager.active_id == "follow_config":
            manager.activate("follow_config", _live_main_client())
        return {"success": True, **manager.payload()}

    @app.post("/api/admin/model-presets/active")
    async def admin_model_presets_active(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        mid = str((body or {}).get("id") or "")
        client = _live_main_client()
        try:
            preset = _model_presets().activate(mid, client)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        note = (_i18n_t("web_ui_7a9b3e6f11", "已切换并热更新主模型")
                if client is not None
                else _i18n_t("web_ui_3f0c5d2a88", "已保存，重启后生效"))
        return {"success": True, "model": preset.to_dict(),
                "note": note, **_model_presets().payload()}

    @app.get("/api/admin/personas")
    async def admin_personas_get():
        return {"success": True, **personas_api.list_personas()}

    @app.post("/api/admin/personas")
    async def admin_personas_upsert(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        try:
            persona = personas_api.upsert(body)
        except personas_api.PersonaError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "persona": persona, **personas_api.list_personas()}

    @app.delete("/api/admin/personas/{persona_id}")
    async def admin_personas_delete(persona_id: str):
        try:
            personas_api.delete(persona_id)
        except personas_api.PersonaError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, **personas_api.list_personas()}

    @app.post("/api/admin/personas/activate")
    async def admin_personas_activate(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        pid = str(body.get("id") or "")
        try:
            persona = personas_api.activate(pid)
        except personas_api.PersonaError as exc:
            return {"success": False, "error": str(exc)}
        payload: Dict[str, Any] = {"success": True, "persona": persona,
                                   **personas_api.list_personas()}
        try:
            session_manager.apply_persona(persona["system_prompt"], persona["character_id"])
            payload["note"] = _i18n_t("web_ui_1fefed228f", "已切换并热更新到所有会话")
        except Exception as exc:
            payload["warning"] = _i18n_t("web_ui_333819819a", "已切换，但热更新失败: {0}", (exc))
        return payload

    # ------------------------------------------------------- config profiles

    from src.profiles import get_profile_manager

    def _profiles_payload() -> Dict[str, Any]:
        manager = get_profile_manager()
        return {"profiles": manager.list_profiles(), "routes": manager.get_routes()}

    @app.get("/api/admin/profiles")
    async def admin_profiles_get():
        return {"success": True, **_profiles_payload()}

    @app.post("/api/admin/profiles")
    async def admin_profiles_upsert(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        if not isinstance(body, dict):
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        try:
            get_profile_manager().upsert_profile(body)
            get_model_manager().refresh()
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, **_profiles_payload()}

    @app.delete("/api/admin/profiles/{profile_id}")
    async def admin_profiles_delete(profile_id: str):
        try:
            get_profile_manager().delete_profile(profile_id)
            get_model_manager().refresh()
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, **_profiles_payload()}

    @app.put("/api/admin/profiles/routes")
    async def admin_profiles_routes(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        routes = body.get("routes") if isinstance(body, dict) else None
        try:
            get_profile_manager().replace_routes(routes or {})
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, **_profiles_payload()}

    # --------------------------------------------------------------- modes

    from src.modes import get_mode_manager

    def _mode_manager_or_none():
        manager = getattr(session_manager, "_mode_manager", None)
        return manager if manager is not None else get_mode_manager()

    @app.get("/api/admin/modes")
    async def admin_modes_get():
        return {"success": True, **_mode_manager_or_none().payload()}

    @app.post("/api/admin/modes")
    async def admin_modes_upsert(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        if not isinstance(body, dict):
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        try:
            _mode_manager_or_none().upsert(body)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, **_mode_manager_or_none().payload()}

    @app.delete("/api/admin/modes/{mode_id}")
    async def admin_modes_delete(mode_id: str):
        try:
            _mode_manager_or_none().delete(mode_id)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, **_mode_manager_or_none().payload()}

    @app.post("/api/admin/modes/default")
    async def admin_modes_default(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        try:
            _mode_manager_or_none().set_default(str((body or {}).get("id") or ""))
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, **_mode_manager_or_none().payload()}

    @app.get("/api/admin/profile-options")
    async def admin_profile_options():
        try:
            persona_list = personas_api.list_personas().get("personas", [])
        except Exception:
            persona_list = []
        plugin_names: List[str] = []
        if plugin_manager is not None:
            try:
                plugin_names = sorted(
                    p.get("name") for p in _plugin_states() if p.get("name")
                )
            except Exception:
                plugin_names = []
        tool_names: List[str] = []
        registry = getattr(session_manager, "_tool_registry", None)
        if registry is not None:
            try:
                tool_names = sorted(registry.names())
            except Exception:
                tool_names = []
        return {
            "success": True,
            "personas": persona_list,
            "plugins": plugin_names,
            "tools": tool_names,
        }

    # --------------------------------------------------------------- memory

    def _memory_plugin():
        if plugin_manager is None:
            return None
        for plugin in plugin_manager.plugins:
            if getattr(plugin, "name", "") == "long_term_memory":
                return plugin
        return None

    def _todo_snapshot(workspace: str) -> List[Dict[str, Any]]:
        """Current todo list for a workspace (empty when the plugin is off)."""
        if plugin_manager is None or not workspace:
            return []
        for plugin in plugin_manager.plugins:
            if getattr(plugin, "name", "") == "todo":
                try:
                    return plugin.web_snapshot(workspace)
                except Exception:
                    return []
        return []

    def _memory_call(method: str, *args, **kwargs):
        """Invoke a memory-plugin helper and degrade gracefully on failure.

        The plugin may live on a remote host (see ``src/remote``); a
        disconnected host or a missing helper must not turn every WebUI poll
        into a 500 with a full traceback in the log.
        """
        plugin = _memory_plugin()
        if plugin is None:
            return None
        try:
            result = getattr(plugin, method)(*args, **kwargs)
        except Exception as exc:
            log.warning(_i18n_t("web_ui_0245491845", "长期记忆插件调用 %s 失败: %s"), method, exc)
            return {"success": False, "enabled": True,
                    "error": _i18n_t("web_ui_090bb793f8", "长期记忆插件调用失败: {0}", (exc))}
        if isinstance(result, dict):
            return {"success": True, **result}
        return {"success": True, "data": result}

    @app.get("/api/memory/personas")
    async def memory_personas():
        payload = await asyncio.to_thread(_memory_call, "web_personas")
        if payload is None:
            return {"success": True, "enabled": False, "personas": [], "active": ""}
        return payload

    @app.get("/api/memory/atoms")
    async def memory_atoms(query: str = "", include_weak: bool = True,
                           limit: int = 200, offset: int = 0,
                           persona: str = ""):
        payload = await asyncio.to_thread(
            _memory_call, "web_list_atoms", query=query,
            include_weak=include_weak, limit=limit, offset=offset,
            persona=persona)
        if payload is None:
            return {"success": True, "enabled": False, "total": 0, "memories": []}
        return payload

    @app.post("/api/memory/atoms")
    async def memory_atom_add(request: Request):
        if _memory_plugin() is None:
            return {"success": False, "error": _i18n_t("web_ui_98306d9c6b", "长期记忆插件未启用")}
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        return await asyncio.to_thread(
            _memory_call,
            "web_add_atom",
            content=body.get("content", ""),
            atom_type=body.get("type", "factual"),
            importance=body.get("importance", 7),
            tags=body.get("tags") or [],
            scope=body.get("scope", "global"),
            person=body.get("person", ""),
            persona=body.get("persona", ""),
        )

    @app.delete("/api/memory/atoms/{atom_id}")
    async def memory_atom_delete(atom_id: str, persona: str = ""):
        if _memory_plugin() is None:
            return {"success": False, "error": _i18n_t("web_ui_98306d9c6b", "长期记忆插件未启用")}
        return await asyncio.to_thread(
            _memory_call, "web_delete_atom", atom_id, persona=persona)

    @app.get("/api/memory/persistent")
    async def memory_persistent_list(persona: str = ""):
        payload = await asyncio.to_thread(
            _memory_call, "web_list_persistent", persona=persona)
        if payload is None:
            return {"success": True, "enabled": False, "memories": []}
        return payload

    @app.post("/api/memory/persistent")
    async def memory_persistent_add(request: Request):
        if _memory_plugin() is None:
            return {"success": False, "error": _i18n_t("web_ui_98306d9c6b", "长期记忆插件未启用")}
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        return await asyncio.to_thread(
            _memory_call,
            "web_add_persistent",
            content=body.get("content", ""),
            atom_type=body.get("type", "factual"),
            importance=body.get("importance", 7),
            tags=body.get("tags") or [],
            note=body.get("note", ""),
            persona=body.get("persona", ""),
        )

    @app.delete("/api/memory/persistent")
    async def memory_persistent_delete(request: Request):
        if _memory_plugin() is None:
            return {"success": False, "error": _i18n_t("web_ui_98306d9c6b", "长期记忆插件未启用")}
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        return await asyncio.to_thread(
            _memory_call,
            "web_delete_persistent",
            body.get("content", ""), persona=body.get("persona", ""))

    @app.get("/api/memory/stats")
    async def memory_stats(persona: str = ""):
        payload = await asyncio.to_thread(_memory_call, "web_stats", persona=persona)
        if payload is None:
            return {"success": True, "enabled": False}
        return payload

    @app.get("/api/settings/config")
    async def settings_get(path: str):
        try:
            return {"success": True, **settings_api.read(path)}
        except settings_api.ConfigError as exc:
            return {"success": False, "error": str(exc)}
        except Exception as exc:  # pragma: no cover - defensive
            return {"success": False, "error": str(exc)}

    @app.post("/api/settings/config/parse")
    async def settings_parse(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        try:
            return {"success": True, **settings_api.parse(body.get("path"), body.get("content", ""))}
        except settings_api.ConfigError as exc:
            return {"success": False, "error": str(exc)}
        except Exception as exc:  # pragma: no cover - defensive
            return {"success": False, "error": str(exc)}

    @app.post("/api/settings/config")
    async def settings_save(request: Request):
        try:
            body = await request.json()
        except Exception:
            return {"success": False, "error": _i18n_t("web_ui_4f32bdb685", "无效的请求体")}
        path = body.get("path")
        try:
            if "data" in body:
                # Visual form save: structured data -> serialised config.
                saved = settings_api.write_struct(path, body.get("data"))
            else:
                saved = settings_api.write(path, body.get("content", ""))
        except settings_api.ConfigError as exc:
            return {"success": False, "error": str(exc)}
        except Exception as exc:  # pragma: no cover - defensive
            return {"success": False, "error": str(exc)}
        reload_result = settings_api.reload_plugin(plugin_manager, path)
        return {"success": True, "saved": saved, "reload": reload_result}

    # Companion mode hands its scheduler a synchronous dispatcher. Generation
    # runs on the scheduler thread; only the small history/socket commit is
    # scheduled onto the ASGI loop. The assistant message is persisted before
    # any tab is notified, so reconnects and later turns see the same history.
    def _companion_dispatch(session_id, text="", instruction="", on_sent=None):
        session = session_manager.get_session(session_id)
        if session is None or session.active_mode_id != "waifu":
            return False
        # The commit step runs on the ASGI loop, so resolve the owning account
        # here (on the calling thread) instead of relying on a local created by
        # a different socket handler.
        owner = session_manager.owner_of(session_id)
        companion = next((p for p in (plugin_manager.plugins if plugin_manager else [])
                          if getattr(p, "name", "") == "waifu_mode"), None)
        if companion is None or companion._is_sleeping(f"web:{session_id}"):
            return False
        if text and companion._is_sleeping(f"web:{session_id}"):
            return False
        from plugins.qq_adapter.companion import (
            build_companion_request,
            companion_values,
            is_generic_opening,
            placeholder_labels,
            render_companion_template,
            retry_note as companion_retry_note,
            transcript_lines,
        )
        from src.workspace import bind_workspace
        from src.session_context import bind_profile, bind_mode, bind_session
        import copy

        def continuation_options() -> dict:
            """The shared continuation policy from companion mode's config."""
            getter = getattr(companion, "opening_options", None)
            if not callable(getter):
                return {}
            try:
                return dict(getter() or {})
            except Exception as exc:  # never let a bad config block a message
                log.warning("companion continuation options: %s", exc)
                return {}

        def generate():
            with session_manager.companion_lock(session_id):
                if session.active_mode_id != "waifu" or companion._is_sleeping(f"web:{session_id}"):
                    return ""
                opening = str(text or "").strip()
                if not opening:
                    options = continuation_options()
                    entries = [
                        {"role": "assistant" if m.get("role") == "assistant" else "user",
                         "text": m.get("content")}
                        for m in session.conversation_history
                    ]
                    transcript = transcript_lines(
                        entries,
                        max_messages=int(options.get("context_messages") or 20),
                        max_chars=int(options.get("context_chars") or 4000))
                    users = [m for m in session.conversation_history if m.get("role") == "user"]
                    last_user = users[-1] if users else {}
                    last_user_text = str(last_user.get("display") or last_user.get("content") or "")
                    values = companion_values(
                        user_name=(session_manager.get_meta(session_id) or {}).get("owner", ""),
                        assistant_name=getattr(session.profile, "bot_name", ""),
                        chat_name=f"web:{session_id}",
                        last_user_message=last_user_text,
                        minutes_since_last_user="unknown",
                        unanswered_count=options.get("unanswered_count", 0))
                    prompt = render_companion_template(
                        instruction or _i18n_t("web_ui_e3dea8ed62",
                                               "自然地关心对方，只问一句。"), values)

                    def draft(note: str = "") -> str:
                        request = build_companion_request(
                            values=values, transcript=transcript, instruction=prompt,
                            platform="web", retry_note=note)
                        session._refresh_profile()
                        with bind_workspace(session.workspace), bind_profile(session.profile), \
                                bind_mode(getattr(session, "active_mode", None)), bind_session(session):
                            return str(session._process_with_history(
                                request, copy.deepcopy(session.conversation_history),
                                platform="web") or "").strip()

                    opening = draft()
                    # Same guard as the QQ path: a fresh "晚上好，今天累不累"
                    # right after a real exchange resets the topic.
                    if options.get("avoid_generic", True) and entries and opening \
                            and opening != "[NO_REPLY]" and is_generic_opening(opening):
                        for _attempt in range(int(options.get("generic_retry") or 0)):
                            candidate = draft(companion_retry_note(last_user_text))
                            if candidate and candidate != "[NO_REPLY]" \
                                    and not is_generic_opening(candidate):
                                opening = candidate
                                break
                        else:
                            if str(options.get("generic_fallback") or "skip") != "send":
                                log.info("companion opening still generic, skipped: %s", opening)
                                return ""
                if not opening or opening == "[NO_REPLY]" or companion._is_sleeping(f"web:{session_id}"):
                    return ""
                entry = {"role": "assistant", "content": opening, "companion": True}
                session.conversation_history.append(entry)
                session_manager.update_meta(session_id)
                try:
                    # Bind the same turn context the normal reply path uses, so
                    # memory / remote hooks see this session and its workspace.
                    with bind_workspace(session.workspace), \
                            bind_profile(session.profile), \
                            bind_mode(getattr(session, "active_mode", None)), \
                            bind_session(session):
                        session.hook_manager.emit(
                            "message:after", message="", answer=opening)
                except Exception as exc:
                    log.warning("companion finish hook: %s", exc)
                return opening

        opening = generate()
        if not opening:
            return False

        async def commit():
            loop = asyncio.get_running_loop()
            room = _session_room(session_id)
            await sio.emit('companion:message', {
                'session_id': session_id, 'text': opening,
                'history': session.conversation_history,
            }, room=room)
            await _emit_sessions_updated(owner)
            if on_sent is not None:
                on_sent()
        try:
            asyncio.run_coroutine_threadsafe(commit(), _mode_loop["loop"]).result(timeout=10)
        except Exception as exc:
            log.warning("Web companion commit failed: %s", exc)
            return False
        return True

    if plugin_manager is not None:
        companion_plugin = next((p for p in plugin_manager.plugins
                                 if getattr(p, "name", "") == "waifu_mode"), None)
        if companion_plugin is not None:
            companion_plugin._web_runtime = _companion_dispatch

    @sio.event
    async def connect(sid, environ):
        account = auth.account_from_environ(environ)
        if auth.enabled and account is None:
            # No (or invalid/expired) cookie: refuse the handshake so an
            # unauthenticated client can never receive a single event.
            log.info(_i18n_t("web_ui_9d5e3dce28", "拒绝未登录的 WebSocket 连接"))
            raise ConnectionRefusedError("unauthorized")
        with _sid_lock:
            _sid_accounts[sid] = account or dict(LOCAL_ACCOUNT)
        owner = (account or {}).get("uid")
        if owner:
            auth.note_seen(owner)
        log.debug(f"Web client connected: {sid} (owner={owner})")
        try:
            loop = asyncio.get_running_loop()
            _mode_loop["loop"] = loop
            _model_loop["loop"] = loop
        except RuntimeError:
            pass
        try:
            await sio.enter_room(sid, _owner_room(owner))
        except Exception:
            pass
        await sio.emit('state:init', _state_payload(session_manager, _is_running, owner), to=sid)

    @sio.event
    async def disconnect(sid):
        with _sid_lock:
            _sid_accounts.pop(sid, None)
        log.debug(f"Web client disconnected: {sid}")

    @sio.event
    async def list_workspaces(sid, data=None):
        owner = _owner_of(sid)
        await sio.emit('workspaces:updated',
                       {'workspaces': session_manager.workspace_summaries(owner)}, to=sid)

    @sio.event
    async def create_workspace(sid, data):
        data = data or {}
        owner = _owner_of(sid)
        path = (data.get('path') or '').strip()
        name = data.get('name')
        try:
            record = session_manager.create_workspace(path, name, owner=owner)
        except FileNotFoundError:
            await sio.emit('workspace:error',
                           {'code': 'not-found', 'message': f"Path does not exist: {path}"}, to=sid)
            return
        except NotADirectoryError:
            await sio.emit('workspace:error',
                           {'code': 'not-a-directory', 'message': f"Not a directory: {path}"}, to=sid)
            return
        except ValueError:
            await sio.emit('workspace:error',
                           {'code': 'empty-path', 'message': 'path is required'}, to=sid)
            return

        await sio.emit('workspace:created', {
            'workspace': record,
            'activate': bool(data.get('activate')),
        }, to=sid)
        await _emit_workspaces_updated(owner)

    @sio.event
    async def relocate_workspace(sid, data):
        """Point an existing workspace at a different folder."""
        data = data or {}
        owner = _owner_of(sid)
        ok = session_manager.update_workspace_path(
            data.get('workspace_id'), data.get('path') or '', owner=owner)
        if ok:
            await _emit_state_updated(owner)
        else:
            await sio.emit('workspace:error',
                           {'code': 'invalid-path',
                            'message': 'Folder is missing, not a directory, or already used '
                                       'by another workspace'}, to=sid)

    @sio.event
    async def rename_workspace(sid, data):
        data = data or {}
        owner = _owner_of(sid)
        if session_manager.rename_workspace(
                data.get('workspace_id'), data.get('name') or '', owner=owner):
            await _emit_workspaces_updated(owner)
        else:
            await sio.emit('workspace:error',
                           {'code': 'name-conflict',
                            'message': 'Workspace name is blank or already in use'}, to=sid)

    @sio.event
    async def delete_workspace(sid, data):
        data = data or {}
        owner = _owner_of(sid)
        ok = session_manager.delete_workspace(
            data.get('workspace_id'), delete_sessions=bool(data.get('delete_sessions')),
            owner=owner)
        if not ok:
            await sio.emit('workspace:error',
                           {'code': 'not-removable',
                            'message': 'Workspace not found or cannot be removed'}, to=sid)
            return
        await _emit_state_updated(owner)

    @sio.event
    async def set_session_workspace(sid, data):
        data = data or {}
        owner = _owner_of(sid)
        ok = session_manager.set_session_workspace(
            data.get('session_id'), data.get('workspace_id'), owner=owner)
        if ok:
            await _emit_state_updated(owner)
        else:
            await sio.emit('workspace:error',
                           {'code': 'move-failed', 'message': 'Could not move session'}, to=sid)

    @sio.event
    async def rename_session(sid, data):
        session_id = data.get('session_id')
        name = data.get('name', '').strip()
        owner = _owner_of(sid)
        if session_id and name and session_manager.get_meta(session_id, owner) is not None:
            session_manager.rename_session(session_id, name, owner)
            await _emit_sessions_updated(owner)

    @sio.event
    async def ask_answer(sid, data):
        """Resolve a pending ``ask_user`` question from the client."""
        data = data or {}
        owner = _owner_of(sid)
        ask_id = str(data.get('id') or '')
        with _asks_lock:
            entry = _pending_asks.get(ask_id)
        if entry is None:
            return
        if session_manager.get_meta(entry.get('session_id'), owner) is None:
            return
        entry['holder']['answer'] = data.get('answer', '')
        entry['event'].set()
        with _live_lock:
            for live in _live_turns.values():
                for part in live.get('parts', []):
                    if part.get('type') == 'ask' and part.get('id') == ask_id:
                        part['answered'] = True
                        part['answer'] = data.get('answer', '')

    async def _stream_turn(sid, session_id, s, runner, was_first_message=False,
                           state: Optional[Dict[str, Any]] = None):
        """Run a turn's worker in a thread and stream its events to its room.

        ``runner(callbacks, ask_handler, abort_event, emit_safe, flush)``
        performs the actual work and returns the final answer. ``flush`` waits
        until every queued stream event has been delivered, which lets the
        runner commit its history entries *after* the live turn snapshot is
        removed — so a client switching at that moment never sees the turn
        twice. If the runner raises after the session stored a
        ``pending_resume``, the client is told via ``turn:interrupted`` so it
        can offer to continue instead of restarting.

        ``state`` is shared with ``runner`` and with the stop button: setting
        ``state["abandoned"]`` (see ``_abandon_stream``) detaches this turn, so
        the loop stops streaming, the streamed events are dropped at the source
        and the epilogue (``message:complete`` / ``turn:interrupted``) is left
        to whoever detached it.
        """
        loop = asyncio.get_running_loop()
        event_queue = queue.Queue()
        flush_done = threading.Event()
        if state is None:
            state = _new_stream_state(session_id)

        def emit_safe(event, edata):
            # Once the turn is detached nobody is waiting for its events: the
            # orphaned tool may still finish and re-emit tool:result, which
            # must not land in the live state of whatever runs next.
            if state["abandoned"]:
                return
            # Tag every streamed event with the session it belongs to. The
            # client may have switched to another conversation while this turn
            # is still running; without the id its events would be applied to
            # whatever pane happens to be open (or dropped), and switching back
            # would show an empty conversation.
            payload = edata if isinstance(edata, dict) else {'data': edata}
            if 'session_id' not in payload:
                payload = {**payload, 'session_id': session_id}
            event_queue.put((event, payload))

        def flush():
            if state["abandoned"]:
                return
            # Sentinel event: the async loop signals when everything queued
            # before it has been emitted (and folded into the live snapshot).
            event_queue.put(('__flush__', {'session_id': session_id}))
            flush_done.wait(timeout=10.0)

        # Only the *final answer* is held back in non-streaming sessions: the
        # thinking trace and tool cards are progress information and stay live.
        # The finished answer is merged into the same assistant bubble when the
        # turn ends, so the thinking blocks collected here are never discarded.
        stream_answer = session_manager.streaming_enabled(session_id)
        callbacks = {
            'thinking:start': lambda d: emit_safe('thinking:start', d),
            'thinking:block': lambda d: emit_safe('thinking:block', d),
            'thinking:summary_chunk': lambda d: emit_safe('thinking:summary_chunk', d),
            'thinking:end': lambda d: emit_safe('thinking:end', d),
            'tool:streaming': lambda d: emit_safe('tool:streaming', d),
            'tool:args': lambda d: emit_safe('tool:args', d),
            'tool:ready': lambda d: emit_safe('tool:ready', d),
            'tool:exec': lambda d: emit_safe('tool:exec', d),
            'tool:result': lambda d: emit_safe('tool:result', d),
        }
        if stream_answer:
            callbacks.update({
                'answer:start': lambda d: emit_safe('answer:start', d),
                'answer:chunk': lambda d: emit_safe('answer:chunk', d),
                'answer:end': lambda d: emit_safe('answer:end', d),
            })

        def ask_handler(question, options=None, multi=False, timeout=600.0):
            """Emit an ``ask:start`` event and block until the client answers."""
            ask_id = uuid.uuid4().hex
            event = threading.Event()
            holder: Dict[str, Any] = {}
            with _asks_lock:
                _pending_asks[ask_id] = {"event": event, "holder": holder,
                                         "session_id": session_id}
            emit_safe('ask:start', {
                'id': ask_id,
                'session_id': session_id,
                'question': question,
                'options': list(options or []),
                'multi': bool(multi),
            })
            answered = event.wait(timeout=max(float(timeout or 0), 1.0))
            with _asks_lock:
                _pending_asks.pop(ask_id, None)
            if not answered:
                return _i18n_t("web_ui_91bd0cc978", "(用户未在时限内回复)")
            return str(holder.get('answer', ''))

        abort_event = threading.Event()
        with _abort_lock:
            _abort_events[session_id] = abort_event
        # ``_running_inc`` must happen before the turn becomes visible to the
        # stop button: ``_abandon_stream`` decrements exactly what this call
        # increments, and a detach between the two would leave the count at 1
        # forever (the session would look busy with nothing running).
        _running_inc(session_id)
        with _streams_lock:
            _streams[session_id] = state
        await _broadcast_busy(session_id)

        outcome: Dict[str, Any] = {"ok": False}

        def process():
            from src.workspace import bind_workspace
            # The worker runs the whole turn inside this session's workspace.
            # Publish this turn's emitter so hook-driven notifications (e.g.
            # ``context:compacted``) can reach the right browser tab.
            _turn_notify.emit = emit_safe
            _turn_notify.session_id = session_id
            try:
                with bind_workspace(s.workspace):
                    try:
                        outcome["answer"] = runner(callbacks, ask_handler, abort_event,
                                                   emit_safe, flush)
                        outcome["ok"] = True
                    except Exception as exc:
                        outcome["error"] = str(exc) or type(exc).__name__
                        outcome["resumable"] = bool(getattr(s, "pending_resume", None))
                        log.error(f"turn failed: {type(exc).__name__}: {exc}")
            finally:
                _turn_notify.emit = None
                _turn_notify.session_id = None

        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(process)

        room = _session_room(session_id)
        emit_lock = _live_emit_lock(session_id)

        try:
            while (not state["abandoned"]
                   and (not future.done() or not event_queue.empty())):
                try:
                    event, edata = event_queue.get(timeout=0.05)
                except queue.Empty:
                    await asyncio.sleep(0.02)
                    continue
                if event == '__flush__':
                    flush_done.set()
                    continue
                async with emit_lock:
                    _live_apply(session_id, event, edata)
                    await sio.emit(event, edata, room=room)
        finally:
            # Unblock a worker still waiting on ``flush`` after a failure.
            flush_done.set()
            if not state["abandoned"]:
                # Drop this session's abort flag. The event object itself stays
                # referenced by the worker, so a late stop can still take effect.
                with _abort_lock:
                    if _abort_events.get(session_id) is abort_event:
                        _abort_events.pop(session_id, None)
                _running_dec(session_id)
                _live_finish(session_id)
                # Ref-counted, so a queued/overlapping turn keeps the flag true.
                await _broadcast_busy(session_id)
            with _streams_lock:
                if _streams.get(session_id) is state:
                    _streams.pop(session_id, None)

        # The worker already recorded any exception in ``outcome``; swallow the
        # re-raised copy here so this coroutine never becomes an unretrieved
        # task and the UI is driven purely by the events below.
        try:
            future.result()
        except Exception:
            pass

        if state["abandoned"]:
            # ``_abandon_stream`` already unlocked the session and told the
            # browser; this turn is over as far as anyone is concerned. The
            # worker may still be blocked on a tool that ignores every killer;
            # it has no way left to reach the UI or the history.
            return {"ok": False, "abandoned": True}

        if outcome.get("ok"):
            await sio.emit('message:complete', {
                'session_id': session_id,
                'stream': stream_answer,
                'content': outcome.get('answer') or '',
                'history': s.conversation_history,
                'versions': _history_version_info(s.conversation_history),
                'todos': _todo_snapshot(s.workspace),
            }, room=room)
            # The stop button ends the turn without a model reply: tell the
            # user the round was terminated instead of leaving them with a
            # bubble that silently stops mid-way. ``last_turn_stopped`` covers
            # the escalation (the tool ignored the soft stop, so the handler
            # killed it) -- the same ending from the user's point of view.
            if (getattr(s, "last_turn_soft_stopped", False)
                    or getattr(s, "last_turn_stopped", False)):
                text = _i18n_t("web_ui_c4f8b21d07", "⏹ 本轮已被用户终止。")
                if i18n:
                    text = i18n.t("turn_terminated_by_user", "⏹ 本轮已被用户终止。")
                await sio.emit('notice', {
                    'message': text, 'session_id': session_id, 'level': 'error',
                }, room=room)
            await _emit_sessions_updated(session_manager.owner_of(session_id))
            if was_first_message:
                def do_auto_name():
                    try:
                        session_manager.auto_name_session(session_id)
                        import asyncio as aio
                        coro = _emit_sessions_updated(session_manager.owner_of(session_id))
                        aio.run_coroutine_threadsafe(coro, loop)
                    except Exception as e:
                        log.error(f"Auto-name error (thread): {e}")
                threading.Thread(target=do_auto_name, daemon=True).start()
        else:
            await sio.emit('turn:interrupted', {
                'session_id': session_id,
                'message': outcome.get('error') or '',
                'resumable': bool(outcome.get('resumable')),
            }, room=room)
            await _emit_sessions_updated(session_manager.owner_of(session_id))

        return outcome

    def _resolve_image_uris(image_ids: Optional[List[str]]) -> List[str]:
        uris: List[str] = []
        for iid in image_ids or []:
            path = UPLOADS_DIR / str(iid)
            uri = _path_to_data_uri(path) if path.is_file() else None
            if uri:
                uris.append(uri)
        return uris

    async def _run_prompt_turn(sid, session_id, s, payload,
                               origin_sid: Optional[str] = None):
        """Run one ordinary prompt turn (slash commands are handled elsewhere).

        ``payload`` carries ``message`` / ``display`` / ``attachments`` /
        ``image_ids`` so a freshly typed prompt and a replayed queued one take
        exactly the same path.
        """
        message = payload.get('message') or ''
        display = payload.get('display') or ''
        attachments_meta = payload.get('attachments') or []
        image_uris = _resolve_image_uris(payload.get('image_ids'))

        if sid:
            # Every tab looking at this session receives the stream, including
            # one that was opened (or refreshed) after the turn started.
            try:
                await sio.enter_room(sid, _session_room(session_id))
            except Exception as exc:  # the sender may have disconnected
                log.debug(f"enter_room failed for {sid}: {exc}")

        companion_plugin = next((p for p in (plugin_manager.plugins if plugin_manager else [])
                                 if getattr(p, "name", "") == "waifu_mode"), None)
        if companion_plugin is not None and s.active_mode_id == "waifu":
            companion_plugin.web_note_user(session_id)
            if companion_plugin._is_sleeping(f"web:{session_id}"):
                entry = {"role": "user", "content": message}
                if display:
                    entry["display"] = display
                if attachments_meta:
                    entry["attachments"] = attachments_meta
                s.conversation_history.append(entry)
                session_manager.update_meta(session_id, message_count=len(s.conversation_history))
                await sio.emit('companion:message', {
                    'session_id': session_id, 'text': '', 'sleeping': True,
                    'history': s.conversation_history}, room=_session_room(session_id))
                await sio.emit('notice', {
                    'session_id': session_id, 'level': 'info',
                    'message': i18n.t('waifu_web_sleeping', '陪伴模式正在睡觉，消息已保留，醒来后再回复。')
                    if i18n else 'Companion mode is asleep; your message is kept for later.'},
                    room=_session_room(session_id))
                return {"ok": True, "sleeping": True}
        meta = session_manager.get_meta(session_id)
        was_first_message = meta['message_count'] == 0

        session_manager.update_meta(session_id,
            message_count=meta.get('message_count', 0) + 1)

        history = s.conversation_history
        stream_state = _new_stream_state(session_id)

        def runner(callbacks, ask_handler, abort_event, emit_safe, flush):
            # Tag the turn with the configured WebUI user so the memory plugin
            # can scope and recall per-user, while history keeps the clean text.
            annotated = _annotate_web_user(message, _prompt_username(sid, session_id))
            s._begin_turn(annotated)
            try:
                answer = s._process_with_history(
                    annotated, history, callbacks,
                    images=image_uris or None,
                    platform="web",
                    asker=ask_handler,
                    cancel_event=abort_event,
                    # Non-streaming: buffer the whole reasoning trace and let the
                    # summary model read it in one piece.
                    thinking_stream=session_manager.streaming_enabled(session_id),
                )
            except Exception:
                # Keep enough context to resume: the user text/attachments that
                # were never written to history plus the annotated hook message.
                if s.pending_resume is not None:
                    s.pending_resume["message"] = message
                    s.pending_resume["display"] = display
                    s.pending_resume["attachments"] = attachments_meta
                    s.pending_resume["annotated"] = annotated
                    s.pending_resume["append_user"] = True
                raise
            if stream_state["abandoned"]:
                # The user stopped this turn and it could not be unwound in
                # time: the session has already moved on, so nothing may be
                # written to the history or handed to memory hooks.
                return ""
            user_entry: Dict[str, Any] = {"role": "user", "content": message}
            if display:
                user_entry["display"] = display
            if attachments_meta:
                user_entry["attachments"] = attachments_meta
            # Deliver the last queued chunks before switching history/live
            # atomically, so a concurrent ``switch_session`` cannot replay a
            # turn that is both in history and in the live snapshot.
            flush()
            web_record = _live_web_record(session_id, answer)

            def record():
                s.conversation_history.append(user_entry)
                # A stopped turn often has no answer at all; storing an empty
                # assistant message would make the next request malformed. The
                # same goes for a turn that a newer prompt preempted before it
                # produced a single token.
                preempted = (getattr(s, "last_turn_stopped", False)
                             or getattr(s, "last_turn_interrupted", False))
                if answer or not preempted:
                    assistant_entry: Dict[str, Any] = {"role": "assistant", "content": answer or ""}
                    sent_files = _live_sent_files(session_id)
                    if sent_files:
                        assistant_entry["attachments"] = sent_files
                    if web_record:
                        assistant_entry["web"] = web_record
                    s.conversation_history.append(assistant_entry)

            _live_commit(session_id, record)
            session_manager.update_meta(
                session_id,
                message_count=len([m for m in s.conversation_history if m['role'] == 'user']),
            )
            try:
                s._finish_turn(message, answer, hook_message=annotated)
            except Exception as exc:  # never let hooks kill a finished turn
                log.error(f"finish_turn hook error: {exc}")
            return answer

        _live_start(session_id, display or message, attachments_meta, append_user=True)
        # Other tabs showing this session need the user bubble and an assistant
        # scaffold before the streamed events arrive. A replayed queued prompt
        # intentionally carries no ``origin_sid``: no tab seeded bubbles for it,
        # so every open tab (including the one that typed it) must add them.
        started: Dict[str, Any] = {
            'session_id': session_id,
            'mode': 'send',
            'text': display or message,
            'attachments': attachments_meta,
        }
        if origin_sid:
            started['origin_sid'] = origin_sid
        await sio.emit('turn:started', started, room=_session_room(session_id))
        return await _stream_turn(sid, session_id, s, runner,
                                  was_first_message=was_first_message,
                                  state=stream_state)

    async def _drain_queue(session_id: str, sid: Optional[str] = None,
                           previous: Optional[Dict[str, Any]] = None) -> bool:
        """Send the prompts that piled up while a turn was running.

        Called after every turn (send / regenerate / continue). One iteration
        per unit of work: with ``queue.batch`` (default) everything waiting
        becomes a single follow-up turn - joined in the order it was typed, so
        the model reads it as one train of thought; with batching off the
        prompts are replayed one after another.

        ``previous`` is the outcome of the turn that just finished. A failed
        turn parks the queue instead of replaying it: the same error would hit
        every waiting prompt and bury the real cause in noise.

        Returns ``True`` when the queue ended up empty, ``False`` when the
        drain stopped early (another turn is running, or the queue is parked
        after a failure).
        """
        while True:
            # Returns True when the queue is empty (or the session is gone) and
            # False when it stopped early - another turn is running, or the
            # previous turn failed and the queue must stay parked.
            if _is_running(session_id):
                return False
            s = session_manager.get_session(session_id)
            if s is None:
                _queue_clear(session_id)
                return True
            if previous is not None and not previous.get('ok'):
                await sio.emit('notice', {
                    'message': (
                        i18n.t("queue_paused",
                               "本轮出错了，排队中的消息已保留，稍后可再发送。")
                        if i18n else "The last turn failed; queued messages were kept."
                    ),
                    'session_id': session_id,
                    'level': 'error',
                }, room=_session_room(session_id))
                return False
            taken = _queue_take(session_id)
            if not taken:
                return True
            await _emit_queue(session_id)
            payload = _merge_queue_payload(taken)
            previous = await _run_prompt_turn(sid, session_id, s, payload)

    def _spawn_drain(session_id: str, sid: Optional[str] = None,
                     previous: Optional[Dict[str, Any]] = None) -> None:
        """Run a queue drain as a background task, logging its failures."""
        def _run():
            return asyncio.create_task(
                _drain_owned(session_id, sid, previous=previous))

        try:
            task = _run()
        except RuntimeError as exc:  # no running loop (shutting down)
            log.debug(f"queue drain not scheduled: {exc}")
            return

        def _done(t):
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                log.error(f"queue drain failed: {type(exc).__name__}: {exc}")

        task.add_done_callback(_done)

    async def _drain_owned(session_id: str, sid: Optional[str] = None,
                           previous: Optional[Dict[str, Any]] = None) -> None:
        """Drain the queue while owning the session.

        Used after turns that do not go through ``send_message`` (regenerate /
        continue) and to pick up prompts that arrived in the microsecond gap
        between releasing ownership and checking the queue again.
        """
        if _is_running(session_id):
            return
        token = _claim_turn(session_id)
        if token is None:
            # Someone else owns the session; their loop drains the queue.
            return
        empty = False
        try:
            empty = await _drain_queue(session_id, sid, previous=previous)
        finally:
            # Only look for late arrivals when the queue really was empty;
            # a parked queue (previous turn failed) must not be replayed.
            if empty and _release_turn_and_pending(session_id, token):
                _spawn_drain(session_id, sid)
            else:
                _release_turn(session_id, token)

    @sio.event
    async def send_message(sid, data):
        session_id = data.get('session_id')
        message = data.get('message', '').strip()
        owner = _owner_of(sid)
        account = _account_of(sid)
        # Clean text the user actually typed (model keeps the file contents),
        # plus the attachment records used to rebuild file cards on reload.
        display = (data.get('display') or '').strip()
        attachments_meta = [
            item for item in (
                _sanitize_attachment(rec)
                for rec in (data.get('attachments') or [])[:MAX_ATTACHMENTS]
            )
            if item is not None and _upload_allowed(item.get("id", ""), account)
        ]
        # Same rule for native image ids: only files this account uploaded (or
        # an admin) may be fed to the model.
        image_ids = [str(iid) for iid in (data.get('images') or [])
                     if _upload_allowed(str(iid), account)]

        if not session_id or not message:
            return

        s = session_manager.get_session(session_id, owner)
        if not s:
            err_msg = "Session not found"
            if i18n:
                err_msg = i18n.t("session_not_found")
            await sio.emit('error', {'message': err_msg, 'session_id': session_id}, to=sid)
            return

        # ``/stop`` is a control action, not a prompt: it cancels everything the
        # session is doing (main-model stream + running tools), releases a
        # blocked question and returns before anything is written to history.
        if message.startswith('/'):
            stopping = parse_command(message)
            if stopping is not None and stopping.name == 'stop':
                dropped = _queue_clear(session_id)
                count = _stop_session_turns(session_id, s)
                await _emit_queue(session_id)
                if count:
                    text = _i18n_t("web_ui_49a1fffd48", "⏹ 已停止 %d 个进行中的回合。") % count
                    if i18n:
                        text = i18n.t("stop_requested",
                                      "⏹ 已停止 {count} 个进行中的回合。",
                                      count=count)
                else:
                    text = _i18n_t("web_ui_ca4da20595", "当前没有正在生成的内容。")
                    if i18n:
                        text = i18n.t("stop_idle", "当前没有正在生成的内容。")
                if dropped:
                    text += " " + (
                        i18n.t("queue_dropped",
                               "已丢弃 {count} 条排队中的消息。", count=dropped)
                        if i18n else "Dropped %d queued message(s)." % dropped
                    )
                await sio.emit('notice', {
                    'message': text, 'session_id': session_id, 'level': 'info',
                }, to=sid)
                return

        # One turn at a time per session: a second prompt while one is running
        # would interleave two streams into the same bubble. Commands still go
        # through (``/clear`` mid-turn keeps working as before); ordinary
        # prompts preempt the running turn and are sent by ``_drain_queue`` as
        # soon as it returns.
        if not message.startswith('/'):
            decision = _claim_or_queue(session_id, {
                'id': uuid.uuid4().hex,
                'message': message,
                'display': display or message,
                'attachments': attachments_meta,
                'image_ids': list(image_ids),
                'queued_at': time.time(),
            }, s)
            if not decision.get("claimed"):
                limit = decision.get("limit") or _queue_limit()
                if not decision.get("ok"):
                    full = _i18n_t("web_ui_f9e96aa187", "排队已满（最多 %d 条），这条消息没有加入。") % limit
                    if i18n:
                        full = i18n.t("queue_full",
                                      "排队已满（最多 {max} 条），这条消息没有加入。",
                                      max=limit)
                    await sio.emit('notice', {
                        'message': full, 'session_id': session_id, 'level': 'error',
                    }, to=sid)
                    return
                await _emit_queue(session_id, to=sid)
                added = _i18n_t("web_ui_c3f04e03cb", "已加入排队（%d/%d），将打断当前回复并立即发送。") % (
                    decision.get("size") or 0, limit)
                if i18n:
                    added = i18n.t("queue_added",
                                   "已加入排队（{count}/{max}），将打断当前回复并立即发送。",
                                   count=decision.get("size") or 0, max=limit)
                await sio.emit('notice', {
                    'message': added, 'session_id': session_id, 'level': 'info',
                }, to=sid)
                return

            owner_token = decision.get("token")
            outcome: Optional[Dict[str, Any]] = None
            try:
                outcome = await _run_prompt_turn(sid, session_id, s, {
                    'message': message,
                    'display': display,
                    'attachments': attachments_meta,
                    'image_ids': list(image_ids),
                }, origin_sid=sid)
                if outcome is not None and outcome.get("abandoned"):
                    # The stop button detached this turn (a tool would not
                    # return). It no longer owns the session and must not drain
                    # -- and must not touch the history it never produced.
                    return
                # Prompts typed while this turn was running are sent now.
                await _drain_queue(session_id, sid, previous=outcome)
            finally:
                # Anything that arrived between the last queue check and this
                # release is picked up by a fresh owner instead of waiting for
                # an unrelated turn. The token keeps an orphaned worker from
                # releasing the turn that replaced it.
                still_queued = _release_turn_and_pending(session_id, owner_token)
                if (still_queued and outcome is not None
                        and outcome.get("ok") and not outcome.get("abandoned")):
                    _spawn_drain(session_id, sid, previous=outcome)
            return

        # --- Handle slash commands ---

        if message.startswith('/'):
            # Every tab looking at this session receives the stream, including
            # one that was opened (or refreshed) after the turn started.
            await sio.enter_room(sid, _session_room(session_id))

            meta = session_manager.get_meta(session_id)

            session_manager.update_meta(session_id,
                message_count=meta.get('message_count', 0) + 1)
            # Only the first token is the command name. Splitting it off here
            # (and never re-joining it with the arguments) means a long prompt
            # typed after the command is reported as arguments, not swallowed
            # into the command name.
            parsed = parse_command(message)
            cmd_name = parsed.name if parsed else ''
            cmd_args = parsed.args if parsed else []
            mode_before = s.active_mode_id

            if cmd_name == 'clear':
                s.conversation_history.clear()
                reset_context = getattr(s, 'reset_turn_context', None)
                if callable(reset_context):
                    reset_context()
                try:
                    s.reset_tool_discovery()
                except Exception:
                    pass
                session_manager.update_meta(session_id, message_count=0)
                _queue_clear(session_id)
                await _emit_queue(session_id)
                await sio.emit('history:cleared', {'session_id': session_id}, to=sid)
                await _emit_sessions_updated(owner)
                return

            # Set when the command already announced itself (*"please wait"*), in
            # which case the answer stream is open and must not be restarted -
            # a second ``answer:start`` resets the typewriter and would retype
            # the whole bubble.
            pre_notice = None

            if cmd_name in ('exit', 'quit'):
                goodbye_msg = "Goodbye!"
                if i18n:
                    goodbye_msg = i18n.t("goodbye")
                final_answer = goodbye_msg
            else:
                # Bind the session profile/mode so /help, /tools and /mode only
                # see what is enabled for this session.
                s._refresh_profile()
                s._refresh_mode()

                # Slow commands (image generation) announce themselves first, so
                # the user sees a "working on it" line immediately instead of a
                # silent minute. Looked up under the session profile/mode: a
                # command hidden by them must not be announced.
                with bind_session(s), bind_profile(s.profile), \
                        bind_mode(s.active_mode), bind_role(ROLE_ADMIN):
                    pre_notice = s.cmd_registry.notice_for(cmd_name, cmd_args)
                if pre_notice:
                    await sio.emit('answer:start', {'session_id': session_id}, to=sid)
                    await sio.emit('answer:chunk', {
                        'session_id': session_id,
                        # Two newlines keep the notice as its own paragraph
                        # above whatever the command ends up printing.
                        'text': pre_notice + '\n\n',
                    }, to=sid)

                # Command handlers run on a worker thread, so a hook they emit
                # (``context:compacted`` from ``/compact``) has to be scheduled
                # back onto this event loop to reach the browser tab. Without
                # this the user sees "/compact done" but no summary card.
                loop = asyncio.get_running_loop()

                def _emit_from_worker(event: str, payload: dict) -> None:
                    data_ = dict(payload or {})
                    data_.setdefault('session_id', session_id)
                    asyncio.run_coroutine_threadsafe(
                        sio.emit(event, data_, to=sid), loop)

                def _run_command():
                    with bind_session(s), bind_profile(s.profile), \
                            bind_mode(s.active_mode), bind_role(ROLE_ADMIN):
                        _turn_notify.emit = _emit_from_worker
                        _turn_notify.session_id = session_id
                        try:
                            return s.cmd_registry.execute_detailed(cmd_name, cmd_args)
                        finally:
                            _turn_notify.emit = None
                            _turn_notify.session_id = None

                # Commands can do real work (image generation, shell, MCP...).
                # Running them on the event loop would freeze every other
                # session and the panel itself, so hand them to a worker thread
                # the same way the QQ adapter does.
                status, output = await asyncio.to_thread(_run_command)
                if status == COMMAND_DENIED:
                    forbidden_msg = (
                        f"Command /{cmd_name} requires administrator permission"
                    )
                    if i18n:
                        forbidden_msg = i18n.t(
                            "command_forbidden",
                            "命令 /{cmd} 需要管理员权限（发送 /help 查看可用命令）",
                            cmd=cmd_name,
                        )
                    final_answer = forbidden_msg
                elif status == COMMAND_DISABLED:
                    unknown_msg = (
                        f"Command /{cmd_name} exists but the plugin that owns "
                        "it is not enabled in the active profile"
                    )
                    if i18n:
                        unknown_msg = i18n.t(
                            "command_unavailable",
                            "命令 /{cmd} 存在，但当前配置档案没有启用它所属的插件",
                            cmd=cmd_name,
                        )
                    final_answer = unknown_msg
                elif status != COMMAND_OK:
                    unknown_msg = f"Unknown command: /{cmd_name}"
                    if i18n:
                        unknown_msg = i18n.t("unknown_command", cmd=cmd_name)
                    final_answer = unknown_msg
                else:
                    final_answer = "" if output is None else str(output)
                    if not final_answer.strip():
                        final_answer = (
                            i18n.t("command_no_output", "（命令无输出）")
                            if i18n else "(command produced no output)"
                        )

            # ``/mode`` (and a plugin command calling ``session.set_mode``)
            # changed this conversation's capability set: persist it and tell
            # every tab watching the session so the composer selector follows.
            mode_after = s.active_mode_id
            if mode_after != mode_before:
                session_manager.update_meta(session_id, mode=mode_after)
                mode_obj = s.active_mode
                session_manager.apply_mode_stream_policy(session_id, mode_obj)
                await sio.emit('mode:changed', {
                    'session_id': session_id,
                    'mode': mode_obj.to_dict() if mode_obj is not None else None,
                    'mode_id': mode_after,
                    'stream': session_manager.streaming_enabled(session_id),
                }, room=_session_room(session_id))
                await _emit_sessions_updated(owner)

            if not pre_notice:
                await sio.emit('answer:start', {'session_id': session_id}, to=sid)
            await sio.emit('answer:chunk', {'session_id': session_id, 'text': final_answer}, to=sid)
            await sio.emit('answer:end', {'session_id': session_id}, to=sid)
            s.conversation_history.append({"role": "user", "content": message})
            s.conversation_history.append({"role": "assistant", "content": final_answer})
            session_manager.update_meta(session_id,
                message_count=len([m for m in s.conversation_history if m['role'] == 'user']))
            await sio.emit('message:complete', {
                'session_id': session_id,
                'content': final_answer,
                'history': s.conversation_history,
                'versions': _history_version_info(s.conversation_history),
                'todos': _todo_snapshot(s.workspace),
            }, to=sid)
            await _emit_sessions_updated(owner)
            return

    async def _emit_turn_error(sid, session_id, key, fallback):
        await sio.emit('error', {
            'message': i18n.t(key, fallback) if i18n else fallback,
            'session_id': session_id,
        }, to=sid)

    async def _rerun_turn(sid, session_id, s, turn_index=None, new_text=None):
        """Re-run one user turn, dropping everything that came after it.

        Used by ``regenerate`` (keep the prompt) and ``edit_message`` (replace
        it). Regenerating appends the new answer to the turn's version list so
        the UI can switch back; editing starts a fresh list, because the old
        answers belong to a different question.
        """
        history = s.conversation_history
        positions = _user_turn_positions(history)
        if not positions:
            await _emit_turn_error(sid, session_id, "nothing_to_regenerate",
                                   "Nothing to regenerate")
            return
        if turn_index is None:
            pos = len(positions) - 1
        else:
            try:
                pos = int(turn_index)
            except (TypeError, ValueError):
                pos = -1
            if pos < 0 or pos >= len(positions):
                await _emit_turn_error(sid, session_id, "nothing_to_regenerate",
                                       "Nothing to regenerate")
                return
        if _is_running(session_id):
            await sio.emit('notice', {
                'message': i18n.t("turn_already_running", "A turn is already running.")
                if i18n else "A turn is already running.",
                'session_id': session_id,
                'level': 'info',
            }, to=sid)
            return

        user_idx = positions[pos]
        user_entry = history[user_idx]
        mode = 'regenerate'
        if new_text is not None:
            text = (new_text or '').strip()
            if not text:
                await _emit_turn_error(sid, session_id, "message_cannot_be_empty",
                                       "Message cannot be empty")
                return
            user_entry['content'] = text
            user_entry['display'] = text
            # A different question gets a fresh reply chain.
            user_entry.pop('replies', None)
            user_entry.pop('reply_index', None)
            mode = 'edit'

        message = _flatten_prompt(user_entry.get('content'))
        if not message:
            return
        display = user_entry.get('display')
        attachments_meta = user_entry.get('attachments')
        if mode == 'regenerate':
            # Keep the reply we are about to replace so it stays selectable.
            slot = _reply_slot(history, user_idx)
            if slot is not None:
                old_entry = history[slot]
                record = _reply_record(old_entry)
                versions = _reply_versions(user_entry)
                if versions:
                    index = _version_index(user_entry, len(versions))
                    versions[index] = record
                else:
                    versions = [record]
                    index = 0
                user_entry['replies'] = versions
                user_entry['reply_index'] = index
        # Drop the stale reply (and any later turns).
        del history[user_idx + 1:]

        rerun_state = _new_stream_state(session_id)

        def runner(callbacks, ask_handler, abort_event, emit_safe, flush):
            s._begin_turn(message)
            try:
                answer = s._process_with_history(
                    message, history, callbacks,
                    platform="web",
                    asker=ask_handler,
                    cancel_event=abort_event,
                    thinking_stream=session_manager.streaming_enabled(session_id),
                )
            except Exception:
                if s.pending_resume is not None:
                    s.pending_resume["message"] = message
                    s.pending_resume["display"] = display
                    s.pending_resume["attachments"] = attachments_meta
                    s.pending_resume["append_user"] = False
                raise
            if rerun_state["abandoned"]:
                # Detached by the stop button: never rewrite the reply the user
                # is looking at with whatever this orphan produced.
                return ""
            flush()
            web_record = _live_web_record(session_id, answer)

            def record():
                # A rerun that produced nothing (stopped by the user, or cut by
                # a newer prompt before the first token) must not replace the
                # reply the user is looking at with an empty one.
                if not (answer and answer.strip()) and (
                        getattr(s, "last_turn_stopped", False)
                        or getattr(s, "last_turn_interrupted", False)):
                    return
                assistant_entry: Dict[str, Any] = {"role": "assistant", "content": answer or ""}
                sent_files = _live_sent_files(session_id)
                if sent_files:
                    assistant_entry["attachments"] = sent_files
                if web_record:
                    assistant_entry["web"] = web_record
                s.conversation_history.append(assistant_entry)
                _remember_reply(user_entry, assistant_entry)

            _live_commit(session_id, record)
            session_manager.update_meta(
                session_id,
                message_count=len([m for m in s.conversation_history if m['role'] == 'user']),
            )
            try:
                s._finish_turn(message, answer)
            except Exception as exc:
                log.error(f"finish_turn hook error: {exc}")
            return answer

        _live_start(session_id, None, append_user=False)
        await sio.emit('turn:started', {
            'session_id': session_id,
            'origin_sid': sid,
            'mode': mode,
            'turn_index': pos,
            'text': display or message,
            'assistant_index': len([m for m in history[:user_idx]
                                    if isinstance(m, dict) and m.get('role') == 'assistant']),
        }, room=_session_room(session_id))
        outcome = await _stream_turn(sid, session_id, s, runner,
                                     state=rerun_state)
        if outcome.get("abandoned"):
            # The turn was detached: it left the session to whoever comes next.
            return
        # A prompt typed while the regenerated reply streamed is sent now.
        await _drain_owned(session_id, sid, previous=outcome)

    @sio.event
    async def regenerate(sid, data):
        """Re-run a user turn (the last one by default), replacing its reply."""
        data = data or {}
        session_id = data.get('session_id')
        if not session_id:
            return

        owner = _owner_of(sid)
        s = session_manager.get_session(session_id, owner)
        if not s:
            await _emit_turn_error(sid, session_id, "session_not_found",
                                   "Session not found")
            return

        await sio.enter_room(sid, _session_room(session_id))
        await _rerun_turn(sid, session_id, s, turn_index=data.get('turn_index'))

    @sio.event
    async def edit_message(sid, data):
        """Replace a user prompt and regenerate the conversation from there."""
        data = data or {}
        session_id = data.get('session_id')
        if not session_id:
            return
        text = data.get('text')
        if not isinstance(text, str) or not text.strip():
            return

        owner = _owner_of(sid)
        s = session_manager.get_session(session_id, owner)
        if not s:
            await _emit_turn_error(sid, session_id, "session_not_found",
                                   "Session not found")
            return

        await sio.enter_room(sid, _session_room(session_id))
        await _rerun_turn(sid, session_id, s,
                          turn_index=data.get('turn_index'), new_text=text)

    @sio.event
    async def select_version(sid, data):
        """Show a stored version of an assistant reply without regenerating."""
        data = data or {}
        session_id = data.get('session_id')
        if not session_id:
            return
        owner = _owner_of(sid)
        s = session_manager.get_session(session_id, owner)
        if not s:
            await _emit_turn_error(sid, session_id, "session_not_found",
                                   "Session not found")
            return
        if _is_running(session_id):
            await sio.emit('notice', {
                'message': i18n.t("version_switch_busy", "Wait for the running turn to finish.")
                if i18n else "Wait for the running turn to finish.",
                'session_id': session_id,
                'level': 'info',
            }, to=sid)
            return
        try:
            assistant_index = int(data.get('assistant_index'))
            version_index = int(data.get('version_index'))
        except (TypeError, ValueError):
            return
        result = _select_reply(s.conversation_history, assistant_index, version_index)
        if result is None:
            await _emit_turn_error(sid, session_id, "version_not_found",
                                   "That version is gone")
            return
        session_manager.update_meta(
            session_id,
            message_count=len([m for m in s.conversation_history if m['role'] == 'user']),
        )
        await sio.enter_room(sid, _session_room(session_id))
        await sio.emit('version:changed', {
            'session_id': session_id,
            **result,
        }, room=_session_room(session_id))

    @sio.event
    async def abort_message(sid, data):
        """The composer's stop button: soft first, hard when pressed again.

        First press: end the turn at its next safe boundary. The model stream is
        cut and no further round is started, but the tool that is currently
        executing is given ``STOP_GRACE_SECONDS`` to finish -- its result is
        then dropped instead of being sent back to the model, and the session
        gets a "terminated by user" notice instead of a reply.

        A tool that ignores that request is killed (the hard stop) and, if it
        still refuses to return, the turn is *detached*: the session unlocks at
        once (the composer becomes usable, the stop button disappears) and the
        orphaned worker's late output is discarded. That guarantee matters more
        than the softness -- a stuck tool must never leave the UI locked.

        Second press while the soft stop is still unwinding: skip the grace and
        hard-stop right away. Registered killers fire, so a blocked subprocess
        is terminated, the blocked ``ask_user`` is released, and everything
        this session queued is dropped.
        """
        data = data or {}
        session_id = data.get('session_id')
        if not session_id:
            return
        s = session_manager.get_session(session_id, _owner_of(sid))
        if s is None:
            return
        generating = getattr(s, 'is_generating', None)

        def busy() -> bool:
            return generating() if callable(generating) else _is_running(session_id)

        # ``last_turn_soft_stopped`` surviving while the turn is still in flight
        # is exactly "the first press has not taken effect yet".
        escalating = bool(getattr(s, 'last_turn_soft_stopped', False)) and busy()
        dropped = _queue_clear(session_id)
        if dropped:
            await _emit_queue(session_id)

        async def dropped_notice(text: str) -> str:
            if not dropped:
                return text
            extra = (
                i18n.t("queue_dropped", "已丢弃 {count} 条排队中的消息。",
                       count=dropped)
                if i18n else "Dropped %d queued message(s)." % dropped
            )
            return f"{text} {extra}"

        if escalating:
            # Second press: no grace, kill everything this session is doing.
            _stop_session_turns(session_id, s, drop_queue=False)
            text = _i18n_t("web_ui_7c1d0f4a2e", "⏹ 已强制终止当前会话的任务。")
            if i18n:
                text = i18n.t("stop_forced", "⏹ 已强制终止当前会话的任务。")
            await sio.emit('notice', {
                'message': await dropped_notice(text),
                'session_id': session_id, 'level': 'info',
            }, to=sid)
            if await _wait_stream_end(session_id, STOP_KILL_WAIT_SECONDS):
                return
            # Even the killers did not release it: unlock the UI regardless.
            await _detach_and_notify(sid, session_id)
            return

        count = _soft_stop_session_turns(session_id, s)
        if not count:
            # Nothing is running on the server. Still answer the press: a tab
            # that missed ``message:complete`` can believe a turn is in flight
            # (stop button visible, composer queueing). Telling it the round is
            # over is what makes the button go away instead of staying dead.
            # Skip it when a stream is registered but its turn token is not yet
            # (a turn that is just starting): that one must not be cancelled.
            with _streams_lock:
                streaming = session_id in _streams
            if not streaming:
                await sio.emit('turn:interrupted', {
                    'session_id': session_id, 'message': '', 'resumable': False,
                }, room=_session_room(session_id))
                await _broadcast_busy(session_id)
            if dropped:
                text = _i18n_t("web_ui_ca4da20595", "当前没有正在生成的内容。")
                if i18n:
                    text = i18n.t("stop_idle", "当前没有正在生成的内容。")
                await sio.emit('notice', {
                    'message': await dropped_notice(text),
                    'session_id': session_id, 'level': 'info',
                }, to=sid)
            return

        grace = max(float(STOP_GRACE_SECONDS), 0.0)
        text = _i18n_t(
            "web_ui_8d5c1a4f37",
            "⏹ 正在停止：等当前工具收尾（最多 {seconds} 秒），再按一次可立即强制终止。",
            seconds=f"{grace:g}")
        if i18n:
            text = i18n.t(
                "stop_soft_requested",
                "⏹ 正在停止：等当前工具收尾（最多 {seconds} 秒），再按一次可立即强制终止。",
                seconds=f"{grace:g}")
        await sio.emit('notice', {
            'message': await dropped_notice(text),
            'session_id': session_id, 'level': 'info',
        }, to=sid)

        if await _wait_stream_end(session_id, grace):
            # The turn unwound on its own: ``_stream_turn`` already sent
            # ``message:complete`` and the "terminated by user" notice.
            return

        # Still running after the grace: kill what registered a killer, then
        # give it one more short window before detaching the turn for good.
        _stop_session_turns(session_id, s, drop_queue=False)
        text = _i18n_t(
            "web_ui_31e7c0a95b",
            "⏹ 工具没有响应停止请求，已强制终止。")
        if i18n:
            text = i18n.t("stop_tool_killed",
                          "⏹ 工具没有响应停止请求，已强制终止。")
        await sio.emit('notice', {
            'message': text, 'session_id': session_id, 'level': 'info',
        }, to=sid)
        if await _wait_stream_end(session_id, STOP_KILL_WAIT_SECONDS):
            return
        await _detach_and_notify(sid, session_id)

    async def _detach_and_notify(sid, session_id: str) -> bool:
        """Detach an unkillable turn and tell the browser it was terminated.

        This is the last resort of the stop button: the worker keeps blocking on
        a tool that answers neither the soft stop nor its killer, so the session
        is unlocked as if the turn had ended and the browser is told with a
        ``turn:interrupted`` (a user-terminated error), not a reply.
        """
        pending_tools = _abandon_stream(session_id)
        if pending_tools is None:
            return False
        room = _session_room(session_id)
        tool_text = _i18n_t("web_ui_9b0d1e6a44", "⏹ 已被用户终止")
        if i18n:
            tool_text = i18n.t("tool_terminated_by_user", "⏹ 已被用户终止")
        for tool in pending_tools:
            # Close the tool cards that were still spinning, so the transcript
            # does not keep showing a "running" call nothing will ever finish.
            await sio.emit('tool:result', {
                'session_id': session_id,
                'id': tool.get('id') or '',
                'name': tool.get('name') or '',
                'output': tool_text,
            }, room=room)
        text = _i18n_t(
            "web_ui_fe3a52d0b9",
            "⏹ 本轮已被用户终止：有工具没有响应停止请求，后台结果已丢弃。")
        if i18n:
            text = i18n.t(
                "turn_abandoned",
                "⏹ 本轮已被用户终止：有工具没有响应停止请求，后台结果已丢弃。")
        await sio.emit('turn:interrupted', {
            'session_id': session_id,
            'message': text,
            'resumable': False,
        }, room=room)
        await _broadcast_busy(session_id)
        await _emit_sessions_updated(session_manager.owner_of(session_id))
        # Prompts that arrived while the stuck turn held the session are sent
        # now instead of waiting for a worker that may never return.
        if _queue_items(session_id):
            _spawn_drain(session_id, sid)
        return True

    @sio.event
    async def continue_message(sid, data):
        """Resume an interrupted turn from the steps it already completed."""
        data = data or {}
        session_id = data.get('session_id')
        if not session_id:
            return

        owner = _owner_of(sid)
        s = session_manager.get_session(session_id, owner)
        if not s:
            err_msg = "Session not found"
            if i18n:
                err_msg = i18n.t("session_not_found")
            await sio.emit('error', {'message': err_msg, 'session_id': session_id}, to=sid)
            return

        await sio.enter_room(sid, _session_room(session_id))

        state = dict(s.pending_resume or {})
        if not state.get('messages'):
            await sio.emit('error', {
                'message': i18n.t("nothing_to_continue") if i18n else "Nothing to continue",
                'session_id': session_id,
            }, to=sid)
            return

        message = state.get('message') or ''
        display = state.get('display')
        attachments_meta = state.get('attachments')
        hook_message = state.get('annotated') or message
        append_user = state.get('append_user', True)
        resume_state = _new_stream_state(session_id)

        def runner(callbacks, ask_handler, abort_event, emit_safe, flush):
            answer = s.resume_pending(
                callbacks=callbacks,
                cancel_event=abort_event,
                platform="web",
                asker=ask_handler,
                thinking_stream=session_manager.streaming_enabled(session_id),
            )
            if answer is None:
                raise RuntimeError("Nothing to continue")
            if resume_state["abandoned"]:
                return ""
            user_entry: Optional[Dict[str, Any]] = None
            if append_user:
                user_entry = {"role": "user", "content": message}
                if display:
                    user_entry["display"] = display
                if attachments_meta:
                    user_entry["attachments"] = attachments_meta
            flush()
            web_record = _live_web_record(session_id, answer)

            def record():
                if user_entry is not None:
                    s.conversation_history.append(user_entry)
                if answer or not (getattr(s, "last_turn_stopped", False)
                                  or getattr(s, "last_turn_interrupted", False)):
                    assistant_entry: Dict[str, Any] = {"role": "assistant", "content": answer or ""}
                    sent_files = _live_sent_files(session_id)
                    if sent_files:
                        assistant_entry["attachments"] = sent_files
                    if web_record:
                        assistant_entry["web"] = web_record
                    s.conversation_history.append(assistant_entry)

            _live_commit(session_id, record)
            session_manager.update_meta(
                session_id,
                message_count=len([m for m in s.conversation_history if m['role'] == 'user']),
            )
            try:
                s._finish_turn(message, answer, hook_message=hook_message)
            except Exception as exc:
                log.error(f"finish_turn hook error: {exc}")
            return answer

        _live_start(session_id,
                    (display or message) if append_user else None,
                    attachments_meta, append_user=append_user)
        await sio.emit('turn:started', {
            'session_id': session_id,
            'origin_sid': sid,
            'mode': 'continue',
        }, room=_session_room(session_id))
        outcome = await _stream_turn(sid, session_id, s, runner,
                                     state=resume_state)
        if outcome.get("abandoned"):
            return
        # Flush anything the user typed while the resumed turn was running.
        await _drain_owned(session_id, sid, previous=outcome)

    @sio.event
    async def create_session(sid, data=None):
        payload = data or {}
        owner = _owner_of(sid)
        name = payload.get('name')
        workspace_id = payload.get('workspace_id')
        digest = payload.get('workspace_digest')
        ses_id = session_manager.create_session(
            name, workspace_id=workspace_id, owner=owner,
            workspace_digest=None if digest is None else bool(digest))
        created = session_manager.get_session(ses_id, owner)
        meta = session_manager.get_meta(ses_id, owner) or {}
        await sio.enter_room(sid, _session_room(ses_id))
        await sio.emit('session:created', {
            'session_id': ses_id,
            'name': meta.get('name'),
            'workspace_id': session_manager.get_workspace_id(ses_id, owner),
            'mode': created.active_mode_id if created else 'build',
            # New WebUI conversations default to *not* inheriting the
            # workspace background (see session_manager.create_session).
            'workspace_digest': meta.get('workspace_digest', True),
            'stream': session_manager.streaming_enabled(ses_id),
            'sessions': _sessions_payload(owner),
            'workspaces': session_manager.workspace_summaries(owner),
            'todos': _todo_snapshot(created.workspace) if created else [],
        }, to=sid)

    @sio.event
    async def switch_session(sid, data):
        session_id = data.get('session_id')
        owner = _owner_of(sid)
        session = session_manager.get_session(session_id, owner)
        if session:
            # Join the room before taking the snapshot: any event emitted after
            # this point reaches the new socket, and the serialized emit lock
            # guarantees the snapshot and the stream cannot interleave.
            emit_lock = _live_emit_lock(session_id)
            async with emit_lock:
                await sio.enter_room(sid, _session_room(session_id))
                live, history = _live_switch_state(session_id, session.conversation_history)
                await sio.emit('session:switched', {
                    'session_id': session_id,
                    'workspace_id': session_manager.get_workspace_id(session_id, owner),
                    'mode': session.active_mode_id,
                    'workspace_digest': session.workspace_digest,
                    'stream': session_manager.streaming_enabled(session_id),
                    # Sent along so a client that only ever sees this event can
                    # still resolve the workspace chip.
                    'workspaces': session_manager.workspace_summaries(owner),
                    'sessions': _sessions_payload(owner),
                    'history': history,
                    'todos': _todo_snapshot(session.workspace),
                    # The in-progress turn (thinking/tool/answer so far), used
                    # by a client that missed the live events after a refresh.
                    'live': live,
                    # True when a turn is still running for this session, so a
                    # client that missed the live events can still show progress.
                    'processing': live is not None or _is_running(session_id),
                    # Prompts parked while the turn runs, so a refreshed tab
                    # still shows what is waiting to be sent.
                    'queue': _queue_items(session_id),
                    'queue_max': _queue_limit(),
                }, to=sid)

    @sio.event
    async def set_model(sid, data):
        """Select a model for one conversation (``follow_config`` by default).

        The choice is persisted with the session and never changes config.json
        or other conversations. The admin model switcher remains global.
        """
        account = _account_of(sid)
        if auth.enabled and not auth.is_admin(account):
            await sio.emit('error', {
                'message': _i18n_t("web_ui_02061581c4", "需要管理员权限 (admin only)"),
            }, to=sid)
            return
        data = data or {}
        session_id = data.get('session_id')
        model_id = data.get('model_id') or data.get('model') or data.get('id')
        if not session_id or not model_id:
            return
        owner = _owner_of(sid)
        preset = session_manager.set_session_model(session_id, str(model_id), owner)
        if preset is None:
            await sio.emit('error', {
                'message': i18n.t("model_not_found", "Unknown model: {name}. Available: {models}",
                                  name=model_id, models="")
                if i18n else f"Unknown model: {model_id}",
                'session_id': session_id,
            }, to=sid)
            return
        await sio.enter_room(sid, _session_room(session_id))
        session = session_manager.get_session(session_id, owner)
        await sio.emit('model:changed', {
            'session_id': session_id,
            'model_id': preset.id,
            'effective_model': session.effective_model() if session is not None else None,
        }, to=_session_room(session_id))
        sessions = _sessions_payload(owner)
        await sio.emit('sessions:updated', {'sessions': sessions}, to=sid)

    @sio.event
    async def set_mode(sid, data):
        """Switch the execution mode of one conversation.

        The selection is per-session, persisted with the session metadata and
        broadcast to every tab viewing that session so the composer selector
        stays in sync even when another tab made the change.
        """
        data = data or {}
        session_id = data.get('session_id')
        mode_id = data.get('mode') or data.get('mode_id')
        if not session_id or not mode_id:
            return
        owner = _owner_of(sid)
        s = session_manager.get_session(session_id, owner)
        if s is None:
            await sio.emit('error', {
                'message': i18n.t("session_not_found") if i18n else "Session not found",
                'session_id': session_id,
            }, to=sid)
            return
        await sio.enter_room(sid, _session_room(session_id))
        mode = session_manager.set_session_mode(session_id, str(mode_id), owner)
        if mode is None:
            available = ", ".join(
                m.get("id", "") for m in session_manager.modes_payload().get("modes", [])
            )
            await sio.emit('error', {
                'message': (
                    i18n.t("mode_not_found", "Unknown mode: {name}. Available: {modes}",
                           name=mode_id, modes=available)
                    if i18n else f"Unknown mode: {mode_id}. Available: {available}"
                ),
                'session_id': session_id,
            }, to=sid)
            return
        await sio.emit('mode:changed', {
            'session_id': session_id,
            'mode': mode,
            'mode_id': mode.get('id'),
            # Switching into a chat mode may have disabled streaming; carry the
            # effective value so every open tab updates its composer toggle.
            'stream': session_manager.streaming_enabled(session_id),
        }, room=_session_room(session_id))
        await _emit_sessions_updated(owner)

    @sio.event
    async def set_session_digest(sid, data):
        """Toggle the workspace-background block of one conversation.

        The flag is per session (not per workspace): two conversations in the
        same folder may disagree on whether they inherit the background, and a
        brand-new one starts with it off. Broadcast to the session room so every
        open tab of that conversation follows along.
        """
        data = data or {}
        session_id = data.get('session_id')
        if not session_id:
            return
        owner = _owner_of(sid)
        session = session_manager.get_session(session_id, owner)
        if session is None:
            await sio.emit('error', {
                'message': i18n.t("session_not_found") if i18n else "Session not found",
                'session_id': session_id,
            }, to=sid)
            return
        if 'enabled' in data:
            enabled = bool(data.get('enabled'))
        else:
            enabled = not session.workspace_digest
        if not session_manager.set_session_workspace_digest(session_id, enabled, owner):
            return
        await sio.emit('session:digest', {
            'session_id': session_id,
            'workspace_digest': enabled,
        }, room=_session_room(session_id))
        await _emit_sessions_updated(owner)

    @sio.event
    async def set_stream(sid, data):
        """Toggle token streaming for one conversation.

        The preference is per session and persisted: daily / companion modes
        start with it off, and the composer can turn it back on (the browser
        warns that segmentation / sticker post-processing may miss the partial
        text). Chat modes auto-disable it again when switched into.
        """
        data = data or {}
        session_id = data.get('session_id')
        if not session_id:
            return
        owner = _owner_of(sid)
        session = session_manager.get_session(session_id, owner)
        if session is None:
            await sio.emit('error', {
                'message': i18n.t("session_not_found") if i18n else "Session not found",
                'session_id': session_id,
            }, to=sid)
            return
        if 'enabled' in data:
            enabled = bool(data.get('enabled'))
        else:
            enabled = not session_manager.streaming_enabled(session_id)
        if not session_manager.set_session_stream(session_id, enabled, owner):
            return
        await sio.emit('stream:changed', {
            'session_id': session_id,
            'stream': enabled,
        }, room=_session_room(session_id))
        await _emit_sessions_updated(owner)

    @sio.event
    async def delete_session(sid, data):
        session_id = data.get('session_id')
        owner = _owner_of(sid)
        if session_manager.get_meta(session_id, owner) is None:
            return
        _queue_clear(session_id)
        session_manager.delete_session(session_id, owner)
        await _emit_sessions_updated(owner)
        await _emit_workspaces_updated(owner)

    @sio.event
    async def clear_history(sid, data):
        session_id = data.get('session_id')
        owner = _owner_of(sid)
        if session_manager.get_meta(session_id, owner) is None:
            return
        session_manager.clear_history(session_id, owner)
        _queue_clear(session_id)
        await sio.emit('queue:updated', {
            'session_id': session_id, 'items': [], 'max': _queue_limit(),
        }, room=_session_room(session_id))
        await sio.emit('history:cleared', {'session_id': session_id}, to=sid)

    @sio.event
    async def dequeue_message(sid, data):
        """Drop one pending prompt the user no longer wants sent."""
        data = data or {}
        session_id = data.get('session_id')
        item_id = str(data.get('id') or '')
        if not session_id or not item_id:
            return
        if session_manager.get_meta(session_id, _owner_of(sid)) is None:
            return
        if _queue_remove(session_id, item_id):
            await _emit_queue(session_id)

    if (STATIC_DIR / "style.css").exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    if AVATARS_DIR.exists():
        app.mount("/avatars", StaticFiles(directory=str(AVATARS_DIR)), name="avatars")

    socket_app = socketio.ASGIApp(sio, app)
    # Test / debugging hook: lets an in-process test drive socket handlers
    # without going through a real websocket transport.
    socket_app.sio = sio

    if not no_browser:
        def open_browser():
            import time
            time.sleep(1.5)
            webbrowser.open(f"http://localhost:{port}")
        threading.Thread(target=open_browser, daemon=True).start()

    server_title = "Chiyuki WebUI"
    if i18n:
        server_title = i18n.t("webui_title")
    print(f"\n{'='*60}")
    print(f"  {server_title}")
    print(f"  Server: http://{host}:{port}")
    _first_ws = session_manager.workspace_summaries(None)
    print(f"  Workspace: {_first_ws[0]['path'] if _first_ws else '-'}")
    print(f"{'='*60}\n")

    if os.environ.get("CHIYUKI_WEBUI_NO_SERVE"):
        # Test hook: build the ASGI app without blocking on uvicorn.
        return socket_app

    import uvicorn
    uvicorn.run(socket_app, host=host, port=port, log_level="warning")
