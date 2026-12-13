"""Human-like reply planner for the QQ adapter.

The adapter already has two gates:

* ``plugins/qq_adapter/planner.py`` - a deterministic reply-necessity score;
* ``plugins/qq_adapter/decider.py`` - an optional LLM decision model.

This module sits in front of both. It adds MaiBot-style dynamic triggering
(reply likelihood + a sliding-window reply budget + idle backoff) and then
delegates the final verdict to the LLM decider. The adapter is patched only
while this plugin is loaded, so disabling the plugin restores the original
pipeline exactly.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("anthropomorphic")

import asyncio
import time
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from src.logger import get_logger

from .state import (
    MEDIA_PLACEHOLDER_PREFIXES,
    RECENT_PRESENCE_WINDOW_SECONDS,
    ReplyLikelihoodInput,
    estimate_reply_probability,
)
from .style import choose_alternate_style, decorate_direction

if TYPE_CHECKING:
    from .runtime import AnthropomorphicRuntime

log = get_logger("anthropomorphic.planner")


def _pending_texts(pending: List[Any]) -> List[str]:
    return [str(getattr(getattr(m, "parsed", None), "text", "") or "").strip()
            for m in pending]


def _is_placeholder_only(texts: List[str]) -> bool:
    meaningful = [t for t in texts if t]
    if not meaningful:
        return True
    return all(t.startswith(MEDIA_PLACEHOLDER_PREFIXES) for t in meaningful)


class HumanPlanner:
    def __init__(self, runtime: "AnthropomorphicRuntime"):
        self.runtime = runtime

    def _frequency(self, adapter: Any, key: str, trigger: Dict[str, Any]) -> float:
        planner_cfg = self.runtime.config.get("planner", {}) or {}
        gate_cfg = planner_cfg.get("gate", {}) or {}
        value = gate_cfg.get("frequency", 0.9)
        # Only a per-profile planner override should outrank this plugin's
        # config. The adapter's global trigger config always carries a default
        # frequency, so using the merged trigger here would make the plugin's
        # own gate setting impossible to change.
        try:
            profile = adapter.sessions.profile_for(key)
            override = getattr(profile, "planner", None) if profile is not None else None
            override_trigger = (override or {}).get("trigger") if isinstance(override, dict) else None
            necessity = (override_trigger or {}).get("reply_necessity") if isinstance(override_trigger, dict) else None
            if isinstance(necessity, dict) and "default_frequency" in necessity:
                value = necessity.get("default_frequency", value)
        except Exception:
            pass
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return 0.9

    def _features(self, adapter: Any, key: str, pending: List[Any],
                  has_at: bool, has_mention: bool, now: float) -> ReplyLikelihoodInput:
        try:
            with adapter._lock:  # type: ignore[attr-defined]
                recent = list(adapter._recent.get(key, []))  # type: ignore[attr-defined]
        except Exception:
            recent = []

        window = [
            entry for entry in recent
            if now - float(getattr(entry, "timestamp", now) or now) <= RECENT_PRESENCE_WINDOW_SECONDS
        ]
        self_count = sum(1 for entry in window if getattr(entry, "is_self", False))
        message_count = len(window)
        self_ratio = self_count / message_count if message_count else 0.0
        last_self = max(
            (float(getattr(entry, "timestamp", 0.0) or 0.0)
             for entry in window if getattr(entry, "is_self", False)),
            default=0.0,
        )
        seconds_since_self = now - last_self if last_self else 3600.0

        texts = _pending_texts(pending)
        at_other = not has_at and any(
            bool(getattr(getattr(m, "parsed", None), "at_ids", None)) for m in pending
        )
        has_question = any("?" in t or "？" in t for t in texts)

        return ReplyLikelihoodInput(
            mention_bot=bool(has_at or has_mention),
            at_other=at_other,
            has_question_mark=has_question,
            placeholder_only=_is_placeholder_only(texts),
            recent_self_ratio=self_ratio,
            recent_message_count=message_count,
            seconds_since_bot_message=max(0.0, seconds_since_self),
            pending_count=len(pending),
        )

    def _note(self, adapter: Any, first: Any, has_at: bool, has_mention: bool,
              alternate_style: Optional[str]) -> str:
        base = ""
        try:
            base = adapter._decide_note(first, has_at=has_at, has_mention=has_mention)  # type: ignore[attr-defined]
        except Exception:
            pass
        style = self.runtime.style_block(alternate_style)
        lines = [base.strip(), style.strip()] if base else [style.strip()]
        return "\n".join(line for line in lines if line)

    async def decide(self, adapter: Any, key: str, pending: List[Any],
                     original: Any) -> Any:
        if not pending:
            return await original(adapter, key, pending)
        if not self.runtime.is_active_for(adapter, key):
            return await original(adapter, key, pending)

        from qq_adapter.decider import ReplyDecision

        planner_cfg = self.runtime.config.get("planner", {}) or {}
        if not bool(planner_cfg.get("enabled", True)):
            return await original(adapter, key, pending)

        first = pending[-1]
        is_group = str(getattr(first, "message_type", "group")) == "group"
        try:
            trigger = adapter._effective_trigger(key)  # type: ignore[attr-defined]
        except Exception:
            trigger = getattr(adapter, "_trigger", {}) or {}
        try:
            wake_words = adapter._wake_words_for(trigger)  # type: ignore[attr-defined]
        except Exception:
            wake_words = getattr(adapter, "_wake_words", []) or []

        self_ids = getattr(adapter, "_self_ids", set()) or set()
        has_at = any(
            m.parsed.is_at(self_id)
            for m in pending for self_id in self_ids
            if getattr(m, "parsed", None) is not None
        )
        texts = _pending_texts(pending)
        has_mention = any(
            w and w in text.lower() for w in wake_words for text in texts
        )

        # Hard gates from qq_adapter's own config. Keeping these here means the
        # plugin obeys the same access/trigger semantics as before.
        if not is_group and not bool(trigger.get("respond_to_private", True)):
            return self._skip(adapter, pending, _i18n_t("anthropomorphic_3b78a18e41", "私聊已关闭"), source="trigger")
        if (is_group and bool(trigger.get("require_trigger_in_group", False))
                and not (has_at or has_mention)):
            return self._skip(adapter, pending, _i18n_t("anthropomorphic_6c51ae633a", "群聊未唤醒"), source="trigger")

        state = self.runtime.state.get(key)
        state.note_messages()

        force_at = bool(planner_cfg.get("force_at", True)) and has_at
        force_private = (not is_group) and bool(planner_cfg.get("force_private", True))
        forced = force_at or force_private

        gate_cfg = planner_cfg.get("gate", {}) or {}
        gate_enabled = bool(gate_cfg.get("enabled", True))
        frequency = self._frequency(adapter, key, trigger)

        probability = 0.0
        gate_detail = ""
        if gate_enabled and not forced:
            features = self._features(adapter, key, pending, has_at, has_mention, time.time())
            probability = estimate_reply_probability(features)
            now = time.time()
            state.gate.record_proactive_demand(probability, now)
            decision = state.gate.evaluate(probability, frequency, now)
            gate_detail = decision.detail
            min_probability = float(gate_cfg.get("min_probability", 0.0) or 0.0)
            if probability < min_probability:
                return self._skip(
                    adapter, pending, f"低于概率下限({probability:.2f})",
                    source="human-gate",
                    meta={"score": round(probability * 100), "threshold": round(min_probability * 100),
                          "detail": gate_detail},
                )
            if not decision.should_trigger and bool(gate_cfg.get("skip_below_threshold", True)):
                return self._skip(
                    adapter, pending, f"动态门控跳过({probability:.2f})",
                    source="human-gate",
                    meta={"score": round(probability * 100), "threshold": round(decision.threshold * 100),
                          "detail": gate_detail},
                )
        elif forced and gate_enabled:
            # Record forced turns so the window's expected reply count stays
            # honest, exactly like MaiBot's @ bypass path.
            state.gate.record_forced_turn(time.time())

        if state.backoff.active(time.time(), len(pending)) and not forced:
            return self._skip(
                adapter, pending,
                _i18n_t("anthropomorphic_52a4316829", "空闲退避({0})", (state.backoff.consecutive_skips)),
                source="human-backoff",
            )

        alternate = choose_alternate_style(self.runtime.config, self.runtime.rng)
        use_llm = bool(planner_cfg.get("use_llm", True))
        if use_llm:
            decider = self.runtime.decider_for(adapter, key)
            if decider is not None:
                decision = await self._llm_decide(
                    adapter, key, pending, decider, has_at, has_mention, alternate,
                )
                if decision is not None:
                    # A wait is neither a reply nor a permanent skip; counting
                    # it as a skip would push the chat into idle backoff just
                    # for giving the conversation a few seconds to continue.
                    if getattr(decision, "action", "") != "wait":
                        state.note_decision(bool(decision.reply))
                    return decision
                log.debug(_i18n_t("anthropomorphic_014590d409", "拟人 planner 未返回有效决策，回退规则判断: %s"), key)

        should, reason, meta = adapter._decide_reply(pending, trigger, wake_words)  # type: ignore[attr-defined]
        if should:
            meta = dict(meta or {})
            meta.setdefault("source", "score")
            adapter._record_decision(pending, True, reason, meta)  # type: ignore[attr-defined]
            state.note_decision(True)
            return ReplyDecision(reply=True, source="score", reason=reason,
                                 direction=self._fallback_direction(alternate))
        adapter._record_decision(pending, False, reason, meta)  # type: ignore[attr-defined]
        state.note_decision(False)
        return ReplyDecision(reply=False, source="score", reason=reason)

    async def _llm_decide(self, adapter: Any, key: str, pending: List[Any],
                          decider: Any, has_at: bool, has_mention: bool,
                          alternate_style: Optional[str]) -> Any:
        from qq_adapter.decider import ReplyDecision

        first = pending[-1]
        with adapter._lock:  # type: ignore[attr-defined]
            recent = list(adapter._recent.get(key, []))[-decider.history_size:]  # type: ignore[attr-defined]
        records = []
        for entry in recent:
            try:
                text = adapter._annotate(entry.text, entry.seq)  # type: ignore[attr-defined]
                quoted = adapter._render_quoted(entry.quoted)  # type: ignore[attr-defined]
            except Exception:
                text, quoted = str(getattr(entry, "text", "") or ""), ""
            if quoted:
                text = _i18n_t("anthropomorphic_c10491c91b", "{0}（引用消息：{1}）", (text), (quoted)) if text else _i18n_t("anthropomorphic_03a435eb48", "（引用消息：{0}）", (quoted))
            records.append({
                "message_id": getattr(entry, "message_id", ""),
                "name": getattr(entry, "name", ""),
                "user_id": getattr(entry, "user_id", ""),
                "text": text,
                "is_self": bool(getattr(entry, "is_self", False)),
                "system": bool(getattr(entry, "system", False)),
            })
        messages = []
        for message in pending:
            try:
                text = adapter._message_text_for_model(message)  # type: ignore[attr-defined]
            except Exception:
                text = str(getattr(getattr(message, "parsed", None), "text", "") or "")
            messages.append({
                "message_id": getattr(message, "message_id", ""),
                "name": getattr(message, "display_name", getattr(message, "sender_name", "")),
                "user_id": getattr(message, "user_id", ""),
                "text": text,
                "system": bool(getattr(message, "system", False)),
            })

        if str(getattr(first, "message_type", "group")) == "group":
            group_name = str(getattr(first, "group_name", "") or "")
            group_id = str(getattr(first, "group_id", "") or "")
            label = _i18n_t("anthropomorphic_bfedb49fd0", "QQ群「{0}」({1})", (group_name), (group_id)) if group_name else _i18n_t("anthropomorphic_5ed9531a98", "QQ群 {0}", (group_id))
        else:
            label = (
                _i18n_t("anthropomorphic_ee333b81cf", "QQ私聊「{0}」({1})", (getattr(first, 'display_name', '')), (getattr(first, 'user_id', '')))
            )
        note = self._note(adapter, first, has_at, has_mention, alternate_style)

        # Read-only capability list (same builder as the adapter's planner).
        # Legacy adapters without it simply get no catalogue.
        tool_catalog = ""
        getter = getattr(adapter, "_planner_tool_catalog", None)
        if callable(getter):
            try:
                tool_catalog = getter(key, decider) or ""
            except Exception:
                tool_catalog = ""

        loop = asyncio.get_running_loop()
        try:
            decision = await loop.run_in_executor(
                None, decider.decide, records, messages, label, note, tool_catalog
            )
        except Exception as exc:
            log.exception(_i18n_t("anthropomorphic_b67fe3e235", "拟人 planner 调用失败: %s"), exc)
            return None
        if decision is None:
            return None
        if not isinstance(decision, ReplyDecision):
            return None

        decision.direction = decorate_direction(
            decision.direction, self.runtime.config, alternate_style
        )
        try:
            adapter._record_llm_decision(pending, decision)  # type: ignore[attr-defined]
        except Exception:
            pass
        return decision

    def _fallback_direction(self, alternate_style: Optional[str]) -> str:
        return decorate_direction(_i18n_t("anthropomorphic_6cc676a282", "自然接话，简短回复。"), self.runtime.config, alternate_style)

    def _skip(self, adapter: Any, pending: List[Any], reason: str,
              source: str = "human-gate", meta: Optional[Dict[str, Any]] = None) -> Any:
        from qq_adapter.decider import ReplyDecision

        first = pending[-1]
        data = dict(meta or {})
        data.setdefault("source", source)
        data.setdefault("detail", reason)
        try:
            adapter._record_decision(pending, False, reason, data)  # type: ignore[attr-defined]
        except Exception:
            pass
        try:
            key = str(getattr(first, "key", "") or "")
            self.runtime.state.get(key).note_decision(False)
        except Exception:
            pass
        return ReplyDecision(reply=False, source=source, reason=reason)
