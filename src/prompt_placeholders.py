"""Placeholder substitution for persona (character) system prompts.

A persona's ``system_prompt`` - edited on the WebUI persona page, on the core
config page or by hand in ``config.json`` / ``data/plugin_data/Web/personas.json``
/ ``data/config_profiles/profiles.json`` - may contain ``{PLACEHOLDER}`` tokens
(also spelled ``{{PLACEHOLDER}}``). Right before the text is handed to the
model, :func:`render_prompt` swaps every *known* token for its real value:

* static facts about this run: ``{CHARACTER_ID}``, ``{BOT_NAME}``, ``{MODEL}``,
  ``{MODE}`` / ``{MODE_NAME}``, ``{WORKSPACE}``, ``{USER}``, ``{HOSTNAME}``,
  ``{PLATFORM}``, ``{DISTRO}``, ``{DE}``;
* the wall clock: ``{DATE}``, ``{TIME}``, ``{DATETIME}``, ``{WEEKDAY}``,
  ``{TIMEZONE}``.

Rules that keep this safe to switch on for every persona:

* Only upper-case identifiers are tokens (``[A-Z][A-Z0-9_]*``). Lower-case
  braces such as ``{name}`` - used by other template layers (i18n strings, the
  long-term-memory prompt, waifu templates) - are never touched.
* An unknown token is left exactly as written, so a prompt that documents a
  placeholder or contains a brace the model should see literally survives.
* Substitution is a plain ``str.replace`` per key, never ``str.format``: a
  stray ``{`` in the prompt cannot raise, and a value is never re-parsed.

The clock tokens are opt-in per persona. The built-in part of the system
message stays clock-free so provider prefix caches keep hitting (see
``tests/test_prompt_cache.py``); a persona that uses ``{TIME}`` deliberately
gives that up for itself.
"""
from __future__ import annotations

import os
import platform
import re
from datetime import datetime
from typing import Dict, Mapping, Optional

# ``{{NAME}}`` (the spelling the waifu-mode templates use) or ``{NAME}``.
_TOKEN_RE = re.compile(r"\{\{([A-Z][A-Z0-9_]*)\}\}|\{([A-Z][A-Z0-9_]*)\}")

STATIC_PLACEHOLDERS = (
    "CHARACTER_ID", "BOT_NAME", "MODEL", "MODE", "MODE_NAME", "WORKSPACE",
    "USER", "HOSTNAME", "PLATFORM", "DISTRO", "DE",
)
CLOCK_PLACEHOLDERS = ("DATE", "TIME", "DATETIME", "WEEKDAY", "TIMEZONE")
PLACEHOLDER_NAMES = STATIC_PLACEHOLDERS + CLOCK_PLACEHOLDERS


def _os_release_pretty_name() -> str:
    try:
        with open("/etc/os-release", encoding="utf-8") as fh:
            for line in fh:
                key, _, value = line.partition("=")
                if key.strip() == "PRETTY_NAME":
                    return value.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _user() -> str:
    try:
        return os.getlogin()
    except OSError:
        return os.environ.get("USER") or os.environ.get("LOGNAME") or ""


def build_context(
    *,
    character_id: str = "",
    bot_name: str = "",
    model: str = "",
    mode: str = "",
    mode_name: str = "",
    workspace: str = "",
    now: Optional[datetime] = None,
    environ: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """Map every supported placeholder name to its current value.

    ``environ`` / ``now`` exist for tests; at runtime the process environment
    and the local wall clock are used.
    """
    environ = os.environ if environ is None else environ
    now = now or datetime.now().astimezone()
    de = ""
    for key in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION"):
        de = (environ.get(key) or "").strip()
        if de:
            break
    return {
        "CHARACTER_ID": character_id or "",
        "BOT_NAME": bot_name or character_id or "",
        "MODEL": model or "",
        "MODE": mode or "",
        "MODE_NAME": mode_name or mode or "",
        "WORKSPACE": workspace or "",
        "USER": _user(),
        "HOSTNAME": platform.node() or "",
        "PLATFORM": f"{platform.system()} {platform.release()}".strip(),
        "DISTRO": _os_release_pretty_name(),
        "DE": de,
        "DATE": now.strftime("%Y-%m-%d"),
        "TIME": now.strftime("%H:%M:%S"),
        "DATETIME": now.strftime("%Y-%m-%d %H:%M:%S"),
        "WEEKDAY": now.strftime("%A"),
        "TIMEZONE": now.tzname() or "",
    }


def find_placeholders(text: str) -> list:
    """Names of the ``{TOKEN}`` spellings used in ``text`` (known or not)."""
    seen = []
    for double, single in _TOKEN_RE.findall(text or ""):
        name = double or single
        if name not in seen:
            seen.append(name)
    return seen


def render_prompt(template: str, context: Mapping[str, str]) -> str:
    """Replace known placeholders in ``template``; unknown ones are kept."""
    if not template or "{" not in template:
        return template or ""

    def _sub(match: "re.Match[str]") -> str:
        name = match.group(1) or match.group(2)
        if name in context:
            value = context.get(name)
            return value if value is not None else match.group(0)
        return match.group(0)

    return _TOKEN_RE.sub(_sub, template)
