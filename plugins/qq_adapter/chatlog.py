"""Persistent QQ chat transcript log.

The agent only persists a session once it has actually replied. To let the
WebUI show every group/private conversation - including ones the bot never
answered - this module appends every observed inbound/outbound message to a
per-chat JSON file under ``data/plugin_data/qq_adapter/chats/``.

Transcripts are kept in full (no truncation): a conversation is only ever
removed when it is explicitly deleted from the QQ control panel via
:func:`delete_chat`.

It also stores the account's joined-group list (``groups.json``) so groups with
no traffic still appear in the WebUI.
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "qq_adapter"
CHATS_DIR = _DATA_DIR / "chats"
GROUPS_PATH = _DATA_DIR / "groups.json"

_lock = threading.Lock()


def _safe(key: str) -> str:
    return key.replace(":", "_").replace("/", "_")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _load(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _write(path: Path, data: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _chat_path(message_type: str, target_id: Any) -> Path:
    kind = "group" if str(message_type) == "group" else "private"
    return CHATS_DIR / f"{_safe(f'{kind}:{target_id}')}.json"


def record_message(
    message_type: str,
    target_id: Any,
    *,
    role: str,
    content: str,
    name: str = "",
    user_id: Any = "",
    group_name: str = "",
    segments: Optional[List[Dict[str, Any]]] = None,
    message_id: Any = "",
) -> str:
    """Append one message to a chat's transcript (best effort).

    Returns the generated message id (``mid``), which callers can use with
    :func:`update_message` to backfill media files / descriptions once they are
    resolved (the download and vision passes run after the message is logged).

    ``message_id`` is the protocol side's own id (the signed id NapCat/LLOneBot
    reports). It is stored as ``qq_id`` so a later ``reply`` segment can be tied
    to the exact message it quotes, and so the panel can show the real QQ id
    next to the internal ``mid``.
    """
    if target_id is None:
        return ""
    kind = "group" if str(message_type) == "group" else "private"
    key = f"{kind}:{target_id}"
    path = _chat_path(message_type, target_id)
    sender_id = str(user_id) if user_id not in (None, "") else ""
    mid = uuid.uuid4().hex
    with _lock:
        data = _load(path)
        data.update({
            "key": key,
            "kind": kind,
            "target_id": str(target_id),
            "updated_at": _now(),
        })
        if kind == "group" and group_name:
            data["name"] = group_name
        elif kind == "private" and name:
            data.setdefault("name", name)

        # Remember display-name -> QQ-id so older (pre-avatar) messages can
        # still resolve a sender avatar once the member speaks again.
        if role != "assistant" and name and sender_id:
            members = data.get("members")
            if not isinstance(members, dict):
                members = {}
            members[str(name)] = sender_id
            data["members"] = members

        messages = data.get("messages")
        if not isinstance(messages, list):
            messages = []
        message = {
            "role": "assistant" if role == "assistant" else "user",
            "name": "" if role == "assistant" else name,
            "user_id": sender_id,
            "mid": mid,
            "time": _now(),
            "content": str(content),
        }
        quoted_id = str(message_id) if message_id not in (None, "") else ""
        if quoted_id:
            message["qq_id"] = quoted_id
        if segments:
            message["segments"] = segments
        messages.append(message)
        data["messages"] = messages
        _write(path, data)
    return mid


def update_message(key: str, mid: str, **fields: Any) -> bool:
    """Patch fields on a stored message (matched by ``mid``). Best effort."""
    if not key or ":" not in key or not mid:
        return False
    kind, _, target = key.partition(":")
    path = _chat_path(kind, target)
    with _lock:
        if not path.exists():
            return False
        data = _load(path)
        messages = data.get("messages")
        if not isinstance(messages, list):
            return False
        for message in messages:
            if isinstance(message, dict) and str(message.get("mid")) == str(mid):
                message.update(fields)
                _write(path, data)
                return True
    return False


def update_segment(key: str, mid: str, index: int, **fields: Any) -> bool:
    """Patch fields on one rich segment of a message, matched by ``mid``.

    The media-persist and description-backfill passes run independently; doing
    per-index updates (rather than rewriting the whole ``segments`` list) keeps
    them from clobbering each other.
    """
    try:
        index = int(index)
    except (TypeError, ValueError):
        return False
    return update_path(key, mid, ("segments", index), **fields)


def update_path(key: str, mid: str, path: Tuple[Any, ...], **fields: Any) -> bool:
    """Patch fields at an arbitrary location inside a stored message.

    ``path`` is a sequence of dict keys / list indexes rooted at the stored
    message dict, e.g. ``("segments", 0, "nodes", 2, "segments", 1)``. Media
    inside a merged-forward ("chat record") lives in such a nested tree, so
    the top-level :func:`update_segment` cannot reach it; the media-persist and
    description-backfill passes need this to patch those segments without
    rewriting the whole ``segments`` list (which would clobber concurrent
    updates).

    Returns True only when the target exists and is a dict.
    """
    if not key or ":" not in key or not mid or not path:
        return False
    kind, _, target = key.partition(":")
    file_path = _chat_path(kind, target)
    with _lock:
        if not file_path.exists():
            return False
        data = _load(file_path)
        messages = data.get("messages")
        if not isinstance(messages, list):
            return False
        for message in messages:
            if not (isinstance(message, dict) and str(message.get("mid")) == str(mid)):
                continue
            node: Any = message
            for step in path[:-1]:
                if isinstance(step, int) and isinstance(node, list):
                    if not (0 <= step < len(node)):
                        return False
                    node = node[step]
                elif isinstance(node, dict):
                    node = node.get(step)
                else:
                    return False
                if node is None:
                    return False
            last = path[-1]
            if isinstance(last, int) and isinstance(node, list):
                if not (0 <= last < len(node)) or not isinstance(node[last], dict):
                    return False
                node[last].update(fields)
            elif isinstance(node, dict) and isinstance(last, str):
                child = node.get(last)
                if not isinstance(child, dict):
                    return False
                child.update(fields)
            else:
                return False
            _write(file_path, data)
            return True
    return False


def clear_messages(key: str) -> bool:
    """Empty a conversation's transcript, keeping the chat entry itself.

    Used by ``/clear``: the agent's memory and the QQ panel's transcript are two
    different stores, so clearing one used to leave the old conversation fully
    visible in the panel. The chat metadata (kind / target / name / ``members``)
    is deliberately kept, so the chat stays in the panel's list with an empty
    transcript instead of disappearing.

    Returns True when a non-empty transcript was cleared.
    """
    if not key or ":" not in key:
        return False
    kind, _, target = key.partition(":")
    path = _chat_path(kind, target)
    with _lock:
        if not path.exists():
            return False
        data = _load(path)
        messages = data.get("messages")
        if not isinstance(messages, list) or not messages:
            return False
        data["messages"] = []
        data["updated_at"] = _now()
        _write(path, data)
        return True


def delete_chat(key: str) -> bool:
    """Remove a conversation's transcript file. Returns True if deleted."""
    if not key or ":" not in key:
        return False
    kind, _, target = key.partition(":")
    path = _chat_path(kind, target)
    with _lock:
        if path.exists():
            try:
                path.unlink()
                return True
            except Exception:
                return False
    return False


def set_group_name(group_id: Any, name: str) -> None:
    """Backfill the display name on an existing group chat file."""
    if not group_id or not name:
        return
    path = _chat_path("group", group_id)
    if not path.exists():
        return
    with _lock:
        data = _load(path)
        if data:
            data["name"] = name
            _write(path, data)


def record_groups(groups: List[Dict[str, Any]]) -> None:
    """Persist the account's joined-group list (id + name)."""
    cleaned: List[Dict[str, str]] = []
    for group in groups or []:
        if not isinstance(group, dict):
            continue
        gid = group.get("group_id")
        if gid is None:
            continue
        cleaned.append({
            "group_id": str(gid),
            "name": str(group.get("group_name") or ""),
        })
    _write(GROUPS_PATH, {"updated_at": _now(), "groups": cleaned})


def load_groups() -> List[Dict[str, str]]:
    data = _load(GROUPS_PATH)
    groups = data.get("groups")
    return groups if isinstance(groups, list) else []
