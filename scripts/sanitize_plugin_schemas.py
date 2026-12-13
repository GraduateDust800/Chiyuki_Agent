#!/usr/bin/env python3
"""Remove secrets and personal identifiers from generated plugin schemas.

``scripts/gen_plugin_schemas.py`` copies default values from a developer's
local config, which may contain API keys, OneBot tokens, QQ numbers, avatars
or LAN addresses. This script walks a schema and blanks those values before it
is committed. It is idempotent and safe to run at any time.

Usage::

    python scripts/sanitize_plugin_schemas.py plugins/*/config.schema.yaml
    python scripts/sanitize_plugin_schemas.py --all
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any, List

ROOT = Path(__file__).resolve().parents[1]

SENSITIVE_KEYS = {
    "api_key", "apikey", "access_token", "refresh_token", "token", "secret",
    "password", "passwd", "cookie", "cookies", "session_token", "sessdata",
    "registration_code", "invite_code", "client_secret",
}
PERSONAL_LIST_KEYS = {
    "group_whitelist", "group_blacklist", "user_whitelist", "user_blacklist",
    "admins", "super_admins", "owners", "allowed_groups", "allowed_users",
    "group_ids", "user_ids", "bot_qq", "self_ids", "banned_users",
}
PERSONAL_STRING_KEYS = {"public_base_url", "bot_qq", "uin"}

# No literal credentials live in this file: defaults are blanked by key name
# and free text is scrubbed with generic patterns.
QQ_RE = re.compile(r"(?<!\d)([1-9]\d{8,10})(?!\d)")
TOKEN_RE = re.compile(r"\b(?:sk-[A-Za-z0-9]{16,}|[A-Fa-f0-9]{32,})\b")
UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
LAN_IP_RE = re.compile(r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b")


def _zero(value: Any) -> Any:
    if isinstance(value, bool):
        return False
    if isinstance(value, list):
        return []
    if isinstance(value, dict):
        return {}
    if isinstance(value, (int, float)):
        return 0
    return ""


def _scrub(text: str) -> str:
    text = TOKEN_RE.sub("", text)
    text = UUID_RE.sub("", text)
    text = LAN_IP_RE.sub("192.168.1.100", text)
    text = QQ_RE.sub("123456789", text)
    return text


def sanitize(node: Any, *, plugin: str, path: str = "") -> Any:
    if isinstance(node, dict):
        for key, value in list(node.items()):
            child_path = f"{path}.{key}" if path else str(key)
            name = str(key).lower()
            if key == "default":
                if name in SENSITIVE_KEYS or _last(path) in SENSITIVE_KEYS:
                    node[key] = _zero(value)
                elif _last(path) in PERSONAL_LIST_KEYS:
                    node[key] = []
                elif _last(path) in PERSONAL_STRING_KEYS:
                    node[key] = ""
                elif plugin == "web_ui" and path.endswith("fields.avatar") is False and (
                        "fields.avatar." in path or path.endswith("fields.user.fields.name")):
                    # avatar.*.value / user.name are machine-specific.
                    if path.endswith(".value") or path.endswith("fields.name"):
                        node[key] = ""
                    else:
                        node[key] = sanitize(value, plugin=plugin, path=child_path)
                elif isinstance(value, str):
                    node[key] = _scrub(value)
                else:
                    node[key] = sanitize(value, plugin=plugin, path=child_path)
            elif isinstance(value, str) and key in ("description", "help", "label", "text", "placeholder"):
                node[key] = _scrub(value)
            elif isinstance(value, (dict, list)):
                node[key] = sanitize(value, plugin=plugin, path=child_path)
        return node
    if isinstance(node, list):
        return [sanitize(item, plugin=plugin, path=f"{path}[]") for item in node]
    if isinstance(node, str):
        return _scrub(node)
    return node


def _last(path: str) -> str:
    return path.split(".")[-1].lower() if path else ""


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", help="schema files")
    parser.add_argument("--all", action="store_true", help="all plugins/*/config.schema.yaml")
    args = parser.parse_args(argv)

    try:
        from ruamel.yaml import YAML
        yaml = YAML(typ="rt")
        yaml.allow_unicode = True
        yaml.default_flow_style = False
        yaml.width = 1000
        yaml.indent(mapping=2, sequence=4, offset=2)
    except Exception:  # pragma: no cover
        print("ruamel.yaml is required", file=sys.stderr)
        return 2

    files = args.files
    if args.all and not files:
        files = [str(path) for path in sorted((ROOT / "plugins").glob("*/config.schema.yaml"))]
    if not files:
        parser.print_help()
        return 1

    changed = 0
    for raw in files:
        path = Path(raw)
        plugin = path.parent.name
        data = yaml.load(path.read_text(encoding="utf-8"))
        data = sanitize(data, plugin=plugin)
        with path.open("w", encoding="utf-8") as fh:
            yaml.dump(data, fh)
        changed += 1
        print(f"sanitized: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
