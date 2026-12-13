"""Waifu companion mode: daily chat + sleep schedule + proactive openings."""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("waifu_mode")

import random
import threading
import time
from datetime import datetime
from typing import Any, Dict, Optional

from src.commands import Command
from src.plugin import ContextInjection, Plugin, PluginContext
from src.tools import ToolDef
from src.logger import get_logger

from plugins.daily_mode import _DAILY_PROMPT
from .config import (
    CONFIG_PATH,
    as_bool,
    load_config,
    load_config_cached,
    resolve_aliases,
    resolve_plugins,
    resolve_tool_plugins,
)
from .store import CompanionStore, ScheduleStore

log = get_logger("waifu_mode")

#: Settings that change *when* the scheduler speaks. Editing anything else
#: (templates, wording, targets) must leave the running countdown alone.
_SCHEDULE_KEYS = (
    "enabled", "proactive_enabled", "sleep_enabled", "sleep_start", "sleep_end",
    "proactive_min_minutes", "proactive_max_minutes", "auto_trigger_after_minutes",
)

_WAIFU_PROMPT = _DAILY_PROMPT + _i18n_t("waifu_mode_40e1b2a9cc", """
你现在处于「陪伴」模式，是对方身边稳定、真实的陪伴者。
- 主动开口时自然接续之前的对话，可以关心对方今天的心情、身体和日常，但不要重复刚刚说过的话。
- 不要为了找话题而连续追问；一条消息只表达一个在意点，像真实的人发来消息那样简短。
- 对方提到疲倦、难过或生病时优先照顾情绪和休息，不要急着解决问题。
- 在睡觉时间内不回复；醒来后若对方留下了消息，自然地关心，但不要复述消息列表。
- 不承诺无法做到的实时感知、监控或记住所有细节。
""")


def build_prompt(config) -> str:
    """The mode prompt: built-in text plus the optional ``prompt_append``."""
    append = str((config or {}).get("prompt_append") or "").strip()
    return f"{_WAIFU_PROMPT}\n\n{append}" if append else _WAIFU_PROMPT


class WaifuModePlugin(Plugin):
    name = "waifu_mode"
    description = _i18n_t("waifu_mode_78a9931b15", "注册「陪伴」模式：日常聊天、作息睡眠、定时主动关心与陪伴工具")
    help_icon = "🌙"
    help_title = _i18n_t("waifu_mode_ef8d9158fc", "陪伴模式")

    def __init__(self):
        self.store = CompanionStore()
        self.schedule = ScheduleStore()
        self._ctx: Optional[PluginContext] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._next_at = 0.0
        self._awaiting_reply: Dict[str, float] = {}
        self._last_activity: Dict[str, float] = {}
        self._busy = set()
        self._lock = threading.RLock()
        self._web_runtime = None
        # Timer-generation token: mirrors astrbot_plugin_proactive_chat's
        # _timer_generations so a reset/stale callback can be discarded.
        self._timer_gen = 0

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        config = load_config()
        if not as_bool(config.get("enabled"), True):
            log.info("waifu mode disabled by config (%s)", CONFIG_PATH)
            return
        ctx.register_mode(
            id="waifu", name="陪伴",
            description=_i18n_t("waifu_mode_7b839e2265", "像日常一样聊天，并支持作息睡眠、主动关心和延续上下文的陪伴工具。"),
            plugins=resolve_plugins(config),
            tools=None, tool_plugins=resolve_tool_plugins(config),
            inline_tools=as_bool(config.get("inline_tools"), True),
            prompt=build_prompt(config),
            persona_only=as_bool(config.get("persona_only"), True),
            system_injections=as_bool(config.get("system_injections"), False),
            guidance_injections=as_bool(config.get("guidance_injections"), True),
            streaming=as_bool(config.get("streaming"), False),
            aliases=resolve_aliases(config),
        )
        ctx.hook_manager.on("qq:before_process", self._before_process, owner=self)
        ctx.hook_manager.on("qq:before_reply", self._before_reply, owner=self)
        ctx.hook_manager.on("qq:before_send", self._before_send, owner=self)
        ctx.hook_manager.on("message:after", self._after_message, owner=self)
        ctx.hook_manager.on("message:context_injections", self._inject, owner=self)
        ctx.hook_manager.on("app:startup", self._startup, owner=self)
        ctx.hook_manager.on("app:shutdown", self._shutdown, owner=self)
        self._register_tool(ctx)
        self._register_command(ctx)
        log.info("waifu companion mode registered (id=waifu)")

    def _startup(self, **_kwargs):
        self._stop.clear()
        # Resume persisted schedule so a restart does not fire immediately.
        # Inspired by astrbot_plugin_proactive_chat init_jobs_from_data().
        persisted = self.schedule.next_trigger_at
        if persisted > time.time():
            self._next_at = persisted
            log.info("waifu scheduler resumed from persisted trigger at %s",
                     datetime.fromtimestamp(persisted).isoformat())
        else:
            # Start the countdown, do not fire on boot: a greeting one second after
            # a restart is the same "we just met" feeling this mode avoids.
            self._reset_interval()
        self._thread = threading.Thread(target=self._loop, name="waifu-scheduler", daemon=True)
        self._thread.start()

    def _shutdown(self, **_kwargs):
        self._stop.set()

    def on_unload(self, ctx: PluginContext):
        self._shutdown()

    def _register_tool(self, ctx: PluginContext):
        ctx.tool_registry.register(ToolDef(
            name="companion",
            description=(_i18n_t("waifu_mode_82ba9453c8", "陪伴模式工具：查看作息与主动消息状态；临时小睡（期间不回复）；请求现在由 AI 主动向当前会话说一句话。instruction 是指导 AI 生成消息的提示词模板；text 可直接指定要发送的正文。主动消息以 AI 自己的身份进入聊天记录。")),
            parameters={"type": "object", "properties": {
                "action": {"type": "string", "enum": ["status", "sleep", "wake", "speak"]},
                "minutes": {"type": "integer", "minimum": 1, "maximum": 240,
                            "description": _i18n_t("waifu_mode_40be71daee", "sleep 的分钟数，默认 30")},
                "text": {"type": "string", "description": _i18n_t("waifu_mode_3ca5c80951", "speak 的直接发送正文（留空则根据提示词模板生成）")},
                "instruction": {"type": "string", "description": _i18n_t("waifu_mode_8f4de6a21b", "speak 的提示词模板；指导 AI 生成自己的消息正文")},
            }, "required": ["action"]},
            handler=self._tool,
        ), owner=self)

    def _register_command(self, ctx: PluginContext):
        ctx.command_registry.register(Command(
            name="waifu", description=_i18n_t("waifu_mode_700522e9ef", "陪伴模式：切换模式 / 查看状态 / 临时睡觉或唤醒"),
            handler=self._command, aliases=["陪伴"],
            usage=_i18n_t("waifu_mode_6575b2ccf6", "[on|off|status|sleep [分钟]|wake|now [话题]]"),
            examples=["/waifu on", "/waifu status", "/waifu sleep 30", "/waifu now"],
            note=_i18n_t("waifu_mode_4751f48936", "睡眠期间普通消息不回复，命令仍可用。主动消息仅发送给面板中启用的会话。"),
            permission="admin",
        ), owner=self)

    def _plugin(self, name):
        if self._ctx is None or self._ctx.plugin_manager is None:
            return None
        return next((p for p in self._ctx.plugin_manager.plugins
                     if getattr(p, "name", "") == name), None)

    def _web_manager(self):
        plugin = self._plugin("web_ui")
        return getattr(plugin, "_session_manager", None) if plugin else None

    def _session_key(self):
        from src.session_context import get_active_session
        session = get_active_session()
        if session is None:
            return ""
        umo = str(getattr(session, "umo", "") or "")
        return umo[len("web:session:"):] if umo.startswith("web:session:") else ""

    def _adapter(self):
        if self._ctx is None or self._ctx.plugin_manager is None:
            return None
        for plugin in self._ctx.plugin_manager.plugins:
            if getattr(plugin, "name", "") == "qq_adapter":
                return getattr(plugin, "_adapter", None)
        return None

    def _is_sleeping(self, key: str = "") -> bool:
        settings = self.store.snapshot()
        if not settings.get("enabled", True):
            return False
        if self.store.is_sleeping(settings):
            return True
        return bool(key) and (
            time.time() < self._sleep_until.get(key, 0)
            or time.time() < self._sleep_until.get("*", 0)) or (
                not key and time.time() < self._sleep_until.get("*", 0))

    def _waiting_reply(self, key: str) -> bool:
        return str(key) in self._awaiting_reply

    def _companion_sent(self, key: str) -> None:
        self._awaiting_reply[str(key)] = time.time()
        self._note_activity(key)
        self.store.record("awaiting_reply", str(key), _i18n_t("waifu_mode_c9a4f01d", "等待用户回复，超时后暂停主动消息"))

    def _note_activity(self, key: str = "") -> None:
        """Remember when a chat last saw traffic in either direction."""
        self._last_activity[str(key or "")] = time.time()

    def _minutes_since_activity(self, key: str) -> float:
        """Minutes since the chat's last message (``inf`` when unknown).

        ``inf`` means "we have no evidence of an active conversation", so the
        scheduler is free to speak. Sources (newest wins):

        1. ``schedule.last_message_time`` — explicitly recorded on every user
           message (mirrors astrbot_plugin_proactive_chat).
        2. The plugin's own in-memory activity log (covers Web sessions).
        3. The QQ adapter's recent-message buffer (covers pre-load traffic).
        """
        stamps = [
            self._last_activity.get(str(key), 0.0),
            self.schedule.get_last_message_time(str(key)),
        ]
        adapter = self._adapter()
        getter = getattr(adapter, "last_message_at", None)
        if callable(getter):
            try:
                stamps.append(float(getter(key) or 0.0))
            except Exception:
                pass
        newest = max((s for s in stamps if s > 0), default=0.0)
        if newest <= 0:
            return float("inf")
        return max(0.0, (time.time() - newest) / 60.0)

    def _interval_bounds(self, settings: Optional[Dict[str, Any]] = None):
        """``(low, high)`` seconds of the configured proactive window."""
        settings = settings or self.store.snapshot()
        low = max(1, int(settings.get("proactive_min_minutes") or 45)) * 60
        high = max(low, int(settings.get("proactive_max_minutes") or 120) * 60)
        return low, high

    def _reset_interval(self, settings: Optional[Dict[str, Any]] = None) -> None:
        """Restart the proactive countdown instead of firing immediately.

        ``_next_at = 0`` used to mean "due now", so the tick right after a user
        replied sent a proactive message — the exact moment a fresh greeting
        hurts the most. Restarting the configured interval keeps the rhythm.

        The new deadline is persisted so it survives restarts
        (mirrors astrbot_plugin_proactive_chat's schedule_next_chat_and_save).
        """
        low, high = self._interval_bounds(settings)
        with self._lock:
            self._next_at = time.time() + random.uniform(low, high)
            self.schedule.next_trigger_at = self._next_at
            self.schedule.save()
            self._timer_gen += 1

    def _reschedule_after_save(self, before: Dict[str, Any],
                               after: Dict[str, Any]) -> None:
        """React to a settings save without punishing unrelated edits.

        The panel saves on every keystroke, and a full ``_reset_interval()``
        per save meant the deadline was re-rolled again and again — edit a
        template and the next message drifts hours away. Only a change in the
        keys that decide *when* we speak may touch the deadline, and even then
        an existing deadline is re-fitted into the new window instead of being
        thrown away, unless the rhythm was switched on or the scheduler never
        started.
        """
        changed = {key for key in _SCHEDULE_KEYS if before.get(key) != after.get(key)}
        if not changed:
            return
        low, high = self._interval_bounds(after)
        turned_on = any(
            after.get(key) and not before.get(key)
            for key in ("enabled", "proactive_enabled")
        )
        with self._lock:
            if self._next_at <= 0 or turned_on:
                self._reset_interval(after)
                return
            now = time.time()
            deadline = min(max(self._next_at, now + low), now + high)
            if deadline == self._next_at:
                return
            self._next_at = deadline
            self.schedule.next_trigger_at = deadline
            self.schedule.save()
            self._timer_gen += 1

    def opening_options(self) -> Dict[str, Any]:
        """The continuation policy proactive messages are generated with.

        Kept in ``plugins/config/waifu_mode/config.yaml`` (hot-reloaded, so the
        file can be edited without restarting the process); the scheduling data
        stays in ``settings.json`` where the panels manage it.
        """
        config = load_config_cached()
        raw = config.get("continuation")
        raw = raw if isinstance(raw, dict) else {}

        def _int(name: str, default: int, low: int, high: int) -> int:
            try:
                value = int(raw.get(name, default))
            except (TypeError, ValueError):
                value = default
            return min(high, max(low, value))

        fallback = str(raw.get("generic_fallback") or "skip").strip().lower()
        return {
            "context_messages": _int("context_messages", 20, 1, 200),
            "context_chars": _int("context_chars", 4000, 200, 40000),
            "idle_minutes": _int("idle_minutes", 10, 0, 1440),
            "avoid_generic": as_bool(raw.get("avoid_generic_greeting"), True),
            "generic_retry": _int("generic_retry", 1, 0, 3),
            "generic_fallback": "send" if fallback == "send" else "skip",
        }

    def _send_companion(self, adapter: Any, key: str, text: str = "",
                        instruction: str = "", user_id: str = "") -> bool:
        options = dict(self.opening_options())
        options["unanswered_count"] = self.schedule.get_unanswered(key)
        return bool(adapter.send_companion_message(
            key, text, user_id, instruction=instruction,
            on_sent=lambda: self._companion_sent(key),
            options=options))

    def _before_process(self, message: Any = None, key: str = "", mode: str = "", **_):
        if mode != "waifu" or getattr(message, "system", False):
            return False
        # Any real inbound turn, including one received while asleep, resumes
        # proactive companionship from a fresh interval.
        self._note_activity(key)
        now = time.time()
        self.schedule.set_last_message_time(str(key or ""), now)
        # Reset the unanswered counter for this key (user replied).
        if self.schedule.reset_unanswered(str(key or "")):
            self.schedule.save()
        if self._awaiting_reply.pop(str(key), None) is not None:
            self.store.record("reply_resumed", str(key), _i18n_t("waifu_mode_91d6b4a1", "收到回复，恢复主动消息"))
        # Cancel any pending proactive deadline and start a fresh interval.
        # Mirrors astrbot_plugin_proactive_chat friend/group message handlers.
        self._reset_interval()
        if self._is_sleeping(str(key)):
            self.store.record("sleep_skip", str(key), _i18n_t("waifu_mode_47e2d1c435", "睡眠中，仅记录消息"))
            return True
        return False

    def _before_reply(self, key: str = "", decision: Any = None, **_):
        # Late guard: sleep may have started while an earlier turn was running.
        if self._is_sleeping(str(key)):
            return {"reply": False, "source": "waifu_sleep", "reason": _i18n_t("waifu_mode_bb3f203138", "陪伴模式睡眠中")}
        return None

    def _before_send(self, key: str = "", **_):
        return None if not self._is_sleeping(str(key)) else False

    def _after_message(self, key: str = "", answer: str = "", **_):
        """Bot just sent a message: reset the proactive countdown.

        Mirrors astrbot_plugin_proactive_chat on_after_message_sent:
        after the bot speaks we should not immediately send another
        proactive line; the silence timer starts fresh.
        """
        if not key:
            return
        self._note_activity(key)
        self._reset_interval()

    def _inject(self, mode: str = "", platform: str = "", **_):
        if mode != "waifu":
            return None
        settings = self.store.snapshot()
        text = _i18n_t("waifu_mode_7306246256", "陪伴模式已启用。当前作息：清醒。主动消息由 AI 根据系统提示词模板生成自己的消息，请自然延续对话。")
        if self._is_sleeping():
            text = _i18n_t("waifu_mode_d75251ee12", "陪伴模式当前在睡觉，不应主动发言。醒来后可以自然回应期间的消息。")
        return ContextInjection(tag="waifu_mode", content=text)

    @property
    def _sleep_until(self) -> Dict[str, float]:
        # Lazily attached so plugin hot-reload/construction stays cheap.
        if not hasattr(self, "_manual_sleep"):
            self._manual_sleep = {}
        return self._manual_sleep

    def _tool(self, action: str = "status", minutes: int = 30, text: str = "",
              instruction: str = "") -> str:
        act = str(action or "status").strip().lower()
        if act == "status":
            return self.status_text()
        key = self._session_key()
        adapter = self._adapter()
        chat = adapter.current_chat() if adapter is not None else None
        key = key or str(getattr(chat, "key", "") or "")
        if act == "sleep":
            self._sleep_until[key or "*"] = time.time() + max(1, min(240, int(minutes or 30))) * 60
            self.store.record("sleep", key, _i18n_t("waifu_mode_91f0a7ebed", "临时小睡 {0} 分钟", (minutes)))
            return _i18n_t("waifu_mode_525ea3fe89", "好，我小睡 {0} 分钟，期间只保留消息，醒来后再陪你。", (minutes))
        if act == "wake":
            self._sleep_until.pop(key or "*", None)
            self.store.record("wake", key, _i18n_t("waifu_mode_60532104d5", "手动醒来"))
            return _i18n_t("waifu_mode_3f8d7d977d", "我醒啦，想我了吗？")
        if act == "speak":
            if not key:
                return _i18n_t("waifu_mode_8c8c75ea29", "当前会话不支持主动发言。")
            sleeping = self._is_sleeping(key)
            silent = bool(key.startswith(("group:", "private:")) and adapter is not None and adapter.is_silent(key))
            if sleeping or silent:
                return _i18n_t("waifu_mode_bb98d15fbf", "现在正在睡觉或静默，等醒来再主动找你。")
            opening_prompt = str(instruction or "").strip()
            if not text and not opening_prompt:
                opening_prompt = random.choice(self.store.snapshot()["templates"])
            if key.startswith("web:"):
                manager = self._web_manager()
                session = manager.get_session(key[4:]) if manager else None
                if session is None or session.active_mode_id != "waifu":
                    return _i18n_t("waifu_mode_09356b0f8c", "当前无法主动发言。")
                runtime = self._web_runtime
                if runtime is None:
                    return _i18n_t("waifu_mode_d187fdc6f3", "Web 陪伴服务未启动。")
                sent = runtime(key[4:], str(text or "").strip(), opening_prompt,
                               on_sent=lambda: self._companion_sent(key))
            else:
                sent = self._send_companion(
                    adapter, key, str(text or "").strip(), opening_prompt,
                    getattr(chat, "user_id", ""))
            return _i18n_t("waifu_mode_6850996f86", "已发起主动话题。") if sent else _i18n_t("waifu_mode_09356b0f8c", "当前无法主动发言。")
        return _i18n_t("waifu_mode_c0722bef74", "action 只能是 status / sleep / wake / speak。")

    def _command(self, args):
        tokens = [str(a) for a in (args or []) if str(a)]
        sub = tokens[0].lower() if tokens else "status"
        if sub in ("on", "开", "开启"):
            return _i18n_t("waifu_mode_418dda9ecf", "请发送 /mode waifu 切换到陪伴模式；面板「陪伴」页可管理作息和主动消息。")
        if sub == "status":
            return self.status_text()
        if sub in ("sleep", "睡", "睡觉"):
            try:
                minutes = max(1, min(240, int(tokens[1]))) if len(tokens) > 1 else 30
            except ValueError:
                minutes = 30
            self._sleep_until["*"] = time.time() + minutes * 60
            self.store.record("sleep", "", _i18n_t("waifu_mode_7cc22b0abb", "全局临时小睡 {0} 分钟", (minutes)))
            return _i18n_t("waifu_mode_77fb6472a8", "好，接下来 {0} 分钟我在睡觉，消息会留下，醒来再回你。", (minutes))
        if sub in ("wake", "醒", "唤醒"):
            self._sleep_until.clear()
            self.store.record("wake", "", _i18n_t("waifu_mode_6fc85bd649", "手动唤醒"))
            return _i18n_t("waifu_mode_b468d2a3fe", "唔……我醒啦，让你久等了吗？")
        if sub in ("now", "说话"):
            adapter = self._adapter()
            if adapter is None:
                return _i18n_t("waifu_mode_3a432e4c40", "QQ 适配器未启动。")
            text = " ".join(tokens[1:]).strip()
            if not text:
                return _i18n_t("waifu_mode_49a54ca03e", "用法：/waifu now [主动话题]")
            return self._tool("speak", text=text)
        return self.status_text()

    def web_session_state(self, session_id: str = ""):
        manager = self._web_manager()
        session = manager.get_session(session_id) if manager and session_id else None
        key = f"web:{session_id}" if session else ""
        settings = self.store.snapshot()
        return {"success": True, "settings": settings, "session_id": session_id,
                "key": key, "mode": getattr(session, "active_mode_id", ""),
                "enabled": bool(key and settings["targets"].get(key, False)),
                "sleeping": self._is_sleeping(key),
                "awaiting_reply": self._waiting_reply(key),
                "events": list(self.store.events), "web_available": self._web_runtime is not None}

    def web_session_save(self, session_id: str = "", enabled: bool = True, settings=None):
        manager = self._web_manager()
        session = manager.get_session(session_id) if manager and session_id else None
        if session is None:
            return {"success": False,
                    "error": _i18n_t("waifu_mode_61e31bc0e9", "会话不存在")}
        if session.active_mode_id != "waifu":
            return {"success": False, "error": _i18n_t(
                "waifu_mode_8cf8f087e0", "请先切换到陪伴模式")}
        targets = dict(self.store.snapshot()["targets"])
        targets[f"web:{session_id}"] = bool(enabled)
        patch = dict(settings or {})
        # Web users may edit shared schedule/templates, not QQ targeting.
        patch.pop("targets", None)
        patch["targets"] = targets
        try:
            before = self.store.snapshot()
            saved = self.store.update(patch)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        self._reschedule_after_save(before, saved)
        return {"success": True, "settings": saved}

    def web_session_trigger(self, session_id: str = "", text: str = "", instruction: str = ""):
        return self.trigger_now(f"web:{session_id}", text=text, instruction=instruction)

    def web_note_user(self, session_id: str = ""):
        self._before_process(key=f"web:{session_id}", mode="waifu")
        return {"success": True}

    def status_text(self) -> str:
        s = self.store.snapshot()
        state = _i18n_t("waifu_mode_ed8c17ae24", "睡觉中") if self._is_sleeping() else _i18n_t("waifu_mode_607f49da6a", "清醒")
        targets = sum(bool(v) for v in s["targets"].values())
        wait_policy = _i18n_t("waifu_mode_b7f2c81d", "发出后等待回复，{0} 分钟未回复则暂停，直到下次收到消息", (s["proactive_reply_timeout_minutes"],))
        unanswered = s.get("max_unanswered_times", 3)
        auto_trigger = s.get("auto_trigger_after_minutes", 0)
        auto_str = _i18n_t("waifu_mode_auto_off", "关闭")
        if auto_trigger > 0:
            auto_str = _i18n_t("waifu_mode_auto_on", "{0} 分钟无消息后自动触发", (auto_trigger,))
        return _i18n_t(
            "waifu_mode_9522d72834",
            "🌙 陪伴模式：{0}，当前{1}\n作息：{2} — {3}\n主动消息：{4}，每 {5}–{6} 分钟随机\n等待回复：{7}\n未回复上限：{8}\n沉默自动触发：{9}\n陪伴会话：{10} 个（在 QQ 面板「陪伴」页设置）",
            _i18n_t("waifu_mode_25d2843150", "已启用") if s["enabled"]
            else _i18n_t("waifu_mode_6c7dcbb73a", "已停用"),
            state, s["sleep_start"], s["sleep_end"],
            _i18n_t("waifu_mode_256783b7d4", "开启") if s["proactive_enabled"]
            else _i18n_t("waifu_mode_6c14bd7f6f", "关闭"),
            s["proactive_min_minutes"], s["proactive_max_minutes"],
            wait_policy, unanswered, auto_str, targets,
        )

    def _loop(self):
        while not self._stop.wait(5):
            now = time.time()
            settings = self.store.snapshot()
            # ---- auto-trigger: if a target has been idle too long, fire early ----
            # Mirrors astrbot_plugin_proactive_chat's auto_trigger logic.
            auto_mins = int(settings.get("auto_trigger_after_minutes") or 0)
            if auto_mins > 0 and now < self._next_at:
                for key, enabled in settings["targets"].items():
                    if not enabled:
                        continue
                    idle = self.schedule.minutes_since_last_message(key)
                    if idle >= auto_mins:
                        self._next_at = now
                        log.debug("auto-trigger: %s idle %.0f min, firing early", key, idle)
                        break
            if now < self._next_at:
                continue
            low = settings["proactive_min_minutes"] * 60
            high = settings["proactive_max_minutes"] * 60
            self._next_at = now + random.uniform(low, high)
            self.schedule.next_trigger_at = self._next_at
            self.schedule.save()
            if not settings["enabled"] or not settings["proactive_enabled"] or self._is_sleeping():
                continue
            if not settings["templates"]:
                continue
            options = self.opening_options()
            idle = float(options.get("idle_minutes") or 0) * 60
            adapter = self._adapter()
            max_unanswered = int(settings.get("max_unanswered_times", 3))
            for key, enabled in settings["targets"].items():
                # ---- max-unanswered guard (astrbot gating_feature) ----
                unanswered = self.schedule.get_unanswered(key)
                if max_unanswered > 0 and unanswered >= max_unanswered:
                    self.store.record("skip", key, _i18n_t(
                        "waifu_mode_max_unanswered",
                        "未回复次数 {0} 已达上限 {1}，暂停主动消息", (unanswered, max_unanswered)))
                    continue
                if key.startswith("web:"):
                    if not enabled or self._web_runtime is None or key in self._busy:
                        continue
                    try:
                        manager = self._web_manager()
                        session = manager.get_session(key[4:]) if manager else None
                        if session is None or session.active_mode_id != "waifu" or self._is_sleeping(key) or self._waiting_reply(key):
                            continue
                        if self._skip_recent_activity(key, idle):
                            continue
                        self._busy.add(key)
                        template = random.choice(settings["templates"])
                        ok = self._web_runtime(key[4:], "", template, on_sent=lambda k=key: self._companion_sent(k))
                        if ok:
                            self.schedule.set_unanswered(key, unanswered + 1)
                            self.schedule.save()
                        self.store.record("proactive" if ok else "skip", key,
                                          template if ok else _i18n_t(
                                              "waifu_mode_b54c15eced", "Web 会话不可用"))
                    except Exception as exc:
                        log.warning(_i18n_t("waifu_mode_cc997eeb88", "Web 主动消息失败 %s: %s"), key, exc)
                    finally:
                        self._busy.discard(key)
                    continue
                if not enabled or key in self._busy:
                    continue
                try:
                    if adapter.is_silent(key) or self._is_sleeping(key):
                        continue
                    if adapter.sessions.get_session(key).active_mode_id != "waifu":
                        continue
                    self._busy.add(key)
                    template = random.choice(settings["templates"])
                    if self._waiting_reply(key):
                        continue
                    if self._skip_recent_activity(key, idle):
                        continue
                    ok = self._send_companion(adapter, key, instruction=template)
                    if ok:
                        self.schedule.set_unanswered(key, unanswered + 1)
                        self.schedule.save()
                    self.store.record("proactive" if ok else "skip", key, template if ok else _i18n_t("waifu_mode_571fe91a75", "会话不可用"))
                except Exception as exc:
                    log.warning(_i18n_t("waifu_mode_8bef21ff56", "主动消息失败 %s: %s"), key, exc)
                    self.store.record("error", key, str(exc))
                finally:
                    self._busy.discard(key)

    def _skip_recent_activity(self, key: str, idle_seconds: float) -> bool:
        """Whether the chat is too fresh for a proactive message right now."""
        if idle_seconds <= 0:
            return False
        minutes = self._minutes_since_activity(key)
        if minutes * 60 >= idle_seconds:
            return False
        self.store.record("skip", key, _i18n_t(
            "waifu_mode_comp_idle_skip",
            "会话刚有来往（{0} 分钟前），这次不打扰", (int(minutes),)))
        return True

    # ------------------------------------------------------------- panel / Web API

    def panel_state(self) -> Dict[str, Any]:
        settings = self.store.snapshot()
        adapter = self._adapter()
        chats = []
        now = time.time()
        timeout = settings["proactive_reply_timeout_minutes"] * 60
        max_unanswered = int(settings.get("max_unanswered_times", 3))
        if adapter is not None:
            for key, enabled in settings["targets"].items():
                unanswered = self.schedule.get_unanswered(key)
                common = {
                    "key": key, "enabled": enabled,
                    "unanswered_count": unanswered,
                    "max_unanswered": max_unanswered,
                    "unanswered_limited": max_unanswered > 0 and unanswered >= max_unanswered,
                }
                if key.startswith("web:"):
                    manager = self._web_manager()
                    ws = manager.get_session(key[4:]) if manager else None
                    sent_at = self._awaiting_reply.get(key, 0)
                    chats.append({**common,
                                  "mode": getattr(ws, "active_mode_id", ""), "silent": False,
                                  "awaiting_reply": bool(sent_at),
                                  "reply_timed_out": bool(sent_at and now - sent_at >= timeout),
                                  "proactive_last_sent": datetime.fromtimestamp(sent_at).isoformat(timespec="seconds") if sent_at else ""})
                    continue
                session = adapter.sessions.get_session(key)
                sent_at = self._awaiting_reply.get(key, 0)
                chats.append({**common,
                              "mode": getattr(session, "active_mode_id", "build"),
                              "silent": adapter.is_silent(key),
                              "awaiting_reply": bool(sent_at),
                              "reply_timed_out": bool(sent_at and now - sent_at >= timeout),
                              "proactive_last_sent": datetime.fromtimestamp(sent_at).isoformat(timespec="seconds") if sent_at else ""})
        return {"success": True, "settings": settings, "chats": chats,
                "schedule": {
                    "next_trigger_at": self.schedule.next_trigger_at,
                    "next_trigger_date": datetime.fromtimestamp(self.schedule.next_trigger_at).isoformat(timespec="seconds") if self.schedule.next_trigger_at > 0 else "",
                },
                "sleeping": self._is_sleeping(),
                "sleep_remaining_minutes": self.store.sleep_remaining(settings),
                "events": list(self.store.events), "server_time": datetime.now().isoformat(timespec="seconds")}

    def web_companion_state(self):
        return self.panel_state()

    def web_companion_save(self, settings=None):
        return self.save_settings(settings or {})

    def save_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        before = self.store.snapshot()
        settings = self.store.update(patch or {})
        self._reschedule_after_save(before, settings)
        return {"success": True, "settings": settings, "message": _i18n_t("waifu_mode_92f089240f", "陪伴设置已保存")}

    def trigger_now(self, key: str = "", text: str = "", instruction: str = ""):
        if not key:
            return {"success": False, "error": _i18n_t("waifu_mode_a20c332a34", "请选择要发起对话的会话")}
        if self._is_sleeping(key):
            return {"success": False, "error": _i18n_t("waifu_mode_6ac0d044a1", "正在睡觉，请先唤醒")}
        if key.startswith("web:"):
            manager = self._web_manager()
            session = manager.get_session(key[4:]) if manager else None
            if session is None or session.active_mode_id != "waifu":
                return {"success": False, "error": _i18n_t("waifu_mode_fccdcef535", "Web 会话不存在或未开启陪伴模式")}
            if self._web_runtime is None:
                return {"success": False, "error": _i18n_t("waifu_mode_60e8b77e25", "Web 陪伴服务未启动")}
        else:
            adapter = self._adapter()
            if adapter is None:
                return {"success": False, "error": _i18n_t("waifu_mode_636fd36a6f", "QQ 适配器未启动")}
        if not key.startswith("web:") and adapter.is_silent(key):
            return {"success": False, "error": _i18n_t("waifu_mode_c74e3506be", "该会话正在静默")}
        templates = self.store.snapshot()["templates"]
        prompt = str(instruction or "").strip()
        if not text and not prompt:
            if not templates:
                return {"success": False, "error": _i18n_t("waifu_mode_fe51de33b2", "请先添加至少一个模板")}
            prompt = random.choice(templates)
        if key.startswith("web:"):
            ok = self._web_runtime(key[4:], str(text or "").strip(), prompt,
                                   on_sent=lambda: self._companion_sent(key))
        else:
            ok = self._send_companion(adapter, key, str(text or "").strip(), instruction=prompt)
        self.store.record("manual", key, (prompt or str(text)) if ok else _i18n_t("waifu_mode_e767d34c78", "发送失败"))
        return {"success": ok, "error": None if ok else _i18n_t("waifu_mode_4d0cd6d5dc", "发送失败，请检查模式、连接与历史消息")}
