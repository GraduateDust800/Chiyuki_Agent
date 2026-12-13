"""self_learning 插件配置。

参考 AstrBot 的 astrbot_plugin_self_learning，取务实但更完整的范围：

    消息采集 -> 质量过滤 -> 每 N 轮/空闲触发
      -> LLM 提取「用户画像 / 表达风格」
      -> 统计挖掘「群组黑话」候选 + LLM 推断含义
      -> 本地构造 user->bot few-shot 对话对
      -> 可选审核 -> 加权检索注入 -> 时间衰减维护

配置位于 ``plugins/config/self_learning/config.yaml``；数据落在
``data/plugin_data/self_learning/``。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("self_learning")

import copy
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("self_learning")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "self_learning" / "config.yaml"
_DEFAULT_DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "self_learning"


_DEFAULT_EXTRACTION_PROMPT = _i18n_t("self_learning_1a5a775f02", """你是一个社交学习助手。请从下面的聊天记录中提取关于「说话人」的长期知识，并严格以 JSON 输出。

## 当前时间
{time}

## 记录格式（非常重要）
- 每行以 ``[user]`` 或 ``[assistant]`` 开头，``[user]`` 行后面可能带说话人显示名。
- ``[user]`` 行是群成员/用户说的话，是唯一允许被提取的来源。
- ``[assistant]`` 行是 AI 助手（猫娘「千雪」）本人的回复，**禁止**从中提取 profile / expressions，也禁止把它的口癖、人设、自称当成用户或群的风格。
- 群聊里 ``[user]`` 行首会带显示名（如 ``张三(123456):``），提取时以该显示名为准。

## 提取要求（质量优先，宁缺毋滥）
1. 只提取有长期价值、可复用的信息；忽略一次性闲聊、寒暄、无意义灌水。
2. 不要重复聊天里已经显而易见的内容；不要编造没有依据的信息。
3. profile（用户画像）：关于某个**具体的人**的稳定事实、偏好、身份、关系、习惯。
   - subject 必须是某个人（显示名或QQ号），**绝不能**是群名，也不能是 AI 助手本人。
   - field 用「偏好 / 身份 / 关系 / 事实 / 习惯」之一，value 写具体内容。
   - confidence 是 0~1 的小数，只有聊天里有明确依据时才给高置信度。
4. expressions（表达风格）：某个**具体的人**常用的口头禅、语气、说话习惯。
   - 每条必须给出 speaker（该人的显示名）。
   - 只收录有辨识度、会重复出现的说法，不要把普通句子当口癖。
5. **不要输出 jargon**：群内黑话由独立的统计模块负责，这里留空即可。
6. 若某条无法确定归属到具体的人，就不要输出。

## 输出 JSON 格式（两个键都可为空数组）
{
  "profile": [
    {"subject": "说话人显示名或QQ号", "field": "偏好|身份|关系|事实|习惯", "value": "具体内容", "confidence": 0.0}
  ],
  "expressions": [
    {"speaker": "说话人显示名", "text": "经常出现的说法", "style": "语气/风格描述", "tags": ["标签"], "example": "例句"}
  ]
}

只输出 JSON，不要 markdown 代码块，不要任何多余文字。""")


_DEFAULT_JARGON_PROMPT = _i18n_t("self_learning_e44970773a", """你是群聊黑话分析助手。下面给出了从某个群聊中统计出的候选词及其上下文例句。
请判断哪些是**该群特有的黑话 / 缩写 / 内部梗**，并给出含义；通用词、人名、普通网络用语不要收录。

## 判断标准
- 只收录外人不看上下文会误解、或带群内特殊含义的词。
- 无法从上下文合理推断含义的，宁可跳过，也不要编造。
- confidence 是 0~1 的小数。

## 输出 JSON 格式
{"jargon": [{"term": "候选词", "meaning": "在该群里的含义", "examples": ["例句"], "confidence": 0.0}]}

只输出 JSON，不要 markdown 代码块，不要任何多余文字。""")


DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "debug": False,
    "data_dir": "",
    "persona_id": "",

    "collect": {
        "enabled": True,
        "min_message_chars": 2,
        # 去掉标点/表情后的有效字符下限，用于挡掉「哈哈」「？？？」之类灌水
        "min_info_chars": 4,
        "max_message_chars": 2000,
        "ignore_commands": True,
        # 采集哪些 scope：group / person / global
        "scopes": ["group", "person", "global"],
    },

    "consolidation": {
        # 每 N 轮该 scope 触发一次学习
        "interval_turns": 8,
        # 空闲超过 N 秒也触发（短对话兜底），0 关闭
        "idle_seconds": 180,
        # 参与学习的最近消息条数
        "recent_message_count": 60,
        # 每个 scope 待学习缓冲上限
        "max_buffer": 200,
        # 从 user->assistant 相邻轮次自动构造 few-shot 对话对
        "learn_dialogues": True,
    },

    "extraction": {
        "enabled": True,
        "temperature": 0.3,
        "max_tokens": 3000,
        "system_prompt": _DEFAULT_EXTRACTION_PROMPT,
        "learn_profile": True,
        "learn_expressions": True,
        # 主提取默认不碰黑话（交给统计挖掘器），保留开关以便回退
        "learn_jargon": False,
        # 说话人黑名单：这些名字是 AI 助手本人 / 群名 / 噪声，永不作为 user 归属
        "exclude_names": [],
    },

    "jargon": {
        "enabled": True,
        # 统计预筛：候选词需达到的最小出现次数
        "min_frequency": 4,
        "min_term_chars": 2,
        # 综合得分下限（越高质量越好、数量越少）
        "min_score": 0.12,
        # 每次交给模型推断含义的候选词上限
        "max_candidates_per_call": 12,
        # 同一 scope 每 N 次学习才跑一次黑话挖掘，控制成本
        "throttle_turns": 2,
        # jieba 词典词频高于该值视为通用词，不候选
        "jieba_freq_threshold": 100,
        # 手工黑名单
        "exclude_terms": [],
        "system_prompt": _DEFAULT_JARGON_PROMPT,
    },

    "dialogue": {
        # 本地从相邻 user->assistant 轮次构造 few-shot，不消耗 LLM
        "enabled": True,
        # 每次学习最多存多少对
        "max_pairs": 40,
        # user 文本与回复文本各自的最小字符数
        "min_user_chars": 3,
        "min_reply_chars": 2,
        "min_confidence": 0.4,
    },

    "review": {
        # true：新学到的条目为 pending，需在管理页审核通过后才用于注入
        "enabled": False,
    },

    "decay": {
        # 时间衰减：长期不被引用/出现的学习条目权重按半衰期下降
        "enabled": True,
        "half_life_days": 30,
        # 衰减下限（保留在库中，但不再注入）
        "min_weight": 0.05,
        # 维护间隔（秒），0 表示仅在 idle sweeper 里顺带执行
        "maintenance_interval_seconds": 3600,
    },

    "retrieval": {
        "enabled": True,
        "profile_top_k": 6,
        "expression_top_k": 4,
        "jargon_top_k": 5,
        "dialogue_top_k": 3,
        "max_chars": 1500,
        # 低于该置信度的条目不注入
        "min_confidence": 0.3,
        # 低于该权重的条目视为已遗忘，不注入
        "min_weight": 0.05,
        # 与当前查询的相关度加成（0 关闭，只看置信度/权重）
        "relevance_weight": 1.5,
    },

    "system_injection": {
        "enabled": False,
        "text": (
            "下面注入的 <learned_knowledge> 是你从长期聊天中逐渐了解到的信息，"
            "可用于更好地理解用户；但它们是推断而非绝对事实，若与当前对话冲突以当前对话为准。"
        ),
    },

    "server": {
        "enabled": True,
        # 与其它管理页（file_share / stickers / knowledge_base / skills）保持一致，
        # 默认监听所有网卡，方便从局域网打开。只想本机访问就改成 127.0.0.1
        # 或用 --self-learning-host 覆盖。
        "host": "0.0.0.0",
        "port": 8093,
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
            log.error(_i18n_t("self_learning_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    return _deep_merge(DEFAULT_CONFIG, user_cfg)


def resolve_paths(config: Dict[str, Any]) -> Dict[str, Path]:
    raw = str(config.get("data_dir") or "").strip()
    base = Path(raw).expanduser() if raw else _DEFAULT_DATA_DIR
    persona = "".join(c for c in str(config.get("persona_id") or "") if c.isalnum() or c in "_-")
    if persona:
        base = base / persona
    return {"base": base, "db": base / "learning.db"}


def render_extraction_prompt(template: str) -> str:
    return (template or _DEFAULT_EXTRACTION_PROMPT).replace(
        "{time}", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))


def render_jargon_prompt(template: str) -> str:
    return template or _DEFAULT_JARGON_PROMPT
