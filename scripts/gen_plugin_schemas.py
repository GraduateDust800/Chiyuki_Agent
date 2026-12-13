#!/usr/bin/env python3
"""Generate ``plugins/<plugin>/config.schema.yaml`` from an existing config.

One-off migration helper (kept for future plugins): it reads
``plugins/config/<plugin>/config.yaml`` -- values, comments and the optional
``config_ui`` block -- and writes a schema that reproduces the same file when
``plugins/config/<plugin>/`` is missing. Existing schemas are never touched
unless ``--force`` is passed.

Usage::

    python scripts/gen_plugin_schemas.py            # write missing schemas
    python scripts/gen_plugin_schemas.py --check    # report only
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "plugins"
CONFIG_ROOT = PLUGINS / "config"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.web_ui.settings import _extract_yaml_hints  # noqa: E402

# A developer's local config may contain API keys, OneBot tokens, QQ numbers or
# LAN addresses. Generated schemas are committed, so blank those defaults and
# scrub description text. ``scripts/sanitize_plugin_schemas.py`` does the same
# thing as a standalone pass for existing files.
_SENSITIVE_KEYS = {
    "api_key", "apikey", "access_token", "refresh_token", "token", "secret",
    "password", "passwd", "cookie", "cookies", "session_token", "sessdata",
    "registration_code", "invite_code", "client_secret",
}
_PERSONAL_LIST_KEYS = {
    "group_whitelist", "group_blacklist", "user_whitelist", "user_blacklist",
    "admins", "super_admins", "owners", "allowed_groups", "allowed_users",
    "group_ids", "user_ids", "bot_qq", "banned_users",
}
_PERSONAL_STRING_KEYS = {"public_base_url", "bot_qq", "uin"}
_SECRET_TEXT = re.compile(r"\b(?:sk-[A-Za-z0-9]{16,}|[A-Fa-f0-9]{32,})\b")
_QQ_TEXT = re.compile(r"(?<!\d)([1-9]\d{8,10})(?!\d)")
_IP_TEXT = re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b")


def _scrub_text(text: str) -> str:
    text = _SECRET_TEXT.sub("", text)
    text = _QQ_TEXT.sub("123456789", text)
    text = _IP_TEXT.sub("192.168.1.100", text)
    return text


def _safe_default(key: str, value: Any) -> Any:
    name = str(key).lower()
    if name in _SENSITIVE_KEYS:
        if isinstance(value, list):
            return []
        if isinstance(value, dict):
            return {}
        return ""
    if name in _PERSONAL_LIST_KEYS:
        return []
    if name in _PERSONAL_STRING_KEYS:
        return ""
    return value


def scrub_ui(node: Any) -> Any:
    if isinstance(node, dict):
        return {key: scrub_ui(value) for key, value in node.items()}
    if isinstance(node, list):
        return [scrub_ui(value) for value in node]
    if isinstance(node, str):
        return _scrub_text(node)
    return node


def _yaml():
    try:
        from ruamel.yaml import YAML
        yaml = YAML(typ="rt")
        yaml.allow_unicode = True
        yaml.default_flow_style = False
        yaml.width = 1000
        yaml.indent(mapping=2, sequence=4, offset=2)
        return yaml
    except Exception:  # pragma: no cover
        import yaml as pyyaml
        return pyyaml


def load_config(path: Path) -> Any:
    import yaml
    text = path.read_text(encoding="utf-8")
    return yaml.safe_load(text)


def module_doc(plugin_dir: Path) -> str:
    init = plugin_dir / "__init__.py"
    if not init.is_file():
        init = plugin_dir / "main.py"
    try:
        tree = ast.parse(init.read_text(encoding="utf-8"))
        doc = ast.get_docstring(tree) or ""
    except Exception:
        doc = ""
    for line in doc.splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def ui_hints(ui: Any) -> Dict[str, Dict[str, str]]:
    """``dotted key -> {label, help}`` from a plugin's ``config_ui`` block."""
    result: Dict[str, Dict[str, str]] = {}
    if not isinstance(ui, dict):
        return result

    def add(field: Any) -> None:
        if not isinstance(field, dict):
            return
        key = str(field.get("key") or "").strip()
        if not key:
            return
        info: Dict[str, str] = {}
        if field.get("label"):
            info["label"] = str(field["label"])
        if field.get("help"):
            info["help"] = str(field["help"])
        if info:
            result[key] = info

    for field in ui.get("fields") or []:
        add(field)
    for section in ui.get("sections") or []:
        if not isinstance(section, dict):
            continue
        for field in section.get("fields") or []:
            add(field)
    return result


def _path(prefix: str, key: str) -> str:
    return f"{prefix}.{key}" if prefix else str(key)


def _scalar_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    return "string"


def field_spec(key: str, value: Any, prefix: str,
               hints: Dict[str, str], ui: Dict[str, Dict[str, str]]) -> Any:
    path = _path(prefix, key)
    info = ui.get(path) or {}
    description = info.get("help") or info.get("label") or hints.get(path) or ""
    value = _safe_default(key, value)
    description = _scrub_text(description)
    spec: Dict[str, Any]
    if isinstance(value, dict):
        spec = {
            "type": "object",
            "fields": {
                str(child): field_spec(str(child), child_value, path, hints, ui)
                for child, child_value in value.items()
            },
        }
    elif isinstance(value, list):
        spec = {"type": "array", "default": value}
        if value and all(not isinstance(item, (dict, list)) for item in value):
            first = value[0]
            if all(type(item) is type(first) for item in value):
                spec["items"] = {"type": _scalar_type(first)}
            else:
                spec["items"] = {"type": "string"}
        elif value and all(isinstance(item, dict) for item in value):
            spec["items"] = {"type": "object"}
        else:
            spec["items"] = {"type": "string"}
    elif value is None:
        spec = {"type": "string", "default": None}
    else:
        spec = {"type": _scalar_type(value), "default": value}
    if description:
        spec["description"] = description
    return spec


def build_schema(plugin: str, data: Any, source_text: str,
                 doc: str) -> Tuple[Dict[str, Any], bool]:
    if not isinstance(data, dict):
        return {}, False
    ui = data.get("config_ui") if isinstance(data.get("config_ui"), dict) else None
    hints = _extract_yaml_hints(source_text)
    hints = {k: v for k, v in hints.items() if not k.startswith("config_ui")}
    ui_map = ui_hints(ui)

    title = str((ui or {}).get("title") or plugin.replace("_", " ").title())
    description = str((ui or {}).get("subtitle") or doc or "").strip()
    schema: Dict[str, Any] = {"title": title}
    if description:
        schema["description"] = description

    if plugin == "web_ui":
        schema["config_dir"] = "web"
        schema["file"] = "config.json"
    fields_source = {k: v for k, v in data.items() if k != "config_ui"}
    schema["fields"] = {
        str(key): field_spec(str(key), value, "", hints, ui_map)
        for key, value in fields_source.items()
    }
    if ui:
        schema["config_ui"] = scrub_ui(ui)
    return schema, True


def target_for(plugin: str) -> Path:
    return PLUGINS / plugin / "config.schema.yaml"


def write_schema(path: Path, schema: Dict[str, Any]) -> None:
    yaml = _yaml()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        yaml.dump(schema, fh)


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report only")
    parser.add_argument("--force", action="store_true", help="overwrite existing schemas")
    args = parser.parse_args(argv)

    created = skipped = errors = 0
    for plugin_dir in sorted(PLUGINS.iterdir()):
        if not plugin_dir.is_dir() or not (plugin_dir / "__init__.py").is_file():
            continue
        plugin = plugin_dir.name
        if plugin in ("i18n", "config", "browser_data"):
            continue
        target = target_for(plugin)
        if target.exists() and not args.force:
            skipped += 1
            continue
        config_dir = "web" if plugin == "web_ui" else plugin
        config_path = None
        for name in ("config.yaml", "config.yml", "config.json"):
            candidate = CONFIG_ROOT / config_dir / name
            if candidate.is_file():
                config_path = candidate
                break
        if config_path is None:
            continue
        try:
            data = load_config(config_path)
            if config_path.suffix == ".json":
                source_text = json.dumps(data, ensure_ascii=False, indent=2)
            else:
                source_text = config_path.read_text(encoding="utf-8")
            schema, ok = build_schema(plugin, data, source_text, module_doc(plugin_dir))
            if not ok:
                print(f"skip (root is not an object): {plugin}", file=sys.stderr)
                skipped += 1
                continue
            if args.check:
                print(f"would write: {target}")
            else:
                write_schema(target, schema)
                print(f"wrote: {target}")
            created += 1
        except Exception as exc:
            print(f"error: {plugin}: {exc}", file=sys.stderr)
            errors += 1
    print(f"done: {created} written, {skipped} skipped, {errors} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
