"""Plugin configuration discovery, editing and reload for the WebUI.

Exposes a small, safe surface around ``plugins/config/<plugin>/`` files plus the
root ``config.json``. All paths are validated to stay inside those roots.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("web_ui")

import io
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_ROOT = _PROJECT_ROOT / "plugins" / "config"
CORE_CONFIG = _PROJECT_ROOT / "config.json"
WEB_CONFIG = CONFIG_ROOT / "web" / "config.json"

# Config directory name -> actual plugin name (when they differ).
_PLUGIN_NAME_ALIASES = {
    "web": "web_ui",
}

_EDITABLE_SUFFIXES = (".yaml", ".yml", ".json")

# Non-config assets that belong to the "Global config" section. Editing is
# source-only (no structured form), so they are matched by exact relative path.
_GLOBAL_TEXT_FILES = {
    "plugins/web_ui/static/custom-script.js": "javascript",
    "plugins/web_ui/static/custom-style.css": "css",
}
_TEXT_FORMATS = {"javascript", "css", "text"}


class ConfigError(Exception):
    pass


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _resolve(rel_path: str) -> Path:
    """Resolve a client-supplied relative path to an editable config file."""
    rel = (rel_path or "").strip().lstrip("/").replace("\\", "/")
    if not rel:
        raise ConfigError(_i18n_t("web_ui_cde05b3f61", "缺少配置路径"))
    candidate = (_PROJECT_ROOT / rel).resolve()

    if candidate == CORE_CONFIG.resolve():
        return candidate
    if rel in _GLOBAL_TEXT_FILES and candidate.is_file():
        return candidate
    if _is_under(candidate, CONFIG_ROOT) and candidate.suffix.lower() in _EDITABLE_SUFFIXES:
        return candidate
    raise ConfigError(_i18n_t("web_ui_e1f3ffb51f", "不允许访问的路径: {0}", (rel_path)))


def _detect_format(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".json":
        return "json"
    if suffix in (".yaml", ".yml"):
        return "yaml"
    if suffix == ".js":
        return "javascript"
    if suffix == ".css":
        return "css"
    return "text"


# --------------------------------------------------------------------- yaml io
# ruamel.yaml is optional; when present it lets a form save keep the Chinese
# comments and field order in the original file. Without it we fall back to
# PyYAML (values still work, comments are regenerated away).

def _ruamel():
    try:
        from ruamel.yaml import YAML
        return YAML
    except Exception:
        return None


def _to_plain(node: Any) -> Any:
    """Convert a ruamel CommentedMap/Seq (or any mapping/sequence) to plain
    JSON-serialisable structures for the browser."""
    if isinstance(node, dict):
        return {str(k): _to_plain(v) for k, v in node.items()}
    if isinstance(node, (list, tuple)):
        return [_to_plain(v) for v in node]
    return node


def _extract_yaml_hints(text: str) -> Dict[str, str]:
    """Map ``dotted.path -> comment`` by walking the source text.

    ruamel attaches a standalone comment to the *previous* key, which is
    confusing for a form UI. Reading the raw lines gives the natural
    "comment above the key describes that key" semantics instead.
    """
    import re

    hints: Dict[str, str] = {}
    stack: List[Tuple[int, str]] = []
    pending: List[str] = []
    key_re = re.compile(r'^(?P<key>[^:#][^:]*):(?:\s|$)')

    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            pending = []
            continue
        indent = len(line) - len(line.lstrip(" "))
        if stripped.startswith("#"):
            pending.append(stripped.lstrip("#").strip())
            continue

        comment = " ".join(part for part in pending if part).strip()
        pending = []

        if stripped.startswith("-"):
            continue

        match = key_re.match(stripped)
        if not match:
            continue
        key = match.group("key").strip().strip('"').strip("'")
        while stack and stack[-1][0] >= indent:
            stack.pop()
        path = ".".join([name for _, name in stack] + [key])
        if comment:
            hints[path] = comment
        stack.append((indent, key))

    return hints


# ---------------------------------------------------------------- config_ui
# ``config_ui`` is a *presentation-only* block inside a plugin's config file.
# It never reaches the plugin, and it is stripped from the structured data the
# visual form edits (then merged back on save so a form save can't drop it).

UI_KEY = "config_ui"
_CSS_SUFFIXES = (".css",)


def _read_ui_css(raw: Dict[str, Any], base_dir: Optional[Path]) -> Optional[str]:
    """Resolve ``config_ui.css_file`` to the file's text.

    Paths must resolve inside ``plugins/config``; bare names are relative to the
    config file's own directory, so ``css_file: ui.css`` sits next to
    ``config.yaml`` where you'd expect it.
    """
    css_file = raw.get("css_file")
    if css_file is None or css_file == "":
        return None
    if not isinstance(css_file, str):
        raise ConfigError(_i18n_t("web_ui_7618db846e", "config_ui.css_file 必须是字符串路径"))

    rel = css_file.strip().replace("\\", "/")
    if not rel:
        return None
    if Path(rel).is_absolute() or rel.startswith("~"):
        raise ConfigError(_i18n_t("web_ui_cf38558340", "css_file 不允许使用绝对路径: {0}", (css_file)))

    if rel.startswith("plugins/"):
        candidate = (_PROJECT_ROOT / rel).resolve()
    else:
        candidate = ((base_dir or CONFIG_ROOT) / rel).resolve()

    if not _is_under(candidate, CONFIG_ROOT):
        raise ConfigError(_i18n_t("web_ui_bf4da47d09", "css_file 必须位于 plugins/config 内: {0}", (css_file)))
    if candidate.suffix.lower() not in _CSS_SUFFIXES:
        raise ConfigError(_i18n_t("web_ui_46bb6b8dac", "css_file 只支持 .css 文件: {0}", (css_file)))
    if not candidate.is_file():
        raise ConfigError(_i18n_t("web_ui_0599363639", "css_file 不存在: {0}", (css_file)))
    return candidate.read_text(encoding="utf-8")


def _extract_ui(data: Any, base_dir: Optional[Path] = None) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Pull ``config_ui`` out of parsed config data.

    Returns ``(schema, error)``. ``error`` is only set when the block exists but
    is unusable as a whole; recoverable problems (e.g. a missing ``css_file``)
    are reported in ``schema["_errors"]`` so the page still renders.
    """
    if not isinstance(data, dict) or UI_KEY not in data:
        return None, None

    raw = data.get(UI_KEY)
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        return None, _i18n_t("web_ui_d63a1f265c", "config_ui 必须是一个对象（例如 config_ui: { title: ... }）")

    schema: Dict[str, Any] = _to_plain(raw)
    errors: List[str] = []

    file_css: Optional[str] = None
    try:
        file_css = _read_ui_css(schema, base_dir)
    except ConfigError as exc:
        errors.append(str(exc))

    inline_css = schema.get("css")
    if inline_css is not None and not isinstance(inline_css, str):
        errors.append(_i18n_t("web_ui_8029c6dc70", "config_ui.css 必须是字符串"))
        inline_css = None

    parts = [part for part in (inline_css, file_css) if part]
    if parts:
        schema["css"] = "\n".join(parts)
    elif "css" in schema:
        schema.pop("css", None)

    if errors:
        schema["_errors"] = errors
    return schema, None


def _strip_ui(data: Any) -> Any:
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if str(k) != UI_KEY}
    return data


def _strip_ui_hints(hints: Dict[str, str]) -> Dict[str, str]:
    return {k: v for k, v in hints.items()
            if k != UI_KEY and not k.startswith(UI_KEY + ".")}


def _block_span(text: str, key: str) -> Optional[Tuple[int, int]]:
    """Line span of a top-level ``key:`` block (up to the next top-level key)."""
    lines = text.splitlines(keepends=True)
    start: Optional[int] = None
    for index, line in enumerate(lines):
        if re.match(rf'^{re.escape(key)}\s*:', line):
            start = index
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        # A new top-level mapping key ends the block. Continuation lines are
        # indented; top-level comments stay inside the block.
        if re.match(r'^[^\s#][^:]*:', lines[index]):
            end = index
            break
    return start, end


def _restore_block(original: str, dumped: str, key: str) -> str:
    src_span = _block_span(original, key)
    dst_span = _block_span(dumped, key)
    if not src_span or not dst_span:
        return dumped
    src_lines = original.splitlines(keepends=True)
    dst_lines = dumped.splitlines(keepends=True)
    block = "".join(src_lines[src_span[0]:src_span[1]])
    if block and not block.endswith("\n"):
        block += "\n"
    return "".join(dst_lines[:dst_span[0]]) + block + "".join(dst_lines[dst_span[1]:])


def _existing_ui(path: Path, fmt: str) -> Any:
    """Read the on-disk ``config_ui`` block (used to re-inject it on save)."""
    try:
        text = path.read_text(encoding="utf-8")
        if fmt == "json":
            doc = json.loads(text)
        else:
            doc, _doc = _load_yaml(text)
        if isinstance(doc, dict):
            return doc.get(UI_KEY)
    except Exception:
        return None
    return None


def _file_has_ui(path: Path) -> bool:
    """Cheap scan for a top-level ``config_ui`` key without full parsing."""
    try:
        pattern = re.compile(rf'^\s*"?{re.escape(UI_KEY)}"?\s*:')
        for line in path.read_text(encoding="utf-8").splitlines():
            if pattern.match(line):
                return True
    except Exception:
        return False
    return False


def _yaml_rt(*, preserve_quotes: bool = True, null_explicit: bool = False):
    """A round-trip YAML instance configured to match the project's style.

    ruamel defaults to "indentless" sequences, which would reformat every
    hand-written list on save. ``sequence=4, offset=2`` reproduces the common
    ``key:\n  - item`` layout byte-for-byte, so untouched files don't churn.
    """
    from ruamel.yaml import YAML

    y = YAML()
    y.preserve_quotes = preserve_quotes
    y.indent(mapping=2, sequence=4, offset=2)
    if null_explicit:
        # Only files that already spell ``null`` explicitly get it back;
        # files using an empty value keep that style.
        y.representer.add_representer(
            type(None),
            lambda representer, _data: representer.represent_scalar(
                "tag:yaml.org,2002:null", "null"),
        )
    return y


def _load_yaml(text: str) -> Tuple[Any, Any]:
    """Return ``(plain_data, ruamel_document)``. The document is ``None`` when
    ruamel is unavailable."""
    YAML = _ruamel()
    if YAML is not None:
        y = _yaml_rt()
        doc = y.load(text)
        return _to_plain(doc), doc
    import yaml
    return yaml.safe_load(text), None


def _apply_data(node: Any, data: Any, keep: frozenset = frozenset()) -> Any:
    """Recursively push ``data`` onto a ruamel document, mutating in place so
    that comments/order attached to untouched nodes survive.

    ``keep`` lists top-level keys that must never be touched (``config_ui``:
    the form didn't see it, so the on-disk value wins). Untouched nodes are
    left completely alone, which avoids gratuitously reformatting hand-written
    YAML lists.
    """
    from ruamel.yaml.comments import CommentedMap

    if isinstance(node, dict) and isinstance(data, dict):
        for key in list(node.keys()):
            if str(key) not in data and str(key) not in keep:
                del node[key]
        for key, value in data.items():
            if str(key) in keep:
                continue
            if key in node and _to_plain(node[key]) == _to_plain(value):
                continue
            if key in node and isinstance(node[key], (dict, list)) \
                    and isinstance(value, (dict, list)):
                _apply_data(node[key], value, keep)
            else:
                node[key] = value
        return node
    if isinstance(node, list) and isinstance(data, list):
        if _to_plain(node) == _to_plain(data):
            return node
        node[:] = list(data)
        return node
    if node is None or not isinstance(node, (dict, list)):
        fresh = CommentedMap() if isinstance(data, dict) else data
        if isinstance(data, dict):
            return _apply_data(fresh, data, keep)
        return data
    return node


def _dump_yaml(path: Path, data: Any, keep: frozenset = frozenset()) -> str:
    YAML = _ruamel()
    if YAML is not None:
        original = path.read_text(encoding="utf-8")
        y = _yaml_rt(null_explicit=bool(
            re.search(r'^\s*[^#\n]+:\s*null\s*(?:#.*)?$', original, re.M)))
        doc = y.load(original)
        doc = _apply_data(doc, data, keep)
        buf = io.StringIO()
        y.dump(doc, buf)
        dumped = buf.getvalue()
        # ruamel re-emits flow maps/spacing in its own style. ``config_ui`` is
        # hand-written documentation, so splice its original text back in.
        return _restore_block(original, dumped, UI_KEY)
    import yaml
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False,
                          default_flow_style=False)


def _json_indent(text: str) -> int:
    for line in text.splitlines()[1:]:
        stripped = line.lstrip()
        if stripped and len(stripped) != len(line):
            return len(line) - len(stripped)
    return 2


def _validate(content: str, fmt: str) -> None:
    if fmt in _TEXT_FORMATS:
        return
    try:
        if fmt == "json":
            json.loads(content)
        else:
            import yaml
            yaml.safe_load(content)
    except Exception as exc:
        raise ConfigError(_i18n_t("web_ui_1bc390328c", "格式错误: {0}", (exc)))


def _file_info(path: Path) -> Dict[str, Any]:
    stat = path.stat()
    return {
        "name": path.name,
        "path": str(path.relative_to(_PROJECT_ROOT)).replace(os.sep, "/"),
        "format": _detect_format(path),
        "size": stat.st_size,
        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
    }


def _plugin_for_config_dir(name: str) -> str:
    return _PLUGIN_NAME_ALIASES.get(name, name)


def list_entries(plugin_manager: Optional[Any] = None,
                 include_core: bool = False) -> Dict[str, Any]:
    """Return the editable configuration tree grouped by plugin."""
    loaded_names: set = set()
    if plugin_manager is not None:
        try:
            loaded_names = {p.name for p in plugin_manager.plugins}
        except Exception:
            loaded_names = set()

    groups: List[Dict[str, Any]] = []

    if CONFIG_ROOT.is_dir():
        for entry in sorted(CONFIG_ROOT.iterdir()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            files = [
                _file_info(f) for f in sorted(entry.iterdir())
                if f.is_file() and f.suffix.lower() in _EDITABLE_SUFFIXES
            ]
            if not files:
                continue
            plugin_name = _plugin_for_config_dir(entry.name)
            groups.append({
                "id": entry.name,
                "name": entry.name,
                "plugin": plugin_name,
                "files": files,
                "loaded": plugin_name in loaded_names,
                "custom_ui": any(
                    _file_has_ui(f) for f in sorted(entry.iterdir())
                    if f.is_file() and f.suffix.lower() in _EDITABLE_SUFFIXES
                ),
            })

    if include_core and CORE_CONFIG.exists():
        groups.append({
            "id": "core",
            "name": "core",
            "plugin": None,
            "files": [_file_info(CORE_CONFIG)],
            "loaded": True,
        })

    return {"groups": groups}


def list_global() -> Dict[str, Any]:
    """Files managed by the "Global config" section: core + custom assets."""
    files: List[Dict[str, Any]] = []
    if CORE_CONFIG.exists():
        files.append(_file_info(CORE_CONFIG))
    for rel in _GLOBAL_TEXT_FILES:
        path = _PROJECT_ROOT / rel
        if path.is_file():
            files.append(_file_info(path))
    return {"files": files}


def get_web_username() -> str:
    try:
        data = json.loads(WEB_CONFIG.read_text(encoding="utf-8"))
        return str((data.get("user") or {}).get("name") or "")
    except Exception:
        return ""


def _read_web_config() -> Dict[str, Any]:
    try:
        data = json.loads(WEB_CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


# --------------------------------------------------------------- accounts auth
AUTH_DEFAULTS: Dict[str, Any] = {
    "enabled": True,
    "allow_registration": True,
    "registration_code": "",
    "cookie_days": 30,
    "cookie_secure": False,
}

_AUTH_BOOL_KEYS = ("enabled", "allow_registration", "cookie_secure")


def get_auth_config() -> Dict[str, Any]:
    """The ``auth`` section of the WebUI config, with defaults filled in."""
    raw = _read_web_config().get("auth")
    section = raw if isinstance(raw, dict) else {}
    result = dict(AUTH_DEFAULTS)
    for key in AUTH_DEFAULTS:
        if key in section:
            result[key] = section[key]
    for key in _AUTH_BOOL_KEYS:
        result[key] = bool(result[key])
    try:
        result["cookie_days"] = max(1, min(365, int(result["cookie_days"])))
    except (TypeError, ValueError):
        result["cookie_days"] = AUTH_DEFAULTS["cookie_days"]
    result["registration_code"] = str(result.get("registration_code") or "")
    return result


def set_auth_config(values: Dict[str, Any]) -> Dict[str, Any]:
    """Merge ``values`` into the ``auth`` section and persist the file."""
    if not isinstance(values, dict):
        raise ConfigError(_i18n_t("web_ui_4f32bdb685", "无效的请求体"))
    try:
        original = WEB_CONFIG.read_text(encoding="utf-8")
        data = json.loads(original)
    except Exception:
        original = "{}"
        data = {}
    if not isinstance(data, dict):
        data = {}
    section = data.get("auth")
    if not isinstance(section, dict):
        section = {}
    for key in AUTH_DEFAULTS:
        if key not in values:
            continue
        if key in _AUTH_BOOL_KEYS:
            section[key] = bool(values[key])
        elif key == "cookie_days":
            try:
                section[key] = max(1, min(365, int(values[key])))
            except (TypeError, ValueError):
                raise ConfigError(_i18n_t("web_ui_fc8371463b", "cookie_days 必须是数字"))
        else:
            section[key] = str(values[key] or "")
    data["auth"] = section
    WEB_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(
        WEB_CONFIG,
        json.dumps(data, ensure_ascii=False, indent=_json_indent(original)) + "\n",
    )
    return get_auth_config()


# Defaults / hard cap for the "type while the model is busy" queue.
QUEUE_DEFAULTS = {"max_pending": 5, "batch": True}
QUEUE_MAX_LIMIT = 50


def get_queue_settings() -> Dict[str, Any]:
    """Limits of the pending-message queue of a running turn.

    Read on every enqueue (not cached) so editing it from the settings panel
    takes effect on the next message instead of after a restart.
    """
    raw = _read_web_config().get("queue")
    section = raw if isinstance(raw, dict) else {}
    try:
        max_pending = int(section.get("max_pending", QUEUE_DEFAULTS["max_pending"]))
    except (TypeError, ValueError):
        max_pending = QUEUE_DEFAULTS["max_pending"]
    max_pending = max(1, min(max_pending, QUEUE_MAX_LIMIT))
    return {
        "max_pending": max_pending,
        "batch": bool(section.get("batch", QUEUE_DEFAULTS["batch"])),
    }


def set_queue_settings(max_pending: Optional[int] = None,
                       batch: Optional[bool] = None) -> Dict[str, Any]:
    current = get_queue_settings()
    if max_pending is None and batch is None:
        return current
    next_max = current["max_pending"]
    next_batch = current["batch"]
    if max_pending is not None:
        try:
            next_max = int(max_pending)
        except (TypeError, ValueError):
            raise ConfigError(_i18n_t("web_ui_fe51226607", "排队上限必须是数字"))
        next_max = max(1, min(next_max, QUEUE_MAX_LIMIT))
    if batch is not None:
        next_batch = bool(batch)
    try:
        original = WEB_CONFIG.read_text(encoding="utf-8")
        data = json.loads(original)
    except Exception:
        original = "{}"
        data = {}
    if not isinstance(data, dict):
        data = {}
    section = data.get("queue")
    if not isinstance(section, dict):
        section = {}
    section["max_pending"] = next_max
    section["batch"] = next_batch
    data["queue"] = section
    WEB_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(
        WEB_CONFIG,
        json.dumps(data, ensure_ascii=False, indent=_json_indent(original)) + "\n",
    )
    return {"max_pending": next_max, "batch": next_batch}


# Whether a brand-new WebUI conversation starts by inheriting the
# ``<workspace_sessions>`` background digests of its workspace. Off by default:
# a "new session" should not look like it remembers another conversation.
SESSION_DEFAULTS = {"inherit_workspace_digest": False}


def get_session_settings() -> Dict[str, Any]:
    """Defaults applied when the WebUI creates a session.

    Read on every creation (not cached) so editing ``web/config.json`` changes
    behaviour for the next new session without a restart. Existing sessions keep
    their own per-session flag.
    """
    raw = _read_web_config().get("session")
    section = raw if isinstance(raw, dict) else {}
    return {
        "inherit_workspace_digest": bool(
            section.get("inherit_workspace_digest",
                        SESSION_DEFAULTS["inherit_workspace_digest"])
        ),
    }


def get_general() -> Dict[str, Any]:
    thinking = True
    try:
        data = json.loads(CORE_CONFIG.read_text(encoding="utf-8"))
        thinking = bool(data.get("thinking_summarize", True))
    except Exception:
        pass
    queue = get_queue_settings()
    return {
        "web_username": get_web_username(),
        "thinking_summarize": thinking,
        "queue_max": queue["max_pending"],
        "queue_batch": queue["batch"],
    }


def set_general(web_username: Optional[str] = None,
                thinking_summarize: Optional[bool] = None,
                queue_max: Optional[int] = None,
                queue_batch: Optional[bool] = None) -> Dict[str, Any]:
    if web_username is not None:
        try:
            original = WEB_CONFIG.read_text(encoding="utf-8")
            data = json.loads(original)
        except Exception:
            original = "{}"
            data = {}
        if not isinstance(data, dict):
            data = {}
        user = data.get("user")
        if not isinstance(user, dict):
            user = {}
        user["name"] = str(web_username)
        data["user"] = user
        WEB_CONFIG.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(
            WEB_CONFIG,
            json.dumps(data, ensure_ascii=False, indent=_json_indent(original)) + "\n",
        )

    if thinking_summarize is not None:
        try:
            original = CORE_CONFIG.read_text(encoding="utf-8")
            data = json.loads(original)
        except Exception:
            original = "{}"
            data = {}
        if not isinstance(data, dict):
            data = {}
        data["thinking_summarize"] = bool(thinking_summarize)
        _atomic_write(
            CORE_CONFIG,
            json.dumps(data, ensure_ascii=False, indent=_json_indent(original)) + "\n",
        )

    if queue_max is not None or queue_batch is not None:
        set_queue_settings(max_pending=queue_max, batch=queue_batch)

    return get_general()


def _parse_content(content: str, fmt: str) -> Tuple[Any, Dict[str, str], Optional[str]]:
    data: Any = None
    hints: Dict[str, str] = {}
    error: Optional[str] = None
    try:
        if fmt == "json":
            data = json.loads(content)
        else:
            data, _doc = _load_yaml(content)
            hints = _extract_yaml_hints(content)
    except Exception as exc:
        error = str(exc)
    return data, hints, error


def _read_payload(content: str, fmt: str, base_dir: Optional[Path] = None) -> Dict[str, Any]:
    if fmt in _TEXT_FORMATS:
        return {
            "format": fmt,
            "content": content,
            "data": None,
            "hints": {},
            "editable": False,
            "parse_error": None,
            "ui": None,
            "ui_error": None,
        }
    data, hints, error = _parse_content(content, fmt)
    ui, ui_error = _extract_ui(data, base_dir)
    ui_hints = _strip_ui_hints(hints)
    return {
        "format": fmt,
        "content": content,
        "data": _strip_ui(data),
        "hints": ui_hints,
        "editable": error is None and isinstance(data, (dict, list)),
        "parse_error": error,
        "ui": ui,
        "ui_error": ui_error,
    }


def parse(rel_path: str, content: str) -> Dict[str, Any]:
    """Parse arbitrary (possibly unsaved) content for the visual editor."""
    path = _resolve(rel_path)
    return _read_payload(content, _detect_format(path), path.parent)


def read(rel_path: str) -> Dict[str, Any]:
    path = _resolve(rel_path)
    if not path.is_file():
        raise ConfigError(_i18n_t("web_ui_e5950fd7f2", "文件不存在: {0}", (rel_path)))
    content = path.read_text(encoding="utf-8")
    rel = str(path.relative_to(_PROJECT_ROOT)).replace(os.sep, "/")
    payload = _read_payload(content, _detect_format(path), path.parent)
    return {"path": rel, **payload}


def write(rel_path: str, content: str) -> Dict[str, Any]:
    path = _resolve(rel_path)
    if not path.is_file():
        raise ConfigError(_i18n_t("web_ui_e5950fd7f2", "文件不存在: {0}", (rel_path)))
    fmt = _detect_format(path)
    _validate(content, fmt)
    _atomic_write(path, content)
    return {"path": str(path.relative_to(_PROJECT_ROOT)).replace(os.sep, "/"), "format": fmt}


def write_struct(rel_path: str, data: Any) -> Dict[str, Any]:
    """Serialise structured data (from the visual form) back to disk."""
    path = _resolve(rel_path)
    if not path.is_file():
        raise ConfigError(_i18n_t("web_ui_e5950fd7f2", "文件不存在: {0}", (rel_path)))
    fmt = _detect_format(path)
    if fmt in _TEXT_FORMATS:
        raise ConfigError(_i18n_t("web_ui_2f097eb8d7", "该文件不支持表单编辑，请使用源码模式"))
    if not isinstance(data, (dict, list)):
        raise ConfigError(_i18n_t("web_ui_bc7bb390a3", "配置根节点必须是对象或数组"))

    # The visual form never receives ``config_ui`` (it describes the form
    # itself). JSON has no comment-preserving merge, so put the on-disk block
    # back for that format; YAML keeps the original node in place via ``keep``.
    if fmt == "json" and isinstance(data, dict):
        on_disk_ui = _existing_ui(path, fmt)
        if on_disk_ui is not None:
            data = dict(data)
            data[UI_KEY] = on_disk_ui

    if fmt == "json":
        original = path.read_text(encoding="utf-8")
        content = json.dumps(data, ensure_ascii=False, indent=_json_indent(original)) + "\n"
    else:
        try:
            content = _dump_yaml(path, data, frozenset({UI_KEY}))
        except Exception as exc:
            raise ConfigError(_i18n_t("web_ui_b77124367c", "序列化失败: {0}", (exc)))

    _validate(content, fmt)
    _atomic_write(path, content)
    return {"path": str(path.relative_to(_PROJECT_ROOT)).replace(os.sep, "/"), "format": fmt}


def _atomic_write(path: Path, content: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def reload_plugin(plugin_manager: Optional[Any], rel_path: str) -> Dict[str, Any]:
    """Reload the plugin that owns an edited config file."""
    path = _resolve(rel_path)
    if plugin_manager is None:
        return {"ok": False, "note": _i18n_t("web_ui_651e1c076a", "插件管理器不可用，重启后生效")}

    if path == CORE_CONFIG.resolve():
        return {"ok": True, "hot": False, "note": _i18n_t("web_ui_d272b9a10f", "核心配置将在重启后生效")}

    try:
        rel_to_config = path.relative_to(CONFIG_ROOT)
    except ValueError:
        return {"ok": True, "hot": False, "note": _i18n_t("web_ui_95acb04d3c", "无法确定所属插件，重启后生效")}

    config_dir = rel_to_config.parts[0] if rel_to_config.parts else ""
    plugin_name = _plugin_for_config_dir(config_dir)
    try:
        result = plugin_manager.reload_plugin(plugin_name)
    except Exception as exc:
        return {"ok": False, "note": _i18n_t("web_ui_200401b322", "重载失败: {0}", (exc))}
    if result.get("ok"):
        return {"ok": True, "hot": True, "note": _i18n_t("web_ui_93160d0524", "配置已保存并重载")}
    return {"ok": False, "note": result.get("error", _i18n_t("web_ui_8d5cd74545", "重载失败"))}
