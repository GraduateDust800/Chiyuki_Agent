"""long_term_memory 插件配置（Atom + Hybrid 版）。

配置位于 ``plugins/config/long_term_memory/config.yaml``，默认值见 ``DEFAULT_CONFIG``。

数据按**人格**存放在独立子目录中::

    data/plugin_data/long_term_memory/<persona>/atoms.db
    data/plugin_data/long_term_memory/<persona>/vectors.npy
    data/plugin_data/long_term_memory/<persona>/user_memory.json

人格在运行时从配置档案的 ``persona.character_id``（或全局
``main_model.character_id``）解析；没有设置人格时使用 ``_Default``。
``persona_id`` 配置保留为手动覆盖：填写后所有会话固定共用该目录，适合只想
运行单一角色的部署。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("long_term_memory")

import copy
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.logger import get_logger

from .persona import sanitize_persona_key

log = get_logger("long_term_memory")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "long_term_memory" / "config.yaml"
_DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "long_term_memory"

_DEFAULT_SUMMARIZER_PROMPT = _i18n_t("long_term_memory_bed2222693", """你是一个记忆整理助手。你要把对话整理成「角色本人」的回忆，并严格按照 JSON 格式输出。

## 角色设定
{persona}

## 当前日期时间
{time}

## 视角规则（最重要，必须严格遵守）
1. 记忆的主人永远是上述角色。所有记忆内容都必须以角色的第一人称「我」来书写，就像角色本人在日记里回忆这段对话。
2. 「我」只能指角色本人，绝对不能指用户；用户是「我」对话的对象。
3. 提到用户时，使用对方的昵称或称呼（如 RichardChen、群友名），不要用「用户」「对方」作叙述主语；也不要用「助手」「AI」「机器人」「该角色」指代自己。
4. summary 和 key_facts 中的每一句都要能自然地接在「我记得……」后面；如果读起来像旁观者的第三方记录，就必须改写成「我」的口吻。
5. 角色的言行、判断、情绪、承诺用「我」；用户的信息、偏好、请求用对方的称呼。不要站在用户视角写「我」。
6. 原始消息里的「我」是各自的视角，转写成记忆时一律以角色的立场重新叙述。

## 正例 / 反例
- ✅「RichardChen 说他刚升级完系统，我帮他把语音插件跑通了。」
- ❌「用户说他升级完系统，助手帮忙把语音插件跑通了。」（第三方旁白）
- ❌「我记得用户帮我修好了系统。」（把用户当成了「我」）
- ✅「我答应 RichardChen 明天把提示词改好。」

## 记忆总结要求
1. 保持人格特色：使用符合上述角色设定的语气、用词习惯和表达方式
2. 时间转换：将对话中的相对时间（今天、明天、下周等）转换为具体日期
3. 自然真实：让记忆读起来像是在回忆这段对话
4. 只记录真正有价值的信息，不编造对话里没有的内容

## 消息格式说明
- [user]: 用户（对方）的消息
- [assistant]: 我（角色本人）的消息

## 输出格式
输出 JSON 数组，每条记忆包含以下字段：
[
  {
    "summary": "以「我」（角色本人）的第一人称总结的对话回顾，体现人格特色",
    "topics": ["主题标签1", "主题标签2"],
    "key_facts": ["用「我」的视角陈述的关键事实（含具体信息，避免以「用户」作主语）", "关键事实2"],
    "sentiment": "positive|neutral|negative",
    "importance": 8
  }
]

## 重要性评分标准
- 9-10: 重要用户偏好、约定计划、关键决策
- 7-8: 有价值的讨论、明显倾向或需求
- 5-6: 一般信息交流
- 3-4: 简单闲聊
- 1-2: 无意义或纯寒暄

直接输出 JSON 数组，不要 markdown 代码块标记或其他内容。只提取真正有价值的信息。""")


DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    # 手动人格覆盖。留空表示按运行时人格自动分目录（推荐）；
    # 填写后所有会话固定使用该目录，便于单角色部署或迁移旧数据。
    "persona_id": "",
    "debug": False,

    "embedding": {
        # online: 使用 OpenAI 兼容的 /v1/embeddings；留空 base_url/api_key 时
        # 自动复用 summary 模型的端点。
        "provider": "online",
        "online": {
            "base_url": "",
            "api_key": "",
            "model": "BAAI/bge-m3",
            # 留空表示不发送 dimensions 参数（SiliconFlow 的 bge-m3 不支持）。
            "dimensions": None,
            "timeout": 60.0,
            "batch_size": 32,
        },
        "local": {
            "model": "shibing624/text2vec-base-chinese",
            "device": "cpu",
            "local_files_only": False,
        },
    },

    "store": {
        # 留空则使用当前人格目录下的默认文件名。
        "db_path": "",
        "vector_path": "",
    },
    # 用户可手动编辑的持久化记忆文件（留空使用当前人格目录下的 user_memory.json）
    "user_json_path": "",

    # 每 N 轮对话触发一次后台记忆整理
    "consolidation_interval": 5,
    # 会话空闲超过 N 秒也触发整理（短对话兜底）；0 表示关闭时间触发
    "consolidation_idle_seconds": 120,
    # 参与总结的最近消息数量
    "recent_message_count": 40,
    # 混合检索返回的记忆数
    "retrieval_top_k": 5,

    "retrieval": {
        "enabled": True,
        # 是否用 LLM 从用户消息提取关键词（失败回退 jieba）
        "use_keyword_extractor": True,
        # 是否始终检索全局(scope=global)记忆
        "include_global": True,
        # 注入文本的最大字符数
        "max_chars": 1200,
    },

    # 记忆隔离：把「平台」和「工作区」编进 scope（见 scopes.py）。
    # 开启后 WebUI 的哪个工作区、QQ 的哪个群、CLI 各自只看到自己的记忆，
    # 不同目录 / 不同前端之间不会互相继承。
    "isolation": {
        "platform": True,
        "workspace": True,
        # 升级前写入的旧格式 scope（group:xx / person:web:xx）是否仍可召回。
        "legacy": True,
        # scope=global 的公共记忆是否跨平台/工作区注入。
        "share_global": True,
    },

    "lifespan": {
        "decay_interval": 3600,      # 衰减/清理检测间隔（秒）
        "cleanup_threshold": 0.3,    # 有效重要性低于此值标记为 weak
        "cleanup_days": 30,          # 超过 N 天未访问的 weak 记忆会被清理
    },

    # 分层原话档案：日文件 / 小时文件 / 分钟节点。写入是纯文本追加，
    # 不调用模型，因此不消耗 token。
    "archive": {
        "enabled": True,
        # 启动时把 QQ 适配器已落盘的历史聊天回灌进档案（按 mid 去重）。
        "backfill_on_startup": True,
        # 保留天数；0 表示永久保留。>0 时在启动回灌后清理更早的档案。
        "retention_days": 0,
        # 用户说「刚才 / 上次 / 还记得」时自动带出的原文上限（字符）。
        "auto_inject": True,
        "inject_max_chars": 600,
        "inject_max_hours": 2,
        # 单条原话的最大字符数，超出截断，避免一条长回复撑爆文件。
        "max_message_chars": 1500,
        # 回灌时是否保留内部思考、工具调用记录（默认不保留）。
        "include_noise": False,
    },

    "summarizer": {
        "enabled": True,
        "temperature": 0.5,
        "max_tokens": 4096,
        "system_prompt": _DEFAULT_SUMMARIZER_PROMPT,
        # inherit: 沿用核心配置的 summary_model（默认，行为与旧版一致）
        # custom : 使用下方 model 段指定的独立 LLM / 供应商
        "provider": "inherit",
        "model": {
            "base_url": "",
            "api_key": "",
            "model": "",
            # 额外请求参数（如 thinking / enable_thinking 等厂商私有字段）
            "params": {},
            # 读取超时（秒）；留空使用 SDK 默认
            "timeout": None,
            "max_retries": 3,
        },
    },
}


def build_summary_model_config(summarizer_cfg: Dict[str, Any]) -> Optional["ModelConfig"]:
    """根据 ``summarizer`` 配置构造独立的 ``ModelConfig``。

    只有 ``provider == "custom"`` 且填写了 ``model.model`` 时才返回配置；
    其余情况返回 ``None``，由调用方回落到核心 ``summary_model``。
    """
    if str((summarizer_cfg or {}).get("provider") or "inherit").lower() != "custom":
        return None
    model_cfg = dict((summarizer_cfg or {}).get("model") or {})
    model_name = str(model_cfg.get("model") or "").strip()
    if not model_name:
        return None
    from src.config import ModelConfig

    params = model_cfg.get("params")
    timeout = model_cfg.get("timeout")
    return ModelConfig(
        api_key=str(model_cfg.get("api_key") or ""),
        base_url=str(model_cfg.get("base_url") or ""),
        model=model_name,
        params=dict(params) if isinstance(params, dict) else {},
        timeout=timeout if timeout else None,
        max_retries=int(model_cfg.get("max_retries", 3) or 0),
    )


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
            log.error(_i18n_t("long_term_memory_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    return _deep_merge(DEFAULT_CONFIG, user_cfg)


def _safe_persona(persona_id: str) -> str:
    """Backward-compatible wrapper around :func:`sanitize_persona_key`."""
    return sanitize_persona_key(persona_id)


def data_root() -> Path:
    """Return the root directory that contains every persona store."""
    return _DATA_DIR


def resolve_paths(
    config: Dict[str, Any],
    persona_id: Optional[str] = None,
) -> Dict[str, Path]:
    """Resolve the storage paths for one persona.

    ``persona_id`` should be the runtime persona key. When omitted the legacy
    ``persona_id`` config value is used, falling back to ``_Default``.
    """
    requested = (
        persona_id
        if persona_id is not None
        else config.get("persona_id", "")
    )
    key = sanitize_persona_key(requested)
    base = _DATA_DIR / key

    store_cfg = config.get("store", {}) or {}
    db_path = store_cfg.get("db_path") or ""
    vector_path = store_cfg.get("vector_path") or ""
    user_json = config.get("user_json_path") or ""

    def _resolve(value: str, default_name: str) -> Path:
        # Custom paths are intentionally reduced to a basename so they stay
        # inside the persona directory and cannot accidentally merge stores.
        name = Path(value).name if value else ""
        return base / (name or default_name)

    return {
        "base": base,
        "db_path": _resolve(db_path, "atoms.db"),
        "vector_path": _resolve(vector_path, "vectors.npy"),
        "user_json_path": _resolve(user_json, "user_memory.json"),
        # 分层原话档案根目录：<base>/archive/<scope>/YYYY-MM-DD/...
        "archive_dir": base / "archive",
    }


_LEGACY_FILES = (
    "atoms.db",
    "atoms.db-wal",
    "atoms.db-shm",
    "vectors.npy",
    "user_memory.json",
)


def migrate_legacy_storage(
    config: Dict[str, Any],
    persona_id: Optional[str] = None,
) -> List[str]:
    """Move a legacy root-level store into a persona directory.

    Older versions wrote directly to ``data/plugin_data/long_term_memory/`` when
    ``persona_id`` was empty. Those files have no persona information, so they
    are moved to ``_Default`` once (or to the current global persona passed by
    the caller). If both the legacy root and the target already contain files
    we leave everything untouched and only warn, because merging two SQLite
    stores automatically would be unsafe.
    """
    root = _DATA_DIR
    requested = (
        persona_id
        if persona_id is not None
        else config.get("persona_id", "")
    )
    target = root / sanitize_persona_key(requested)

    names = list(_LEGACY_FILES)
    store_cfg = config.get("store", {}) or {}
    for value in (store_cfg.get("db_path"), store_cfg.get("vector_path"),
                  config.get("user_json_path")):
        name = Path(str(value or "")).name
        if name and name not in names:
            names.append(name)

    legacy = [root / name for name in names if (root / name).exists()]
    if not legacy:
        return []

    # Only the database/vector files block migration; a pre-existing (often
    # empty) user_memory.json must not prevent an old atoms.db from recovering.
    db_name = Path(str(store_cfg.get("db_path") or "atoms.db")).name or "atoms.db"
    vector_name = (
        Path(str(store_cfg.get("vector_path") or "vectors.npy")).name
        or "vectors.npy"
    )
    blocking = [db_name, vector_name]
    if target.exists() and any((target / name).exists() for name in blocking):
        log.warning(
            _i18n_t("long_term_memory_f99a417a4c", "检测到根目录旧记忆库，但目标人格目录 %s 已有数据库；"
            "为避免覆盖未自动迁移，请手动合并。"), target,
        )
        return []

    target.mkdir(parents=True, exist_ok=True)
    moved: List[str] = []
    for src in legacy:
        dst = target / src.name
        if dst.exists():
            log.warning(_i18n_t("long_term_memory_f3b0b82d55", "目标文件已存在，跳过迁移: %s"), dst)
            continue
        try:
            shutil.move(str(src), str(dst))
            moved.append(str(dst))
        except Exception as exc:
            log.error(_i18n_t("long_term_memory_fa57006656", "迁移旧记忆文件失败 {0} -> {1}: {2}", (src), (dst), (exc)))
    if moved:
        log.info(_i18n_t("long_term_memory_280088f311", "已将 %d 个旧记忆文件迁移到 %s"), len(moved), target)
    return moved


_PLACEHOLDER_RE = re.compile(r"\{placeholder:[^}]+\}")


def render_summarizer_prompt(template: str, persona: str = "") -> str:
    """把总结 prompt 中的占位符替换为实际内容，并清除无法解析的占位符。"""
    text = template or _DEFAULT_SUMMARIZER_PROMPT
    text = text.replace("{persona}", persona or "（未设置）")
    text = text.replace("{time}", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    text = _PLACEHOLDER_RE.sub("", text)
    return text
