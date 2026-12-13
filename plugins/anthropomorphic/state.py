"""Per-chat state for the anthropomorphic planner.

The dynamic reply gate and idle backoff are adapted from MaiBot's
``src/maisaka/turn_trigger`` package. MaiBot decides *when* a batch of messages
is worth running through its Planner; Chiyuki has a debounce + reply decision
step instead, so the same ideas are attached here as a cheap pre-gate before
the LLM decision call.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("anthropomorphic")

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from math import exp, log1p
from typing import Deque, Dict, List, Optional, Sequence, Set, Tuple

REPLY_WINDOW_SECONDS = 3600.0
FORCED_TURN_EXPECTED_REPLIES = 0.91
MIN_WINDOW_SCORE_COUNT = 20
VIRTUAL_ROUND_SECONDS = 40.0
MAX_COUNTED_MESSAGE_IDS = 2000
RECENT_PRESENCE_WINDOW_SECONDS = 300.0
MAX_PENDING_COUNT = 20

# Fitted weights from MaiBot's scripts/explore_reply_necessity.py. The feature
# set is deliberately cheap: every value is available from the adapter's
# recent-message ring buffer and the current pending batch.
_INTERCEPT = -1.2005
_WEIGHT_MENTION_BOT = 1.5852
_WEIGHT_AT_OTHER = -1.1157
_WEIGHT_QUESTION_MARK = 0.4807
_WEIGHT_PLACEHOLDER_ONLY = -1.0281
_WEIGHT_RECENT_SELF_RATIO = 2.6525
_WEIGHT_RECENT_MESSAGE_COUNT = -0.0367
_WEIGHT_LOG_SECONDS_SINCE_BOT = 0.0571
_WEIGHT_PENDING_COUNT = 0.1012

MEDIA_PLACEHOLDER_PREFIXES = (
    _i18n_t("anthropomorphic_32add5a797", "[表情包"), _i18n_t("anthropomorphic_3e8509a939", "[图片"), _i18n_t("anthropomorphic_7a2e30ca05", "[消息类型]"), "[CQ:image", _i18n_t("anthropomorphic_ed34ea7f16", "[语音"), _i18n_t("anthropomorphic_dab7e76ad6", "[文件]"), _i18n_t("anthropomorphic_1c944d8c30", "[卡片"),
)

_STATIC_KEEP_RATIO_THRESHOLDS: Tuple[Tuple[float, float], ...] = (
    (0.0, 1.0),
    (0.1, 0.605),
    (0.2, 0.482),
    (0.3, 0.430),
    (0.4, 0.376),
    (0.5, 0.336),
    (0.6, 0.313),
    (0.7, 0.290),
    (0.8, 0.250),
    (0.9, 0.206),
    (1.0, 0.0),
)


def _static_threshold(keep_ratio: float) -> float:
    for (low_ratio, low_threshold), (high_ratio, high_threshold) in zip(
        _STATIC_KEEP_RATIO_THRESHOLDS, _STATIC_KEEP_RATIO_THRESHOLDS[1:]
    ):
        if keep_ratio <= high_ratio:
            progress = (keep_ratio - low_ratio) / (high_ratio - low_ratio)
            return low_threshold + (high_threshold - low_threshold) * progress
    return 0.0


@dataclass(frozen=True)
class ReplyLikelihoodInput:
    mention_bot: bool
    at_other: bool
    has_question_mark: bool
    placeholder_only: bool
    recent_self_ratio: float
    recent_message_count: int
    seconds_since_bot_message: float
    pending_count: int


def estimate_reply_probability(inp: ReplyLikelihoodInput) -> float:
    logit = (
        _INTERCEPT
        + _WEIGHT_MENTION_BOT * float(inp.mention_bot)
        + _WEIGHT_AT_OTHER * float(inp.at_other)
        + _WEIGHT_QUESTION_MARK * float(inp.has_question_mark)
        + _WEIGHT_PLACEHOLDER_ONLY * float(inp.placeholder_only)
        + _WEIGHT_RECENT_SELF_RATIO * min(1.0, max(0.0, inp.recent_self_ratio))
        + _WEIGHT_RECENT_MESSAGE_COUNT * max(0, inp.recent_message_count)
        + _WEIGHT_LOG_SECONDS_SINCE_BOT * log1p(max(0.0, inp.seconds_since_bot_message))
        + _WEIGHT_PENDING_COUNT * min(MAX_PENDING_COUNT, max(0, inp.pending_count))
    )
    return 1.0 / (1.0 + exp(-logit))


@dataclass(frozen=True)
class DynamicGateDecision:
    should_trigger: bool
    probability: float
    threshold: float
    expected_replies: float
    target_replies: float
    actual_replies: int
    keep_ratio: float

    @property
    def detail(self) -> str:
        return (
            f"概率={self.probability:.2f} 阈值={self.threshold:.2f} "
            f"预计={self.expected_replies:.1f} 目标={self.target_replies:.1f} "
            f"已回复={self.actual_replies} 保留={self.keep_ratio:.2f}"
        )


class DynamicReplyGate:
    """Compare expected replies with actual replies in a sliding window."""

    def __init__(self, window_seconds: float = REPLY_WINDOW_SECONDS):
        self._window_seconds = max(60.0, float(window_seconds or REPLY_WINDOW_SECONDS))
        self._proactive_scores: Deque[Tuple[float, float]] = deque()
        self._forced_expectations: Deque[Tuple[float, float]] = deque()
        self._reply_times: Deque[float] = deque()
        self._counted_message_ids: Set[str] = set()
        self._counted_message_order: Deque[str] = deque()
        self._open_round_started_at: Optional[float] = None

    def take_uncounted_message_ids(self, message_ids: Sequence[str]) -> List[str]:
        new_ids: List[str] = []
        for message_id in message_ids:
            if not message_id or message_id in self._counted_message_ids:
                continue
            new_ids.append(str(message_id))
            self._counted_message_ids.add(str(message_id))
            self._counted_message_order.append(str(message_id))
        while len(self._counted_message_order) > MAX_COUNTED_MESSAGE_IDS:
            self._counted_message_ids.discard(self._counted_message_order.popleft())
        return new_ids

    def is_round_open(self, now: float) -> bool:
        return (
            self._open_round_started_at is not None
            and now - self._open_round_started_at < VIRTUAL_ROUND_SECONDS
        )

    def record_proactive_demand(self, probability: float, now: float) -> None:
        probability = min(1.0, max(0.0, float(probability)))
        if self.is_round_open(now) and self._proactive_scores:
            round_started_at, _ = self._proactive_scores[-1]
            self._proactive_scores[-1] = (round_started_at, probability)
            return
        self._open_round_started_at = now
        self._proactive_scores.append((now, probability))

    def close_round(self) -> None:
        self._open_round_started_at = None

    def record_forced_turn(self, now: float) -> None:
        self.close_round()
        self._forced_expectations.append((now, FORCED_TURN_EXPECTED_REPLIES))

    def record_reply(self, now: float) -> None:
        self._reply_times.append(float(now))

    def _prune(self, now: float) -> None:
        expire_before = now - self._window_seconds
        for timed_values in (self._proactive_scores, self._forced_expectations):
            while timed_values and timed_values[0][0] < expire_before:
                timed_values.popleft()
        while self._reply_times and self._reply_times[0] < expire_before:
            self._reply_times.popleft()

    def evaluate(self, probability: float, frequency: float, now: float) -> DynamicGateDecision:
        self._prune(now)
        proactive_scores = [score for _, score in self._proactive_scores]
        expected_proactive = sum(proactive_scores)
        expected_forced = sum(value for _, value in self._forced_expectations)
        expected_total = expected_proactive + expected_forced
        actual_replies = len(self._reply_times)

        normalized_frequency = min(1.0, max(0.0, float(frequency)))
        target_replies = normalized_frequency * expected_total

        if normalized_frequency >= 1.0:
            keep_ratio = 1.0
        elif expected_proactive <= 0:
            keep_ratio = normalized_frequency
        else:
            feedforward_ratio = (target_replies - expected_forced) / expected_proactive
            feedback_factor = min(
                1.0,
                max(0.0, 1.0 + (target_replies - actual_replies) / max(1.0, target_replies)),
            )
            keep_ratio = min(1.0, max(0.0, feedforward_ratio * feedback_factor))

        threshold = self._resolve_threshold(proactive_scores, expected_proactive, keep_ratio)
        return DynamicGateDecision(
            should_trigger=probability >= threshold,
            probability=probability,
            threshold=threshold,
            expected_replies=expected_total,
            target_replies=target_replies,
            actual_replies=actual_replies,
            keep_ratio=keep_ratio,
        )

    @staticmethod
    def _resolve_threshold(
        proactive_scores: Sequence[float], expected_proactive: float, keep_ratio: float
    ) -> float:
        if keep_ratio >= 1.0:
            return 0.0
        if keep_ratio <= 0.0:
            return 1.0
        if len(proactive_scores) < MIN_WINDOW_SCORE_COUNT:
            return _static_threshold(keep_ratio)

        budget = keep_ratio * expected_proactive
        accumulated = 0.0
        for score in sorted(proactive_scores, reverse=True):
            accumulated += score
            if accumulated >= budget:
                return score
        return 0.0


class IdleBackoff:
    """Exponential backoff after consecutive silent decisions.

    Chiyuki has no explicit ``wait``/``cycle`` concept, so every skip is
    treated as one idle cycle. A direct @, a private message, or a large burst
    bypasses the backoff.
    """

    def __init__(self, cfg: Optional[Dict[str, object]] = None):
        cfg = cfg or {}
        self.enabled = bool(cfg.get("enabled", True))
        self.base_seconds = max(0.0, float(cfg.get("base_seconds", 15.0) or 0.0))
        self.cap_seconds = max(0.0, float(cfg.get("cap_seconds", 300.0) or 0.0))
        self.start_count = max(1, int(cfg.get("start_count", 2) or 2))
        self.bypass_pending_count = max(0, int(cfg.get("bypass_pending_count", 6) or 0))
        self._count = 0
        self._until = 0.0

    def _delay(self) -> float:
        if not self.enabled or self.base_seconds <= 0 or self.cap_seconds <= 0:
            return 0.0
        if self._count < self.start_count:
            return 0.0
        exponent = max(0, self._count - self.start_count)
        return min(self.cap_seconds, self.base_seconds * (2 ** exponent))

    def active(self, now: float, pending_count: int = 0) -> bool:
        if not self.enabled:
            return False
        if self.bypass_pending_count and pending_count >= self.bypass_pending_count:
            return False
        return now < self._until

    def record_no_action(self, now: float) -> None:
        if not self.enabled:
            return
        self._count += 1
        delay = self._delay()
        self._until = now + delay if delay > 0 else 0.0

    def reset(self) -> None:
        self._count = 0
        self._until = 0.0

    @property
    def consecutive_skips(self) -> int:
        return self._count


@dataclass
class ChatState:
    gate: DynamicReplyGate
    backoff: IdleBackoff
    last_activity: float = field(default_factory=time.time)
    last_self_reply: float = 0.0
    last_message_at: float = 0.0
    decisions: int = 0
    skips: int = 0
    replies: int = 0

    def note_messages(self, now: Optional[float] = None) -> None:
        now = now or time.time()
        self.last_activity = now
        self.last_message_at = now

    def note_decision(self, replied: bool, now: Optional[float] = None) -> None:
        now = now or time.time()
        self.decisions += 1
        self.gate.close_round()
        if replied:
            self.replies += 1
            self.last_self_reply = now
            self.backoff.reset()
        else:
            self.skips += 1
            self.backoff.record_no_action(now)


class StateStore:
    def __init__(self, gate_window_seconds: float = REPLY_WINDOW_SECONDS,
                 backoff_cfg: Optional[Dict[str, object]] = None):
        self._lock = threading.RLock()
        self._states: Dict[str, ChatState] = {}
        self._gate_window_seconds = float(gate_window_seconds or REPLY_WINDOW_SECONDS)
        self._backoff_cfg = dict(backoff_cfg or {})

    def get(self, key: str) -> ChatState:
        with self._lock:
            state = self._states.get(key)
            if state is None:
                state = ChatState(
                    gate=DynamicReplyGate(self._gate_window_seconds),
                    backoff=IdleBackoff(self._backoff_cfg),
                )
                self._states[key] = state
            return state

    def reconfigure(self, gate_window_seconds: float,
                    backoff_cfg: Optional[Dict[str, object]] = None) -> None:
        with self._lock:
            self._gate_window_seconds = float(gate_window_seconds or REPLY_WINDOW_SECONDS)
            self._backoff_cfg = dict(backoff_cfg or {})
            for state in self._states.values():
                state.gate = DynamicReplyGate(self._gate_window_seconds)
                state.backoff = IdleBackoff(self._backoff_cfg)

    def snapshot(self) -> Dict[str, Dict[str, object]]:
        with self._lock:
            return {
                key: {
                    "decisions": state.decisions,
                    "skips": state.skips,
                    "replies": state.replies,
                    "consecutive_skips": state.backoff.consecutive_skips,
                    "last_self_reply": state.last_self_reply,
                }
                for key, state in self._states.items()
            }

    def clear(self) -> None:
        with self._lock:
            self._states.clear()
