"""Rolling "story so far" memory for improvised galgame plotlines.

The branching prompt replays only the most recent ``branch.context_messages``
lines; anything older is invisible to the model and long storylines drift.
This module keeps one short **summary** per story that covers everything
older than the replay window. The summary is refreshed with a single cheap
LLM call every ``update_every`` new lines — far cheaper than raising the
window size — and is injected into every prompt as 【前情提要】.

State lives in ``data/plugin_data/galgame/memory/<story_id>.json`` as
``{"summary": str, "covered": int}`` where ``covered`` counts history
entries already folded into the summary. If the player loads an earlier
save (history shorter than ``covered``) the memory is discarded so the
summary can never leak future plot.
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.logger import get_logger

from .config import DATA_DIR

log = get_logger("galgame")

MEMORY_DIR = DATA_DIR / "memory"
_STORY_RE = re.compile(r"^[a-zA-Z0-9_-]{1,48}$")
_LOCK = threading.RLock()


def _path(story_id: str) -> Optional[Path]:
    story_id = str(story_id or "").strip()
    if not story_id or not _STORY_RE.match(story_id):
        return None
    return MEMORY_DIR / f"{story_id}.json"


def _load(story_id: str) -> Dict[str, Any]:
    path = _path(story_id)
    if path is None or not path.is_file():
        return {"summary": "", "covered": 0}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {"summary": str(data.get("summary") or ""),
                "covered": int(data.get("covered") or 0)}
    except (OSError, ValueError):
        return {"summary": "", "covered": 0}


def _save(story_id: str, summary: str, covered: int) -> None:
    path = _path(story_id)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"summary": summary, "covered": int(covered)},
                       ensure_ascii=False, indent=1),
            encoding="utf-8")
    except OSError as exc:
        log.warning("galgame 记忆保存失败: %s", exc)  # i18n: keep


def reset(story_id: str) -> None:
    """Drop the story's memory (also used when a save rolls back)."""
    with _LOCK:
        path = _path(story_id)
        if path is not None and path.is_file():
            try:
                path.unlink()
            except OSError:
                pass


def _entry_line(entry: Any, display: str, user: str) -> str:
    is_assistant = str((entry or {}).get("role")) == "assistant"
    who = (str((entry or {}).get("speaker") or "").strip() or display) \
        if is_assistant else user
    text = str((entry or {}).get("text") or "").strip()
    return f"{who}：{text}" if text else ""


def _memory_cfg(config: Dict[str, Any]) -> Dict[str, Any]:
    return ((config or {}).get("branch") or {}).get("memory") or {}


def context_limit(config: Dict[str, Any]) -> int:
    cfg = (config or {}).get("branch") or {}
    return max(4, int(cfg.get("context_messages") or 16))


def summary_for(story_id: str, history: List[Dict[str, Any]],
                config: Dict[str, Any],
                summarize_fn: Callable[[str, List[str]], str],
                display: str = "", user: str = "") -> str:
    """Return the current summary, refreshing it when it is stale.

    ``summarize_fn(old_summary, new_lines) -> str`` performs the one cheap
    LLM call (or returns ``""`` when the model is unavailable — the game
    then simply plays on without the long-term memory).
    """
    cfg = _memory_cfg(config)
    if not bool(cfg.get("enabled", True)):
        return ""
    update_every = max(2, int(cfg.get("update_every") or 8))
    max_chars = max(120, int(cfg.get("max_chars") or 300))
    limit = context_limit(config)

    entries = [entry for entry in (history or [])
               if str((entry or {}).get("text") or "").strip()]
    with _LOCK:
        state = _load(story_id)
        covered = state["covered"]
        # The player loaded an earlier save: the memory would describe the
        # future. Discard it and start over from this point.
        if covered > len(entries):
            log.info("galgame 记忆回滚（存档早于摘要 %s > %s），重新开始累积",  # i18n: keep
                     covered, len(entries))
            reset(story_id)
            state = {"summary": "", "covered": 0}
            covered = 0
        target = max(0, len(entries) - limit)
        if target - covered < update_every:
            return state["summary"]
        new_entries = entries[covered:target]
        if not new_entries:
            return state["summary"]
        lines = [line for line in
                 (_entry_line(entry, display, user) for entry in new_entries)
                 if line]
        if not lines:
            return state["summary"]
    try:
        summary = str(summarize_fn(state["summary"], lines) or "").strip()
    except Exception as exc:
        log.warning("galgame 前情提要更新失败: %s", exc)  # i18n: keep
        return state["summary"]
    if not summary:
        return state["summary"]
    if len(summary) > max_chars:
        summary = summary[:max_chars]
    with _LOCK:
        _save(story_id, summary, target)
    return summary


def summary_of(story_id: str) -> str:
    """The stored summary as-is (no refresh) — captions an archived run."""
    with _LOCK:
        return _load(story_id)["summary"]


def summarize_prompt(old_summary: str, lines: List[str], display: str) -> str:
    """The compact prompt behind ``summarize_fn`` (kept here for tests)."""
    recent = "\n".join(lines[-40:])
    previous = str(old_summary or "").strip() or "（还没有前情提要）"  # i18n: keep
    return (  # i18n: keep
        f"你在为视觉小说《{display}》维护一份「前情提要」，它会被写进后续每一次的续写请求，"
        f"让剧情在很长的篇幅后依然连贯。\n\n"
        f"现有提要：\n{previous}\n\n"
        f"接下来是新发生的剧情（逐行，格式「说话人：台词/动作」）：\n{recent}\n\n"
        "请把新剧情合并进提要，输出一份新的提要，要求：\n"
        "- 200 字以内的一段话（不要列表、不要标题）。\n"
        "- 保留会复用的关键事实：人物关系的变化、约定、伏笔、重要的地点与物品、"
        "角色之间没有解决的心结。\n"
        "- 丢掉寒暄和一次性的小动作，不要逐句复述。\n"
        "- 只输出提要正文，不要任何解释。"
    )
