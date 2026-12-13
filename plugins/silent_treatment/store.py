"""Persistent "cold shoulder" rules.

A rule silences (or cools down) one QQ user in one chat. Rules are keyed by
``(chat_key, user_id)`` and ``chat_key == "*"`` means "in every chat"; an exact
chat rule always wins over the global one, so a group-scoped exception is
possible. Each mutation rewrites the whole (small) JSON file atomically, which
keeps a crash from shredding the rule set.

The store is deliberately QQ-agnostic: it only deals in strings and timestamps,
so the plugin logic stays testable without the adapter.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

GLOBAL_CHAT = "*"
MODE_SILENT = "silent"
MODE_COLD = "cold"
MODES = (MODE_SILENT, MODE_COLD)

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = _PROJECT_ROOT / "data" / "plugin_data" / "silent_treatment" / "targets.json"


def _now(now: Optional[float] = None) -> float:
    return float(now) if now is not None else time.time()


@dataclass
class Rule:
    """One ignored / cold-shouldered target."""

    user_id: str
    chat_key: str = GLOBAL_CHAT
    mode: str = MODE_SILENT
    reason: str = ""
    created_by: str = "ai"
    created_at: float = 0.0
    # 0 means "never expires".
    expires_at: float = 0.0
    ignored_count: int = 0
    last_text: str = ""
    last_seen_at: float = 0.0
    # The most recent ignored messages, oldest first (bounded by the store).
    recent: List[str] = field(default_factory=list)

    def expired(self, now: Optional[float] = None) -> bool:
        return bool(self.expires_at) and self.expires_at <= _now(now)

    def remaining_seconds(self, now: Optional[float] = None) -> float:
        if not self.expires_at:
            return float("inf")
        return max(0.0, self.expires_at - _now(now))

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, object]) -> "Rule":
        names = {f.name for f in fields(cls)}
        clean = {k: v for k, v in (data or {}).items() if k in names}
        rule = cls(**clean)  # type: ignore[arg-type]
        rule.user_id = str(rule.user_id or "").strip()
        rule.chat_key = str(rule.chat_key or GLOBAL_CHAT) or GLOBAL_CHAT
        if rule.mode not in MODES:
            rule.mode = MODE_SILENT
        if not isinstance(rule.recent, list):
            rule.recent = []
        rule.recent = [str(item) for item in rule.recent if str(item).strip()]
        try:
            rule.ignored_count = max(0, int(rule.ignored_count or 0))
        except (TypeError, ValueError):
            rule.ignored_count = 0
        return rule


class RuleStore:
    """Thread-safe owner of the rule file (the QQ adapter runs on a loop thread,
    tools/commands on executor threads)."""

    def __init__(self, path: Optional[Path] = None, max_recent: int = 3):
        self._path = Path(path) if path else DEFAULT_PATH
        self._lock = threading.RLock()
        self._rules: Dict[Tuple[str, str], Rule] = {}
        self._loaded = False
        self.max_recent = max(1, int(max_recent or 1))

    # ------------------------------------------------------------------ loading

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> None:
        with self._lock:
            self._rules = {}
            self._loaded = True
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return
            except Exception:
                return
            entries = data.get("rules") if isinstance(data, dict) else None
            if not isinstance(entries, list):
                return
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                rule = Rule.from_dict(entry)
                if rule.user_id:
                    self._rules[(rule.chat_key, rule.user_id)] = rule

    def reload(self) -> None:
        self.load()

    def _ensure(self) -> None:
        if not self._loaded:
            self.load()

    # ------------------------------------------------------------------- reads

    def all(self, now: Optional[float] = None) -> List[Rule]:
        with self._lock:
            self._ensure()
            changed = self._prune(self._now(now))
            if changed:
                self._save()
            return sorted(
                self._rules.values(),
                key=lambda r: (r.chat_key, r.user_id),
            )

    def rules_for_chat(self, chat_key: str, now: Optional[float] = None) -> List[Rule]:
        """Rules that apply to ``chat_key`` (its own plus the global ones)."""
        with self._lock:
            self._ensure()
            if self._prune(self._now(now)):
                self._save()
            result = [
                rule for rule in self._rules.values()
                if rule.chat_key in (chat_key, GLOBAL_CHAT)
            ]
        return sorted(result, key=lambda r: r.user_id)

    def get(self, chat_key: str, user_id: str) -> Optional[Rule]:
        with self._lock:
            self._ensure()
            return self._rules.get((chat_key or GLOBAL_CHAT, str(user_id)))

    def match(self, chat_key: str, user_id: str,
              now: Optional[float] = None) -> Optional[Rule]:
        """The rule that applies to this sender, exact chat before global."""
        uid = str(user_id or "").strip()
        if not uid:
            return None
        moment = self._now(now)
        with self._lock:
            self._ensure()
            if self._prune(moment):
                self._save()
            exact = self._rules.get((chat_key or GLOBAL_CHAT, uid))
            if exact is not None:
                return exact
            return self._rules.get((GLOBAL_CHAT, uid))

    # ------------------------------------------------------------------ writes

    def upsert(self, user_id: str, chat_key: str = GLOBAL_CHAT, *,
               mode: str = MODE_SILENT, reason: str = "", created_by: str = "ai",
               expires_at: float = 0.0, now: Optional[float] = None) -> Rule:
        uid = str(user_id or "").strip()
        if not uid:
            raise ValueError("user_id is required")
        key = (str(chat_key or GLOBAL_CHAT) or GLOBAL_CHAT, uid)
        moment = self._now(now)
        with self._lock:
            self._ensure()
            rule = self._rules.get(key)
            if rule is None:
                rule = Rule(user_id=uid, chat_key=key[0], created_at=moment)
                self._rules[key] = rule
            rule.mode = mode if mode in MODES else MODE_SILENT
            rule.reason = str(reason or "")
            rule.created_by = str(created_by or "ai")
            rule.expires_at = float(expires_at or 0.0)
            # A fresh rule starts its ignored counter from zero.
            rule.ignored_count = 0
            rule.recent = []
            rule.last_text = ""
            rule.last_seen_at = 0.0
            self._save()
            return rule

    def remove(self, chat_key: str, user_id: str) -> bool:
        key = (str(chat_key or GLOBAL_CHAT) or GLOBAL_CHAT, str(user_id or "").strip())
        with self._lock:
            self._ensure()
            if key not in self._rules:
                return False
            self._rules.pop(key, None)
            self._save()
            return True

    def release(self, rule: Rule) -> bool:
        """Drop ``rule`` (expiry of a "give in" moment)."""
        with self._lock:
            self._ensure()
            if self._rules.get((rule.chat_key, rule.user_id)) is not rule:
                return False
            self._rules.pop((rule.chat_key, rule.user_id), None)
            self._save()
            return True

    def clear(self, chat_key: Optional[str] = None) -> int:
        """Delete every rule (or only the ones for one chat). Returns count."""
        with self._lock:
            self._ensure()
            if chat_key is None:
                removed = len(self._rules)
                self._rules.clear()
            else:
                keys = [k for k in self._rules if k[0] == chat_key]
                for key in keys:
                    self._rules.pop(key, None)
                removed = len(keys)
            if removed:
                self._save()
            return removed

    def note_ignored(self, rule: Rule, texts: Iterable[str],
                     now: Optional[float] = None) -> Rule:
        """Record that messages from ``rule``'s target went unanswered."""
        cleaned = [str(t or "").strip() for t in texts]
        cleaned = [t for t in cleaned if t]
        moment = self._now(now)
        with self._lock:
            self._ensure()
            current = self._rules.get((rule.chat_key, rule.user_id))
            if current is None:
                return rule
            if cleaned:
                current.ignored_count += len(cleaned)
                current.last_text = cleaned[-1]
                merged = list(current.recent) + cleaned
                current.recent = merged[-self.max_recent:]
            else:
                current.ignored_count += 1
            current.last_seen_at = moment
            self._save()
            return current

    # --------------------------------------------------------------- internals

    @staticmethod
    def _now(now: Optional[float]) -> float:
        return _now(now)

    def _prune(self, now: float) -> bool:
        dead = [key for key, rule in self._rules.items() if rule.expired(now)]
        for key in dead:
            self._rules.pop(key, None)
        return bool(dead)

    def _save(self) -> None:
        payload = {
            "version": 1,
            "rules": [rule.to_dict() for rule in self._rules.values()],
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(self._path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(self._path)
        except Exception:
            # Persistence is best effort: a read-only data dir must not break
            # reply handling, the in-memory rules still work for this process.
            pass
