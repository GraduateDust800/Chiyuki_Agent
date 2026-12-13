"""Per-conversation workspace directories.

AstrBot gives every unified message origin (a group, a private chat, a webchat
session, ...) its own directory under ``data/workspaces``. That single decision
buys two things at once:

* one group can no longer read or overwrite another group's files;
* the workspace-digest feature (``context_compactor``) caches its summaries
  *per workspace path*, so isolated directories automatically stop conversations
  from leaking context into each other.

This module is the platform-neutral half of that idea: a small registry that
maps a conversation key (``"group:1127922516"``, ``"private:1299168661"``, ...)
to an absolute directory, with an optional persisted override so an operator
can point several conversations at one shared project directory
(``/workspace use <path>``).

Design notes:

* The default layout is ``<root>/<safe key>`` — ``group:123`` becomes
  ``group_123``, mirroring AstrBot's ``normalize_umo_for_workspace``.
* ``mode="shared"`` reproduces the pre-per-chat behaviour: every conversation
  uses one directory (``shared_root``).
* Overrides live in a single JSON file next to the root, written atomically, so
  a restart (or a config reload) keeps them.
* Directories are created on demand. Reads that only *inspect* the mapping can
  pass ``create=False`` so listing chats does not litter the disk.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from .logger import get_logger

log = get_logger("chat_workspace")

__all__ = ["ChatWorkspaceStore", "safe_dir_name"]

# Everything that is not filesystem-friendly becomes ``_``. Kept intentionally
# close to AstrBot's ``re.sub(r"[^A-Za-z0-9._-]+", "_", umo)`` so directory
# names look the same to anyone coming from that project.
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_dir_name(key: str) -> str:
    """Turn a conversation key into a filesystem-safe single path segment."""
    text = _UNSAFE.sub("_", str(key or "").strip()).strip("._-")
    return text or "unknown"


def _abs(path: Any) -> str:
    """Absolutise ``path`` (with ``~`` expansion) without requiring existence."""
    return os.path.realpath(os.path.abspath(os.path.expanduser(str(path))))


class ChatWorkspaceStore:
    """Map conversation keys to workspace directories, with overrides."""

    def __init__(
        self,
        root: str,
        *,
        store_path: Optional[str] = None,
        mode: str = "per_chat",
        shared_root: Optional[str] = None,
        allow_custom: bool = True,
        create: bool = True,
    ):
        self.root = _abs(root)
        self.store_path = Path(
            store_path) if store_path else Path(self.root).parent / "workspaces.json"
        self.mode = "shared" if str(mode or "").strip().lower() == "shared" else "per_chat"
        # ``shared`` mode (and ``/workspace reset`` in that mode) uses this.
        self.shared_root = _abs(shared_root) if str(shared_root or "").strip() else None
        self.allow_custom = bool(allow_custom)
        self.create = bool(create)
        self._lock = threading.RLock()
        self._overrides: Dict[str, str] = {}
        self._load()

    # ------------------------------------------------------------- persistence

    def _load(self) -> None:
        try:
            raw = self.store_path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except Exception:
            return
        overrides = data.get("overrides") if isinstance(data, dict) else None
        if not isinstance(overrides, dict):
            return
        for key, value in overrides.items():
            if not isinstance(value, str) or not value.strip():
                continue
            self._overrides[str(key)] = _abs(value)

    def _save(self) -> None:
        payload = {
            "version": 1,
            "root": self.root,
            "mode": self.mode,
            "shared_root": self.shared_root or "",
            "overrides": dict(self._overrides),
        }
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.store_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.store_path)
        except Exception as exc:  # pragma: no cover - best effort
            log.error(_i18n_t("chat_workspace_21b6ccf3cd", "保存工作区映射失败 %s: %s"), self.store_path, exc)

    # ------------------------------------------------------------------ lookup

    def default_path(self, key: str) -> str:
        """The directory ``key`` uses when it has no explicit override."""
        if self.mode == "shared":
            return self.shared_root or self.root
        return os.path.join(self.root, safe_dir_name(key))

    def is_override(self, key: str) -> bool:
        return key in self._overrides

    def path_for(self, key: str, create: Optional[bool] = None) -> str:
        """Absolute workspace path for ``key`` (optionally creating it)."""
        with self._lock:
            path = self._overrides.get(key) or self.default_path(key)
        return self._ensure(path, create)

    def _ensure(self, path: str, create: Optional[bool]) -> str:
        should = self.create if create is None else bool(create)
        if should:
            try:
                os.makedirs(path, exist_ok=True)
            except Exception as exc:  # pragma: no cover - best effort
                log.error(_i18n_t("chat_workspace_dfcb417c21", "创建工作区失败 %s: %s"), path, exc)
        return path

    # ------------------------------------------------------------------ switch

    def resolve_target(self, target: str) -> str:
        """Resolve user input (directory name under the root, or a path).

        Relative values are interpreted **inside the root**; absolute values are
        accepted as-is unless ``allow_custom`` is false, in which case they must
        still stay inside the root.
        """
        raw = str(target or "").strip()
        if not raw:
            raise ValueError("empty workspace path")
        raw = os.path.expanduser(raw)
        path = _abs(raw) if os.path.isabs(raw) else _abs(os.path.join(self.root, raw))
        if not self.allow_custom and not self.is_within(path):
            raise ValueError(f"workspace escapes the root: {path}")
        return path

    def is_within(self, path: str, root: Optional[str] = None) -> bool:
        base = root or self.root
        try:
            return os.path.commonpath([_abs(path), _abs(base)]) == _abs(base)
        except ValueError:
            return False

    def set(self, key: str, target: str) -> str:
        """Point ``key`` at ``target`` and persist the override."""
        path = self.resolve_target(target)
        self._ensure(path, True)
        with self._lock:
            self._overrides[key] = path
            self._save()
        return path

    def reset(self, key: str) -> str:
        """Drop ``key``'s override; return its default directory."""
        with self._lock:
            self._overrides.pop(key, None)
            self._save()
        return self._ensure(self.default_path(key), True)

    # ------------------------------------------------------------------ views

    def relative(self, path: str) -> str:
        """``path`` relative to the root when possible, else absolute."""
        try:
            if self.is_within(path):
                return os.path.relpath(path, self.root)
        except Exception:
            pass
        return _abs(path)

    def overrides(self) -> Dict[str, str]:
        with self._lock:
            return dict(self._overrides)

    def list_dirs(self) -> List[dict]:
        """Directories under the root plus any custom override targets."""
        entries: List[dict] = []
        seen: Dict[str, dict] = {}
        try:
            children = sorted(Path(self.root).iterdir(), key=lambda p: p.name.lower())
        except OSError:
            children = []
        users: Dict[str, List[str]] = {}
        for key, path in self.overrides().items():
            users.setdefault(_abs(path), []).append(key)
        for child in children:
            if not child.is_dir():
                continue
            path = _abs(child)
            entry = {
                "name": child.name,
                "path": path,
                "chats": sorted(users.get(path, [])),
                "inside_root": True,
            }
            entries.append(entry)
            seen[path] = entry
        for path, keys in users.items():
            if path in seen or self.is_within(path):
                continue
            entries.append({
                "name": Path(path).name or path,
                "path": path,
                "chats": sorted(keys),
                "inside_root": False,
            })
        return entries

    def snapshot(self) -> Dict[str, Any]:
        return {
            "root": self.root,
            "store_path": str(self.store_path),
            "mode": self.mode,
            "shared_root": self.shared_root or "",
            "allow_custom": self.allow_custom,
            "overrides": self.overrides(),
        }
