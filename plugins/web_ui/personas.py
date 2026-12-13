"""Persona (character card) management for the WebUI admin panel.

The implementation now lives in :mod:`src.personas` because the persona
library is shared by every frontend (the WebUI panel and the admin plugin's
``/persona`` command). This module is kept as a thin re-export so existing
imports (``from . import personas as personas_api``) keep working unchanged.
"""
from __future__ import annotations

from src.personas import (  # noqa: F401  (re-exported API)
    CORE_CONFIG,
    DATA_DIR,
    PERSONAS_PATH,
    PersonaError,
    activate,
    active_persona,
    delete,
    ensure_seeded,
    find_persona,
    get_persona,
    list_personas,
    upsert,
)

__all__ = [
    "CORE_CONFIG",
    "DATA_DIR",
    "PERSONAS_PATH",
    "PersonaError",
    "activate",
    "active_persona",
    "delete",
    "ensure_seeded",
    "find_persona",
    "get_persona",
    "list_personas",
    "upsert",
]
