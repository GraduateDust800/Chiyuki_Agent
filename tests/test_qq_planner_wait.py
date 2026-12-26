"""Planner ``action: "wait"`` (hold a batch, then re-judge or stay silent).

The planner still returns one JSON verdict, but the verdict now has three
possible actions instead of two:

* ``reply`` / ``skip`` keep their old meaning;
* ``wait`` means "the conversation looks unfinished — hold this batch for
  ``wait_seconds``".  A new inbound message cancels the timer and the normal
  debounce pipeline judges the new burst (the held messages stay in the recent
  history).  When the timer fires the planner is asked once more and may start
  the conversation on its own or decide to stay silent.

These tests pin the config clamps, the JSON parsing, the prompt rules, and the
adapter timer/cancellation behaviour without touching real models.

Run with::

    python -m unittest tests.test_qq_planner_wait -v
"""
from __future__ import annotations

import asyncio
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plugins.qq_adapter.decider import ReplyDecision, ReplyDecider  # noqa: E402
from plugins.qq_adapter.waiting import (  # noqa: E402
    DEFAULT_WAIT_CONFIG,
    budget_text,
    coerce_wait_seconds,
    followup_note,
    format_wait_seconds,
    normalize_wait_config,
    wait_state_at,
)


class FakeSummary:
    def __init__(self, reply: str = '{"action": "skip"}'):
        self.reply = reply
        self.calls: list = []

    def summarize(self, system_prompt, user_prompt, temperature=None,
                  max_tokens=None, **kwargs):
        self.calls.append({
            "system": system_prompt, "user": user_prompt,
            "temperature": temperature, "max_tokens": max_tokens, "extra": kwargs,
        })
        return self.reply


class WaitConfigTest(unittest.TestCase):
    def test_code_default_is_off(self):
        cfg = normalize_wait_config(None)
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["default_seconds"], 30.0)
        self.assertTrue(DEFAULT_WAIT_CONFIG["replan"])
        # Consecutive waits are allowed, but both caps exist.
        self.assertEqual(cfg["max_rounds"], 3)
        self.assertEqual(cfg["max_total_seconds"], 180.0)
        self.assertEqual(cfg["reset_seconds"], 300.0)

    def test_budget_values_are_clamped(self):
        cfg = normalize_wait_config({
            "max_total_seconds": -10, "reset_seconds": -1,
            "min_seconds": 10,
        })
        self.assertEqual(cfg["max_total_seconds"], 0.0)
        self.assertEqual(cfg["reset_seconds"], 0.0)
        cfg = normalize_wait_config({"min_seconds": 10, "max_total_seconds": 3})
        # A cap below one wait would make waiting impossible.
        self.assertEqual(cfg["max_total_seconds"], 10.0)

    def test_stale_streak_is_forgotten(self):
        cfg = normalize_wait_config({"max_rounds": 2, "reset_seconds": 100})
        state = {"rounds": 2, "seconds": 60.0, "updated": 1000.0}
        self.assertEqual(wait_state_at(state, cfg, 1040.0)["rounds"], 2)
        self.assertEqual(wait_state_at(state, cfg, 1200.0)["rounds"], 0)
        self.assertEqual(wait_state_at(state, cfg, 1200.0)["seconds"], 0.0)

    def test_bool_shorthand(self):
        self.assertTrue(normalize_wait_config(True)["enabled"])

    def test_invalid_values_fall_back(self):
        cfg = normalize_wait_config({"enabled": "yes", "default_seconds": "x",
                                     "max_rounds": -5})
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["default_seconds"], 30.0)
        self.assertEqual(cfg["max_rounds"], 1)

    def test_default_is_clamped_into_range(self):
        cfg = normalize_wait_config({
            "enabled": True, "min_seconds": 10, "max_seconds": 20,
            "default_seconds": 999,
        })
        self.assertEqual(cfg["default_seconds"], 20.0)
        self.assertEqual(cfg["max_seconds"], 20.0)

    def test_coerce_wait_seconds(self):
        cfg = normalize_wait_config({"enabled": True})
        self.assertEqual(coerce_wait_seconds(None, cfg), 30.0)
        self.assertEqual(coerce_wait_seconds(1, cfg), 5.0)
        self.assertEqual(coerce_wait_seconds(999, cfg), 120.0)
        self.assertEqual(coerce_wait_seconds(45, cfg), 45.0)
        self.assertEqual(coerce_wait_seconds(-3, cfg), 30.0)

    def test_format_and_note(self):
        self.assertEqual(format_wait_seconds(30), "30秒")
        self.assertEqual(format_wait_seconds(90), "1分30秒")
        note = followup_note("继续问", 30, 1)
        self.assertIn("等待", note)
        self.assertIn("继续问", note)

    def test_followup_note_shows_the_budget(self):
        cfg = normalize_wait_config({"enabled": True, "max_rounds": 3,
                                     "max_total_seconds": 180})
        note = followup_note("继续问", 30, 2, cfg, 60)
        self.assertIn("第 2 轮", note)
        self.assertIn("最多 3 轮", note)
        self.assertIn("累计不超过 3分钟", note)
        self.assertIn("已累计 1分钟", note)
        self.assertEqual(budget_text(cfg), "最多 3 轮、累计不超过 3分钟")


class ReplyDecisionTest(unittest.TestCase):
    def test_action_derived_from_reply(self):
        self.assertEqual(ReplyDecision(reply=True).action, "reply")
        self.assertEqual(ReplyDecision(reply=False).action, "skip")

    def test_wait_implies_silence_now(self):
        decision = ReplyDecision(reply=True, action="wait", wait_seconds=30)
        self.assertFalse(decision.reply)
        self.assertEqual(decision.action, "wait")
        self.assertEqual(decision.wait_seconds, 30.0)

    def test_unknown_action_falls_back(self):
        self.assertEqual(ReplyDecision(reply=False, action="dance").action, "skip")
        self.assertEqual(ReplyDecision(reply=True, action="dance").action, "reply")


class DeciderWaitParseTest(unittest.TestCase):
    def _decider(self, verdict: str, wait=None):
        client = FakeSummary(verdict)
        decider = ReplyDecider(
            client,
            {"enabled": True, "system_prompt": "SYS",
             "wait": {"enabled": True} if wait is None else wait},
        )
        return decider, client

    def test_parses_wait_and_prompt_offers_it(self):
        decider, client = self._decider(
            '{"action": "wait", "wait_seconds": 45, "reply_after_wait": false, '
            '"direction": "继续追问", "reason": "话没说完"}')
        decision = decider.decide([], [], "QQ群")
        self.assertEqual(decision.action, "wait")
        self.assertFalse(decision.reply)
        self.assertEqual(decision.wait_seconds, 45.0)
        self.assertFalse(decision.reply_after_wait)
        self.assertEqual(decision.direction, "继续追问")
        # Still one plain summarise call: no OpenAI tool definitions.
        self.assertEqual(client.calls[0]["extra"], {})
        user = client.calls[0]["user"]
        system = client.calls[0]["system"]
        self.assertIn('"action": "reply|skip|wait"', system)
        self.assertIn("wait_seconds", system)
        self.assertIn("等待期间一旦有新消息", user)
        # Consecutive waits are allowed, but the prompt states the cap.
        self.assertIn("连续 wait 是允许的", user)
        self.assertIn("最多 3 轮", user)

    def test_wait_seconds_default_and_clamp(self):
        decider, _ = self._decider('{"action": "wait"}')
        self.assertEqual(decider.decide([], [], "QQ群").wait_seconds, 30.0)

        decider, _ = self._decider('{"action": "wait", "wait_seconds": 9999}')
        self.assertEqual(decider.decide([], [], "QQ群").wait_seconds, 120.0)

    def test_wait_is_skip_when_disabled(self):
        decider, client = self._decider(
            '{"action": "wait", "wait_seconds": 30}', wait={"enabled": False})
        decision = decider.decide([], [], "QQ群")
        self.assertEqual(decision.action, "skip")
        self.assertFalse(decision.reply)
        self.assertNotIn("wait_seconds", client.calls[0]["user"])

    def test_legacy_verdicts_still_work(self):
        decider, _ = self._decider('{"reply": true, "direction": "接话"}')
        decision = decider.decide([], [], "QQ群")
        self.assertEqual(decision.action, "reply")
        self.assertTrue(decision.reply)

        decider, _ = self._decider('{"reply": false}')
        decision = decider.decide([], [], "QQ群")
        self.assertEqual(decision.action, "skip")

    def test_string_false_is_false(self):
        decider, _ = self._decider('{"reply": "false"}')
        self.assertFalse(decider.decide([], [], "QQ群").reply)


def _message(key: str = "group:1", name: str = "成员"):
    return SimpleNamespace(key=key, name=name, display_name=name,
                           user_id="10001", message_type="group",
                           group_id="1", group_name="群", message_id="10",
                           system=False)


class AdapterWaitTest(unittest.IsolatedAsyncioTestCase):
    def _adapter(self, wait=None, **extra):
        from plugins.qq_adapter.adapter import QQAdapter

        adapter = QQAdapter.__new__(QQAdapter)
        adapter._lock = threading.RLock()
        adapter._wait_tasks = {}
        adapter._turn_notes = {}
        adapter._pending = {}
        adapter._gen = {}
        adapter._tasks = {}
        adapter._turn_active = {}
        adapter._turn_locks = {}
        adapter._trigger = {"history_context_size": 20}
        adapter._decision_cfg = {"wait": wait or {"enabled": True}}
        adapter._profile_planner = lambda key: (None, {})
        adapter._dbg = lambda *a, **k: None
        adapter._silence = SimpleNamespace(is_silent=lambda key: False)
        adapter._record_silent = lambda msg: None
        for name, value in extra.items():
            setattr(adapter, name, value)
        return adapter

    async def test_timer_fires_and_clears_itself(self):
        adapter = self._adapter({
            "enabled": True, "default_seconds": 5,
            "min_seconds": 0.01, "max_seconds": 1,
        })
        fired = asyncio.Event()
        seen = {}

        async def resume(key, pending, prior, round_no, absorbed=False):
            seen["round"] = round_no
            seen["absorbed"] = absorbed
            fired.set()

        adapter._resume_after_wait = resume
        decision = ReplyDecision(reply=False, action="wait", wait_seconds=1)
        pending = [_message()]
        self.assertTrue(adapter._schedule_wait("group:1", pending, decision, 1))
        self.assertIn("group:1", adapter._wait_tasks)
        await asyncio.wait_for(fired.wait(), 2)
        await asyncio.sleep(0)
        self.assertEqual(seen["round"], 1)
        self.assertFalse(seen["absorbed"])
        self.assertNotIn("group:1", adapter._wait_tasks)

    async def test_new_message_cancels_the_wait(self):
        adapter = self._adapter({
            "enabled": True, "default_seconds": 5,
            "min_seconds": 0.05, "max_seconds": 1,
        })
        fired = asyncio.Event()

        async def resume(*args, **kwargs):
            fired.set()

        adapter._resume_after_wait = resume
        decision = ReplyDecision(reply=False, action="wait", wait_seconds=1)
        self.assertTrue(adapter._schedule_wait(
            "group:1", [_message()], decision, 1))
        adapter._cancel_wait("group:1", "新消息")
        await asyncio.sleep(0.15)
        self.assertFalse(fired.is_set())
        self.assertNotIn("group:1", adapter._wait_tasks)

    async def test_changed_context_aborts_the_wait(self):
        adapter = self._adapter({
            "enabled": True, "default_seconds": 5,
            "min_seconds": 0.02, "max_seconds": 1,
        })
        fired = asyncio.Event()

        async def resume(*args, **kwargs):
            fired.set()

        adapter._resume_after_wait = resume
        decision = ReplyDecision(reply=False, action="wait", wait_seconds=1)
        self.assertTrue(adapter._schedule_wait(
            "group:1", [_message()], decision, 1))
        # New message / /clear bumps the generation while the timer sleeps.
        adapter._gen["group:1"] = 1
        await asyncio.sleep(0.1)
        self.assertFalse(fired.is_set())

    async def test_max_rounds_is_enforced(self):
        adapter = self._adapter({
            "enabled": True, "default_seconds": 5,
            "min_seconds": 0.01, "max_seconds": 1, "max_rounds": 2,
        })
        decision = ReplyDecision(reply=False, action="wait", wait_seconds=1)
        pending = [_message()]
        self.assertTrue(adapter._schedule_wait("group:1", pending, decision, 2))
        adapter._cancel_wait("group:1")
        self.assertFalse(adapter._schedule_wait("group:1", pending, decision, 3))

    async def test_consecutive_waits_survive_cancellation(self):
        """wait -> new message -> wait keeps counting towards max_rounds."""
        adapter = self._adapter({
            "enabled": True, "default_seconds": 5,
            "min_seconds": 0.01, "max_seconds": 1, "max_rounds": 2,
        })
        decision = ReplyDecision(reply=False, action="wait", wait_seconds=1)
        pending = [_message()]
        self.assertTrue(adapter._schedule_wait("group:1", pending, decision))
        adapter._cancel_wait("group:1", "新消息")
        # The cancellation did not end the streak: this is round 2.
        self.assertTrue(adapter._schedule_wait("group:1", pending, decision))
        self.assertEqual(adapter._wait_streaks["group:1"]["rounds"], 2)
        adapter._cancel_wait("group:1", "新消息")
        self.assertFalse(adapter._schedule_wait("group:1", pending, decision))

    async def test_total_seconds_cap_shortens_then_refuses(self):
        adapter = self._adapter({
            "enabled": True, "default_seconds": 30,
            "min_seconds": 1, "max_seconds": 60,
            "max_rounds": 10, "max_total_seconds": 20,
        })
        decision = ReplyDecision(reply=False, action="wait", wait_seconds=30)
        pending = [_message()]
        self.assertTrue(adapter._schedule_wait("group:1", pending, decision))
        # 30s request, only 20s of budget left -> shortened to 20s.
        self.assertAlmostEqual(
            adapter._wait_streaks["group:1"]["seconds"], 20.0, places=3)
        adapter._cancel_wait("group:1", "新消息")
        self.assertFalse(adapter._schedule_wait("group:1", pending, decision))

    async def test_terminal_verdict_resets_the_streak(self):
        adapter = self._adapter({
            "enabled": True, "default_seconds": 5,
            "min_seconds": 0.01, "max_seconds": 1, "max_rounds": 2,
        })
        decision = ReplyDecision(reply=False, action="wait", wait_seconds=1)
        pending = [_message()]
        self.assertTrue(adapter._schedule_wait("group:1", pending, decision))
        adapter._cancel_wait("group:1", "新消息")
        adapter._reset_wait_streak("group:1")
        self.assertNotIn("group:1", adapter._wait_streaks)
        # A fresh streak starts at round 1 again.
        self.assertTrue(adapter._schedule_wait("group:1", pending, decision))
        self.assertEqual(adapter._wait_streaks["group:1"]["rounds"], 1)
        adapter._cancel_wait("group:1")

    async def test_disabled_wait_is_not_scheduled(self):
        adapter = self._adapter({"enabled": False})
        decision = ReplyDecision(reply=False, action="wait", wait_seconds=30)
        self.assertFalse(adapter._schedule_wait("group:1", [_message()], decision))

    async def test_late_messages_are_absorbed(self):
        adapter = self._adapter({
            "enabled": True, "default_seconds": 5,
            "min_seconds": 0.01, "max_seconds": 1,
        })
        fired = asyncio.Event()
        seen = {}

        async def resume(key, pending, prior, round_no, absorbed=False):
            seen["count"] = len(pending)
            seen["absorbed"] = absorbed
            fired.set()

        adapter._resume_after_wait = resume
        adapter._pending["group:1"] = [_message(name="补一句")]
        decision = ReplyDecision(reply=False, action="wait", wait_seconds=1)
        self.assertTrue(adapter._schedule_wait(
            "group:1", [_message()], decision, 1))
        await asyncio.wait_for(fired.wait(), 2)
        self.assertEqual(seen["count"], 2)
        self.assertTrue(seen["absorbed"])
        self.assertNotIn("group:1", adapter._pending)

    async def test_turn_note_reaches_planner(self):
        adapter = self._adapter()
        adapter._turn_notes["group:1"] = "WAIT-NOTE"
        note = adapter._decide_note(_message(), False, False)
        self.assertIn("WAIT-NOTE", note)

    async def test_voice_batch_tells_planner_it_is_a_transcript(self):
        """A "[语音：…]" marker is real speech, not an unreadable placeholder."""
        adapter = self._adapter()
        voice = _message()
        voice.parsed = SimpleNamespace(records=[{"ref": "https://x/voice.amr"}])
        note = adapter._decide_note(voice, False, False, pending=[voice])
        self.assertIn("语音自动转写", note)
        # A text-only batch must not carry the voice hint.
        plain = adapter._decide_note(_message(), False, False)
        self.assertNotIn("语音自动转写", plain)

    async def _resume_adapter(self, decision, wait=None, **stubs):
        adapter = self._adapter(wait or {"enabled": True, "replan": True})
        seen = {}

        async def fake_decide(key, pending):
            seen["note"] = adapter._turn_notes.get(key)
            return decision

        adapter._decide = fake_decide
        adapter._apply_reply_hooks = lambda key, pending, d: d
        adapter._apply_reply_probability = lambda key, pending, d: d
        adapter.is_silent = lambda key: False

        async def prep_images(key, pending):
            return [], ""

        async def prep_voices(key, pending):
            return 0

        adapter._prepare_images = prep_images
        adapter._prepare_voices = prep_voices

        delivered = {}

        async def deliver(key, pending, d, images, hint, proactive=False):
            delivered["proactive"] = proactive
            delivered["direction"] = d.direction

        adapter._deliver_reply = deliver
        records = []
        adapter._record_decision = (
            lambda pending, should, reason, meta: records.append(
                (should, reason, meta)))
        for name, value in stubs.items():
            setattr(adapter, name, value)
        return adapter, seen, delivered, records

    async def test_replan_can_start_the_conversation(self):
        adapter, seen, delivered, _ = await self._resume_adapter(
            ReplyDecision(reply=True, action="reply", direction="接着问"))
        prior = ReplyDecision(reply=False, action="wait", wait_seconds=30,
                              direction="原本想说")
        await adapter._resume_after_wait(
            "group:1", [_message()], prior, 1, absorbed=False)
        self.assertIn("等待", seen["note"])
        self.assertTrue(delivered["proactive"])
        self.assertEqual(delivered["direction"], "接着问")
        self.assertNotIn("group:1", adapter._turn_notes)

    async def test_replan_wait_again_uses_next_round(self):
        adapter, _, _, _ = await self._resume_adapter(
            ReplyDecision(reply=False, action="wait", wait_seconds=10))
        rounds = []

        def schedule(key, pending, decision, round_no=1):
            rounds.append(round_no)
            return True

        adapter._schedule_wait = schedule
        prior = ReplyDecision(reply=False, action="wait", wait_seconds=30)
        await adapter._resume_after_wait("group:1", [_message()], prior, 1)
        self.assertEqual(rounds, [2])

    async def test_replan_can_stay_silent(self):
        adapter, _, delivered, _ = await self._resume_adapter(
            ReplyDecision(reply=False, action="skip"))
        prior = ReplyDecision(reply=False, action="wait", wait_seconds=30)
        await adapter._resume_after_wait("group:1", [_message()], prior, 1)
        self.assertEqual(delivered, {})

    async def test_replan_false_honours_reply_after_wait(self):
        adapter, _, delivered, _ = await self._resume_adapter(
            ReplyDecision(reply=False, action="skip"),
            wait={"enabled": True, "replan": False})
        prior = ReplyDecision(reply=False, action="wait", wait_seconds=30,
                              direction="想说", reply_after_wait=True)
        await adapter._resume_after_wait("group:1", [_message()], prior, 1)
        self.assertTrue(delivered["proactive"])
        self.assertEqual(delivered["direction"], "想说")

    async def test_replan_false_can_skip(self):
        adapter, _, delivered, records = await self._resume_adapter(
            ReplyDecision(reply=False, action="skip"),
            wait={"enabled": True, "replan": False})
        prior = ReplyDecision(reply=False, action="wait", wait_seconds=30,
                              reply_after_wait=False)
        await adapter._resume_after_wait("group:1", [_message()], prior, 1)
        self.assertEqual(delivered, {})
        self.assertTrue(records)
        self.assertFalse(records[0][0])


class HookActionTest(unittest.TestCase):
    def _adapter(self, hook):
        from plugins.qq_adapter.adapter import QQAdapter

        adapter = QQAdapter.__new__(QQAdapter)
        adapter._lock = threading.RLock()
        adapter._hook_manager = hook
        adapter._self_ids = set()
        adapter._record_decision = lambda *a, **k: None
        return adapter

    def test_explicit_reply_false_vetoes_a_wait(self):
        class Hook:
            def has(self, name):
                return True

            def emit(self, name, **kwargs):
                return [{"reply": False, "reason": "冷处理"}]

        adapter = self._adapter(Hook())
        base = ReplyDecision(reply=False, action="wait", wait_seconds=30)
        merged = adapter._apply_reply_hooks("group:1", [_message()], base)
        self.assertEqual(merged.action, "skip")
        self.assertFalse(merged.reply)

    def test_explicit_reply_true_cancels_the_wait(self):
        class Hook:
            def has(self, name):
                return True

            def emit(self, name, **kwargs):
                return [{"reply": True, "direction": "直接说"}]

        adapter = self._adapter(Hook())
        base = ReplyDecision(reply=False, action="wait", wait_seconds=30)
        merged = adapter._apply_reply_hooks("group:1", [_message()], base)
        self.assertEqual(merged.action, "reply")
        self.assertTrue(merged.reply)

    def test_direction_only_keeps_the_wait(self):
        class Hook:
            def has(self, name):
                return True

            def emit(self, name, **kwargs):
                return [{"direction": "换个说法"}]

        adapter = self._adapter(Hook())
        base = ReplyDecision(reply=False, action="wait", wait_seconds=30,
                             direction="原方向")
        merged = adapter._apply_reply_hooks("group:1", [_message()], base)
        self.assertEqual(merged.action, "wait")
        self.assertEqual(merged.direction, "换个说法")


if __name__ == "__main__":
    unittest.main()
