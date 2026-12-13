"""knowledge_base 插件配置。

配置位于 ``plugins/config/knowledge_base/config.yaml``，默认值见 ``DEFAULT_CONFIG``。
知识库文件存放在 ``data/plugin_data/knowledge_base/files/``（可在配置里改
``data_dir``），索引元数据在 ``kb_meta.db``，可选的语义向量索引在
``semantic_index.npz``。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("knowledge_base")

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("knowledge_base")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "knowledge_base" / "config.yaml"
_DEFAULT_DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "knowledge_base"


DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "debug": False,
    # 数据目录，留空则使用 data/plugin_data/knowledge_base/
    "data_dir": "",
    # 导入目录：plugin 加载时自动扫描并索引（可多个，支持 ~ 展开）。留空不扫描。
    "watch_dirs": [],
    # 只索引这些扩展名
    "extensions": [".md", ".markdown", ".txt"],
    # 单文件大小上限（字节）
    "max_file_bytes": 5 * 1024 * 1024,
    # 分块：目标字符数 / 重叠字符数
    "chunk_size": 600,
    "chunk_overlap": 80,

    "retrieval": {
        "enabled": True,
        # 注入到用户消息前的最相关条目数
        "top_k": 5,
        # 低于该分数的结果不注入（关键词综合分，约 0~400）
        "min_score": 20,
        # 注入文本的最大字符数
        "max_chars": 1800,
        # 是否仅在消息包含疑问/检索意图时才注入
        "trigger_only": False,
        # 命中关键词时额外加权文件名
        "filename_weight": 140,
        "content_weight": 90,
    },

    "embedding": {
        # 语义检索：keyword / online / local / off
        #   keyword 仅关键词；online 用 OpenAI 兼容 /embeddings；local 用
        #   sentence-transformers（需自行安装）。
        "enabled": False,
        "provider": "online",
        "online": {
            # 留空 base_url/api_key 时自动复用 summary 模型端点
            "base_url": "",
            "api_key": "",
            "model": "BAAI/bge-m3",
            "dimensions": None,
            "timeout": 60.0,
            "batch_size": 32,
        },
        "local": {
            "model": "shibing624/text2vec-base-chinese",
            "device": "cpu",
            "local_files_only": False,
        },
        # 语义分数与关键词分数的混合权重（0~1，越大越依赖语义）
        "blend": 0.5,
        # 低于该语义余弦相似度不计入
        "min_similarity": 0.35,
    },

    "system_injection": {
        # 在系统提示里告诉模型优先参考知识库
        "enabled": True,
        "text": (
            "你拥有一个可检索的知识库。回答与 Arch Linux / 系统问题相关的问题时，"
            "优先参考 <knowledge_base> 注入的资料；资料与你的记忆冲突时以资料为准，"
            "仍无法确定时再说明不确定性。"
        ),
    },

    "server": {
        # 独立管理页面（不动核心 WebUI）
        "enabled": True,
        "host": "127.0.0.1",
        "port": 8092,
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
            log.error(_i18n_t("knowledge_base_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    return _deep_merge(DEFAULT_CONFIG, user_cfg)


def resolve_paths(config: Dict[str, Any]) -> Dict[str, Path]:
    raw = str(config.get("data_dir") or "").strip()
    base = Path(raw).expanduser() if raw else _DEFAULT_DATA_DIR
    return {
        "base": base,
        "files": base / "files",
        "db": base / "kb_meta.db",
        "semantic": base / "semantic_index.npz",
    }
