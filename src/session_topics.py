"""Per-chat conversation topics ("sessions") for CLI and QQ.

A chat is identified by the UMO of its ``ChatSession`` (``cli:local:default``,
``qq:group:123456``, ``qq:private:98765``). Each chat can hold several named
conversation topics; exactly one is live -- it *is* the session's
``conversation_history`` -- while the others are stored snapshots.

The commands in ``plugins/admin.py`` (``/session list|switch|new|delete``) call
this module. Snapshots are refreshed right before every operation, so whatever
the live history holds at that moment is never lost on a switch.

Storage (one file per chat, written atomically)::

    data/session_topics/<umo-safe>.json
    {
      "umo": "qq:group:123456",
      "current": "<topic id>",
      "topics": [
        {"id": "a1b2c3d4", "name": "会话 1",
         "created_at": "2026-11-13T23:40:00",
         "updated_at": "2026-11-13T23:55:12",
         "message_count": 12,
         "history": [ ... model-facing messages ... ]}
      ]
    }
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import copy
import json
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DATA_DIR = _PROJECT_ROOT / "data" / "session_topics"

_lock = threading.RLock()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _new_id() -> str:
    return uuid.uuid4().hex[:8]


def _safe_name(umo: str) -> str:
    """Turn a UMO into a filesystem-safe stem (``qq:group:1`` -> ``qq_group_1``)."""
    kept = [
        ch if (ch.isalnum() or ch in "_-") else "_"
        for ch in str(umo or "")
    ]
    return "".join(kept) or "unknown"


def count_messages(history: Any) -> int:
    """How many user turns a history holds (the number users think in)."""
    return sum(
        1 for item in (history or [])
        if isinstance(item, dict) and item.get("role") == "user"
    )


class ChatTopicStore:
    """Read/write the topic snapshots belonging to one chat (UMO)."""

    def __init__(self, umo: str):
        self.umo = str(umo or "")
        self.path = _DATA_DIR / f"{_safe_name(self.umo)}.json"

    # ------------------------------------------------------------------- io

    def _load(self) -> Dict[str, Any]:
        try:
            if self.path.exists():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    topics = data.get("topics")
                    data["topics"] = [
                        item for item in (topics if isinstance(topics, list) else [])
                        if isinstance(item, dict) and item.get("id")
                    ]
                    if not isinstance(data.get("current"), str):
                        data["current"] = None
                    return data
        except Exception:
            # Never let a half-written/corrupt file silently erase the chat's
            # other topics on the next save: keep the bytes aside for recovery.
            try:
                backup = self.path.with_name(
                    f"{self.path.stem}.corrupt-{int(time.time())}.json")
                self.path.replace(backup)
            except Exception:
                pass
        return {"umo": self.umo, "current": None, "topics": []}

    def _save(self, data: Dict[str, Any]) -> None:
        _DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        tmp.replace(self.path)

    # -------------------------------------------------------------- helpers

    @staticmethod
    def _new_topic(name: str) -> Dict[str, Any]:
        now = _now()
        return {
            "id": _new_id(),
            "name": str(name or "").strip() or _i18n_t("session_topics_836ffe0e10", "会话"),
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
            "history": [],
        }

    @staticmethod
    def _topic_by_id(data: Dict[str, Any], tid: Optional[str]) -> Optional[Dict[str, Any]]:
        return next(
            (item for item in data.get("topics") or [] if item.get("id") == tid),
            None,
        )

    @staticmethod
    def _default_name(template: str, number: int, used: set) -> str:
        """Build a not-yet-used default name from a ``"会话 {n}"`` template."""
        base = str(template or "Session {n}")
        for offset in range(0, 1000):
            try:
                name = base.format(n=number + offset)
            except (KeyError, IndexError, ValueError):
                name = f"Session {number + offset}"
            if name not in used:
                return name
        return f"Session {number}"

    def _ensure_current(self, data: Dict[str, Any], history: Any,
                        name_template: str) -> Dict[str, Any]:
        """Guarantee a current topic, snapshotting ``history`` into it.

        This is what makes the store lossless: the first command of a chat
        adopts whatever history the live session already has, and every later
        command refreshes the current topic before switching away from it.
        """
        topic = self._topic_by_id(data, data.get("current"))
        if topic is None:
            used = {str(item.get("name")) for item in data.get("topics") or []}
            name = self._default_name(name_template, len(data.get("topics") or []) + 1,
                                      used)
            topic = self._new_topic(name)
            data["topics"].append(topic)
            data["current"] = topic["id"]
        topic["history"] = copy.deepcopy(history or [])
        topic["message_count"] = count_messages(history)
        topic["updated_at"] = _now()
        return topic

    def _resolve(self, data: Dict[str, Any], query: str) -> Optional[Dict[str, Any]]:
        """Find a topic by id, name, display number (1-based) or substring."""
        text = str(query or "").strip()
        if not text:
            return None
        topics = data.get("topics") or []
        by_id = self._topic_by_id(data, text)
        if by_id is not None:
            return by_id
        low = text.casefold()
        for topic in topics:
            if str(topic.get("name") or "").casefold() == low:
                return topic
        if text.isdigit():
            index = int(text) - 1
            if 0 <= index < len(topics):
                return topics[index]
        matches = [t for t in topics
                   if low in str(t.get("name") or "").casefold()]
        return matches[0] if len(matches) == 1 else None

    # ------------------------------------------------------------------- API

    def list(self, history: Any, name_template: str = _i18n_t("session_topics_03b5c1a287", "会话 {n}")) -> Dict[str, Any]:
        """Current topic + every topic (with the live history snapshotted)."""
        with _lock:
            data = self._load()
            self._ensure_current(data, history, name_template)
            self._save(data)
            return data

    def create(self, name: Optional[str], history: Any,
               name_template: str = _i18n_t("session_topics_03b5c1a287", "会话 {n}")) -> Dict[str, Any]:
        """Snapshot the live history, then start and select a new empty topic."""
        with _lock:
            data = self._load()
            self._ensure_current(data, history, name_template)
            used = {str(item.get("name")) for item in data.get("topics") or []}
            clean = str(name or "").strip()
            if not clean:
                clean = self._default_name(name_template,
                                           len(data.get("topics") or []) + 1, used)
            elif clean in used:
                # Two topics must not share a name: both the CLI and the QQ
                # ``/session switch <name>`` lookup would become ambiguous.
                base, suffix = clean, 2
                while f"{base} {suffix}" in used:
                    suffix += 1
                clean = f"{base} {suffix}"
            topic = self._new_topic(clean)
            data["topics"].append(topic)
            data["current"] = topic["id"]
            self._save(data)
            return copy.deepcopy(topic)

    def switch(self, query: str, history: Any,
               name_template: str = _i18n_t("session_topics_03b5c1a287", "会话 {n}")) -> Tuple[Optional[Dict[str, Any]],
                                                        List[dict], bool]:
        """Select ``query``; returns ``(topic, history_to_load, changed)``.

        ``topic`` is ``None`` when the query matches nothing. ``history_to_load``
        is the target topic's stored history, to be installed in the live
        session by the caller.
        """
        with _lock:
            data = self._load()
            self._ensure_current(data, history, name_template)
            topic = self._resolve(data, query)
            if topic is None:
                self._save(data)
                return None, [], False
            changed = topic.get("id") != data.get("current")
            data["current"] = topic["id"]
            self._save(data)
            return (copy.deepcopy(topic),
                    copy.deepcopy(topic.get("history") or []),
                    changed)

    def delete(self, query: str, history: Any,
               name_template: str = _i18n_t("session_topics_03b5c1a287", "会话 {n}")) -> Dict[str, Any]:
        """Remove one topic.

        Returns ``{"ok": bool, "deleted": topic, "was_current": bool,
        "next": topic|None, "history": [...]}``. Deleting the current topic
        discards its live history and selects a neighbour (a fresh empty topic
        is created when it was the last one).
        """
        with _lock:
            data = self._load()
            self._ensure_current(data, history, name_template)
            topic = self._resolve(data, query)
            if topic is None:
                self._save(data)
                return {"ok": False}

            was_current = topic.get("id") == data.get("current")
            data["topics"] = [t for t in data.get("topics") or []
                              if t.get("id") != topic.get("id")]
            result: Dict[str, Any] = {
                "ok": True,
                "deleted": copy.deepcopy(topic),
                "was_current": was_current,
                "next": None,
                "history": [],
            }
            if was_current:
                nxt = (data["topics"][0] if data["topics"]
                       else self._new_topic(
                           self._default_name(name_template,
                                              len(data["topics"]) + 1, set())))
                if not data["topics"]:
                    data["topics"].append(nxt)
                data["current"] = nxt["id"]
                result["next"] = copy.deepcopy(nxt)
                result["history"] = copy.deepcopy(nxt.get("history") or [])
            self._save(data)
            return result
