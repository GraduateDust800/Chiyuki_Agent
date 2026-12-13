"""Surgical edits to ``plugins/config/qq_adapter/config.yaml``.

The chat-facing admin commands (``/blacklist``, ``/whitelist``,
``/probability``) change the adapter config while the bot is running. Rewriting
the file with ``yaml.safe_dump`` would throw away the hand-written comments and
layout that document every option, so this module edits the *text* instead: it
replaces only the affected key line (plus the list items that belong to it) and
leaves every other byte - comments, blank lines, ordering, the ``config_ui``
block - untouched.

Only two levels are supported (``section:`` -> ``key:``), which is exactly the
shape of the keys these commands own::

    access:
      group_whitelist: ['1065818150']
      user_blacklist:
        - '3846613703'

    trigger:
      reply_probability: 0.5

Everything is verified with ``yaml.safe_load`` before it is written, and the
file is replaced atomically, so a bug here can never leave a broken config on
disk.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.logger import get_logger

log = get_logger("qq_adapter")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "qq_adapter" / "config.yaml"

# ``section:`` at column 0 (optionally followed by a comment).
_TOP_KEY_RE = re.compile(r"^(?P<key>[^\s#][^:#]*?)\s*:\s*(?:#.*)?$")
# ``  key: value`` inside a section.
_KEY_LINE_RE = re.compile(r"^(?P<indent>[ \t]+)(?P<key>[A-Za-z0-9_.\-]+)\s*:\s*(?P<value>.*)$")
# A list item line: ``    - '123'``
_LIST_ITEM_RE = re.compile(r"^[ \t]+-[ \t]*")

_INDENT = "  "


class ConfigWriteError(Exception):
    """Raised when a config edit cannot be applied safely."""


# --------------------------------------------------------------- rendering


def _quote(text: str) -> str:
    """Single-quote a YAML scalar, escaping embedded quotes."""
    return "'" + str(text).replace("'", "''") + "'"


def _render(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        # ``repr`` keeps 1.0 as ``1.0`` and 0.35 as ``0.35`` instead of
        # collapsing them into ints / long float tails.
        return repr(round(float(value), 4)) if isinstance(value, float) else str(value)
    if isinstance(value, (list, tuple)):
        items = [str(item).strip() for item in value if str(item).strip()]
        return "[" + ", ".join(_quote(item) for item in items) + "]"
    text = str(value)
    return _quote(text)


# ------------------------------------------------------------ line surgery


def _section_bounds(lines: List[str], section: str) -> Optional[Tuple[int, int]]:
    """``(header index, end index)`` of a top-level section, or ``None``."""
    start: Optional[int] = None
    for index, line in enumerate(lines):
        if start is None:
            match = _TOP_KEY_RE.match(line)
            if match and match.group("key").strip() == section:
                start = index
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if line[:1] not in (" ", "\t"):
            # Next top-level key.
            return start, index
    return (start, len(lines)) if start is not None else None


def _section_indent(lines: List[str], start: int, end: int) -> str:
    for line in lines[start + 1:end]:
        if line[:1] in (" ", "\t") and line.strip() and not line.lstrip().startswith("#"):
            return line[: len(line) - len(line.lstrip())]
    return _INDENT


def _key_line_index(lines: List[str], start: int, end: int, key: str) -> Optional[int]:
    for index in range(start + 1, end):
        match = _KEY_LINE_RE.match(lines[index])
        if match and match.group("key") == key:
            return index
    return None


def _apply_one(lines: List[str], section: str, key: str, value: Any) -> List[str]:
    bounds = _section_bounds(lines, section)
    if bounds is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(f"{section}:")
        lines.append(f"{_INDENT}{key}: {_render(value)}")
        return lines

    start, end = bounds
    index = _key_line_index(lines, start, end, key)
    if index is None:
        indent = _section_indent(lines, start, end)
        lines.insert(start + 1, f"{indent}{key}: {_render(value)}")
        return lines

    indent = _KEY_LINE_RE.match(lines[index]).group("indent")
    old_value = _KEY_LINE_RE.match(lines[index]).group("value").strip()
    replace_end = index + 1
    if not old_value or old_value.startswith("#"):
        # The old value lives on the following ``- item`` lines; they belong to
        # this key and must go with it.
        while replace_end < end and _LIST_ITEM_RE.match(lines[replace_end]):
            replace_end += 1
    lines[index:replace_end] = [f"{indent}{key}: {_render(value)}"]
    return lines


def _normalise(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    return value


def _verify(text: str, updates: Dict[str, Dict[str, Any]]) -> None:
    """Parse the edited text and make sure every value landed as intended."""
    import yaml

    try:
        data = yaml.safe_load(text) or {}
    except Exception as exc:
        raise ConfigWriteError(_i18n_t("qq_adapter_550c852b0e", "配置校验失败（YAML 无法解析）: {0}", (exc))) from exc
    if not isinstance(data, dict):
        raise ConfigWriteError(_i18n_t("qq_adapter_08b872c66f", "配置校验失败：顶层不是映射"))
    for section, values in updates.items():
        node = data.get(section)
        if not isinstance(node, dict):
            raise ConfigWriteError(_i18n_t("qq_adapter_39ce0dac41", "配置校验失败：缺少 {0}", (section)))
        for key, expected in values.items():
            actual = node.get(key)
            if _normalise(actual) != _normalise(expected):
                raise ConfigWriteError(
                    f"配置校验失败：{section}.{key} 期望 {expected!r} 实际 {actual!r}")


def read_config(path: Optional[Path] = None) -> Dict[str, Any]:
    """Load the raw YAML file (``{}`` when missing or unreadable)."""
    target = Path(path) if path else CONFIG_PATH
    try:
        import yaml

        data = yaml.safe_load(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def update_config(updates: Dict[str, Dict[str, Any]],
                  path: Optional[Path] = None) -> bool:
    """Apply ``{section: {key: value}}`` to the config file.

    Returns ``True`` when the file changed. Raises :class:`ConfigWriteError`
    when the edit cannot be verified - in that case the file is left as it was.
    """
    if not updates:
        return False
    target = Path(path) if path else CONFIG_PATH
    try:
        original = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        original = ""
    except Exception as exc:
        raise ConfigWriteError(_i18n_t("qq_adapter_32a4de579e", "读取配置失败: {0}", (exc))) from exc

    lines = original.splitlines()
    for section, values in updates.items():
        for key, value in values.items():
            lines = _apply_one(lines, section, key, value)
    text = "\n".join(lines).rstrip("\n") + "\n"
    _verify(text, updates)
    if text == original:
        return False

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(target)
    except Exception as exc:
        raise ConfigWriteError(_i18n_t("qq_adapter_6d9f073b77", "写入配置失败: {0}", (exc))) from exc
    log.info(_i18n_t("qq_adapter_f047b9ae15", "qq_adapter 配置已更新: %s"), ", ".join(
        f"{section}.{key}" for section, values in updates.items() for key in values))
    return True
