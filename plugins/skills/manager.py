"""技能库管理：SKILL.md 解析、目录扫描、草稿-发布工作流。

技能是一份 Markdown 操作手册，头部是 YAML frontmatter：

    ---
    name: skill-creator
    description: 教 AI 如何创建一个好 skill
    allowed-tools: [shell, file_ops]   # 仅元数据，不授权限
    ---
    # 正文（步骤 / 工具 / 示例）

目录结构：

    data/plugin_data/skills/
      skills/<id>/SKILL.md         已发布的用户技能
      state/skill-drafts/<id>/     草稿
      state/skills_state.json      启用/禁用状态
      state/installs.json          安装溯源（来源 / 类型 / 时间）
      state/skill-archive/         覆盖或卸载前的备份

安装（``install``）支持远程 SKILL.md、zip/tar 包、Git 仓库和本地目录，
具体下载/解压逻辑在 :mod:`plugins.skills.installer`。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("skills")

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import installer

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def _parse_frontmatter(text: str) -> tuple[Dict[str, Any], str]:
    """返回 (frontmatter, body)。无 frontmatter 时返回 ({}, 原文)。"""
    raw = (text or "").lstrip("\ufeff")
    if not raw.startswith("---"):
        return {}, raw
    lines = raw.splitlines()
    if len(lines) < 2:
        return {}, raw
    end = -1
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end < 0:
        return {}, raw
    header = "\n".join(lines[1:end])
    body = "\n".join(lines[end + 1:]).lstrip("\n")
    data: Dict[str, Any] = {}
    try:
        import yaml
        loaded = yaml.safe_load(header) or {}
        if isinstance(loaded, dict):
            data = loaded
    except Exception:
        # 退化解析：key: value
        for line in header.splitlines():
            if ":" in line:
                key, _, value = line.partition(":")
                data[key.strip()] = value.strip()
    return data, body


def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [part.strip() for part in re.split(r"[,\s]+", str(value)) if part.strip()]


class SkillManager:
    def __init__(self, paths: Dict[str, Path], config: Dict[str, Any]):
        self.paths = paths
        self.config = config or {}
        self.debug = bool(config.get("debug"))
        self.skills_dir = Path(paths["skills"])
        self.drafts_dir = Path(paths["drafts"])
        self.archive_dir = Path(paths.get("archive")
                                or (self.skills_dir.parent / "state" / "skill-archive"))
        self.state_path = Path(paths["state"]) / "skills_state.json"
        self.installs_path = Path(paths["state"]) / "installs.json"
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.drafts_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._state: Dict[str, bool] = {}
        self._installs: Dict[str, Dict[str, Any]] = {}
        self._load_state()
        self._load_installs()
        self._cleanup_stale_installs()

    def _cleanup_stale_installs(self, max_age: float = 86400.0) -> None:
        """清掉安装中断留下的 .install-* 临时目录（超过一天）。"""
        cutoff = time.time() - max_age
        try:
            entries = list(self.skills_dir.iterdir())
        except OSError:
            return
        for entry in entries:
            if not entry.is_dir() or not entry.name.startswith(".install-"):
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                continue

    # ------------------------------------------------------------------ state

    def _load_state(self) -> None:
        try:
            if self.state_path.is_file():
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._state = {str(k): bool(v) for k, v in data.items()}
        except Exception:
            self._state = {}

    def _save_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(
                json.dumps(self._state, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    # ---------------------------------------------------------------- installs

    def _load_installs(self) -> None:
        try:
            if self.installs_path.is_file():
                data = json.loads(self.installs_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._installs = {str(k): v for k, v in data.items()
                                      if isinstance(v, dict)}
        except Exception:
            self._installs = {}

    def _save_installs(self) -> None:
        try:
            self.installs_path.parent.mkdir(parents=True, exist_ok=True)
            self.installs_path.write_text(
                json.dumps(self._installs, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def list_installs(self) -> Dict[str, Dict[str, Any]]:
        return {key: dict(value) for key, value in self._installs.items()}

    # ------------------------------------------------------------- discovery

    def _search_roots(self) -> List[tuple[str, Path]]:
        roots: List[tuple[str, Path]] = [("user", self.skills_dir)]
        for index, raw in enumerate(self.config.get("search_dirs") or []):
            path = Path(str(raw)).expanduser()
            if path.is_dir():
                roots.append((f"builtin{index + 1}", path))
        return roots

    def _read_skill_dir(self, directory: Path, source: str) -> Optional[Dict[str, Any]]:
        skill_file = directory / "SKILL.md"
        if not skill_file.is_file():
            return None
        try:
            text = skill_file.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return None
        front, body = _parse_frontmatter(text)
        skill_id = directory.name
        name = str(front.get("name") or skill_id).strip() or skill_id
        description = str(front.get("description") or "").strip()
        if not description:
            for line in body.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    description = stripped[:200]
                    break
        valid = bool(name) and (name == skill_id or source != "user")
        enabled = self._state.get(skill_id, True)
        if (directory / ".disabled").exists():
            enabled = False
        try:
            mtime = skill_file.stat().st_mtime
        except OSError:
            mtime = 0
        return {
            "id": skill_id,
            "name": name,
            "description": description,
            "path": str(skill_file),
            "dir": str(directory),
            "source": source,
            "enabled": enabled,
            "valid": valid,
            "allowed_tools": _as_list(front.get("allowed-tools") or front.get("allowed_tools")),
            "mtime": mtime,
            "body": body,
        }

    def discover(self) -> List[Dict[str, Any]]:
        """扫描所有根目录，同名时优先级高者覆盖低者。"""
        by_id: Dict[str, Dict[str, Any]] = {}
        for source, root in self._search_roots():
            if not root.is_dir():
                continue
            for entry in sorted(root.iterdir()):
                if not entry.is_dir():
                    continue
                record = self._read_skill_dir(entry, source)
                if record is None:
                    continue
                # user 目录优先于 builtin；仅当尚未记录时写入
                if record["id"] not in by_id:
                    record = dict(record)
                    record["body"] = None  # 列表时不带正文
                    by_id[record["id"]] = record
        return sorted(by_id.values(), key=lambda r: r["name"].lower())

    def list_skills(self, enabled_only: bool = False) -> List[Dict[str, Any]]:
        skills = self.discover()
        if enabled_only:
            skills = [s for s in skills if s.get("enabled", True)]
        return skills

    def get(self, name: str) -> Optional[Dict[str, Any]]:
        target = str(name or "").strip()
        if not target:
            return None
        for source, root in self._search_roots():
            directory = root / target
            if directory.is_dir():
                record = self._read_skill_dir(directory, source)
                if record is not None:
                    return record
        # 允许按 name 字段匹配
        for record in self.discover():
            if record["name"] == target:
                for source, root in self._search_roots():
                    directory = root / record["id"]
                    if directory.is_dir():
                        full = self._read_skill_dir(directory, source)
                        if full:
                            return full
        return None

    def load(self, name: str) -> Dict[str, Any]:
        record = self.get(name)
        if record is None:
            return {"success": False, "error": _i18n_t("skills_85a3c05d9f", "未找到技能: {0}", (name))}
        if not record.get("enabled", True):
            return {"success": False, "error": _i18n_t("skills_ad43597b4a", "技能已禁用: {0}", (record['id']))}
        resources = []
        directory = Path(record["dir"])
        try:
            for path in sorted(directory.rglob("*")):
                if path.is_file() and path.name != "SKILL.md":
                    resources.append(str(path.relative_to(directory)))
        except Exception:
            pass
        return {
            "success": True,
            "id": record["id"],
            "name": record["name"],
            "description": record["description"],
            "allowed_tools": record.get("allowed_tools", []),
            "content": record.get("body") or "",
            "resources": resources,
            "dir": record["dir"],
        }

    # ----------------------------------------------------------- enable/state

    def set_enabled(self, name: str, enabled: bool) -> Dict[str, Any]:
        record = self.get(name)
        if record is None:
            return {"success": False, "error": _i18n_t("skills_85a3c05d9f", "未找到技能: {0}", (name))}
        skill_id = record["id"]
        if record.get("source") != "user":
            return {"success": False, "error": _i18n_t("skills_7e44f6e6c8", "内置技能不可通过状态切换（请用 search_dirs 管理）")}
        self._state[skill_id] = bool(enabled)
        self._save_state()
        marker = Path(record["dir"]) / ".disabled"
        try:
            if enabled and marker.exists():
                marker.unlink()
            elif not enabled:
                marker.write_text("", encoding="utf-8")
        except Exception:
            pass
        return {"success": True, "id": skill_id, "enabled": bool(enabled)}

    # ------------------------------------------------------------- drafts

    def _draft_dir(self, skill_id: str) -> Path:
        return self.drafts_dir / skill_id

    @staticmethod
    def _check_id(skill_id: str) -> Optional[str]:
        if not skill_id or not _ID_RE.match(skill_id):
            return _i18n_t("skills_f27b330e07", "技能 id 只能包含字母、数字、下划线和连字符，且需以字母/数字开头")
        return None

    def list_drafts(self) -> List[Dict[str, Any]]:
        drafts: List[Dict[str, Any]] = []
        if not self.drafts_dir.is_dir():
            return drafts
        for entry in sorted(self.drafts_dir.iterdir()):
            if not entry.is_dir():
                continue
            record = self._read_skill_dir(entry, "draft")
            if record is None:
                continue
            record["body"] = None
            try:
                record["age_seconds"] = time.time() - entry.stat().st_mtime
            except OSError:
                record["age_seconds"] = 0
            drafts.append(record)
        return drafts

    def get_draft(self, name: str) -> Dict[str, Any]:
        draft = self._draft_dir(str(name or "").strip())
        if not draft.is_dir():
            return {"success": False, "error": _i18n_t("skills_d2c4c9eef3", "草稿不存在")}
        record = self._read_skill_dir(draft, "draft")
        if record is None:
            return {"success": False, "error": _i18n_t("skills_fd1626aeb1", "草稿缺少 SKILL.md")}
        return {"success": True, "id": record["id"], "name": record["name"],
                "description": record["description"], "content": record.get("body") or ""}

    def create_draft(self, name: str, description: str = "",
                     content: str = "") -> Dict[str, Any]:
        skill_id = str(name or "").strip()
        error = self._check_id(skill_id)
        if error:
            return {"success": False, "error": error}
        if self.get(skill_id) is not None:
            return {"success": False, "error": _i18n_t("skills_3e30cbe0a4", "同名技能已存在，使用 action=update 复制出草稿")}
        draft = self._draft_dir(skill_id)
        if draft.exists():
            return {"success": False, "error": _i18n_t("skills_2da7c8718f", "草稿已存在，使用 action=edit 修改")}
        body = content.strip() or _i18n_t("skills_965b40e286", "# {0}\n\n在这里描述该技能的步骤与使用的工具。\n", (skill_id))
        front = f"---\nname: {skill_id}\ndescription: {description.strip() or skill_id}\n---\n\n"
        try:
            draft.mkdir(parents=True, exist_ok=True)
            (draft / "SKILL.md").write_text(front + body, encoding="utf-8")
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "id": skill_id, "draft_dir": str(draft)}

    def update_draft(self, name: str) -> Dict[str, Any]:
        """把已发布技能复制成草稿以便修改。"""
        record = self.get(name)
        if record is None:
            return {"success": False, "error": _i18n_t("skills_85a3c05d9f", "未找到技能: {0}", (name))}
        skill_id = record["id"]
        draft = self._draft_dir(skill_id)
        if draft.exists():
            return {"success": False, "error": _i18n_t("skills_3a98af242c", "草稿已存在，使用 action=edit")}
        try:
            draft.mkdir(parents=True, exist_ok=True)
            (draft / "SKILL.md").write_text(
                Path(record["path"]).read_text(encoding="utf-8", errors="replace"),
                encoding="utf-8")
            # 复制附属资源
            for path in sorted(Path(record["dir"]).rglob("*")):
                if path.is_file() and path.name != "SKILL.md":
                    target = draft / path.relative_to(record["dir"])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "id": skill_id, "draft_dir": str(draft)}

    def edit_draft(self, name: str, content: str,
                   file: str = "SKILL.md") -> Dict[str, Any]:
        draft = self._draft_dir(str(name or "").strip())
        if not draft.is_dir():
            return {"success": False, "error": _i18n_t("skills_d2c4c9eef3", "草稿不存在")}
        rel = str(file or "SKILL.md").lstrip("/")
        target = (draft / rel).resolve()
        if draft.resolve() not in target.parents and target != draft.resolve():
            return {"success": False, "error": _i18n_t("skills_8d1bbc4993", "非法路径")}
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "id": name, "file": rel}

    def publish_draft(self, name: str) -> Dict[str, Any]:
        skill_id = str(name or "").strip()
        error = self._check_id(skill_id)
        if error:
            return {"success": False, "error": error}
        draft = self._draft_dir(skill_id)
        if not draft.is_dir():
            return {"success": False, "error": _i18n_t("skills_d2c4c9eef3", "草稿不存在")}
        # 校验 frontmatter
        record = self._read_skill_dir(draft, "draft")
        if record is None:
            return {"success": False, "error": _i18n_t("skills_fd1626aeb1", "草稿缺少 SKILL.md")}
        if record["name"] != skill_id:
            return {"success": False, "error": _i18n_t("skills_47e24ace7b", "SKILL.md 的 name 必须与目录名一致")}
        target = self.skills_dir / skill_id
        if target.exists():
            return {"success": False, "error": _i18n_t("skills_f531d66b65", "已存在同名技能，发布不会覆盖；请先 update/remove")}
        try:
            shutil.move(str(draft), str(target))
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        self._state[skill_id] = True
        self._save_state()
        return {"success": True, "id": skill_id, "path": str(target / "SKILL.md")}

    def delete_draft(self, name: str) -> Dict[str, Any]:
        draft = self._draft_dir(str(name or "").strip())
        if not draft.is_dir():
            return {"success": False, "error": _i18n_t("skills_d2c4c9eef3", "草稿不存在")}
        try:
            shutil.rmtree(draft)
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "id": name}

    # ----------------------------------------------------------- published

    def remove(self, name: str) -> Dict[str, Any]:
        record = self.get(name)
        if record is None:
            return {"success": False, "error": _i18n_t("skills_85a3c05d9f", "未找到技能: {0}", (name))}
        if record.get("source") != "user":
            return {"success": False, "error": _i18n_t("skills_74118af02e", "内置技能不可删除")}
        try:
            shutil.rmtree(record["dir"])
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        self._state.pop(record["id"], None)
        self._save_state()
        self._installs.pop(record["id"], None)
        self._save_installs()
        return {"success": True, "id": record["id"]}

    def save_skill(self, name: str, content: str, description: str = "",
                   overwrite: bool = False) -> Dict[str, Any]:
        """直接写入一个已发布的用户技能（面板用）。"""
        skill_id = str(name or "").strip()
        error = self._check_id(skill_id)
        if error:
            return {"success": False, "error": error}
        target = self.skills_dir / skill_id
        existing = target.exists()
        if existing and not overwrite:
            return {"success": False, "error": _i18n_t("skills_70d559c8f7", "同名技能已存在（overwrite=false）")}
        front, body = _parse_frontmatter(content or "")
        if not body.strip():
            body = content or ""
        desc = str(description or front.get("description") or "").strip()
        doc = f"---\nname: {skill_id}\ndescription: {desc or skill_id}\n---\n\n{body.strip()}\n"
        try:
            target.mkdir(parents=True, exist_ok=True)
            (target / "SKILL.md").write_text(doc, encoding="utf-8")
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        self._state[skill_id] = True
        self._save_state()
        return {"success": True, "id": skill_id, "path": str(target / "SKILL.md")}

    # --------------------------------------------------------------- install

    def _install_config(self) -> Dict[str, Any]:
        cfg = self.config.get("install") or {}
        return cfg if isinstance(cfg, dict) else {}

    @staticmethod
    def _frontmatter_name(directory: Path) -> str:
        try:
            text = (Path(directory) / "SKILL.md").read_text(
                encoding="utf-8", errors="replace")
        except OSError:
            return ""
        front, _body = _parse_frontmatter(text)
        return str(front.get("name") or "").strip()

    def _archive_path(self, skill_id: str) -> Path:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        base = self.archive_dir / f"{skill_id}-{stamp}"
        path = base
        index = 2
        while path.exists():
            path = base.with_name(f"{base.name}-{index}")
            index += 1
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def install(self, source: str, *, kind: str = "auto", skill_id: str = "",
                subdir: str = "", overwrite: Optional[bool] = None,
                enable: Optional[bool] = None, draft: bool = False,
                timeout: Optional[float] = None) -> Dict[str, Any]:
        """从 URL / 压缩包 / Git 仓库 / 本地目录安装技能。

        安装前的所有写操作都在 ``skills_dir`` 内的临时目录完成，失败不会
        留下半成品；覆盖同名技能前会先归档到 ``state/skill-archive/``。
        """
        with self._lock:
            return self._install_locked(
                source, kind=kind, skill_id=skill_id, subdir=subdir,
                overwrite=overwrite, enable=enable, draft=draft, timeout=timeout)

    def _install_locked(self, source: str, *, kind: str, skill_id: str,
                        subdir: str, overwrite: Optional[bool],
                        enable: Optional[bool], draft: bool,
                        timeout: Optional[float]) -> Dict[str, Any]:
        cfg = self._install_config()
        if not cfg.get("enabled", True):
            return {"success": False, "error": _i18n_t("skills_fae1544cdc", "技能安装已在配置中关闭（install.enabled=false）")}
        if overwrite is None:
            overwrite = bool(cfg.get("overwrite", False))
        if enable is None:
            enable = bool(cfg.get("auto_enable", True))
        if cfg.get("require_approval"):
            draft = True
        max_bytes = int(cfg.get("max_bytes", 5_000_000) or 0)
        max_files = int(cfg.get("max_files", 200) or 0)
        allowed_hosts = [str(h) for h in (cfg.get("allowed_hosts") or [])]
        wait = float(timeout or cfg.get("timeout", 60) or 60)

        source = str(source or "").strip()
        if not source:
            return {"success": False, "error": _i18n_t("skills_bbc4f64480", "source 不能为空")}

        # ---- 来源类型与开关
        try:
            resolved_kind = installer.detect_kind(source, kind)
        except installer.InstallError as exc:
            return {"success": False, "error": str(exc)}
        remote = source.lower().startswith(("http://", "https://", "git+",
                                            "git@", "ssh://", "git://"))
        if remote and not cfg.get("allow_network", True):
            return {"success": False, "error": _i18n_t("skills_8bba644820", "远程安装已关闭（install.allow_network=false）")}
        if resolved_kind == "git" and not cfg.get("allow_git", True):
            return {"success": False, "error": _i18n_t("skills_f94277e648", "Git 安装已关闭（install.allow_git=false）")}
        if not remote and not cfg.get("allow_local_path", True):
            return {"success": False, "error": _i18n_t("skills_9d3b10ab12", "本地路径安装已关闭（install.allow_local_path=false）")}

        warnings: List[str] = []
        source_url = ""
        digest = ""
        tmp_root: Optional[Path] = None
        try:
            tmp_root = Path(tempfile.mkdtemp(prefix=".install-",
                                             dir=str(self.skills_dir)))
            stage = tmp_root / "src"
            stage.mkdir(parents=True, exist_ok=True)

            if resolved_kind == "git":
                url = source[4:] if source.lower().startswith("git+") else source
                installer.git_clone(url, stage, timeout=wait)
                source_url = url
            elif resolved_kind == "dir":
                src = Path(source).expanduser()
                if not src.is_dir():
                    raise installer.InstallError(_i18n_t("skills_f26c38061b", "目录不存在: {0}", (source)))
                shutil.copytree(
                    src, stage, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(
                        ".git", ".hg", ".svn", "__pycache__", "node_modules", ".venv"))
            else:
                download: Optional[Path] = None
                if remote:
                    download = tmp_root / "download.bin"
                    info = installer.fetch_url(
                        source, download, max_bytes=max_bytes,
                        allowed_hosts=allowed_hosts, timeout=wait)
                    source_url = str(info.get("url") or source)
                else:
                    candidate_path = Path(source).expanduser()
                    if not candidate_path.is_file():
                        raise installer.InstallError(_i18n_t("skills_e5950fd7f2", "文件不存在: {0}", (source)))
                    download = candidate_path
                try:
                    digest = hashlib.sha256(download.read_bytes()).hexdigest()
                except OSError:
                    digest = ""
                if resolved_kind in ("url", "auto"):
                    if installer.is_zip(download):
                        resolved_kind = "zip"
                    elif installer.is_tar(download):
                        resolved_kind = "tar"
                    else:
                        resolved_kind = "md"
                if resolved_kind == "zip":
                    installer.safe_extract_zip(
                        download, stage, max_files=max_files, max_bytes=max_bytes)
                elif resolved_kind == "tar":
                    installer.safe_extract_tar(
                        download, stage, max_files=max_files, max_bytes=max_bytes)
                else:
                    text = download.read_text(encoding="utf-8", errors="replace")
                    (stage / "SKILL.md").write_text(text, encoding="utf-8")

            # ---- 可选子目录
            if subdir:
                base = stage.resolve()
                target_dir = (stage / subdir).resolve()
                if target_dir != base and base not in target_dir.parents:
                    raise installer.InstallError(_i18n_t("skills_a69427c786", "subdir 越界"))
                if not target_dir.is_dir():
                    raise installer.InstallError(_i18n_t("skills_17b66a5a08", "子目录不存在: {0}", (subdir)))
                stage = target_dir

            candidates = installer.find_skill_dirs(stage)
            if not candidates:
                raise installer.InstallError(_i18n_t("skills_207ac4eac4", "来源中没有找到 SKILL.md"))

            fallback_id = installer.guess_id(source, source_url)
            selected: List[Path]
            wanted = str(skill_id or "").strip()
            if wanted:
                matched = [c for c in candidates
                           if c.name == wanted
                           or self._frontmatter_name(c) == wanted]
                if not matched:
                    names = ", ".join(c.name for c in candidates)
                    raise installer.InstallError(
                        _i18n_t("skills_9f37ba8f4d", "来源中没有名为 {0} 的技能（可选: {1}）", (wanted), (names)))
                selected = [matched[0]]
            else:
                selected = list(candidates)

            # ---- 计算最终 id，先做完整校验再落盘
            plans: List[tuple[str, Path]] = []
            stage_root = stage.resolve()
            for cand in selected:
                front_name = self._frontmatter_name(cand)
                is_root = cand.resolve() == stage_root
                cid = ""
                if wanted:
                    cid = wanted
                elif not is_root and self._check_id(cand.name) is None:
                    # <id>/SKILL.md 布局：目录名最可靠
                    cid = cand.name
                elif front_name and self._check_id(front_name) is None:
                    cid = front_name
                elif not is_root and cand.name:
                    cid = cand.name
                elif fallback_id:
                    cid = fallback_id
                else:
                    cid = front_name
                cid = str(cid or "").strip()
                error = self._check_id(cid)
                if error:
                    raise installer.InstallError(_i18n_t("skills_2057401332", "技能 id 非法（{0}）：{1}", (cid or _i18n_t("skills_82ca4a6ba6", '空')), (error)))
                plans.append((cid, cand))
            ids = [cid for cid, _ in plans]
            if len(set(ids)) != len(ids):
                raise installer.InstallError(_i18n_t("skills_5a627e8685", "来源中存在重复的技能 id"))

            conflicts = [cid for cid, _ in plans
                         if (self.skills_dir / cid).exists()]
            if draft:
                conflicts += [cid for cid, _ in plans
                              if (self.drafts_dir / cid).exists()]
            if conflicts and not overwrite:
                raise installer.InstallError(
                    _i18n_t("skills_0b87e83278", "技能已存在: ") + ", ".join(conflicts)
                    + _i18n_t("skills_884991d2b4", "（overwrite=true 可覆盖）"))
            for cid, _cand in plans:
                current = self.get(cid)
                if current is not None and current.get("source") != "user":
                    warnings.append(_i18n_t("skills_c9829d0abc", "{0} 将遮蔽同名内置技能", (cid)))

            # ---- 逐个安装
            installed: List[Dict[str, Any]] = []
            for cid, cand in plans:
                skill_md = cand / "SKILL.md"
                try:
                    text = skill_md.read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    raise installer.InstallError(_i18n_t("skills_ed1898578a", "读取 SKILL.md 失败: {0}", (exc)))
                rewritten = installer.rewrite_skill_name(text, cid)
                if rewritten != text:
                    skill_md.write_text(rewritten, encoding="utf-8")

                if draft:
                    target = self.drafts_dir / cid
                    if target.exists():
                        if not overwrite:
                            raise installer.InstallError(_i18n_t("skills_ddf5ac8265", "草稿已存在: {0}", (cid)))
                        shutil.rmtree(target)
                    shutil.move(str(cand), str(target))
                    record = self._read_skill_dir(target, "draft") or {}
                    installed.append({
                        "id": cid,
                        "name": record.get("name") or cid,
                        "description": record.get("description") or "",
                        "path": str(target / "SKILL.md"),
                        "enabled": False,
                        "draft": True,
                    })
                    continue

                target = self.skills_dir / cid
                if target.exists():
                    backup = self._archive_path(cid)
                    shutil.move(str(target), str(backup))
                shutil.move(str(cand), str(target))
                marker = target / ".disabled"
                try:
                    if enable:
                        if marker.exists():
                            marker.unlink()
                    else:
                        marker.write_text("", encoding="utf-8")
                except OSError:
                    pass
                self._state[cid] = bool(enable)
                record = self._read_skill_dir(target, "user") or {}
                self._installs[cid] = {
                    "id": cid,
                    "source": source,
                    "kind": resolved_kind,
                    "url": source_url,
                    "sha256": digest,
                    "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
                self._save_state()
                self._save_installs()
                installed.append({
                    "id": cid,
                    "name": record.get("name") or cid,
                    "description": record.get("description") or "",
                    "path": str(target / "SKILL.md"),
                    "enabled": bool(enable),
                    "draft": False,
                })
            self._save_state()
            self._save_installs()
            return {"success": True, "installed": installed,
                    "warnings": warnings}
        except installer.InstallError as exc:
            return {"success": False, "error": str(exc)}
        except Exception as exc:
            return {"success": False, "error": _i18n_t("skills_89b6778ebd", "安装失败: {0}", (exc))}
        finally:
            if tmp_root is not None:
                shutil.rmtree(tmp_root, ignore_errors=True)

    def uninstall(self, name: str, backup: bool = True) -> Dict[str, Any]:
        """卸载用户技能；默认先归档到 ``state/skill-archive/``。"""
        with self._lock:
            record = self.get(name)
            if record is None:
                return {"success": False, "error": _i18n_t("skills_85a3c05d9f", "未找到技能: {0}", (name))}
            if record.get("source") != "user":
                return {"success": False, "error": _i18n_t("skills_227f8370e5", "内置技能不可卸载（请用 search_dirs 管理）")}
            directory = Path(record["dir"])
            archived = ""
            try:
                if backup:
                    dest = self._archive_path(record["id"])
                    shutil.move(str(directory), str(dest))
                    archived = str(dest)
                else:
                    shutil.rmtree(directory)
            except Exception as exc:
                return {"success": False, "error": str(exc)}
            self._state.pop(record["id"], None)
            self._save_state()
            self._installs.pop(record["id"], None)
            self._save_installs()
            return {"success": True, "id": record["id"],
                    "archived": archived, "backup": bool(backup)}

    def prune_drafts(self) -> Dict[str, Any]:
        ttl_days = float(self.config.get("draft_ttl_days", 30) or 0)
        if ttl_days <= 0:
            return {"success": True, "removed": 0}
        cutoff = time.time() - ttl_days * 86400
        removed = 0
        if self.drafts_dir.is_dir():
            for entry in self.drafts_dir.iterdir():
                if entry.is_dir():
                    try:
                        if entry.stat().st_mtime < cutoff:
                            shutil.rmtree(entry)
                            removed += 1
                    except OSError:
                        pass
        return {"success": True, "removed": removed}

    def stats(self) -> Dict[str, Any]:
        skills = self.discover()
        drafts = self.list_drafts()
        return {
            "enabled": True,
            "total": len(skills),
            "user": sum(1 for s in skills if s.get("source") == "user"),
            "builtin": sum(1 for s in skills if s.get("source", "").startswith("builtin")),
            "disabled": sum(1 for s in skills if not s.get("enabled", True)),
            "drafts": len(drafts),
            "installed": len(self._installs),
            "skills_dir": str(self.skills_dir),
            "archive_dir": str(self.archive_dir),
            "search_dirs": [str(Path(str(p)).expanduser()) for p in (self.config.get("search_dirs") or [])],
        }
