"""Persistent settings and recent activity for companion mode."""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("waifu_mode")

import copy
import json
import os
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

DEFAULTS = {
    "enabled": True,
    "sleep_enabled": True,
    "sleep_start": "23:30",
    "sleep_end": "07:30",
    "proactive_enabled": True,
    "proactive_min_minutes": 45,
    "proactive_max_minutes": 120,
    "proactive_reply_timeout_minutes": 30,
    # Gating: stop sending proactive messages after N unanswered ones.
    # Mirrors astrbot_plugin_proactive_chat's max_unanswered_times.
    "max_unanswered_times": 3,
    # Auto-trigger: fire proactively if the user has been silent for this
    # many minutes, regardless of the normal periodic interval.
    # 0 disables the feature (default, keeps backward compatibility).
    "auto_trigger_after_minutes": 0,
    "enable_auto_trigger": False,
    "targets": {},
    # Bumped when the built-in templates change shape; used only to migrate a
    # settings file that still holds the untouched old defaults.
    "templates_version": 2,
    "templates": [
        _i18n_t("waifu_mode_9a1c4d7e20", "现在是{{day_period}}，接着刚才最后一轮聊到的内容自然地说一句，不要重新打招呼，也不要另起话题。"),
        _i18n_t("waifu_mode_9a1c4d7e21", "对方刚说「{{last_user_message}}」，顺着这件事接着说，可以补充你的想法或问一个更具体的问题。"),
        _i18n_t("waifu_mode_9a1c4d7e22", "接着上一轮的对话，说说你此刻想到的小事或感受，别只发一句问候。"),
        _i18n_t("waifu_mode_9a1c4d7e23", "刚才的话题如果还没聊完就接着聊；如果刚好告一段落，可以自然地问对方接下来打算做什么。"),
        _i18n_t("waifu_mode_9a1c4d7e24", "对方上次说话是{{minutes_since_last_user}}分钟前，接着那时候的话题往下说，语气亲昵但简短。"),
        _i18n_t("waifu_mode_9a1c4d7e25", "像聊天中途想起什么一样，接着刚才的内容补一句，不要重新开场，也不要总结。"),
    ],
}

#: Templates shipped before ``templates_version`` existed. A settings file whose
#: template list still equals this verbatim was never edited by the user, so it
#: is safe to move it to the continuation-style defaults above.
LEGACY_TEMPLATES = {
    1: [
        _i18n_t("waifu_mode_f0035b7471", "现在是{{day_period}}，自然地想念对方，问一句此刻在做什么，语气亲昵但简短。"),
        _i18n_t("waifu_mode_db6943f7fb", "提起刚想到对方，自然地询问今天过得怎么样，只表达一个关心点。"),
        _i18n_t("waifu_mode_66f3471323", "猜测对方可能刚忙完，温柔地邀请对方陪你聊一会儿。"),
        _i18n_t("waifu_mode_11296c2e81", "表示想听听对方今天遇到的开心事，不要连续追问。"),
        _i18n_t("waifu_mode_0d9bc102be", "注意到对方可能需要休息，简短地提醒喝点水，不要像说教。"),
        _i18n_t("waifu_mode_eff8da5761", "像刚回到对方身边一样，自然地问对方今天想聊什么。"),
    ],
}

VALID_KEYS = set(DEFAULTS)


#: Cache for the per-process throwaway directory used under pytest.
_TEST_DIR: "tuple[int, Path] | None" = None


def default_data_dir() -> Path:
    """Directory holding ``settings.json`` and ``schedule.json``.

    ``CHIYUKI_WAIFU_DATA_DIR`` overrides it. Under pytest the path is a
    throwaway directory: a test that builds a ``WaifuModePlugin()`` used to
    write into the live files, so fake keys (``private:123``) and a fake
    ``next_trigger_at`` ended up in the real schedule and moved the running
    server's next proactive message.
    """
    override = str(os.environ.get("CHIYUKI_WAIFU_DATA_DIR") or "").strip()
    if override:
        return Path(override)
    if str(os.environ.get("CHIYUKI_TESTING", "")).strip() or \
            str(os.environ.get("PYTEST_CURRENT_TEST", "")).strip():
        global _TEST_DIR
        if _TEST_DIR is None or _TEST_DIR[0] != os.getpid():
            _TEST_DIR = (os.getpid(), Path(tempfile.mkdtemp(prefix="chiyuki-waifu-test-")))
        return _TEST_DIR[1]
    return Path("data/plugin_data/waifu_mode")


def _minutes(value: Any) -> int:
    try:
        hour, minute = str(value).split(":", 1)
        h, m = int(hour), int(minute)
        if 0 <= h < 24 and 0 <= m < 60:
            return h * 60 + m
    except (ValueError, TypeError):
        pass
    raise ValueError(_i18n_t("waifu_mode_2bcbd2f64c", "时间格式必须是 HH:MM"))


class CompanionStore:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else default_data_dir() / "settings.json"
        self._lock = threading.RLock()
        self.data = copy.deepcopy(DEFAULTS)
        self.events: List[Dict[str, Any]] = []
        self.load()

    def load(self) -> None:
        with self._lock:
            raw: Dict[str, Any] = {}
            if self.path.exists():
                try:
                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        raw = loaded
                except Exception:
                    raw = {}
            if raw:
                self.data.update({k: v for k, v in raw.items() if k in VALID_KEYS})
            migrated = self._migrate_templates(raw)
            self._validate()
            if migrated:
                self._persist()

    def _migrate_templates(self, raw: Dict[str, Any] | None = None) -> bool:
        """Move an untouched legacy template list to the current defaults.

        Only a list that still matches the old shipped defaults exactly is
        replaced: anything the user edited is theirs and stays untouched.
        """
        raw = raw or {}
        if not raw:
            return False
        try:
            version = int(raw.get("templates_version") or 1)
        except (TypeError, ValueError):
            version = 1
        if version >= DEFAULTS["templates_version"]:
            return False
        changed = False
        legacy = LEGACY_TEMPLATES.get(version)
        if legacy is not None:
            current = [str(item).strip() for item in raw.get("templates") or []]
            if current == [item.strip() for item in legacy]:
                self.data["templates"] = list(DEFAULTS["templates"])
                changed = True
        self.data["templates_version"] = DEFAULTS["templates_version"]
        return changed

    def _persist(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
        tmp.replace(self.path)

    def _validate(self, strict: bool = False) -> None:
        if not isinstance(self.data.get("targets"), dict):
            self.data["targets"] = {}
        if not isinstance(self.data.get("templates"), list):
            self.data["templates"] = list(DEFAULTS["templates"])
        self.data["targets"] = {str(k): bool(v) for k, v in self.data["targets"].items()}
        self.data["templates"] = [str(t).strip() for t in self.data["templates"] if str(t).strip()]
        for key, low, high, fallback_low, fallback_high in (
            ("proactive_min_minutes", 5, 1440, 45, 120),
            ("proactive_max_minutes", 5, 1440, 45, 120),
            ("proactive_reply_timeout_minutes", 5, 10080, 30, 30),
            ("max_unanswered_times", 1, 100, 3, 3),
            ("auto_trigger_after_minutes", 0, 1440, 0, 0),
        ):
            try:
                number = int(self.data[key])
            except (TypeError, ValueError):
                number = fallback_low
            self.data[key] = min(high, max(low, number))
        if self.data["proactive_max_minutes"] < self.data["proactive_min_minutes"]:
            self.data["proactive_max_minutes"] = self.data["proactive_min_minutes"]
        if not isinstance(self.data.get("enable_auto_trigger"), bool):
            self.data["enable_auto_trigger"] = bool(
                DEFAULTS["enable_auto_trigger"] if self.data.get("auto_trigger_after_minutes", 0) == 0 else True
            )
        try:
            _minutes(self.data["sleep_start"])
            _minutes(self.data["sleep_end"])
        except ValueError:
            if strict:
                raise
            self.data["sleep_start"] = DEFAULTS["sleep_start"]
            self.data["sleep_end"] = DEFAULTS["sleep_end"]

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self.data)

    def update(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        unknown = set(patch) - VALID_KEYS
        if unknown:
            raise ValueError(_i18n_t("waifu_mode_0a26ea15a9", "未知设置: {0}", (', '.join(sorted(unknown)))))
        with self._lock:
            candidate = {**self.data, **patch}
            old = self.data
            self.data = candidate
            try:
                self._validate(strict=True)
            except Exception:
                self.data = old
                raise
            self._persist()
            return self.snapshot()

    def record(self, action: str, key: str = "", detail: str = "") -> None:
        with self._lock:
            self.events.insert(0, {
                "time": datetime.now().isoformat(timespec="seconds"),
                "action": action, "key": key, "detail": detail,
            })
            del self.events[30:]

    @staticmethod
    def is_sleeping(settings: Dict[str, Any], now: datetime | None = None) -> bool:
        if not settings.get("sleep_enabled", True):
            return False
        now = now or datetime.now()
        current = now.hour * 60 + now.minute
        start = _minutes(settings["sleep_start"])
        end = _minutes(settings["sleep_end"])
        if start == end:
            return False
        return start < end and start <= current < end or start > end and (current >= start or current < end)

    @staticmethod
    def sleep_remaining(settings: Dict[str, Any], now: datetime | None = None) -> int:
        """Minutes until wake-up, or zero while awake."""
        if not CompanionStore.is_sleeping(settings, now):
            return 0
        now = now or datetime.now()
        current = now.hour * 60 + now.minute
        return (_minutes(settings["sleep_end"]) - current) % 1440


# ------------------------------------------------------------------
# Proactive schedule persistence (inspired by astrbot_plugin_proactive_chat)
# ------------------------------------------------------------------

class ScheduleStore:
    """Persistent runtime state for the proactive-message scheduler.

    Unlike ``CompanionStore`` (user settings), this file holds volatile
    scheduling data that must survive restarts:

    * ``next_trigger_at`` — the global next-fire timestamp.
    * ``unanswered_count`` — per-key counter of consecutive proactive messages
      that the user has not replied to.
    * ``last_message_time`` — per-key epoch of the last real user message.

    These fields map directly to concepts in ``astrbot_plugin_proactive_chat``
    (session_data.next_trigger_time / unanswered_count / last_message_time).
    """

    def __init__(
        self,
        path: str | Path | None = None,
    ) -> None:
        self.path = Path(path) if path else default_data_dir() / "schedule.json"
        self._lock = threading.RLock()
        self.data: Dict[str, Any] = {
            "next_trigger_at": 0.0,
            "unanswered_count": {},
            "last_message_time": {},
        }
        self.load()

    def load(self) -> None:
        with self._lock:
            if self.path.exists():
                try:
                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        self.data["next_trigger_at"] = float(
                            loaded.get("next_trigger_at", 0.0)
                        )
                        self.data["unanswered_count"] = {
                            str(k): int(v)
                            for k, v in (loaded.get("unanswered_count") or {}).items()
                            if isinstance(v, (int, float))
                        }
                        self.data["last_message_time"] = {
                            str(k): float(v)
                            for k, v in (loaded.get("last_message_time") or {}).items()
                            if isinstance(v, (int, float))
                        }
                except Exception:
                    pass

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            payload = {
                "next_trigger_at": self.data.get("next_trigger_at", 0.0),
                "unanswered_count": dict(self.data.get("unanswered_count") or {}),
                "last_message_time": dict(self.data.get("last_message_time") or {}),
            }
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            tmp.replace(self.path)

    @property
    def next_trigger_at(self) -> float:
        with self._lock:
            return float(self.data.get("next_trigger_at", 0.0))

    @next_trigger_at.setter
    def next_trigger_at(self, value: float) -> None:
        with self._lock:
            self.data["next_trigger_at"] = float(value)

    def get_unanswered(self, key: str) -> int:
        with self._lock:
            return int(
                (self.data.get("unanswered_count") or {}).get(str(key), 0)
            )

    def set_unanswered(self, key: str, value: int) -> None:
        with self._lock:
            self.data.setdefault("unanswered_count", {})[str(key)] = int(value)

    def reset_unanswered(self, key: str) -> bool:
        with self._lock:
            counts = self.data.get("unanswered_count") or {}
            if str(key) in counts:
                counts[str(key)] = 0
                return True
            return False

    def get_last_message_time(self, key: str) -> float:
        with self._lock:
            return float(
                (self.data.get("last_message_time") or {}).get(str(key), 0.0)
            )

    def set_last_message_time(self, key: str, value: float) -> None:
        with self._lock:
            self.data.setdefault("last_message_time", {})[str(key)] = float(value)

    def minutes_since_last_message(self, key: str) -> float:
        """Minutes since the last recorded user message (``inf`` if none)."""
        last = self.get_last_message_time(key)
        if last <= 0:
            return float("inf")
        return max(0.0, (time.time() - last) / 60.0)
