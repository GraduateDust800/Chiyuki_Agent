"""Persona (character card) management.

A *persona* bundles a display name, a ``character_id`` and the full
``system_prompt``. The **active** persona is mirrored into the core
``config.json`` (``main_model.character_id`` / ``main_model.system_prompt``) so
the CLI and the QQ adapter keep reading the same character.

This module lives in the core (not in a plugin) because the persona library is
shared by every frontend: the WebUI admin panel manages it, ``/persona`` in the
admin plugin switches it, and both sides must read/write the same store.

Storage lives next to the other WebUI data::

    data/plugin_data/Web/personas.json

The store is seeded from ``config.json`` the first time it is read, so an
existing installation immediately has one editable persona instead of an empty
list.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORE_CONFIG = _PROJECT_ROOT / "config.json"
DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "Web"
PERSONAS_PATH = DATA_DIR / "personas.json"

_lock = threading.RLock()


class PersonaError(Exception):
    """Raised for invalid persona operations (surfaced as ``error``)."""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _new_id() -> str:
    return uuid.uuid4().hex[:8]


def _ensure_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def _read_store() -> Dict[str, Any]:
    _ensure_dir()
    if PERSONAS_PATH.exists():
        try:
            data = json.loads(PERSONAS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("personas"), list):
                data["personas"] = [p for p in data["personas"] if isinstance(p, dict)]
                return data
        except Exception:
            pass
    return {"active": None, "personas": []}


def _write_store(store: Dict[str, Any]) -> None:
    _ensure_dir()
    tmp = PERSONAS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PERSONAS_PATH)


# --------------------------------------------------------------- core config

def _read_core() -> Dict[str, Any]:
    try:
        return json.loads(CORE_CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_core_main(character_id: str, system_prompt: str) -> None:
    """Mirror the active persona into ``config.json`` (preserving other keys)."""
    data = _read_core()
    main = data.get("main_model")
    if not isinstance(main, dict):
        main = {}
    main["character_id"] = character_id
    main["system_prompt"] = system_prompt
    data["main_model"] = main
    tmp = CORE_CONFIG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(CORE_CONFIG)


# ------------------------------------------------------------------ personas

def _normalize(persona: Dict[str, Any], *, created_at: Optional[str] = None) -> Dict[str, Any]:
    now = _now()
    return {
        "id": str(persona.get("id") or _new_id()),
        "name": str(persona.get("name") or "").strip() or _i18n_t("personas_aad184b3e6", "未命名人格"),
        "character_id": str(persona.get("character_id") or "").strip() or _i18n_t("personas_aad184b3e6", "未命名人格"),
        "system_prompt": str(persona.get("system_prompt") or ""),
        "description": str(persona.get("description") or ""),
        "created_at": persona.get("created_at") or created_at or now,
        "updated_at": now,
    }


def ensure_seeded() -> Dict[str, Any]:
    """Load the store, creating a first persona from ``config.json`` if empty."""
    with _lock:
        store = _read_store()
        personas = store.get("personas") or []
        if personas:
            ids = {p.get("id") for p in personas}
            if store.get("active") not in ids:
                store["active"] = personas[0]["id"]
                _write_store(store)
            return store

        core = _read_core()
        main = core.get("main_model")
        main = main if isinstance(main, dict) else {}
        persona = _normalize({
            "name": str(main.get("character_id") or _i18n_t("personas_bd90f5244a", "默认人格")),
            "character_id": str(main.get("character_id") or _i18n_t("personas_bd90f5244a", "默认人格")),
            "system_prompt": str(main.get("system_prompt") or ""),
            "description": _i18n_t("personas_75786d10e7", "从 config.json 自动导入"),
        })
        store = {"active": persona["id"], "personas": [persona]}
        _write_store(store)
        return store


def list_personas() -> Dict[str, Any]:
    store = ensure_seeded()
    return {"personas": store["personas"], "active": store.get("active")}


def get_persona(pid: str) -> Optional[Dict[str, Any]]:
    store = ensure_seeded()
    for p in store["personas"]:
        if p.get("id") == pid:
            return p
    return None


def active_persona() -> Optional[Dict[str, Any]]:
    """The persona mirrored into ``config.json`` (``None`` when the store is empty)."""
    store = ensure_seeded()
    active = store.get("active")
    return next((p for p in store["personas"] if p.get("id") == active), None)


def find_persona(query: str) -> Optional[Dict[str, Any]]:
    """Resolve a persona by id, name or ``character_id``.

    Exact id wins, then an exact (case-insensitive) name / character id, then a
    unique substring match. ``None`` when nothing matches or the match is
    ambiguous - a command must never silently pick one of several candidates.
    """
    q = str(query or "").strip()
    if not q:
        return None
    personas = ensure_seeded().get("personas") or []
    for p in personas:
        if str(p.get("id")) == q:
            return p
    low = q.casefold()
    for key in ("name", "character_id"):
        exact = [p for p in personas if str(p.get(key) or "").casefold() == low]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            # Duplicate names exist in real stores; picking one silently would
            # switch to a persona the user did not mean. Demand the id.
            return None
    matches = [
        p for p in personas
        if low in str(p.get("name") or "").casefold()
        or low in str(p.get("character_id") or "").casefold()
    ]
    return matches[0] if len(matches) == 1 else None


def upsert(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Create a persona, or update one when ``payload['id']`` matches."""
    with _lock:
        store = ensure_seeded()
        pid = str(payload.get("id") or "")
        existing = next((p for p in store["personas"] if p.get("id") == pid), None)

        if existing is not None:
            name = str(payload.get("name") or existing.get("name") or "").strip()
            if name:
                existing["name"] = name
            cid = str(payload.get("character_id") or existing.get("character_id") or "").strip()
            if cid:
                existing["character_id"] = cid
            if "system_prompt" in payload:
                existing["system_prompt"] = str(payload.get("system_prompt") or "")
            if "description" in payload:
                existing["description"] = str(payload.get("description") or "")
            existing["updated_at"] = _now()
            persona = existing
        else:
            persona = _normalize({
                "name": payload.get("name"),
                "character_id": payload.get("character_id"),
                "system_prompt": payload.get("system_prompt"),
                "description": payload.get("description"),
            })
            store["personas"].append(persona)
            if not store.get("active"):
                store["active"] = persona["id"]

        _write_store(store)
        if store.get("active") == persona["id"]:
            _write_core_main(persona["character_id"], persona["system_prompt"])
        return persona


def delete(pid: str) -> Dict[str, Any]:
    with _lock:
        store = ensure_seeded()
        if len(store["personas"]) <= 1:
            raise PersonaError(_i18n_t("personas_81656267d5", "至少保留一个人格"))
        remaining = [p for p in store["personas"] if p.get("id") != pid]
        if len(remaining) == len(store["personas"]):
            raise PersonaError(_i18n_t("personas_f9ef8db986", "人格不存在"))
        store["personas"] = remaining
        if store.get("active") == pid:
            store["active"] = remaining[0]["id"]
            _write_core_main(remaining[0]["character_id"], remaining[0]["system_prompt"])
        _write_store(store)
        return {"active": store.get("active")}


def activate(pid: str) -> Dict[str, Any]:
    """Mark a persona active and mirror it into ``config.json``."""
    with _lock:
        store = ensure_seeded()
        persona = next((p for p in store["personas"] if p.get("id") == pid), None)
        if persona is None:
            raise PersonaError(_i18n_t("personas_f9ef8db986", "人格不存在"))
        store["active"] = pid
        _write_store(store)
        _write_core_main(persona["character_id"], persona["system_prompt"])
        return persona
