"""Persistence for WebUI sessions, per account.

Layout (``owner`` is an account uid, ``None`` means the legacy / single-user
store that predates accounts):

    data/plugin_data/Web/sessions/<sid>.json          # owner=None
    data/plugin_data/Web/index.json
    data/plugin_data/Web/users/<uid>/sessions/<sid>.json
    data/plugin_data/Web/users/<uid>/index.json
    data/plugin_data/Web/users/<uid>/workspace/       # default cwd

Every path component that comes from the outside (``owner``, ``session_id``) is
validated with a strict whitelist so a crafted id can never escape its
directory.
"""

import json
import re
import shutil
import threading
from pathlib import Path
from typing import List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data" / "plugin_data" / "Web"
SESSIONS_DIR = DATA_DIR / "sessions"
INDEX_PATH = DATA_DIR / "index.json"
USERS_DIR = DATA_DIR / "users"

_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_lock = threading.Lock()


def _safe(value: Optional[str], what: str) -> Optional[str]:
    if value is None:
        return None
    text = str(value)
    if not _SAFE_ID.match(text):
        raise ValueError(f"invalid {what}: {value!r}")
    return text


def user_root(owner: Optional[str]) -> Path:
    name = _safe(owner, "owner")
    return DATA_DIR if name is None else USERS_DIR / name


def sessions_dir(owner: Optional[str] = None) -> Path:
    return user_root(owner) / "sessions"


def index_path(owner: Optional[str] = None) -> Path:
    return user_root(owner) / "index.json"


def workspace_root(owner: Optional[str] = None) -> Optional[Path]:
    """Default working directory for an account (``None`` for the legacy user)."""
    name = _safe(owner, "owner")
    if name is None:
        return None
    return user_root(name) / "workspace"


def ensure_user_dirs(owner: Optional[str]) -> Path:
    """Create an account's directories and return its default workspace."""
    root = user_root(owner)
    sessions_dir(owner).mkdir(parents=True, exist_ok=True)
    target = workspace_root(owner)
    if target is not None:
        target.mkdir(parents=True, exist_ok=True)
        return target
    return root


def _ensure_dirs(owner: Optional[str] = None):
    sessions_dir(owner).mkdir(parents=True, exist_ok=True)


def _atomic_write(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_index(owner: Optional[str] = None) -> list:
    path = index_path(owner)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            sessions = data.get("sessions", [])
            if isinstance(sessions, list):
                return [s for s in sessions if isinstance(s, dict) and s.get("id")]
        except Exception:
            return []
    return []


def save_index(sessions: list, owner: Optional[str] = None):
    _atomic_write(index_path(owner), {"sessions": sessions})


def load_session_data(session_id: str, owner: Optional[str] = None) -> dict:
    sid = _safe(session_id, "session id")
    path = sessions_dir(owner) / f"{sid}.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_session(session_id: str, data: dict, owner: Optional[str] = None):
    sid = _safe(session_id, "session id")
    _ensure_dirs(owner)
    _atomic_write(sessions_dir(owner) / f"{sid}.json", data)


def delete_session(session_id: str, owner: Optional[str] = None):
    sid = _safe(session_id, "session id")
    path = sessions_dir(owner) / f"{sid}.json"
    if path.exists():
        path.unlink()
    remove_from_index(session_id, owner)


def remove_from_index(session_id: str, owner: Optional[str] = None):
    with _lock:
        index = load_index(owner)
        index = [s for s in index if s.get("id") != session_id]
        save_index(index, owner)


# Kept for backwards compatibility with older imports.
_remove_from_index = remove_from_index


# --------------------------------------------------------------------- accounts

def list_owners() -> List[str]:
    """uids that already have a data directory on disk."""
    if not USERS_DIR.is_dir():
        return []
    return sorted(p.name for p in USERS_DIR.iterdir()
                  if p.is_dir() and _SAFE_ID.match(p.name))


def has_legacy_data() -> bool:
    """True when pre-account sessions are still sitting in the legacy paths."""
    if INDEX_PATH.exists():
        return True
    try:
        return SESSIONS_DIR.is_dir() and any(SESSIONS_DIR.glob("*.json"))
    except OSError:
        return False


def delete_user_data(owner: Optional[str]) -> None:
    """Remove every session/index/workspace file belonging to one account."""
    name = _safe(owner, "owner")
    if name is None:
        return
    root = user_root(name)
    if root.is_dir():
        shutil.rmtree(root, ignore_errors=True)


def claim_legacy(owner: str) -> bool:
    """Move the legacy store into ``owner``'s directory.

    Returns ``True`` when data was actually moved. The legacy workspace list is
    rewritten as well (paths stay the same, only the file moves), so nothing a
    user had before accounts existed disappears.
    """
    name = _safe(owner, "owner")
    with _lock:
        if not has_legacy_data():
            return False
        ensure_user_dirs(name)
        marker = user_root(name) / ".legacy_claimed"
        if marker.exists():
            return False
        for src, dst in (
            (INDEX_PATH, index_path(name)),
            (DATA_DIR / "workspaces.json", user_root(name) / "workspaces.json"),
        ):
            try:
                if src.exists() and not dst.exists():
                    shutil.move(str(src), str(dst))
            except Exception:
                pass
        if SESSIONS_DIR.is_dir():
            target = sessions_dir(name)
            for item in list(SESSIONS_DIR.glob("*.json")):
                try:
                    shutil.move(str(item), str(target / item.name))
                except Exception:
                    pass
            try:
                if not any(SESSIONS_DIR.iterdir()):
                    SESSIONS_DIR.rmdir()
            except OSError:
                pass
        try:
            marker.write_text("1", encoding="utf-8")
        except OSError:
            pass
        return True
