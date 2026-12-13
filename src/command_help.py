"""Unified rendering for ``/help``, per-command usage, ``/plugins`` and ``/tools``.

Before this module there were three independent formatters — ``main.py``,
``ChatSession._build_cli_help`` and ``plugins/admin.py`` — each with its own
spacing, punctuation and idea of how to list aliases, plus every plugin
hand-writing ``"用法: /kb ..."`` strings. The result was a help page whose
columns never lined up as soon as a Chinese description appeared, and a dozen
incompatible usage hints.

This module owns *layout only*. It knows nothing about any particular command:
it reads the metadata the registry and the plugins expose —

* :class:`src.commands.Command` ``description`` / ``usage`` / ``subcommands`` /
  ``examples`` / ``note`` / ``aliases``;
* :attr:`src.plugin.Plugin.help_icon` / ``help_title``;
* the owning plugin of each command, via ``CommandRegistry.owner_of()``.

Two styles
----------
One data model, two renderings:

``markdown``
    The WebUI renders Markdown in the browser and the terminal CLI renders it
    through Rich. Headings, bullet lists and blockquotes carry the structure,
    so nothing depends on column alignment (Markdown collapses runs of spaces
    anyway).

``plain``
    QQ (and any other text-only frontend) would show ``##`` and ``-``
    literally. There the layout is aligned by **display width** — CJK / emoji
    count as two cells, or the columns shear the moment a Chinese character
    shows up — and decorated with emoji, which survives every transport.

:func:`style_for_platform` picks a style from the frontend behind the active
session; every ``render_*`` function takes an optional ``platform`` and
dispatches. ``resolve_platform()`` reads the UMO prefix (``cli:`` / ``web:`` /
``qq:``) when no platform is passed.

Public API::

    render_command_overview(registry, i18n)          # /help
    render_command_usage(registry, "kb", i18n)       # /help kb  (None if unknown)
    render_plugin_list(plugins, i18n)                # /plugins
    render_tool_list(tool_definitions, i18n)         # /tools
    resolve_platform() / style_for_platform() / for_platform(text)
    is_rendered_markdown(text)                       # CLI: paint it as Markdown
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple

__all__ = [
    "char_width",
    "display_width",
    "pad",
    "truncate",
    "md_heading",
    "md_quote",
    "is_help_request",
    "is_rendered_markdown",
    "resolve_platform",
    "style_for_platform",
    "for_platform",
    "render_command_overview",
    "render_command_usage",
    "render_usage_card",
    "usage_for_owner",
    "render_plugin_list",
    "render_tool_list",
]

#: Zero-advance code points that still occupy a Python character: the emoji
#: variation selector (``⚙️`` is two code points) and the ZWJ used by compound
#: emoji. Counting them would shift the column by one per icon.
_ZERO_WIDTH = frozenset({"\u200d", "\ufe0e", "\ufe0f"})

#: East-Asian-width classes rendered as two cells. ``A`` (ambiguous) is treated
#: as wide because this project's text is Chinese-first: ``⚙``/``°``/``±`` are
#: painted full-width next to CJK, and under-counting them breaks alignment
#: exactly where it matters.
_WIDE = frozenset({"W", "F", "A"})

DEFAULT_ICON = "🔹"

#: First-token values a plugin should treat as "show me the usage card".
HELP_WORDS = frozenset({"help", "帮助", "?", "？", "-h", "--help"})

#: Frontends that render Markdown. Everything else gets the plain,
#: space-aligned layout: QQ flattens text and shows Markdown syntax verbatim.
MARKDOWN_PLATFORMS = frozenset({"cli", "web"})


# --------------------------------------------------------------------------- #
# width helpers (plain style)
# --------------------------------------------------------------------------- #

def char_width(ch: str) -> int:
    """Terminal cells occupied by a single character."""
    if not ch:
        return 0
    if ch in _ZERO_WIDTH or unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in _WIDE else 1


def display_width(text: str) -> int:
    """Terminal cells occupied by ``text`` (CJK/emoji-aware).

    ``⚙️`` is two code points but one wide glyph: Unicode reports the base
    character as narrow and the ``U+FE0F`` variation selector as zero-width, so
    the pair is promoted to two cells here. Without this, every icon built from
    a text-style base would make its own line one cell narrower than the rest.
    """
    total = 0
    previous = 0
    for ch in (text or ""):
        if ch == "\ufe0f":  # emoji presentation selector
            if previous < 2:
                total += 2 - previous
                previous = 2
            continue
        width = char_width(ch)
        total += width
        previous = width
    return total


def is_help_request(args: Optional[Sequence[str]]) -> bool:
    """Whether an argument list asks for the usage card (``/<cmd> help``)."""
    if not args:
        return False
    return str(args[0]).strip().lower() in HELP_WORDS


def pad(text: str, width: int) -> str:
    """Right-pad ``text`` with spaces so it occupies ``width`` cells."""
    text = text or ""
    return text + " " * max(0, int(width) - display_width(text))


def truncate(text: str, limit: int, ellipsis: str = "…") -> str:
    """Cut ``text`` to at most ``limit`` display cells."""
    text = (text or "").replace("\n", " ").strip()
    limit = int(limit)
    if limit <= 0 or display_width(text) <= limit:
        return text
    out: List[str] = []
    used = 0
    budget = limit - display_width(ellipsis)
    for ch in text:
        w = char_width(ch)
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return "".join(out).rstrip() + ellipsis


# --------------------------------------------------------------------------- #
# i18n / platform
# --------------------------------------------------------------------------- #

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


def resolve_platform(platform: Optional[str] = None) -> str:
    """Which frontend is being served: ``cli`` / ``web`` / ``qq``.

    Prefers the UMO of the bound session (that is what the WebUI and the QQ
    adapter actually set), and falls back to the per-turn platform marker, then
    to ``cli``.
    """
    if platform:
        return str(platform).strip().lower()
    try:
        from .session_context import get_active_session

        umo = str(getattr(get_active_session(), "umo", "") or "")
        for prefix in ("web", "qq", "cli"):
            if umo.startswith(prefix + ":"):
                return prefix
    except Exception:
        pass
    try:
        from .interaction import current_platform

        return (current_platform() or "cli").strip().lower()
    except Exception:
        return "cli"


def style_for_platform(platform: Optional[str] = None) -> str:
    """``"markdown"`` or ``"plain"`` for the frontend behind ``platform``."""
    return "markdown" if resolve_platform(platform) in MARKDOWN_PLATFORMS else "plain"


def _looks_aligned(text: str) -> bool:
    """Whether ``text`` aligns anything with runs of spaces.

    Such a block is unreadable once a Markdown renderer collapses the spaces,
    so :func:`for_platform` fences it.
    """
    for line in (text or "").splitlines():
        if "  " in line.strip():
            return True
    return False


def for_platform(text: str, platform: Optional[str] = None) -> str:
    """Finalise a *hand-written* plain-text block for the frontend.

    Kept for plugins that still build their own layout: Markdown frontends
    collapse runs of spaces, so a block that aligns its columns with spaces is
    wrapped in a fenced code block there. Text produced by this module's own
    renderers never needs it — they emit real Markdown or real plain text.
    """
    body = (text or "").rstrip()
    if not body:
        return body
    if style_for_platform(platform) == "markdown" and _looks_aligned(body):
        return "```\n" + body + "\n```"
    return body


def is_rendered_markdown(text: str) -> bool:
    """Whether ``text`` is a Markdown rendering produced by this module.

    The terminal CLI prints command results verbatim (they are usually paths
    and status lines), but the pages built here must be painted as Markdown or
    the user sees literal ``##`` markers. Every Markdown rendering starts with
    a level-2 heading, which no other command output does — that is a cheap,
    safe discriminator.
    """
    return (text or "").lstrip().startswith("## ")


# --------------------------------------------------------------------------- #
# Markdown primitives
# --------------------------------------------------------------------------- #

def md_heading(level: int, text: str) -> str:
    """A Markdown heading, clamped to the six real levels."""
    level = max(1, min(6, int(level)))
    return "#" * level + " " + str(text or "").strip()


def md_quote(text: str) -> str:
    """A Markdown blockquote, one source line per line."""
    lines = str(text or "").splitlines() or [""]
    return "\n".join("> " + line if line.strip() else ">" for line in lines)


def _md_aliased_label(label: str) -> str:
    """``/kb, /knowledge`` -> ```/kb```, ```/knowledge```."""
    parts = [p.strip() for p in str(label or "").split(",") if p.strip()]
    return ", ".join(f"`{part}`" for part in parts)


def _md_code(label: str) -> str:
    return f"`{str(label or '').strip()}`"


def _md_item(label: str, description: str = "", aliased: bool = False) -> str:
    """``- `/kb` — 管理知识库`` (a list entry with an optional description)."""
    code = _md_aliased_label(label) if aliased else _md_code(label)
    line = f"- {code}"
    if description:
        line += f" — {description}"
    return line


# --------------------------------------------------------------------------- #
# command metadata helpers
# --------------------------------------------------------------------------- #

def _command_label(cmd: Any) -> str:
    """``/kb, /knowledge`` — the name column."""
    label = "/" + str(getattr(cmd, "name", "?"))
    aliases = [str(a) for a in (getattr(cmd, "aliases", None) or []) if a]
    if aliases:
        label += ", " + ", ".join("/" + a for a in aliases)
    return label


def _plugin_icon(owner: Any) -> str:
    icon = getattr(owner, "help_icon", "") if owner is not None else ""
    return str(icon or DEFAULT_ICON)


def _plugin_title(owner: Any) -> str:
    name = str(getattr(owner, "name", "") or "")
    title = str(getattr(owner, "help_title", "") or "")
    return title or name or "?"


def _group_commands(registry: Any) -> Tuple[List[Any], List[Tuple[Any, List[Any]]]]:
    """Split registered commands into ``(core, [(owner, [commands]), ...])``.

    Commands are deduplicated by object identity (the registry stores one entry
    per alias) and sorted by name inside each group.
    """
    core: List[Any] = []
    groups: Dict[str, Tuple[Any, List[Any]]] = {}
    order: List[str] = []
    seen: set = set()
    for cmd in registry.list_all():
        if id(cmd) in seen:
            continue
        seen.add(id(cmd))
        owner = None
        try:
            owner = registry.owner_of(cmd.name)
        except Exception:
            owner = None
        if owner is None:
            core.append(cmd)
            continue
        key = str(getattr(owner, "name", "") or "")
        if key not in groups:
            groups[key] = (owner, [])
            order.append(key)
        groups[key][1].append(cmd)

    core.sort(key=lambda c: str(getattr(c, "name", "")))
    ordered: List[Tuple[Any, List[Any]]] = []
    for key in order:
        owner, cmds = groups[key]
        cmds.sort(key=lambda c: str(getattr(c, "name", "")))
        ordered.append((owner, cmds))
    # Plugin groups are ordered by their display title so localised titles
    # (知识库 / 管理) read naturally instead of sorting by ASCII plugin keys.
    ordered.sort(key=lambda item: _plugin_title(item[0]))
    return core, ordered


def _group_header(owner: Any) -> str:
    """``知识库 · knowledge_base`` (title alone when it already is the name)."""
    name = str(getattr(owner, "name", "") or "")
    title = _plugin_title(owner)
    return title if title == name or not name else f"{title} · {name}"


# --------------------------------------------------------------------------- #
# /help — the overview
# --------------------------------------------------------------------------- #

def render_command_overview(registry: Any, i18n: Any = None,
                            platform: Optional[str] = None,
                            extra_commands: Optional[Sequence[Tuple[str, Sequence[str], str]]] = None,
                            ) -> str:
    """Render the full command list, grouped by owning plugin.

    ``extra_commands`` documents commands a frontend handles itself and that are
    therefore not in the registry (the CLI's ``/exit`` and ``/clear``). Each
    entry is ``(name, aliases, description)``; they are listed under the core
    group.
    """
    core, groups = _group_commands(registry)
    extras = [
        (str(name), [str(a) for a in (aliases or []) if a], str(desc or ""))
        for name, aliases, desc in (extra_commands or [])
    ]

    # (icon, header, [(label, description), ...])
    blocks_data: List[Tuple[str, str, List[Tuple[str, str]]]] = []
    group_count = len(groups)

    if core or extras:
        rows: List[Tuple[str, str]] = [
            (_command_label(cmd), str(getattr(cmd, "description", "") or ""))
            for cmd in core
        ]
        for name, aliases, desc in extras:
            label = "/" + name
            if aliases:
                label += ", " + ", ".join("/" + a for a in aliases)
            rows.append((label, desc))
        blocks_data.append(("⚙️", _tr(i18n, "help_core", _i18n_t("command_help_09ceea7644", "内置")), rows))

    for owner, cmds in groups:
        rows = [
            (_command_label(cmd), str(getattr(cmd, "description", "") or ""))
            for cmd in cmds
        ]
        blocks_data.append((_plugin_icon(owner), _group_header(owner), rows))

    if not blocks_data:
        return _empty_note(i18n, "no_commands", _i18n_t("command_help_64223e6cc7", "没有已注册的命令。"), platform)

    total = sum(len(rows) for _, _, rows in blocks_data)
    summary = _tr(i18n, "help_summary",
                  _i18n_t("command_help_1e33aeb872", "{plugins} 个插件 / {commands} 条命令"),
                  plugins=group_count or 1, commands=total)
    title = _tr(i18n, "help_title", _i18n_t("command_help_3d8e3dbb1b", "可用命令"))
    hint = _tr(i18n, "help_hint",
               _i18n_t("command_help_2be6d5a302", "输入 /help <命令> 查看详细用法，例如 /help kb"))

    if style_for_platform(platform) == "markdown":
        parts: List[str] = [md_heading(2, f"📋 {title} · {summary}")]
        for icon, header, rows in blocks_data:
            parts.append(md_heading(3, f"{icon} {header}"))
            parts.append("\n".join(
                _md_item(label, desc, aliased=True) for label, desc in rows
            ))
        parts.append(md_quote(f"💡 {hint}"))
        return "\n\n".join(parts)

    width = max(
        (display_width(label) for _, _, rows in blocks_data for label, _ in rows),
        default=0,
    )

    blocks: List[str] = [f"📋 {title} · {summary}"]
    for icon, header, rows in blocks_data:
        lines = [f"{icon} {header}"]
        for label, desc in rows:
            line = f"  {icon} {pad(label, width)}"
            if desc:
                line += f"  {desc}"
            lines.append(line.rstrip())
        blocks.append("\n".join(lines))

    blocks.append(f"💡 {hint}")
    return "\n\n".join(blocks)


# --------------------------------------------------------------------------- #
# /help <command> — the usage card
# --------------------------------------------------------------------------- #

def _usage_rows(cmd: Any, name: str) -> List[Tuple[str, str]]:
    """``(syntax, description)`` rows for one command's ``用法`` section."""
    base = "/" + name
    rows: List[Tuple[str, str]] = []
    subcommands = [(str(s or ""), str(d or ""))
                   for s, d in (getattr(cmd, "subcommands", None) or [])]
    usage = str(getattr(cmd, "usage", "") or "").strip()
    if subcommands:
        for syntax, sub_desc in subcommands:
            rows.append((f"{base} {syntax}".rstrip() if syntax else base, sub_desc))
        if usage:
            # A command can be both "lists its own actions" and take a free-form
            # argument set; show the latter first so it is not lost.
            rows.insert(0, (f"{base} {usage}".rstrip(), ""))
    elif usage:
        rows.append((f"{base} {usage}".rstrip(), ""))
    else:
        rows.append((base, ""))
    return rows


def render_usage_card(cmd: Any, icon: str = "", i18n: Any = None,
                      platform: Optional[str] = None) -> str:
    """Render one command's usage card (also used by ``/<cmd> help``)."""
    name = str(getattr(cmd, "name", "?"))
    desc = str(getattr(cmd, "description", "") or "").strip()
    icon = icon or DEFAULT_ICON
    aliases = [str(a) for a in (getattr(cmd, "aliases", None) or []) if a]
    rows = _usage_rows(cmd, name)
    examples = [str(e).strip() for e in (getattr(cmd, "examples", None) or [])
                if str(e).strip()]
    note = str(getattr(cmd, "note", "") or "").strip()

    heading = f"{icon} /{name}"
    if desc:
        heading += f" — {desc}"

    if style_for_platform(platform) == "markdown":
        parts: List[str] = [md_heading(2, heading)]
        if aliases:
            parts.append(
                f"**{_tr(i18n, 'help_aliases', '别名')}：** " +
                ", ".join(f"`/{a}`" for a in aliases)
            )
        parts.append(md_heading(3, _tr(i18n, "help_usage", _i18n_t("command_help_2b6d0251df", "用法"))))
        parts.append("\n".join(_md_item(label, d) for label, d in rows))
        if examples:
            parts.append(md_heading(3, _tr(i18n, "help_examples", _i18n_t("command_help_30fd4ed55b", "示例"))))
            parts.append("\n".join(f"- {_md_code(e)}" for e in examples))
        if note:
            parts.append(md_heading(3, _tr(i18n, "help_notes", _i18n_t("command_help_26670dda42", "说明"))))
            parts.append(note)
        return "\n\n".join(parts)

    parts = [heading]
    if aliases:
        parts.append(
            _tr(i18n, "help_aliases", _i18n_t("command_help_ec537c546d", "别名")) + "：" +
            ", ".join("/" + a for a in aliases)
        )

    width = max((display_width(label) for label, _ in rows), default=0)
    usage_lines = [_tr(i18n, "help_usage", _i18n_t("command_help_2b6d0251df", "用法"))]
    for label, row_desc in rows:
        line = "  " + pad(label, width)
        if row_desc:
            line += f"  {row_desc}"
        usage_lines.append(line.rstrip())
    parts.append("\n".join(usage_lines))

    if examples:
        lines = [_tr(i18n, "help_examples", _i18n_t("command_help_30fd4ed55b", "示例"))]
        lines.extend(f"  {example}" for example in examples)
        parts.append("\n".join(lines))

    if note:
        lines = [_tr(i18n, "help_notes", _i18n_t("command_help_26670dda42", "说明"))]
        lines.extend("  " + line if line.strip() else ""
                     for line in note.splitlines())
        parts.append("\n".join(lines))

    return "\n\n".join(parts)


def render_command_usage(registry: Any, name: str, i18n: Any = None,
                         platform: Optional[str] = None) -> Optional[str]:
    """Usage card for ``name`` (or an alias), or ``None`` when unknown.

    Returns ``None`` for commands hidden by the active profile/mode as well;
    callers that need to distinguish "does not exist" from "not enabled" should
    use :meth:`CommandRegistry.resolve` first.
    """
    query = str(name or "").lstrip("/").strip()
    if not query:
        return None
    cmd = registry.get(query)
    if cmd is None:
        return None
    owner = None
    try:
        owner = registry.owner_of(cmd.name)
    except Exception:
        owner = None
    return render_usage_card(cmd, icon=_plugin_icon(owner), i18n=i18n,
                             platform=platform)


def usage_for_owner(ctx: Any, name: str, fallback: str = "") -> str:
    """Render ``name``'s usage card from a ``PluginContext``, or ``fallback``.

    This is what plugins call when they are invoked with no arguments or with a
    ``help`` word, so ``/kb``, ``/kb help`` and ``/help kb`` all agree. Stub
    contexts (tests) that expose no ``command_registry`` degrade to
    ``fallback`` instead of raising.
    """
    registry = getattr(ctx, "command_registry", None)
    if registry is not None:
        try:
            text = render_command_usage(registry, name,
                                        i18n=getattr(ctx, "i18n", None))
        except Exception:
            text = None
        if text:
            return text
    return fallback


# --------------------------------------------------------------------------- #
# /plugins and /tools
# --------------------------------------------------------------------------- #

def _empty_note(i18n: Any, key: str, default: str,
                platform: Optional[str]) -> str:
    return for_platform(_tr(i18n, key, default), platform)


def render_plugin_list(plugins: Sequence[Any], i18n: Any = None,
                       platform: Optional[str] = None) -> str:
    """List of loaded plugins (icon + name + description)."""
    entries: List[Tuple[str, str, str]] = []
    for plugin in sorted(plugins, key=lambda p: str(getattr(p, "name", ""))):
        name = str(getattr(plugin, "name", "") or "?")
        entries.append((_plugin_icon(plugin), name,
                        str(getattr(plugin, "description", "") or "")))
    if not entries:
        return _empty_note(i18n, "no_plugins", _i18n_t("command_help_7635f598de", "没有已加载的插件。"), platform)

    title = _tr(i18n, "plugins_title", _i18n_t("command_help_9324c77cb7", "已加载的插件"))

    if style_for_platform(platform) == "markdown":
        parts = [md_heading(2, f"🔌 {title} · {len(entries)}")]
        items = []
        for icon, name, desc in entries:
            line = f"- {icon} **{name}**"
            if desc:
                line += f" — {desc}"
            items.append(line)
        parts.append("\n".join(items))
        return "\n\n".join(parts)

    width = max(display_width(f"{icon} {name}") for icon, name, _ in entries)
    lines = [f"🔌 {title} · {len(entries)}"]
    for icon, name, desc in entries:
        label = f"{icon} {name}"
        line = "  " + pad(label, width)
        if desc:
            line += f"  {desc}"
        lines.append(line.rstrip())
    return "\n".join(lines)


def render_tool_list(tools: Sequence[Any], i18n: Any = None,
                     platform: Optional[str] = None,
                     max_description: int = 60) -> str:
    """List of registered tools (name + single-line description)."""
    rows: List[Tuple[str, str]] = []
    for tool in tools or []:
        entry = tool if isinstance(tool, dict) else getattr(tool, "__dict__", {})
        func = entry.get("function", entry) if isinstance(entry, dict) else {}
        name = str(func.get("name") or entry.get("name") or "?")
        desc = str(func.get("description") or entry.get("description") or "")
        desc = desc.splitlines()[0].strip() if desc else ""
        rows.append((name, truncate(desc, max_description)))
    if not rows:
        return _empty_note(i18n, "no_tools", _i18n_t("command_help_8140fd7fa5", "没有已注册的工具。"), platform)

    title = _tr(i18n, "tools_title", _i18n_t("command_help_52ff3ca07b", "已注册的工具"))

    if style_for_platform(platform) == "markdown":
        parts = [md_heading(2, f"🔧 {title} · {len(rows)}")]
        items = []
        for name, desc in rows:
            line = f"- **{name}**"
            if desc:
                line += f" — {desc}"
            items.append(line)
        parts.append("\n".join(items))
        return "\n\n".join(parts)

    width = max(display_width(name) for name, _ in rows)
    lines = [f"🔧 {title} · {len(rows)}"]
    for name, desc in rows:
        line = "  " + pad(name, width)
        if desc:
            line += f"  {desc}"
        lines.append(line.rstrip())
    return "\n".join(lines)
