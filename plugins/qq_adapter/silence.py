"""Per-chat silent mode for the QQ adapter (``/mute``).

Silent mode means "the character is in this conversation but not speaking".
Every reply path is gated by :meth:`SilenceStore.is_silent`, so nothing is sent
- not even for an @ or a private message. Commands still work, otherwise there
would be no way back.

Messages that arrive while a chat is silent are buffered here. On resume the
adapter hands that buffer to the model (``silent.recall_enabled``), so the
character comes back knowing what was said instead of starting from a blank
spot. The buffer is persisted, so restarting the process does not silently
forget what happened during the silence.

Storage: ``data/plugin_data/qq_adapter/silent.json``::

    {"chats": {"group:1127922516": {"since": "2026-11-15T00:41:00",
                                    "messages": [{"name": …, "user_id": …,
                                                  "text": …, "system": false,
                                                  "timestamp": 1763…,
                                                  "message_id": "123"}]}}}
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.logger import get_logger

log = get_logger("qq_adapter")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = _PROJECT_ROOT / "data" / "plugin_data" / "qq_adapter" / "silent.json"


class SilenceStore:
    """Silent flags plus the messages missed while silent, keyed by chat key."""

    def __init__(self, path: Optional[Path] = None, max_messages: int = 100):
        self._path = Path(path) if path else DEFAULT_PATH
        self._lock = threading.RLock()
        self.max_messages = max(1, int(max_messages or 100))
        self._chats: Dict[str, Dict[str, Any]] = {}
        self.load()

    # ------------------------------------------------------------ persistence

    @property
    def path(self) -> Path:
        """Where the silent state is stored (handy for logs/diagnostics)."""
        return self._path

    def load(self) -> None:
        with self._lock:
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                self._chats = {}
                return
            except Exception as exc:
                log.warning(_i18n_t("qq_adapter_c63484e330", "读取静默状态失败 %s: %s"), self._path, exc)
                self._chats = {}
                return
            chats = data.get("chats") if isinstance(data, dict) else None
            self._chats = chats if isinstance(chats, dict) else {}
            # Only silent chats are written out, and the flag itself is not
            # part of the payload: anything restored from disk *is* silent.
            for state in self._chats.values():
                if isinstance(state, dict):
                    state["silent"] = True

    def _save(self) -> None:
        """Persist (best effort). Called with the lock held."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            payload = {"chats": {
                key: {
                    "since": state.get("since"),
                    "messages": list(state.get("messages") or []),
                }
                for key, state in self._chats.items()
                if isinstance(state, dict) and state.get("silent")
            }}
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(self._path)
        except Exception as exc:  # pragma: no cover - best effort
            log.error(_i18n_t("qq_adapter_0594d87d89", "保存静默状态失败 %s: %s"), self._path, exc)

    # ---------------------------------------------------------------- queries

    def is_silent(self, key: str) -> bool:
        with self._lock:
            state = self._chats.get(key)
            return bool(state and state.get("silent"))

    def state(self, key: str) -> Dict[str, Any]:
        """Snapshot of one chat's silent state (empty dict when not silent)."""
        with self._lock:
            state = self._chats.get(key)
            if not state or not state.get("silent"):
                return {}
            return {
                "silent": True,
                "since": state.get("since"),
                "count": len(state.get("messages") or []),
            }

    def messages(self, key: str) -> List[Dict[str, Any]]:
        with self._lock:
            state = self._chats.get(key) or {}
            return [dict(item) for item in (state.get("messages") or [])]

    def active_chats(self) -> List[str]:
        with self._lock:
            return [key for key, state in self._chats.items()
                    if isinstance(state, dict) and state.get("silent")]

    # ------------------------------------------------------------ transitions

    def enter(self, key: str) -> Dict[str, Any]:
        """Start silent mode for ``key``; a previous buffer is discarded."""
        with self._lock:
            state = {
                "silent": True,
                "since": datetime.now().isoformat(timespec="seconds"),
                "messages": [],
            }
            self._chats[key] = state
            self._save()
            return {"silent": True, "since": state["since"], "count": 0}

    def exit(self, key: str) -> Dict[str, Any]:
        """Leave silent mode and return what was buffered."""
        with self._lock:
            state = self._chats.pop(key, None) or {}
            if state.get("silent"):
                self._save()
            return {
                "since": state.get("since"),
                "messages": [dict(item) for item in (state.get("messages") or [])],
            }

    def record(self, key: str, entry: Dict[str, Any]) -> bool:
        """Append one missed message; ignored unless ``key`` is silent."""
        with self._lock:
            state = self._chats.get(key)
            if not state or not state.get("silent"):
                return False
            messages = state.setdefault("messages", [])
            messages.append(dict(entry))
            if len(messages) > self.max_messages:
                del messages[: len(messages) - self.max_messages]
            self._save()
            return True

    def clear(self, key: str) -> None:
        """Forget a chat's silent state entirely (used when it is deleted)."""
        with self._lock:
            if self._chats.pop(key, None) is not None:
                self._save()
