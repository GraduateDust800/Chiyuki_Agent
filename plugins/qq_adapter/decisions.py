"""Rolling log of reply-necessity (planner) decisions.

The adapter records one entry per debounced batch so the QQ panel can show *why*
the bot replied or stayed silent. Entries are kept in memory and mirrored to
``data/plugin_data/qq_adapter/planner.json`` (last N) for restarts.
"""
from __future__ import annotations

import json
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Deque, Dict, List

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PATH = _PROJECT_ROOT / "data" / "plugin_data" / "qq_adapter" / "planner.json"
_MAX = 200

_lock = threading.Lock()
_recent: Deque[Dict[str, Any]] = deque(maxlen=_MAX)
_loaded = False


def _load_once() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        data = json.loads(_PATH.read_text(encoding="utf-8"))
        entries = data.get("entries")
        if isinstance(entries, list):
            for entry in entries[-_MAX:]:
                if isinstance(entry, dict):
                    _recent.append(entry)
    except Exception:
        pass


def _write_snapshot(snapshot: List[Dict[str, Any]]) -> None:
    """Mirror a snapshot of the deque to disk (best effort).

    Callers take the snapshot under ``_lock`` and write outside it, so a slow
    disk never blocks the panel's reads.
    """
    try:
        _PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"entries": snapshot}, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(_PATH)
    except Exception:
        pass


def record(entry: Dict[str, Any]) -> None:
    _load_once()
    entry.setdefault("time", datetime.now().isoformat(timespec="seconds"))
    with _lock:
        _recent.append(entry)
        snapshot = list(_recent)
    _write_snapshot(snapshot)


def recent(limit: int = 100) -> List[Dict[str, Any]]:
    _load_once()
    with _lock:
        entries = list(_recent)
    if limit and limit > 0:
        entries = entries[-limit:]
    return list(reversed(entries))


def for_key(key: str, limit: int = 100) -> List[Dict[str, Any]]:
    """Return one chat's decisions in chronological (oldest-first) order."""
    if not key:
        return []
    _load_once()
    with _lock:
        entries = [e for e in _recent if e.get("key") == key]
    if limit and limit > 0:
        entries = entries[-limit:]
    return entries


def clear_key(key: str) -> int:
    """Forget every decision recorded for one chat. Returns the removed count.

    The panel renders messages and planner decisions on the same timeline, so
    ``/clear`` has to drop both - otherwise the transcript looks "cleared"
    while the old decisions still keep the conversation populated.
    """
    if not key:
        return 0
    _load_once()
    with _lock:
        kept = [entry for entry in _recent if entry.get("key") != key]
        removed = len(_recent) - len(kept)
        if not removed:
            return 0
        _recent.clear()
        _recent.extend(kept)
        snapshot = list(_recent)
    _write_snapshot(snapshot)
    return removed


def clear() -> None:
    _load_once()
    with _lock:
        _recent.clear()
    _write_snapshot([])
