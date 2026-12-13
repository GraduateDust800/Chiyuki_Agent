"""skills 插件配置。

配置位于 ``plugins/config/skills/config.yaml``。用户技能落盘在
``data/plugin_data/skills/skills/<id>/SKILL.md``，草稿在
``data/plugin_data/skills/state/skill-drafts/<id>/``。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("skills")

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("skills")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "skills" / "config.yaml"
_DEFAULT_DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "skills"


DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "debug": False,
    "data_dir": "",
    # 额外扫描的只读技能目录（内置/共享技能），支持多个与 ~ 展开。
    # 期望结构：<dir>/<skill-id>/SKILL.md
    "search_dirs": [],
    # 同名遮蔽优先级：人格目录 > 用户目录 > search_dirs 顺序。
    "draft_ttl_days": 30,
    # 技能安装（install_skill）：允许 AI 从 URL / 压缩包 / Git / 本地目录取技能。
    "install": {
        "enabled": True,
        "allow_network": True,
        "allow_git": True,
        "allow_local_path": True,
        # 空列表 = 不限制；填了就只允许这些域名（含子域名）。
        "allowed_hosts": [],
        # 单文件 / 压缩包解压后总大小上限（字节）与文件数上限。
        "max_bytes": 5000000,
        "max_files": 200,
        # 默认不覆盖同名技能；true 时先归档到 state/skill-archive/。
        "overwrite": False,
        # true：安装只落草稿，等主人 publish 后才生效。
        "require_approval": False,
        "auto_enable": True,
        "timeout": 60,
    },
    # 系统提示中注入已启用技能清单（name + description）
    "system_injection": {
        "enabled": True,
        "max_skills": 30,
        "text": (
            "你拥有可加载的技能（Skill）：每个技能是一份 Markdown 操作手册。"
            "当用户请求与某个技能的描述匹配时，先用 load_skill 载入它，再严格按手册中的步骤和工具执行。"
        ),
    },
    "server": {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 8094,
        "token": "",
    },
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    cfg_path = Path(path) if path else _CONFIG_PATH
    user_cfg: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            import yaml
            with open(cfg_path, "r", encoding="utf-8") as fh:
                user_cfg = yaml.safe_load(fh) or {}
        except Exception as exc:  # pragma: no cover
            log.error(_i18n_t("skills_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    return _deep_merge(DEFAULT_CONFIG, user_cfg)


def resolve_paths(config: Dict[str, Any]) -> Dict[str, Path]:
    raw = str(config.get("data_dir") or "").strip()
    base = Path(raw).expanduser() if raw else _DEFAULT_DATA_DIR
    return {
        "base": base,
        "skills": base / "skills",
        "drafts": base / "state" / "skill-drafts",
        "archive": base / "state" / "skill-archive",
        "state": base / "state",
    }
