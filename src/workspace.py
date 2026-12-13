"""Workspace context: the directory a conversation runs in.

A *workspace* is a directory acting as the session's project root. It decides
two things:

1. where shell commands and executed code run (their process cwd), and
2. how relative file paths passed to tools are resolved.

The active workspace travels with the executing turn via a :class:`ContextVar`,
so several sessions (CLI + several WebUI sessions) can run different workspaces
concurrently in the same process, including inside worker threads.

Usage from core code (e.g. the chat loop):

    from .workspace import bind_workspace, resolve_path

    with bind_workspace(session.workspace):
        ...  # every tool call inside runs against that workspace

Usage from a plugin tool:

    from src.workspace import current_workspace, resolve_path

    cwd = current_workspace()          # for subprocess(cwd=...)
    target = resolve_path(user_path)   # for open()/Path() calls
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator, Optional

__all__ = [
    "DEFAULT_WORKSPACE",
    "bind_workspace",
    "current_workspace",
    "get_active_workspace",
    "is_within",
    "normalize_workspace",
    "resolve_path",
]


def normalize_workspace(path: Optional[str]) -> str:
    """Return a cleaned, absolute workspace path.

    ``None`` / empty / invalid values fall back to the default workspace, which
    is ``$CHIYUKI_WORKSPACE`` when set, otherwise the process working
    directory. The result is always absolute, but is *not* required to exist.
    """
    if path:
        raw = os.path.expanduser(str(path))
        if raw.strip():
            return os.path.abspath(raw)
    return _default_workspace()


def _default_workspace() -> str:
    env = os.environ.get("CHIYUKI_WORKSPACE", "").strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.abspath(os.getcwd())


DEFAULT_WORKSPACE: str = _default_workspace()

# ``None`` means "nothing bound": current_workspace() then falls back to the
# default. This keeps every pre-existing call site working unchanged.
_ACTIVE: ContextVar[Optional[str]] = ContextVar("chiyuki_workspace", default=None)


def get_active_workspace() -> Optional[str]:
    """Return the explicitly bound workspace, or ``None`` when unbound."""
    return _ACTIVE.get()


def current_workspace() -> str:
    """Return the workspace of the running turn (never ``None``)."""
    bound = _ACTIVE.get()
    if bound:
        return bound
    return DEFAULT_WORKSPACE


@contextmanager
def bind_workspace(path: Optional[str]) -> Iterator[str]:
    """Bind ``path`` as the active workspace for the duration of the block.

    Binding ``None`` is a no-op that still yields the current workspace, so
    callers do not need to branch when a session has no explicit workspace.
    """
    if not path:
        yield current_workspace()
        return

    resolved = normalize_workspace(path)
    token = _ACTIVE.set(resolved)
    try:
        yield resolved
    finally:
        _ACTIVE.reset(token)


def resolve_path(path: Optional[str], workspace: Optional[str] = None) -> str:
    """Resolve ``path`` against a workspace.

    Absolute paths, ``~`` expansion and ``data:`` style URIs are honoured as
    usual; everything else becomes relative to the active workspace instead of
    the process working directory.
    """
    base = workspace or current_workspace()

    if path is None or (isinstance(path, str) and not path.strip()):
        return base

    raw = str(path).strip()
    expanded = os.path.expanduser(raw)
    if os.path.isabs(expanded):
        return os.path.normpath(expanded)
    return os.path.normpath(os.path.join(base, expanded))


def is_within(path: str, root: Optional[str] = None) -> bool:
    """Report whether ``path`` lives inside ``root`` (default: the workspace)."""
    base = Path(root or current_workspace()).resolve()
    try:
        candidate = Path(path).resolve()
    except OSError:
        return False
    try:
        candidate.relative_to(base)
        return True
    except ValueError:
        return False
