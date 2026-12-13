"""Tracks which plugin owns a given tool/command/hook registration.

Registries call ``CURRENT_OWNER.get()`` when an explicit owner is not given so
that everything a plugin registers during ``on_load`` can later be removed as a
unit (see ``PluginManager.reload_plugin``).
"""
from __future__ import annotations

import contextvars
from typing import Any, Optional

CURRENT_OWNER: "contextvars.ContextVar[Optional[Any]]" = contextvars.ContextVar(
    "plugin_owner", default=None
)
