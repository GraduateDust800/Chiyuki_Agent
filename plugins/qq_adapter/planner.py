"""Reply-necessity planner gate, ported from MaiBot's scoring rules.

The gate decides whether an incoming group message is worth a reply. It is a
cheap heuristic (no model call) that mirrors MaiBot's ``reply_necessity``
module: strong relevance (at/mention/private/focus) plus content signals
(questions, requests, opinions, long text) minus a presence penalty when the
bot has been talking too much recently, scaled by a reply-frequency factor.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

import re
from dataclasses import dataclass, field
from math import log1p
from time import time
from typing import List, Optional, Sequence

REPLY_NECESSITY_TRIGGER_SCORE = 80
PRESSURE_STANDARD_SCORE = 50
PRESSURE_MAX_SCORE = 100
PRESSURE_FULL_RATIO = 5.0
IDLE_PRESSURE_BONUS = 15
RECENT_SELF_RATIO_FREE = 0.25
RECENT_SELF_RATIO_FULL = 0.60
RECENT_SELF_PENALTY_MAX = 25

DIRECT_REQUEST_TERMS = (_i18n_t("qq_adapter_120012ed00", "帮我"), _i18n_t("qq_adapter_f8a0039f92", "帮忙"), _i18n_t("qq_adapter_58850aa276", "能不能"), _i18n_t("qq_adapter_15c8cc2bae", "可以吗"), _i18n_t("qq_adapter_ade590a0a7", "要不要"))
WEAK_REQUEST_TERMS = (_i18n_t("qq_adapter_d6e5de1933", "需要"), _i18n_t("qq_adapter_d876195d7e", "求"), _i18n_t("qq_adapter_2217d0e5fe", "看看"), _i18n_t("qq_adapter_70f4ee3293", "试试"))
QUESTION_TERMS = (_i18n_t("qq_adapter_6f409884bb", "怎么"), _i18n_t("qq_adapter_5f39cd7e7a", "如何"), _i18n_t("qq_adapter_c98bd1e6b6", "为什么"), _i18n_t("qq_adapter_ba439c896c", "有没有"))
OPINION_TERMS = (_i18n_t("qq_adapter_1f07b6282a", "你觉得"), _i18n_t("qq_adapter_e38463a1f5", "你认为"), _i18n_t("qq_adapter_7db631ea5c", "咋看"), _i18n_t("qq_adapter_65702dc611", "有什么建议"))
SHORT_REACTIONS = {"哈哈", "哈哈哈", "草", "笑死", "好", "嗯", "啊", "哦", "6", "666", "？", "?"}
IGNORED_TEXT_PREFIXES = (_i18n_t("qq_adapter_625bc73d8c", "【合并转发消息:"), _i18n_t("qq_adapter_4f622a639d", "[图片]"), _i18n_t("qq_adapter_2128b71dae", "[表情]"), _i18n_t("qq_adapter_074ae3bd52", "[表情包]"), _i18n_t("qq_adapter_dab7e76ad6", "[文件]"), _i18n_t("qq_adapter_de4af49d4d", "[语音]"), _i18n_t("qq_adapter_37cd7df0d0", "[视频]"), _i18n_t("qq_adapter_4f7b7ad755", "[卡片消息]"))
OTHER_ASSISTANT_ADDRESSEE_PATTERN = re.compile(
    r"^(?:DeepSeek|ChatGPT|Grok|豆包|千问|元宝|通义|Kimi|Claude|小爱|天猫精灵)[，,、\s]"
)


@dataclass(frozen=True)
class ReplyNecessityInput:
    texts: Sequence[str]
    pending_count: int
    trigger_threshold: int = REPLY_NECESSITY_TRIGGER_SCORE
    has_at: bool = False
    has_mention: bool = False
    is_group_chat: bool = True
    focus_active: bool = False
    recent_self_replies: int = 0
    recent_window_messages: int = 0
    effective_frequency: float = 1.0
    idle_seconds: float = 0.0
    idle_reached_average: bool = False


@dataclass(frozen=True)
class ReplyNecessityScore:
    score: int
    detail: str
    pressure_score: int


def strip_reply_necessity_noise(text: str) -> str:
    normalized = " ".join((text or "").split()).strip()
    if not normalized or normalized.startswith("@all"):
        return ""
    if normalized.startswith("[回复") and "【合并转发消息:" in normalized:
        return ""
    if normalized.startswith(IGNORED_TEXT_PREFIXES):
        return ""
    normalized = re.sub(r"\[CQ:reply[^\]]*\]\s*", "", normalized)
    normalized = re.sub(r"^\[回复\]\s*", "", normalized)
    normalized = re.sub(r"^\[回复了.+?的消息: .+?\]\s*", "", normalized)
    normalized = re.sub(r"@<[^>]+>|@\d+", "", normalized).strip()
    return normalized.strip()


def is_short_reaction_batch(texts: Sequence[str]) -> bool:
    normalized = [" ".join(t.split()).strip() for t in texts if t and t.strip()]
    if not normalized:
        return True
    if any(len(t) > 8 for t in normalized):
        return False
    return all(t in SHORT_REACTIONS for t in normalized)


def has_question(text: str) -> bool:
    if not text:
        return False
    if re.fullmatch(r"[？?！!~～…\s]+[\w\u4e00-\u9fff]{1,4}[？?！!~～…\s]+", text):
        return False
    if any(term in text for term in QUESTION_TERMS):
        return True
    if re.search(r"(?<![这那没])什么", text):
        return True
    if re.search(r"[吗呢](?:[？?。！!~～…]*$)", text) and 4 <= len(text) <= 80:
        return True
    return bool(re.search(r"[？?](?:$|[。！!~～…])", text) and 4 <= len(text) <= 120)


def _request_reason(text: str, *, is_direct_context: bool) -> str:
    if not is_direct_context and OTHER_ASSISTANT_ADDRESSEE_PATTERN.search(text):
        return ""
    direct_hits = [t for t in DIRECT_REQUEST_TERMS if t in text]
    if not direct_hits:
        if is_direct_context:
            weak = [t for t in WEAK_REQUEST_TERMS if t in text]
            return "/".join(weak)
        return ""
    return "/".join(direct_hits)


def _opinion_reason(text: str, *, is_direct_context: bool) -> str:
    if "不怎么看" in text:
        return ""
    if not is_direct_context:
        return ""
    hits = [t for t in OPINION_TERMS if t in text]
    if hits:
        return "/".join(hits)
    if re.search(r"(?:你|千雪).{0,6}怎么看|怎么看.{0,6}(?:你|千雪)", text):
        return _i18n_t("qq_adapter_f5dc271236", "怎么看")
    return ""


def _score_content(cleaned_texts: Sequence[str], combined: str, *, is_direct_context: bool) -> tuple[int, List[str]]:
    score = 0
    reasons: List[str] = []
    if any(has_question(t) for t in cleaned_texts):
        score += 15
        reasons.append(_i18n_t("qq_adapter_2fb49eec39", "问题"))
    request = _request_reason(combined, is_direct_context=is_direct_context)
    if request:
        score += 20
        reasons.append(_i18n_t("qq_adapter_1c70144b61", "请求:{0}", (request)))
    opinion = _opinion_reason(combined, is_direct_context=is_direct_context)
    if opinion:
        score += 20
        reasons.append(_i18n_t("qq_adapter_6a59964105", "征询:{0}", (opinion)))
    length = len(combined)
    if length >= 40:
        score += 5
        reasons.append(_i18n_t("qq_adapter_a7bab8d8aa", "长文本"))
    if length >= 120:
        score += 10
        reasons.append(_i18n_t("qq_adapter_63efb185d7", "较长文本"))
    if is_short_reaction_batch(cleaned_texts):
        score -= 25
        reasons.append(_i18n_t("qq_adapter_f8672b4181", "短反应"))
    return score, reasons


def _pressure_score(pending_count: int, threshold: int, idle_reached_average: bool) -> int:
    threshold = max(1, threshold)
    ratio = max(0.0, pending_count / threshold)
    if ratio <= 1.0:
        score = int(round(PRESSURE_STANDARD_SCORE * ratio * ratio))
        if idle_reached_average:
            score += IDLE_PRESSURE_BONUS
        return min(PRESSURE_STANDARD_SCORE, score)
    overflow_ratio = ratio - 1.0
    full = PRESSURE_FULL_RATIO - 1.0
    factor = min(1.0, log1p(overflow_ratio) / log1p(full))
    score = PRESSURE_STANDARD_SCORE + int(round((PRESSURE_MAX_SCORE - PRESSURE_STANDARD_SCORE) * factor))
    return min(PRESSURE_MAX_SCORE, score)


def _presence_penalty(recent_self_replies: int, recent_window_messages: int) -> int:
    if recent_self_replies <= 0 or recent_window_messages <= 0:
        return 0
    ratio = min(1.0, recent_self_replies / recent_window_messages)
    if ratio <= RECENT_SELF_RATIO_FREE:
        return 0
    span = RECENT_SELF_RATIO_FULL - RECENT_SELF_RATIO_FREE
    progress = min(1.0, (ratio - RECENT_SELF_RATIO_FREE) / span)
    return int(round(RECENT_SELF_PENALTY_MAX * progress))


def score_reply_necessity(inp: ReplyNecessityInput) -> ReplyNecessityScore:
    threshold = max(1, inp.trigger_threshold)
    if inp.has_at:
        relevance, reason = 100, "@"
    elif inp.has_mention:
        relevance, reason = 80, _i18n_t("qq_adapter_9f7ab435be", "提及")
    elif not inp.is_group_chat:
        relevance, reason = 40, _i18n_t("qq_adapter_3adfdbe76d", "私聊")
    elif inp.focus_active:
        relevance, reason = 40, "focus"
    else:
        relevance, reason = 0, _i18n_t("qq_adapter_7cda072d45", "普通")

    is_direct = relevance > 0
    cleaned = [strip_reply_necessity_noise(t) for t in inp.texts]
    cleaned = [t for t in cleaned if t]
    combined = "\n".join(cleaned)
    content_score, content_reasons = _score_content(cleaned, combined, is_direct_context=is_direct)

    pressure = _pressure_score(inp.pending_count, threshold, inp.idle_reached_average)
    penalty = _presence_penalty(inp.recent_self_replies, inp.recent_window_messages)
    raw = relevance + content_score + pressure - penalty
    frequency = min(1.0, max(0.0, inp.effective_frequency))
    factor = 0.5 + 0.5 * frequency
    final = max(0, int(round(raw * factor)))

    parts = [_i18n_t("qq_adapter_f1aaed8620", "最终={0}", (final)), _i18n_t("qq_adapter_55c202c21e", "原始={0}", (raw))]
    if relevance:
        parts.append(_i18n_t("qq_adapter_71e479695d", "强相关={0}({1})", (relevance), (reason)))
    if content_score:
        parts.append(_i18n_t("qq_adapter_635117f8cd", "内容={0}({1})", (content_score), (','.join(content_reasons))))
    if penalty:
        parts.append(_i18n_t("qq_adapter_5db1eb3e66", "存在感=-{0}({1}/{2})", (penalty), (inp.recent_self_replies), (inp.recent_window_messages)))
    parts.append(f"倍率={factor:.2f}")
    return ReplyNecessityScore(score=final, detail=" ".join(parts), pressure_score=pressure)


@dataclass
class ChatGateState:
    """Per-chat rolling state used to feed the scorer."""

    window_seconds: float = 300.0
    recent_self_replies: int = 0
    recent_window_messages: int = 0
    last_activity: float = field(default_factory=time)
    _self_timestamps: List[float] = field(default_factory=list)
    _msg_timestamps: List[float] = field(default_factory=list)
    _intervals: List[float] = field(default_factory=list)
    _last_msg_ts: Optional[float] = None

    def _trim(self, now: float) -> None:
        cutoff = now - self.window_seconds
        self._self_timestamps = [t for t in self._self_timestamps if t >= cutoff]
        self._msg_timestamps = [t for t in self._msg_timestamps if t >= cutoff]
        self.recent_self_replies = len(self._self_timestamps)
        self.recent_window_messages = len(self._msg_timestamps)

    def record_message(self, now: Optional[float] = None) -> None:
        now = now or time()
        if self._last_msg_ts is not None:
            self._intervals.append(now - self._last_msg_ts)
            self._intervals = self._intervals[-50:]
        self._last_msg_ts = now
        self._msg_timestamps.append(now)
        self.last_activity = now
        self._trim(now)

    def record_self_reply(self, now: Optional[float] = None) -> None:
        now = now or time()
        self._self_timestamps.append(now)
        self._msg_timestamps.append(now)
        self.last_activity = now
        self._trim(now)

    def idle_seconds(self, now: Optional[float] = None) -> float:
        now = now or time()
        return max(0.0, now - self.last_activity)

    def average_interval(self) -> float:
        if not self._intervals:
            return 30.0
        return sum(self._intervals) / len(self._intervals)

    def idle_reached_average(self, now: Optional[float] = None) -> bool:
        return self.idle_seconds(now) >= self.average_interval()

    def snapshot_counts(self) -> tuple[int, int]:
        self._trim(time())
        return self.recent_self_replies, self.recent_window_messages
