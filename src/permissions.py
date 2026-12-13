"""Who is allowed to run a slash command.

Every frontend can execute the *same* command registry, but they do not serve
the same audience: the terminal CLI and the WebUI are driven by whoever owns the
machine, while a QQ group has one admin (``commands.admins``) and a crowd of
strangers. Before this module the registry only checked the active configuration
profile / execution mode, so *anyone* able to reach the command pipeline could
run *every* command.

The model here is deliberately small — two roles and a numeric level:

``public``
    A stranger: an ordinary group member, an unknown private chatter. May only
    run commands explicitly marked ``permission="public"`` (``/help``, ``/mode``).

``admin``
    The machine owner (CLI / WebUI) or a QQ number listed in
    ``commands.admins``. May run everything.

Mirroring :mod:`src.session_context`, the active role travels in a
:class:`ContextVar`, so a frontend writes it once around a command execution::

    from .permissions import ROLE_PUBLIC, bind_role

    with bind_role(ROLE_PUBLIC):
        ...  # registry.get()/resolve()/list_all() now hide admin commands

When nothing is bound the role is ``admin``: every call site that predates this
module — and every test — keeps its permissive behaviour.

Per-command permissions live on :attr:`src.commands.Command.permission` and
default to ``admin`` (fail closed: a plugin command becomes admin-only unless it
opts in). ``config.json`` may override the table without touching plugin code::

    "command_permissions": {"public": ["history"], "admin": ["mode"]}

``admin`` wins over ``public`` when a name appears in both.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, FrozenSet, Iterator, Optional

__all__ = [
    "ROLE_PUBLIC",
    "ROLE_ADMIN",
    "ROLES",
    "normalize_role",
    "role_level",
    "get_active_role",
    "bind_role",
    "configure",
    "reset",
    "required_permission",
    "allows",
]

ROLE_PUBLIC = "public"
ROLE_ADMIN = "admin"

#: Known roles and their privilege level. Higher wins; :func:`allows` compares
#: levels so adding a middle role (``user``) later needs no call-site changes.
ROLES: Dict[str, int] = {ROLE_PUBLIC: 0, ROLE_ADMIN: 1}

_ACTIVE_ROLE: ContextVar[Optional[str]] = ContextVar("chiyuki_role", default=None)

# Commands forced by config. ``admin`` is applied last and wins, so an operator
# can always claw back a command a plugin marked public.
_FORCED_PUBLIC: FrozenSet[str] = frozenset()
_FORCED_ADMIN: FrozenSet[str] = frozenset()


def normalize_role(role: Optional[str]) -> str:
    """Coerce ``role`` to a known role; anything unrecognised means ``admin``.

    Fail *open* here on purpose: this normalises the *current* role, and an
    unbound/garbled context must not silently lock the owner out of their own
    machine. Fail-closed logic lives in :func:`required_permission`, which
    normalises the *requirement* instead.
    """
    text = str(role or "").strip().lower()
    return text if text in ROLES else ROLE_ADMIN


def role_level(role: Optional[str]) -> int:
    return ROLES.get(normalize_role(role), ROLES[ROLE_ADMIN])


def get_active_role() -> str:
    """Role bound to the running command, or ``admin`` when nothing is bound."""
    return normalize_role(_ACTIVE_ROLE.get())


@contextmanager
def bind_role(role: Optional[str]) -> Iterator[str]:
    """Bind ``role`` for the duration of the block.

    Binding ``None`` is a no-op that still yields the current role, so callers
    never need to branch.
    """
    if role is None:
        yield get_active_role()
        return

    value = normalize_role(role)
    token = _ACTIVE_ROLE.set(value)
    try:
        yield value
    finally:
        _ACTIVE_ROLE.reset(token)


# --------------------------------------------------------------------------- #
# configuration overrides
# --------------------------------------------------------------------------- #

def _names(value: Any) -> FrozenSet[str]:
    if value is None:
        return frozenset()
    if isinstance(value, str):
        value = [value]
    try:
        items = list(value)
    except TypeError:
        return frozenset()
    return frozenset(
        str(item).strip().lstrip("/").lower()
        for item in items
        if item is not None and str(item).strip()
    )


def configure(mapping: Optional[Dict[str, Any]]) -> None:
    """Install ``command_permissions`` from ``config.json``.

    ``mapping`` is ``{"public": [...], "admin": [...]}``; missing keys keep the
    plugin-declared defaults. Passing ``None`` / ``{}`` clears every override.
    """
    global _FORCED_PUBLIC, _FORCED_ADMIN

    data = mapping if isinstance(mapping, dict) else {}
    forced_admin = _names(data.get("admin"))
    forced_public = _names(data.get("public")) - forced_admin
    _FORCED_ADMIN = forced_admin
    _FORCED_PUBLIC = forced_public


def reset() -> None:
    """Drop every override (used by tests)."""
    configure(None)


def required_permission(cmd: Any) -> str:
    """Minimum role needed to run/list ``cmd``.

    Config overrides win over the command's own declaration, and an unknown or
    malformed ``permission`` value falls back to ``admin`` (fail closed).
    """
    name = str(getattr(cmd, "name", "") or "").strip().lstrip("/").lower()
    if name and name in _FORCED_ADMIN:
        return ROLE_ADMIN
    if name and name in _FORCED_PUBLIC:
        return ROLE_PUBLIC

    declared = str(getattr(cmd, "permission", "") or "").strip().lower()
    return declared if declared in ROLES else ROLE_ADMIN


def allows(cmd: Any, role: Optional[str] = None) -> bool:
    """Whether the active (or explicit) ``role`` may run ``cmd``."""
    if cmd is None:
        return False
    current = get_active_role() if role is None else normalize_role(role)
    return role_level(current) >= role_level(required_permission(cmd))
