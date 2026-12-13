"""Auto-generate a plugin's default config file from its bundled schema.

Some plugins ship a *config schema* next to their code::

    plugins/voice_recognition/config.schema.yaml
    plugins/tools/my_tool/schema.yaml

When the matching ``plugins/config/<plugin>/config.yaml`` does not exist yet
(new plugin, fresh checkout, someone deleted the file), the schema is turned
into a commented default config. Nothing is ever overwritten: an existing file
is left byte-for-byte alone, so user edits always win.

Schema format (YAML or JSON; unknown keys are ignored)::

    title: 语音识别
    description: 语音转文字（ASR）
    # Optional. Defaults to the plugin package name (``web_ui`` → ``web``).
    config_dir: voice_recognition
    # Optional. Defaults to ``config.yaml``.
    file: config.yaml
    fields:
      enabled: {type: boolean, default: true, description: 是否启用}
      asr:
        type: object
        description: 语音识别参数
        fields:
          language: {type: string, default: zh, description: 识别语言}
          temperature: {type: number, default: 0.1}
      search_dirs:
        type: array
        items: {type: string}
        default: []

A field may also be written as a bare scalar (``enabled: true``), which is
treated as its default value. ``description`` (alias ``doc``/``comment``)
becomes a YAML comment above the key, so the WebUI form shows it as a hint too.

Entry points
------------
* :func:`ensure_plugin_configs` — called by ``main.py`` before plugin discovery
  and exposed as a CLI::

      python -m src.config_schema            # generate missing configs
      python -m src.config_schema --dry-run  # only report
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PLUGINS_DIR = PROJECT_ROOT / "plugins"
CONFIG_ROOT = PROJECT_ROOT / "plugins" / "config"

#: Schema filenames searched inside a plugin package directory, in order.
SCHEMA_FILENAMES = (
    "config.schema.yaml",
    "config.schema.yml",
    "config.schema.json",
    "schema.yaml",
    "schema.yml",
    "schema.json",
)

#: Config directories whose name differs from the plugin package name.
CONFIG_DIR_ALIASES = {"web_ui": "web"}

DEFAULT_FILENAME = "config.yaml"
DEFAULT_JSON_FILENAME = "config.json"

_SAFE_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_./ -]*$")
_NUMBER_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_RESERVED_WORDS = {"true", "false", "null", "yes", "no", "on", "off", "~", "none"}
_DESCRIPTION_KEYS = ("description", "doc", "comment", "help")


# --------------------------------------------------------------------- loading

def find_schema(plugin_dir: Path) -> Optional[Path]:
    """The schema file shipped by a plugin package, if any."""
    for name in SCHEMA_FILENAMES:
        candidate = Path(plugin_dir) / name
        if candidate.is_file():
            return candidate
    return None


def load_schema(path: Path) -> Dict[str, Any]:
    """Parse a schema file. Raises ``ValueError`` when it is unusable."""
    text = Path(path).read_text(encoding="utf-8")
    if Path(path).suffix.lower() == ".json":
        data = json.loads(text)
    else:
        import yaml

        data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError(_i18n_t("config_schema_33b39231d8", "schema 根节点必须是对象"))
    return data


def _fields(schema: Dict[str, Any]) -> Dict[str, Any]:
    fields = schema.get("fields")
    if fields is None:
        fields = schema.get("config")
    return fields if isinstance(fields, dict) else {}


# --------------------------------------------------------------------- values

def _type_of(spec: Any) -> str:
    if not isinstance(spec, dict):
        if isinstance(spec, bool):
            return "boolean"
        if isinstance(spec, int):
            return "integer"
        if isinstance(spec, float):
            return "number"
        if isinstance(spec, list):
            return "array"
        if isinstance(spec, dict):
            return "object"
        return "string"
    declared = str(spec.get("type") or "").strip().lower()
    if declared:
        return declared
    if "fields" in spec or "properties" in spec:
        return "object"
    if "items" in spec:
        return "array"
    default = spec.get("default")
    if isinstance(default, bool):
        return "boolean"
    if isinstance(default, int):
        return "integer"
    if isinstance(default, float):
        return "number"
    if isinstance(default, list):
        return "array"
    if isinstance(default, dict):
        return "object"
    return "string"


def _default_for(spec: Any) -> Any:
    """The value written for a field (``default`` or the type's zero value)."""
    if not isinstance(spec, dict):
        return spec
    if "default" in spec:
        return spec["default"]
    kind = _type_of(spec)
    if kind == "boolean":
        return False
    if kind == "integer":
        return 0
    if kind == "number":
        return 0.0
    if kind == "array":
        return []
    if kind == "object":
        return {}
    value = spec.get("value")
    return "" if value is None else value


def _nested_defaults(fields: Dict[str, Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, spec in fields.items():
        kind = _type_of(spec)
        if kind == "object":
            children = spec.get("fields") or spec.get("properties") or {}
            if isinstance(children, dict) and children:
                result[str(key)] = _nested_defaults(children)
                continue
        result[str(key)] = _default_for(spec)
    return result


def _root_is_array(schema: Dict[str, Any]) -> bool:
    return str(schema.get("root") or "").strip().lower() == "array"


def schema_defaults(schema: Dict[str, Any]) -> Any:
    """Plain value of the generated config (used for JSON targets/tests).

    A schema may declare ``root: array`` for plugins whose config file is a
    top-level list (``mcp_bridge``). In that case ``default`` must be the list
    to write; there are no named ``fields`` at the root.
    """
    if _root_is_array(schema):
        default = schema.get("default")
        if default is None:
            items = schema.get("items")
            if isinstance(items, dict) and _type_of(items) == "object":
                return []
            return []
        if not isinstance(default, list):
            raise ValueError(_i18n_t("config_schema_root_array_default",
                                     "root: array 的 schema 需要 list 类型的 default"))
        return default
    return _nested_defaults(_fields(schema))


# ------------------------------------------------------------------- rendering

def _inline_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value) if isinstance(value, float) else str(value)
    text = str(value)
    if "\n" in text:
        # Callers should use ``_block_scalar`` for multiline strings.
        text = text.replace("\n", " ")
    if text and _SAFE_PLAIN.match(text) and text.lower() not in _RESERVED_WORDS \
            and not _NUMBER_RE.match(text):
        return text
    return json.dumps(text, ensure_ascii=False)


def _inline_value(value: Any) -> str:
    if isinstance(value, list):
        if not value:
            return "[]"
        rendered = [_inline_scalar(item) if not isinstance(item, (dict, list))
                    else json.dumps(item, ensure_ascii=False) for item in value]
        return "[" + ", ".join(rendered) + "]"
    if isinstance(value, dict):
        if not value:
            return "{}"
        return json.dumps(value, ensure_ascii=False)
    return _inline_scalar(value)


def _comment_lines(spec: Any) -> List[str]:
    if not isinstance(spec, dict):
        return []
    for key in _DESCRIPTION_KEYS:
        text = spec.get(key)
        if text:
            return str(text).splitlines() or [""]
    return []


def _emit_field(lines: List[str], key: str, spec: Any, indent: int) -> None:
    pad = " " * indent
    for comment in _comment_lines(spec):
        lines.append(f"{pad}# {comment}".rstrip())

    kind = _type_of(spec)
    if kind == "object":
        children = ({}
                    if not isinstance(spec, dict)
                    else spec.get("fields") or spec.get("properties") or {})
        if isinstance(children, dict) and children:
            lines.append(f"{pad}{key}:")
            for child_key, child_spec in children.items():
                _emit_field(lines, str(child_key), child_spec, indent + 2)
            return
        default = _default_for(spec)
        if isinstance(default, dict) and default:
            # Free-form map without a field list: keep its declared default.
            lines.append(f"{pad}{key}: {json.dumps(default, ensure_ascii=False)}")
        else:
            lines.append(f"{pad}{key}: {{}}")
        return

    value = _default_for(spec)
    if isinstance(value, str) and "\n" in value:
        # ``|`` keeps one trailing newline, ``|-`` strips it: pick whichever
        # round-trips the declared default exactly.
        keep_trailing = value.endswith("\n")
        body = (value[:-1] if keep_trailing else value).splitlines()
        lines.append(f"{pad}{key}: {'|' if keep_trailing else '|-'}")
        for item in body:
            lines.append((" " * (indent + 2) + item).rstrip())
        return
    if isinstance(value, list) and value and all(
            not isinstance(item, (dict, list)) for item in value):
        inline = _inline_value(value)
        if indent + len(key) + len(inline) + 2 <= 100:
            lines.append(f"{pad}{key}: {inline}")
            return
        lines.append(f"{pad}{key}:")
        for item in value:
            lines.append(f"{' ' * (indent + 2)}- {_inline_scalar(item)}")
        return
    lines.append(f"{pad}{key}: {_inline_value(value)}")


def _header(schema: Dict[str, Any], plugin_name: str, schema_name: str) -> List[str]:
    title = str(schema.get("title") or plugin_name)
    lines = [
        "# " + "=" * 77,
        f"# {plugin_name} — {title}",
        "# " + "=" * 77,
    ]
    description = schema.get("description")
    if description:
        for line in str(description).splitlines():
            lines.append(f"# {line}".rstrip())
        lines.append("#")
    lines.extend([
        _i18n_t("config_schema_06348173fd", "# 本文件由 plugins/{0}/{1} 自动生成（首次启动时）。", (plugin_name), (schema_name)),
        _i18n_t("config_schema_692c6b791e", "# 可以直接修改（含删除本文件）：删除后下次启动会重新生成一份默认配置；"),
        _i18n_t("config_schema_71d148f402", "# 已存在的文件永远不会被覆盖。"),
        "# " + "=" * 77,
        "",
    ])
    return lines


def render_config(schema: Dict[str, Any], plugin_name: str = "",
                  schema_name: str = "config.schema.yaml") -> str:
    """Render a schema into a commented YAML config file."""
    lines = _header(schema, plugin_name or "plugin", schema_name)
    if _root_is_array(schema):
        import yaml

        dumped = yaml.safe_dump(schema_defaults(schema), allow_unicode=True,
                                sort_keys=False, default_flow_style=False)
        lines.extend(dumped.rstrip("\n").splitlines())
        return "\n".join(lines).rstrip() + "\n"

    fields = _fields(schema)
    for key, spec in fields.items():
        _emit_field(lines, str(key), spec, 0)
    if not fields:
        lines.append(_i18n_t("config_schema_36f99581fa", "# （schema 未声明任何字段）"))

    ui = schema.get("config_ui")
    if isinstance(ui, dict) and ui:
        import yaml

        lines.append("")
        lines.append(_i18n_t("config_schema_dfa0fbea9d", "# ---- 界面呈现（可选，config_ui 不会传给插件） --------------------"))
        dumped = yaml.safe_dump({"config_ui": ui}, allow_unicode=True,
                                sort_keys=False, default_flow_style=False)
        lines.extend(dumped.rstrip("\n").splitlines())
    return "\n".join(lines).rstrip() + "\n"


def render_json_config(schema: Dict[str, Any]) -> str:
    return json.dumps(schema_defaults(schema), ensure_ascii=False, indent=2) + "\n"


# ----------------------------------------------------------------- generation

def _target_for(plugin_dir: Path, config_root: Path,
                schema: Dict[str, Any]) -> Tuple[Path, str]:
    """``(config path, config dir name)`` for one plugin's generated config."""
    plugin_name = Path(plugin_dir).name
    declared_dir = str(schema.get("config_dir") or "").strip()
    config_dir = declared_dir or CONFIG_DIR_ALIASES.get(plugin_name, plugin_name)
    filename = str(schema.get("file") or "").strip()
    if not filename:
        filename = DEFAULT_FILENAME
    target = (Path(config_root) / config_dir / filename).resolve()
    root = Path(config_root).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError(_i18n_t("config_schema_8bb2231a99", "配置路径必须位于 {0} 内: {1}", (config_root), (filename)))
    return target, config_dir


def ensure_plugin_configs(plugins_dir: Optional[Path] = None,
                          config_root: Optional[Path] = None,
                          dry_run: bool = False,
                          plugin_manager: Optional[Any] = None) -> List[Dict[str, Any]]:
    """Create the default config of every plugin that ships a schema.

    Returns one report entry per discovered plugin package::

        {"plugin": "voice_recognition", "schema": "...", "target": "...",
         "status": "created" | "exists" | "no-schema" | "error",
         "error": "..."}

    ``plugin_manager`` is accepted for symmetry with the WebUI settings API and
    is currently unused (generation works from the filesystem alone).
    """
    del plugin_manager  # reserved for future callers
    plugins_dir = Path(plugins_dir or PLUGINS_DIR)
    config_root = Path(config_root or CONFIG_ROOT)
    reports: List[Dict[str, Any]] = []
    if not plugins_dir.is_dir():
        return reports

    try:
        entries = sorted(plugins_dir.iterdir())
    except OSError:
        return reports

    for entry in entries:
        if not entry.is_dir() or entry.name.startswith(("_", ".")):
            continue
        if not (entry / "__init__.py").is_file():
            continue
        schema_path = find_schema(entry)
        report: Dict[str, Any] = {
            "plugin": entry.name,
            "schema": str(schema_path) if schema_path else "",
            "target": "",
            "status": "no-schema",
            "error": "",
        }
        if schema_path is None:
            reports.append(report)
            continue
        try:
            schema = load_schema(schema_path)
            target, _config_dir = _target_for(entry, config_root, schema)
            report["target"] = str(target)
            if target.exists():
                report["status"] = "exists"
            else:
                content = (render_json_config(schema)
                           if target.suffix.lower() == ".json"
                           else render_config(schema, entry.name, schema_path.name))
                if not dry_run:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    tmp = target.with_suffix(target.suffix + ".tmp")
                    tmp.write_text(content, encoding="utf-8")
                    tmp.replace(target)
                report["status"] = "created"
        except Exception as exc:  # one bad schema must not stop the others
            report["status"] = "error"
            report["error"] = str(exc)
        reports.append(report)
    return reports


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.config_schema",
        description="Generate plugins/config/<plugin>/config.yaml from bundled schemas.",
    )
    parser.add_argument("--plugins", default=str(PLUGINS_DIR),
                        help="plugin directory (default: ./plugins)")
    parser.add_argument("--config-root", default=str(CONFIG_ROOT),
                        help="config directory (default: ./plugins/config)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report what would be created without writing")
    args = parser.parse_args(list(argv) if argv is not None else None)

    reports = ensure_plugin_configs(Path(args.plugins), Path(args.config_root),
                                    dry_run=bool(args.dry_run))
    created = [r for r in reports if r["status"] == "created"]
    errors = [r for r in reports if r["status"] == "error"]
    for item in created:
        action = "would create" if args.dry_run else "created"
        print(f"{action}: {item['target']}  (from {item['schema']})")
    for item in errors:
        print(f"error: {item['plugin']}: {item['error']}", file=sys.stderr)
    if not created and not errors:
        print("nothing to do (no missing plugin config with a schema)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
