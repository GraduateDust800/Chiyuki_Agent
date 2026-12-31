"""OneBot v11 message segment parsing and generation.

OneBot v11 represents a message either as a CQ-code string
(``[CQ:at,qq=123] hi``) or as an array of typed segments
(``[{"type": "at", "data": {"qq": "123"}}]``). Both forms are handled here so
the rest of the adapter only deals with :class:`ParsedMessage`.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Union

from .directives import ATOM_OPEN, INLINE_ATOM_RE, clean_atom_markers
from .i18n import (media_card_named, media_dice, media_file_named,
                   media_label, media_location_named, media_music_named,
                   media_placeholder, media_share_named, media_video_named,
                   tr)

_CQ_PATTERN = re.compile(r"\[CQ:([a-zA-Z0-9_]+)((?:,[^\]]*)?)\]")

# Image file extensions that always mean "animated / sticker" content.
_ANIMATED_IMAGE_EXTENSIONS = {".gif", ".apng"}
# ``summary`` hints that mark an image segment as a sticker / emoji.
_STICKER_SUMMARY_HINTS = (_i18n_t("qq_adapter_cd7324c830", "动画表情"), _i18n_t("qq_adapter_54c08d6f33", "表情包"), _i18n_t("qq_adapter_fecd664062", "表情"))

# Some OneBot implementations put the *file name* where a human readable name
# belongs (``summary: "raw300.gif"``). Such labels are worse than none: the
# model ends up reading ``[表情包：raw300.gif]``, which says nothing about the
# picture. Everything that looks like a file / path / URL is filtered out.
_MEDIA_FILE_RE = re.compile(
    r"^[^/\\\s]+\.(?:gif|apng|png|jpe?g|webp|bmp|avif"
    r"|mp4|mov|webm|amr|silk|wav|mp3|flac|ogg|m4a)$",
    re.IGNORECASE,
)
_MEDIA_URL_RE = re.compile(r"^(?:https?://|file://|data:)", re.IGNORECASE)

# Labels that describe the *kind* of media rather than its content: they add
# nothing after ``[表情包：…]`` and only make the marker look broken.
_GENERIC_MEDIA_LABELS = {
    "表情", "表情包", "动画表情", "图片", "动图", "贴图",
    "sticker", "stickers", "emoji", "emoticon", "image", "picture", "gif",
}


_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_MEDIA_EXT_RE = re.compile(
    r"\.(?:gif|apng|png|jpe?g|webp|bmp|avif|mp4|mov|webm"
    r"|amr|silk|wav|mp3|flac|ogg|m4a)$",
    re.IGNORECASE,
)


def looks_like_media_file(text: str) -> bool:
    """Whether *text* is a bare file name / path / URL rather than a label.

    This guard exists to drop ``raw300.gif`` / URL-ish *labels*, but it used to
    be applied to full prose as well: any vision description containing a slash
    (``浏览器/顶部栏``) was rejected as a "path", so a perfectly good 描述 was
    thrown away and the model kept seeing a bare ``[图片]``. Prose is excluded
    first; only short, single-token values can be file names.
    """
    value = str(text or "").strip()
    if not value:
        return False
    if _MEDIA_URL_RE.match(value):
        return True
    if re.search(r"\s", value):
        # A multi-word value is a human-readable label, unless it is a short
        # file name at the end of it (``屏幕截图 2026-11-15.png``).
        return len(value) <= 80 and bool(_MEDIA_EXT_RE.search(value))
    base = value.split("?")[0].split("#")[0].strip()
    # A slash only means "path" for latin-ish tokens. Chinese labels such as
    # ``屏幕/桌面截图`` stay readable labels instead of being discarded.
    if not _CJK_RE.search(base) and ("/" in base or "\\" in base):
        return True
    return bool(_MEDIA_FILE_RE.match(base))


def clean_media_label(text: str) -> str:
    """Normalise a sticker / image label for the model and the transcript.

    * bare file names, paths and URLs are rejected (returns ``""``) - they say
      nothing about the picture;
    * QQ market-face summaries arrive wrapped in brackets (``[杂鱼]``), which
      used to render as ``[表情包: [杂鱼]]``; the wrapper is stripped;
    * whitespace is collapsed so the marker never spans several lines.
    """
    value = str(text or "").strip()
    if not value:
        return ""
    if looks_like_media_file(value):
        return ""
    # Strip one or more ``[...]`` / ``【...】`` wrappers around the whole label.
    for _ in range(3):
        stripped = value.strip()
        if len(stripped) >= 2 and (
            (stripped[0] == "[" and stripped[-1] == "]")
            or (stripped[0] == "【" and stripped[-1] == "】")
        ):
            value = stripped[1:-1]
        else:
            break
    value = " ".join(value.split())
    if not value or looks_like_media_file(value):
        return ""
    if value.lower() in _GENERIC_MEDIA_LABELS:
        return ""
    return value

def _cq_unescape(value: str) -> str:
    return (
        value.replace("&#91;", "[")
        .replace("&#93;", "]")
        .replace("&#44;", ",")
        .replace("&amp;", "&")
    )


def _cq_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("[", "&#91;")
        .replace("]", "&#93;")
        .replace(",", "&#44;")
    )


def parse_cq_string(raw: str) -> List[Dict[str, Any]]:
    """Parse a CQ-code string into a list of segment dicts."""
    segments: List[Dict[str, Any]] = []
    pos = 0
    for match in _CQ_PATTERN.finditer(raw):
        if match.start() > pos:
            text = raw[pos:match.start()]
            if text:
                segments.append({"type": "text", "data": {"text": text}})
        seg_type = match.group(1)
        data: Dict[str, Any] = {}
        params = match.group(2) or ""
        for pair in params.lstrip(",").split(","):
            if not pair or "=" not in pair:
                continue
            key, _, value = pair.partition("=")
            data[key.strip()] = _cq_unescape(value.strip())
        segments.append({"type": seg_type, "data": data})
        pos = match.end()
    if pos < len(raw):
        tail = raw[pos:]
        if tail:
            segments.append({"type": "text", "data": {"text": tail}})
    return segments


def _normalize_segment(item: Any) -> Optional[Dict[str, Any]]:
    """Normalise one segment, preserving implementation-specific aliases.

    OneBot implementations disagree on a few field names. LLOneBot, for
    example, sends an image's sticker flag as ``subType`` (CamelCase) while
    NapCat and the OneBot v11 spec use ``sub_type``. We keep the canonical
    snake_case key so the rest of the adapter only has one spelling to read,
    while leaving the original field untouched for callers that need it.
    """
    if isinstance(item, str):
        return {"type": "text", "data": {"text": item}}
    if not isinstance(item, dict):
        return None
    seg_type = str(item.get("type") or "text")
    raw_data = item.get("data")
    data: Dict[str, Any] = dict(raw_data) if isinstance(raw_data, dict) else {}

    if seg_type == "image":
        if data.get("sub_type") in (None, "") and data.get("subType") not in (None, ""):
            data["sub_type"] = data.get("subType")
        if data.get("sub_type") in (None, "") and data.get("pic_sub_type") not in (None, ""):
            data["sub_type"] = data.get("pic_sub_type")
        if data.get("sub_type") in (None, "") and data.get("picSubType") not in (None, ""):
            data["sub_type"] = data.get("picSubType")
    elif seg_type in ("mface", "emoji"):
        if data.get("emoji_package_id") in (None, "") and data.get("emojiPackageId") not in (None, ""):
            data["emoji_package_id"] = data.get("emojiPackageId")
        if data.get("emoji_id") in (None, "") and data.get("emojiId") not in (None, ""):
            data["emoji_id"] = data.get("emojiId")
    elif seg_type == "face":
        if data.get("id") in (None, "") and data.get("face_id") not in (None, ""):
            data["id"] = data.get("face_id")
        if data.get("sub_type") in (None, "") and data.get("face_type") not in (None, ""):
            data["sub_type"] = data.get("face_type")

    return {"type": seg_type, "data": data}


def normalize_segments(raw_message: Any) -> List[Dict[str, Any]]:
    """Return a normalised segment list from an array or a CQ-code string."""
    if raw_message is None:
        return []
    if isinstance(raw_message, str):
        items: List[Any] = list(parse_cq_string(raw_message))
    elif isinstance(raw_message, list):
        items = raw_message
    else:
        return []
    result: List[Dict[str, Any]] = []
    for item in items:
        normalized = _normalize_segment(item)
        if normalized is not None:
            result.append(normalized)
    return result


_FORWARD_SEG_TYPES = ("forward", "forward_msg", "nodes")


def _parse_multimsg(raw_json: Any) -> Dict[str, Any]:
    """Parse a ``com.tencent.multimsg`` JSON segment payload (best effort)."""
    if not isinstance(raw_json, str) or not raw_json.strip():
        return {}
    try:
        parsed = json.loads(raw_json.replace("&#44;", ","))
    except Exception:
        return {}
    if not isinstance(parsed, dict) or parsed.get("app") != "com.tencent.multimsg":
        return {}
    return parsed


def _multimsg_is_forward(parsed: Dict[str, Any]) -> bool:
    config = parsed.get("config")
    return isinstance(config, dict) and config.get("forward") == 1


def _extract_multimsg_resid(raw_json: Any) -> str:
    """Return the ``resid`` used to fetch a JSON chat record via get_forward_msg."""
    parsed = _parse_multimsg(raw_json)
    if not parsed or not _multimsg_is_forward(parsed):
        return ""
    meta = parsed.get("meta")
    candidates: List[Any] = []
    if isinstance(meta, dict):
        candidates.append(meta.get("resid"))
        detail = meta.get("detail")
        if isinstance(detail, dict):
            candidates.append(detail.get("resid"))
    for cand in candidates:
        if isinstance(cand, (str, int)) and str(cand).strip():
            return str(cand).strip()
    return ""


def _extract_multimsg_text(raw_json: Any) -> str:
    parsed = _parse_multimsg(raw_json)
    if not parsed or not _multimsg_is_forward(parsed):
        return ""
    meta = parsed.get("meta")
    detail = meta.get("detail") if isinstance(meta, dict) else None
    news = detail.get("news") if isinstance(detail, dict) else None
    if not isinstance(news, list):
        return ""
    texts: List[str] = []
    for item in news:
        if not isinstance(item, dict):
            continue
        content = item.get("text")
        if not isinstance(content, str):
            continue
        cleaned = content.strip().replace(media_placeholder("image"), "").strip()
        if cleaned:
            texts.append(cleaned)
    return "\n".join(texts).strip()


def forward_ref(seg: Any) -> str:
    """Return the fetch id for a merged-forward segment, or ``""``.

    Handles the explicit ``forward`` / ``forward_msg`` / ``nodes`` segment types
    as well as the ``json`` ``com.tencent.multimsg`` form.
    """
    if not isinstance(seg, dict):
        return ""
    seg_type = str(seg.get("type"))
    data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
    if seg_type in _FORWARD_SEG_TYPES:
        ref = data.get("id") or data.get("message_id") or data.get("resid")
        if isinstance(ref, (str, int)) and str(ref).strip():
            return str(ref).strip()
        return ""
    if seg_type == "json":
        return _extract_multimsg_resid(data.get("data"))
    return ""


def is_forward_segment(seg: Any) -> bool:
    """Whether a message segment carries a merged forward ("chat record")."""
    if not isinstance(seg, dict):
        return False
    seg_type = str(seg.get("type"))
    if seg_type in _FORWARD_SEG_TYPES:
        return True
    if seg_type == "json":
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
        return bool(_extract_multimsg_resid(data.get("data")))
    return False


_XML_CDATA_RE = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)


def _xml_tag_text(raw: str, tag: str) -> str:
    """First ``<tag>…</tag>`` value of an XML card, CDATA unwrapped."""
    match = re.search(rf"<{tag}(?:\s[^>]*)?>(.*?)</{tag}>", raw, re.S | re.I)
    if not match:
        return ""
    value = _XML_CDATA_RE.sub(r"\1", match.group(1)).strip()
    return value[:120]


def json_card_text(raw: Any) -> str:
    """Readable summary of a QQ JSON card (app message), MaiBot style.

    QQ JSON cards come in many shapes — ``com.tencent.structmsg`` link
    shares, ``com.tencent.music`` music cards, mini-program cards. MaiBot
    reads ``prompt`` / ``text``; we additionally walk the common ``meta.*``
    blocks so a card without a prompt still yields its title / desc / url.
    The result feeds the ``[卡片：…]`` marker shown to the model.
    """
    if isinstance(raw, dict):
        parsed = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw.replace("&#44;", ","))
        except Exception:
            return ""
    else:
        return ""
    if not isinstance(parsed, dict):
        return ""
    pieces: List[str] = []
    for key in ("prompt", "text", "title", "desc"):
        value = str(parsed.get(key) or "").strip()
        if value and value not in pieces:
            pieces.append(value)
    meta = parsed.get("meta")
    title = desc = url = ""
    if isinstance(meta, dict):
        for block in meta.values():
            if not isinstance(block, dict):
                continue
            title = title or str(block.get("title") or "").strip()
            desc = desc or str(block.get("desc") or block.get("subtitle") or "").strip()
            url = url or str(block.get("jumpUrl") or block.get("url") or "").strip()
    for value in (title, desc, url):
        value = value.strip()
        if value and value not in pieces:
            pieces.append(value)
    text = "；".join(pieces).strip()
    return text[:200]


def xml_card_text(raw: Any) -> str:
    """Readable summary of a QQ XML card (legacy app message)."""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    pieces: List[str] = []
    for tag in ("title", "sourceName", "summary", "desc", "url", "jumpUrl"):
        value = _xml_tag_text(raw, tag)
        if value and value not in pieces:
            pieces.append(value)
    return "；".join(pieces).strip()[:200]


@dataclass
class ParsedMessage:
    """Flattened view of an incoming OneBot message.

    ``images`` holds ordinary pictures, ``emojis`` holds animated / sticker
    (表情包) references, ``files`` holds file attachments and ``face_ids`` holds
    QQ system-face ids. ``mfaces`` keeps the extra ``emoji_id`` /
    ``emoji_package_id`` / ``key`` metadata LLOneBot/NapCat send with market
    faces, so the original 商城表情 can be sent back without re-uploading it as
    an ordinary image. Keeping them apart lets plugins treat stickers and
    normal photos differently.
    """

    segments: List[Dict[str, Any]] = field(default_factory=list)
    text: str = ""
    at_ids: List[str] = field(default_factory=list)
    images: List[str] = field(default_factory=list)
    emojis: List[str] = field(default_factory=list)
    mfaces: List[Dict[str, Any]] = field(default_factory=list)
    files: List[Dict[str, Any]] = field(default_factory=list)
    # 语音（record）段：{"ref": url/file, "seconds": int, "file": file_id}
    # ``local_path`` 是适配器实际缓存到本机后的绝对路径；``path`` 则可能是
    # NapCat/LLOneBot 所在容器里的路径，二者不能混用。
    records: List[Dict[str, Any]] = field(default_factory=list)
    # 视频（video）段：{"ref", "name", "file_id", "size", "seconds",
    # "url", "path", "local_path"}
    videos: List[Dict[str, Any]] = field(default_factory=list)
    # 结构化卡片（json / xml / share / music / location / contact / markdown）
    cards: List[Dict[str, Any]] = field(default_factory=list)
    reply_id: Optional[str] = None
    face_ids: List[str] = field(default_factory=list)
    has_media: bool = False
    # Ordered ``[图片]`` / ``[表情包]`` markers with the ref they correspond to,
    # so descriptions can be substituted back in document order.
    media_seq: List[Dict[str, Any]] = field(default_factory=list)

    def is_at(self, qq: Optional[str]) -> bool:
        if not qq:
            return False
        return str(qq) in self.at_ids

    def command_text(self) -> str:
        """Return the text used to detect a command.

        Unlike :attr:`text` this never contains the synthetic decorations the
        flattening pass adds for non-text segments: an ``at`` segment inserts a
        literal ``@<qq>`` and a ``reply`` segment inserts ``[回复]``. As a
        result ``@bot /help`` flattened to ``"@123 /help"`` and a reply-with
        ``/help`` became ``"[回复]/help"`` - neither starts with the ``/``
        prefix, so such commands were never recognised.

        Here ``at`` / ``reply`` segments are dropped and only the *leading run*
        of real text parts is kept: iteration stops at the first media / card
        segment. So ``@bot /help`` becomes ``"/help"``, a reply-with ``/help``
        becomes ``"/help"``, and ``@bot /help`` followed by an image still
        becomes ``"/help"`` (the attachment cannot corrupt the command body),
        while an image *before* the text yields ``""`` and is not a command.
        """
        parts: List[str] = []
        for seg in self.segments:
            seg_type = str(seg.get("type") or "text")
            if seg_type in ("at", "reply"):
                continue
            if seg_type != "text":
                break
            parts.append(str((seg.get("data") or {}).get("text", "")))
        return "".join(parts).strip()


def _file_suffix(value: str) -> str:
    name = (value or "").split("?")[0].split("#")[0]
    index = name.rfind(".")
    return name[index:].lower() if index >= 0 else ""


def mface_data(data: Dict[str, Any]) -> Dict[str, Any]:
    """Extract the fields needed to re-send a market face / 商城表情.

    LLOneBot emits ``mface`` with ``summary``, ``url``, ``emoji_id``,
    ``emoji_package_id`` and ``key``. NapCat uses the same names but may omit
    ``url``. Returning a stable dict lets the panel keep the metadata and lets
    :meth:`QQAdapter.send_mface` rebuild the original segment.
    """
    if not isinstance(data, dict):
        return {"emoji_id": "", "emoji_package_id": None, "key": "",
                "summary": "", "url": ""}
    package = data.get("emoji_package_id")
    if package in (None, ""):
        package = data.get("emojiPackageId")
    return {
        "emoji_id": str(data.get("emoji_id") or data.get("emojiId") or ""),
        "emoji_package_id": package,
        "key": str(data.get("key") or ""),
        "summary": str(data.get("summary") or data.get("name")
                       or data.get("face_name") or ""),
        "url": str(data.get("url") or data.get("file") or ""),
    }


def is_sticker_image(data: Dict[str, Any]) -> bool:
    """Decide whether an ``image`` segment is actually a sticker / 动画表情.

    QQ clients mark stickers with ``sub_type == 1``; LLOneBot spells the same
    flag ``subType``. Some implementations also add a ``summary`` such as
    ``[动画表情]`` or serve a ``.gif`` / ``.apng``. Ordinary photos must NOT be
    classified as stickers.
    """
    if not isinstance(data, dict):
        return False
    sub_type = data.get("sub_type")
    if sub_type in (None, ""):
        sub_type = data.get("subType")
    if sub_type in (None, ""):
        sub_type = data.get("pic_sub_type", data.get("picSubType"))
    try:
        if int(str(sub_type).strip()) == 1:
            return True
    except (TypeError, ValueError):
        pass
    if data.get("emoji_id") or data.get("emoji_package_id"):
        return True
    summary = str(data.get("summary", "") or "")
    if any(hint in summary for hint in _STICKER_SUMMARY_HINTS):
        return True
    for key in ("file", "file_id", "url", "path"):
        if _file_suffix(str(data.get(key, ""))) in _ANIMATED_IMAGE_EXTENSIONS:
            return True
    return False


def _as_size(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def parse_message(raw_message: Any, self_id: Optional[str] = None,
                  *, at_resolver: Optional[Any] = None) -> ParsedMessage:
    """Flatten an OneBot message into text plus useful metadata.

    ``at_resolver`` is an optional callable ``(qq: str) -> Optional[str]`` used
    to render an ``at`` segment as readable text instead of the bare ``@<qq>``.
    When it returns a string that string is used verbatim (e.g.
    ``"@名称/人格ID(123456)"``); when it returns a falsy value the adapter falls
    back to the plain ``@<qq>`` form.
    """
    segments = normalize_segments(raw_message)
    parsed = ParsedMessage(segments=segments)

    text_parts: List[str] = []
    for seg in segments:
        seg_type = seg.get("type", "text")
        data = seg.get("data") or {}
        if seg_type == "text":
            text_parts.append(str(data.get("text", "")))
        elif seg_type == "at":
            qq = str(data.get("qq", "")).strip()
            if qq and qq != "all":
                parsed.at_ids.append(qq)
                rendered = None
                if at_resolver is not None:
                    try:
                        rendered = at_resolver(qq)
                    except Exception:
                        rendered = None
                # LLOneBot includes the target's display name on the at
                # segment; use it when our own cache/resolver has nothing.
                fallback_name = str(data.get("name") or "").strip()
                text_parts.append(
                    rendered if rendered else
                    (f"@{fallback_name}" if fallback_name else f"@{qq}")
                )
            elif qq == "all":
                parsed.at_ids.append("all")
                text_parts.append(tr("qq_at_all", "@全体成员"))
        elif seg_type == "reply":
            rid = data.get("id")
            if rid is not None:
                parsed.reply_id = str(rid)
            text_parts.append(media_placeholder("reply"))
        elif seg_type == "image":
            ref = data.get("url") or data.get("file") or data.get("file_id") or ""
            sticker = is_sticker_image(data)
            if ref:
                if sticker:
                    parsed.emojis.append(str(ref))
                else:
                    parsed.images.append(str(ref))
            # Some NapCat versions report a market face as an image segment
            # carrying emoji_id / emoji_package_id instead of type=mface.
            if sticker and (data.get("emoji_id") or data.get("emoji_package_id")):
                parsed.mfaces.append(mface_data(data))
            parsed.has_media = True
            text_parts.append(media_placeholder("emoji") if sticker
                              else media_placeholder("image"))
        elif seg_type in ("mface", "emoji"):
            mface = mface_data(data)
            ref = (mface.get("url") or data.get("file_id")
                   or data.get("id") or "")
            if ref:
                parsed.emojis.append(str(ref))
            if mface.get("emoji_id") or mface.get("key") or mface.get("summary"):
                parsed.mfaces.append(mface)
            parsed.has_media = True
            text_parts.append(media_placeholder("emoji"))
        elif seg_type == "face":
            fid = str(data.get("id", ""))
            if fid:
                parsed.face_ids.append(fid)
            parsed.has_media = True
            text_parts.append(media_placeholder("face"))
        elif seg_type in ("dice", "rps"):
            result = data.get("result")
            text_parts.append(media_dice(seg_type, result))
            parsed.has_media = True
        elif seg_type == "file":
            name = str(
                data.get("name") or data.get("file_name")
                or data.get("file") or media_label("file")
            )
            parsed.files.append({
                "name": name,
                "url": str(data.get("url") or ""),
                # LLOneBot puts the real UUID in ``file_id`` and the display
                # name in ``file``; NapCat often only has ``file``. Prefer the
                # explicit id so get_file / get_group_file_url get a stable key.
                "file_id": str(data.get("file_id") or data.get("file")
                               or data.get("id") or ""),
                "size": _as_size(data.get("file_size") or data.get("size")),
            })
            parsed.has_media = True
            text_parts.append(media_file_named(name))
        elif seg_type in ("record", "voice"):
            ref = str(data.get("url") or data.get("path") or data.get("file")
                      or data.get("file_id") or "")
            file_id = str(data.get("file") or data.get("file_id") or data.get("id") or "")
            seconds = data.get("seconds")
            if seconds is None:
                seconds = data.get("duration")
            parsed.records.append({
                "ref": ref,
                "file": file_id,
                # Keep every identifier the various OneBot implementations use
                # (NapCat: file/path, SnowLuma: file/url, others: file_id/id) so
                # the adapter can resolve a download source through get_record.
                "url": str(data.get("url") or ""),
                "path": str(data.get("path") or ""),
                "file_id": str(data.get("file_id") or ""),
                "id": str(data.get("id") or ""),
                "seconds": _as_size(seconds),
                # Filled by the adapter after the media has really been saved
                # on this machine. Never infer it from the OneBot-side path.
                "local_path": "",
            })
            parsed.has_media = True
            text_parts.append(media_placeholder("voice"))
        elif seg_type == "video":
            ref = str(data.get("url") or data.get("path") or data.get("file")
                      or data.get("file_id") or "")
            name = str(data.get("file_name") or data.get("name")
                       or data.get("file") or "").strip()
            seconds = data.get("seconds")
            if seconds is None:
                seconds = data.get("duration")
            parsed.videos.append({
                "ref": ref,
                "name": name,
                "file_id": str(data.get("file_id") or data.get("file") or ""),
                "size": _as_size(data.get("file_size") or data.get("size")),
                "seconds": _as_size(seconds),
                "url": str(data.get("url") or ""),
                "path": str(data.get("path") or ""),
                "local_path": "",
            })
            parsed.has_media = True
            text_parts.append(media_video_named(name))
        elif seg_type == "json":
            if is_forward_segment(seg):
                text_parts.append(media_placeholder("forward"))
            else:
                summary = json_card_text(data.get("data"))
                parsed.cards.append({
                    "kind": "json",
                    "text": summary,
                    "raw": str(data.get("data") or ""),
                })
                parsed.has_media = True
                text_parts.append(media_card_named(summary))
        elif seg_type == "xml":
            summary = xml_card_text(data.get("data"))
            parsed.cards.append({
                "kind": "xml",
                "text": summary,
                "raw": str(data.get("data") or ""),
            })
            parsed.has_media = True
            text_parts.append(media_card_named(summary))
        elif seg_type == "share":
            title = str(data.get("title") or "").strip()
            parsed.cards.append({
                "kind": "share",
                "title": title,
                "url": str(data.get("url") or "").strip(),
                "content": str(data.get("content") or "").strip(),
                "image": str(data.get("image") or "").strip(),
            })
            parsed.has_media = True
            text_parts.append(media_share_named(title))
        elif seg_type == "music":
            title = str(data.get("title") or "").strip()
            artist = str(data.get("artist") or data.get("singer") or "").strip()
            parsed.cards.append({
                "kind": "music",
                "title": title,
                "artist": artist,
                "url": str(data.get("jump_url") or data.get("url") or "").strip(),
                "music_url": str(data.get("music_url") or "").strip(),
                "pic": str(data.get("pic") or data.get("image") or "").strip(),
                "type": str(data.get("type") or "").strip(),
            })
            parsed.has_media = True
            text_parts.append(media_music_named(title, artist))
        elif seg_type == "location":
            title = str(data.get("title") or "").strip()
            address = str(data.get("address") or "").strip()
            parsed.cards.append({
                "kind": "location",
                "title": title,
                "address": address,
                "lat": str(data.get("lat") or "").strip(),
                "lon": str(data.get("lon") or "").strip(),
            })
            parsed.has_media = True
            text_parts.append(media_location_named(title, address))
        elif seg_type == "contact":
            parsed.cards.append({
                "kind": "contact",
                "contact_type": str(data.get("type") or "").strip(),
                "id": str(data.get("qq") or data.get("group_id")
                          or data.get("id") or "").strip(),
            })
            parsed.has_media = True
            text_parts.append(media_placeholder("contact"))
        elif seg_type == "cardimage":
            # 合并大图：按普通图片处理（ref 优先 url）。
            ref = data.get("url") or data.get("file") or ""
            if ref:
                parsed.images.append(str(ref))
            parsed.has_media = True
            text_parts.append(media_placeholder("image"))
        elif seg_type == "markdown":
            content = str(data.get("content") or "").strip()
            parsed.cards.append({"kind": "markdown", "text": content})
            parsed.has_media = True
            text_parts.append(content if content
                              else media_placeholder("markdown"))
        elif seg_type == "tts":
            text = str(data.get("text") or "").strip()
            parsed.has_media = True
            text_parts.append(text if text else media_placeholder("voice"))
        elif seg_type == "node":
            # 单个转发节点单独到达时按合并转发占位处理。
            text_parts.append(media_placeholder("forward"))
        else:
            if seg_type not in ("text",):
                parsed.has_media = True
            text_parts.append(media_placeholder(seg_type))

    parsed.text = "".join(text_parts).strip()
    parsed.media_seq = annotation_sequence(parsed)
    return parsed


def annotation_sequence(parsed: ParsedMessage) -> List[Dict[str, Any]]:
    """Ordered media placeholders (``[图片]`` / ``[表情包]``) for annotation."""
    seq: List[Dict[str, Any]] = []
    for seg in parsed.segments:
        seg_type = str(seg.get("type") or "text")
        data = seg.get("data") or {}
        if seg_type == "image":
            ref = data.get("url") or data.get("file") or data.get("file_id") or ""
            if is_sticker_image(data):
                hint = str(data.get("summary") or "").strip()
                item: Dict[str, Any] = {"kind": "emoji", "ref": str(ref),
                                        "hint": hint}
                if data.get("emoji_id") or data.get("emoji_package_id"):
                    item["mface"] = mface_data(data)
                seq.append(item)
            else:
                seq.append({"kind": "image", "ref": str(ref)})
        elif seg_type in ("mface", "emoji"):
            mface = mface_data(data)
            seq.append({
                "kind": "emoji",
                "ref": str(mface.get("url") or ""),
                "hint": mface.get("summary") or "",
                "mface": mface,
            })
        elif seg_type in ("record", "voice"):
            ref = str(data.get("url") or data.get("path") or data.get("file")
                      or data.get("file_id") or "")
            seq.append({"kind": "record", "ref": ref})
        elif seg_type == "video":
            ref = str(data.get("url") or data.get("path") or data.get("file")
                      or data.get("file_id") or "")
            seq.append({"kind": "video", "ref": ref,
                        "name": str(data.get("file_name") or data.get("name")
                                    or data.get("file") or "")})
    return seq


def _inline_forward_nodes(nodes: List[Any]) -> List[Dict[str, Any]]:
    """Build panel nodes from an inline ``content`` / ``message`` node list."""
    result: List[Dict[str, Any]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        sender = node.get("sender") if isinstance(node.get("sender"), dict) else {}
        name = (sender.get("card") or sender.get("nickname")
                or sender.get("user_id") or tr("qq_unknown_user", "未知用户"))
        raw = node.get("message")
        if raw is None:
            raw = node.get("content")
        chain = normalize_segments(raw) if isinstance(raw, (list, str)) else []
        result.append({
            "name": str(name),
            "user_id": str(sender.get("user_id") or ""),
            "time": node.get("time"),
            "segments": build_rich_segments(parse_message(chain)),
        })
    return result


def build_rich_segments(parsed: ParsedMessage) -> List[Dict[str, Any]]:
    """Build an ordered, frontend-renderable view of an inbound message.

    Each item is either ``{"type": "text", "text": ...}`` or a media item:

    * ``{"type": "image", "ref": ...}`` — an ordinary picture
    * ``{"type": "emoji", "ref": ..., "name": ...}`` — a sticker / 表情包
    * ``{"type": "face", "id": ...}`` — a QQ system face
    * ``{"type": "at", "qq": ...}`` / ``{"type": "reply", ...}`` / ``{"type": "file", ...}``
    * ``{"type": "record", ...}`` / ``{"type": "video", ...}`` — voice / video
    * ``{"type": "card", "card_type": "json"|"xml", "text": ...}`` — app card
    * ``{"type": "share"|"music"|"location"|"contact", ...}`` — rich cards
    * ``{"type": "markdown", "text": ...}`` — QQ official markdown
    * ``{"type": "forward", "id": ..., "nodes": [...]}`` — a merged chat record

    The QQ panel renders these directly; ``desc`` (转述 / 关键词) is backfilled
    later once the vision / sticker recognition has run.
    """
    items: List[Dict[str, Any]] = []
    for seg in parsed.segments:
        seg_type = str(seg.get("type") or "text")
        data = seg.get("data") or {}
        if seg_type == "text":
            text = str(data.get("text", ""))
            if text:
                items.append({"type": "text", "text": text})
        elif seg_type == "at":
            qq = str(data.get("qq", "")).strip()
            if qq == "all":
                items.append({"type": "text", "text": tr("qq_at_all", "@全体成员")})
            elif qq:
                items.append({"type": "at", "qq": qq})
        elif seg_type == "reply":
            rid = data.get("id")
            if rid is not None:
                items.append({"type": "reply", "id": str(rid)})
        elif seg_type == "image":
            ref = data.get("url") or data.get("file") or data.get("file_id") or ""
            if is_sticker_image(data):
                item = {
                    "type": "emoji",
                    "ref": str(ref),
                    "name": clean_media_label(data.get("summary") or ""),
                    "sub_type": data.get("sub_type"),
                }
                if data.get("emoji_id") or data.get("emoji_package_id"):
                    item["mface"] = mface_data(data)
                items.append(item)
            else:
                items.append({"type": "image", "ref": str(ref)})
        elif seg_type in ("mface", "emoji"):
            mface = mface_data(data)
            items.append({
                "type": "emoji",
                "ref": mface.get("url") or "",
                "name": clean_media_label(mface.get("summary") or ""),
                "mface": mface,
            })
        elif seg_type == "face":
            item = {"type": "face", "id": str(data.get("id", ""))}
            if data.get("sub_type") not in (None, ""):
                item["sub_type"] = data.get("sub_type")
            items.append(item)
        elif seg_type in ("dice", "rps"):
            result = data.get("result")
            text = media_dice(seg_type, result)
            items.append({"type": "text", "text": text})
        elif is_forward_segment(seg):
            item: Dict[str, Any] = {"type": "forward", "id": forward_ref(seg)}
            inline = data.get("content") or data.get("message") or data.get("nodes")
            if isinstance(inline, list):
                item["nodes"] = _inline_forward_nodes(inline)
            items.append(item)
        elif seg_type == "file":
            name = str(
                data.get("name") or data.get("file_name")
                or data.get("file") or media_label("file")
            )
            items.append({
                "type": "file",
                "name": name,
                "size": _as_size(data.get("file_size") or data.get("size")),
                "url": str(data.get("url") or ""),
            })
        elif seg_type in ("record", "voice"):
            ref = str(data.get("url") or data.get("path") or data.get("file")
                      or data.get("file_id") or "")
            seconds = data.get("seconds")
            if seconds is None:
                seconds = data.get("duration")
            item = {"type": "record", "ref": ref,
                    "seconds": _as_size(seconds)}
            if data.get("file"):
                item["file"] = str(data.get("file"))
            if data.get("local_path"):
                item["local_path"] = str(data.get("local_path"))
            items.append(item)
        elif seg_type == "video":
            ref = str(data.get("url") or data.get("path") or data.get("file")
                      or data.get("file_id") or "")
            seconds = data.get("seconds")
            if seconds is None:
                seconds = data.get("duration")
            item = {
                "type": "video",
                "ref": ref,
                "name": str(data.get("file_name") or data.get("name")
                            or data.get("file") or ""),
                "size": _as_size(data.get("file_size") or data.get("size")),
                "seconds": _as_size(seconds),
            }
            if data.get("local_path"):
                item["local_path"] = str(data.get("local_path"))
            items.append(item)
        elif seg_type == "json":
            if not is_forward_segment(seg):
                summary = json_card_text(data.get("data"))
                items.append({"type": "card", "card_type": "json",
                              "text": summary})
        elif seg_type == "xml":
            summary = xml_card_text(data.get("data"))
            items.append({"type": "card", "card_type": "xml", "text": summary})
        elif seg_type == "share":
            items.append({
                "type": "share",
                "title": str(data.get("title") or "").strip(),
                "url": str(data.get("url") or "").strip(),
                "content": str(data.get("content") or "").strip(),
            })
        elif seg_type == "music":
            items.append({
                "type": "music",
                "title": str(data.get("title") or "").strip(),
                "artist": str(data.get("artist") or data.get("singer") or "").strip(),
                "url": str(data.get("jump_url") or data.get("url") or "").strip(),
            })
        elif seg_type == "location":
            items.append({
                "type": "location",
                "title": str(data.get("title") or "").strip(),
                "address": str(data.get("address") or "").strip(),
                "lat": str(data.get("lat") or "").strip(),
                "lon": str(data.get("lon") or "").strip(),
            })
        elif seg_type == "contact":
            items.append({
                "type": "contact",
                "contact_type": str(data.get("type") or "").strip(),
                "id": str(data.get("qq") or data.get("group_id")
                          or data.get("id") or "").strip(),
            })
        elif seg_type == "cardimage":
            ref = data.get("url") or data.get("file") or ""
            if ref:
                items.append({"type": "image", "ref": str(ref)})
        elif seg_type == "markdown":
            content = str(data.get("content") or "").strip()
            if content:
                items.append({"type": "markdown", "text": content})
        elif seg_type == "tts":
            text = str(data.get("text") or "").strip()
            if text:
                items.append({"type": "text", "text": text})
        elif seg_type == "node":
            items.append({"type": "forward", "id": ""})
        else:
            placeholder = media_placeholder(seg_type)
            items.append({"type": "text", "text": placeholder})
    return [item for item in items
            if item.get("type") != "text" or item.get("text")]


def text_segments(text: str) -> List[Dict[str, Any]]:
    """Build a single text segment."""
    return [{"type": "text", "data": {"text": text}}]


def split_text(text: str, max_length: int) -> List[str]:
    """Split text into chunks no longer than ``max_length``.

    Splits preferably on blank lines, then newlines, then hard-wraps.
    """
    text = (text or "").strip()
    if not text:
        return []
    if max_length <= 0 or len(text) <= max_length:
        return [text]

    chunks: List[str] = []
    remaining = text
    while len(remaining) > max_length:
        window = remaining[:max_length]
        # Prefer paragraph break, then line break, then any whitespace.
        cut = window.rfind("\n\n")
        if cut < max_length // 2:
            cut = window.rfind("\n")
        if cut < max_length // 2:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = max_length
        chunks.append(remaining[:cut].strip())
        remaining = remaining[cut:].lstrip()
    if remaining:
        chunks.append(remaining.strip())
    return [c for c in chunks if c]


def inline_segments(text: str) -> List[Dict[str, Any]]:
    """Expand inline @ control tokens into ``at`` segments, in place.

    The main model can @ several people at different points of one reply
    (``<mention qq="1"/> ... <mention qq="2"/>``); :mod:`directives` masks each
    tag as a control token so segmentation keeps its position, and this turns
    every token back into a real segment.
    """
    text = text or ""
    segments: List[Dict[str, Any]] = []
    pos = 0
    for match in INLINE_ATOM_RE.finditer(text):
        piece = clean_atom_markers(text[pos:match.start()])
        if piece:
            segments.append({"type": "text", "data": {"text": piece}})
        segments.append({"type": "at", "data": {"qq": match.group("qq")}})
        pos = match.end()
        # Keep a space between the @ and the following words of the same
        # message, otherwise QQ renders "@某人你好" glued together.
        nxt = text[pos:pos + 1]
        if nxt and not nxt.isspace():
            segments.append({"type": "text", "data": {"text": " "}})
    tail = clean_atom_markers(text[pos:])
    if tail:
        segments.append({"type": "text", "data": {"text": tail}})
    return segments


def build_reply_segments(text: str, reply_id: Optional[str] = None,
                         at_qq: Optional[str] = None) -> List[Dict[str, Any]]:
    """Assemble an outbound message array with optional quote + at prefix.

    Inline ``<mention>`` directives written by the main model arrive as control
    tokens inside ``text``; every one becomes a real ``at`` segment at its own
    position, so a single message can @ different people in different places.
    ``at_qq`` stays the planner's single prefix @ and is only used when the
    model did not write any mention itself.
    """
    segments: List[Dict[str, Any]] = []
    if reply_id:
        segments.append({"type": "reply", "data": {"id": str(reply_id)}})
    if at_qq:
        segments.append({"type": "at", "data": {"qq": str(at_qq)}})
        segments.append({"type": "text", "data": {"text": " "}})
    if ATOM_OPEN in (text or ""):
        segments.extend(inline_segments(text))
    else:
        segments.extend(text_segments(clean_atom_markers(text)))
    return segments
