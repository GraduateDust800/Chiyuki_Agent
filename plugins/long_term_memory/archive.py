"""分层原话档案（日 / 小时 / 分钟）。

目录结构::

    archive/<scope>/2026-11-07.md          # 日索引（每个有内容的小时一行）
    archive/<scope>/2026-11-07/19.md       # 19 点的分钟小文件
    archive/<scope>/2026-11-07/19.md       # 里面按 ``## 19:18`` 切分钟节点

设计要点：

- **写入不花 token**：只是纯文本追加，不调用任何模型；
- **回想精准**：先读日索引知道哪几个小时有内容，再只读命中的小时文件，
  在分钟节点里定位到具体一段；
- **空分钟不建节点**：没有说话的分钟不写标题，文件不会变成 1440 行骨架；
- **按 scope 隔离**：群聊 / 私聊各占一个子目录，人格之间也不互相混。

``<scope>/.seen.json`` 记录已经写过的消息 id，回灌（backfill）时用它去重。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("long_term_memory")

import json
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from src.logger import get_logger

log = get_logger("long_term_memory")

_SCOPE_SAFE_RE = re.compile(r"[^0-9A-Za-z_\-]+")
_INDEX_LINE_RE = re.compile(
    r"^\s*-\s*(\d{2})\s*时\s*·\s*(\d+)\s*条\s*·\s*(\d+)\s*人\s*→\s*(\S+)\s*$"
)
_MSG_LINE_RE = re.compile(r"^- \[(\d{2}):(\d{2}):(\d{2})\] (.+?): (.*)$")
_MINUTE_RE = re.compile(r"^## (\d{2}):(\d{2})\s*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CN_MONTH_DAY_RE = re.compile(r"^(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?$")

_DATE_ALIASES = {
    "今天": 0, "今日": 0, "tonight": 0,
    "昨天": 1, "昨日": 1,
    "前天": 2,
    "大前天": 3,
}


_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _one_line(text: str) -> str:
    """把多行消息压成一行，并去掉控制字符，保证一行就是一条原话。"""
    cleaned = _CTRL_RE.sub("", str(text or ""))
    return " ".join(cleaned.split())


def _coerce_ts(ts: Any) -> datetime:
    if ts is None or ts == "":
        return datetime.now()
    if isinstance(ts, datetime):
        return ts
    if isinstance(ts, (int, float)):
        try:
            return datetime.fromtimestamp(float(ts))
        except (OverflowError, OSError, ValueError):
            return datetime.now()
    text = str(ts).strip()
    for fmt in (
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return datetime.now()


def _parse_hhmm(value: str) -> Optional[int]:
    """把 ``"19"`` / ``"19:30"`` 解析成当天的分钟数（0-1439）。"""
    text = str(value or "").strip()
    if not text:
        return None
    m = re.match(r"^(\d{1,2})(?::(\d{1,2}))?$", text)
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def _minute_of(node: str) -> Optional[int]:
    m = re.match(r"^(\d{2}):(\d{2})$", str(node or "").strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


class LayeredArchive:
    """一个（人格）档案根目录下的分层原话存储。"""

    def __init__(
        self,
        root: Path | str,
        *,
        retention_days: int = 0,
        max_message_chars: int = 1500,
        agent_label: str = _i18n_t("long_term_memory_34f201bc50", "我"),
        debug: bool = False,
    ):
        self._root = Path(root)
        self._retention_days = max(0, int(retention_days or 0))
        self._max_message_chars = max(0, int(max_message_chars or 0))
        self._agent_label = str(agent_label or _i18n_t("long_term_memory_34f201bc50", "我")).strip() or _i18n_t("long_term_memory_34f201bc50", "我")
        self._debug = bool(debug)
        self._lock = threading.RLock()
        # (scope_key, date, hour) -> 最后写入的分钟节点
        self._last_node: Dict[Tuple[str, str, int], str] = {}
        # (scope_key, date, hour) -> [条数, {发言人}]
        self._hour_counts: Dict[Tuple[str, str, int], List[Any]] = {}

    # ------------------------------------------------------------- 基础路径

    @property
    def root(self) -> Path:
        return self._root

    @staticmethod
    def scope_key(scope: str) -> str:
        raw = str(scope or "global").strip() or "global"
        safe = _SCOPE_SAFE_RE.sub("_", raw).strip("_")
        return safe or "global"

    def scope_dir(self, scope: str) -> Path:
        return self._root / self.scope_key(scope)

    def day_path(self, scope: str, date_str: str) -> Path:
        return self.scope_dir(scope) / f"{date_str}.md"

    def hour_path(self, scope: str, date_str: str, hour: int) -> Path:
        return self.scope_dir(scope) / date_str / f"{int(hour):02d}.md"

    def _seen_path(self, scope: str) -> Path:
        return self.scope_dir(scope) / ".seen.json"

    # ------------------------------------------------------------- 去重索引

    def _load_seen(self, scope: str) -> Dict[str, str]:
        path = self._seen_path(scope)
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        mids = data.get("mids") if isinstance(data, dict) else None
        if not isinstance(mids, dict):
            return {}
        return {str(k): str(v) for k, v in mids.items()}

    def _save_seen(self, scope: str, seen: Dict[str, str]) -> None:
        path = self._seen_path(scope)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # 只保留最近 20000 条，避免无界增长。
            if len(seen) > 20000:
                ordered = sorted(seen.items(), key=lambda kv: kv[1])
                seen = dict(ordered[-20000:])
            path.write_text(
                json.dumps({"mids": seen}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as exc:  # pragma: no cover - 磁盘异常
            if self._debug:
                log.error(_i18n_t("long_term_memory_8bdbb896a3", "写入档案去重索引失败 {0}: {1}", (path), (exc)))

    def has_message(self, scope: str, mid: str) -> bool:
        if not mid:
            return False
        with self._lock:
            return str(mid) in self._load_seen(scope)

    # ----------------------------------------------------------------- 写入

    @staticmethod
    def _label(role: str, name: str, user_id: str, agent_label: str) -> str:
        role = (role or "user").lower()
        if role == "assistant":
            return _one_line(name or agent_label or _i18n_t("long_term_memory_34f201bc50", "我")) or _i18n_t("long_term_memory_34f201bc50", "我")
        name = _one_line(name)
        user_id = _one_line(user_id)
        if name and user_id:
            return f"{name}({user_id})"
        return name or user_id or _i18n_t("long_term_memory_95102e68e9", "有人")

    def _last_minute(self, path: Path, cache_key: Tuple[str, str, int]) -> str:
        cached = self._last_node.get(cache_key)
        if cached is not None:
            return cached
        node = ""
        try:
            with open(path, "rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - 4096))
                tail = fh.read().decode("utf-8", "ignore")
            for line in reversed(tail.splitlines()):
                m = _MINUTE_RE.match(line.strip())
                if m:
                    node = f"{m.group(1)}:{m.group(2)}"
                    break
        except FileNotFoundError:
            node = ""
        except Exception:
            node = ""
        self._last_node[cache_key] = node
        return node

    def _hour_counter(self, key: Tuple[str, str, int], path: Path) -> List[Any]:
        entry = self._hour_counts.get(key)
        if entry is not None:
            return entry
        count = 0
        people: set = set()
        if path.is_file():
            try:
                for line in path.read_text(encoding="utf-8").splitlines():
                    m = _MSG_LINE_RE.match(line)
                    if m:
                        count += 1
                        people.add(m.group(4))
            except Exception:
                pass
        entry = [count, people]
        self._hour_counts[key] = entry
        return entry

    def _rewrite_day_index(
        self,
        scope: str,
        date_str: str,
        hour: int,
        count: int,
        people: int,
    ) -> None:
        day_path = self.day_path(scope, date_str)
        entries: Dict[int, str] = {}
        if day_path.is_file():
            try:
                for line in day_path.read_text(encoding="utf-8").splitlines():
                    m = _INDEX_LINE_RE.match(line)
                    if m:
                        entries[int(m.group(1))] = line.strip()
            except Exception:
                entries = {}
        entries[hour] = (
            f"- {hour:02d} 时 · {count} 条 · {people} 人 → {hour:02d}.md"
        )
        body = "\n".join(entries[h] for h in sorted(entries))
        header = f"# {date_str} · {scope}\n\n"
        try:
            day_path.parent.mkdir(parents=True, exist_ok=True)
            day_path.write_text(header + body + "\n", encoding="utf-8")
        except Exception as exc:  # pragma: no cover
            if self._debug:
                log.error(_i18n_t("long_term_memory_f21782e65a", "写入日索引失败 {0}: {1}", (day_path), (exc)))

    def append(
        self,
        scope: str,
        role: str,
        name: str,
        content: str,
        *,
        ts: Any = None,
        mid: str = "",
        user_id: str = "",
    ) -> bool:
        """写入一条原话。返回是否真的写进去了。"""
        text = _one_line(content)
        if not text:
            return False
        when = _coerce_ts(ts)
        date_str = when.strftime("%Y-%m-%d")
        hour = when.hour
        minute_node = when.strftime("%H:%M")
        minute_line = when.strftime("%H:%M:%S")
        label = self._label(role, name, user_id, self._agent_label)
        if self._max_message_chars and len(text) > self._max_message_chars:
            text = text[: self._max_message_chars] + "…"
        entry = f"- [{minute_line}] {label}: {text}"

        scope_key = self.scope_key(scope)
        hour_file = self.hour_path(scope, date_str, hour)
        cache_key = (scope_key, date_str, hour)

        with self._lock:
            mid = str(mid or "").strip()
            if mid:
                seen = self._load_seen(scope)
                if mid in seen:
                    return False
                seen[mid] = date_str
                self._save_seen(scope, seen)

            try:
                hour_file.parent.mkdir(parents=True, exist_ok=True)
                created = not hour_file.is_file()
                counter = self._hour_counter(cache_key, hour_file)
                last = self._last_minute(hour_file, cache_key) if not created else ""
                with open(hour_file, "a", encoding="utf-8") as fh:
                    if created:
                        fh.write(f"# {date_str} {hour:02d} 时\n\n")
                    if last != minute_node:
                        if not created:
                            fh.write("\n")
                        fh.write(f"## {minute_node}\n")
                        self._last_node[cache_key] = minute_node
                    fh.write(entry + "\n")
            except Exception as exc:
                log.error(_i18n_t("long_term_memory_8560f74dc2", "写入原话档案失败 {0}: {1}", (hour_file), (exc)))
                return False

            counter[0] += 1
            counter[1].add(label)
            self._rewrite_day_index(
                scope, date_str, hour, counter[0], len(counter[1])
            )
        return True

    def append_many(self, scope: str, entries: Iterable[Dict[str, Any]]) -> int:
        written = 0
        for item in entries:
            if self.append(
                scope,
                role=str(item.get("role") or "user"),
                name=str(item.get("name") or ""),
                content=str(item.get("content") or ""),
                ts=item.get("time") or item.get("ts"),
                mid=str(item.get("mid") or ""),
                user_id=str(item.get("user_id") or ""),
            ):
                written += 1
        return written

    # ------------------------------------------------------------- 读取定位

    def _resolve_date(self, token: Any) -> str:
        text = str(token or "").strip()
        now = datetime.now()
        if not text:
            return now.strftime("%Y-%m-%d")
        if text in _DATE_ALIASES:
            return (now - timedelta(days=_DATE_ALIASES[text])).strftime("%Y-%m-%d")
        normalized = text.replace("/", "-").replace(".", "-").replace("年", "-")
        normalized = normalized.replace("月", "-").replace("日", "").replace("号", "")
        normalized = normalized.strip("-")
        if _DATE_RE.match(normalized):
            return normalized
        m = re.match(r"^(\d{1,2})-(\d{1,2})$", normalized)
        if m:
            return f"{now.year}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
        m = _CN_MONTH_DAY_RE.match(text)
        if m:
            return f"{now.year}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
        try:
            return _coerce_ts(text).strftime("%Y-%m-%d")
        except Exception:
            return now.strftime("%Y-%m-%d")

    def _hour_files(self, scope: str, date_str: str) -> List[Tuple[int, Path]]:
        folder = self.scope_dir(scope) / date_str
        if not folder.is_dir():
            return []
        out: List[Tuple[int, Path]] = []
        for path in folder.glob("*.md"):
            stem = path.stem
            if stem.isdigit() and len(stem) == 2:
                out.append((int(stem), path))
        out.sort(key=lambda item: item[0])
        return out

    @staticmethod
    def _iter_blocks(path: Path) -> Iterable[Tuple[str, List[str]]]:
        minute: Optional[str] = None
        lines: List[str] = []
        try:
            raw = path.read_text(encoding="utf-8")
        except Exception:
            return
        for line in raw.splitlines():
            m = _MINUTE_RE.match(line.strip())
            if m:
                if minute:
                    while lines and not lines[-1].strip():
                        lines.pop()
                    yield minute, lines
                minute = f"{m.group(1)}:{m.group(2)}"
                lines = []
                continue
            if minute is not None:
                lines.append(line)
        if minute:
            while lines and not lines[-1].strip():
                lines.pop()
            yield minute, lines

    def recall(
        self,
        scope: str,
        date: str = "",
        start: str = "",
        end: str = "",
        *,
        max_chars: int = 6000,
    ) -> str:
        """按日期 + 时间窗精确回想原话。"""
        scope_key = self.scope_key(scope)
        date_str = self._resolve_date(date)
        start_min = _parse_hhmm(start)
        end_min = _parse_hhmm(end)
        if start_min is not None and end_min is not None and end_min < start_min:
            start_min, end_min = end_min, start_min

        chunks: List[str] = []
        total = 0
        with self._lock:
            for _hour, path in self._hour_files(scope_key, date_str):
                for minute, lines in self._iter_blocks(path):
                    value = _minute_of(minute)
                    if value is None:
                        continue
                    if start_min is not None and value < start_min:
                        continue
                    if end_min is not None and value > end_min:
                        continue
                    body = "\n".join(line for line in lines if line.strip())
                    if not body:
                        continue
                    block = f"## {minute}\n{body}"
                    if total + len(block) > max_chars and chunks:
                        return self._render_recall(scope_key, date_str, chunks)
                    chunks.append(block)
                    total += len(block)
        return self._render_recall(scope_key, date_str, chunks)

    @staticmethod
    def _render_recall(scope: str, date_str: str, chunks: Sequence[str]) -> str:
        if not chunks:
            return ""
        # ``[原话档案]`` is a protocol marker the WebUI matches on, so it stays
        # literal; only the human part around it is translated.  # i18n: keep
        head = "[原话档案] " + _i18n_t(  # i18n: keep
            "long_term_memory_95bffeb4b8", "{0} · {1}", (date_str), (scope))
        return head + "\n" + "\n\n".join(chunks)

    def recent(
        self,
        scope: str,
        *,
        max_hours: int = 2,
        max_chars: int = 600,
    ) -> str:
        """取最近若干个有内容的小时文件，返回末尾一小段原文。"""
        scope_key = self.scope_key(scope)
        max_hours = max(1, int(max_hours or 1))
        blocks: List[str] = []
        with self._lock:
            day_files = sorted(
                (
                    p
                    for p in self.scope_dir(scope_key).glob("*.md")
                    if _DATE_RE.match(p.stem)
                ),
                key=lambda p: p.stem,
                reverse=True,
            )
            picked: List[Tuple[str, int, Path]] = []
            for day in day_files:
                date_str = day.stem
                for hour, path in reversed(self._hour_files(scope_key, date_str)):
                    picked.append((date_str, hour, path))
                    if len(picked) >= max_hours:
                        break
                if len(picked) >= max_hours:
                    break
            for date_str, _hour, path in reversed(picked):
                for minute, lines in self._iter_blocks(path):
                    body = "\n".join(line for line in lines if line.strip())
                    if body:
                        blocks.append(f"## {date_str} {minute}\n{body}")

        if not blocks:
            return ""
        # 从最新的分钟节点往前累加，保证切出来的都是完整的段。
        picked: List[str] = []
        total = 0
        for block in reversed(blocks):
            if total + len(block) + 2 > max_chars and picked:
                break
            picked.append(block)
            total += len(block) + 2
        picked.reverse()
        text = "\n\n".join(picked)
        if not picked:
            return ""
        return text if picked else ""

    def search_records(
        self,
        keyword: str,
        *,
        scope: str = "",
        limit: int = 10,
        days: int = 0,
        max_files: int = 800,
    ) -> List[Dict[str, Any]]:
        """跨天按关键词翻档案，返回命中的分钟节点。"""
        kw = (keyword or "").strip()
        if not kw:
            return []
        limit = max(1, int(limit or 1))
        cutoff = None
        if days and days > 0:
            cutoff = (datetime.now() - timedelta(days=int(days))).strftime("%Y-%m-%d")

        roots = (
            [self.scope_dir(scope)] if scope else self._all_scope_dirs()
        )
        results: List[Dict[str, Any]] = []
        scanned = 0
        lowered = kw.casefold()

        for scope_dir in roots:
            if not scope_dir.is_dir():
                continue
            day_files = sorted(
                (p for p in scope_dir.glob("*.md") if _DATE_RE.match(p.stem)),
                key=lambda p: p.stem,
                reverse=True,
            )
            for day_file in day_files:
                date_str = day_file.stem
                if cutoff and date_str < cutoff:
                    break
                for _hour, path in reversed(self._hour_files(scope_dir.name, date_str)):
                    scanned += 1
                    if scanned > max_files:
                        return results
                    for minute, lines in self._iter_blocks(path):
                        body = "\n".join(line for line in lines if line.strip())
                        if not body:
                            continue
                        if lowered not in body.casefold():
                            continue
                        results.append({
                            "scope": scope_dir.name,
                            "date": date_str,
                            "minute": minute,
                            "body": body,
                        })
                        if len(results) >= limit:
                            return results
        return results

    def format_records(self, keyword: str, records: Sequence[Dict[str, Any]],
                       *, max_chars: int = 4000) -> str:
        if not records:
            return ""
        # ``[原话档案检索]`` is matched by the WebUI rich view.  # i18n: keep
        lines = ["[原话档案检索] " + _i18n_t(  # i18n: keep
            "long_term_memory_722ac54c7c", "关键词: {0} · 命中 {1} 段",
            (keyword), (len(records)))]
        total = len(lines[0])
        for item in records:
            block = (
                f"\n- {item['date']} {item['minute']} · {item['scope']}\n"
                f"{item['body']}"
            )
            if total + len(block) > max_chars:
                break
            lines.append(block)
            total += len(block)
        return "".join(lines)

    def search(
        self,
        keyword: str,
        *,
        scope: str = "",
        limit: int = 10,
        days: int = 0,
        max_chars: int = 4000,
    ) -> str:
        records = self.search_records(
            keyword, scope=scope, limit=limit, days=days)
        return self.format_records(keyword, records, max_chars=max_chars)

    # --------------------------------------------------------------- 元信息

    def _all_scope_dirs(self) -> List[Path]:
        if not self._root.is_dir():
            return []
        return sorted(p for p in self._root.iterdir() if p.is_dir())

    def stats(self, scope: str = "") -> Dict[str, Any]:
        dirs = [self.scope_dir(scope)] if scope else self._all_scope_dirs()
        total_days = 0
        total_hours = 0
        total_messages = 0
        first_date = ""
        last_date = ""
        scopes: Dict[str, Dict[str, Any]] = {}

        for scope_dir in dirs:
            if not scope_dir.is_dir():
                continue
            day_files = sorted(
                p for p in scope_dir.glob("*.md") if _DATE_RE.match(p.stem)
            )
            messages = 0
            hours = 0
            for day_file in day_files:
                for _hour, path in self._hour_files(scope_dir.name, day_file.stem):
                    hours += 1
                    try:
                        for line in path.read_text(encoding="utf-8").splitlines():
                            if _MSG_LINE_RE.match(line):
                                messages += 1
                    except Exception:
                        pass
            if day_files:
                dates = [p.stem for p in day_files]
                scopes[scope_dir.name] = {
                    "days": len(dates),
                    "hours": hours,
                    "messages": messages,
                    "first_date": dates[0],
                    "last_date": dates[-1],
                }
                total_days += len(dates)
                total_hours += hours
                total_messages += messages
                first_date = min(filter(None, [first_date, dates[0]]), default="")
                last_date = max(filter(None, [last_date, dates[-1]]), default="")
            else:
                scopes[scope_dir.name] = {
                    "days": 0, "hours": 0, "messages": 0,
                    "first_date": "", "last_date": "",
                }

        return {
            "root": str(self._root),
            "scopes": scopes,
            "days": total_days,
            "hours": total_hours,
            "messages": total_messages,
            "first_date": first_date,
            "last_date": last_date,
        }

    def cleanup(self, keep_days: Optional[int] = None) -> int:
        """删除超过保留期的日文件与目录。``keep_days<=0`` 表示不删。"""
        days = self._retention_days if keep_days is None else int(keep_days)
        if days <= 0:
            return 0
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        removed = 0
        with self._lock:
            for scope_dir in self._all_scope_dirs():
                for day_file in list(scope_dir.glob("*.md")):
                    if not _DATE_RE.match(day_file.stem):
                        continue
                    if day_file.stem >= cutoff:
                        continue
                    try:
                        day_file.unlink()
                        removed += 1
                    except Exception:
                        pass
                for folder in list(scope_dir.iterdir()):
                    if not folder.is_dir() or not _DATE_RE.match(folder.name):
                        continue
                    if folder.name >= cutoff:
                        continue
                    try:
                        for child in folder.glob("*.md"):
                            child.unlink()
                            removed += 1
                        folder.rmdir()
                    except Exception:
                        pass
        if removed:
            self._last_node.clear()
            self._hour_counts.clear()
        return removed

    def clear(self, scope: str = "") -> int:
        """删除档案文件（``scope`` 为空表示当前人格全部 scope）。"""
        removed = 0
        with self._lock:
            targets = [self.scope_dir(scope)] if scope else self._all_scope_dirs()
            for scope_dir in targets:
                if not scope_dir.is_dir():
                    continue
                for path in scope_dir.rglob("*"):
                    if path.is_file():
                        try:
                            path.unlink()
                            removed += 1
                        except Exception:
                            pass
                for folder in sorted(scope_dir.rglob("*"), reverse=True):
                    if folder.is_dir():
                        try:
                            folder.rmdir()
                        except Exception:
                            pass
                try:
                    scope_dir.rmdir()
                except Exception:
                    pass
            self._last_node.clear()
            self._hour_counts.clear()
        return removed
