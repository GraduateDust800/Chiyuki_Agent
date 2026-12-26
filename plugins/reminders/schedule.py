"""Time specification parsing for the ``reminders`` plugin.

Turns what a human (or the model, on a human's behalf) types into a
:class:`WhenSpec` and computes the next fire time. Everything is **local
time**; the process already runs in the operator's timezone.

Supported input (Chinese first, a little English on the side)::

    20:30 / 8点 / 下午3点 / 晚上8点半          -> today, or tomorrow if passed
    明天 8:00 / 后天晚上7点 / 大后天 09:30      -> explicit day offset
    2026-12-27 09:00 / 12-27 09:00 / 2026/12/27 9:00
    周一 8:00 / 下周三 18:00 / 星期五 17:30     -> next occurrence
    in 30m / 30分钟后 / 1小时20分钟后 / 3天后   -> relative, fires once
    每天 8:00 / 每日 07:30 / daily 08:00        -> repeat daily
    每周一三五 8:00 / 每周天 20:00              -> repeat weekly
    每月1号 9:00                               -> repeat monthly (day 1..28)
    每30分钟 / 每隔2小时 / every 45 minutes     -> repeat by interval

A bare day (``明天``) without a clock time defaults to 09:00.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from src.i18n import I18n

# ---------------------------------------------------------------------------
# Specs
# ---------------------------------------------------------------------------

KINDS = ("once", "daily", "weekly", "monthly", "interval")
WEEKDAYS = ("一", "二", "三", "四", "五", "六", "日")  # i18n: keep - grammar tokens
_WEEKDAY_INDEX = {name: index + 1 for index, name in enumerate(WEEKDAYS)}
_WEEKDAY_INDEX.update({"天": 7, "mon": 1, "tue": 2, "wed": 3, "thu": 4,  # i18n: keep
                       "fri": 5, "sat": 6, "sun": 7})
DEFAULT_CLOCK = (9, 0)


@dataclass
class WhenSpec:
    """Normalised schedule. ``at`` is a local ISO string, ``time`` is ``HH:MM``."""

    kind: str
    at: Optional[str] = None          # once
    time: Optional[str] = None        # daily / weekly / monthly
    weekdays: List[int] = field(default_factory=list)   # weekly, 1=Mon .. 7=Sun
    day: Optional[int] = None         # monthly, 1..28
    minutes: Optional[int] = None     # interval

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_dict(data: Any) -> Optional["WhenSpec"]:
        if not isinstance(data, dict):
            return None
        kind = str(data.get("kind") or "")
        if kind not in KINDS:
            return None
        try:
            return WhenSpec(
                kind=kind,
                at=str(data["at"]) if data.get("at") else None,
                time=str(data["time"]) if data.get("time") else None,
                weekdays=sorted({int(d) for d in (data.get("weekdays") or []) if 1 <= int(d) <= 7}),
                day=int(data["day"]) if data.get("day") else None,
                minutes=int(data["minutes"]) if data.get("minutes") else None,
            )
        except (TypeError, ValueError):
            return None


# ---------------------------------------------------------------------------
# Normalisation helpers
# ---------------------------------------------------------------------------

_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９：．，", "0123456789:.,")
_PERIODS = ("凌晨", "半夜", "午夜", "早上", "早晨", "上午", "中午", "午后", "下午", "晚上")  # i18n: keep
_PERIOD_RE = "(?P<period>" + "|".join(_PERIODS) + ")?"
_WEEKDAY_RE = "(?:[一二三四五六日天]|mon|tue|wed|thu|fri|sat|sun)"  # i18n: keep

_UNIT_MINUTES = {"分钟": 1, "分": 1, "m": 1, "min": 1, "mins": 1, "minute": 1, "minutes": 1,  # i18n: keep
                 "小时": 60, "时": 60, "h": 60, "hr": 60, "hrs": 60, "hour": 60, "hours": 60,
                 "天": 1440, "日": 1440, "d": 1440, "day": 1440, "days": 1440}
_UNIT_RE = r"(分钟|分|min(?:ute)?s?|m|小时|时|h|hrs?|hours?|天|日|d|days?)"  # i18n: keep

# Relative-time units additionally accept seconds (``30秒后`` / ``45s``).
# Seconds map to a fraction of a minute so the ``timedelta(seconds=...)`` math stays exact.
_UNIT_SECONDS = {"秒": 1, "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1}  # i18n: keep
_RELATIVE_UNIT_RE = r"(秒|s|secs?|seconds?|分钟|分|min(?:ute)?s?|m|小时|时|h|hrs?|hours?|天|日|d|days?)"  # i18n: keep

# ``每30分钟`` / ``每隔2小时`` / ``every 45 minutes`` -> interval.
_INTERVAL_RE = re.compile(r"^(?:每隔?|every)\s*(\d{1,4})\s*" + _UNIT_RE + r"\s*(?:后|以后|之后)?$")
# ``in 30m`` / ``30分钟后`` / ``1小时20分钟后`` / ``3天以后`` / ``30秒后`` / bare ``30m`` -> relative, fires once.
_RELATIVE_RE = re.compile(r"^(?:in\s*)?(?:(?:\d{1,4})\s*" + _RELATIVE_UNIT_RE + r"\s*)+(?:后|以后|之后|later)?$")
_RELATIVE_PART = re.compile(r"(\d{1,4})\s*" + _RELATIVE_UNIT_RE)

_DAILY_RE = re.compile(r"^(?:每(?:天|日)|daily|every\s*day)\s*")
_WEEKLY_RE = re.compile(r"^每周([一二三四五六日天]+)\s*")
_MONTHLY_RE = re.compile(r"^每月\s*(\d{1,2})\s*[号日]?\s*")

_DATE_RE = re.compile(
    r"^(?P<word>今天|明天|后天|大后天|today|tomorrow|day\s*after\s*tomorrow)"
    r"|^(?P<y>\d{4})[-/.年](?P<m>\d{1,2})[-/.月](?P<d>\d{1,2})日?"
    r"|^(?P<m2>\d{1,2})[-/.月](?P<d2>\d{1,2})日?"
    r"|^(?P<next>下)?(?:本|这)?(?:周)?(?P<wd>" + _WEEKDAY_RE + r")(?![a-z])")
_TIME_RE = re.compile(
    r"^" + _PERIOD_RE + r"\s*(?P<h>\d{1,2})"
    r"(?:[:时点](?![半整])(?P<min>\d{1,2})?分?|(?P<half>点半|半)|(?P<oclock>点整?|点钟?))?"
    r"(?:\s*(?P<min2>\d{1,2})\s*分)?")
_DAY_WORDS = {"今天": 0, "today": 0, "明天": 1, "tomorrow": 1,  # i18n: keep - grammar tokens
              "后天": 2, "day after tomorrow": 2, "大后天": 3}


def _normalize(text: Any) -> str:
    value = str(text or "").translate(_FULLWIDTH_DIGITS).strip().lower()
    value = value.replace("钟", "").replace("个", "")
    value = value.replace("礼拜", "周").replace("星期", "周")
    value = value.replace("明早", "明天早上").replace("明晚", "明天晚上")
    value = value.replace("今晚", "今天晚上").replace("今早", "今天早上")
    value = value.replace("傍晚", "下午")
    return re.sub(r"\s+", " ", value)


def _clock_from(period: str, hour: int, minute: int) -> Tuple[int, int]:
    """Apply 早上/下午/晚上/中午 semantics to a 12-hour style number."""
    if period == "中午":
        return (12 if hour < 12 else hour) % 24, minute
    if period in ("下午", "晚上", "午后"):
        if hour < 12:
            hour += 12
        elif hour == 12:
            hour = 0  # 晚上12点 = midnight
        return hour % 24, minute
    return hour % 24, minute


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def parse_when(text: Any, now: Optional[datetime] = None) -> Tuple[Optional[WhenSpec], Optional[str]]:
    """Parse ``text`` into a :class:`WhenSpec`.

    Returns ``(spec, None)`` on success or ``(None, reason)`` when the text is
    not understood. ``now`` is injectable for tests.
    """
    now = now or datetime.now()
    value = _normalize(text)
    if not value:
        return None, "empty"

    # --- interval -----------------------------------------------------------
    match = _INTERVAL_RE.match(value)
    if match:
        amount = int(match.group(1))
        unit = _UNIT_MINUTES.get(match.group(2))
        if unit and amount > 0:
            return WhenSpec(kind="interval", minutes=amount * unit), None

    # --- repeating keywords -------------------------------------------------
    kind, weekdays, month_day, rest = None, [], None, value
    match = _WEEKLY_RE.match(rest)
    if match:
        kind, rest = "weekly", rest[match.end():]
        weekdays = [_WEEKDAY_INDEX[ch] for ch in match.group(1)]
    else:
        match = _MONTHLY_RE.match(rest)
        if match:
            month_day = int(match.group(1))
            if not 1 <= month_day <= 28:
                return None, "bad_day"
            kind, rest = "monthly", rest[match.end():]
        else:
            match = _DAILY_RE.match(rest)
            if match:
                kind, rest = "daily", rest[match.end():]

    rest = rest.strip()

    # --- relative ("in 30m", "1小时20分钟后", "30秒后") -------------------
    if kind is None and _RELATIVE_RE.match(rest):
        total_seconds = 0
        for part in _RELATIVE_PART.finditer(rest):
            amount = int(part.group(1))
            unit_text = part.group(2)
            if unit_text in _UNIT_SECONDS:
                total_seconds += amount
            else:
                unit_minutes = _UNIT_MINUTES.get(unit_text)
                if unit_minutes:
                    total_seconds += amount * unit_minutes * 60
        if total_seconds > 0:
            at = now + timedelta(seconds=total_seconds)
            return WhenSpec(kind="once", at=at.replace(microsecond=0).isoformat()), None

    # --- [date] [clock] -----------------------------------------------------
    date_part = None
    match = _DATE_RE.match(rest)
    if match:
        if match.group("word"):
            date_part = (now + timedelta(days=_DAY_WORDS[match.group("word")])).date()
        elif match.group("y"):
            try:
                date_part = datetime(int(match.group("y")), int(match.group("m")),
                                     int(match.group("d"))).date()
            except ValueError:
                return None, "bad_date"
        elif match.group("m2"):
            try:
                date_part = datetime(now.year, int(match.group("m2")), int(match.group("d2"))).date()
            except ValueError:
                return None, "bad_date"
            if date_part < now.date():
                date_part = date_part.replace(year=now.year + 1)
        elif match.group("wd"):
            wanted = _WEEKDAY_INDEX[match.group("wd")]
            if match.group("next"):
                # ``下周X`` = the X of the *next* Mon-Sun week.
                next_monday = now + timedelta(days=7 - (now.isoweekday() - 1))
                days_ahead = (next_monday.date() - now.date()).days + (wanted - 1)
            else:
                days_ahead = (wanted - now.isoweekday()) % 7
                if days_ahead == 0:
                    days_ahead = 7
            date_part = (now + timedelta(days=days_ahead)).date()
        rest = rest[match.end():].strip()

    hour, minute = DEFAULT_CLOCK
    if rest:
        match = _TIME_RE.match(rest)
        # The clock must consume the whole remainder: ``8:00 吃药`` is not a time.
        if not match or rest[match.end():].strip():
            return None, "bad_time"
        hour = int(match.group("h"))
        minute = int(match.group("min") or match.group("min2") or 0)
        if match.group("half"):
            minute = 30
        if hour > 24 or minute > 59:
            return None, "bad_time"
        hour, minute = _clock_from(match.group("period") or "", hour, minute)

    clock = f"{hour:02d}:{minute:02d}"
    if kind == "daily":
        return WhenSpec(kind="daily", time=clock), None
    if kind == "weekly":
        return WhenSpec(kind="weekly", time=clock, weekdays=sorted(set(weekdays))), None
    if kind == "monthly":
        return WhenSpec(kind="monthly", time=clock, day=month_day), None

    day = date_part or now.date()
    at = datetime(day.year, day.month, day.day, hour, minute)
    if date_part is None and at <= now:
        at += timedelta(days=1)   # "8:00" at 09:00 means tomorrow
    if at <= now:
        return None, "past"
    return WhenSpec(kind="once", at=at.isoformat()), None


# ---------------------------------------------------------------------------
# Next fire time
# ---------------------------------------------------------------------------

def _parse_clock(value: Any) -> Tuple[int, int]:
    try:
        hour, minute = str(value or "09:00").split(":", 1)
        return int(hour) % 24, int(minute) % 60
    except (TypeError, ValueError):
        return DEFAULT_CLOCK


def next_run(spec: WhenSpec, now: Optional[datetime] = None) -> Optional[datetime]:
    """When ``spec`` should fire next **strictly after** ``now`` (local time)."""
    now = now or datetime.now()
    if spec.kind == "once":
        if not spec.at:
            return None
        try:
            at = datetime.fromisoformat(spec.at)
        except (TypeError, ValueError):
            return None
        return at if at > now else None
    if spec.kind == "interval":
        minutes = max(1, int(spec.minutes or 60))
        return now + timedelta(minutes=minutes)

    hour, minute = _parse_clock(spec.time)
    if spec.kind == "daily":
        candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate
    if spec.kind == "weekly":
        days = sorted(int(d) % 7 or 7 for d in (spec.weekdays or []))
        if not days:
            return None
        for offset in range(0, 8):
            day = now + timedelta(days=offset)
            if day.isoweekday() in days:
                candidate = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if candidate > now:
                    return candidate
        return None
    if spec.kind == "monthly":
        wanted = min(28, max(1, int(spec.day or 1)))
        for months_ahead in range(0, 13):
            month_index = now.month - 1 + months_ahead
            year = now.year + month_index // 12
            month = month_index % 12 + 1
            candidate = datetime(year, month, wanted, hour, minute)
            if candidate > now:
                return candidate
    return None


@lru_cache(maxsize=8)
def _describe_i18n(locale: str) -> I18n:
    return I18n(locale or "zh", "reminders")


def describe(spec: WhenSpec, locale: str = "zh") -> str:
    """Short human readable schedule, used by ``/remind list``."""
    translator = _describe_i18n(locale)
    if spec.kind == "once":
        return str(spec.at or "").replace("T", " ")
    if spec.kind == "interval":
        minutes = int(spec.minutes or 60)
        if minutes % 60 == 0:
            return translator.t("reminders_desc_interval_hours", "每 {0} 小时", minutes // 60)
        return translator.t("reminders_desc_interval_minutes", "每 {0} 分钟", minutes)
    if spec.kind == "daily":
        return translator.t("reminders_desc_daily", "每天 {0}", spec.time)
    if spec.kind == "weekly":
        names = WEEKDAYS if translator.language != "en" else ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
        days = "".join(names[d - 1] for d in (spec.weekdays or []) if 1 <= d <= 7)
        return translator.t("reminders_desc_weekly", "每周{0} {1}", days, spec.time)
    if spec.kind == "monthly":
        return translator.t("reminders_desc_monthly", "每月{0}号 {1}", spec.day, spec.time)
    return spec.kind
