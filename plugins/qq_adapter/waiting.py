"""Wait/backoff policy for the QQ reply planner.

The LLM planner normally answers either "reply" or "skip".  Sometimes the
right answer is neither: the conversation is obviously incomplete (somebody
said "let me tell you something…" and stopped, a sentence was split across
messages), so speaking now would interrupt and staying silent forever would
drop the thread.

For those cases the planner may return ``action: "wait"``.  The adapter then
holds the batch for a bounded number of seconds:

* a new inbound message cancels the wait immediately — the normal debounce
  pipeline judges the new burst, with the held messages already in the recent
  history;
* when the timer fires with no new message, the planner is asked once more
  (``replan``).  It may now start the conversation on its own (``reply`` with a
  direction) or give up (``skip``).  With ``replan: false`` the ``wait``
  verdict's ``reply_after_wait`` flag is honoured instead, which saves one
  planner call;
* consecutive waits are allowed -- the planner may wait again after a timeout
  *and* after a new message cancelled the previous wait -- but each streak is
  capped by ``max_rounds`` and ``max_total_seconds`` so a confused model cannot
  silence a chat forever.  A streak is reset by a real verdict (reply/skip),
  by ``/clear`` / ``/stop`` / a deleted session, or by ``reset_seconds`` of
  quiet.

This module only holds the normalisation, streak bookkeeping and prompt/note
helpers; the timing lives in the adapter (``_schedule_wait`` / ``_run_wait``).
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

from typing import Any, Dict, List, Optional

DEFAULT_WAIT_CONFIG: Dict[str, Any] = {
    # Code default is off so existing deployments keep the old prompt and
    # behaviour until they opt in (the shipped config.yaml enables it).
    "enabled": False,
    # Used when the model omits ``wait_seconds`` or returns a non-positive one.
    "default_seconds": 30.0,
    "min_seconds": 5.0,
    "max_seconds": 120.0,
    # Maximum number of consecutive waits for one conversation streak.  The
    # first wait counts as round 1.  A streak survives a wait being cancelled
    # by a new message, so "wait -> new message -> wait" keeps counting.
    "max_rounds": 3,
    # Cumulative scheduled wait time allowed per streak, in seconds.
    # ``0`` disables the cap.  A wait that would exceed it is shortened to the
    # remaining budget (or refused when less than ``min_seconds`` is left).
    "max_total_seconds": 180.0,
    # A streak that has not waited for this long is forgotten, so an old
    # conversation does not exhaust the budget of a new one.  ``0`` keeps the
    # streak until a terminal verdict or an explicit reset.
    "reset_seconds": 300.0,
    # Ask the planner again when the timer fires. When false, the wait
    # verdict's ``reply_after_wait`` decides, saving one planner call.
    "replan": True,
}


def _as_float(value: Any, default: float, minimum: Optional[float] = None) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    if minimum is not None and number < minimum:
        return minimum
    return number


def _as_int(value: Any, default: int, minimum: int = 0) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, number)


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off", "null", "none")
    return bool(value)


def normalize_wait_config(raw: Any) -> Dict[str, Any]:
    """Coerce a user-supplied ``decision.wait`` block into valid values."""
    cfg = dict(DEFAULT_WAIT_CONFIG)
    if isinstance(raw, bool):
        cfg["enabled"] = raw
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if "enabled" in raw:
        cfg["enabled"] = _as_bool(raw.get("enabled"), cfg["enabled"])
    if "replan" in raw:
        cfg["replan"] = _as_bool(raw.get("replan"), cfg["replan"])
    cfg["min_seconds"] = _as_float(raw.get("min_seconds"), cfg["min_seconds"], 0.0)
    cfg["max_seconds"] = _as_float(raw.get("max_seconds"), cfg["max_seconds"], 0.0)
    if cfg["max_seconds"] and cfg["max_seconds"] < cfg["min_seconds"]:
        cfg["max_seconds"] = cfg["min_seconds"]
    cfg["default_seconds"] = _as_float(
        raw.get("default_seconds"), cfg["default_seconds"], 0.0)
    if cfg["default_seconds"] < cfg["min_seconds"]:
        cfg["default_seconds"] = cfg["min_seconds"]
    if cfg["max_seconds"] and cfg["default_seconds"] > cfg["max_seconds"]:
        cfg["default_seconds"] = cfg["max_seconds"]
    cfg["max_rounds"] = _as_int(raw.get("max_rounds"), cfg["max_rounds"], 1)
    cfg["max_total_seconds"] = _as_float(
        raw.get("max_total_seconds"), cfg["max_total_seconds"], 0.0)
    if cfg["max_total_seconds"] and cfg["max_total_seconds"] < cfg["min_seconds"]:
        cfg["max_total_seconds"] = cfg["min_seconds"]
    cfg["reset_seconds"] = _as_float(
        raw.get("reset_seconds"), cfg["reset_seconds"], 0.0)
    return cfg


def fresh_wait_state() -> Dict[str, Any]:
    """A streak that has not waited yet."""
    return {"rounds": 0, "seconds": 0.0, "updated": 0.0}


def wait_state_at(state: Any, cfg: Dict[str, Any], now: float) -> Dict[str, Any]:
    """Return the wait streak as it should be counted at ``now``.

    A streak idle for ``reset_seconds`` is forgotten, so a chat that waited
    once in the morning does not start the afternoon with an exhausted budget.
    """
    streak = fresh_wait_state()
    if not isinstance(state, dict):
        return streak
    reset_after = float(cfg.get("reset_seconds") or 0.0)
    last = _as_float(state.get("updated"), 0.0)
    if reset_after and last and now - last >= reset_after:
        return streak
    streak["rounds"] = _as_int(state.get("rounds"), 0)
    streak["seconds"] = _as_float(state.get("seconds"), 0.0)
    streak["updated"] = last
    return streak


def coerce_wait_seconds(value: Any, cfg: Optional[Dict[str, Any]] = None) -> float:
    """Clamp the planner's requested wait into the configured range."""
    cfg = normalize_wait_config(cfg)
    seconds = _as_float(value, cfg["default_seconds"])
    if seconds <= 0:
        seconds = cfg["default_seconds"]
    if seconds < cfg["min_seconds"]:
        seconds = cfg["min_seconds"]
    if cfg["max_seconds"] and seconds > cfg["max_seconds"]:
        seconds = cfg["max_seconds"]
    return float(seconds)


def format_wait_seconds(seconds: Any) -> str:
    """Human-friendly duration used in panel reasons and prompts."""
    try:
        total = int(round(float(seconds or 0)))
    except (TypeError, ValueError):
        total = 0
    if total >= 60:
        minutes, rest = divmod(total, 60)
        return f"{minutes}分{rest:02d}秒" if rest else _i18n_t("qq_adapter_348b1c3734", "{0}分钟", (minutes))
    return _i18n_t("qq_adapter_05854e946f", "{0}秒", (total))


def budget_text(cfg: Optional[Dict[str, Any]]) -> str:
    """Human-readable cap for the planner prompt / notes ("" when unbounded)."""
    cfg = normalize_wait_config(cfg)
    parts: List[str] = []
    rounds = int(cfg.get("max_rounds") or 0)
    if rounds:
        parts.append(_i18n_t("qq_adapter_3e64a2b420", "最多 {0} 轮", (rounds)))
    total = float(cfg.get("max_total_seconds") or 0.0)
    if total:
        parts.append(_i18n_t("qq_adapter_f05b673c8b", "累计不超过 {0}", (format_wait_seconds(total))))
    return "、".join(parts)


def followup_note(prior_direction: str = "", seconds: Any = 0,
                  round_no: int = 1, cfg: Optional[Dict[str, Any]] = None,
                  total_seconds: Any = 0) -> str:
    """System note for the planner when it is re-asked after a wait.

    It tells the planner *why* it sees the same batch again, so the model can
    either keep waiting (a bounded number of times), start the conversation
    (using ``direction``) or stay silent.
    """
    waited = format_wait_seconds(seconds)
    lines = [
        _i18n_t("qq_adapter_85e88569fe", "注意：上一轮你选择了 wait，已经等待 {0}（连续等待第 {1} 轮），这段时间没有收到新消息。", (waited), (round_no)),
        _i18n_t("qq_adapter_2e10de4ac6", "现在请重新判断：如果对话确实还要等（例如对方正在输入、话说了一半），"
        "可以再次 action=wait；如果需要你接话，就 action=reply 主动开口，"
        "direction 写清要说什么；如果没必要，就 action=skip 保持沉默。"),
    ]
    budget = budget_text(cfg)
    if budget:
        spent = format_wait_seconds(total_seconds) if total_seconds else _i18n_t("qq_adapter_84493f411e", "0秒")
        lines.append(
            _i18n_t("qq_adapter_5eada091c8", "连续等待是允许的，但同一段对话{0}（已累计 {1}），超限会按 skip 处理；不要仅凭「可能还有下文」一直等，拿不准时就 reply 或 skip。", (budget), (spent)))
    direction = str(prior_direction or "").strip()
    if direction:
        lines.append(_i18n_t("qq_adapter_a0f11b75ee", "你上次等待时打算回复的方向：{0}", (direction)))
    return "\n".join(lines)
