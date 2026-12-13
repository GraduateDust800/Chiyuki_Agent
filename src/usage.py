"""运行统计：模型请求、Token、消息与工具调用。

管理面板的“仪表盘”需要请求次数 / 趋势图这类数据，而聊天主流程又对
延迟敏感，所以统计全部先在内存里累加，由后台线程定期原子写回
``data/usage_stats.json``（进程退出时再刷一次），请求路径上不做磁盘 IO。

数据结构（版本 1）::

    {
      "version": 1,
      "created": 1760000000,
      "totals": {...},                       # 全部历史累计
      "days": {
        "2026-10-24": {
          "counters": {...},
          "models":   {"<model>": {...}},
          "roles":    {"main": {...}},
          "platforms":{"web": {...}},
          "tools":    {"<tool>": {...}},
          "hours":    {"0": {同上 + hours 以外}},
        }
      }
    }

天和小时用同一套结构，这样“最近 24 小时”能按小时精确聚合，
“最近 30 天”则退化成按天聚合，读代码时不用记两套格式。
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import atexit
import json
import os
import threading
import time
from datetime import datetime, time as dtime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from .logger import get_logger

log = get_logger("usage")

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_PATH = _PROJECT_ROOT / "data" / "usage_stats.json"
_MAX_DAYS = 120              # 只保留最近约四个月，避免文件无限增长
_FLUSH_INTERVAL = 5.0        # 后台落盘间隔（秒）
_VERSION = 1

# 进程启动时刻：用于仪表盘的“运行时长”。模块在进程启动早期被导入。
_PROCESS_STARTED = time.time()

_COUNTER_FIELDS = (
    "requests",           # 模型 HTTP 请求数（含重试的每一次）
    "errors",             # 其中失败的次数
    "prompt_tokens",
    "completion_tokens",
    # 前缀缓存的命中 / 未命中 Token（仅统计服务端明确上报的请求）。
    # 两者都为 0 表示“该服务端不回缓存信息”，不要当成 0% 命中率。
    "cache_hit_tokens",
    "cache_miss_tokens",
    "user_messages",
    "assistant_messages",
    "tool_calls",
    "tool_errors",
)


def _empty_counters() -> Dict[str, int]:
    return {key: 0 for key in _COUNTER_FIELDS}


def _new_bucket() -> Dict[str, Any]:
    return {
        "counters": _empty_counters(),
        "models": {},
        "roles": {},
        "platforms": {},
        "tools": {},
    }


def _new_day() -> Dict[str, Any]:
    bucket = _new_bucket()
    bucket["hours"] = {}
    return bucket


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def extract_cache_tokens(usage: Any, prompt_tokens: Any = 0) -> tuple:
    """把各家的缓存字段归一化成 ``(hit, miss)``。

    兼容三种上报方式：

    * DeepSeek 官方 —— ``prompt_cache_hit_tokens`` / ``prompt_cache_miss_tokens``
    * OpenAI 及多数网关 —— ``prompt_tokens_details.cached_tokens``
    * 其它（含老接口）—— 不报，返回 ``(0, 0)``

    ``usage`` 既可以是流式响应里的 ``dict``，也可以是 SDK 返回的对象。
    ``(0, 0)`` 表示“不知道”，调用方不应据此计算命中率。
    """
    if usage is None:
        return 0, 0
    if isinstance(usage, dict):
        def get(key: str):
            return usage.get(key)
    else:
        def get(key: str):
            return getattr(usage, key, None)

    hit = max(0, _as_int(get("prompt_cache_hit_tokens")))
    miss = max(0, _as_int(get("prompt_cache_miss_tokens")))
    reported = bool(hit or miss)

    details = get("prompt_tokens_details")
    if details is not None:
        if isinstance(details, dict):
            has_cached = "cached_tokens" in details
            cached = _as_int(details.get("cached_tokens"))
        else:
            raw_cached = getattr(details, "cached_tokens", None)
            has_cached = raw_cached is not None
            cached = _as_int(raw_cached)
        if has_cached:
            # OpenAI 会显式回 cached_tokens: 0，这是“确实全部未命中”，
            # 必须算进分母，否则永远看不到 0% 的真相。
            reported = True
            if not hit:
                hit = max(0, cached)

    if not reported:
        return 0, 0
    if not miss:
        prompt = max(0, _as_int(prompt_tokens)) or max(0, _as_int(get("prompt_tokens")))
        miss = max(0, prompt - hit)
    return hit, miss


def _cache_rate(hit: int, miss: int) -> Optional[float]:
    total = hit + miss
    if total <= 0:
        return None
    return round(hit / total, 4)


_MODEL_FIELDS = (
    "requests",
    "errors",
    "prompt_tokens",
    "completion_tokens",
    "cache_hit_tokens",
    "cache_miss_tokens",
)


def _new_model_record() -> Dict[str, int]:
    return {key: 0 for key in _MODEL_FIELDS}


def _merge_model(dst: Dict[str, Dict[str, int]], src: Any) -> None:
    if not isinstance(src, dict):
        return
    for name, rec in src.items():
        if not isinstance(rec, dict):
            continue
        target = dst.setdefault(name, _new_model_record())
        for key in _MODEL_FIELDS:
            target[key] += _as_int(rec.get(key))


def _merge_role(dst: Dict[str, Dict[str, int]], src: Any) -> None:
    if not isinstance(src, dict):
        return
    for name, rec in src.items():
        if not isinstance(rec, dict):
            continue
        target = dst.setdefault(name, {"requests": 0, "errors": 0})
        for key in target:
            target[key] += _as_int(rec.get(key))


def _merge_platform(dst: Dict[str, Dict[str, int]], src: Any) -> None:
    if not isinstance(src, dict):
        return
    for name, rec in src.items():
        if not isinstance(rec, dict):
            continue
        target = dst.setdefault(name, {"user_messages": 0, "assistant_messages": 0})
        for key in target:
            target[key] += _as_int(rec.get(key))


def _merge_tool(dst: Dict[str, Dict[str, int]], src: Any) -> None:
    if not isinstance(src, dict):
        return
    for name, rec in src.items():
        if not isinstance(rec, dict):
            continue
        target = dst.setdefault(name, {"calls": 0, "errors": 0})
        for key in target:
            target[key] += _as_int(rec.get(key))


def _merge_bucket(dst: Dict[str, Any], src: Any) -> None:
    """把 ``src`` 桶的计数累加进 ``dst``（两者结构相同）。"""
    if not isinstance(src, dict):
        return
    counters = src.get("counters")
    if isinstance(counters, dict):
        for key in _COUNTER_FIELDS:
            dst["counters"][key] += _as_int(counters.get(key))
    _merge_model(dst["models"], src.get("models"))
    _merge_role(dst["roles"], src.get("roles"))
    _merge_platform(dst["platforms"], src.get("platforms"))
    _merge_tool(dst["tools"], src.get("tools"))


def _public_models(models: Dict[str, Dict[str, int]]) -> List[Dict[str, Any]]:
    rows = []
    for name, rec in models.items():
        hit = rec.get("cache_hit_tokens", 0)
        miss = rec.get("cache_miss_tokens", 0)
        rows.append({
            "name": name,
            "requests": rec["requests"],
            "errors": rec["errors"],
            "prompt_tokens": rec["prompt_tokens"],
            "completion_tokens": rec["completion_tokens"],
            "tokens": rec["prompt_tokens"] + rec["completion_tokens"],
            "cache_hit_tokens": hit,
            "cache_miss_tokens": miss,
            "cache_hit_rate": _cache_rate(hit, miss),
        })
    rows.sort(key=lambda row: (row["requests"], row["tokens"]), reverse=True)
    return rows


def _public_platforms(platforms: Dict[str, Dict[str, int]]) -> List[Dict[str, Any]]:
    rows = [
        {
            "name": name,
            "user_messages": rec["user_messages"],
            "assistant_messages": rec["assistant_messages"],
            "messages": rec["user_messages"] + rec["assistant_messages"],
        }
        for name, rec in platforms.items()
    ]
    rows.sort(key=lambda row: row["messages"], reverse=True)
    return rows


def _public_tools(tools: Dict[str, Dict[str, int]]) -> List[Dict[str, Any]]:
    rows = [
        {"name": name, "calls": rec["calls"], "errors": rec["errors"]}
        for name, rec in tools.items()
    ]
    rows.sort(key=lambda row: row["calls"], reverse=True)
    return rows


def _with_total(counters: Dict[str, Any]) -> Dict[str, Any]:
    data: Dict[str, Any] = {key: _as_int(counters.get(key)) for key in _COUNTER_FIELDS}
    data["total_tokens"] = data["prompt_tokens"] + data["completion_tokens"]
    data["cache_tokens"] = data["cache_hit_tokens"] + data["cache_miss_tokens"]
    data["cache_hit_rate"] = _cache_rate(
        data["cache_hit_tokens"], data["cache_miss_tokens"])
    return data


def _memory_info() -> Dict[str, int]:
    """进程内存占用（Linux /proc），失败时返回空字典。"""
    try:
        rss = 0
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1]) * 1024
                    break
        total = 0
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1]) * 1024
                    break
        if rss or total:
            return {"rss": rss, "total": total}
    except (OSError, ValueError, IndexError):
        pass
    return {}


class UsageStats:
    """线程安全的统计累加器。"""

    def __init__(self, path: Optional[str] = None):
        self.path = Path(
            path or os.environ.get("CHIYUKI_USAGE_FILE") or _DEFAULT_PATH
        )
        self._lock = threading.RLock()
        self._dirty = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.created = int(time.time())
        self.totals = _new_bucket()
        self.days: Dict[str, Dict[str, Any]] = {}
        self._load()
        self._start_flusher()

    # ------------------------------------------------------------- persistence

    def _load(self) -> None:
        path = self.path
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - 坏文件不应阻止启动
            log.warning(_i18n_t("usage_bfb001d11d", "统计数据读取失败，按空数据启动: %s"), exc)
            return
        if not isinstance(raw, dict):
            return

        self.created = _as_int(raw.get("created")) or self.created
        totals = raw.get("totals")
        if isinstance(totals, dict):
            if isinstance(totals.get("counters"), dict):
                _merge_bucket(self.totals, totals)
            else:
                # 兼容早期只有扁平计数器的格式。
                for key in _COUNTER_FIELDS:
                    self.totals["counters"][key] = max(0, _as_int(totals.get(key)))

        days = raw.get("days")
        if isinstance(days, dict):
            for name, bucket in days.items():
                if not isinstance(bucket, dict):
                    continue
                clean = _new_day()
                _merge_bucket(clean, bucket)
                hours = bucket.get("hours")
                if isinstance(hours, dict):
                    for hour, hour_bucket in hours.items():
                        if not isinstance(hour_bucket, dict):
                            continue
                        clean_hour = _new_bucket()
                        _merge_bucket(clean_hour, hour_bucket)
                        clean["hours"][str(hour)] = clean_hour
                self.days[str(name)] = clean
            self._prune_locked()

    def _prune_locked(self) -> None:
        if len(self.days) <= _MAX_DAYS:
            return
        for key in sorted(self.days)[:-_MAX_DAYS]:
            self.days.pop(key, None)

    def flush(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            # 序列化放在锁内：写完就释放脏标记，之后即使有并发累加，
            # 也只是下一轮再落盘，不会丢失计数。
            try:
                payload = json.dumps(
                    {
                        "version": _VERSION,
                        "created": self.created,
                        "updated": int(time.time()),
                        "totals": self.totals,
                        "days": {
                            name: bucket
                            for name, bucket in self.days.items()
                            if _is_recent_day(name, _MAX_DAYS)
                        },
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            except (TypeError, ValueError) as exc:  # 不应发生，但不该拖垮进程
                log.warning(_i18n_t("usage_e3cecac563", "统计数据序列化失败: %s"), exc)
                return
            self._dirty = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning(_i18n_t("usage_ba30242a10", "统计数据写入失败: %s"), exc)
            with self._lock:
                self._dirty = True

    def _start_flusher(self) -> None:
        def loop() -> None:
            while not self._stop.wait(_FLUSH_INTERVAL):
                self.flush()

        thread = threading.Thread(
            target=loop, name="usage-stats-flush", daemon=True
        )
        thread.start()
        self._thread = thread
        atexit.register(self.flush)

    # ------------------------------------------------------------------- write

    def _today_bucket_locked(self) -> Dict[str, Any]:
        key = datetime.now().strftime("%Y-%m-%d")
        day = self.days.get(key)
        if day is None:
            self._prune_locked()
            day = _new_day()
            self.days[key] = day
        return day

    @staticmethod
    def _hour_bucket_locked(day: Dict[str, Any], hour: int) -> Dict[str, Any]:
        hours = day.setdefault("hours", {})
        bucket = hours.get(str(hour))
        if bucket is None:
            bucket = _new_bucket()
            hours[str(hour)] = bucket
        return bucket

    def _targets_locked(self) -> List[Dict[str, Any]]:
        now = datetime.now()
        day = self._today_bucket_locked()
        return [self.totals, day, self._hour_bucket_locked(day, now.hour)]

    def record_request(self, model: str, role: str = "main", ok: bool = True) -> None:
        """记录一次模型 HTTP 请求（重试的每一次都算一次）。"""
        model = str(model or "unknown")
        role = str(role or "main")
        with self._lock:
            for target in self._targets_locked():
                target["counters"]["requests"] += 1
                if not ok:
                    target["counters"]["errors"] += 1
                entry = target["models"].setdefault(model, _new_model_record())
                entry["requests"] += 1
                if not ok:
                    entry["errors"] += 1
                role_entry = target["roles"].setdefault(
                    role, {"requests": 0, "errors": 0})
                role_entry["requests"] += 1
                if not ok:
                    role_entry["errors"] += 1
            self._dirty = True

    def record_tokens(self, model: str, role: str = "main",
                      prompt_tokens: int = 0, completion_tokens: int = 0,
                      cache_hit_tokens: int = 0,
                      cache_miss_tokens: int = 0) -> None:
        """记录一次请求的 Token 消耗（服务端没回 usage 时忽略）。

        ``cache_hit_tokens`` / ``cache_miss_tokens`` 是前缀缓存的命中与未命中
        Token，取值见 :func:`extract_cache_tokens`；服务端不报缓存信息时两者
        都是 0，此时不参与命中率计算。
        """
        prompt_tokens = max(0, _as_int(prompt_tokens))
        completion_tokens = max(0, _as_int(completion_tokens))
        cache_hit_tokens = max(0, _as_int(cache_hit_tokens))
        cache_miss_tokens = max(0, _as_int(cache_miss_tokens))
        if not prompt_tokens and not completion_tokens:
            return
        model = str(model or "unknown")
        role = str(role or "main")
        with self._lock:
            for target in self._targets_locked():
                target["counters"]["prompt_tokens"] += prompt_tokens
                target["counters"]["completion_tokens"] += completion_tokens
                target["counters"]["cache_hit_tokens"] += cache_hit_tokens
                target["counters"]["cache_miss_tokens"] += cache_miss_tokens
                entry = target["models"].setdefault(model, _new_model_record())
                entry["prompt_tokens"] += prompt_tokens
                entry["completion_tokens"] += completion_tokens
                entry["cache_hit_tokens"] += cache_hit_tokens
                entry["cache_miss_tokens"] += cache_miss_tokens
                target["roles"].setdefault(
                    role, {"requests": 0, "errors": 0})
            self._dirty = True

    def record_message(self, platform: str, role: str) -> None:
        """记录一条用户 / 助手消息。``role`` 取 ``user`` 或 ``assistant``。"""
        key = "user_messages" if str(role) == "user" else "assistant_messages"
        platform = str(platform or "unknown")
        with self._lock:
            for target in self._targets_locked():
                target["counters"][key] += 1
                entry = target["platforms"].setdefault(
                    platform, {"user_messages": 0, "assistant_messages": 0})
                entry[key] += 1
            self._dirty = True

    def record_tool_call(self, name: str, ok: bool = True) -> None:
        name = str(name or "unknown")
        with self._lock:
            for target in self._targets_locked():
                target["counters"]["tool_calls"] += 1
                if not ok:
                    target["counters"]["tool_errors"] += 1
                entry = target["tools"].setdefault(name, {"calls": 0, "errors": 0})
                entry["calls"] += 1
                if not ok:
                    entry["errors"] += 1
            self._dirty = True

    # -------------------------------------------------------------------- read

    def snapshot(self, seconds: int = 86400,
                 now: Optional[int] = None) -> Dict[str, Any]:
        """按时间窗口聚合，返回管理面板需要的全部数据。"""
        now_ts = int(now if now is not None else time.time())
        seconds = max(60, min(int(seconds or 86400), 90 * 86400))
        start_ts = now_ts - seconds
        hourly = seconds <= 2 * 86400

        with self._lock:
            merged = _new_bucket()
            series: List[Dict[str, Any]] = []

            if hourly:
                cursor = start_ts - (start_ts % 3600)
                while cursor <= now_ts:
                    day_key = datetime.fromtimestamp(cursor).strftime("%Y-%m-%d")
                    hour = datetime.fromtimestamp(cursor).hour
                    day = self.days.get(day_key) or {}
                    bucket = (day.get("hours") or {}).get(str(hour)) or {}
                    _merge_bucket(merged, bucket)
                    counters = (bucket.get("counters") or {}) if isinstance(bucket, dict) else {}
                    series.append(_series_point(cursor, counters))
                    cursor += 3600
            else:
                first = datetime.fromtimestamp(start_ts).date()
                last = datetime.fromtimestamp(now_ts).date()
                day_cursor = first
                while day_cursor <= last:
                    key = day_cursor.strftime("%Y-%m-%d")
                    bucket = self.days.get(key) or {}
                    _merge_bucket(merged, bucket)
                    counters = (bucket.get("counters") or {}) if isinstance(bucket, dict) else {}
                    ts = int(datetime.combine(day_cursor, dtime.min).timestamp())
                    series.append(_series_point(ts, counters))
                    day_cursor += timedelta(days=1)

            window = _with_total(merged["counters"])
            today_key = datetime.now().strftime("%Y-%m-%d")
            today = _with_total((self.days.get(today_key) or {}).get("counters") or {})
            totals = _with_total(self.totals["counters"])
            models = _public_models(merged["models"])
            platforms = _public_platforms(merged["platforms"])
            tools = _public_tools(merged["tools"])
            roles = {
                name: {"requests": rec["requests"], "errors": rec["errors"]}
                for name, rec in merged["roles"].items()
            }
            oldest = sorted(self.days)[0] if self.days else None

        return {
            "success": True,
            "seconds": seconds,
            "granularity": "hour" if hourly else "day",
            "window": window,
            "today": today,
            "totals": totals,
            "series": series,
            "models": models,
            "roles": roles,
            "platforms": platforms,
            "tools": tools,
            "oldest_day": oldest,
            "system": {
                "uptime": max(0, int(time.time() - _PROCESS_STARTED)),
                "memory": _memory_info(),
                "started": int(_PROCESS_STARTED),
            },
        }


def _series_point(ts: int, counters: Dict[str, Any]) -> Dict[str, Any]:
    user = _as_int(counters.get("user_messages"))
    assistant = _as_int(counters.get("assistant_messages"))
    prompt = _as_int(counters.get("prompt_tokens"))
    completion = _as_int(counters.get("completion_tokens"))
    cache_hit = _as_int(counters.get("cache_hit_tokens"))
    cache_miss = _as_int(counters.get("cache_miss_tokens"))
    return {
        "ts": ts,
        "requests": _as_int(counters.get("requests")),
        "errors": _as_int(counters.get("errors")),
        "messages": user + assistant,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "tokens": prompt + completion,
        "cache_hit_tokens": cache_hit,
        "cache_miss_tokens": cache_miss,
        "cache_hit_rate": _cache_rate(cache_hit, cache_miss),
        "tool_calls": _as_int(counters.get("tool_calls")),
    }


def _is_recent_day(key: str, max_days: int) -> bool:
    try:
        day = datetime.strptime(key, "%Y-%m-%d").date()
    except ValueError:
        return True
    return (datetime.now().date() - day).days < max_days


# 进程内单例：所有模块共享同一份内存计数。
usage_stats = UsageStats()
