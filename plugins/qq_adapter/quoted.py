"""Fetch and normalise the content of a quoted (replied-to) OneBot message.

OneBot v11 only exposes the ``reply`` segment's ``message_id``; the quoted text,
images and files have to be fetched separately. This module mirrors the approach
used by AstrBot's quoted-message parser:

* fetch the referenced message with ``get_msg`` (trying several id params)
* expand merged/forward ("chat record") messages through ``get_forward_msg``,
  including chat records nested inside chat records, bounded by the configured
  recursion depth and fetch count
* flatten all segments into text, image refs and file refs
* resolve bare image/file ids to URLs via ``get_image`` / ``get_file`` /
  ``get_group_file_url`` / ``get_private_file_url``
* optionally download files so the agent's file tools can read them

Everything is best-effort: any failure yields ``None`` (or a partial result)
rather than raising into the event pipeline.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from .i18n import (media_card_named, media_file_named, media_label,
                   media_location_named, media_music_named,
                   media_placeholder, media_share_named, media_video_named,
                   tr)
from .segment import (build_rich_segments, forward_ref, is_forward_segment,
                      is_sticker_image, json_card_text, mface_data,
                      normalize_segments, parse_message, xml_card_text,
                      _extract_multimsg_resid, _extract_multimsg_text)

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_FILES_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "qq_adapter" / "files"

_IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp",
    ".tiff", ".tif", ".svg", ".ico", ".heic", ".heif", ".avif",
}

_SAFE_NAME = re.compile(r"[^\w.\-\u4e00-\u9fff]+")


def _unwrap(payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    data = payload.get("data")
    if isinstance(data, dict):
        return data
    return payload


def _unwrap_data(payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


def _sender_label(sender: Any) -> str:
    if not isinstance(sender, dict):
        return ""
    return str(
        sender.get("card")
        or sender.get("nickname")
        or sender.get("user_id")
        or ""
    )


def _sender_name(sender: Any, user_id: Any, settings: "_Settings") -> str:
    """Display name for a quoted message's author.

    When the author is the bot itself and the chat's configuration profile
    overrides ``bot_name``, that name wins over the platform card/nickname -
    mirroring how @ mentions of the bot are rendered.
    """
    sid = str(user_id or "").strip()
    if not sid and isinstance(sender, dict):
        sid = str(sender.get("user_id") or "").strip()
    if sid and settings.self_name and sid in settings.self_ids:
        return settings.self_name
    return _sender_label(sender)


def _node_sender_name(sender: Any, settings: "_Settings") -> str:
    """Same as :func:`_sender_name`, for merged-forward nodes."""
    return _sender_name(sender, None, settings)


def _normalize_file_like_url(value: str) -> str:
    if "?" not in value and "#" not in value:
        return value
    try:
        return urlsplit(value).path or value
    except Exception:
        return value


def looks_like_image_file_name(name: str) -> bool:
    if not name:
        return False
    ext = Path(_normalize_file_like_url(name.strip().lower())).suffix
    return ext in _IMAGE_EXTENSIONS


def _is_http_url(value: str) -> bool:
    return value.startswith(("http://", "https://"))


def _is_usable_image_ref(value: str) -> bool:
    value = value.strip()
    if not value:
        return False
    if value.startswith(("http://", "https://", "base64://", "data:")):
        return True
    if value.startswith("file://"):
        return True
    return Path(value).is_file()


def _is_http_file_url(value: str) -> bool:
    return bool(value) and value.startswith(("http://", "https://"))


@dataclass
class QuotedFile:
    name: str = field(default_factory=lambda: media_label("file"))
    url: str = ""
    file_id: str = ""
    local_path: str = ""


@dataclass
class QuotedContent:
    reply_id: str = ""
    sender: str = ""
    text: str = ""
    images: List[str] = field(default_factory=list)
    files: List[QuotedFile] = field(default_factory=list)
    has_forward: bool = False
    # Ordered placeholders (image / emoji) matching ``text`` so the adapter can
    # substitute descriptions back in the right order.
    media_seq: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class _Settings:
    enabled: bool = True
    max_component_depth: int = 4
    max_forward_depth: int = 5
    max_forward_fetch: int = 16
    max_images: int = 5
    max_files: int = 5
    max_text_chars: int = 2000
    resolve_images: bool = True
    download_files: bool = True
    max_file_size: int = 20 * 1024 * 1024
    # Not configuration options: the bot's own ids plus the display name its
    # chat profile gives it. Used so quotes / chat records authored by the bot
    # show the profile name instead of the platform nickname.
    self_ids: set = field(default_factory=set)
    self_name: str = ""

    @classmethod
    def from_config(cls, cfg: Optional[Dict[str, Any]], *,
                    self_ids: Any = None,
                    self_name: str = "") -> "_Settings":
        cfg = cfg or {}
        s = cls()
        s.enabled = _as_bool(cfg.get("enabled"), s.enabled)
        s.max_component_depth = _as_int(cfg.get("max_component_depth"), s.max_component_depth)
        s.max_forward_depth = _as_int(cfg.get("max_forward_depth"), s.max_forward_depth)
        s.max_forward_fetch = _as_int(cfg.get("max_forward_fetch"), s.max_forward_fetch)
        s.max_images = _as_int(cfg.get("max_images"), s.max_images)
        s.max_files = _as_int(cfg.get("max_files"), s.max_files)
        s.max_text_chars = _as_int(cfg.get("max_text_chars"), s.max_text_chars)
        s.resolve_images = _as_bool(cfg.get("resolve_images"), s.resolve_images)
        s.download_files = _as_bool(cfg.get("download_files"), s.download_files)
        s.max_file_size = _as_int(cfg.get("max_file_size"), s.max_file_size)
        s.self_ids = _as_id_set(self_ids)
        s.self_name = str(self_name or "").strip()
        return s


def _as_id_set(value: Any) -> set:
    if value is None:
        return set()
    if isinstance(value, (str, int)):
        value = [value]
    try:
        return {str(item).strip() for item in value if str(item).strip()}
    except TypeError:
        return set()


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    if value is None:
        return default
    return default


def _as_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= 0 else default


class _Collector:
    def __init__(self) -> None:
        self.inline: List[str] = []
        self.lines: List[str] = []
        self.images: List[str] = []
        self.media_seq: List[Dict[str, Any]] = []
        self.files: List[QuotedFile] = []
        # Pending merged forwards as ``(forward_id, level)`` pairs, where
        # ``level`` is the nesting depth of that forward's content.
        self.forward_refs: List[tuple] = []
        self.has_forward = False


def _join_lines(lines: List[str]) -> str:
    """Join lines, trimming only *blank* edges (never the indentation).

    ``"\\n".join(lines).strip()`` used to eat the two-space indent of the first
    line of a nested chat record, so chat-record-inside-chat-record content
    looked exactly like top-level content and the model lost the nesting.
    """
    trimmed = list(lines)
    while trimmed and not trimmed[0].strip():
        trimmed.pop(0)
    while trimmed and not trimmed[-1].strip():
        trimmed.pop()
    return "\n".join(trimmed)


def _render(collector: _Collector) -> str:
    text = "".join(collector.inline).strip()
    if collector.lines:
        extra = _join_lines(collector.lines)
        text = f"{text}\n{extra}".strip() if text else extra
    return text


def _scan_segments(segments: List[Dict[str, Any]], collector: _Collector,
                   settings: _Settings, depth: int = 0) -> None:
    if depth > settings.max_component_depth:
        return
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get("type") or "text")
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}

        if seg_type in ("text", "plain"):
            text = data.get("text")
            if isinstance(text, str) and text:
                collector.inline.append(text)
        elif seg_type == "at":
            qq = str(data.get("qq", "")).strip()
            if qq == "all":
                collector.inline.append(tr("qq_at_all", "@全体成员"))
            elif qq:
                name = data.get("name")
                if qq in settings.self_ids and settings.self_name:
                    name = settings.self_name
                collector.inline.append(f"@{name or qq}")
        elif seg_type == "image":
            ref = str(data.get("url") or data.get("file") or data.get("file_id") or "")
            sticker = is_sticker_image(data)
            if ref:
                collector.images.append(ref)
            collector.media_seq.append({
                "kind": "emoji" if sticker else "image",
                "ref": ref,
                "hint": str(data.get("summary") or "").strip(),
            })
            collector.inline.append(media_placeholder("emoji") if sticker
                                 else media_placeholder("image"))
        elif seg_type in ("mface", "emoji"):
            mface = mface_data(data)
            ref = str(mface.get("url") or "")
            if ref:
                collector.images.append(ref)
            name = str(mface.get("summary") or "").strip()
            collector.media_seq.append({
                "kind": "emoji",
                "ref": ref,
                "hint": name,
                "mface": mface,
            })
            collector.inline.append(media_placeholder("emoji"))
        elif seg_type == "file":
            name = str(
                data.get("name")
                or data.get("file_name")
                or data.get("file")
                or media_label("file")
            )
            url = str(data.get("url") or "")
            # LLOneBot stores the display name in ``file`` and the stable UUID
            # in ``file_id``; prefer the UUID so get_group_file_url works.
            file_id = str(data.get("file_id") or data.get("file") or data.get("id") or "")
            collector.files.append(QuotedFile(name=name, url=url, file_id=file_id))
            collector.inline.append(media_file_named(name))
            if looks_like_image_file_name(name):
                candidate = url or file_id
                if candidate:
                    collector.images.append(candidate)
        elif seg_type in ("forward", "forward_msg", "nodes"):
            collector.has_forward = True
            # ``forward_ref`` also understands the ``resid`` field and the
            # ``com.tencent.multimsg`` JSON form, so nested chat records are
            # resolved through the same code path as top-level ones.
            fid = forward_ref(seg)
            level = depth + 1
            if fid and level <= settings.max_forward_depth:
                collector.forward_refs.append((fid, level))
                continue
            nodes = (data.get("content") or data.get("message")
                     or data.get("nodes"))
            mapped = False
            if isinstance(nodes, list):
                line, images, media_seq, files, refs = _scan_forward_nodes(
                    nodes, settings, level)
                _merge(collector, line, images, media_seq, files, refs)
                mapped = bool(line)
            if not mapped:
                # Too deep (or nothing fetchable / inline): keep a marker so the
                # model is told a chat record exists here instead of silently
                # losing the whole node.
                collector.inline.append(media_placeholder("forward"))
        elif seg_type == "video":
            name = str(data.get("file_name") or data.get("name")
                       or data.get("file") or "").strip()
            collector.inline.append(media_video_named(name))
        elif seg_type == "json":
            raw_json = data.get("data")
            resid = _extract_multimsg_resid(raw_json)
            if resid:
                collector.has_forward = True
                collector.forward_refs.append((resid, depth + 1))
            text = _extract_multimsg_text(raw_json)
            if text:
                collector.has_forward = True
                collector.lines.append(text)
            elif not resid:
                # 普通 JSON 卡片（链接分享 / 音乐卡片等）：提取可读摘要，
                # 不能像以前一样静默丢弃。
                summary = json_card_text(raw_json)
                collector.inline.append(media_card_named(summary))
        elif seg_type == "xml":
            collector.inline.append(
                media_card_named(xml_card_text(data.get("data"))))
        elif seg_type == "share":
            collector.inline.append(
                media_share_named(str(data.get("title") or "").strip()))
        elif seg_type == "music":
            collector.inline.append(media_music_named(
                str(data.get("title") or "").strip(),
                str(data.get("artist") or data.get("singer") or "").strip()))
        elif seg_type == "location":
            collector.inline.append(media_location_named(
                str(data.get("title") or "").strip(),
                str(data.get("address") or "").strip()))
        elif seg_type == "reply":
            collector.inline.append(media_placeholder("reply"))
        else:
            collector.inline.append(media_placeholder(seg_type))


def _merge(target: _Collector, line: Optional[str], images: List[str],
           media_seq: List[Dict[str, Any]], files: List[QuotedFile],
           forward_refs: List[tuple]) -> None:
    if line:
        target.lines.append(line)
    target.images.extend(images)
    target.media_seq.extend(media_seq)
    target.files.extend(files)
    target.forward_refs.extend(forward_refs)


def _scan_forward_nodes(
    nodes: List[Any], settings: _Settings, depth: int
) -> tuple[Optional[str], List[str], List[Dict[str, Any]],
           List[QuotedFile], List[tuple]]:
    """Flatten one level of merged-forward nodes.

    ``depth`` is the nesting level of these nodes (1 = top-level chat record).
    Any merged forward found inside is recorded with level ``depth + 1`` so the
    fetch queue can expand it, bounded by ``max_forward_depth``.
    """
    if depth > settings.max_forward_depth:
        return None, [], [], [], []
    indent = "  " * max(depth - 1, 0)
    lines: List[str] = []
    images: List[str] = []
    media_seq: List[Dict[str, Any]] = []
    files: List[QuotedFile] = []
    forward_refs: List[tuple] = []

    for node in nodes:
        if not isinstance(node, dict):
            continue
        sender = node.get("sender") if isinstance(node.get("sender"), dict) else {}
        name = _node_sender_name(sender, settings) or tr("qq_unknown_user", "未知用户")
        raw = node.get("message")
        if raw is None:
            raw = node.get("content")
        if isinstance(raw, (list, str)):
            chain = normalize_segments(raw)
        else:
            chain = []
        sub = _Collector()
        _scan_segments(chain, sub, settings, depth)
        node_text = _render(sub)
        if node_text:
            lines.append(f"{indent}{name}: {node_text}")
        images.extend(sub.images)
        media_seq.extend(sub.media_seq)
        files.extend(sub.files)
        forward_refs.extend(sub.forward_refs)

    return (_join_lines(lines) or None, images, media_seq, files, forward_refs)


async def _call_msg_compat(onebot: Any, action: str, message_id: Any) -> Dict[str, Any]:
    mid = str(message_id).strip()
    if not mid:
        return {}
    variants: List[Dict[str, Any]] = [{"message_id": mid}, {"id": mid}]
    if mid.isdigit():
        int_id = int(mid)
        variants.extend([{"message_id": int_id}, {"id": int_id}])
    for params in variants:
        try:
            resp = await onebot.call_action_async(action, params)
        except Exception:
            continue
        if isinstance(resp, dict):
            return resp
    return {}


async def _try_actions(onebot: Any, actions: List[tuple]) -> Dict[str, Any]:
    for action, params in actions:
        try:
            resp = await onebot.call_action_async(action, params)
        except Exception:
            continue
        if isinstance(resp, dict):
            data = _unwrap_data(resp)
            if data:
                return data
    return {}


async def _resolve_image_ref(onebot: Any, ref: str, group_id: Optional[str],
                             message_type: str) -> str:
    # A direct URL (LLOneBot supplies one for images and market faces) is
    # already usable; calling get_image with a URL is both unnecessary and
    # usually fails because that action expects a file name / id.
    if ref.startswith(("http://", "https://", "data:")):
        return ref
    candidates = [ref]
    base, _, ext = ref.rpartition(".")
    if base and ext.lower() in {e.lstrip(".") for e in _IMAGE_EXTENSIONS} and base not in candidates:
        candidates.append(base)

    actions: List[tuple] = []
    for candidate in candidates:
        actions.extend([
            ("get_image", {"file": candidate}),
            ("get_image", {"file_id": candidate}),
            ("get_image", {"id": candidate}),
            ("get_image", {"image": candidate}),
            ("get_file", {"file_id": candidate}),
            ("get_file", {"file": candidate}),
        ])
    if group_id:
        gid = int(group_id) if str(group_id).isdigit() else group_id
        for candidate in candidates:
            actions.append(("get_group_file_url", {"group_id": gid, "file_id": candidate}))
    for candidate in candidates:
        actions.append(("get_private_file_url", {"file_id": candidate}))

    data = await _try_actions(onebot, actions)
    for key in ("url", "file"):
        value = data.get(key)
        if isinstance(value, str) and _is_usable_image_ref(value):
            return value
    return ref


def _local_file_path(value: str) -> Optional[Path]:
    """Return a readable local path for a plain path / ``file://`` URI."""
    value = (value or "").strip()
    if not value:
        return None
    if value.startswith("file://"):
        value = urlsplit(value).path
    try:
        path = Path(value).expanduser()
    except Exception:
        return None
    return path if path.is_file() else None


async def _resolve_file_url(onebot: Any, file: QuotedFile, group_id: Optional[str],
                            message_type: str) -> str:
    if _is_http_file_url(file.url):
        return file.url
    # LLOneBot's incoming file segment uses a file:// URL when the bot and the
    # adapter share a filesystem; download it directly instead of asking the
    # protocol side for another URL.
    local = _local_file_path(file.url)
    if local is not None:
        return local.as_uri()
    candidates = [file.file_id, file.url, file.name]
    actions: List[tuple] = []
    if group_id:
        gid = int(group_id) if str(group_id).isdigit() else group_id
        for candidate in candidates:
            if candidate:
                actions.append(("get_group_file_url", {"group_id": gid, "file_id": candidate}))
                actions.append(("get_group_file_url", {"group_id": gid, "file": candidate}))
    for candidate in candidates:
        if candidate:
            actions.append(("get_private_file_url", {"file_id": candidate}))
    data = await _try_actions(onebot, actions)
    for key in ("url", "file"):
        value = data.get(key)
        if isinstance(value, str) and _is_http_file_url(value):
            return value
    return ""


def _download_file(url: str, name: str, settings: _Settings) -> str:
    if not url:
        return ""
    safe = _SAFE_NAME.sub("_", Path(name).name).strip("._") or "file"
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
    _FILES_DIR.mkdir(parents=True, exist_ok=True)
    target = _FILES_DIR / f"{digest}_{safe}"
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        local = _local_file_path(url)
        if local is not None:
            if settings.max_file_size > 0 and local.stat().st_size > settings.max_file_size:
                return ""
            shutil.copyfile(local, tmp)
        else:
            import requests
            total = 0
            with requests.get(url, stream=True, timeout=30) as resp:
                resp.raise_for_status()
                with open(tmp, "wb") as fh:
                    for chunk in resp.iter_content(65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if settings.max_file_size > 0 and total > settings.max_file_size:
                            raise ValueError("file exceeds max_file_size")
                        fh.write(chunk)
        tmp.replace(target)
        return str(target)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        return ""


def _dedupe(items: List[str]) -> List[str]:
    seen = set()
    result = []
    for item in items:
        if not item or item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def _forward_nodes_from_payload(payload: Any) -> List[Any]:
    """Extract the node list from a ``get_forward_msg`` response."""
    fwd_data = _unwrap(payload)
    nodes = (
        fwd_data.get("messages")
        or fwd_data.get("message")
        or fwd_data.get("nodes")
        or fwd_data.get("nodeList")
    )
    return nodes if isinstance(nodes, list) else []


# In-flight ``get_forward_msg`` requests, keyed by forward id. Both the model
# text pass and the panel display pass may expand the same chat record for a
# single message; sharing the task keeps that from fetching it twice.
_forward_tasks: Dict[str, "asyncio.Task"] = {}


async def _fetch_forward(onebot: Any, ref: Any) -> Dict[str, Any]:
    key = str(ref or "").strip()
    if not key:
        return {}
    task = _forward_tasks.get(key)
    if task is None:
        task = asyncio.ensure_future(
            _call_msg_compat(onebot, "get_forward_msg", key))
        _forward_tasks[key] = task

        def _cleanup(_task: "asyncio.Task", _key: str = key) -> None:
            if _forward_tasks.get(_key) is task:
                _forward_tasks.pop(_key, None)

        task.add_done_callback(_cleanup)
    try:
        return await asyncio.shield(task)
    except Exception:
        return {}


async def _process_forward_queue(
    onebot: Any,
    collector: _Collector,
    settings: _Settings,
) -> None:
    """Fetch merged forwards (including nested ones) breadth-first.

    ``collector.forward_refs`` holds ``(forward_id, level)`` pairs where
    ``level`` is the nesting depth of that forward's content. Only levels up to
    ``settings.max_forward_depth`` are loaded, and at most
    ``settings.max_forward_fetch`` forwards are fetched in total.
    """
    seen: set = set()
    fetched = 0
    queue = list(collector.forward_refs)
    collector.forward_refs = []
    while queue and fetched < settings.max_forward_fetch:
        fid, level = queue.pop(0)
        if not fid or fid in seen or level > settings.max_forward_depth:
            continue
        seen.add(fid)
        fetched += 1
        nodes = _forward_nodes_from_payload(await _fetch_forward(onebot, fid))
        if not nodes:
            continue
        line, images, media_seq, files, refs = _scan_forward_nodes(
            nodes, settings, level)
        _merge(collector, line, images, media_seq, files, refs)
        queue.extend(refs)


async def _finalize(
    onebot: Any,
    collector: _Collector,
    settings: _Settings,
    *,
    reply_id: str = "",
    sender: str = "",
    group_id: Optional[str] = None,
    message_type: str = "group",
) -> QuotedContent:
    """Resolve collected images/files and build a :class:`QuotedContent`."""
    images: List[str] = []
    if settings.resolve_images:
        for ref in _dedupe(collector.images):
            images.append(await _resolve_image_ref(onebot, ref, group_id, message_type))
    else:
        images = _dedupe(collector.images)
    images = [r for r in images if r]
    if settings.max_images > 0:
        images = images[: settings.max_images]

    files: List[QuotedFile] = []
    seen_files: set = set()
    for item in collector.files:
        key = (item.name, item.url, item.file_id)
        if key in seen_files:
            continue
        seen_files.add(key)
        url = await _resolve_file_url(onebot, item, group_id, message_type)
        local = ""
        if settings.download_files and url:
            try:
                loop = asyncio.get_running_loop()
                local = await loop.run_in_executor(
                    None, _download_file, url, item.name, settings
                )
            except Exception:
                local = ""
        files.append(QuotedFile(name=item.name, url=url, file_id=item.file_id, local_path=local))
        if settings.max_files > 0 and len(files) >= settings.max_files:
            break

    text = _render(collector)
    if settings.max_text_chars > 0 and len(text) > settings.max_text_chars:
        text = text[: settings.max_text_chars] + "…"

    return QuotedContent(
        reply_id=reply_id,
        sender=sender,
        text=text,
        images=images,
        files=files,
        has_forward=collector.has_forward,
        media_seq=[dict(item) for item in collector.media_seq],
    )


async def extract_quoted(
    onebot: Any,
    reply_id: Any,
    *,
    cfg: Optional[Dict[str, Any]] = None,
    group_id: Optional[str] = None,
    message_type: str = "group",
    self_ids: Any = None,
    self_name: str = "",
) -> Optional[QuotedContent]:
    """Fetch the message referenced by ``reply_id`` and flatten its content."""
    settings = _Settings.from_config(cfg, self_ids=self_ids, self_name=self_name)
    rid = str(reply_id or "").strip()
    if not settings.enabled or not rid:
        return None

    payload = await _call_msg_compat(onebot, "get_msg", rid)
    if not payload:
        return None

    data = _unwrap(payload)
    collector = _Collector()
    message = data.get("message")
    if isinstance(message, (list, str)) and message:
        segments = normalize_segments(message)
    else:
        raw = data.get("raw_message")
        segments = normalize_segments(raw) if isinstance(raw, str) else []
    _scan_segments(segments, collector, settings, depth=0)
    await _process_forward_queue(onebot, collector, settings)

    return await _finalize(
        onebot,
        collector,
        settings,
        reply_id=rid,
        sender=_sender_name(data.get("sender"), data.get("user_id"), settings),
        group_id=group_id,
        message_type=message_type,
    )


async def extract_forwards(
    onebot: Any,
    segments: List[Dict[str, Any]],
    *,
    cfg: Optional[Dict[str, Any]] = None,
    group_id: Optional[str] = None,
    message_type: str = "group",
    self_ids: Any = None,
    self_name: str = "",
) -> Optional[QuotedContent]:
    """Expand merged-forward ("chat record") segments embedded in a message.

    A user may send a chat record directly instead of quoting one. Returns
    ``None`` when the message has no forward segment. Nested forwards are
    loaded up to ``max_forward_depth`` levels and images/files are limited by
    ``max_images`` / ``max_files``.
    """
    settings = _Settings.from_config(cfg, self_ids=self_ids, self_name=self_name)
    if not settings.enabled:
        return None

    forward_segments = [seg for seg in (segments or []) if is_forward_segment(seg)]
    if not forward_segments:
        return None

    collector = _Collector()
    for seg in forward_segments:
        _scan_segments([seg], collector, settings, depth=0)
    if not collector.has_forward and not collector.forward_refs:
        return None
    await _process_forward_queue(onebot, collector, settings)

    return await _finalize(
        onebot,
        collector,
        settings,
        group_id=group_id,
        message_type=message_type,
    )


async def _build_rich_nodes(
    onebot: Any,
    nodes: List[Any],
    settings: _Settings,
    depth: int,
    budget: List[int],
    seen: set,
    max_nodes: int,
) -> List[Dict[str, Any]]:
    """Turn raw forward nodes into panel-renderable node dicts."""
    result: List[Dict[str, Any]] = []
    for node in nodes:
        if len(result) >= max_nodes:
            break
        if not isinstance(node, dict):
            continue
        sender = node.get("sender") if isinstance(node.get("sender"), dict) else {}
        name = _node_sender_name(sender, settings) or tr("qq_unknown_user", "未知用户")
        raw = node.get("message")
        if raw is None:
            raw = node.get("content")
        chain = normalize_segments(raw) if isinstance(raw, (list, str)) else []
        rich = build_rich_segments(parse_message(chain))
        rich = await _expand_nested_forwards(
            onebot, rich, settings, depth, budget, seen, max_nodes)
        result.append({
            "name": str(name),
            "user_id": str(sender.get("user_id") or ""),
            "time": node.get("time"),
            "segments": rich,
        })
    return result


async def _expand_nested_forwards(
    onebot: Any,
    rich: List[Dict[str, Any]],
    settings: _Settings,
    depth: int,
    budget: List[int],
    seen: set,
    max_nodes: int,
) -> List[Dict[str, Any]]:
    """Recursively resolve ``forward`` items nested inside forward nodes."""
    limit = settings.max_forward_depth
    if limit and depth >= limit:
        return rich
    for item in rich:
        if not isinstance(item, dict) or item.get("type") != "forward":
            continue
        # Inline content already supplied by the sender: nothing to fetch.
        if item.get("nodes"):
            continue
        ref = str(item.get("id") or "").strip()
        if not ref or ref in seen or budget[0] <= 0:
            # No reference to fetch (or the fetch budget is exhausted): the
            # nested record cannot be resolved here. Mark it so the panel can
            # show an honest "cannot expand" hint instead of an empty card.
            item["unavailable"] = True
            item.setdefault("title", tr("qq_forward_title", "聊天记录"))
            continue
        seen.add(ref)
        budget[0] -= 1
        nodes = _forward_nodes_from_payload(await _fetch_forward(onebot, ref))
        built = await _build_rich_nodes(
            onebot, nodes, settings, depth + 1, budget, seen, max_nodes)
        item.setdefault("title", tr("qq_forward_title", "聊天记录"))
        if built:
            item["nodes"] = built
            item.pop("unavailable", None)
            if not item.get("summary"):
                item["summary"] = tr("qq_forward_summary", "{count} 条消息",
                                     count=len(built))
        else:
            # The protocol side could not download this nested record (e.g. a
            # native QQ chat record with no independently fetchable payload).
            item.pop("nodes", None)
            item["unavailable"] = True
    return rich


async def extract_forwards_rich(
    onebot: Any,
    segments: List[Dict[str, Any]],
    *,
    cfg: Optional[Dict[str, Any]] = None,
    group_id: Optional[str] = None,
    message_type: str = "group",
    max_nodes: int = 200,
    self_ids: Any = None,
    self_name: str = "",
) -> List[Dict[str, Any]]:
    """Fetch merged-forward segments and return structured cards for the panel.

    Each returned item is ``{"type": "forward", "title": "聊天记录",
    "summary": "N 条消息", "nodes": [...]}``. Every node carries its sender,
    timestamp and rich segments (text / image / sticker / face, in the same
    shape as the message's top-level segments). Nested chat records are expanded
    recursively, bounded by the same depth / fetch limits used for the model
    text pass.
    """
    settings = _Settings.from_config(cfg, self_ids=self_ids, self_name=self_name)
    if not settings.enabled:
        return []

    forward_segments = [seg for seg in (segments or []) if is_forward_segment(seg)]
    if not forward_segments:
        return []

    cards: List[Dict[str, Any]] = []
    budget = [max(1, settings.max_forward_fetch)]
    seen: set = set()
    for seg in forward_segments:
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
        inline = data.get("content") or data.get("message") or data.get("nodes")
        nodes: List[Any] = []
        if isinstance(inline, list):
            nodes = inline
        else:
            ref = forward_ref(seg)
            if ref and ref not in seen and budget[0] > 0:
                seen.add(ref)
                budget[0] -= 1
                nodes = _forward_nodes_from_payload(await _fetch_forward(onebot, ref))
        built = await _build_rich_nodes(
            onebot, nodes, settings, 1, budget, seen, max_nodes)
        summary = tr("qq_forward_summary", "{count} 条消息", count=len(built)) if built else str(
            data.get("summary") or "").strip()
        card: Dict[str, Any] = {
            "type": "forward",
            "id": forward_ref(seg),
            "title": str(data.get("title") or tr("qq_forward_title", "聊天记录")),
            "summary": summary,
        }
        if built:
            card["nodes"] = built
        else:
            # Nothing came back (no inline content and the fetch failed).
            # Surface it as unavailable so the panel shows a clear hint.
            card["unavailable"] = True
        cards.append(card)
    return cards

