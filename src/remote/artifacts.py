"""Media artifacts produced on a plugin host and delivered on the main side.

A remote plugin runs on another machine. When it produces an image or a file,
the path it returns is meaningless to the user's frontend, so two halves of a
handoff live here:

**Host side** — :class:`ArtifactCollector` records files produced during one
tool/command call. Files are found in two ways:

1. *explicitly*, when a plugin calls :func:`src.media_delivery.deliver_image`
   (which registers the path and returns a marker instead of a local path);
2. *by scanning* the returned text/JSON for path-looking values
   (``path`` / ``file`` / ``saved_to`` / ``images`` / ... and absolute paths).

Only regular files inside the configured artifact roots are accepted, which
keeps a misbehaving plugin from exfiltrating ``/etc/shadow``.

**Main-process side** — :func:`deliver_artifacts` downloads those files in
chunks (``artifacts/get``), stores them under ``data/remote_artifacts/<host>/``
and hands them to the active frontend: QQ sends a message, WebUI gets a URL
served by ``/api/remote-artifacts/...``, CLI prints the local path.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import base64
import json
import mimetypes
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .config import HostArtifactsConfig

from src.logger import get_logger

log = get_logger("remote.artifacts")

#: Keys whose string values are treated as file paths while scanning output.
PATH_KEYS = frozenset({
    "path", "file", "files", "saved_to", "save_to", "output", "output_path",
    "image", "images", "image_path", "filename", "filepath", "local_path",
    "artifact", "artifacts",
})

_ABS_PATH_RE = re.compile(
    r"(?<![\w:/])/(?:[\w.@%+\-]+/)*[\w.@%+\-]+\.[A-Za-z0-9]{1,8}\b"
)

CHUNK_BYTES = 1024 * 1024
_MAX_STORE_ENTRIES = 512


# --------------------------------------------------------------------- host side

class ArtifactCollector:
    """Collect the files produced by one remote call."""

    def __init__(self, cfg: HostArtifactsConfig, workspace: str,
                 max_files: Optional[int] = None):
        self._cfg = cfg
        self._workspace = os.path.realpath(workspace or os.getcwd())
        self._max_files = cfg.max_files if max_files is None else max_files
        self._roots = self._resolve_roots()
        self.entries: List[Dict[str, Any]] = []
        self._seen: set = set()

    def _resolve_roots(self) -> List[str]:
        roots: List[str] = []
        for raw in self._cfg.roots or ["."]:
            candidate = raw if os.path.isabs(raw) else os.path.join(self._workspace, raw)
            roots.append(os.path.realpath(candidate))
        return roots

    def _allowed(self, path: str) -> bool:
        real = os.path.realpath(path)
        for root in self._roots:
            if real == root or real.startswith(root.rstrip(os.sep) + os.sep):
                return True
        return False

    def add(self, path: Any, name: str = "", kind: str = "",
            explicit: bool = False) -> Optional[Dict[str, Any]]:
        """Register ``path`` if it is an acceptable artifact.

        ``explicit`` skips the root check: a plugin that deliberately handed us
        a file (``deliver_image``) may have written it to a temp directory
        outside the workspace. Size and regular-file checks still apply. The
        path is not sent back to the client, only its metadata.
        """
        if self._max_files <= 0 or len(self.entries) >= self._max_files:
            return None
        try:
            raw = str(path or "").strip()
            if not raw:
                return None
            resolved = raw if os.path.isabs(raw) else os.path.join(self._workspace, raw)
            resolved = os.path.realpath(resolved)
            if resolved in self._seen:
                return None
            if not os.path.isfile(resolved):
                return None
            if not explicit and not self._allowed(resolved):
                log.debug(_i18n_t("artifacts_c4555af43d", "跳过工作区外的候选产物: %s"), resolved)
                return None
            size = os.path.getsize(resolved)
            if size <= 0 or size > self._cfg.max_bytes:
                return None
        except OSError:
            return None
        display = str(name or "").strip() or os.path.basename(resolved)
        mime = mimetypes.guess_type(display)[0] or "application/octet-stream"
        entry = {
            "id": uuid.uuid4().hex,
            "name": display,
            "mime": mime,
            "size": size,
            "kind": kind or ("image" if mime.startswith("image/") else "file"),
            "path": resolved,
            "created": time.time(),
        }
        self.entries.append(entry)
        self._seen.add(resolved)
        _store_entry(entry)
        return entry

    def scan(self, payload: Any) -> None:
        """Scan a returned value (text or JSON) for file paths."""
        if not self._cfg.scan_output:
            return
        for candidate in _iter_candidates(payload):
            self.add(candidate)

    def public_entries(self) -> List[Dict[str, Any]]:
        return [{k: e[k] for k in ("id", "name", "mime", "size", "kind")}
                for e in self.entries]


_ARTIFACT_STORE: Dict[str, Dict[str, Any]] = {}
_STORE_LOCK = threading.Lock()

_CURRENT_COLLECTOR: ContextVar[Optional[ArtifactCollector]] = ContextVar(
    "remote_artifact_collector", default=None)


def _store_entry(entry: Dict[str, Any]) -> None:
    with _STORE_LOCK:
        if len(_ARTIFACT_STORE) >= _MAX_STORE_ENTRIES:
            # Drop the oldest entries; a client that hasn't fetched them within
            # this many calls is not going to.
            for key in list(_ARTIFACT_STORE)[: _MAX_STORE_ENTRIES // 4]:
                _ARTIFACT_STORE.pop(key, None)
        _ARTIFACT_STORE[entry["id"]] = dict(entry)


def _prune_store(ttl: int) -> None:
    if ttl <= 0:
        return
    cutoff = time.time() - ttl
    with _STORE_LOCK:
        for key, entry in list(_ARTIFACT_STORE.items()):
            if float(entry.get("created", 0)) < cutoff:
                _ARTIFACT_STORE.pop(key, None)


def read_artifact(artifact_id: str, offset: int, max_bytes: int,
                  ttl: int = 300) -> Dict[str, Any]:
    """Read one chunk of a stored artifact (used by ``artifacts/get``)."""
    _prune_store(ttl)
    with _STORE_LOCK:
        entry = _ARTIFACT_STORE.get(str(artifact_id))
    if entry is None:
        raise KeyError(_i18n_t("artifacts_18c87270aa", "artifact 不存在或已过期: {0}", (artifact_id)))
    path = entry["path"]
    size = int(entry["size"])
    offset = max(0, int(offset))
    limit = max(1, min(int(max_bytes or CHUNK_BYTES), CHUNK_BYTES))
    with open(path, "rb") as handle:
        handle.seek(offset)
        data = handle.read(limit)
    end = offset + len(data) >= size
    return {
        "data_b64": base64.b64encode(data).decode("ascii"),
        "offset": offset,
        "size": size,
        "eof": end,
        "name": entry["name"],
        "mime": entry["mime"],
    }


@contextmanager
def collector_context(cfg: HostArtifactsConfig, workspace: str):
    """Activate a collector for one remote call."""
    collector = ArtifactCollector(cfg, workspace)
    token = _CURRENT_COLLECTOR.set(collector)
    try:
        yield collector
    finally:
        _CURRENT_COLLECTOR.reset(token)


def current_collector() -> Optional[ArtifactCollector]:
    return _CURRENT_COLLECTOR.get()


def register_delivered_file(path: Any, name: str = "", kind: str = "") -> Optional[dict]:
    """Explicit registration used by ``media_delivery.deliver_image``.

    Returns ``None`` when no collector is active, which keeps local (non-host)
    behaviour untouched.
    """
    collector = _CURRENT_COLLECTOR.get()
    if collector is None:
        return None
    entry = collector.add(path, name=name, kind=kind, explicit=True)
    if entry is None:
        return None
    return {"kind": "remote", "text": artifact_marker(entry["id"])}


def artifact_marker(artifact_id: str) -> str:
    return f"[[artifact:{artifact_id}]]"


# ---------------------------------------------------------------- main side

def _iter_candidates(payload: Any, key: str = "") -> Iterable[str]:
    """Yield path-looking strings from a value returned by a remote call."""
    if payload is None:
        return
    if isinstance(payload, str):
        text = payload.strip()
        if len(text) > 2 and text[0] in "{[":
            try:
                parsed = json.loads(text)
            except Exception:
                parsed = None
            if parsed is not None:
                yield from _iter_candidates(parsed, key)
                return
        if key in PATH_KEYS and (os.path.sep in text or text.startswith("~")):
            yield text
        for match in _ABS_PATH_RE.finditer(payload):
            yield match.group(0)
        return
    if isinstance(payload, dict):
        for sub_key, value in payload.items():
            yield from _iter_candidates(value, str(sub_key).lower())
        return
    if isinstance(payload, (list, tuple, set)):
        for item in payload:
            yield from _iter_candidates(item, key)


def _safe_name(name: str, fallback: str = "artifact") -> str:
    base = os.path.basename(str(name or "").strip()) or fallback
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    return cleaned or fallback


def remote_artifact_root(host_id: str) -> Path:
    root = Path("data") / "remote_artifacts" / _safe_name(host_id, "host")
    root.mkdir(parents=True, exist_ok=True)
    return root


def cleanup_local_artifacts(days: int) -> int:
    """Delete downloaded artifacts older than ``days`` (0 disables)."""
    if days <= 0:
        return 0
    base = Path("data") / "remote_artifacts"
    if not base.is_dir():
        return 0
    cutoff = time.time() - days * 86400
    removed = 0
    for path in base.rglob("*"):
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def download_artifact(host: Any, artifact: Dict[str, Any], dest_dir: Path,
                      max_bytes: int) -> Optional[Dict[str, Any]]:
    """Fetch one artifact from ``host`` into ``dest_dir``; returns metadata."""
    artifact_id = str(artifact.get("id") or "")
    if not artifact_id:
        return None
    name = _safe_name(artifact.get("name") or "", fallback=artifact_id)
    target = dest_dir / f"{artifact_id[:12]}_{name}"
    temp = target.with_name(target.name + ".part")
    size_hint = int(artifact.get("size") or 0)
    if max_bytes and size_hint > max_bytes:
        log.warning(_i18n_t("artifacts_730f982551", "跳过超过大小上限的远程产物: %s (%d bytes)"), name, size_hint)
        return None
    written = 0
    try:
        with open(temp, "wb") as handle:
            offset = 0
            while True:
                chunk = host.request("artifacts/get", {
                    "id": artifact_id,
                    "offset": offset,
                    "max_bytes": CHUNK_BYTES,
                }, timeout=max(30.0, host.config.call_timeout))
                if not isinstance(chunk, dict):
                    raise ValueError(_i18n_t("artifacts_6c933044a3", "artifacts/get 返回格式错误"))
                data = base64.b64decode(chunk.get("data_b64") or "")
                if data:
                    written += len(data)
                    if max_bytes and written > max_bytes:
                        raise ValueError(_i18n_t("artifacts_401d6eeac7", "产物超过大小上限 {0}", (max_bytes)))
                    handle.write(data)
                    offset += len(data)
                if chunk.get("eof"):
                    break
                if not data:
                    raise ValueError(_i18n_t("artifacts_46d0901828", "artifacts/get 未推进"))
        os.replace(temp, target)
    except Exception:
        try:
            temp.unlink()
        except OSError:
            pass
        raise
    mime = str(artifact.get("mime") or mimetypes.guess_type(name)[0]
               or "application/octet-stream")
    return {
        "id": artifact_id,
        "name": name,
        "path": str(target),
        "size": written or size_hint,
        "mime": mime,
        "kind": str(artifact.get("kind") or ("image" if mime.startswith("image/")
                                             else "file")),
    }


def _find_plugin(plugin_manager: Any, name: str) -> Optional[Any]:
    if plugin_manager is None:
        return None
    for plugin in getattr(plugin_manager, "plugins", []) or []:
        if getattr(plugin, "name", "") == name:
            return plugin
    return None


def deliver_artifacts(host: Any, artifacts: List[Dict[str, Any]],
                      plugin_manager: Any, platform: str,
                      max_files: int = 8,
                      max_bytes: int = 50 * 1024 * 1024) -> Dict[str, Any]:
    """Download artifacts and push them to the active frontend.

    Returns ``{"files": [...], "paths": {remote: local}, "sent": bool}``. Any
    failure is logged and skipped: one bad artifact must not lose the textual
    result of the tool call.
    """
    files: List[Dict[str, Any]] = []
    paths: Dict[str, str] = {}
    sent = False
    if not artifacts:
        return {"files": files, "paths": paths, "sent": sent}
    dest_dir = remote_artifact_root(getattr(host.config, "id", "host"))
    adapter = None
    if platform == "qq":
        plugin = _find_plugin(plugin_manager, "qq_adapter")
        adapter = getattr(plugin, "_adapter", None) if plugin is not None else None

    for artifact in list(artifacts)[:max_files]:
        try:
            info = download_artifact(host, artifact, dest_dir, max_bytes)
        except Exception as exc:
            log.warning(_i18n_t("artifacts_3fed87eb0e", "下载远程产物失败 (%s): %s"), artifact.get("name"), exc)
            continue
        if info is None:
            continue
        files.append(info)
        remote_path = str(artifact.get("path") or "")
        if remote_path:
            paths[remote_path] = info["path"]

        if adapter is not None:
            chat = None
            try:
                chat = adapter.current_chat()
            except Exception:
                chat = None
            if chat is not None:
                try:
                    if info["kind"] == "image":
                        ok = adapter.send_image(chat, info["path"], info["name"])
                    else:
                        ok = adapter.send_file(chat, info["path"], info["name"])
                    if ok:
                        sent = True
                        info["sent"] = True
                except Exception as exc:
                    log.warning(_i18n_t("artifacts_bb06bf1bc2", "发送远程产物失败 (%s): %s"), info["name"], exc)

    for info in files:
        if platform == "web":
            info["url"] = f"/api/remote-artifacts/{_safe_name(host.config.id, 'host')}/" \
                          f"{Path(info['path']).name}"
    return {"files": files, "paths": paths, "sent": sent}


def rewrite_paths(text: str, paths: Dict[str, str]) -> str:
    """Replace host-side paths in ``text`` with the downloaded local paths."""
    if not text or not paths:
        return text
    for remote, local in sorted(paths.items(), key=lambda kv: len(kv[0]), reverse=True):
        if remote:
            text = text.replace(remote, local)
    return text
