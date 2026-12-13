"""Read helpers for the QQ panel: chat list, transcripts and status.

Reuses the same on-disk data the adapter writes (``chatlog.py``) plus the legacy
agent session files, so the panel can show every group/private conversation.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src import attachments

from . import chatlog
from . import config as adapter_config
from .i18n import tr
from .segment import clean_media_label

SESSIONS_DIR = chatlog._DATA_DIR / "sessions"
FILES_DIR = chatlog._DATA_DIR / "files"

# Directories the panel may serve media from.
MEDIA_DIRS = [attachments.UPLOADS_DIR, FILES_DIR]
try:  # sticker library is optional but gives emojis their recognised keyword
    from plugins.stickers.config import FILES_DIR as _STICKER_DIR
    MEDIA_DIRS.append(_STICKER_DIR)
except Exception:  # pragma: no cover - stickers plugin absent
    pass

_segment_cache: Dict[str, str] = {}
# Cache of QQ id -> display name, keyed by the chat files' mtimes.
_name_cache: Dict[str, Any] = {"sig": None, "names": {}}
# Per-file member registry cache: path -> (mtime_ns, {name: uid}). Rebuilding the
# whole registry used to re-parse every transcript (several MB) on each render.
_member_cache: Dict[str, Any] = {}
# Enriched chat cache: path -> (signature, chat dict, builder). Rendering a chat
# enriches every segment (sticker lookup, mentions, forwards), which is far too
# expensive to redo on every panel poll when the file did not change.
_chat_cache: Dict[str, Any] = {}
_chat_lock = threading.RLock()
_CHAT_CACHE_MAX = 8

_KEY_RE = re.compile(r"^(group|private):[A-Za-z0-9_.\-]+$")
_AT_TEXT_RE = re.compile(r"@(\d{5,12})")
_GROUP_NAME_RE = re.compile(r"QQ\s*群[「『\"']([^」』\"']+)[」』\"']")


def _parse_key(key: str) -> Dict[str, str]:
    kind, _, target = key.partition(":")
    kind = "group" if kind == "group" else "private"
    return {"key": key, "kind": kind, "target_id": target}


def _load_json(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _names_signature(names: Optional[Dict[str, str]]) -> int:
    if not names:
        return 0
    try:
        return hash(tuple(sorted((str(k), str(v)) for k, v in names.items())))
    except Exception:
        return 0


def _settings_signature(settings: Optional[Dict[str, Any]]) -> Any:
    if not settings:
        return ()
    return (
        bool(settings.get("enabled", True)),
        str(settings.get("bot_nick") or ""),
        tuple(sorted((str(k), str(v))
                     for k, v in (settings.get("personas") or {}).items())),
        tuple(sorted(str(x) for x in (settings.get("self_ids") or ()))),
    )


def _cached_chat(path: Path, names: Optional[Dict[str, str]],
                 settings: Optional[Dict[str, Any]],
                 builder: Callable[[Path, Optional[Dict[str, str]],
                                    Optional[Dict[str, Any]]],
                                   Optional[Dict[str, Any]]]
                 ) -> Optional[Dict[str, Any]]:
    """Build an enriched chat once per (file mtime, names, settings) signature.

    The returned dict is shared with the cache — callers must copy it before
    mutating (``list_chats`` / ``get_chat`` do).
    """
    try:
        stat = path.stat()
        file_sig: Any = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        file_sig = None
    key = str(path)
    sig = (file_sig, _names_signature(names), _settings_signature(settings))
    if file_sig is not None:
        with _chat_lock:
            hit = _chat_cache.get(key)
        if hit is not None and hit[0] == sig:
            return hit[1]
    chat = builder(path, names, settings)
    if chat is not None and file_sig is not None:
        with _chat_lock:
            _chat_cache[key] = (sig, chat)
            while len(_chat_cache) > _CHAT_CACHE_MAX:
                _chat_cache.pop(next(iter(_chat_cache)))
    return chat


def _fallback_name(parsed: Dict[str, str]) -> str:
    if parsed["kind"] == "group":
        return tr("qq_chat_group_fallback", "群 {id}", id=parsed["target_id"])
    return tr("qq_chat_private_fallback", "私聊 {id}", id=parsed["target_id"])


def _global_member_names() -> Dict[str, str]:
    """QQ id -> display name, harvested from every transcript's member registry.

    Each chat file stores ``members`` as ``name -> id`` (written whenever a
    member speaks). Inverting the whole set lets the panel label a mention even
    when the @'d person is only known from another conversation. Cached per file
    by mtime, so a new message only re-reads the transcript that changed.
    """
    try:
        files = sorted(chatlog.CHATS_DIR.glob("*.json"))
    except Exception:
        return {}
    sig_parts: List[Any] = []
    mtimes: Dict[str, int] = {}
    members_by_file: Dict[str, Dict[str, Any]] = {}
    for path in files:
        try:
            mtime = path.stat().st_mtime_ns
        except Exception:
            continue
        mtimes[path.name] = mtime
        sig_parts.append((path.name, mtime))
        cached = _member_cache.get(str(path))
        if cached is not None and cached[0] == mtime:
            members_by_file[path.name] = cached[1]
    sig = tuple(sig_parts)
    if _name_cache.get("sig") == sig and isinstance(_name_cache.get("names"), dict):
        return _name_cache["names"]
    names: Dict[str, str] = {}
    for path in files:
        members = members_by_file.get(path.name)
        if members is None:
            data = _load_json(path)
            raw = data.get("members")
            members = raw if isinstance(raw, dict) else {}
            _member_cache[str(path)] = (mtimes.get(path.name, 0), members)
        for name, uid in members.items():
            uid = str(uid or "").strip()
            name = str(name or "").strip()
            if uid and name:
                names[uid] = name
    _name_cache["sig"] = sig
    _name_cache["names"] = names
    return names


def _mentions_settings() -> Dict[str, Any]:
    """Load the ``mentions`` config so the panel renders the same labels."""
    try:
        cfg = adapter_config.load_config()
    except Exception:
        cfg = {}
    mentions = cfg.get("mentions") or {}
    bot = cfg.get("bot") or {}
    personas: Dict[str, str] = {}
    for key, value in (mentions.get("member_personas") or {}).items():
        skey = str(key).strip()
        sval = str(value).strip()
        if skey and sval:
            personas[skey] = sval
    return {
        "enabled": bool(mentions.get("enabled", True)),
        "personas": personas,
        "self_ids": {str(x).strip() for x in (bot.get("self_ids") or []) if str(x).strip()},
        "bot_nick": str(bot.get("nickname") or "").strip(),
    }


def _profile_bot_name(key: str) -> str:
    """The bot's own display name from the chat's configuration profile.

    Mirrors the adapter: a profile may set ``bot_name`` to rename the bot in
    @ rendering; an empty value keeps the global ``bot.nickname``.
    """
    if not key:
        return ""
    try:
        from src.profiles import get_profile_manager

        profile = get_profile_manager().resolve(f"qq:{key}")
    except Exception:
        return ""
    return str(getattr(profile, "bot_name", "") or "").strip()


def _settings_for_chat(key: str, base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Per-chat mention settings, honouring the profile's bot name."""
    settings = dict(base) if base else _mentions_settings()
    name = _profile_bot_name(key)
    if name:
        settings["bot_nick"] = name
    return settings


def _mention_label(qq: Any, names: Dict[str, str],
                   settings: Dict[str, Any]) -> str:
    """Render one @ target as ``@名称/人格ID(号码)`` (matching the adapter)."""
    uid = str(qq or "").strip()
    if not uid or uid == "all":
        return ""
    name = ""
    if uid in (settings.get("self_ids") or set()):
        name = str(settings.get("bot_nick") or "").strip()
    if not name:
        name = str((names or {}).get(uid) or "").strip()
    persona = str((settings.get("personas") or {}).get(uid) or "").strip()
    if name and persona:
        return f"@{name}/{persona}({uid})"
    if name:
        return f"@{name}({uid})"
    if persona:
        return f"@{persona}({uid})"
    return ""


def _render_text_mentions(text: str, names: Dict[str, str],
                          settings: Dict[str, Any]) -> str:
    """Best-effort upgrade of legacy transcripts that only stored ``@号码``."""
    if not text or not settings or not settings.get("enabled"):
        return text
    return _AT_TEXT_RE.sub(
        lambda m: _mention_label(m.group(1), names, settings) or m.group(0),
        text,
    )


def _resolve_user_id(message: Dict[str, Any], parsed: Dict[str, str],
                     members: Dict[str, str]) -> str:
    """Best-effort sender QQ id for a stored message.

    Newer transcripts carry ``user_id`` directly. Otherwise fall back to the
    per-chat ``members`` registry (display name -> id) and, for private chats,
    to the conversation target itself.
    """
    user_id = str(message.get("user_id") or "").strip()
    if user_id:
        return user_id
    if message.get("role") == "assistant":
        return ""
    name = str(message.get("name") or "").strip()
    if parsed["kind"] == "private":
        return parsed["target_id"]
    if name and name in members:
        return members[name]
    return ""


def find_media(file_name: str) -> Optional[Path]:
    """Resolve a media basename inside the allowed media directories.

    Only a plain file name is accepted (no separators / traversal), keeping the
    panel endpoint from becoming an arbitrary file reader.
    """
    if not file_name:
        return None
    text = str(file_name)
    if text != Path(text).name or "/" in text or "\\" in text:
        return None
    for base in MEDIA_DIRS:
        try:
            path = Path(base) / text
            if path.is_file():
                return path
        except Exception:
            continue
    return None


def _sticker_keyword(file_name: str) -> str:
    """Look up a recognised sticker's keyword by hashing its cached file."""
    if not file_name:
        return ""
    if file_name in _segment_cache:
        return _segment_cache[file_name]
    if len(_segment_cache) > 500:
        _segment_cache.clear()
    keyword = ""
    path = find_media(file_name)
    if path is not None:
        try:
            digest = hashlib.sha1(path.read_bytes()).hexdigest()
            from plugins.stickers import store as sticker_store
            record = sticker_store.get_by_hash(digest)
        except Exception:
            record = None
        if isinstance(record, dict):
            keyword = clean_media_label(record.get("description") or "")
            if not keyword:
                keyword = clean_media_label(record.get("name") or "")
    _segment_cache[file_name] = keyword
    return keyword


def _enrich_segment(segment: Dict[str, Any], names: Optional[Dict[str, str]] = None,
                    settings: Optional[Dict[str, Any]] = None,
                    quotes: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    segment = dict(segment)
    seg_type = segment.get("type")
    if seg_type == "reply":
        # The transcript keeps the quoted message's QQ id and (for messages
        # recorded since the quote card was added) a compact copy of its
        # content. Older transcripts only have the id, so fall back to the
        # message carrying that id inside this same conversation.
        card = segment.get("quote")
        if isinstance(card, dict):
            segment["quote"] = {**card}
        elif quotes:
            known = quotes.get(str(segment.get("id") or "").strip())
            if known:
                segment["quote"] = {**known}
    if seg_type == "at" and settings and settings.get("enabled"):
        label = _mention_label(segment.get("qq"), names or {}, settings)
        if label:
            segment["label"] = label
    if seg_type in ("image", "emoji"):
        # Historical records may carry a raw file name (``raw300.gif``) or a
        # bracketed market-face name as the description; normalise both so the
        # panel never renders ``[表情包: raw300.gif]`` / ``[表情包: [杂鱼]]``.
        desc = clean_media_label(segment.get("desc") or "")
        if not desc:
            desc = _sticker_keyword(str(segment.get("file") or ""))
        if not desc and seg_type == "emoji":
            desc = clean_media_label(segment.get("name") or "")
        if desc:
            segment["desc"] = desc
        else:
            segment.pop("desc", None)
        if seg_type == "emoji":
            segment["name"] = clean_media_label(segment.get("name") or "")
    nodes = segment.get("nodes")
    if seg_type == "forward" and isinstance(nodes, list):
        segment["nodes"] = [
            {
                **node,
                "segments": [
                    _enrich_segment(seg, names, settings, quotes)
                    for seg in (node.get("segments") or []) if isinstance(seg, dict)
                ],
            }
            for node in nodes if isinstance(node, dict)
        ]
    return segment


def _quote_card(message: Dict[str, Any]) -> Dict[str, Any]:
    """Compact quote preview built from a transcript message.

    Mirrors the card the adapter stores when it fetches a quoted message, so
    the panel renders both the same way.
    """
    text = str(message.get("content") or "").strip()
    card: Dict[str, Any] = {
        "id": str(message.get("qq_id") or ""),
        "mid": str(message.get("mid") or ""),
        "sender": str(message.get("name") or ""),
        "text": text[:600] + ("…" if len(text) > 600 else ""),
        "role": str(message.get("role") or ""),
    }
    images: List[str] = []
    for seg in message.get("segments") or []:
        if not isinstance(seg, dict) or seg.get("type") not in ("image", "emoji"):
            continue
        file_name = str(seg.get("file") or "").strip()
        ref = str(seg.get("ref") or "").strip()
        if file_name:
            images.append(file_name)
        elif ref.startswith(("http://", "https://", "data:")):
            images.append(ref)
        if len(images) >= 3:
            break
    if images:
        card["images"] = images
    return card


def _walk_media_segments(segments: List[Any], prefix: tuple = ()) -> Any:
    """Yield ``(path, segment)`` for every image/emoji, including forwards."""
    for index, item in enumerate(segments):
        if not isinstance(item, dict):
            continue
        path = prefix + (index,)
        if item.get("type") in ("image", "emoji"):
            yield path, item
        nodes = item.get("nodes")
        if isinstance(nodes, list):
            for node_index, node in enumerate(nodes):
                if isinstance(node, dict):
                    yield from _walk_media_segments(
                        node.get("segments") or (),
                        path + ("nodes", node_index, "segments"),
                    )


def _materialize_inline_media(key: str, messages: List[Dict[str, Any]],
                              budget: int = 24) -> None:
    """Turn inline ``base64://`` images in a transcript into served files.

    Outbound pictures used to be logged with the OneBot ``base64://`` payload
    as their only reference, which made the chat file megabytes large and left
    the panel unable to show anything. Persisting them once (and patching the
    ``file`` name in) keeps the API payload small and the picture visible.
    """
    if not key or not messages or budget <= 0:
        return
    for message in messages:
        if budget <= 0:
            return
        mid = str(message.get("mid") or "")
        segments = message.get("segments")
        if not mid or not isinstance(segments, list):
            continue
        for path, segment in _walk_media_segments(segments):
            if budget <= 0:
                return
            if segment.get("file"):
                continue
            ref = str(segment.get("ref") or "")
            if not ref.startswith(("base64://", "data:")):
                continue
            budget -= 1
            try:
                saved = attachments.save_ref(ref)
            except Exception:
                saved = None
            if saved is None:
                continue
            name = Path(saved).name
            segment["file"] = name
            segment["ref"] = ""
            try:
                chatlog.update_path(key, mid, ("segments",) + path,
                                    file=name, ref="")
            except Exception:
                pass


def _with_identities(messages: List[Any], parsed: Dict[str, str],
                     members: Dict[str, str], names: Optional[Dict[str, str]] = None,
                     settings: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        item = {**message}
        item["user_id"] = _resolve_user_id(item, parsed, members)
        items.append(item)
    # Index the conversation by both ids so a reply segment can show the
    # message it quotes even when the adapter had not stored a quote card.
    quotes: Dict[str, Dict[str, Any]] = {}
    for item in items:
        card = _quote_card(item)
        if not (card.get("text") or card.get("images")):
            continue
        for ident in (item.get("qq_id"), item.get("mid")):
            ident = str(ident or "").strip()
            if ident:
                quotes.setdefault(ident, card)
    result: List[Dict[str, Any]] = []
    for item in items:
        segments = item.get("segments")
        if isinstance(segments, list):
            item["segments"] = [
                _enrich_segment(seg, names, settings, quotes)
                for seg in segments if isinstance(seg, dict)
            ]
        elif isinstance(item.get("content"), str):
            item["content"] = _render_text_mentions(item["content"], names or {}, settings or {})
        result.append(item)
    return result


def _preview(messages: List[Dict[str, Any]]) -> str:
    for msg in reversed(messages):
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            text = content.strip().replace("\n", " ")
            if text:
                return text[:60] + ("…" if len(text) > 60 else "")
    return ""


def _build_chat_from_log(path: Path, names: Optional[Dict[str, str]] = None,
                         settings: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    data = _load_json(path)
    key = str(data.get("key") or "")
    if not _KEY_RE.match(key):
        return None
    settings = _settings_for_chat(key, settings)
    parsed = _parse_key(key)
    raw_messages = data.get("messages")
    if not isinstance(raw_messages, list):
        raw_messages = []
    members = data.get("members")
    if not isinstance(members, dict):
        members = {}
    members = {str(k): str(v) for k, v in members.items() if v not in (None, "")}
    _materialize_inline_media(key, raw_messages)
    messages = _with_identities(raw_messages, parsed, members, names, settings)
    return {
        **parsed,
        "name": str(data.get("name") or "") or _fallback_name(parsed),
        "message_count": len(messages),
        "updated_at": data.get("updated_at") or "",
        "preview": _preview(messages),
        "messages": messages,
    }


def _chat_from_log(path: Path, names: Optional[Dict[str, str]] = None,
                   settings: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    return _cached_chat(path, names, settings, _build_chat_from_log)


def _build_chat_from_session(path: Path, names: Optional[Dict[str, str]] = None,
                             settings: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    data = _load_json(path)
    key = str(data.get("key") or "")
    if not _KEY_RE.match(key):
        return None
    settings = _settings_for_chat(key, settings)
    parsed = _parse_key(key)
    history = data.get("history")
    if not isinstance(history, list):
        history = []
    messages = [
        {
            "role": "assistant" if m.get("role") == "assistant" else "user",
            "name": "",
            "content": str(m.get("content") or ""),
        }
        for m in history if isinstance(m, dict)
    ]
    name = str(data.get("name") or "")
    if not name and parsed["kind"] == "group":
        for msg in messages:
            match = _GROUP_NAME_RE.search(msg["content"])
            if match:
                name = match.group(1)
                break
    messages = _with_identities(messages, parsed, {}, names, settings)
    return {
        **parsed,
        "name": name or _fallback_name(parsed),
        "message_count": sum(1 for m in messages if m["role"] == "user"),
        "updated_at": data.get("updated_at") or "",
        "preview": _preview(messages),
        "messages": messages,
    }


def _chat_from_session(path: Path, names: Optional[Dict[str, str]] = None,
                       settings: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    return _cached_chat(path, names, settings, _build_chat_from_session)


def _group_registry() -> Dict[str, Dict[str, str]]:
    result: Dict[str, Dict[str, str]] = {}
    for group in chatlog.load_groups():
        if not isinstance(group, dict):
            continue
        gid = group.get("group_id")
        if gid is None:
            continue
        key = f"group:{gid}"
        result[key] = {
            "key": key,
            "kind": "group",
            "target_id": str(gid),
            "name": str(group.get("name") or "") or tr(
                "qq_chat_group_fallback", "群 {id}", id=gid),
        }
    return result


def _collect_chats(extra_names: Optional[Dict[str, str]] = None) -> Dict[str, Dict[str, Any]]:
    chats: Dict[str, Dict[str, Any]] = {}
    names = _global_member_names()
    if extra_names:
        for key, value in extra_names.items():
            key = str(key or "").strip()
            value = str(value or "").strip()
            if key and value:
                names[key] = value
    settings = _mentions_settings()
    if chatlog.CHATS_DIR.is_dir():
        for path in sorted(chatlog.CHATS_DIR.glob("*.json")):
            chat = _chat_from_log(path, names, settings)
            if chat:
                chats[chat["key"]] = chat
    if SESSIONS_DIR.is_dir():
        for path in sorted(SESSIONS_DIR.glob("*.json")):
            chat = _chat_from_session(path, names, settings)
            if chat and chat["key"] not in chats:
                chats[chat["key"]] = chat
    for key, group in _group_registry().items():
        if key not in chats:
            chats[key] = {**group, "message_count": 0, "updated_at": "", "preview": "", "messages": []}
    return chats


def list_chats(extra_names: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    chats = [{k: v for k, v in chat.items() if k != "messages"}
             for chat in _collect_chats(extra_names).values()]
    chats.sort(key=lambda c: c.get("updated_at") or "", reverse=True)
    return chats


def delete_chat(key: str) -> bool:
    """Delete a conversation's transcript and persisted agent history."""
    if not isinstance(key, str) or not _KEY_RE.match(key):
        return False
    removed = chatlog.delete_chat(key)
    session_path = SESSIONS_DIR / f"{key.replace(':', '_').replace('/', '_')}.json"
    if session_path.exists():
        try:
            session_path.unlink()
            removed = True
        except Exception:
            pass
    return removed


def get_chat(key: str, extra_names: Optional[Dict[str, str]] = None) -> Optional[Dict[str, Any]]:
    """Load a single conversation (only that file is read and enriched).

    ``_collect_chats`` used to parse and enrich *every* transcript just to
    return one of them, which is what froze the panel on large chats.
    """
    if not isinstance(key, str) or not _KEY_RE.match(key):
        return None
    names = _global_member_names()
    if extra_names:
        names = dict(names)
        for extra_key, value in extra_names.items():
            extra_key = str(extra_key or "").strip()
            value = str(value or "").strip()
            if extra_key and value:
                names[extra_key] = value
    settings = _mentions_settings()
    safe = key.replace(":", "_").replace("/", "_")
    chat: Optional[Dict[str, Any]] = None
    log_path = chatlog.CHATS_DIR / f"{safe}.json"
    if log_path.is_file():
        chat = _chat_from_log(log_path, names, settings)
    if chat is None:
        session_path = SESSIONS_DIR / f"{safe}.json"
        if session_path.is_file():
            chat = _chat_from_session(session_path, names, settings)
    if chat is None:
        group = _group_registry().get(key)
        if group is not None:
            chat = {**group, "message_count": 0, "updated_at": "",
                    "preview": "", "messages": []}
    if chat is None:
        return None
    return {**chat, "history": list(chat.get("messages") or [])}
