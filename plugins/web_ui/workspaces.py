"""Persistence for WebUI workspaces, per account.

A *workspace* is a named directory that sessions belong to — the same idea as
DSH's project list. Storage lives next to the session store::

    data/plugin_data/Web/workspaces.json               # legacy / single user
    data/plugin_data/Web/users/<uid>/workspaces.json   # one file per account

Records are kept small: id, absolute path, display name and timestamps. Which
sessions belong to a workspace is *not* stored here — it is derived from each
session's own metadata (``workspace_id``), so deleting a workspace can never
orphan a session.
"""

import json
import os
import threading
import time
import uuid
from pathlib import Path

from . import storage

_lock = threading.RLock()


def workspaces_path(owner=None) -> Path:
    return storage.user_root(owner) / "workspaces.json"


def load(owner=None) -> list:
    """Return the persisted workspace records (possibly empty)."""
    path = workspaces_path(owner)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            records = data.get("workspaces", [])
            if isinstance(records, list):
                return [r for r in records if isinstance(r, dict) and r.get("path")]
        except Exception:
            pass
    return []


def save(records: list, owner=None):
    with _lock:
        path = workspaces_path(owner)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"workspaces": records}, ensure_ascii=False,
                                  indent=2), encoding="utf-8")
        tmp.replace(path)


def new_id() -> str:
    return uuid.uuid4().hex[:8]


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def display_name(path: str) -> str:
    """Derive a short label for a directory path (its basename)."""
    cleaned = os.path.normpath(os.path.abspath(os.path.expanduser(path)))
    base = os.path.basename(cleaned)
    return base or cleaned


def normalize(path: str) -> str:
    return os.path.normpath(os.path.abspath(os.path.expanduser(path)))
