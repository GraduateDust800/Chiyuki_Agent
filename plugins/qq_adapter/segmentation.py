"""Reply segmentation for the QQ adapter.

A model reply is split for chat in a persona-agnostic way: the blank-line
paragraphs the model writes are the natural message boundaries.

1. Split the reply into paragraphs on blank lines.
2. If there are more paragraphs than ``max_segments``, merge neighbouring
   paragraphs instead of cutting through one.
3. A paragraph longer than ``max_length`` is broken at sentence-final
   punctuation (``。！？!?``) or newlines.
4. Splits never land inside a paired quote / bracket and never at a comma, so
   ``（含标点也不拆）``, ``他说：“你好。”`` and ``10:30`` all stay whole.

Trailing punctuation is kept, so segmentation never alters the text the model
wrote - it only decides where to break it up.
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

from .segment import split_text

# Explicit split marker the model may write into a reply. It is a control
# token, never outgoing text: :func:`split_by_marker` cuts the reply there and
# the adapter sends each piece as its own QQ message.
DEFAULT_MARKER = "[SPLIT]"

# Paired delimiters: characters inside a matched pair are never split points.
_PAIRS = {
    "（": "）", "(": ")",
    "【": "】", "[": "]",
    "〔": "〕", "［": "］",
    "{": "}", "｛": "｝",
    "〈": "〉", "《": "》",
    "「": "」", "『": "』",
    "“": "”", "‘": "’",
}
_CLOSERS = set(_PAIRS.values())
# Straight quotes toggle open/closed with the same character.
_QUOTE_BEARING = {'"', "'"}
# Sentence-ending punctuation. Commas / semicolons are deliberately excluded:
# they are far too common inside a thought to be message boundaries.
_SENTENCE_END = {"。", "！", "？", "!", "?", "."}


def _protected_mask(text: str) -> List[bool]:
    """Flag each index that sits inside a paired quote or bracket."""
    protected = [False] * len(text)
    stack: List[str] = []
    for index, ch in enumerate(text):
        if ch in _PAIRS:
            stack.append(_PAIRS[ch])
            protected[index] = False
        elif ch in _QUOTE_BEARING:
            # ``'`` between word characters is an apostrophe, not a quote.
            if (ch == "'" and 0 < index < len(text) - 1
                    and text[index - 1].isalnum() and text[index + 1].isalnum()):
                protected[index] = bool(stack)
                continue
            if stack and stack[-1] == ch:
                stack.pop()
            else:
                stack.append(ch)
            protected[index] = False
        elif stack and ch == stack[-1]:
            stack.pop()
            protected[index] = False
        else:
            protected[index] = bool(stack)
    return protected


def split_sentences(text: str) -> List[str]:
    """Split ``text`` into sentences at ``。！？!?`` and newline boundaries.

    Punctuation is kept on the sentence it terminates. Splits inside a paired
    quote / bracket and next to a colon are suppressed, and commas never
    break, so things like ``10:30`` or ``他说：“你好。”`` stay whole.
    """
    text = (text or "").strip()
    if not text:
        return []

    # Trim spaces around newlines but keep the newline itself.
    text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)

    length = len(text)
    if length < 3:
        return [text]

    protected = _protected_mask(text)
    sentences: List[str] = []
    current = ""
    for index, ch in enumerate(text):
        if ch == "\n":
            if protected[index]:
                current += ch
            else:
                if current.strip():
                    sentences.append(current.strip())
                current = ""
            continue

        can_split = (
            ch in _SENTENCE_END
            and not protected[index]
            and not (index > 0 and text[index - 1] in ":：")
            and not (index + 1 < length and text[index + 1] in ":：")
        )
        if can_split and index + 1 < length:
            nxt = text[index + 1]
            # ``？！`` / ``！！`` / a closing bracket right after the mark stay
            # together with the sentence they terminate.
            if nxt in _SENTENCE_END or nxt in _CLOSERS:
                can_split = False
        if can_split and ch == ".":
            # Keep decimals / dotted tokens (3.14, a.txt, example.com) whole.
            prev = text[index - 1] if index > 0 else ""
            nxt = text[index + 1] if index + 1 < length else ""
            if prev.isalnum() and nxt.isalnum():
                can_split = False

        current += ch
        if can_split:
            if current.strip():
                sentences.append(current.strip())
            current = ""

    if current.strip():
        sentences.append(current.strip())
    return sentences or [text]


def _split_paragraphs(text: str) -> List[str]:
    """Split a reply into blank-line separated paragraphs."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{2,}", "\n\n", text)
    parts = [part.strip() for part in text.split("\n\n")]
    return [part for part in parts if part]


def merge_sentences(sentences: List[str], max_count: int,
                    separator: str = "") -> List[str]:
    """Merge adjacent units down to at most ``max_count``, preserving order.

    Neighbouring units are joined with ``separator``; the split points are
    distributed evenly so the resulting messages stay balanced. A tiny
    leading / trailing group is folded into its neighbour so the reply never
    ends (or starts) with a stray fragment.
    """
    if max_count <= 0 or len(sentences) <= max_count:
        return list(sentences)

    groups: List[List[str]] = []
    total = len(sentences)
    start = 0
    for group_index in range(max_count):
        remaining_units = total - start
        remaining_groups = max_count - group_index
        size = (remaining_units + remaining_groups - 1) // remaining_groups
        groups.append(sentences[start:start + size])
        start += size

    if len(groups) > 1:
        def _len(group: List[str]) -> int:
            return len(separator.join(group))

        for index in (len(groups) - 1, 0):
            if len(groups) <= 1:
                break
            others = [_len(g) for k, g in enumerate(groups) if k != index]
            if others and _len(groups[index]) < 0.5 * max(others):
                if index == 0:
                    first = groups.pop(0)
                    groups[0][:0] = first
                else:
                    groups[index - 1].extend(groups.pop(index))

    return [separator.join(g) for g in groups]


def tidy_message_text(text: str) -> str:
    """Normalise the text of one outgoing QQ message.

    A chat bubble has no use for blank lines: when a reply ends up in a single
    message - the smart segmenter decided not to split it, segmentation is off,
    or a dropped marker removed a paragraph break - a blank line inside the
    bubble just looks like a hole.  Rule segmentation uses blank lines as
    message boundaries *before* this runs, so collapsing them here only affects
    paragraphs that ended up sharing a bubble.

    Trailing spaces on each line and blank lines at both edges are trimmed too.
    """
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{2,}", "\n", text)
    return text.strip()


def segment_reply(text: str, *, enabled: bool = True, max_segments: int = 3,
                   max_length: int = 0) -> List[str]:
    """Turn one reply into the list of messages to actually send.

    ``enabled=False`` disables segmentation and sends the whole reply as one
    message, still hard-wrapped at ``max_length`` as a transport safety.
    ``max_segments`` caps how many messages the reply may be split into;
    excess paragraphs are merged into neighbouring messages instead of being
    cut mid-sentence. ``max_length`` (0 = off) breaks any single segment that
    is still too long at sentence boundaries, then hard-wraps as a last resort.
    """
    text = (text or "").strip()
    if not text:
        return []

    if enabled:
        units = _split_paragraphs(text)
        if max_length and max_length > 0:
            expanded: List[str] = []
            for unit in units:
                if len(unit) > max_length:
                    expanded.extend(split_sentences(unit))
                else:
                    expanded.append(unit)
            units = expanded
        if max_segments and max_segments > 0 and len(units) > max_segments:
            units = merge_sentences(units, max_segments, separator="\n")
        chunks = units
    else:
        chunks = [text]

    if max_length and max_length > 0:
        wrapped: List[str] = []
        for chunk in chunks:
            if len(chunk) > max_length:
                wrapped.extend(split_text(chunk, max_length))
            else:
                wrapped.append(chunk)
        return [c for c in wrapped if c]
    return [c for c in chunks if c]


# --------------------------------------------------------------- split marker
#
# Pure post-processing: the marker does not change how a reply is produced, the
# adapter simply cuts on it and swallows the token:
#
#     第一段正文
#     [SPLIT]
#     第二段正文
#
# Whether the prompt advertises the marker is a separate switch
# (``reply.segmentation.marker.prompt_hint``). The token is only consumed when
# the feature is enabled: with it turned off the string is treated as ordinary
# text, so nothing is silently rewritten.

def marker_regex(marker: str) -> Optional[re.Pattern]:
    """Compile ``marker`` into a tolerant matcher (``None`` = disabled)."""
    marker = str(marker or "").strip()
    if not marker:
        return None
    # Bracket-style markers accept padding and full-width brackets, because
    # models happily emit ``[ split ]`` / ``【SPLIT】`` for ``[SPLIT]``.
    if len(marker) >= 2 and marker.startswith("[") and marker.endswith("]"):
        core = marker[1:-1].strip()
        if not core:
            return None
        body = r"\s+".join(re.escape(part) for part in core.split())
        return re.compile(r"[\[【]\s*" + body + r"\s*[\]】]", re.IGNORECASE)
    return re.compile(re.escape(marker), re.IGNORECASE)


def split_by_marker(text: str, marker: str, *,
                    max_length: int = 0,
                    max_segments: int = 0) -> Tuple[List[str], bool]:
    """Split ``text`` at every ``marker`` occurrence.

    Returns ``(chunks, found)``. ``found`` tells the caller whether the marker
    was actually present, so a reply without markers keeps the normal
    blank-line / smart segmentation path untouched. Empty pieces (a marker at
    the very start or end, or two markers in a row) are dropped.

    ``max_segments`` (0 = unlimited) merges everything past the limit into the
    last message, which is a spam guard only: the marker positions inside the
    merged tail still count as plain line breaks. ``max_length`` (0 = off) then
    hard-wraps any single piece that the transport cannot carry.
    """
    raw = text or ""
    pattern = marker_regex(marker)
    if pattern is None:
        return [raw], False
    if not pattern.search(raw):
        return [raw], False

    chunks = [part.strip() for part in pattern.split(raw)]
    chunks = [part for part in chunks if part]
    if not chunks:
        return [], True

    if max_segments and max_segments > 0 and len(chunks) > max_segments:
        head = chunks[:max_segments - 1]
        tail = "\n\n".join(chunks[max_segments - 1:])
        chunks = head + [tail]

    if max_length and max_length > 0:
        wrapped: List[str] = []
        for chunk in chunks:
            if len(chunk) > max_length:
                wrapped.extend(split_text(chunk, max_length))
            else:
                wrapped.append(chunk)
        chunks = wrapped

    return [c for c in chunks if c], True


def strip_marker(text: str, marker: str) -> str:
    """Remove every ``marker`` from ``text``, turning it into a line break.

    Used on the paths that must stay a single message (command output, tool
    sends): the control token never reaches the chat even when splitting does
    not apply.
    """
    pattern = marker_regex(marker)
    if pattern is None:
        return text or ""
    cleaned = pattern.sub("\n", text or "")
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()
