"""Configuration for the ``reminders`` plugin.

Defaults live in code; ``plugins/config/reminders/config.yaml`` overrides them
(the file is generated from ``config.schema.yaml`` on first start).
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("reminders")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "reminders" / "config.yaml"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    # How often the scheduler thread wakes up to look for due reminders (seconds).
    "poll_interval": 20,
    # Finished one-shot reminders are kept this long (for ``/remind list`` history).
    "keep_fired_days": 7,
    # Refuse new reminders beyond this many active ones (protects the store / the chat).
    "max_active": 200,
    # Give up on a reminder that could not be delivered for this long (minutes).
    "retry_minutes": 60,
    # In group chats, @ the person who asked for the reminder.
    "mention_in_group": True,
    # Emoji pinned to the front of every reminder message.
    "prefix": "⏰",
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    cfg_path = Path(path) if path else _CONFIG_PATH
    user_cfg: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            import yaml
            with open(cfg_path, "r", encoding="utf-8") as handle:
                user_cfg = yaml.safe_load(handle) or {}
        except Exception:  # pragma: no cover - best effort
            log.exception("reminders: failed to read %s", cfg_path)
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    return _deep_merge(DEFAULT_CONFIG, user_cfg)
