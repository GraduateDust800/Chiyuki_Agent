"""记忆抽取：把一段对话整理为记忆原子。

移植自另一个桌宠的 ``memory/memory_processor.py``，把异步 LLMClient 调用改为
Chiyuki 的同步 ``SummaryModelClient.summarize(system, user, ...)``。无可用
模型时退回基于规则的抽取。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("long_term_memory")

import json
import re
from typing import Any, Dict, List, Optional

from .models import MemoryAtom, AtomType, DecayType, AtomStatus

from src.logger import get_logger

log = get_logger("long_term_memory")


_FALLBACK_SYSTEM_PROMPT = _i18n_t("long_term_memory_025adcec36", """你是一个记忆整理助手。把对话整理成「角色本人」的回忆，从以下对话中提取重要信息，整理为记忆原子。

## 视角规则（最重要）
- 记忆的主人是对话中的 assistant（角色本人），所有内容都用第一人称「我」书写。
- 「我」只能指角色本人，绝不能指用户；提到用户时用对方的昵称或称呼，
  不要用「用户」「对方」作叙述主语，也不要用「助手」「AI」「机器人」指代自己。
- summary 与 key_facts 都必须能自然地接在「我记得……」后面；不要写成第三方旁白。

每个记忆原子包含以下字段：
{
  "summary": "以「我」（角色本人）的第一人称总结的对话回顾",
  "topics": ["主题标签1", "主题标签2"],
  "key_facts": ["用「我」的视角陈述的关键事实（需包含具体信息）"],
  "sentiment": "positive|neutral|negative",
  "importance": 8
}

- summary: 简洁完整的第一人称摘要
- topics: 相关主题标签列表，最多5个
- key_facts: 关键事实列表，最多5个
- sentiment: 对话的整体情感基调
- importance: 重要性 1-10

输出 JSON 数组。只提取真正有价值的信息。""")


# Keyword tables for the rule-based extractor. They are matched against what
# the user actually wrote (``kw in text``), never rendered, so they must not
# follow the UI language -- hence the ``# i18n: keep`` pragma and the bilingual
# word lists.
_KEYWORDS = {  # i18n: keep
    "classify": {
        AtomType.PREFERENCE: (
            "喜欢", "不喜欢", "爱", "讨厌", "想要", "希望", "愿意", "觉得",
            "偏好", "习惯", "常用", "经常",
            "like", "love", "prefer", "enjoy", "hate", "want", "wish",
            "favourite", "favorite",
        ),
        AtomType.EMOTION: (
            "开心", "难过", "生气", "焦虑", "累", "烦", "高兴", "伤心",
            "感动", "担心", "兴奋", "紧张", "失望", "满足", "沮丧",
            "happy", "sad", "angry", "anxious", "tired", "upset", "excited",
            "nervous", "disappointed", "satisfied", "frustrated", "worried",
        ),
        AtomType.PLANNED: (
            "打算", "计划", "准备", "明天", "下周", "以后", "约定", "答应",
            "安排", "将会", "决定", "预订", "预约", "报名", "参加",
            "plan", "planned", "will ", "going to", "decided", "agreed",
            "booked", "appointment", "schedule", "tomorrow", "next week",
        ),
        AtomType.RELATIONAL: (
            "朋友", "同事", "家人", "妈妈", "爸爸", "同学", "老板", "老师",
            "女朋友", "男朋友", "亲戚", "室友", "邻居",
            "friend", "colleague", "family", "mom", "mum", "dad", "mother",
            "father", "classmate", "boss", "teacher", "girlfriend",
            "boyfriend", "relative", "roommate", "neighbour", "neighbor",
        ),
        AtomType.FACTUAL: (
            "住", "在", "是", "工作", "学", "有", "叫", "今年", "岁",
            "live", "lives", "working", "work at", "study", "studies",
            "years old", "called", "name is",
        ),
    },
    "important": (
        "重要", "关键", "必须", "一定", "千万", "绝对", "非常", "特别",
        "important", "key", "must", "definitely", "absolutely", "critical",
        "especially",
    ),
}

def _normalise_messages(messages: Any) -> List[Dict[str, str]]:
    """把 dict / Message 对象 / 字符串混合的列表统一为 [{role, content}]。"""
    result: List[Dict[str, str]] = []
    for m in messages or []:
        if isinstance(m, dict):
            role = str(m.get("role", "user"))
            content = m.get("content")
        else:
            role = str(getattr(m, "role", "user"))
            content = getattr(m, "content", None)
        if isinstance(content, list):
            # 多模态 content：拼接其中的文本片段
            parts = [
                p.get("text", "") for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            ]
            content = " ".join(p for p in parts if p)
        if content:
            result.append({"role": role, "content": str(content)})
    return result


class MemoryProcessor:
    def __init__(self, summary_client: Any = None,
                 system_prompt: Optional[str] = None,
                 temperature: float = 0.5,
                 max_tokens: int = 4096,
                 debug: bool = False):
        self._summary = summary_client
        self._system_prompt = system_prompt or _FALLBACK_SYSTEM_PROMPT
        self._temperature = temperature
        self._max_tokens = max_tokens
        self.debug = debug

    def set_system_prompt(self, system_prompt: Optional[str]) -> None:
        """Update the extraction prompt (used when a persona prompt changes)."""
        self._system_prompt = system_prompt or _FALLBACK_SYSTEM_PROMPT

    @staticmethod
    def format_messages(messages: Any) -> str:
        lines = []
        for m in _normalise_messages(messages):
            lines.append(f"[{m['role']}]: {m['content']}")
        return "\n".join(lines)

    def extract_from_conversation(self, messages: Any) -> List[MemoryAtom]:
        conversation_text = self.format_messages(messages)
        if not conversation_text.strip():
            return []

        if self._summary is not None:
            atoms = self._extract_via_llm(conversation_text)
        else:
            atoms = self._extract_via_rules(conversation_text)

        valid: List[MemoryAtom] = []
        for atom in atoms:
            if not atom.content or len(atom.content) < 5:
                continue
            atom.importance = max(1.0, min(10.0, float(atom.importance)))
            valid.append(atom)
        return valid

    # ------------------------------------------------------------------- llm

    def _extract_via_llm(self, text: str) -> List[MemoryAtom]:
        try:
            resp = self._summary.summarize(
                self._system_prompt,
                text,
                temperature=self._temperature,
                max_tokens=self._max_tokens,
            )
            return self._parse_llm_response(resp or "")
        except Exception as exc:
            if self.debug:
                log.error(_i18n_t("long_term_memory_44817cc587", "LLM 抽取失败: {0}", (exc)))
            return self._extract_via_rules(text)

    def _parse_llm_response(self, content: str) -> List[MemoryAtom]:
        try:
            cleaned = content.strip()
            if "```json" in cleaned:
                cleaned = cleaned.split("```json", 1)[1].split("```", 1)[0]
            elif "```" in cleaned:
                cleaned = cleaned.split("```", 1)[1].split("```", 1)[0]
            match = re.search(r"\[[\s\S]*\]", cleaned)
            if match:
                cleaned = match.group(0)
            data = json.loads(cleaned)
            if isinstance(data, dict):
                data = data.get("memory_items", data.get("atoms", [data]))
            if not isinstance(data, list):
                return []
            atoms = [self._dict_to_atom(item) for item in data if isinstance(item, dict)]
            return [a for a in atoms if a.content]
        except (json.JSONDecodeError, ValueError) as exc:
            if self.debug:
                log.error(_i18n_t("long_term_memory_a55fd41b2d", "JSON 解析失败: {0}", (exc)))
            return []

    def _dict_to_atom(self, d: Dict[str, Any]) -> MemoryAtom:
        content = str(d.get("summary", d.get("content", ""))).strip()
        topics = d.get("topics", []) if isinstance(d.get("topics"), list) else []
        key_facts = d.get("key_facts", []) if isinstance(d.get("key_facts"), list) else []
        sentiment = d.get("sentiment", "")

        atom_type = AtomType.UNKNOWN
        raw_type = d.get("atom_type", d.get("type", ""))
        if raw_type:
            try:
                atom_type = AtomType(raw_type)
            except ValueError:
                pass
        if atom_type == AtomType.UNKNOWN:
            atom_type = self._infer_atom_type(content, topics, key_facts, sentiment)

        importance = max(1.0, min(10.0, float(d.get("importance", 5))))

        tags = d.get("tags", [])
        if not (isinstance(tags, list) and tags):
            tags = topics

        metadata: Dict[str, Any] = {}
        if topics:
            metadata["topics"] = [str(t) for t in topics]
        if key_facts:
            metadata["key_facts"] = [str(f) for f in key_facts]
        if sentiment:
            metadata["sentiment"] = str(sentiment)
        if tags:
            metadata["tags"] = [str(t) for t in tags]

        return MemoryAtom(
            content=content,
            atom_type=atom_type,
            importance=importance,
            decay_type=DecayType.LINEAR,
            status=AtomStatus.ACTIVE,
            source="llm_extract",
            metadata=metadata,
        )

    def _infer_atom_type(self, content: str, topics: List[str],
                         key_facts: List[str], sentiment: str = "") -> AtomType:
        combined = content + " " + " ".join(map(str, topics)) + " " + " ".join(map(str, key_facts))

        if sentiment and sentiment != "neutral":
            return AtomType.EMOTION

        classify = _KEYWORDS["classify"]
        plan_keywords = classify[AtomType.PLANNED]
        pref_keywords = classify[AtomType.PREFERENCE]
        rel_keywords = classify[AtomType.RELATIONAL]
        emotion_keywords = classify[AtomType.EMOTION]

        if any(kw in combined for kw in plan_keywords):
            return AtomType.PLANNED
        if any(kw in combined for kw in pref_keywords):
            return AtomType.PREFERENCE
        if any(kw in combined for kw in rel_keywords):
            return AtomType.RELATIONAL
        if any(kw in combined for kw in emotion_keywords):
            return AtomType.EMOTION
        return AtomType.EPISODIC

    # ------------------------------------------------------------------ rule

    def _extract_via_rules(self, text: str) -> List[MemoryAtom]:
        atoms: List[MemoryAtom] = []
        for sent in re.split(r"[。！？\n]+", text):
            sent = sent.strip()
            if len(sent) < 10:
                continue
            atom_type = self._classify_sentence(sent)
            atoms.append(MemoryAtom(
                content=sent,
                atom_type=atom_type,
                importance=self._estimate_importance(sent, atom_type),
                source="rule_extract",
            ))
        return atoms

    def _classify_sentence(self, text: str) -> AtomType:
        keywords = _KEYWORDS["classify"]
        for atype, words in keywords.items():
            if any(w in text for w in words):
                return atype
        return AtomType.EPISODIC

    def _estimate_importance(self, text: str, atom_type: AtomType) -> float:
        high = _KEYWORDS["important"]
        if any(w in text for w in high):
            return 7.0
        base = {
            AtomType.FACTUAL: 6, AtomType.RELATIONAL: 6,
            AtomType.PREFERENCE: 5, AtomType.PLANNED: 5,
            AtomType.EMOTION: 4, AtomType.EPISODIC: 3,
            AtomType.UNKNOWN: 3,
        }
        return float(base.get(atom_type, 3))

    # ------------------------------------------------------------- keywords

    def extract_keywords(self, text: str) -> List[str]:
        """分词回退方案（jieba 不可用时退化为空白切分）。"""
        try:
            import jieba
        except ImportError:
            return [t.strip() for t in re.split(r"[\s,，。!！?？;；]+", text or "")
                    if len(t.strip()) >= 2][:10]

        stopwords = {"的", "了", "在", "是", "我", "有", "和", "就", "不", "人",
                     "都", "一", "一个", "上", "也", "很", "到", "说", "要", "去",
                     "你", "会", "着", "没有", "看", "好", "自己", "这"}
        keywords: List[str] = []
        for w in jieba.lcut(text or ""):
            w = w.strip()
            if len(w) >= 2 and w not in stopwords:
                keywords.append(w)
        return keywords[:10]
