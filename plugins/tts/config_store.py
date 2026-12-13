"""Comment-preserving writes for the ``tts`` config file.

The TTS config ships with a long explanatory comment block and a
``config_ui`` section that drives the WebUI form.  A panel save must not
flatten any of that, so the on-disk YAML is edited through ``ruamel.yaml``'s
round-trip loader: only the touched keys change, every comment and the
``config_ui`` block stay exactly where they were.

Plain ``yaml`` remains the validator (and the fallback reader), so a broken
document is rejected before it replaces a working file.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("tts")

import copy
import shutil
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

from .config import config_path, load_config

log = get_logger("tts")


class ConfigStoreError(RuntimeError):
    """The config file could not be read or written safely."""


def _target(path: Optional[Path]) -> Path:
    return Path(path) if path else config_path()


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigStoreError(
            _i18n_t("tts_store_missing", "配置文件不存在: {0}", str(path))) from exc


def read_raw(path: Optional[Path] = None) -> str:
    """Return the file exactly as it is on disk."""
    return _read_text(_target(path))


def parse_raw(text: str) -> Dict[str, Any]:
    """Validate ``text`` as YAML and return it as plain data."""
    import yaml

    try:
        data = yaml.safe_load(text) or {}
    except Exception as exc:
        raise ConfigStoreError(
            _i18n_t("tts_store_bad_yaml", "YAML 解析失败: {0}", str(exc))) from exc
    if not isinstance(data, dict):
        raise ConfigStoreError(
            _i18n_t("tts_store_root_object", "配置根节点必须是对象"))
    return data


def read_effective() -> Dict[str, Any]:
    """Defaults merged with the user file -- what the plugin actually uses."""
    return load_config()


def _ruamel():
    try:
        from ruamel.yaml import YAML
    except Exception as exc:  # pragma: no cover - optional dependency
        raise ConfigStoreError(
            _i18n_t("tts_store_no_ruamel",
                    "缺少 ruamel.yaml，无法保留注释地写入配置")) from exc
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = True
    yaml.indent(mapping=2, sequence=4, offset=2)
    yaml.width = 4096
    return yaml


def _deep_plain(node: Any) -> Any:
    if isinstance(node, dict):
        return {key: _deep_plain(value) for key, value in node.items()}
    if isinstance(node, (list, tuple)):
        return [_deep_plain(value) for value in node]
    return node


def set_values(updates: Dict[str, Any],
               path: Optional[Path] = None) -> Dict[str, Any]:
    """Set dotted keys (``providers.gpt_sovits.base_url``) in place.

    Assigning into the round-trip document keeps every unrelated comment and
    the whole ``config_ui`` block untouched.  Returns the changed keys.
    """
    if not isinstance(updates, dict) or not updates:
        raise ConfigStoreError(
            _i18n_t("tts_store_nothing", "没有需要保存的配置项"))
    target = _target(path)
    yaml = _ruamel()
    text = _read_text(target) if target.is_file() else ""
    document = yaml.load(text) if text else None
    if document is None:
        from ruamel.yaml.comments import CommentedMap

        document = CommentedMap()
    if not isinstance(document, dict):
        raise ConfigStoreError(
            _i18n_t("tts_store_root_object", "配置根节点必须是对象"))

    changed = []
    for dotted, value in updates.items():
        parts = [part for part in str(dotted).split(".") if part]
        if not parts:
            continue
        if parts[0] == "config_ui":
            # Presentation only: never writable from the panel.
            continue
        node = document
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                from ruamel.yaml.comments import CommentedMap

                child = CommentedMap()
                node[part] = child
            node = child
        node[parts[-1]] = copy.deepcopy(value)
        changed.append(".".join(parts))
    if not changed:
        raise ConfigStoreError(
            _i18n_t("tts_store_nothing", "没有需要保存的配置项"))

    import io
    import yaml as plain_yaml

    buffer = io.StringIO()
    yaml.dump(document, buffer)
    content = buffer.getvalue()
    # Validate the dump before it replaces a working file.
    try:
        plain_yaml.safe_load(content)
    except Exception as exc:
        raise ConfigStoreError(
            _i18n_t("tts_store_dump_failed", "写入配置失败: {0}", str(exc))) from exc
    _atomic_write(target, content)
    return {"path": str(target), "changed": changed}


def write_raw(text: str, path: Optional[Path] = None) -> Dict[str, Any]:
    """Replace the file with ``text`` after a plain YAML validation."""
    target = _target(path)
    parse_raw(text)
    _atomic_write(target, text if text.endswith("\n") else text + "\n")
    return {"path": str(target)}


def backup(path: Optional[Path] = None) -> Optional[str]:
    """Copy the current file next to itself (``.bak-<n>``) before a raw save."""
    target = _target(path)
    if not target.is_file():
        return None
    for index in range(1, 20):
        candidate = target.with_suffix(target.suffix + f".bak-{index}")
        if not candidate.exists():
            try:
                shutil.copyfile(target, candidate)
                return str(candidate)
            except OSError:
                return None
    return None


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ConfigStoreError(
            _i18n_t("tts_store_write_failed", "写入配置失败: {0}", str(exc))) from exc


def as_plain(data: Any) -> Any:
    """Public alias so the panel does not import ruamel types."""
    return _deep_plain(data)
