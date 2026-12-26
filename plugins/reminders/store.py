"""JSON-backed storage for the ``reminders`` plugin.

One file (``data/plugin_data/reminders/reminders.json``) holds every
reminder. Access is guarded by a re-entrant lock because the scheduler
thread, tool handlers and command handlers all touch it from different
threads. Writes go through a temp file + ``os.replace`` so a crash mid-save
never leaves a truncated list behind.
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = _PROJECT_ROOT / "data" / "plugin_data" / "reminders" / "reminders.json"

STATUS_ACTIVE = "active"
STATUS_FIRED = "fired"
STATUS_CANCELLED = "cancelled"
STATUS_FAILED = "failed"


def new_id() -> str:
    return uuid.uuid4().hex[:8]


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


class ReminderStore:
    """In-memory list mirrored to disk. All methods are thread-safe."""

    def __init__(self, path: Optional[Path] = None):
        self._path = Path(path) if path else DEFAULT_PATH
        self._lock = threading.RLock()
        self._items: Dict[str, Dict[str, Any]] = {}

    # ------------------------------------------------------------------ disk

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> int:
        """Read the file (tolerating a missing or corrupt one). Returns the count."""
        with self._lock:
            self._items = {}
            if not self._path.exists():
                return 0
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
            except Exception:
                # Keep the broken file for forensics; start from an empty list.
                try:
                    backup = self._path.with_suffix(f".corrupt-{int(time.time())}.json")
                    os.replace(self._path, backup)
                except OSError:
                    pass
                return 0
            items = data.get("items", data) if isinstance(data, dict) else data
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and item.get("id"):
                        self._items[str(item["id"])] = item
            elif isinstance(items, dict):
                for key, item in items.items():
                    if isinstance(item, dict) and item.get("id"):
                        self._items[str(item["id"])] = item
            return len(self._items)

    def save(self) -> None:
        """Persist now (atomic)."""
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"version": 1, "updated_at": time.time(),
                       "items": list(self._items.values())}
            fd, tmp = tempfile.mkstemp(prefix=".reminders-", suffix=".json",
                                       dir=str(self._path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False, indent=2)
                os.replace(tmp, self._path)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise

    # ------------------------------------------------------------------ query

    def all(self) -> List[Dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(list(self._items.values()))

    def active(self) -> List[Dict[str, Any]]:
        return [item for item in self.all() if item.get("status") == STATUS_ACTIVE]

    def get(self, reminder_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            item = self._items.get(str(reminder_id))
            return copy.deepcopy(item) if item else None

    def find(self, prefix: str) -> List[Dict[str, Any]]:
        """Items whose id starts with ``prefix`` (so ``/remind rm 3f`` works)."""
        prefix = str(prefix or "").strip().lower()
        with self._lock:
            if not prefix:
                return []
            return [copy.deepcopy(item) for key, item in self._items.items()
                    if key.lower().startswith(prefix)]

    def due(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """Active reminders whose ``next_run`` has passed, earliest first."""
        now = time.time() if now is None else now
        items = [item for item in self.active()
                 if _safe_int(item.get("next_run"), 0) <= now]
        items.sort(key=lambda item: _safe_int(item.get("next_run"), 0))
        return items

    def pending_for(self, session: str) -> List[Dict[str, Any]]:
        """Fired-but-not-yet-delivered reminders waiting for ``session``'s next turn."""
        session = str(session or "")
        items = [item for item in self.all()
                 if item.get("pending") and item.get("target", {}).get("session") == session]
        items.sort(key=lambda item: _safe_int(item.get("last_fired_at"), 0))
        return items

    # ----------------------------------------------------------------- mutate

    def add(self, record: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            record = copy.deepcopy(record)
            record.setdefault("id", new_id())
            self._items[str(record["id"])] = record
            return copy.deepcopy(record)

    def update(self, record: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            record = copy.deepcopy(record)
            self._items[str(record["id"])] = record
            return copy.deepcopy(record)

    def remove(self, reminder_id: str) -> bool:
        with self._lock:
            return self._items.pop(str(reminder_id), None) is not None

    def clear(self, keep: Iterable[str] = ()) -> int:
        keep = set(keep)
        with self._lock:
            doomed = [key for key in self._items if key not in keep]
            for key in doomed:
                del self._items[key]
            return len(doomed)

    def prune(self, keep_days: int = 7, now: Optional[float] = None) -> int:
        """Drop finished reminders older than ``keep_days``. Returns the count."""
        now = time.time() if now is None else now
        cutoff = now - max(0, keep_days) * 86400
        with self._lock:
            doomed = [key for key, item in self._items.items()
                      if item.get("status") in (STATUS_FIRED, STATUS_CANCELLED, STATUS_FAILED)
                      and not item.get("pending")
                      and _safe_int(item.get("finished_at"), 0) < cutoff]
            for key in doomed:
                del self._items[key]
            return len(doomed)
