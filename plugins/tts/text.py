"""Text preparation for speech synthesis.

The reply that reaches a chat is *written* text: Markdown headings, emoji,
rich reply blocks, inline control tags and role-play actions.  None of that
should be read aloud, so :func:`prepare_text` turns a reply into a plain spoken
script first (optionally with an extra LLM rewrite, see :mod:`plugins.tts.llm`).
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("tts")

import re
from typing import Any, List


class Segment(str):
    """A spoken part plus the acting direction the rewrite model gave it.

    A ``str`` subclass so every place that treats a voice part as text
    (length caps, ``"".join``, caches, the QQ delivery) keeps working
    unchanged; the direction only matters where a provider can use it.
    """

    direction: str = ""

    def __new__(cls, text: str, direction: str = "") -> "Segment":
        obj = super().__new__(cls, text)
        obj.direction = str(direction or "").strip()
        return obj


def direction_of(part: Any) -> str:
    """The acting direction attached to ``part`` (``""`` for a plain string)."""
    return str(getattr(part, "direction", "") or "").strip()

# Fenced code blocks (including the rich ``Quote`` / ``Product`` cards).
_FENCE = re.compile(r"```.*?```", re.S)
# Inline code.
_INLINE_CODE = re.compile(r"`([^`]*)`")
# Images / links.
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
# Bare URLs.
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
# Inline control tags used by the QQ adapter.
_TAG = re.compile(r"</?(?:mention|quote)\b[^>]*/?>", re.I)
# ``[Sticker:开心]`` / ``[表情包：xx]`` sender markers.
_STICKER = re.compile(r"[\[［]\s*(?:Sticker|表情包|sticker)\s*[:：][^\]］]*[\]］]", re.I)
# Media placeholders the adapter puts into the transcript.
_PLACEHOLDER = re.compile(
    r"[\[［](?:图片|表情包|语音|文件|视频|合并转发|图片：?[^\]］]*|"
    r"语音：?[^\]］]*|表情包：?[^\]］]*)[\]］]")
# Markdown structure.
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_BULLET = re.compile(r"^\s*[-*+•]\s+", re.M)
_ORDERED = re.compile(r"^\s*\d+[.)、]\s+", re.M)
_QUOTE = re.compile(r"^\s{0,3}>\s?", re.M)
_TABLE = re.compile(r"^\s*\|.*\|\s*$", re.M)
_RULE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$", re.M)
_HTML = re.compile(r"</?[A-Za-z][^<>]{0,60}>")
# Role-play actions: *sighs*, （笑）, (waves hand).
_ACTION_STAR = re.compile(
    r"(?<![*＊])[*＊](?![*＊])[^*＊\n]{1,80}(?<![*＊])[*＊](?![*＊])")
_ACTION_PAREN = re.compile(r"[（(][^（）()\n]{0,40}[）)]")
# Any remaining bracket-only marker such as ``[SPLIT]``.
_MARKER = re.compile(r"[\[［][^\]］\n]{1,24}[\]］]")
# Emoji / pictographs / kaomoji-ish symbols.
_EMOJI = re.compile(
    "["
    "\U0001F000-\U0001FAFF"  # emoji & pictographs
    "\U0001F1E6-\U0001F1FF"  # flags
    "\U00002600-\U000027BF"  # misc symbols + dingbats
    "\U0001F900-\U0001F9FF"
    "\u2190-\u21FF"          # arrows
    "\u2B00-\u2BFF"
    "\uFE0F\u200D\u20E3"     # variation selector / ZWJ / keycap
    "\u3030\u303D"
    "]+"
)
# Sentence boundaries used by the voice chunkers.  A CJK terminal mark splits
# right after itself; an ASCII one only splits when followed by whitespace, so
# decimals and file names ("3.14", "a.py") stay intact.
_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;…♪～~])|(?<=[.!?])\s+|\n+")
# Whitespace tidy.
_SPACES = re.compile(r"[ \t\u3000]+")
_NEWLINES = re.compile(r"\n{2,}")

_LANGUAGE_NAMES = {
    "ja": _i18n_t("tts_cb145f80ae", "日语"),
    "jp": _i18n_t("tts_cb145f80ae", "日语"),
    "zh": _i18n_t("tts_7be2d2d20c", "中文"),
    "zh-cn": _i18n_t("tts_7be2d2d20c", "中文"),
    "zh-tw": _i18n_t("tts_7be2d2d20c", "中文"),
    "en": _i18n_t("tts_e2c72f15c0", "英语"),
    "ko": _i18n_t("tts_ed5ea6fe43", "韩语"),
    "yue": _i18n_t("tts_1706ed452a", "粤语"),
    "fr": _i18n_t("tts_c50fca21e7", "法语"),
    "de": _i18n_t("tts_ba99e16acc", "德语"),
    "es": _i18n_t("tts_89a1c93fd0", "西班牙语"),
    "ru": _i18n_t("tts_39fd386a8c", "俄语"),
}

_TERMINAL = "。！？!?…♪～~.、"


def language_name(code: str) -> str:
    """Human readable name for a language code (falls back to the code)."""
    value = str(code or "").strip()
    if not value:
        return _i18n_t("tts_cb145f80ae", "日语")
    return _LANGUAGE_NAMES.get(value.lower(), value)


def strip_markup(text: str, *, remove_actions: bool = True) -> str:
    """Remove everything that should never be read aloud."""
    value = str(text or "")
    if not value.strip():
        return ""
    # Rich blocks first: their JSON bodies are unreadable.
    value = _FENCE.sub("\n", value)
    value = _TAG.sub(" ", value)
    value = _STICKER.sub(" ", value)
    value = _PLACEHOLDER.sub(" ", value)
    value = _IMAGE.sub(" ", value)
    value = _LINK.sub(r"\1", value)
    value = _URL.sub(" ", value)
    value = _INLINE_CODE.sub(r"\1", value)
    value = _HEADING.sub("", value)
    value = _TABLE.sub(" ", value)
    value = _RULE.sub("\n", value)
    value = _QUOTE.sub("", value)
    value = _BULLET.sub("", value)
    value = _ORDERED.sub("", value)
    value = _HTML.sub(" ", value)
    if remove_actions:
        value = _ACTION_STAR.sub(" ", value)
        value = _ACTION_PAREN.sub(" ", value)
    value = _MARKER.sub(" ", value)
    # Markdown emphasis markers (after ``*action*`` was handled above).
    value = value.replace("**", "").replace("__", "").replace("~~", "")
    value = value.replace("*", "").replace("`", "")
    value = _EMOJI.sub("", value)
    # Tidy: blank lines out, single spaces in.
    lines = [_SPACES.sub(" ", line).strip() for line in value.splitlines()]
    value = "\n".join(line for line in lines if line)
    value = _NEWLINES.sub("\n", value)
    value = _SPACES.sub(" ", value.replace("\n", " ")).strip()
    return value


def finish(text: str, punctuation: str = "。") -> str:
    """Give the script a terminal punctuation mark and drop stray spaces."""
    value = _SPACES.sub(" ", str(text or "")).strip()
    value = value.strip("\"'“”「」『』()（）[]【】")
    value = value.strip()
    if not value:
        return ""
    if punctuation and value[-1] not in _TERMINAL:
        value += punctuation
    return value


def _cap_segments(parts: List[str], max_segments: int) -> List[str]:
    """Fold the tail into the last part instead of dropping spoken content."""
    if max_segments <= 0 or len(parts) <= max_segments:
        return parts
    head = parts[: max_segments - 1]
    tail = "".join(parts[max_segments - 1:])
    return head + [tail]


def _sentence_pieces(text: str) -> List[str]:
    pieces = _SENT_SPLIT.split(str(text or ""))
    return [piece.strip() for piece in pieces if piece and piece.strip()]


def _chunk_by_sentences(text: str, limit: int, floor: int) -> List[str]:
    """Sentence-aware chunking: no cut in the middle of a sentence unless forced.

    ``floor`` keeps very short fragments (``嗯。``) from becoming their own
    voice message: they are buffered until the chunk reaches that length.
    """
    chunks: List[str] = []
    buffer = ""
    for piece in _sentence_pieces(text):
        buffer += piece
        if len(buffer) >= max(1, floor):
            chunks.append(buffer)
            buffer = ""
    if buffer:
        if chunks:
            chunks[-1] += buffer
        else:
            chunks.append(buffer)
    final: List[str] = []
    for chunk in chunks:
        while len(chunk) > limit:
            final.append(chunk[:limit])
            chunk = chunk[limit:]
        if chunk.strip():
            final.append(chunk.strip())
    return final


def _pack_sentences(text: str, limit: int) -> List[str]:
    """Greedily pack whole sentences into chunks of at most ``limit`` chars."""
    chunks: List[str] = []
    buffer = ""
    for piece in _sentence_pieces(text):
        while len(piece) > limit:
            if buffer:
                chunks.append(buffer)
                buffer = ""
            chunks.append(piece[:limit])
            piece = piece[limit:]
        if buffer and len(buffer) + len(piece) > limit:
            chunks.append(buffer)
            buffer = ""
        buffer += piece
    if buffer:
        chunks.append(buffer)
    return [chunk for chunk in chunks if chunk.strip()]


def split_sentences(text: str, max_chars: int = 170, min_chars: int = 8,
                    max_segments: int = 0) -> List[str]:
    """Split at sentence boundaries regardless of the total length.

    ``min_chars`` is the smallest chunk worth its own voice message: shorter
    sentences are merged into the next chunk.
    """
    value = str(text or "").strip()
    if not value:
        return []
    limit = max(20, int(max_chars or 170))
    parts = _chunk_by_sentences(value, limit, int(min_chars or 0))
    parts = _cap_segments([part for part in parts if part.strip()],
                          int(max_segments or 0))
    return [part for part in parts if part.strip()]


def normalize_segments(segments, max_chars: int = 170, max_segments: int = 3,
                       min_chars: int = 4, punctuation: str = "。") -> List[str]:
    """Clean a caller-supplied segment list (LLM JSON array or auto split).

    Each part gets terminal punctuation, overlong parts are split at sentence
    boundaries, fragments shorter than ``min_chars`` are glued onto the
    previous part and the total count is capped at ``max_segments``.
    """
    limit = max(20, int(max_chars or 170))
    parts: List[str] = []
    for segment in segments or []:
        value = finish(str(segment or ""), punctuation)
        if not value:
            continue
        if len(value) > limit:
            parts.extend(_pack_sentences(value, limit))
        else:
            parts.append(value)
    floor = max(0, int(min_chars or 0))
    merged: List[str] = []
    for part in parts:
        if floor and merged and len(merged[-1]) < floor:
            merged[-1] += part
        else:
            merged.append(part)
    merged = [part for part in merged if part.strip()]
    return _cap_segments(merged, int(max_segments or 0))


def sentence_pieces(text: str) -> List[str]:
    """Public wrapper around the sentence splitter (no merging, no caps)."""
    return _sentence_pieces(text)


def _head_split(value: str, limit: int) -> tuple:
    """Cut a short head off ``value`` at a sentence end.

    Used for the very first voice of a reply: a 40-character opener is
    synthesized in about a second, so playback starts while the rest of the
    first model part is still being made.  Returns ``("", value)`` when no
    sentence boundary fits the limit, so nothing is ever cut mid-sentence.
    """
    if limit <= 0 or len(value) <= limit:
        return "", value
    pieces = _sentence_pieces(value)
    if len(pieces) < 2:
        return "", value
    head = ""
    index = 0
    while index < len(pieces) and len(head) + len(pieces[index]) <= limit:
        head += pieces[index]
        index += 1
    if not head or index >= len(pieces):
        return "", value
    return head, "".join(pieces[index:])


def stream_segments(pieces, max_chars: int = 170, max_segments: int = 3,
                    min_chars: int = 4, punctuation: str = "。",
                    first_chars: int = 0):
    """Yield voice parts *while* ``pieces`` is still being produced.

    Same rules as :func:`normalize_segments` -- terminal punctuation, sentence
    aware hard splits, tiny fragments buffered until ``min_chars`` and the
    ``max_segments`` cap folding the tail into the last part -- but the input is
    an iterator (an SSE rewrite, or the sentence splitter), so part 1 can be
    synthesized while the model is still writing part 2.

    With a cap the *last* voice is reserved: everything after it keeps
    accumulating and is yielded once the iterator ends, so no spoken text is
    dropped.

    ``first_chars`` cuts a short opener out of the first part (``0`` = keep it
    whole) so the very first voice is ready in about a second instead of after
    a full paragraph has been synthesized.

    Pieces may be :class:`Segment` instances carrying an acting direction.
    Parts with different directions are never merged into one voice message
    (the provider gets one instruction per request); parts without a
    direction behave exactly as before.
    """
    limit = max(20, int(max_chars or 170))
    floor = max(0, int(min_chars or 0))
    cap = int(max_segments or 0)
    head_limit = max(0, int(first_chars or 0))
    buffer = ""
    buffer_dir = ""
    emitted = 0
    first = True
    for piece in pieces or []:
        direction = direction_of(piece)
        value = finish(str(piece or ""), punctuation)
        if not value:
            continue
        units = _pack_sentences(value, limit) if len(value) > limit else [value]
        for unit in units:
            if buffer and direction != buffer_dir \
                    and not (cap > 0 and emitted >= cap - 1):
                # A new acting direction starts a new voice message.  Once the
                # reserved final part is being filled there is no room for
                # another part, so the tail keeps the direction it started with.
                yield Segment(buffer, buffer_dir)
                emitted += 1
                buffer = ""
            if not buffer:
                buffer_dir = direction
            buffer += unit
            if first:
                first = False
                if head_limit and cap != 1:
                    head, rest = _head_split(buffer, head_limit)
                    if head:
                        yield Segment(head, buffer_dir)
                        emitted += 1
                        buffer = rest
                        continue
            if cap > 0 and emitted >= cap - 1:
                # The remaining text belongs to the reserved final part.
                continue
            if len(buffer) >= max(1, floor):
                yield Segment(buffer, buffer_dir)
                emitted += 1
                buffer = ""
    if buffer.strip():
        yield Segment(buffer.strip(), buffer_dir)


def truncate(text: str, max_chars: int) -> str:
    limit = int(max_chars or 0)
    if limit <= 0 or len(text) <= limit:
        return text
    # Cut at the last sentence end before the limit when possible.
    window = text[:limit]
    for index in range(len(window) - 1, max(0, len(window) - 60), -1):
        if window[index] in "。！？!?…\n":
            return window[:index + 1]
    return window.rstrip() + "…"


def split_for_voice(text: str, max_chars: int = 170,
                    max_segments: int = 3) -> List[str]:
    """Split a spoken script into voice-message sized chunks."""
    value = str(text or "").strip()
    if not value:
        return []
    limit = max(20, int(max_chars or 170))
    if len(value) <= limit:
        return [value]
    pieces: List[str] = []
    for line in value.splitlines():
        line = line.strip()
        if not line:
            continue
        buffer = ""
        for char in line:
            buffer += char
            if char in "。！？!?；;" and len(buffer) >= limit * 0.6:
                pieces.append(buffer.strip())
                buffer = ""
        if buffer.strip():
            pieces.append(buffer.strip())
    # Merge tiny pieces, split oversized ones.
    merged: List[str] = []
    for piece in pieces:
        if merged and len(merged[-1]) + len(piece) <= limit:
            merged[-1] = merged[-1] + piece
        else:
            merged.append(piece)
    final: List[str] = []
    for piece in merged:
        while len(piece) > limit:
            final.append(piece[:limit])
            piece = piece[limit:]
        if piece:
            final.append(piece)
    if max_segments > 0 and len(final) > max_segments:
        head = final[: max_segments - 1]
        tail = "".join(final[max_segments - 1:])
        final = head + [truncate(tail, limit * 2)]
    return [part for part in final if part.strip()]
