"""Update checking and one-click self-update for Chiyuki Agent.

The "About" page in the WebUI asks this module three questions:

* what version / commit is running now (:func:`current_info`);
* is there anything newer on GitHub (:func:`check_update`);
* please update in the background (:func:`start_update`, :func:`update_status`).

GitHub *releases* are the first choice for both the version and the changelog.
This repository may not publish releases yet, so the module falls back to tags
and finally to the default branch's commit list -- in every case the answer is
a Markdown changelog that the frontend renders verbatim.

Only the update *process* lives here; restarting the process stays in
``src.lifecycle`` and is triggered by the WebUI after the update finishes.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPO = os.environ.get("CHIYUKI_UPDATE_REPO", "GraduateDust800/Chiyuki_Agent")
BRANCH = os.environ.get("CHIYUKI_UPDATE_BRANCH", "main")
API = "https://api.github.com"
USER_AGENT = "Chiyuki-Agent-Updater"
CHECK_TTL = 300          # seconds a successful check stays fresh
HTTP_TIMEOUT = 12
UPDATE_LOG_LIMIT = 120

_CHECK_LOCK = threading.Lock()
_CHECK_CACHE: Dict[str, Any] = {"at": 0.0, "payload": None}

_STATE_LOCK = threading.Lock()
_STATE: Dict[str, Any] = {
    "status": "idle",        # idle | running | success | error
    "step": "",
    "progress": 0,
    "log": [],
    "error": "",
    "started_at": 0.0,
    "finished_at": 0.0,
    "restart_required": False,
    "from_version": "",
    "to_version": "",
}


# --------------------------------------------------------------------- helpers

def _run_git(*args: str, timeout: float = 5.0) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(PROJECT_ROOT), *args],
            capture_output=True, text=True, timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except Exception:
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def _read_version() -> str:
    try:
        import tomllib
        data = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        return str((data.get("project") or {}).get("version") or "0.0.0")
    except Exception:
        return "0.0.0"


def current_info() -> Dict[str, Any]:
    """Version + git identity of the running checkout."""
    commit = _run_git("rev-parse", "HEAD")
    return {
        "version": _read_version(),
        "commit": commit,
        "short_commit": commit[:7] if commit else "",
        "branch": _run_git("rev-parse", "--abbrev-ref", "HEAD"),
        "date": _run_git("log", "-1", "--format=%cI"),
        "subject": _run_git("log", "-1", "--format=%s"),
        "dirty": bool(_run_git("status", "--porcelain")),
        "is_git": (PROJECT_ROOT / ".git").exists(),
        "repo": REPO,
    }


def _session():
    import requests
    session = requests.Session()
    session.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    })
    token = (os.environ.get("CHIYUKI_GITHUB_TOKEN")
             or os.environ.get("GITHUB_TOKEN") or "").strip()
    if token:
        session.headers["Authorization"] = f"Bearer {token}"
    return session


def _get(session, url: str, *, allow_404: bool = False) -> Optional[Any]:
    import requests
    try:
        resp = session.get(url, timeout=HTTP_TIMEOUT)
    except Exception as exc:
        raise RuntimeError(str(exc)) from exc
    if resp.status_code == 404 and allow_404:
        return None
    if resp.status_code == 403:
        raise RuntimeError(
            f"GitHub API rate limit ({resp.headers.get('X-RateLimit-Remaining')} left)")
    if resp.status_code >= 400:
        raise RuntimeError(f"GitHub API {resp.status_code}: {resp.text[:160]}")
    try:
        return resp.json()
    except Exception as exc:
        raise RuntimeError(f"invalid GitHub response: {exc}") from exc


def _format_date(value: Any) -> str:
    text = str(value or "")
    return text[:10] if len(text) >= 10 else text


def _commit_markdown(commits: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for item in commits:
        commit = item.get("commit") or {}
        message = str(commit.get("message") or "").splitlines()[0].strip()
        if not message:
            continue
        sha = str(item.get("sha") or "")[:7]
        author = str((commit.get("author") or {}).get("name") or "")
        date = _format_date((commit.get("author") or {}).get("date"))
        suffix = " · ".join(part for part in (author, date, f"`{sha}`" if sha else "") if part)
        lines.append(f"- **{message}**" + (f"  \n  <sub>{suffix}</sub>" if suffix else ""))
    return "\n".join(lines)


def _release_changelog(release: Dict[str, Any]) -> str:
    parts: List[str] = []
    name = str(release.get("name") or "").strip()
    body = str(release.get("body") or "").strip()
    if name:
        parts.append(f"### {name}")
    if body:
        parts.append(body)
    url = str(release.get("html_url") or "").strip()
    if url:
        parts.append(f"[{_i18n_t('updater_6d86a6e748', '发布说明')}]({url})")
    return "\n\n".join(parts).strip()


def _remote_head(session, release: Optional[Dict[str, Any]],
                 tags: List[Dict[str, Any]], commits: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Resolve the newest remote commit and a human label for it."""
    if release is not None:
        tag = str(release.get("tag_name") or "").strip()
        label = tag or str(release.get("name") or "")
        if tag:
            from urllib.parse import quote as _quote
            data = _get(session, f"{API}/repos/{REPO}/commits/{_quote(tag, safe='')}",
                        allow_404=True)
            if isinstance(data, dict):
                return {"sha": str(data.get("sha") or ""), "label": label,
                        "kind": "release", "release": release}
        return {"sha": "", "label": label, "kind": "release", "release": release}
    if tags:
        tag = tags[0]
        return {"sha": str(tag.get("commit", {}).get("sha") or ""),
                "label": str(tag.get("name") or ""), "kind": "tag"}
    if commits:
        head = commits[0]
        return {"sha": str(head.get("sha") or ""), "kind": "commit"}
    return {"sha": "", "kind": "none"}


def _prepare_changelog(session, remote: Dict[str, Any], local_sha: str,
                       commits: List[Dict[str, Any]]) -> str:
    if remote.get("kind") == "release":
        text = _release_changelog(remote.get("release") or {})
        if text:
            return text

    # Prefer the compare API: it returns exactly the commits the local checkout
    # is missing, even when the two branches diverged.
    if local_sha and remote.get("sha") and local_sha != remote["sha"]:
        data = _get(session,
                    f"{API}/repos/{REPO}/compare/{local_sha}...{remote['sha']}",
                    allow_404=True)
        if isinstance(data, dict):
            body = _commit_markdown(data.get("commits") or [])
            if body:
                return body
            return str(data.get("status") or "")

    body = _commit_markdown(commits)
    return body or _i18n_t("updater_185368440e", "更新日志")


def check_update(force: bool = False) -> Dict[str, Any]:
    """Compare the running checkout with GitHub. Never raises."""
    with _CHECK_LOCK:
        cached = _CHECK_CACHE.get("payload")
        if not force and cached and time.time() - float(_CHECK_CACHE.get("at") or 0) < CHECK_TTL:
            return {**cached, "cached": True}

    local = current_info()
    payload: Dict[str, Any] = {
        "success": True,
        "current": local,
        "latest": {},
        "update_available": False,
        "changelog": "",
        "source": "",
        "checked_at": int(time.time()),
        "cached": False,
    }
    session = _session()
    try:
        release = _get(session, f"{API}/repos/{REPO}/releases/latest", allow_404=True)
        tags: List[Dict[str, Any]] = []
        commits: List[Dict[str, Any]] = []
        if not isinstance(release, dict):
            raw_tags = _get(session, f"{API}/repos/{REPO}/tags?per_page=10") or []
            tags = raw_tags if isinstance(raw_tags, list) else []
        if isinstance(release, dict) or not tags:
            raw_commits = _get(
                session, f"{API}/repos/{REPO}/commits?sha={BRANCH}&per_page=60") or []
            commits = raw_commits if isinstance(raw_commits, list) else []

        remote = _remote_head(session, release if isinstance(release, dict) else None,
                              tags, commits)
        remote_sha = str(remote.get("sha") or "")
        if not remote_sha and not commits:
            raw_commits = _get(
                session, f"{API}/repos/{REPO}/commits?sha={BRANCH}&per_page=60") or []
            commits = raw_commits if isinstance(raw_commits, list) else []
        if not remote_sha and commits:
            remote_sha = str(commits[0].get("sha") or "")
            remote["sha"] = remote_sha

        payload["latest"] = {
            "version": remote.get("label") or (remote_sha[:7] if remote_sha else ""),
            "tag": remote.get("label") or "",
            "commit": remote_sha,
            "short_commit": remote_sha[:7] if remote_sha else "",
            "kind": remote.get("kind") or "",
            "url": (remote.get("release") or {}).get("html_url") or "",
            "published_at": (remote.get("release") or {}).get("published_at") or "",
        }
        payload["source"] = remote.get("kind") or "none"

        local_sha = str(local.get("commit") or "")
        if not local_sha or not remote_sha:
            payload["update_available"] = bool(remote_sha and local_sha != remote_sha)
        elif local_sha != remote_sha:
            compare = _get(
                session, f"{API}/repos/{REPO}/compare/{local_sha}...{remote_sha}",
                allow_404=True)
            if isinstance(compare, dict):
                status = str(compare.get("status") or "")
                behind = int(compare.get("behind_by") or 0)
                ahead = int(compare.get("ahead_by") or 0)
                payload["update_available"] = status in ("behind", "diverged") and behind > 0
                payload["latest"]["behind_by"] = behind
                payload["latest"]["ahead_by"] = ahead
            else:
                payload["update_available"] = True
        if payload["update_available"]:
            payload["changelog"] = _prepare_changelog(session, remote, local_sha, commits)
    except Exception as exc:
        payload = {
            "success": False,
            "current": local,
            "latest": {},
            "update_available": False,
            "changelog": "",
            "error": str(exc),
            "checked_at": int(time.time()),
            "cached": False,
        }

    if payload.get("success"):
        with _CHECK_LOCK:
            _CHECK_CACHE["at"] = time.time()
            _CHECK_CACHE["payload"] = payload
    return payload


# ---------------------------------------------------------------- update state

def update_status() -> Dict[str, Any]:
    with _STATE_LOCK:
        return json.loads(json.dumps(_STATE))


def _set_state(**changes: Any) -> None:
    with _STATE_LOCK:
        _STATE.update(changes)


def _append_log(line: str) -> None:
    text = line.rstrip()
    if not text:
        return
    with _STATE_LOCK:
        log = list(_STATE.get("log") or [])
        log.append(text)
        _STATE["log"] = log[-UPDATE_LOG_LIMIT:]


def _update_script() -> Path:
    return PROJECT_ROOT / "scripts" / "self_update.sh"


def _run_update() -> None:
    started = time.time()
    _set_state(status="running", step=_i18n_t("updater_preparing", "准备更新…"),
               progress=5, log=[], error="", started_at=started,
               finished_at=0.0, restart_required=False)

    if not (PROJECT_ROOT / ".git").exists():
        _set_state(status="error", progress=100, finished_at=time.time(),
                   error=_i18n_t("updater_112a0ac1df", "当前目录不是 git 仓库，无法自动更新"))
        return

    script = _update_script()
    if not script.is_file():
        _set_state(status="error", progress=100, finished_at=time.time(),
                   error=_i18n_t("updater_missing_script", "更新脚本缺失：scripts/self_update.sh"))
        return

    env = {**os.environ, "CHIYUKI_UPDATE_FROM": str(_STATE.get("from_version") or "")}
    try:
        proc = subprocess.Popen(
            ["bash", str(script)],
            cwd=str(PROJECT_ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1,
        )
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip("\n")
            _append_log(line)
            if line.startswith("==>"):
                _set_state(step=line.lstrip("=> ").strip())
                with _STATE_LOCK:
                    _STATE["progress"] = min(90, int(_STATE.get("progress") or 0) + 18)
        code = proc.wait()
    except Exception as exc:
        _set_state(status="error", progress=100, finished_at=time.time(), error=str(exc))
        return

    if code != 0:
        _set_state(status="error", progress=100, finished_at=time.time(),
                   error=_i18n_t("updater_failed", "更新失败") + f" (exit {code})")
        return

    _set_state(status="success", progress=100, step=_i18n_t("updater_2ff96de92e", "更新完成，请重启程序"),
               finished_at=time.time(), restart_required=True)


def start_update(from_version: str = "") -> Dict[str, Any]:
    with _STATE_LOCK:
        if _STATE.get("status") == "running":
            return {"ok": False, "error": _i18n_t("updater_bee9bec31f", "更新正在进行中")}
        _STATE.update({
            "status": "running", "step": "", "progress": 2, "log": [],
            "error": "", "started_at": time.time(), "finished_at": 0.0,
            "restart_required": False, "from_version": str(from_version or ""),
            "to_version": "",
        })
    thread = threading.Thread(target=_run_update, name="chiyuki-updater", daemon=True)
    thread.start()
    return {"ok": True, **update_status()}
