from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("web_ui")

import os
import threading
import uuid
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from src.chat import ChatSession
from src.stream import StreamProcessor
from src.hooks import HookManager
from src.summarizer import ThinkingSummarizer
from src.workspace import normalize_workspace
from . import settings as web_settings
from . import storage, workspaces

from src.logger import get_logger

log = get_logger("web_ui")

# Sentinel for "do not check the owner". Used by internal callers (turn
# workers, cleanup) that already know the session exists; every request-facing
# call passes a concrete owner (a uid) or ``None`` (the legacy/single-user
# store, which is active when WebUI accounts are disabled).
_ANY = object()


class SessionManager:
    """All WebUI sessions of the process, partitioned by account.

    Each session carries an ``owner`` (an account uid, or ``None`` for the
    legacy single-user store). Workspace lists are kept per owner as well, so
    two accounts on the same port never see each other's conversations or
    folders.
    """

    def __init__(self, workspace_root: Optional[str] = None):
        self._sessions: Dict[str, ChatSession] = {}
        self._meta: Dict[str, dict] = {}
        self._lock = threading.RLock()
        self._companion_locks: Dict[str, threading.Lock] = {}

        self._main_client = None
        self._summarizer = None
        self._cmd_registry = None
        self._tool_registry = None
        self._hook_manager = None
        self._summary_client = None
        self._thinking_summarize = True
        self._plugin_manager = None
        self._profile_manager = None
        self._mode_manager = None

        # Directory used when a session has no workspace of its own. Resolved
        # once at startup so later cwd changes cannot move it. Accounts get
        # their own folder under ``data/plugin_data/Web/users/<uid>/workspace``.
        self._default_root = normalize_workspace(
            workspace_root or os.environ.get("CHIYUKI_WORKSPACE") or os.getcwd()
        )
        self._workspaces: Dict[Optional[str], List[dict]] = {}
        self._default_ws: Dict[Optional[str], str] = {}
        self._default_roots: Dict[Optional[str], str] = {}

    # ------------------------------------------------------------------ setup

    def configure(self, main_client, summarizer, cmd_registry, tool_registry,
                  hook_manager, summary_client=None, thinking_summarize: bool = True,
                  plugin_manager=None, profile_manager=None, mode_manager=None):
        self._main_client = main_client
        self._summarizer = summarizer
        self._cmd_registry = cmd_registry
        self._tool_registry = tool_registry
        self._hook_manager = hook_manager
        self._summary_client = summary_client
        self._thinking_summarize = bool(thinking_summarize)
        self._plugin_manager = plugin_manager
        self._profile_manager = profile_manager
        self._mode_manager = mode_manager
        self._load_existing()

    # ------------------------------------------------------- owner / workspace

    def default_root_for(self, owner: Optional[str] = None) -> str:
        """Default cwd for an owner (account workspace dir, else project root)."""
        if owner is None:
            return self._default_root
        cached = self._default_roots.get(owner)
        if cached:
            return cached
        try:
            target = storage.ensure_user_dirs(owner)
            path = normalize_workspace(str(target))
        except Exception as exc:
            log.warning(_i18n_t("web_ui_2cec14c167", "无法为账号 %s 创建工作目录: %s"), owner, exc)
            path = self._default_root
        self._default_roots[owner] = path
        return path

    def _init_owner_workspaces(self, owner: Optional[str]):
        """Load persisted workspaces for one owner and guarantee a default."""
        with self._lock:
            loaded = workspaces.load(owner)
            self._workspaces[owner] = loaded

            default = next((w for w in loaded if w.get("is_default")), None)
            if default is None:
                root = self.default_root_for(owner)
                existing = {w["path"]: w for w in loaded}
                record = existing.get(root)
                if record is None:
                    record = {
                        "id": workspaces.new_id(),
                        "path": root,
                        "name": workspaces.display_name(root),
                        "created_at": workspaces.now(),
                        "is_default": True,
                    }
                    loaded.append(record)
                else:
                    record["is_default"] = True
                default = record
                self._save_workspaces(owner)
            self._default_ws[owner] = default["id"]

    def _save_workspaces(self, owner: Optional[str]) -> None:
        workspaces.save(self._workspaces.get(owner, []), owner)

    def workspaces_for(self, owner: Optional[str] = None) -> List[dict]:
        with self._lock:
            if owner not in self._workspaces:
                self._init_owner_workspaces(owner)
            return list(self._workspaces.get(owner, []))

    def _find_workspace(self, wid: Optional[str],
                        owner=_ANY) -> Tuple[Optional[str], Optional[dict]]:
        if not wid:
            return None, None
        with self._lock:
            keys = list(self._workspaces.keys()) if owner is _ANY else [owner]
            for key in keys:
                for record in self._workspaces.get(key, []):
                    if record.get("id") == wid:
                        return key, record
        return None, None

    def _workspace_by_id(self, wid: Optional[str], owner=_ANY) -> Optional[dict]:
        return self._find_workspace(wid, owner)[1]

    def _workspace_path(self, wid: Optional[str], owner=_ANY) -> str:
        record = self._workspace_by_id(wid, owner)
        if record:
            return record["path"]
        if owner is _ANY:
            return self._default_root
        return self.default_root_for(owner)

    def default_workspace_id(self, owner: Optional[str] = None) -> str:
        with self._lock:
            if owner not in self._default_ws:
                self._init_owner_workspaces(owner)
            return self._default_ws.get(owner) or ""

    def workspace_summaries(self, owner: Optional[str] = None) -> List[dict]:
        """Workspaces with their session counts and on-disk status."""
        with self._lock:
            records = self.workspaces_for(owner)
            counts: Dict[str, int] = {}
            for meta in self._meta.values():
                if meta.get("owner", None) != owner:
                    continue
                wid = meta.get("workspace_id")
                counts[wid] = counts.get(wid, 0) + 1

            result = []
            for w in records:
                path = w["path"]
                result.append({
                    "id": w["id"],
                    "name": w.get("name") or workspaces.display_name(path),
                    "path": path,
                    "created_at": w.get("created_at"),
                    "is_default": bool(w.get("is_default")),
                    "exists": os.path.isdir(path),
                    "session_count": counts.get(w["id"], 0),
                })
            result.sort(key=lambda w: (not w["is_default"], w["created_at"] or ""))
            return result

    def create_workspace(self, path: str, name: Optional[str] = None,
                         owner: Optional[str] = None) -> dict:
        """Register ``path`` as a workspace. Existing entries are returned as is."""
        if not path or not str(path).strip():
            raise ValueError("empty path")

        normalized = workspaces.normalize(str(path).strip())
        if not os.path.exists(normalized):
            raise FileNotFoundError(normalized)
        if not os.path.isdir(normalized):
            raise NotADirectoryError(normalized)

        with self._lock:
            records = self.workspaces_for(owner)
            for w in records:
                if w["path"] == normalized:
                    return self._workspace_view(w, owner)

            record = {
                "id": workspaces.new_id(),
                "path": normalized,
                "name": (name or "").strip() or workspaces.display_name(normalized),
                "created_at": workspaces.now(),
                "is_default": False,
            }
            self._workspaces[owner] = records + [record]
            self._save_workspaces(owner)
            return self._workspace_view(record, owner)

    def _workspace_view(self, record: dict, owner=_ANY) -> dict:
        count = sum(1 for m in self._meta.values()
                    if m.get("workspace_id") == record["id"]
                    and (owner is _ANY or m.get("owner", None) == owner))
        return {
            "id": record["id"],
            "name": record.get("name") or workspaces.display_name(record["path"]),
            "path": record["path"],
            "created_at": record.get("created_at"),
            "is_default": bool(record.get("is_default")),
            "exists": os.path.isdir(record["path"]),
            "session_count": count,
        }

    def rename_workspace(self, wid: str, name: str, owner=_ANY) -> bool:
        """Rename a workspace. Blank names and duplicates are rejected (DSH parity)."""
        with self._lock:
            key, record = self._find_workspace(wid, owner)
            if not record or not name or not name.strip():
                return False
            cleaned = name.strip()
            for w in self._workspaces.get(key, []):
                if w["id"] != wid and (w.get("name") or "").strip() == cleaned:
                    return False
            record["name"] = cleaned
            self._save_workspaces(key)
            return True

    def delete_workspace(self, wid: str, delete_sessions: bool = False,
                         owner=_ANY) -> bool:
        """Remove a workspace from the list.

        Sessions are never silently destroyed: by default they move to the
        default workspace (``delete_sessions=True`` removes them instead).
        The default workspace itself cannot be removed.
        """
        with self._lock:
            key, record = self._find_workspace(wid, owner)
            if not record or record.get("is_default"):
                return False

            ws_owner = key
            default_wid = self.default_workspace_id(ws_owner)
            default_path = self._workspace_path(default_wid, ws_owner)

            affected = [sid for sid, m in self._meta.items()
                        if m.get("workspace_id") == wid
                        and m.get("owner", None) == ws_owner]

            if delete_sessions:
                for sid in affected:
                    self.delete_session(sid)
            else:
                for sid in affected:
                    meta = self._meta[sid]
                    meta["workspace_id"] = default_wid
                    if sid in self._sessions:
                        self._sessions[sid].workspace = default_path
                    self._save(sid)

            self._workspaces[key] = [w for w in self._workspaces.get(key, [])
                                     if w["id"] != wid]
            self._save_workspaces(key)
            return True

    def update_workspace_path(self, wid: str, path: str, owner=_ANY) -> bool:
        """Point an existing workspace at another directory."""
        if not path or not str(path).strip():
            return False
        normalized = workspaces.normalize(str(path).strip())
        if not os.path.isdir(normalized):
            return False

        with self._lock:
            key, record = self._find_workspace(wid, owner)
            if not record:
                return False
            for w in self._workspaces.get(key, []):
                if w["id"] != wid and w["path"] == normalized:
                    return False
            record["path"] = normalized
            self._save_workspaces(key)

            for sid, meta in self._meta.items():
                if meta.get("workspace_id") == wid:
                    if sid in self._sessions:
                        self._sessions[sid].workspace = normalized
                    self._save(sid)
            return True

    # --------------------------------------------------------------- sessions

    def _new_chat_session(self, workspace_path: Optional[str] = None,
                          sid: Optional[str] = None,
                          mode_id: Optional[str] = None,
                          workspace_digest: bool = True,
                          model_preset_id: Optional[str] = None) -> ChatSession:
        return ChatSession(
            self._main_client,
            StreamProcessor(
                self._summarizer, show_thinking=True, terminal_output=False,
                summarize_thinking=self._thinking_summarize,
            ),
            self._summarizer,
            self._cmd_registry,
            self._plugin_manager,
            self._tool_registry,
            self._hook_manager,
            show_thinking=True,
            workspace=workspace_path or self._default_root,
            profile_manager=self._profile_manager,
            umo=f"web:session:{sid}" if sid else None,
            mode_manager=self._mode_manager,
            mode_id=mode_id,
            workspace_digest=workspace_digest,
            model_preset_id=model_preset_id,
        )

    def companion_lock(self, sid: str) -> threading.Lock:
        with self._lock:
            return self._companion_locks.setdefault(sid, threading.Lock())

    def set_thinking_summarize(self, value: bool) -> None:
        """Apply the summary/raw thinking choice to existing WebUI sessions."""
        self._thinking_summarize = bool(value)
        with self._lock:
            for session in self._sessions.values():
                processor = getattr(session, 'processor', None)
                if processor is not None:
                    processor.summarize_thinking = self._thinking_summarize

    def apply_persona(self, system_prompt: str, character_id: str) -> None:
        """Hot-apply a persona switch to the live client and every session.

        Every ``ChatSession`` shares the same ``MainModelClient``, so updating
        it once is enough for new turns; the per-session ``_system_message`` is
        rebuilt so an already-open conversation picks the new character up on
        its next turn instead of waiting for a restart.
        """
        client = self._main_client
        if client is not None:
            try:
                client.system_prompt = system_prompt or '(Default)'
                client.character_id = character_id or '(Default)'
            except Exception:
                pass

        with self._lock:
            for session in self._sessions.values():
                try:
                    session._system_message = session._build_system_message()
                except Exception:
                    pass
            first = next(iter(self._sessions.values()), None)

        ctx = getattr(self._plugin_manager, 'ctx', None)
        if ctx is not None and first is not None:
            try:
                ctx.system_message = first._system_message
            except Exception:
                pass

    # ----------------------------------------------------------------- loading

    def _load_existing(self):
        owners: List[Optional[str]] = [None] + list(storage.list_owners())
        for owner in owners:
            try:
                self._init_owner_workspaces(owner)
            except Exception as exc:
                log.exception(_i18n_t("web_ui_7448fc96b4", "初始化账号 %s 的工作区失败: %s"), owner, exc)
                self._workspaces.setdefault(owner, [])
                self._default_ws.setdefault(owner, "")
            for entry in storage.load_index(owner):
                sid = entry.get("id")
                try:
                    self._restore_session(entry, owner)
                except Exception as exc:
                    # One unreadable session (or a plugin raising while its
                    # system prompt is rebuilt) must not abort WebUI startup.
                    log.exception(_i18n_t("web_ui_ca9cb331fe", "恢复会话 %s 失败，已跳过: %s"), sid, exc)

    def _restore_session(self, entry: dict, owner: Optional[str] = None):
        sid = entry["id"]
        data = storage.load_session_data(sid, owner)
        wid = entry.get("workspace_id") or (data.get("workspace_id"))
        if not wid or not self._workspace_by_id(wid, owner):
            # Unknown/removed workspace: sessions fall back to the default
            # workspace rather than becoming unreachable.
            wid = self.default_workspace_id(owner)
        workspace_path = self._workspace_path(wid, owner)
        mode_id = entry.get("mode") or data.get("mode")
        # Sessions that predate the toggle keep the old behaviour (background on)
        # so an ongoing conversation does not suddenly lose its context.
        workspace_digest = bool(entry.get(
            "workspace_digest", data.get("workspace_digest", True)))
        session = self._new_chat_session(workspace_path, sid=sid, mode_id=mode_id,
                                         workspace_digest=workspace_digest,
                                         model_preset_id=entry.get("model_id") or data.get("model_id"))
        session.conversation_history = data.get("history", [])
        # Tools loaded through ``load_tools`` before the restart stay in the
        # tool list (unknown/disabled names are filtered out there).
        restored = session.restore_tool_discovery(data.get("tool_discovery"))
        if restored:
            log.debug(_i18n_t("web_ui_2095578c4e", "恢复会话已加载工具 %s: %s"), sid, restored)
        self._sessions[sid] = session
        meta = {
            "id": sid,
            "name": entry.get("name", f"Session {sid}"),
            "created_at": entry.get("created_at", datetime.now().isoformat()),
            "updated_at": entry.get("updated_at", datetime.now().isoformat()),
            "message_count": entry.get("message_count", 0),
            "workspace_id": wid,
            "mode": session.active_mode_id,
            "model_id": session.model_preset_id,
            "owner": owner,
            "workspace_digest": workspace_digest,
        }
        # Sessions created before the toggle follow their mode's default; an
        # explicit choice made in the composer wins after a restart.
        stored_stream = entry.get("stream", data.get("stream"))
        if stored_stream is not None:
            meta["stream"] = bool(stored_stream)
        self._meta[sid] = meta
        # Adopt legacy sessions into the index so grouping survives restart.
        if entry.get("workspace_id") != wid:
            self._save(sid)

    # ----------------------------------------------------------------- saving

    def _index_entries(self, owner: Optional[str]) -> list:
        entries = []
        for m in self._meta.values():
            if m.get("owner", None) != owner:
                continue
            entries.append({
                "id": m["id"],
                "name": m["name"],
                "created_at": m["created_at"],
                "updated_at": m.get("updated_at", m["created_at"]),
                "message_count": m.get("message_count", 0),
                "workspace_id": m.get("workspace_id"),
                "mode": m.get("mode"),
                "model_id": m.get("model_id"),
                "workspace_digest": bool(m.get("workspace_digest", True)),
                "stream": self.streaming_enabled(m["id"]),
            })
        return entries

    def _save(self, sid: str):
        meta = self._meta.get(sid)
        if not meta:
            return
        with self._lock:
            owner = meta.get("owner", None)
            session = self._sessions.get(sid)
            mode_id = session.active_mode_id if session is not None else meta.get("mode")
            meta["mode"] = mode_id
            model_id = session.model_preset_id if session is not None else meta.get("model_id")
            meta["model_id"] = model_id
            storage.save_session(sid, {
                "id": sid,
                "name": meta["name"],
                "created_at": meta["created_at"],
                "updated_at": datetime.now().isoformat(),
                "message_count": meta.get("message_count", 0),
                "workspace_id": meta.get("workspace_id"),
                "workspace_path": self._workspace_path(meta.get("workspace_id"), owner),
                "mode": mode_id,
                "model_id": model_id,
                "workspace_digest": bool(meta.get("workspace_digest", True)),
                "stream": self.streaming_enabled(sid),
                "history": session.conversation_history if session is not None else [],
                "tool_discovery": session.tool_discovery_state()
                if session is not None and hasattr(session, "tool_discovery_state") else {},
            }, owner)
            storage.save_index(self._index_entries(owner), owner)

    # --------------------------------------------------------------- accessors

    def owner_of(self, sid: str) -> Optional[str]:
        """Account uid owning a session (``None`` = legacy store)."""
        meta = self._meta.get(sid)
        return meta.get("owner", None) if meta else None

    def known_owners(self) -> List[Optional[str]]:
        """Every owner with data in memory (used for fan-out broadcasts)."""
        with self._lock:
            owners = set(self._workspaces.keys())
            for meta in self._meta.values():
                owners.add(meta.get("owner", None))
        if not owners:
            owners.add(None)
        return sorted(owners, key=lambda o: (o is not None, o or ""))

    def has_session(self, sid: str) -> bool:
        return sid in self._meta

    def _owned(self, sid: str, owner=_ANY) -> bool:
        if owner is _ANY:
            return sid in self._meta
        meta = self._meta.get(sid)
        return meta is not None and meta.get("owner", None) == owner

    def create_session(self, name: str = None, workspace_id: str = None,
                       mode_id: str = None,
                       owner: Optional[str] = None,
                       workspace_digest: Optional[bool] = None) -> str:
        sid = str(uuid.uuid4())[:8]
        if not name:
            name = f"Session {sid}"

        # ``None`` = follow the WebUI config default (off unless the operator
        # opts in via ``session.inherit_workspace_digest``).
        if workspace_digest is None:
            workspace_digest = web_settings.get_session_settings()[
                "inherit_workspace_digest"]
        workspace_digest = bool(workspace_digest)

        wid = workspace_id if self._workspace_by_id(workspace_id, owner) \
            else self.default_workspace_id(owner)
        session = self._new_chat_session(self._workspace_path(wid, owner), sid=sid,
                                         mode_id=mode_id,
                                         workspace_digest=workspace_digest)

        with self._lock:
            self._sessions[sid] = session
            self._meta[sid] = {
                "id": sid,
                "name": name,
                "created_at": datetime.now().isoformat(),
                "updated_at": datetime.now().isoformat(),
                "message_count": 0,
                "workspace_id": wid,
                "mode": session.active_mode_id,
                "model_id": session.model_preset_id,
                "owner": owner,
                "workspace_digest": workspace_digest,
                # Chat modes (daily / companion) start with streaming off: the
                # final answer must exist before segmentation / stickers run.
                "stream": bool(getattr(session.active_mode, "streaming", True)),
            }
            self._save(sid)
        return sid

    def set_session_workspace(self, sid: str, workspace_id: str,
                              owner=_ANY) -> bool:
        """Move a session to another workspace (its tools follow immediately)."""
        with self._lock:
            meta = self._meta.get(sid)
            if meta is None:
                return False
            scope = meta.get("owner", None) if owner is _ANY else owner
            record = self._workspace_by_id(workspace_id, scope)
            if not record:
                return False
            if owner is not _ANY and meta.get("owner", None) != owner:
                return False
            meta["workspace_id"] = workspace_id
            if sid in self._sessions:
                self._sessions[sid].workspace = record["path"]
            self._save(sid)
            return True

    def set_session_workspace_digest(self, sid: str, enabled: bool,
                                     owner=_ANY) -> bool:
        """Turn the workspace-background injection on/off for one session.

        The flag lives on the live ``ChatSession`` (the compactor reads it at
        injection time) and in the persisted metadata, so it survives a restart.
        """
        with self._lock:
            if not self._owned(sid, owner):
                return False
            meta = self._meta.get(sid)
            if meta is None:
                return False
            meta["workspace_digest"] = bool(enabled)
            session = self._sessions.get(sid)
            if session is not None:
                session.workspace_digest = bool(enabled)
            self._save(sid)
            return True

    def streaming_enabled(self, sid: str) -> bool:
        """Whether replies in ``sid`` should be streamed to the browser.

        An explicit per-session choice wins; otherwise the active mode decides.
        Chat modes (daily / companion) default to off so the finished answer can
        be segmented and decorated with stickers before anything is shown.
        """
        with self._lock:
            meta = self._meta.get(sid)
            if meta is None:
                return True
            stored = meta.get("stream")
            if isinstance(stored, bool):
                return stored
            session = self._sessions.get(sid)
            mode = getattr(session, "active_mode", None) if session else None
            return bool(getattr(mode, "streaming", True))

    def set_session_stream(self, sid: str, enabled: bool, owner=_ANY) -> bool:
        """Persist the per-session streaming choice (True = stream tokens)."""
        with self._lock:
            if not self._owned(sid, owner):
                return False
            meta = self._meta.get(sid)
            if meta is None:
                return False
            meta["stream"] = bool(enabled)
            self._save(sid)
            return True

    def apply_mode_stream_policy(self, sid: str, mode=None, owner=_ANY) -> bool:
        """Auto-disable streaming when a mode says it needs the full answer."""
        if not self._owned(sid, owner):
            return False
        if mode is None:
            session = self._sessions.get(sid)
            mode = getattr(session, "active_mode", None) if session else None
        if mode is None or bool(getattr(mode, "streaming", True)):
            return self.streaming_enabled(sid)
        self.set_session_stream(sid, False, owner)
        return False

    def set_session_mode(self, sid: str, mode_id: str, owner=_ANY):
        """Switch a session's execution mode and persist the choice.

        Returns the applied mode dict, or ``None`` when the session/mode does
        not exist. Existing turns resolve their tools through the bound mode,
        so the change takes effect on the next turn.
        """
        if not self._owned(sid, owner):
            return None
        session = self._sessions.get(sid)
        if session is None:
            return None
        mode = session.set_mode(mode_id)
        if mode is None:
            return None
        self.update_meta(sid, mode=mode.id)
        # Switching *into* a pure-chat mode disables streaming; a user who
        # explicitly re-enables it in the composer keeps that choice afterwards.
        self.apply_mode_stream_policy(sid, mode, owner)
        return mode.to_dict()

    def set_session_model(self, sid: str, model_id: str, owner=_ANY):
        """Select a model for one conversation without changing global config."""
        session = self.get_session(sid, owner)
        if session is None:
            return None
        try:
            preset = session.set_model_preset(model_id)
        except ValueError:
            return None
        self.update_meta(sid, model_id=session.model_preset_id)
        return preset

    def modes_payload(self) -> dict:
        """Effective mode list + default, for the state payload / selector."""
        manager = self._mode_manager
        if manager is None:
            return {"modes": [], "default_mode_id": "build"}
        return manager.payload()

    def get_session(self, sid: str, owner=_ANY) -> Optional[ChatSession]:
        if not self._owned(sid, owner):
            return None
        return self._sessions.get(sid)

    def sessions_snapshot(self) -> List[ChatSession]:
        """Every live session, for process-wide operations (restart cleanup)."""
        with self._lock:
            return list(self._sessions.values())

    def get_meta(self, sid: str, owner=_ANY) -> Optional[dict]:
        if not self._owned(sid, owner):
            return None
        return self._meta.get(sid)

    def get_workspace_id(self, sid: str, owner=_ANY) -> Optional[str]:
        meta = self.get_meta(sid, owner)
        return meta.get("workspace_id") if meta else None

    def update_meta(self, sid: str, **kwargs):
        with self._lock:
            if sid in self._meta:
                self._meta[sid].update(kwargs)
                self._meta[sid]["updated_at"] = datetime.now().isoformat()
                self._save(sid)

    def delete_session(self, sid: str, owner=_ANY):
        with self._lock:
            if not self._owned(sid, owner):
                return
            meta = self._meta.get(sid) or {}
            scope = meta.get("owner", None)
            self._sessions.pop(sid, None)
            self._meta.pop(sid, None)
            storage.delete_session(sid, scope)
            storage.save_index(self._index_entries(scope), scope)

    def purge_owner(self, owner: str) -> None:
        """Drop every in-memory and on-disk trace of an account (delete account)."""
        if owner is None:
            return
        with self._lock:
            doomed = [sid for sid, m in self._meta.items()
                      if m.get("owner", None) == owner]
            for sid in doomed:
                self._sessions.pop(sid, None)
                self._meta.pop(sid, None)
            self._workspaces.pop(owner, None)
            self._default_ws.pop(owner, None)
            self._default_roots.pop(owner, None)
            storage.delete_user_data(owner)
            log.info(_i18n_t("web_ui_1ae40cc727", "已清理账号 %s 的 %d 个会话"), owner, len(doomed))

    def claim_legacy(self, owner: str) -> bool:
        """Move pre-account sessions/workspaces into ``owner``'s store."""
        if owner is None:
            return False
        with self._lock:
            try:
                moved = storage.claim_legacy(owner)
            except Exception as exc:
                log.exception(_i18n_t("web_ui_26612baf42", "认领旧会话失败: %s"), exc)
                return False
            if not moved:
                return False
            for sid, meta in list(self._meta.items()):
                if meta.get("owner", None) is None:
                    meta["owner"] = owner
                    self._save(sid)
            merged: Dict[str, dict] = {}
            for record in workspaces.load(owner):
                merged[record["path"]] = record
            for record in self._workspaces.pop(None, []):
                merged.setdefault(record["path"], record)
            self._workspaces[owner] = list(merged.values())
            self._default_ws.pop(owner, None)
            self._init_owner_workspaces(owner)
            self._save_workspaces(owner)
            log.info(_i18n_t("web_ui_49bd2037ee", "已把旧版 WebUI 数据认领给账号 %s"), owner)
            return True

    def list_sessions(self, owner: Optional[str] = None) -> list:
        result = []
        for sid, meta in self._meta.items():
            if meta.get("owner", None) != owner:
                continue
            session = self._sessions.get(sid)
            result.append({
                "id": sid,
                "name": meta["name"],
                "created_at": meta["created_at"],
                "updated_at": meta.get("updated_at", meta["created_at"]),
                "message_count": meta.get("message_count", 0),
                "workspace_id": meta.get("workspace_id"),
                "mode": session.active_mode_id if session is not None
                else (meta.get("mode") or "build"),
                "model_id": session.model_preset_id if session is not None
                else (meta.get("model_id") or "follow_config"),
                "effective_model": session.effective_model() if session is not None else None,
                "workspace_digest": bool(meta.get("workspace_digest", True)),
                "stream": self.streaming_enabled(sid),
            })
        result.sort(key=lambda x: x["created_at"], reverse=True)
        return result

    def get_history(self, sid: str, owner=_ANY) -> list:
        session = self.get_session(sid, owner)
        if session:
            return session.conversation_history
        return []

    def rename_session(self, sid: str, name: str, owner=_ANY):
        with self._lock:
            if self._owned(sid, owner) and sid in self._meta:
                self._meta[sid]["name"] = name
                self._save(sid)

    def clear_history(self, sid: str, owner=_ANY):
        with self._lock:
            session = self.get_session(sid, owner)
            if session:
                session.conversation_history.clear()
                reset_context = getattr(session, 'reset_turn_context', None)
                if callable(reset_context):
                    reset_context()
                try:
                    # Drop on-demand loaded tools with the context they were
                    # loaded for.
                    session.reset_tool_discovery()
                except Exception:
                    pass
                if sid in self._meta:
                    self._meta[sid]["message_count"] = 0
                self._save(sid)

    def auto_name_session(self, sid: str):
        if not self._summary_client or sid not in self._sessions:
            return
        history = self._sessions[sid].conversation_history
        if len(history) < 2:
            return

        first_user = ""
        first_assistant = ""
        for msg in history:
            if msg["role"] == "user" and not first_user:
                # Prefer the clean display text over the model-facing content
                # (which carries inlined <file_contents> blocks).
                first_user = (msg.get("display") or msg["content"])[:500]
            elif msg["role"] == "assistant" and first_user and not first_assistant:
                first_assistant = msg["content"][:500]
            if first_user and first_assistant:
                break
        if not first_user or not first_assistant:
            return

        prompt = (
            "Based on the following conversation, generate a very short session title "
            "(max 5 words, in the user's language). Output ONLY the title, nothing else.\n\n"
            f"User: {first_user}\n\nAssistant: {first_assistant}"
        )
        try:
            raw = self._summary_client.summarize(
                "You generate short session titles. Output only the title, no extra text.",
                prompt,
                temperature=0.3,
                max_tokens=60,
            )
            title = raw.strip().strip('"').strip("'").strip()
            if title:
                self.rename_session(sid, title)
                return
            # A reasoning model whose ``thinking`` flag is not honoured burns
            # the whole token budget on ``reasoning_content`` and returns an
            # empty body. Never stay silent: fall back to the user's words so
            # the session still gets a usable name.
            log.warning(_i18n_t(
                "web_ui_auto_name_empty",
                "Auto-name: 摘要模型返回空结果，改用首条消息命名"))
        except Exception as e:
            log.error(f"Auto-name error: {e}")
            log.warning(_i18n_t(
                "web_ui_auto_name_fallback",
                "Auto-name: 摘要模型调用失败，改用首条消息命名"))
        self._fallback_name_session(sid, first_user)

    def _fallback_name_session(self, sid: str, first_user: str):
        """Name the session from the user's own words (LLM-free fallback)."""
        text = " ".join(str(first_user or "").split())
        if not text:
            return
        # Cut at the first newline/blank and clamp the length; Chinese chars
        # carry more information per char, so use a smaller cap for CJK.
        title = text.split("\n", 1)[0].split("。", 1)[0].split("，", 1)[0].strip()
        limit = 20 if any("\u4e00" <= ch <= "\u9fff" for ch in title) else 40
        if len(title) > limit:
            title = title[:limit] + "…"
        if title:
            self.rename_session(sid, title)
