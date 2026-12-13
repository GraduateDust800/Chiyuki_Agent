"""Persistence for the ``todo`` plugin.

Each workspace keeps its own list under
``data/plugin_data/todo/<workspace>_<hash>.json`` so different projects never
share tasks. Writes are atomic (temp file + replace).
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "todo"

_SAFE = re.compile(r"[^\w\-\u4e00-\u9fff]+")
VALID_STATUS = ("pending", "in_progress", "completed")
VALID_PRIORITY = ("high", "medium", "low")


def _path_for(workspace: str) -> Path:
    normalized = os.path.normpath(workspace or os.getcwd())
    digest = hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:12]
    label = _SAFE.sub("_", os.path.basename(normalized)).strip("_") or "workspace"
    return DATA_DIR / f"{label}_{digest}.json"


def load(workspace: str) -> List[Dict[str, Any]]:
    path = _path_for(workspace)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    todos = data.get("todos") if isinstance(data, dict) else data
    if not isinstance(todos, list):
        return []
    return [t for t in todos if isinstance(t, dict) and t.get("content")]


def save(workspace: str, todos: List[Dict[str, Any]]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = _path_for(workspace)
    payload = {
        "workspace": os.path.normpath(workspace or os.getcwd()),
        "updated_at": datetime.datetime.now().isoformat(),
        "todos": todos,
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
