"""Per-chat QQ workspaces (one directory per group / private chat).

The adapter historically ran *every* QQ conversation in the project root, so a
group could read whatever another group left behind, and ``context_compactor``
(the workspace-digest plugin) treated them as one workspace — every chat saw the
same summaries.

This module wires :class:`src.chat_workspace.ChatWorkspaceStore` to the adapter's
own configuration:

* default: ``data/plugin_data/qq_adapter/workspaces/<group_123|private_456>``
  (one directory per conversation, like AstrBot's per-UMO workspaces);
* ``workspace.mode: shared`` restores the old "everyone in one directory"
  behaviour (``workspace.shared_root``, default: project root);
* operators can repoint a single conversation with ``/workspace use`` — the
  mapping is persisted in ``data/plugin_data/qq_adapter/workspaces.json``.

``get_store()`` is also used by ``context_compactor`` so both agree on which
directory belongs to which chat. It is configured once at adapter startup and
reconfigured on config reload; before that it lazily builds a store from
``config.yaml``.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

from pathlib import Path
from typing import Any, Dict, Optional

from src.chat_workspace import ChatWorkspaceStore
from src.workspace import normalize_workspace

from src.logger import get_logger

log = get_logger("qq_adapter")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = _PROJECT_ROOT / "data" / "plugin_data" / "qq_adapter" / "workspaces"
STORE_PATH = _PROJECT_ROOT / "data" / "plugin_data" / "qq_adapter" / "workspaces.json"

_STORE: Optional[ChatWorkspaceStore] = None


def build(config: Optional[Dict[str, Any]] = None) -> ChatWorkspaceStore:
    """Build a store from a merged adapter config (``config.yaml`` shape)."""
    cfg: Dict[str, Any] = {}
    if isinstance(config, dict):
        raw = config.get("workspace")
        if isinstance(raw, dict):
            cfg = raw

    root = str(cfg.get("root") or "").strip()
    shared = str(cfg.get("shared_root") or "").strip()
    return ChatWorkspaceStore(
        normalize_workspace(root) if root else str(DEFAULT_ROOT),
        store_path=str(STORE_PATH),
        mode=str(cfg.get("mode") or "per_chat"),
        # Empty shared_root keeps the legacy behaviour: the project root.
        shared_root=normalize_workspace(shared) if shared else str(_PROJECT_ROOT),
        allow_custom=bool(cfg.get("allow_custom", True)),
        create=bool(cfg.get("create", True)),
    )


def configure(config: Optional[Dict[str, Any]] = None) -> ChatWorkspaceStore:
    """(Re)build the process-wide store; called at startup and config reload."""
    global _STORE
    _STORE = build(config)
    return _STORE


def get_store() -> ChatWorkspaceStore:
    """Return the shared store, building it from ``config.yaml`` on first use."""
    global _STORE
    if _STORE is None:
        try:
            from .config import load_config

            _STORE = build(load_config())
        except Exception as exc:  # pragma: no cover - config must not break chat
            log.error(_i18n_t("qq_adapter_e046302e60", "初始化工作区配置失败: %s"), exc)
            _STORE = build({})
    return _STORE


def workspace_for(key: str, create: bool = False) -> str:
    return get_store().path_for(key, create=create)
