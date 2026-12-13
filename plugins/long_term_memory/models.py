"""记忆原子模型：类型 / 重要性 / 衰减 / 生命周期。

移植自另一个桌宠的 ``memory/models.py``，并额外保留 Chiyuki 的多会话
``scope`` / ``person`` 字段（QQ 群、私聊），以便不同会话隔离记忆。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional


class AtomType(str, Enum):
    EPISODIC = "episodic"       # 具体事件/经历
    FACTUAL = "factual"         # 客观事实
    RELATIONAL = "relational"   # 人际关系
    PREFERENCE = "preference"   # 用户偏好
    PLANNED = "planned"         # 计划/约定
    EMOTION = "emotion"         # 情绪状态
    UNKNOWN = "unknown"


class DecayType(str, Enum):
    LINEAR = "linear"
    EXPONENTIAL = "exponential"
    STEP = "step"


class AtomStatus(str, Enum):
    ACTIVE = "active"
    WEAK = "weak"
    FORGOTTEN = "forgotten"


TTL_MAP: Dict[AtomType, Optional[int]] = {
    AtomType.EMOTION: 86400 * 3,
    AtomType.EPISODIC: 86400 * 30,
    AtomType.PLANNED: None,
    AtomType.PREFERENCE: None,
    AtomType.RELATIONAL: None,
    AtomType.FACTUAL: None,
    AtomType.UNKNOWN: 86400 * 7,
}


DEFAULT_IMPORTANCE_MAP: Dict[AtomType, int] = {
    AtomType.FACTUAL: 7,
    AtomType.RELATIONAL: 6,
    AtomType.PREFERENCE: 6,
    AtomType.PLANNED: 5,
    AtomType.EMOTION: 4,
    AtomType.EPISODIC: 4,
    AtomType.UNKNOWN: 3,
}


def compute_ttl(atom_type: AtomType, importance: int) -> Optional[int]:
    base = TTL_MAP.get(atom_type)
    if base is None:
        return None
    return int(base * (importance / 5.0))


def compute_decayed_importance(
    importance: float,
    created_at: float,
    decay_type: DecayType,
    ttl: Optional[int],
    now: float,
) -> float:
    if ttl is None:
        return importance
    age = now - created_at
    if age <= 0:
        return importance
    ratio = age / ttl
    if ratio >= 1.0:
        return 0.0
    if decay_type == DecayType.LINEAR:
        return importance * (1.0 - ratio)
    elif decay_type == DecayType.EXPONENTIAL:
        return importance * (2.0 ** (-ratio * 3))
    elif decay_type == DecayType.STEP:
        if ratio > 0.75:
            return importance * 0.1
        elif ratio > 0.5:
            return importance * 0.3
        elif ratio > 0.25:
            return importance * 0.6
        return importance
    return importance


@dataclass
class MemoryAtom:
    content: str
    atom_type: AtomType = AtomType.UNKNOWN
    importance: float = 5.0
    decay_type: DecayType = DecayType.LINEAR
    status: AtomStatus = AtomStatus.ACTIVE
    created_at: float = 0.0
    accessed_at: float = 0.0
    ttl: Optional[int] = None
    source: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    embedding: Optional[List[float]] = None
    scope: str = "global"
    person: str = ""

    atom_id: str = ""

    def __post_init__(self):
        if not self.created_at:
            self.created_at = datetime.now().timestamp()
        if not self.accessed_at:
            self.accessed_at = self.created_at
        if self.ttl is None and self.atom_type != AtomType.UNKNOWN:
            self.ttl = compute_ttl(self.atom_type, int(self.importance))

    @property
    def effective_importance(self) -> float:
        return compute_decayed_importance(
            self.importance, self.created_at,
            self.decay_type, self.ttl,
            datetime.now().timestamp(),
        )

    @property
    def topics(self) -> List[str]:
        return self.metadata.get("topics", self.metadata.get("tags", []))

    @property
    def key_facts(self) -> List[str]:
        return self.metadata.get("key_facts", [])

    @property
    def sentiment(self) -> str:
        return self.metadata.get("sentiment", "")

    @property
    def tags(self) -> List[str]:
        return self.metadata.get("tags", self.metadata.get("topics", []))

    @property
    def is_expired(self) -> bool:
        if self.ttl is None:
            return False
        return (datetime.now().timestamp() - self.created_at) > self.ttl

    def to_dict(self) -> Dict[str, Any]:
        return {
            "atom_id": self.atom_id,
            "content": self.content,
            "atom_type": self.atom_type.value,
            "importance": self.importance,
            "decay_type": self.decay_type.value,
            "status": self.status.value,
            "created_at": self.created_at,
            "accessed_at": self.accessed_at,
            "ttl": self.ttl,
            "source": self.source,
            "scope": self.scope,
            "person": self.person,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any], embedding: Optional[List[float]] = None) -> "MemoryAtom":
        return cls(
            atom_id=d.get("atom_id", ""),
            content=d.get("content", ""),
            atom_type=AtomType(d.get("atom_type", "unknown")),
            importance=d.get("importance", 5.0),
            decay_type=DecayType(d.get("decay_type", "linear")),
            status=AtomStatus(d.get("status", "active")),
            created_at=d.get("created_at", 0.0),
            accessed_at=d.get("accessed_at", 0.0),
            ttl=d.get("ttl"),
            source=d.get("source", ""),
            metadata=d.get("metadata", {}),
            embedding=embedding,
            scope=d.get("scope", "global"),
            person=d.get("person", ""),
        )
