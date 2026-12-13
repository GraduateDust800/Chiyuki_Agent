import time
from typing import Any, List, Optional

from rich.console import Console, Group
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .reply_blocks import (
    SearchRef,
    UploadRef,
    block_labels,
    count_label,
    has_rich_fence,
    display_upload_name,
    is_upload_path,
    parse_rich_segments,
)


def _quote_panel(segment, labels) -> Panel:
    """Render a ``Quote`` block as a source list."""
    table = Table.grid(padding=(0, 1))
    table.add_column(overflow="fold")

    index = 0
    for item in segment.items:
        if isinstance(item, SearchRef):
            index += 1
            row = Text()
            row.append(f"{index}. ", style="bold cyan")
            row.append(item.title, style="bold")
            row.append("\n")
            row.append(item.url, style="blue underline")
            table.add_row(row)
        elif isinstance(item, UploadRef):
            name = display_upload_name(item.path) or item.path
            row = Text()
            row.append("• ", style="cyan")
            row.append(name, style="bold")
            if is_upload_path(item.path):
                # Persisted uploads carry a 32-char uuid; the stored path would
                # be unreadable noise, so show the original name only.
                row.append(f"  {labels['rich_upload_tag']}", style="dim")
            elif item.path and item.path != name:
                # Any other path is a real local file: keep it, it is openable.
                row.append(f"  {item.path}", style="dim")
            table.add_row(row)
        else:
            table.add_row(Text(item.text, style="dim"))

    sources = sum(1 for item in segment.items if isinstance(item, SearchRef))
    uploads = sum(1 for item in segment.items if isinstance(item, UploadRef))
    meta = []
    if sources:
        meta.append(count_label(labels, "rich_quote_sources", sources))
    if uploads:
        meta.append(count_label(labels, "rich_quote_uploads", uploads))

    title = Text("🔗 ", style="bold cyan")
    title.append(labels["rich_quote_title"], style="bold cyan")
    if meta:
        title.append(" · " + " · ".join(meta), style="dim cyan")
    if not segment.complete:
        title.append(" · …", style="dim")
    return Panel(table, title=title, title_align="left",
                 border_style="cyan", padding=(0, 1))


def _product_panel(segment, labels) -> Panel:
    """Render a ``Product`` block as a path / +adds / -dels table."""
    table = Table.grid(padding=(0, 1))
    table.add_column(overflow="fold")
    table.add_column(justify="right", no_wrap=True)
    table.add_column(justify="right", no_wrap=True)

    for item in segment.items:
        path = Text(item.path)
        if item.added is None and item.removed is None and item.meta:
            path.append(f"  ({item.meta})", style="dim")
        added = (Text(f"+{item.added}", style="green")
                 if item.added is not None else Text(""))
        removed = (Text(f"-{item.removed}", style="red")
                   if item.removed is not None else Text(""))
        table.add_row(path, added, removed)

    has_diff = any(item.added is not None or item.removed is not None
                   for item in segment.items)
    meta = [count_label(labels, "rich_product_count", len(segment.items))]
    if has_diff:
        meta.append(labels["rich_product_total"].format(
            added=sum(item.added or 0 for item in segment.items),
            removed=sum(item.removed or 0 for item in segment.items),
        ))

    title = Text("📝 ", style="bold cyan")
    title.append(labels["rich_product_title"], style="bold cyan")
    title.append(" · " + " · ".join(meta), style="dim cyan")
    if not segment.complete:
        title.append(" · …", style="dim")
    return Panel(table, title=title, title_align="left",
                 border_style="cyan", padding=(0, 1))


def build_reply_renderable(text: str, streaming: bool = False,
                           language: Optional[str] = None) -> Any:
    """Turn a reply into a Rich renderable.

    Ordinary Markdown stays a :class:`Markdown` (so the terminal keeps links,
    code highlighting, ...); each rich block is painted as a panel. While
    ``streaming`` a half-received block is shown as it fills in.
    """
    segments = parse_rich_segments(text or "", streaming=streaming)
    if not streaming and not has_rich_fence(text or ""):
        return Markdown(text or "")

    labels = block_labels(language)
    parts: List[Any] = []
    for segment in segments:
        if segment.kind == "markdown":
            if segment.text.strip():
                parts.append(Markdown(segment.text))
        elif segment.kind == "quote":
            parts.append(_quote_panel(segment, labels))
        else:
            parts.append(_product_panel(segment, labels))

    if not parts:
        # Only an empty rich block was present: paint nothing rather than
        # falling back to the raw fences.
        return Markdown("")
    return parts[0] if len(parts) == 1 else Group(*parts)


def print_markdown(text: str, console: Optional[Console] = None) -> None:
    """Print a command result through the Markdown renderer.

    Used for the command pages built by :mod:`src.command_help` (``/help``,
    ``/plugins``, ``/tools``, ``/mode``): they are Markdown, and the terminal
    would otherwise show literal ``##`` heading markers. Rich blocks are still
    painted as panels, the way replies are.
    """
    console = console or Console()
    try:
        console.print(build_reply_renderable(text or ""))
    except Exception:
        console.print(Text(text or ""))


class LiveMarkdownRenderer:
    def __init__(
        self,
        char_delay: float = 0.01,
        refresh_per_second: int = 60,
        console: Optional[Console] = None,
        i18n: Optional[Any] = None,
    ):
        self.console = console or Console()
        self.char_delay = char_delay
        # ``char_delay=0`` means "no typewriter": keep the arithmetic finite.
        self._delay = char_delay if char_delay and char_delay > 0 else 1e-6
        self.refresh_per_second = refresh_per_second
        self.language = getattr(i18n, "language", None)
        self._live: Optional[Live] = None
        self._buffer: str = ""
        self._start_time: float = 0.0

    def start(self, title: str = "Response") -> None:
        self._buffer = ""
        self._start_time = time.monotonic()
        self._live = Live(
            Panel(Text("", style="dim"), title=title, border_style="blue"),
            console=self.console,
            refresh_per_second=self.refresh_per_second,
            vertical_overflow="visible",
        )
        self._live.start()

    def extend(self, text: str) -> None:
        if not text:
            return
        self._buffer += text
        target_end = self._start_time + len(self._buffer) * self._delay
        while True:
            now = time.monotonic()
            if now >= target_end:
                break
            self._render(show_cursor=True)
            remaining = target_end - now
            time.sleep(min(remaining, self._delay))

    def _render(self, show_cursor: bool = False) -> None:
        if self._live is None:
            return
        elapsed = time.monotonic() - self._start_time
        visible_count = int(elapsed / self._delay)
        if visible_count > len(self._buffer):
            visible_count = len(self._buffer)
        display = self._buffer[:visible_count]
        streaming = visible_count < len(self._buffer)
        if show_cursor and streaming:
            display += " ▌"
        try:
            body = build_reply_renderable(
                display, streaming=streaming, language=self.language)
            self._live.update(Panel(body))
        except Exception:
            self._live.update(Panel(Text(display)))

    def stop(self) -> str:
        if self._live:
            target_end = self._start_time + len(self._buffer) * self._delay
            now = time.monotonic()
            if now < target_end:
                time.sleep(target_end - now)
            self._render(show_cursor=False)
            self._live.stop()
            self._live = None
        return self._buffer
