"""Paged rendering of the active session's transcript (``/history``).

``ChatSession.conversation_history`` is what the model can actually see, so it
is the honest answer to *"what does this session still remember?"*:

* ``user`` / ``assistant`` entries as the frontend appended them — the WebUI
  adds a clean ``display`` text and ``attachments`` records on top of the
  model-facing content;
* the single placeholder ``context_compactor`` leaves behind when it summarizes
  older turns. It is an XML wrapper that must never reach the user verbatim,
  because the summary is the only surviving trace of the messages it replaced;
* nothing else. Tool calls and their results only exist inside one turn, and
  core history trimming (``max_history_messages``) drops what no longer fits —
  which is exactly why the entries are numbered relative to the *current*
  history rather than to the whole conversation ever held.

Keeping the layout here (instead of in ``plugins/admin.py``) means the command
handler stays a thin adapter and the pagination / truncation rules can be unit
tested without a session (:mod:`tests.test_history_view`).

Two styles, one data model
--------------------------
``markdown`` — WebUI and CLI. The CLI paints a result as Markdown when it starts
with a level-2 heading (:func:`src.command_help.is_rendered_markdown`), which is
why the header is always ``## …``.

``plain`` — QQ and other text-only transports, which would show ``**`` and ``##``
literally. Entries are framed with ``【】`` and separated by blank lines.

Paging
------
Page **1 is the newest** page; a bigger number goes further back. Entries inside
a page stay chronological (oldest first), so a page reads like the tail of a
chat log. ``#n`` is the absolute position: ``#1`` is the oldest message still in
context.

Public API::

    render_history_page(messages, page=1, page_size=None, platform=None, i18n=None)
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import re
from typing import Any, List, Optional, Sequence, Tuple

from .command_help import md_heading, md_quote, style_for_platform

__all__ = [
    "MARKDOWN_PAGE_SIZE",
    "PLAIN_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "render_history_page",
]

#: Default entries per page. The WebUI/CLI render Markdown with breathing room
#: between entries, QQ is a phone screen where 10 already fills a message.
MARKDOWN_PAGE_SIZE = 20
PLAIN_PAGE_SIZE = 10

#: Hard cap, whatever the user asks for: a single command result must not turn
#: into a multi-megabyte socket frame / QQ message.
MAX_PAGE_SIZE = 50

#: Per-entry character budget. Long assistant answers are clipped; the user can
#: always ask for the message itself from the model, and ``/history`` is for
#: orientation, not for archival storage.
ENTRY_CHARS = {"markdown": 400, "plain": 250}
#: A compaction placeholder deserves more room: it is the only record of the
#: messages it replaced.
SUMMARY_CHARS = {"markdown": 1000, "plain": 600}

#: The placeholder written by ``context_compactor``: an XML wrapper holding the
#: number of summarized messages and the summary itself.
_SUMMARY_RE = re.compile(
    r'<conversation_summary\s+messages="(\d+)"\s*>(.*?)</conversation_summary>',
    re.DOTALL | re.IGNORECASE,
)
#: Wrapper tags (from this module and the workspace digest) that carry machine
#: framing rather than content.
_WRAPPER_RE = re.compile(
    r"</?\s*(?:context_injection|conversation_summary|workspace_sessions)\b[^>]*>",
    re.IGNORECASE,
)
_BLANK_LINES_RE = re.compile(r"\n{3,}")

_ROLE_ICON = {
    "user": "👤",
    "assistant": "🤖",
    "tool": "🔧",
    "system": "⚙️",
}
_ROLE_TEXT = {
    "user": ("history_role_user", "用户"),
    "assistant": ("history_role_assistant", "助手"),
    "tool": ("history_role_tool", "工具"),
    "system": ("history_role_system", "系统"),
}


def _tr(i18n: Any, key: str, default: str, **kwargs) -> str:
    if i18n is not None:
        try:
            return i18n.t(key, default=default, **kwargs)
        except Exception:
            pass
    try:
        return default.format(**kwargs)
    except Exception:
        return default


def _clip(text: str, limit: int) -> str:
    """Cut ``text`` to ``limit`` characters, keeping its line structure."""
    text = str(text or "")
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def _content_text(content: Any) -> str:
    """Flatten a message ``content`` (plain string or multimodal list)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "image_url" or item.get("image_url"):
                    parts.append(_i18n_t("history_view_4f622a639d", "[图片]"))
                elif item.get("text"):
                    parts.append(str(item["text"]))
            elif item:
                parts.append(str(item))
        return "\n".join(part for part in parts if part)
    return str(content)


def _attachments_text(entry: dict, i18n: Any) -> str:
    """``📎 附件：a.png、b.pdf`` for the records a frontend stored."""
    names: List[str] = []
    for att in entry.get("attachments") or []:
        if not isinstance(att, dict):
            continue
        name = str(att.get("name") or att.get("path") or att.get("id") or "").strip()
        if not name:
            continue
        icon = "🖼️" if str(att.get("kind") or "").lower() == "image" else "📎"
        names.append(f"{icon} {name}")
    if not names:
        return ""
    label = _tr(i18n, "history_attachments", _i18n_t("history_view_99f6fe6c41", "附件"))
    return f"{label}：{'、'.join(names)}"


def _tool_calls_text(entry: dict, i18n: Any) -> str:
    calls: List[str] = []
    for call in entry.get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        fn = call.get("function") or {}
        name = str(fn.get("name") or "?").strip()
        args = fn.get("arguments")
        calls.append(f"{name}({args})" if args else name)
    if not calls:
        return ""
    return _tr(i18n, "history_tool_calls", _i18n_t("history_view_b3255fec87", "工具调用：{calls}"),
               calls="; ".join(calls))


def _summary_block(text: str) -> Optional[Tuple[int, str]]:
    """``(count, body)`` when ``text`` is a compaction placeholder."""
    match = _SUMMARY_RE.search(text or "")
    if not match:
        return None
    try:
        count = int(match.group(1) or 0)
    except (TypeError, ValueError):
        count = 0
    body = _WRAPPER_RE.sub("", match.group(2) or "").strip()
    return count, body


def _label(entry: dict, summary: Optional[Tuple[int, str]], i18n: Any) -> str:
    """``👤 用户`` / ``🗜️ 已压缩 · 早期 12 条消息的摘要``."""
    if summary is not None:
        count, _body = summary
        return "🗜️ " + _tr(i18n, "history_compacted",
                            _i18n_t("history_view_768ac81907", "已压缩 · 早期 {count} 条消息的摘要"), count=count)
    role = str(entry.get("role") or "").strip().lower()
    key, default = _ROLE_TEXT.get(role, ("history_role_unknown", _i18n_t("history_view_d9c32a4c3d", "未知")))
    return f"{_ROLE_ICON.get(role, '❔')} {_tr(i18n, key, default)}"


def _body(entry: dict, summary: Optional[Tuple[int, str]], style: str,
          i18n: Any) -> str:
    content = _content_text(entry.get("content"))
    display = entry.get("display")
    if isinstance(display, str) and display.strip():
        # The WebUI stores the clean text the user typed separately from the
        # model-facing content (file contents, injected context).
        text = display.strip()
    elif summary is not None:
        text = summary[1]
    else:
        text = _WRAPPER_RE.sub("", content).strip()

    extras = [
        part for part in (
            _attachments_text(entry, i18n),
            _tool_calls_text(entry, i18n),
        ) if part
    ]
    body = "\n".join([text] + extras).strip()
    if not body:
        body = _tr(i18n, "history_empty_message", _i18n_t("history_view_87cf374f1f", "（空消息）"))

    limit = (SUMMARY_CHARS if summary is not None else ENTRY_CHARS).get(style, 400)
    return _BLANK_LINES_RE.sub("\n\n", _clip(body, limit))


def render_history_page(messages: Optional[Sequence[Any]] = None, page: int = 1,
                        page_size: Optional[int] = None,
                        platform: Optional[str] = None,
                        i18n: Any = None) -> str:
    """Render one page of ``messages`` for the frontend behind ``platform``.

    ``platform`` defaults to the one of the bound session (``cli`` / ``web`` /
    ``qq``). Out-of-range pages and an empty history return a one-line notice
    instead of raising, because both are ordinary user input.
    """
    style = style_for_platform(platform)
    entries = [msg for msg in (messages or []) if isinstance(msg, dict)]
    total = len(entries)
    if total == 0:
        return _tr(i18n, "history_empty", _i18n_t("history_view_002898ea64", "当前会话还没有对话记录。"))

    default_size = MARKDOWN_PAGE_SIZE if style == "markdown" else PLAIN_PAGE_SIZE
    try:
        size = int(page_size) if page_size else default_size
    except (TypeError, ValueError):
        size = default_size
    size = max(1, min(MAX_PAGE_SIZE, size))

    try:
        page = int(page or 1)
    except (TypeError, ValueError):
        page = 1
    pages = max(1, (total + size - 1) // size)
    if page < 1 or page > pages:
        return _tr(i18n, "history_page_out_of_range",
                   _i18n_t("history_view_d036a004a1", "页码超出范围：当前共 {pages} 页（共 {total} 条）。"
                   "用 /history 1 查看最新一页。"),
                   pages=pages, total=total)

    end = total - (page - 1) * size
    start = max(0, end - size)
    chunk = entries[start:end]

    title = _tr(i18n, "history_title", _i18n_t("history_view_8d104761ce", "对话记录"))
    meta = _tr(i18n, "history_page_meta",
               _i18n_t("history_view_624f2ad54e", "第 {page}/{pages} 页 · 共 {total} 条（#{first}–#{last}）"),
               page=page, pages=pages, total=total,
               first=start + 1, last=end)

    if style == "markdown":
        parts: List[str] = [md_heading(2, f"📜 {title} · {meta}")]
        for offset, entry in enumerate(chunk):
            index = start + offset + 1
            summary = _summary_block(_content_text(entry.get("content")))
            parts.append(
                f"**#{index} · {_label(entry, summary, i18n)}**\n"
                f"{_body(entry, summary, style, i18n)}"
            )
        parts.append(md_quote("💡 " + _hints(page, pages, i18n)))
        return "\n\n".join(parts)

    parts = [f"📜 {title} · {meta}"]
    for offset, entry in enumerate(chunk):
        index = start + offset + 1
        summary = _summary_block(_content_text(entry.get("content")))
        parts.append(
            f"【#{index} · {_label(entry, summary, i18n)}】\n"
            f"{_body(entry, summary, style, i18n)}"
        )
    parts.append("💡 " + _hints(page, pages, i18n))
    return "\n\n".join(parts)


def _hints(page: int, pages: int, i18n: Any) -> str:
    """Footer navigation: where to go next, plus the one caveat worth stating."""
    hints: List[str] = []
    if page < pages:
        hints.append(_tr(i18n, "history_hint_older",
                         _i18n_t("history_view_8b4cbd5e2e", "更早的记录：/history {page}"), page=page + 1))
    if page > 1:
        hints.append(_tr(i18n, "history_hint_newer",
                         _i18n_t("history_view_c0f3a74466", "更新的记录：/history {page}"), page=page - 1))
    if page == 1:
        hints.append(_tr(i18n, "history_hint_latest", _i18n_t("history_view_8fb5059943", "第 1 页是最新的一页")))
    hints.append(_tr(i18n, "history_hint_truncated", _i18n_t("history_view_7acaf297bc", "长消息会被截断")))
    return " · ".join(hints)
