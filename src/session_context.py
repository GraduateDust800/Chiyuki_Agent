"""Active configuration-profile / execution-mode context.

This mirrors :mod:`src.workspace`: the profile and mode in effect for the
running turn travel via :class:`ContextVar` objects, so the tool registry and
hook manager can filter capabilities per session (QQ group / private, WebUI
session, CLI) without threading arguments through every call site.

Core code binds them around a turn:

    from .session_context import bind_profile, bind_mode

    with bind_profile(session.profile), bind_mode(session.active_mode):
        ...  # tool definitions and hooks are filtered for this profile/mode

When nothing is bound the helpers stay permissive (everything allowed), so
call sites that predate profiles/modes keep working unchanged.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .modes import Mode
    from .profiles import Profile

_ACTIVE_PROFILE: ContextVar[Optional["Profile"]] = ContextVar(
    "chiyuki_profile", default=None
)

_ACTIVE_MODE: ContextVar[Optional["Mode"]] = ContextVar(
    "chiyuki_mode", default=None
)

# The ChatSession currently driving a turn (or whose system prompt is being
# built). Plugins use it for anything that needs session identity/workspace,
# e.g. the context compactor's workspace digest.
_ACTIVE_SESSION: ContextVar[Optional[Any]] = ContextVar(
    "chiyuki_session", default=None
)


def get_active_profile() -> Optional["Profile"]:
    """Return the profile bound to the running turn, or ``None`` when unbound."""
    return _ACTIVE_PROFILE.get()


def get_active_mode() -> Optional["Mode"]:
    """Return the execution mode bound to the running turn, or ``None``."""
    return _ACTIVE_MODE.get()


def get_active_session() -> Optional[Any]:
    """Return the ``ChatSession`` bound to the running turn, if any."""
    return _ACTIVE_SESSION.get()


@contextmanager
def bind_session(session: Optional[Any]) -> Iterator[Optional[Any]]:
    """Bind ``session`` as the active ChatSession for the duration of the block."""
    if session is None:
        yield _ACTIVE_SESSION.get()
        return

    token = _ACTIVE_SESSION.set(session)
    try:
        yield session
    finally:
        _ACTIVE_SESSION.reset(token)


@contextmanager
def bind_profile(profile: Optional["Profile"]) -> Iterator[Optional["Profile"]]:
    """Bind ``profile`` as the active profile for the duration of the block.

    Binding ``None`` is a no-op that still yields the current value, so callers
    never need to branch when a session has no explicit profile.
    """
    if profile is None:
        yield _ACTIVE_PROFILE.get()
        return

    token = _ACTIVE_PROFILE.set(profile)
    try:
        yield profile
    finally:
        _ACTIVE_PROFILE.reset(token)


@contextmanager
def bind_mode(mode: Optional["Mode"]) -> Iterator[Optional["Mode"]]:
    """Bind ``mode`` as the active execution mode for the duration of the block.

    Binding ``None`` is a no-op that still yields the current value, so callers
    never need to branch when a session has no explicit mode.
    """
    if mode is None:
        yield _ACTIVE_MODE.get()
        return

    token = _ACTIVE_MODE.set(mode)
    try:
        yield mode
    finally:
        _ACTIVE_MODE.reset(token)


def mode_allows_plugin(name: Optional[str]) -> bool:
    """Whether the active mode enables a plugin-provided capability."""
    mode = _ACTIVE_MODE.get()
    if mode is None:
        return True
    return mode.allows_plugin(name)


def mode_allows_tool(name: str, plugin: Optional[str] = None) -> bool:
    """Whether the active mode's tool allowlists include ``name``."""
    mode = _ACTIVE_MODE.get()
    if mode is None:
        return True
    return mode.allows_tool(name, plugin)


def plugin_allowed(name: Optional[str]) -> bool:
    """Whether a plugin-provided capability is enabled in the active context.

    A capability must satisfy both layers: the session's configuration profile
    (if any) and its execution mode (if any).
    """
    profile = _ACTIVE_PROFILE.get()
    if profile is not None and not profile.allows_plugin(name):
        return False
    return mode_allows_plugin(name)


def tool_allowed(name: str, plugin: Optional[str] = None) -> bool:
    """Whether ``name`` passes the active profile and mode allowlists.

    ``plugin`` is the owning plugin name (``None`` for a core tool); modes can
    use it to restrict tools by source (``Mode.tool_plugins``) in addition to
    the tool-name allowlist.
    """
    profile = _ACTIVE_PROFILE.get()
    if profile is not None and not profile.allows_tool(name):
        return False
    return mode_allows_tool(name, plugin)
