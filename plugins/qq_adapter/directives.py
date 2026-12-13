"""Inline ``@`` / quote directives written by the main model.

The planner (decision model) gets to pick an @ target and a message to quote,
but it only ever produces one of each, and it often picks them before the main
model has written a single word. The main model knows what it is actually
saying, so it may override that choice from inside its own reply with small
XML-ish tags::

    <mention qq="123456"/>        @ that person, right here
    <mention>123456</mention>     same thing, body form
    <quote qq="123456"/>          reply to that person's latest message
    <quote id="987654321"/>       reply to exactly that message

``mention`` tags are repeatable and **positional**: every tag becomes a real
``at`` segment at the exact spot it appeared, so a single reply can @ different
people at different points (``@A 你说的对，@B 你怎么看``). ``quote`` is not
positional - a QQ reply segment is a property of the whole message - so it only
chooses *which* message is quoted, and it takes over the planner's choice.

Tags are control tokens: they are always consumed and never sent as text. When
the model does not write any, the reply is byte-for-byte what it used to be.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Tuple

# Private-use characters wrap an inline @ inside the reply text while it goes
# through segmentation / forward folding. They never reach the chat: every
# consumer turns them back into a real segment (or drops the markers).
ATOM_OPEN = "\ue000"
ATOM_CLOSE = "\ue001"

INLINE_ATOM_RE = re.compile(
    re.escape(ATOM_OPEN) + r"(?P<qq>\d{4,12}|all)" + re.escape(ATOM_CLOSE),
    re.IGNORECASE,
)

# ``<mention ...>`` / ``<quote ...>``. ``at`` and ``reply`` are accepted as
# aliases because models happily translate tag names.
_TAG_RE = re.compile(
    r"<\s*(?P<tag>mention|at|quote|reply)\b(?P<rest>[^<>]{0,300})>",
    re.IGNORECASE,
)
_ATTR_RE = re.compile(
    r"(?P<name>[A-Za-z_][\w-]*)\s*=\s*[\"'“”‘’]?(?P<value>[^\"'“”‘’\s/>]+)",
    re.IGNORECASE,
)
_MENTION_KEYS = ("qq", "user_id", "uid", "id", "target")
_QUOTE_KEYS = ("qq", "user_id", "uid", "message_id", "msg_id", "id", "target")
# Closing tags left behind when the opener was malformed or already consumed.
_STRAY_CLOSE_RE = re.compile(
    r"</\s*(?:mention|at|quote|reply)\s*>", re.IGNORECASE)
# A QQ id is 5-12 digits; ``all`` means @全体成员 (only honoured when enabled).
_VALID_MENTION_RE = re.compile(r"^(?:\d{5,12}|all)$", re.IGNORECASE)
_VALID_NUMBER_RE = re.compile(r"^-?\d{1,20}$")
_MAX_BODY_CHARS = 32
# A reply has no business @-ing a crowd; the cap is a spam guard, not a limit
# anybody legitimately needs.
MAX_MENTIONS = 10


@dataclass
class InlineTag:
    """One directive found in the reply, with its span in the original text."""

    kind: str          # "mention" | "quote"
    value: str         # QQ number, message id or "all"
    field: str         # attribute name it came from ("qq" / "id" / "body" ...)
    start: int
    end: int


def _tag_attrs(rest: str) -> dict:
    """Parse ``qq="123" id=456 /`` into ``{"qq": "123", "id": "456"}``."""
    rest = (rest or "").replace("＝", "=")
    attrs: dict = {}
    for match in _ATTR_RE.finditer(rest):
        name = match.group("name").lower()
        value = match.group("value").strip().lstrip("@").strip()
        if name and value and name not in attrs:
            attrs[name] = value
    return attrs


def _body_value(text: str, end: int, name: str) -> Tuple[str, int]:
    """``<quote>123</quote>`` -> ``("123", index_after_close_tag)``."""
    closing = re.compile(r"</\s*" + re.escape(name) + r"\s*>", re.IGNORECASE)
    match = closing.search(text, end)
    if match is None:
        return "", end
    body = text[end:match.start()].strip()
    if not body or "\n" in body or len(body) > _MAX_BODY_CHARS:
        return "", end
    return body.lstrip("@").strip(), match.end()


def parse_inline_tags(text: str) -> List[InlineTag]:
    """Return every ``mention`` / ``quote`` directive in ``text``, in order.

    Unrecognised values are kept here and filtered later, so the caller can log
    what the model tried to do instead of silently dropping it.
    """
    text = text or ""
    if "<" not in text:
        return []
    tags: List[InlineTag] = []
    for match in _TAG_RE.finditer(text):
        name = match.group("tag").lower()
        kind = "mention" if name in ("mention", "at") else "quote"
        rest = match.group("rest") or ""
        attrs = _tag_attrs(rest)
        end = match.end()
        field = ""
        value = ""
        for key in (_MENTION_KEYS if kind == "mention" else _QUOTE_KEYS):
            if attrs.get(key):
                field = key
                value = attrs[key]
                break
        if not value and not attrs and not rest.rstrip().endswith("/"):
            body, body_end = _body_value(text, end, name)
            if body:
                field, value, end = "body", body, body_end
        # ``<mention qq="1"></mention>``: swallow the redundant closing tag so
        # it cannot leak into the reply as literal text.
        closing = re.match(r"\s*</\s*" + re.escape(name) + r"\s*>",
                           text[end:], re.IGNORECASE)
        if closing:
            end += closing.end()
        # Keep even an empty / unusable value: it is control syntax, not prose,
        # so ``apply_inline_tags`` must consume it instead of letting a
        # half-written ``<mention/>`` reach the chat. Validation happens there.
        tags.append(InlineTag(kind=kind, value=value, field=field,
                              start=match.start(), end=end))
    return tags


def at_placeholder(qq: str) -> str:
    """Mask an inline @ as a control token until segments are built."""
    return f"{ATOM_OPEN}{qq}{ATOM_CLOSE}"


def apply_inline_tags(text: str, tags: List[InlineTag], *,
                      mention_allowed: bool = True,
                      quote_allowed: bool = True,
                      max_mentions: int = MAX_MENTIONS,
                      ) -> Tuple[str, List[str], List[InlineTag]]:
    """Consume ``tags`` out of ``text``.

    Mentions are replaced by :func:`at_placeholder` tokens (position kept),
    quotes are removed entirely. Returns ``(masked_text, mentions, quotes)``
    where ``mentions`` is the ordered list of QQ ids actually emitted and
    ``quotes`` the quote tags actually honoured (last one wins).
    """
    text = text or ""
    if not tags:
        if "</" in text:
            text = _STRAY_CLOSE_RE.sub("", text)
        return text, [], []
    parts: List[str] = []
    mentions: List[str] = []
    quotes: List[InlineTag] = []
    pos = 0
    for tag in sorted(tags, key=lambda item: item.start):
        if tag.start < pos:  # overlapping match, ignore
            continue
        parts.append(text[pos:tag.start])
        pos = tag.end
        if tag.kind == "mention":
            if not mention_allowed or len(mentions) >= max_mentions:
                continue
            qq = tag.value
            if not _VALID_MENTION_RE.match(qq):
                continue
            qq = "all" if qq.lower() == "all" else qq
            parts.append(at_placeholder(qq))
            mentions.append(qq)
        else:
            if not quote_allowed:
                continue
            if not _VALID_NUMBER_RE.match(tag.value):
                continue
            quotes.append(tag)
    parts.append(text[pos:])
    masked = "".join(parts)
    # A stray ``</mention>`` (opener lost, or a tag we could not read) is still
    # control syntax: never let it reach the chat as literal text.
    if "</" in masked:
        masked = _STRAY_CLOSE_RE.sub("", masked)
    return masked, mentions, quotes


def strip_inline_tags(text: str) -> str:
    """Remove every directive from ``text`` (progress notices / plain sinks)."""
    text = text or ""
    if "<" not in text:
        return text
    masked, _, _ = apply_inline_tags(text, parse_inline_tags(text),
                                     mention_allowed=False,
                                     quote_allowed=False)
    # Collapse the spaces the removed tags left behind on their own line.
    return re.sub(r"[ \t]{2,}", " ", masked).strip()


def clean_atom_markers(text: str) -> str:
    """Drop dangling control characters left by an unlucky split."""
    if not text:
        return text
    if ATOM_OPEN not in text and ATOM_CLOSE not in text:
        return text
    return text.replace(ATOM_OPEN, "").replace(ATOM_CLOSE, "")
