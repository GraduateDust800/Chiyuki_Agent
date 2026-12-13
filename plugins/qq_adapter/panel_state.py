"""Persisted state shared between the QQ panel and the adapter runtime.

Stored at ``data/plugin_data/qq_adapter/panel.json``. Kept separate from
``plugins/config/qq_adapter/config.yaml`` so the panel never rewrites (and thus
never destroys the comments in) the hand-edited config file.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, List

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "qq_adapter"
PANEL_PATH = DATA_DIR / "panel.json"
DISABLED_PLUGINS_PATH = _PROJECT_ROOT / "plugins" / "config" / "disabled_plugins.json"

_lock = threading.Lock()

_DEFAULTS: Dict[str, Any] = {"qq_disabled_tools": [], "disabled_plugins": []}


def _load(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _write(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load() -> Dict[str, Any]:
    data = dict(_DEFAULTS)
    data.update(_load(PANEL_PATH))
    return data


def _as_str_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return [str(x).strip() for x in value if str(x).strip()]


def disabled_tools() -> List[str]:
    return _as_str_list(load().get("qq_disabled_tools"))


def set_disabled_tools(names: List[str]) -> List[str]:
    with _lock:
        data = load()
        data["qq_disabled_tools"] = _as_str_list(names)
        _write(PANEL_PATH, data)
    return data["qq_disabled_tools"]


def set_tool_enabled(name: str, enabled: bool) -> List[str]:
    current = set(disabled_tools())
    if enabled:
        current.discard(name)
    else:
        current.add(name)
    return set_disabled_tools(sorted(current))


def read_disabled_plugins() -> List[str]:
    return _as_str_list(_load(DISABLED_PLUGINS_PATH).get("disabled_plugins"))


def write_disabled_plugins(names: List[str]) -> List[str]:
    cleaned = sorted(set(_as_str_list(names)))
    with _lock:
        _write(DISABLED_PLUGINS_PATH, {"disabled_plugins": cleaned})
    return cleaned
