"""技能安装的外部来源处理：下载、安全解压、Git 克隆、技能目录探测。

这个模块只负责「把来源变成一个本地目录」，安装语义（冲突、备份、发布、
溯源记录）留在 :mod:`plugins.skills.manager`，方便单独测试。

所有函数失败时抛 :class:`InstallError`，消息会原样返回给模型。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("skills")

import os
import shutil
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

_CHUNK = 64 * 1024
_GIT_PROTOCOLS = "http:https:ssh:git:file"
_ARCHIVE_SUFFIXES = (".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2",
                     ".tar.xz", ".txz")
_KIND_ALIASES = {
    "": "auto", "auto": "auto", "archive": "auto", "file": "auto",
    "local": "dir", "directory": "dir", "folder": "dir",
    "markdown": "md", "skill": "md", "raw": "md",
}


class InstallError(Exception):
    """安装过程中的可预期错误（消息直接返回给调用方）。"""


# --------------------------------------------------------------------- url

def _parse_url(url: str):
    try:
        parsed = urlparse(str(url or "").strip())
        _ = parsed.hostname
    except Exception as exc:  # 非法 IPv6 之类
        raise InstallError(_i18n_t("skills_8dbcfb17df", "无效的 URL: {0}", (exc)))
    return parsed


def _host_allowed(host: str, allowed_hosts: Optional[List[str]]) -> bool:
    if not allowed_hosts:
        return True
    host = (host or "").lower().strip()
    for item in allowed_hosts:
        pattern = str(item or "").strip().lower().lstrip(".")
        if not pattern:
            continue
        if host == pattern or host.endswith("." + pattern):
            return True
    return False


def _check_host(host: str, allowed_hosts: Optional[List[str]]) -> None:
    if not host:
        raise InstallError(_i18n_t("skills_1ee9685c63", "URL 缺少主机名"))
    if not _host_allowed(host, allowed_hosts):
        raise InstallError(_i18n_t("skills_d910be0045", "主机不在白名单内: {0}", (host)))


def _write_limited(reader: Any, dest: Path, *, max_bytes: int,
                   state: Dict[str, int]) -> None:
    """按块写盘，累计超过 max_bytes 立即失败（防压缩炸弹）。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as fh:
        while True:
            chunk = reader.read(_CHUNK)
            if not chunk:
                break
            state["bytes"] = state.get("bytes", 0) + len(chunk)
            if max_bytes and state["bytes"] > max_bytes:
                raise InstallError(_i18n_t("skills_e922ec40df", "内容解压后超过上限 {0} 字节", (max_bytes)))
            fh.write(chunk)


def fetch_url(url: str, dest: Path, *, max_bytes: int = 5_000_000,
              allowed_hosts: Optional[List[str]] = None,
              timeout: float = 30.0) -> Dict[str, Any]:
    """下载 URL 到 dest（流式、限大小、重定向后再校验主机）。"""
    parsed = _parse_url(url)
    if parsed.scheme not in ("http", "https"):
        raise InstallError(_i18n_t("skills_0af7af752d", "只支持 http/https 链接"))
    _check_host(parsed.hostname, allowed_hosts)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)

    try:
        import requests
    except Exception:  # pragma: no cover - 项目依赖里通常有
        requests = None

    if requests is None:
        return _fetch_urllib(url, dest, max_bytes=max_bytes,
                             allowed_hosts=allowed_hosts, timeout=timeout)

    try:
        resp = requests.get(url, stream=True, timeout=timeout,
                            allow_redirects=True)
    except Exception as exc:
        raise InstallError(_i18n_t("skills_fe37190120", "下载失败: {0}", (exc)))
    with resp:
        if resp.status_code != 200:
            raise InstallError(_i18n_t("skills_1912cd15bb", "下载失败: HTTP {0}", (resp.status_code)))
        final_url = getattr(resp, "url", "") or url
        _check_host(_parse_url(final_url).hostname, allowed_hosts)
        total = 0
        try:
            with open(dest, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=_CHUNK):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if max_bytes and total > max_bytes:
                        raise InstallError(_i18n_t("skills_395496632e", "下载内容超过上限 {0} 字节", (max_bytes)))
                    fh.write(chunk)
        except InstallError:
            _unlink_quietly(dest)
            raise
        except Exception as exc:
            _unlink_quietly(dest)
            raise InstallError(_i18n_t("skills_136eb3e4ac", "下载中断: {0}", (exc)))
        return {
            "bytes": total,
            "url": final_url,
            "content_type": (resp.headers.get("Content-Type") or ""),
        }


def _fetch_urllib(url: str, dest: Path, *, max_bytes: int,
                  allowed_hosts: Optional[List[str]],
                  timeout: float) -> Dict[str, Any]:
    import urllib.request

    request = urllib.request.Request(url, headers={"User-Agent": "ChiyukiSkills/1.0"})
    total = 0
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            _check_host(_parse_url(resp.geturl()).hostname, allowed_hosts)
            content_type = resp.headers.get("Content-Type", "") or ""
            with open(dest, "wb") as fh:
                while True:
                    chunk = resp.read(_CHUNK)
                    if not chunk:
                        break
                    total += len(chunk)
                    if max_bytes and total > max_bytes:
                        raise InstallError(_i18n_t("skills_395496632e", "下载内容超过上限 {0} 字节", (max_bytes)))
                    fh.write(chunk)
            return {"bytes": total, "url": resp.geturl(), "content_type": content_type}
    except InstallError:
        _unlink_quietly(dest)
        raise
    except Exception as exc:
        _unlink_quietly(dest)
        raise InstallError(_i18n_t("skills_fe37190120", "下载失败: {0}", (exc)))


def _unlink_quietly(path: Path) -> None:
    try:
        Path(path).unlink()
    except OSError:
        pass


# ------------------------------------------------------------------ archive

def _safe_member_path(root: Path, name: str) -> Path:
    raw = str(name or "").replace("\\", "/")
    if not raw or raw.startswith("/") or raw.startswith("~"):
        raise InstallError(_i18n_t("skills_3ec2d730d4", "压缩包包含非法路径: {0}", (name)))
    if len(raw) > 1 and raw[1] == ":":  # C:\...
        raise InstallError(_i18n_t("skills_3ec2d730d4", "压缩包包含非法路径: {0}", (name)))
    root_abs = root.resolve()
    target = (root_abs / raw).resolve()
    if target != root_abs and root_abs not in target.parents:
        raise InstallError(_i18n_t("skills_bb0e6aa95b", "压缩包路径越界: {0}", (name)))
    return target


def safe_extract_zip(archive: Path, dest: Path, *, max_files: int = 200,
                     max_bytes: int = 5_000_000) -> int:
    archive, dest = Path(archive), Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    state: Dict[str, int] = {"bytes": 0, "files": 0}
    try:
        zf = zipfile.ZipFile(archive)
    except Exception as exc:
        raise InstallError(_i18n_t("skills_7b057f43ce", "无法读取 zip: {0}", (exc)))
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise InstallError(_i18n_t("skills_99a9f710f6", "压缩包包含符号链接，已拒绝: {0}", (info.filename)))
            if mode and mode != stat.S_IFREG:
                raise InstallError(_i18n_t("skills_164f51194e", "压缩包包含特殊文件，已拒绝: {0}", (info.filename)))
            state["files"] += 1
            if max_files and state["files"] > max_files:
                raise InstallError(_i18n_t("skills_6d6b74a336", "压缩包文件数超过上限 {0}", (max_files)))
            target = _safe_member_path(dest, info.filename)
            with zf.open(info) as src:
                _write_limited(src, target, max_bytes=max_bytes, state=state)
    return state["files"]


def safe_extract_tar(archive: Path, dest: Path, *, max_files: int = 200,
                     max_bytes: int = 5_000_000) -> int:
    archive, dest = Path(archive), Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    state: Dict[str, int] = {"bytes": 0, "files": 0}
    try:
        tf = tarfile.open(archive, "r:*")
    except Exception as exc:
        raise InstallError(_i18n_t("skills_5e4dde378f", "无法读取 tar: {0}", (exc)))
    with tf:
        for member in tf.getmembers():
            if member.isdir():
                continue
            if member.issym() or member.islnk():
                raise InstallError(_i18n_t("skills_924c1b8502", "压缩包包含链接，已拒绝: {0}", (member.name)))
            if not member.isfile():
                raise InstallError(_i18n_t("skills_164f51194e", "压缩包包含特殊文件，已拒绝: {0}", (member.name)))
            state["files"] += 1
            if max_files and state["files"] > max_files:
                raise InstallError(_i18n_t("skills_6d6b74a336", "压缩包文件数超过上限 {0}", (max_files)))
            if max_bytes and member.size > max_bytes:
                raise InstallError(_i18n_t("skills_f4e8ed180c", "压缩包单文件超过上限 {0} 字节", (max_bytes)))
            target = _safe_member_path(dest, member.name)
            src = tf.extractfile(member)
            if src is None:
                continue
            with src:
                _write_limited(src, target, max_bytes=max_bytes, state=state)
    return state["files"]


def is_zip(path: Path) -> bool:
    try:
        return zipfile.is_zipfile(str(path))
    except OSError:
        return False


def is_tar(path: Path) -> bool:
    try:
        return tarfile.is_tarfile(str(path))
    except Exception:
        return False


# ---------------------------------------------------------------------- git

def git_clone(url: str, dest: Path, *, timeout: float = 60.0) -> None:
    url = str(url or "").strip()
    if not url:
        raise InstallError(_i18n_t("skills_99dd2adfb9", "git 来源为空"))
    if url.startswith("-"):
        raise InstallError(_i18n_t("skills_98f8b40bf0", "非法 git 地址"))
    git = shutil.which("git")
    if not git:
        raise InstallError(_i18n_t("skills_0a96b6c4f7", "未找到 git 命令，无法从仓库安装"))
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ALLOW_PROTOCOL"] = _GIT_PROTOCOLS
    scheme = urlparse(url).scheme.lower()
    # 本地路径 / file:// 克隆需要显式放开 file 协议（新版 git 默认拒绝）。
    local_source = scheme in ("", "file") and not url.startswith("git@")
    cmd = [git]
    if local_source:
        cmd += ["-c", "protocol.file.allow=always"]
    cmd += ["clone", "--depth", "1", "--single-branch", "--", url, str(dest)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise InstallError(f"git clone 超时（{timeout:g}s）")
    except Exception as exc:
        raise InstallError(_i18n_t("skills_b2e9cf7615", "git clone 失败: {0}", (exc)))
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        message = detail[-1] if detail else f"exit {proc.returncode}"
        raise InstallError(_i18n_t("skills_b2e9cf7615", "git clone 失败: {0}", (message)))


# ------------------------------------------------------------------ detect

def detect_kind(source: str, kind: str = "auto") -> str:
    """把来源推断成 git / url / zip / tar / dir / md 之一。"""
    raw_kind = str(kind or "auto").strip().lower()
    kind = _KIND_ALIASES.get(raw_kind, raw_kind)
    allowed = ("auto", "git", "url", "zip", "tar", "dir", "md")
    if kind not in allowed:
        raise InstallError(_i18n_t("skills_cca79f85f8", "未知的来源类型: {0}", (kind)))
    if kind != "auto":
        return kind

    source = str(source or "").strip()
    if not source:
        raise InstallError(_i18n_t("skills_bbc4f64480", "source 不能为空"))
    lowered = source.lower()
    if lowered.startswith(("git+", "git@", "ssh://", "git://")):
        return "git"
    if lowered.startswith(("http://", "https://")):
        path = urlparse(source).path.lower().rstrip("/")
        if path.endswith(".zip"):
            return "zip"
        if path.endswith(_ARCHIVE_SUFFIXES):
            return "tar"
        if path.endswith(".md"):
            return "md"
        if path.endswith(".git"):
            return "git"
        return "url"

    path = Path(source).expanduser()
    if path.is_dir():
        return "dir"
    if path.is_file():
        if is_zip(path):
            return "zip"
        if is_tar(path):
            return "tar"
        if path.suffix.lower() in (".md", ".markdown"):
            return "md"
        raise InstallError(_i18n_t("skills_28f0bcd792", "无法识别的本地文件（支持 .md / .zip / .tar.gz）"))
    raise InstallError(_i18n_t("skills_43c0c6dfcd", "来源不存在: {0}", (source)))


def guess_id(source: str, final_url: str = "") -> str:
    """从 URL 路径 / 本地文件名里猜一个技能 id。"""
    candidate = ""
    for raw in (final_url, source):
        if not raw:
            continue
        if raw.lower().startswith(("http://", "https://")):
            parts = [p for p in urlparse(raw).path.split("/") if p]
            if parts:
                last = parts[-1]
                if last.lower() in ("skill.md", "readme.md") and len(parts) > 1:
                    candidate = parts[-2]
                else:
                    candidate = last
                for suffix in (".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".zip",
                               ".tar", ".md", ".markdown"):
                    if candidate.lower().endswith(suffix):
                        candidate = candidate[: -len(suffix)]
                        break
        else:
            candidate = Path(raw).name
            for suffix in (".tar.gz", ".tgz", ".zip", ".tar"):
                if candidate.lower().endswith(suffix):
                    candidate = candidate[: -len(suffix)]
                    break
        candidate = candidate.strip().strip(".")
        if candidate and candidate.lower() not in ("skill", "master", "main", "download"):
            return candidate
    return ""


# ------------------------------------------------------------------- layout

def find_skill_dirs(root: Path) -> List[Path]:
    """在解压/克隆出来的目录里找技能目录（含 SKILL.md）。

    支持三种布局：根目录单技能、``<id>/SKILL.md`` 多技能包、
    以及外层再套一层 wrapper 目录的仓库。
    """
    root = Path(root)
    if (root / "SKILL.md").is_file():
        return [root]
    if not root.is_dir():
        return []
    try:
        children = sorted(
            (p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")),
            key=lambda p: p.name,
        )
    except OSError:
        return []
    direct = [p for p in children if (p / "SKILL.md").is_file()]
    if direct:
        return direct
    nested: List[Path] = []
    for child in children:
        try:
            nested.extend(
                p for p in sorted(child.iterdir(), key=lambda p: p.name)
                if p.is_dir() and (p / "SKILL.md").is_file()
            )
        except OSError:
            continue
    return nested


def rewrite_skill_name(text: str, skill_id: str) -> str:
    """把 frontmatter 的 name 改成目录名（valid 校验要求两者一致）。"""
    raw = text or ""
    bom = ""
    if raw.startswith("\ufeff"):
        bom, raw = "\ufeff", raw[1:]
    if not raw.startswith("---"):
        return text
    lines = raw.splitlines()
    end = -1
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end < 0:
        return text
    header = lines[1:end]
    for index, line in enumerate(header):
        if line.split(":", 1)[0].strip() == "name":
            header[index] = f"name: {skill_id}"
            break
    else:
        header.insert(0, f"name: {skill_id}")
    body = "\n".join(["---", *header, *lines[end:]])
    if raw.endswith("\n"):
        body += "\n"
    return bom + body
