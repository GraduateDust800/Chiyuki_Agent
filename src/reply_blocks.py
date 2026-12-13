"""The ``Quote`` / ``Product`` reply blocks: prompt contract, parser, renderers.

The model is asked to answer with two optional fenced blocks (see
:data:`REPLY_BLOCKS_SECTION`)::

    ```Quote
    search_results:<title> ( <url> )
    user_upload:<path>
    ```

    ```Product
    - <path> (diff:+<added>, -<removed>)
    ```

Every frontend paints them natively instead of showing the fences:

* WebUI  — cards, parsed client-side in ``web/src/lib/richblocks.ts``.
* CLI    — panels / tables built by ``src/renderer.py`` from this parser.
* QQ     — compact plain text produced by :func:`render_plain` (QQ has no
  Markdown, so a card would arrive as raw backticks).

This module owns the prompt half, the parser and the plain-text renderer; it is
deliberately free of any Rich / Qt / browser dependency so all three frontends
share one interpretation of the syntax.

The rules are *output-format* rules, not part of the character: they exist so
the frontend can paint the block, so a persona may change the tone but never the
syntax.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .i18n import get_i18n

#: ``ChatSession.umo`` prefixes of the frontends that can paint the blocks.
#: ``web:`` gets cards, ``cli:`` / ``qq:`` get a flat rendering; anything else
#: (a plugin-added frontend, an unknown UMO) is not told about the syntax at
#: all, so it never receives fences it cannot show.
WEB_UMO_PREFIX = "web:"
PLAIN_UMO_PREFIXES = ("cli:", "qq:")


def rich_blocks_style(umo: Optional[str]) -> Optional[str]:
    """Rendering style for the frontend behind ``umo`` (``None`` = unsupported).

    ``"web"`` means the browser paints cards, ``"plain"`` means the frontend
    flattens the blocks into readable text (CLI panels / QQ text messages).
    """
    value = str(umo or "")
    if not value:
        return None
    if value.startswith(WEB_UMO_PREFIX):
        return "web"
    if value.startswith(PLAIN_UMO_PREFIXES):
        return "plain"
    return None


def supports_rich_blocks(umo: Optional[str]) -> bool:
    """Whether the frontend behind ``umo`` renders the rich blocks."""
    return rich_blocks_style(umo) is not None


# --------------------------------------------------------------------------- #
# prompt contract
# --------------------------------------------------------------------------- #

_WEB_INTRO = (
    "This frontend renders two special fenced blocks as cards instead of code."
)
_PLAIN_INTRO = (
    "This frontend renders two special fenced blocks as compact plain-text "
    "lists instead of code: keep every entry on a single line and never use "
    "Markdown inside them."
)

_SECTION_TEMPLATE = """\
## Reply Format (rich blocks)
{intro}
These are *output-format* rules, not part of the character: the character
settings below may change your tone and wording, but never the exact syntax
below. Use them only when they apply — a plain answer needs neither, and never
use them for actual code.

### ```Quote — the sources behind your answer
One entry per line; both kinds may be mixed:

search_results:<title> ( <url> )
user_upload:<path>

- `search_results` — a hit you actually used from web_search / web_images.
  Copy the real title and URL; never invent, shorten or "repair" one.
- `user_upload` — a file or image the user uploaded and you are referring to.
  Use the exact local path from the file annotation, not a guess.

```Quote
search_results:Font configuration - ArchWiki ( https://wiki.archlinux.org/title/Font_configuration )
user_upload:/home/me/project/data/plugin_data/Web/uploads/report_5f0c9a5e0d6f4b0d9a2e6a1c3b7d8e9f.pdf
```

Put one such block near the end of the reply and do not repeat the same links
in the prose — the block already carries them.

### ```Product — what you changed on disk
After creating, modifying or deleting files, list every touched file, one per
line, with the line counts you can actually attribute:

```Product
- src/chat.py (diff:+12, -3)
- web/src/components/chat/Markdown.tsx (diff:+48, -11)
```

- Use real counts; when you cannot measure them, write the path alone.
- `+` is added lines, `-` is removed lines (a deletion is `(diff:+0, -18)`).
- One line per file, with the path exactly as the tools reported it.
"""


def blocks_section(style: str = "web") -> str:
    """The contract text for ``style`` (``"web"`` or ``"plain"``)."""
    intro = _PLAIN_INTRO if style == "plain" else _WEB_INTRO
    return _SECTION_TEMPLATE.replace("{intro}", intro)


#: The contract as the WebUI receives it (the plain-text variant differs only
#: in the opening sentence, see :func:`blocks_section`).
REPLY_BLOCKS_SECTION = blocks_section("web")


# --------------------------------------------------------------------------- #
# parser (mirrors web/src/lib/richblocks.ts)
# --------------------------------------------------------------------------- #

_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,})[ \t]*([A-Za-z][A-Za-z0-9_-]*)?[ \t]*$")
_FENCE_CLOSE = re.compile(r"^ {0,3}`{3,}[ \t]*$")
_RICH_TAGS = ("quote", "product")

_BULLET = re.compile(r"^([-*+•]|\d+[.)])\s+")
_SEARCH_LINE = re.compile(r"^search_results?\s*:\s*(.+)$", re.IGNORECASE)
_UPLOAD_LINE = re.compile(r"^user_uploads?\s*:\s*(.+)$", re.IGNORECASE)
_DIFF_PAREN = re.compile(
    r"^(.*?)\s*\(\s*(?:diff\s*[:=]?\s*)?\+(\d+)\s*[,/ ]\s*[-−](\d+)\s*\)\s*$"
)
_DIFF_BARE = re.compile(
    r"^(.*?)\s*(?:diff\s*[:=]?\s*)?\+\s*(\d+)\s*[,/ ]\s*[-−](\d+)\s*$"
)
_META_PAREN = re.compile(r"^(.*?)\s*\(([^()]*)\)\s*$")

#: ``image_<32 hex>.png`` is how uploads are persisted (see src/attachments.py).
_UPLOAD_HASH = re.compile(r"_([0-9a-f]{32})(\.[^./\\]*)?$", re.IGNORECASE)

_QUOTE_PAIRS = (
    ("`", "`"), ('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’"),
)


@dataclass(frozen=True)
class SearchRef:
    """A real search hit the answer used."""

    title: str
    url: str


@dataclass(frozen=True)
class UploadRef:
    """A file or image the user uploaded."""

    path: str


@dataclass(frozen=True)
class NoteRef:
    """A line inside ``Quote`` that is neither a search hit nor an upload."""

    text: str


@dataclass(frozen=True)
class ProductItem:
    """One file the answer touched, with the diff stats it could attribute."""

    path: str
    added: Optional[int] = None
    removed: Optional[int] = None
    meta: str = ""


@dataclass
class RichSegment:
    """One piece of a reply: ordinary Markdown or a parsed rich block."""

    kind: str  # "markdown" | "quote" | "product"
    text: str = ""
    items: List[Any] = field(default_factory=list)
    complete: bool = True


def _basename(path: str) -> str:
    parts = re.split(r"[\\/]", str(path or ""))
    return parts[-1] if parts else ""


def strip_quotes(value: str) -> str:
    """Drop a matching pair of wrapping quotes / backticks."""
    v = (value or "").strip()
    for open_q, close_q in _QUOTE_PAIRS:
        if len(v) >= 2 and v.startswith(open_q) and v.endswith(close_q):
            v = v[len(open_q):len(v) - len(close_q)].strip()
    return v


def display_upload_name(path: str) -> str:
    """``report_5f0c…e9f.pdf`` → ``report.pdf`` (original upload name)."""
    base = _basename(path)
    match = _UPLOAD_HASH.search(base)
    if not match:
        return base
    return (base[:match.start()] + (match.group(2) or "")) or base


def is_upload_path(path: str) -> bool:
    """Whether ``path`` looks like a persisted upload (``<name>_<uuid>.<ext>``)."""
    return bool(_UPLOAD_HASH.search(_basename(path)))


def parse_quote_line(line: str) -> Optional[Any]:
    value = (line or "").strip()
    if not value:
        return None
    value = _BULLET.sub("", value).strip()

    search = _SEARCH_LINE.match(value)
    if search:
        body = search.group(1).strip()
        parenthesised = re.match(
            r"^(.*?)\s*\(\s*(https?://[^\s()]+)\s*\)$", body, re.IGNORECASE
        )
        if parenthesised:
            url = parenthesised.group(2)
            title = strip_quotes(parenthesised.group(1)) or _host_of(url)
            return SearchRef(title=title, url=url)
        if re.match(r"^https?://", body, re.IGNORECASE):
            return SearchRef(title=_host_of(body), url=body)
        return NoteRef(text=strip_quotes(body))

    upload = _UPLOAD_LINE.match(value)
    if upload:
        path = strip_quotes(upload.group(1))
        return UploadRef(path=path) if path else None

    return NoteRef(text=value)


def parse_product_line(line: str) -> Optional[ProductItem]:
    value = (line or "").strip()
    if not value:
        return None
    value = _BULLET.sub("", value).strip()
    if not value:
        return None

    diff = _DIFF_PAREN.match(value) or _DIFF_BARE.match(value)
    if diff:
        return ProductItem(
            path=strip_quotes(diff.group(1)),
            added=int(diff.group(2)),
            removed=int(diff.group(3)),
        )

    meta = _META_PAREN.match(value)
    if meta:
        return ProductItem(path=strip_quotes(meta.group(1)), meta=meta.group(2).strip())

    return ProductItem(path=strip_quotes(value))


def _host_of(url: str) -> str:
    match = re.match(r"^https?://([^/?#]+)", url or "", re.IGNORECASE)
    return re.sub(r"^www\.", "", match.group(1)) if match else url


def _strip_partial_fence(text: str) -> str:
    """Hide a half-typed opening fence so streaming never flashes backticks."""
    match = re.search(r"(^|\n)[ \t]{0,3}`{3}[A-Za-z]*[ \t]*$", text)
    if not match:
        return text
    token = match.group(0)[len(match.group(1)):].strip()
    letters = token.lstrip("`").lower()
    if letters and not any(tag.startswith(letters) for tag in _RICH_TAGS):
        return text
    return text[:match.start() + len(match.group(1))]


def _dedupe_quote(items: List[Any]) -> List[Any]:
    seen = set()
    kept = []
    for item in items:
        if isinstance(item, SearchRef):
            key = f"s:{item.url}"
        elif isinstance(item, UploadRef):
            key = f"u:{item.path}"
        else:
            key = f"n:{item.text}"
        if key in seen:
            continue
        seen.add(key)
        kept.append(item)
    return kept


def _dedupe_product(items: List[ProductItem]) -> List[ProductItem]:
    seen = set()
    kept = []
    for item in items:
        if item.path in seen:
            continue
        seen.add(item.path)
        kept.append(item)
    return kept


def parse_rich_segments(text: str, streaming: bool = False) -> List[RichSegment]:
    """Split a reply into Markdown chunks and parsed rich blocks.

    ``streaming=True`` keeps a partially received block visible (and strips a
    half-typed fence) instead of hiding it until the closing fence arrives.
    """
    source = _strip_partial_fence(str(text or "")) if streaming else str(text or "")
    segments: List[RichSegment] = []
    buffer: List[str] = []
    lines = source.split("\n")

    def flush() -> None:
        joined = "\n".join(buffer)
        buffer.clear()
        if joined.strip():
            segments.append(RichSegment(kind="markdown", text=joined))

    index = 0
    while index < len(lines):
        open_match = _FENCE_OPEN.match(lines[index])
        tag = (open_match.group(2) or "").lower() if open_match else ""
        if not open_match or tag not in _RICH_TAGS:
            buffer.append(lines[index])
            index += 1
            continue

        close = -1
        for probe in range(index + 1, len(lines)):
            if _FENCE_CLOSE.match(lines[probe]):
                close = probe
                break
        body = lines[index + 1: len(lines) if close == -1 else close]
        if close == -1 and streaming:
            # A closing fence that is still being typed (`` ` `` / ``` `` ```)
            # would otherwise show up as a bogus entry for a frame or two.
            while body and re.fullmatch(r" {0,3}`{1,3}[ \t]*", body[-1]):
                body.pop()
        flush()

        if tag == "quote":
            items = _dedupe_quote(
                [item for item in (parse_quote_line(line) for line in body) if item]
            )
            if items:
                segments.append(RichSegment(kind="quote", items=items,
                                            complete=close != -1))
        else:
            items = _dedupe_product(
                [item for item in (parse_product_line(line) for line in body) if item]
            )
            if items:
                segments.append(RichSegment(kind="product", items=items,
                                            complete=close != -1))

        if close == -1:
            return segments
        index = close + 1

    flush()
    return segments


def has_rich_fence(text: str) -> bool:
    """Whether any line opens a ``Quote`` / ``Product`` fence."""
    for line in str(text or "").split("\n"):
        match = _FENCE_OPEN.match(line)
        if match and (match.group(2) or "").lower() in _RICH_TAGS:
            return True
    return False


def has_rich_blocks(text: str) -> bool:
    """Whether ``text`` contains anything the rich renderers would repaint."""
    return any(seg.kind != "markdown" for seg in parse_rich_segments(text))


# --------------------------------------------------------------------------- #
# plain-text rendering (QQ, logs, clipboard)
# --------------------------------------------------------------------------- #

_LABEL_DEFAULTS: Dict[str, Dict[str, str]] = {
    "en": {
        "rich_quote_title": "Sources",
        "rich_quote_sources": "{n} results",
        "rich_quote_sources_one": "1 result",
        "rich_quote_uploads": "{n} uploads",
        "rich_quote_uploads_one": "1 upload",
        "rich_product_title": "Changed files",
        "rich_product_count": "{n} files",
        "rich_product_count_one": "1 file",
        "rich_upload_tag": "upload",
        "rich_product_total": "total +{added} -{removed}",
    },
    "zh": {
        "rich_quote_title": "引用来源",
        "rich_quote_sources": "{n} 条搜索结果",
        "rich_quote_sources_one": "1 条搜索结果",
        "rich_quote_uploads": "{n} 个上传",
        "rich_quote_uploads_one": "1 个上传",
        "rich_product_title": "变更文件",
        "rich_product_count": "{n} 个文件",
        "rich_product_count_one": "1 个文件",
        "rich_upload_tag": "用户上传",
        "rich_product_total": "合计 +{added} -{removed}",
    },
}


def count_label(labels: Dict[str, str], key: str, n: int) -> str:
    """``rich_quote_sources`` for ``n``, using the singular form when n == 1."""
    template = labels.get(f"{key}_one") if n == 1 else None
    return (template or labels[key]).format(n=n)


def is_zh(language: Optional[str]) -> bool:
    return str(language or "").lower().startswith("zh")


def block_labels(language: Optional[str] = None) -> Dict[str, str]:
    """Translated labels for both renderers (core i18n, with EN fallbacks)."""
    lang = language or "en"
    defaults = _LABEL_DEFAULTS["zh" if is_zh(lang) else "en"]
    try:
        i18n = get_i18n(lang)
    except Exception:  # pragma: no cover - i18n must never break a reply
        return dict(defaults)
    return {key: i18n.t(key, default) for key, default in defaults.items()}


def wrap_meta(language: Optional[str], text: str) -> str:
    """Wrap a subtitle in the language-appropriate brackets."""
    return f"（{text}）" if is_zh(language) else f" ({text})"


def _plain_quote(segment: RichSegment, language: Optional[str],
                 labels: Dict[str, str]) -> str:
    sources = sum(1 for item in segment.items if isinstance(item, SearchRef))
    uploads = sum(1 for item in segment.items if isinstance(item, UploadRef))
    meta = []
    if sources:
        meta.append(count_label(labels, "rich_quote_sources", sources))
    if uploads:
        meta.append(count_label(labels, "rich_quote_uploads", uploads))

    head = f"🔗 {labels['rich_quote_title']}"
    if meta:
        head += wrap_meta(language, " · ".join(meta))

    lines = [head]
    index = 0
    for item in segment.items:
        if isinstance(item, SearchRef):
            index += 1
            lines.append(f"{index}. {item.title} — {item.url}")
        elif isinstance(item, UploadRef):
            name = display_upload_name(item.path) or item.path
            # A persisted upload is shown by its original name only; any other
            # path keeps the full path because the name alone is ambiguous.
            tag = labels["rich_upload_tag"] if is_upload_path(item.path) else item.path
            lines.append(f"• {name}" + wrap_meta(language, tag))
        else:
            lines.append(f"• {item.text}")
    return "\n".join(lines)


def _plain_product(segment: RichSegment, language: Optional[str],
                   labels: Dict[str, str]) -> str:
    added = sum(item.added or 0 for item in segment.items)
    removed = sum(item.removed or 0 for item in segment.items)
    has_diff = any(item.added is not None or item.removed is not None
                   for item in segment.items)

    meta = [count_label(labels, "rich_product_count", len(segment.items))]
    if has_diff:
        meta.append(labels["rich_product_total"].format(added=added, removed=removed))
    lines = [f"📝 {labels['rich_product_title']}" + wrap_meta(language, " · ".join(meta))]

    for item in segment.items:
        line = f"• {item.path}"
        if item.added is not None or item.removed is not None:
            line += wrap_meta(language, f"+{item.added or 0} -{item.removed or 0}")
        elif item.meta:
            line += wrap_meta(language, item.meta)
        lines.append(line)
    return "\n".join(lines)


def render_plain(text: str, language: Optional[str] = None) -> str:
    """Flatten rich blocks into readable plain text (used by QQ).

    Text without rich blocks is returned unchanged. Multiple blocks are
    separated by a blank line so a chat client (or the QQ segmenter) can treat
    each one as its own paragraph.
    """
    source = str(text or "")
    if not has_rich_fence(source):
        return source
    segments = parse_rich_segments(source)

    labels = block_labels(language)
    chunks = []
    for seg in segments:
        if seg.kind == "markdown":
            chunks.append(seg.text)
        elif seg.kind == "quote":
            chunks.append(_plain_quote(seg, language, labels))
        else:
            chunks.append(_plain_product(seg, language, labels))

    joined = "\n\n".join(chunk.strip("\n") for chunk in chunks if chunk.strip())
    return re.sub(r"\n{3,}", "\n\n", joined).strip()
