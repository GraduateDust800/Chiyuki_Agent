"""把 QQ 适配器已经落盘的历史聊天回灌进分层原话档案。

适配器的会话文件在 ``data/plugin_data/qq_adapter/chats/*.json``，结构大致是::

    {
      "key": "group:1127922516",
      "kind": "group",
      "name": "猫娘窝",
      "messages": [
        {"role": "user", "name": "...", "user_id": "...",
         "mid": "...", "time": "2026-11-07T19:18:10", "content": "..."},
        ...
      ]
    }

回灌按 ``mid`` 去重，可以重复执行；纯文件写入，不调用模型、不消耗 token。
内部思考（``💭 思考``）和工具调用记录（``🛠 工具调用``）默认不写进档案，
它们不是“说过的话”。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("long_term_memory")

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.logger import get_logger

from .archive import LayeredArchive

log = get_logger("long_term_memory")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CHATS_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "qq_adapter" / "chats"

_NOISE_PREFIXES = ("💭", "🛠")


def _is_noise(role: str, content: str) -> bool:
    if str(role).lower() != "assistant":
        return False
    text = (content or "").lstrip()
    return any(text.startswith(prefix) for prefix in _NOISE_PREFIXES)


def _load_session(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log.error(_i18n_t("long_term_memory_bc81c36a36", "读取会话文件失败 {0}: {1}", (path), (exc)))
        return None
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("messages"), list):
        return None
    key = str(data.get("key") or "").strip()
    if not key:
        kind = str(data.get("kind") or "").strip()
        target = str(data.get("target_id") or "").strip()
        if kind and target:
            key = f"{kind}:{target}"
        else:
            key = path.stem
    data["key"] = key
    return data


def backfill_qq_chats(
    archive: LayeredArchive,
    chats_dir: Path | str = DEFAULT_CHATS_DIR,
    *,
    agent_name: str = "",
    include_noise: bool = False,
    max_messages: int = 0,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """把 ``chats_dir`` 下的会话回灌进档案。

    返回 ``{"files": n, "written": n, "skipped": n, "scopes": {...}}``。
    """
    base = Path(chats_dir)
    summary: Dict[str, Any] = {
        "files": 0, "written": 0, "skipped": 0, "scopes": {},
        "dry_run": bool(dry_run),
    }
    if not base.is_dir():
        return summary

    agent = (agent_name or "").strip()

    for path in sorted(base.glob("*.json")):
        session = _load_session(path)
        if session is None:
            continue
        summary["files"] += 1
        scope = session["key"]
        bucket = summary["scopes"].setdefault(
            scope, {"written": 0, "skipped": 0, "messages": 0})
        messages: List[Dict[str, Any]] = [
            m for m in session["messages"] if isinstance(m, dict)
        ]
        if max_messages and max_messages > 0:
            messages = messages[-max_messages:]

        for item in messages:
            bucket["messages"] += 1
            role = str(item.get("role") or "user")
            content = str(item.get("content") or "")
            if not content.strip():
                bucket["skipped"] += 1
                continue
            if not include_noise and _is_noise(role, content):
                bucket["skipped"] += 1
                continue

            mid = str(item.get("mid") or "").strip()
            if mid and archive.has_message(scope, mid):
                bucket["skipped"] += 1
                continue

            if dry_run:
                bucket["written"] += 1
                continue

            ok = archive.append(
                scope,
                role=role,
                name=agent if role == "assistant" else str(item.get("name") or ""),
                content=content,
                ts=item.get("time"),
                mid=mid,
                user_id=str(item.get("user_id") or ""),
            )
            if ok:
                bucket["written"] += 1
            else:
                bucket["skipped"] += 1

        summary["written"] += bucket["written"]
        summary["skipped"] += bucket["skipped"]

    return summary


def format_backfill_summary(summary: Dict[str, Any]) -> str:
    parts = [
        _i18n_t("long_term_memory_b736de04bc", "回灌完成：{0} 个会话文件，新写入 {1} 条，跳过 {2} 条。", (summary.get('files', 0)), (summary.get('written', 0)), (summary.get('skipped', 0)))
    ]
    for scope, info in (summary.get("scopes") or {}).items():
        parts.append(
            f"- {scope}: +{info.get('written', 0)} / {info.get('messages', 0)}"
        )
    return "\n".join(parts)
