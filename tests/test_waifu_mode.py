import asyncio
import time
from datetime import datetime
from types import SimpleNamespace

from plugins.waifu_mode.store import CompanionStore


def test_sleep_window_crosses_midnight():
    settings = {"sleep_enabled": True, "sleep_start": "23:30", "sleep_end": "07:30"}
    assert CompanionStore.is_sleeping(settings, datetime(2026, 12, 8, 23, 45))
    assert CompanionStore.is_sleeping(settings, datetime(2026, 12, 9, 3, 0))
    assert not CompanionStore.is_sleeping(settings, datetime(2026, 12, 9, 7, 30))
    assert not CompanionStore.is_sleeping(settings, datetime(2026, 12, 9, 12, 0))


def test_sleep_can_be_disabled():
    assert not CompanionStore.is_sleeping(
        {"sleep_enabled": False, "sleep_start": "00:00", "sleep_end": "23:59"},
        datetime(2026, 12, 8, 12, 0))


def test_store_validation_and_persistence(tmp_path):
    path = tmp_path / "settings.json"
    store = CompanionStore(path)
    store.update({"proactive_min_minutes": 90, "proactive_max_minutes": 20,
                  "proactive_reply_timeout_minutes": 60,
                  "templates": ["  在干嘛？ ", ""]})
    assert store.snapshot()["proactive_reply_timeout_minutes"] == 60
    assert store.snapshot()["proactive_max_minutes"] == 90
    assert store.snapshot()["templates"] == ["在干嘛？"]
    assert CompanionStore(path).snapshot() == store.snapshot()


def test_invalid_time_is_rejected_without_clobbering(tmp_path):
    store = CompanionStore(tmp_path / "settings.json")
    before = store.snapshot()
    try:
        store.update({"sleep_start": "25:00"})
    except ValueError:
        pass
    else:
        raise AssertionError("invalid time accepted")
    assert store.snapshot() == before


def test_plugin_blocks_only_waifu_messages_while_asleep(tmp_path):
    from plugins.waifu_mode import WaifuModePlugin

    plugin = WaifuModePlugin()
    plugin.store.path = tmp_path / "settings.json"
    plugin.store.update({"sleep_enabled": False})
    plugin._sleep_until["private:123"] = time.time() + 60
    assert plugin._before_process(key="private:123", mode="waifu") is True
    assert plugin._before_process(key="private:123", mode="daily") is False
    assert plugin._before_send(key="private:123") is False
    plugin._sleep_until.clear()
    assert plugin._before_process(key="private:123", mode="waifu") is False


def test_manual_trigger_forwards_selected_prompt(tmp_path):
    from plugins.waifu_mode import WaifuModePlugin

    plugin = WaifuModePlugin()
    plugin.store.path = tmp_path / "settings.json"
    plugin.store.update({"sleep_enabled": False})
    calls = []

    class Adapter:
        def is_silent(self, key):
            return False
        def send_companion_message(self, key, text, *args, **kwargs):
            calls.append((key, text, kwargs))
            kwargs["on_sent"]()
            return True

    plugin._adapter = lambda: Adapter()
    result = plugin.trigger_now("private:123", instruction="关心她今天累不累")
    assert result["success"]
    assert len(calls) == 1 and calls[0][:2] == ("private:123", "")
    assert calls[0][2]["instruction"] == "关心她今天累不累"
    assert callable(calls[0][2]["on_sent"])
    assert plugin._waiting_reply("private:123")

    result = plugin.trigger_now("private:123", text="直接发送的一句话")
    assert result["success"]
    assert calls[-1][:2] == ("private:123", "直接发送的一句话")
    assert calls[-1][2]["instruction"] == ""


def test_reply_timeout_pauses_until_an_inbound_message(tmp_path):
    from plugins.waifu_mode import WaifuModePlugin

    plugin = WaifuModePlugin()
    plugin.store = CompanionStore(tmp_path / "settings.json")
    plugin.store.update({"sleep_enabled": False, "proactive_reply_timeout_minutes": 5})
    plugin._companion_sent("private:123")
    plugin._awaiting_reply["private:123"] = time.time() - 301
    assert plugin._waiting_reply("private:123")
    plugin.store.update({"targets": {"private:123": True}})
    adapter = SimpleNamespace(sessions=SimpleNamespace(get_session=lambda key: SimpleNamespace(active_mode_id="waifu")), is_silent=lambda key: False)
    plugin._adapter = lambda: adapter
    assert plugin.panel_state()["chats"][0]["reply_timed_out"] is True

    plugin._before_process(key="private:123", mode="waifu", message=SimpleNamespace(system=False))
    assert not plugin._waiting_reply("private:123")
    assert plugin.panel_state()["chats"][0]["reply_timed_out"] is False
    plugin._before_process(key="private:456", mode="waifu", message=SimpleNamespace(system=False))
    assert not plugin._waiting_reply("private:123")


def test_failed_send_does_not_enter_waiting_state(tmp_path):
    from plugins.waifu_mode import WaifuModePlugin

    plugin = WaifuModePlugin()
    plugin.store.path = tmp_path / "settings.json"
    plugin.store.update({"sleep_enabled": False})
    adapter = SimpleNamespace(is_silent=lambda key: False, send_companion_message=lambda *a, **kw: False)
    plugin._adapter = lambda: adapter
    assert plugin.trigger_now("private:123", text="你好")["success"] is False
    assert not plugin._waiting_reply("private:123")


def test_plugin_registers_mode_and_hooks():
    from src.commands import CommandRegistry
    from src.hooks import HookManager
    from src.modes import ModeManager
    from src.plugin import PluginContext
    from src.tools import ToolRegistry
    from plugins.waifu_mode import WaifuModePlugin

    hooks = HookManager()
    ctx = PluginContext(CommandRegistry(), ToolRegistry(), hooks,
                        mode_manager=ModeManager(str(__import__('tempfile').mkdtemp()) + "/modes.json"))
    plugin = WaifuModePlugin()
    plugin.store.path = __import__('pathlib').Path(__import__('tempfile').mkdtemp()) / "settings.json"
    plugin.on_load(ctx)
    mode = ctx.mode_manager.get("waifu")
    assert mode is not None and mode.persona_only
    assert "waifu_mode" in mode.plugins and "companion" in [
        t["function"]["name"] for t in ctx.tool_registry.list_all_definitions()]
    assert hooks.has("qq:before_process") and hooks.has("qq:before_send")
    plugin.on_unload(ctx)


def test_companion_placeholders_expand_once_and_preserve_unknown():
    from plugins.qq_adapter.companion import companion_values, render_companion_template

    values = companion_values(datetime(2026, 12, 8, 18, 5), user_name="小明", last_user_message="看看 {{time}}")
    rendered = render_companion_template(
        "{{date}} {{weekday}} {{day_period}} {{user_name}} {{last_user_message}} {{unknown}}", values)
    assert rendered == "2026-12-08 星期二 傍晚 小明 看看 {{time}} {{unknown}}"
    assert companion_values(datetime(2026, 12, 8, 7, 0))["day_period"] == "早晨"
    assert companion_values(datetime(2026, 12, 8, 12, 0))["day_period"] == "中午"
    assert companion_values(datetime(2026, 12, 8, 20, 0))["day_period"] == "晚上"
    assert companion_values(datetime(2026, 12, 8, 23, 0))["day_period"] == "深夜"


def test_companion_sends_ai_own_message_without_synthetic_user_turn():
    import threading
    from types import SimpleNamespace
    from plugins.qq_adapter.adapter import QQAdapter

    adapter = QQAdapter.__new__(QQAdapter)
    adapter.is_silent = lambda key: False
    adapter._recent = {}
    adapter._self_ids = set()
    adapter.sessions = SimpleNamespace(get_session=lambda key: SimpleNamespace(active_mode_id="waifu"))
    adapter._hook_manager = SimpleNamespace(emit=lambda *a, **kw: [])
    adapter._recent = {"private:123": [SimpleNamespace(
        text="今天加班到很晚", is_self=False, name="小明", user_id="123", timestamp=time.time() - 600,
    )]}
    adapter.sessions.profile_for = lambda key: SimpleNamespace(bot_name="千雪")
    sent, generated = [], []

    def generate(key, prompt):
        generated.append(prompt)
        return "今天有没有好好休息呀？"

    adapter.sessions.generate_companion_opening = generate

    async def send_reply(context, text):
        sent.append((context.key, text))

    def notify(*args):
        pass

    adapter._send_reply = send_reply
    adapter._notify_reply_sent = notify
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    adapter._onebot = SimpleNamespace(loop=loop)
    adapter._lock = threading.Lock()
    adapter._turn_lock = lambda key: asyncio.Lock()
    try:
        assert adapter.send_companion_message("private:123", "", instruction="温柔地问候她，她刚说「{{last_user_message}}」，现在是{{day_period}}")
        import time as _time
        for _ in range(100):
            if sent:
                break
            _time.sleep(.02)
        assert sent == [("private:123", "今天有没有好好休息呀？")]
        assert "温柔地问候她" in generated[0]
        assert "她刚说「今天加班到很晚」" in generated[0]
        assert "机器人名称：千雪" in generated[0]
        assert '<system_notice source="waifu_companion">' in generated[0]
        assert "不是用户发来的消息" in generated[0]
        assert "{{last_user_message}}" not in generated[0]
        assert "不要生成用户消息" in generated[0]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2)
        loop.close()


def test_web_companion_manual_trigger_uses_runtime(tmp_path):
    from plugins.waifu_mode import WaifuModePlugin
    from types import SimpleNamespace
    plugin = WaifuModePlugin()
    plugin.store = CompanionStore(tmp_path / "settings.json")
    plugin.store.update({"sleep_enabled": False})
    session = SimpleNamespace(active_mode_id="waifu")
    plugin._web_manager = lambda: SimpleNamespace(get_session=lambda sid: session)
    calls = []
    plugin._web_runtime = lambda sid, text, prompt, on_sent=None: calls.append((sid, text, prompt)) or (on_sent() if on_sent else None) or True
    result = plugin.trigger_now("web:abc", instruction="温柔地问候")
    assert result["success"]
    assert calls == [("abc", "", "温柔地问候")]
    assert plugin._waiting_reply("web:abc")


def test_web_reply_resumes_and_sleep_blocks(tmp_path):
    from plugins.waifu_mode import WaifuModePlugin
    plugin = WaifuModePlugin()
    plugin.store = CompanionStore(tmp_path / "settings.json")
    plugin.store.update({"sleep_enabled": False})
    plugin._companion_sent("web:abc")
    plugin.web_note_user("abc")
    assert not plugin._waiting_reply("web:abc")
    plugin._sleep_until["web:abc"] = time.time() + 60
    assert plugin._is_sleeping("web:abc")
    assert plugin.trigger_now("web:abc", text="你好")["success"] is False

# ------------------------------------------------- continuation (proactive)


def _quiet_plugin(tmp_path, **patch):
    """A companion plugin with sleep off and its data file inside ``tmp_path``."""
    from plugins.waifu_mode import WaifuModePlugin
    from plugins.waifu_mode.store import ScheduleStore
    plugin = WaifuModePlugin()
    plugin.store = CompanionStore(tmp_path / "settings.json")
    plugin.store.update({"sleep_enabled": False, **patch})
    # Isolate the runtime schedule so tests do not leak state across runs.
    plugin.schedule = ScheduleStore(tmp_path / "schedule.json")
    return plugin


def test_reply_restarts_the_interval_instead_of_firing_at_once(tmp_path):
    """A reply must not make the very next scheduler tick speak.

    ``_next_at = 0`` used to mean "due now", so answering a message triggered a
    proactive greeting seconds later -- right after the user was chatting.
    """
    plugin = _quiet_plugin(tmp_path, proactive_min_minutes=45, proactive_max_minutes=120)
    plugin._next_at = 0
    plugin._before_process(key="private:1", mode="waifu",
                           message=SimpleNamespace(system=False))
    assert plugin._next_at > time.time() + 44 * 60
    assert plugin._next_at <= time.time() + 121 * 60


def test_recent_activity_suppresses_the_proactive_round(tmp_path):
    plugin = _quiet_plugin(tmp_path)
    plugin._note_activity("private:1")
    assert plugin._skip_recent_activity("private:1", 10 * 60) is True
    assert plugin.store.events[0]["action"] == "skip"
    # Nothing known about the chat -> speaking is allowed.
    assert plugin._skip_recent_activity("private:2", 10 * 60) is False
    # Protection can be switched off.
    assert plugin._skip_recent_activity("private:1", 0) is False
    plugin._last_activity["private:1"] = time.time() - 20 * 60
    assert plugin._skip_recent_activity("private:1", 10 * 60) is False


def test_idle_minutes_come_from_the_plugin_config(tmp_path, monkeypatch):
    from plugins.waifu_mode import config as waifu_config
    path = tmp_path / "config.yaml"
    path.write_text("continuation:\n  idle_minutes: 0\n  context_messages: 4\n"
                    "  generic_fallback: send\n", encoding="utf-8")
    monkeypatch.setattr(waifu_config, "CONFIG_PATH", path)
    monkeypatch.setattr(waifu_config, "_CACHE", {"key": None, "config": None})
    plugin = _quiet_plugin(tmp_path)
    options = plugin.opening_options()
    assert options["idle_minutes"] == 0
    assert options["context_messages"] == 4
    assert options["generic_fallback"] == "send"
    # Out-of-range values are clamped instead of trusted.
    path.write_text("continuation:\n  generic_retry: 99\n  context_chars: 1\n", encoding="utf-8")
    monkeypatch.setattr(waifu_config, "_CACHE", {"key": None, "config": None})
    options = plugin.opening_options()
    assert options["generic_retry"] == 3
    assert options["context_chars"] == 200


def test_generic_greeting_is_detected_but_real_content_is_not():
    from plugins.qq_adapter.companion import is_generic_opening
    for text in ("晚上好", "晚上好，今天累不累", "早安呀", "在吗？", "今天过得怎么样"):
        assert is_generic_opening(text) is True, text
    for text in ("火锅还是烧烤？我投火锅", "刚把碗洗完，好撑", "你说的那本书我看到了", ""):
        assert is_generic_opening(text) is False, text


def test_transcript_keeps_recent_turns_and_marks_the_cut():
    from plugins.qq_adapter.companion import transcript_lines
    now = 10_000.0
    entries = [
        {"role": "user", "text": "在吗", "timestamp": now - 3600},
        {"role": "assistant", "text": "在的", "timestamp": now - 3590},
        {"role": "user", "text": "晚饭吃火锅", "timestamp": now - 120},
    ]
    lines = transcript_lines(entries, max_messages=2, now=now).splitlines()
    assert lines[0] == "（更早的对话已省略）"
    assert lines[1] == "[你]（59 分钟前）: 在的"
    assert lines[2] == "[对方]（2 分钟前）: 晚饭吃火锅"
    # A char budget also cuts, and never yields an empty transcript.
    assert transcript_lines(entries, max_messages=10, max_chars=10, now=now).startswith("（更早的对话已省略）")
    assert transcript_lines([], now=now) == "（暂无近期消息）"


def test_companion_prompt_carries_the_recent_exchange():
    from plugins.qq_adapter.companion import (
        build_companion_request, companion_values, transcript_lines)
    entries = [
        {"role": "user", "text": "晚上吃火锅", "timestamp": 60},
        {"role": "assistant", "text": "好呀，菌汤锅", "timestamp": 120},
    ]
    values = companion_values(datetime(2026, 12, 9, 21, 0), user_name="主人",
                              assistant_name="千雪", chat_name="group:1",
                              last_user_message="晚上吃火锅")
    request = build_companion_request(
        values=values, transcript=transcript_lines(entries, now=180),
        instruction="接着说点什么", platform="qq")
    assert "[对方]: 晚上吃火锅" in request or "[对方]（2 分钟前）: 晚上吃火锅" in request
    assert "[你]（1 分钟前）: 好呀，菌汤锅" in request
    assert "必须接着最后一轮往下说" in request
    assert "<qq_context>" in request
    web = build_companion_request(values=values, transcript="x",
                                  instruction="接着说点什么", platform="web")
    assert "<web_companion>" in web and "<qq_context>" not in web


class _CompanionAdapter:
    """Minimal QQ adapter surface used by ``send_companion_message``."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []
        self.sent = []

    def build(self):
        import threading
        from types import SimpleNamespace
        from plugins.qq_adapter.adapter import QQAdapter

        adapter = QQAdapter.__new__(QQAdapter)
        adapter.is_silent = lambda key: False
        adapter._self_ids = set()
        adapter._lock = threading.Lock()
        adapter._hook_manager = SimpleNamespace(emit=lambda *a, **kw: [])
        adapter.sessions = SimpleNamespace(
            get_session=lambda key: SimpleNamespace(active_mode_id="waifu"),
            profile_for=lambda key: SimpleNamespace(bot_name="千雪"),
            generate_companion_opening=self._generate)
        now = time.time()
        adapter._recent = {"private:1": [
            SimpleNamespace(text="晚饭吃火锅", is_self=False, name="主人",
                            user_id="1", timestamp=now - 60),
        ]}
        adapter._send_reply = self._send
        adapter._notify_reply_sent = lambda *args: None
        adapter._turn_lock = lambda key: __import__("asyncio").Lock()

        loop = __import__("asyncio").new_event_loop()
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        adapter._onebot = SimpleNamespace(loop=loop)
        self._loop, self._thread = loop, thread
        return adapter

    def _generate(self, key, prompt):
        self.prompts.append(prompt)
        return self.replies.pop(0) if self.replies else ""

    async def _send(self, context, text):
        self.sent.append(text)

    def run(self, adapter, **kwargs):
        assert adapter.send_companion_message("private:1", "", **kwargs)
        deadline = time.time() + 3
        while time.time() < deadline and not self.prompts:
            time.sleep(.01)
        while time.time() < deadline and not self.sent:
            time.sleep(.01)
        time.sleep(.05)  # let a second draft finish before we stop the loop
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=2)
        self._loop.close()
        return self.sent


def test_generic_opening_is_regenerated_with_the_conversation_context():
    helper = _CompanionAdapter(["晚上好，今天累不累", "火锅好吃吗？下次带上我"])
    sent = helper.run(helper.build(), options={"avoid_generic": True, "generic_retry": 1})
    assert sent == ["火锅好吃吗？下次带上我"]
    assert len(helper.prompts) == 2
    assert "上一版草稿被判成泛泛的寒暄" in helper.prompts[1]
    assert "晚饭吃火锅" in helper.prompts[1]


def test_generic_opening_is_dropped_when_it_stays_generic():
    helper = _CompanionAdapter(["晚上好呀", "今天累不累呀"])
    assert helper.run(helper.build(), options={"avoid_generic": True, "generic_retry": 1,
                                               "generic_fallback": "skip"}) == []


def test_disabling_the_guard_keeps_the_first_draft():
    helper = _CompanionAdapter(["晚上好，今天累不累"])
    sent = helper.run(helper.build(), options={"avoid_generic": False})
    assert sent == ["晚上好，今天累不累"]
    assert len(helper.prompts) == 1


def test_legacy_default_templates_migrate_once(tmp_path):
    import json
    from plugins.waifu_mode.store import DEFAULTS, LEGACY_TEMPLATES
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"templates": list(LEGACY_TEMPLATES[1])}), encoding="utf-8")
    store = CompanionStore(path)
    assert store.snapshot()["templates"] == DEFAULTS["templates"]
    assert store.snapshot()["templates_version"] == DEFAULTS["templates_version"]
    # A user-edited list is never touched.
    path.write_text(json.dumps({"templates": ["我自己的模板"]}), encoding="utf-8")
    assert CompanionStore(path).snapshot()["templates"] == ["我自己的模板"]


# ------------------------------------------------- scheduler vs settings saves


def test_editing_a_template_keeps_the_running_countdown(tmp_path):
    """面板每敲一个键就保存，保存不能把下一条主动消息再往后推。"""
    plugin = _quiet_plugin(tmp_path)
    deadline = time.time() + 600
    plugin._next_at = deadline
    plugin.schedule.next_trigger_at = deadline
    plugin.save_settings({"templates": ["在干嘛呀？"]})
    assert plugin._next_at == deadline
    assert plugin.schedule.next_trigger_at == deadline


def test_editing_the_interval_refits_instead_of_rerolling(tmp_path):
    plugin = _quiet_plugin(tmp_path, proactive_min_minutes=45, proactive_max_minutes=120)
    plugin._next_at = time.time() + 3 * 3600      # beyond the new ceiling
    plugin.schedule.next_trigger_at = plugin._next_at
    plugin.save_settings({"proactive_min_minutes": 30, "proactive_max_minutes": 60})
    assert time.time() + 29 * 60 <= plugin._next_at <= time.time() + 61 * 60
    assert plugin.schedule.next_trigger_at == plugin._next_at


def test_switching_proactive_back_on_starts_a_fresh_window(tmp_path):
    plugin = _quiet_plugin(tmp_path, proactive_enabled=False)
    plugin._next_at = 0
    plugin.save_settings({"proactive_enabled": True})
    now = time.time()
    assert now + 44 * 60 <= plugin._next_at <= now + 121 * 60
    assert plugin.schedule.next_trigger_at == plugin._next_at


def test_default_store_paths_stay_out_of_the_live_data_dir(monkeypatch, tmp_path):
    """测试（或 CHIYUKI_WAIFU_DATA_DIR）不能写到线上的 schedule.json。"""
    from plugins.waifu_mode.store import ScheduleStore
    monkeypatch.setenv("CHIYUKI_WAIFU_DATA_DIR", str(tmp_path))
    assert ScheduleStore().path == tmp_path / "schedule.json"
    monkeypatch.delenv("CHIYUKI_WAIFU_DATA_DIR")
    monkeypatch.setenv("CHIYUKI_TESTING", "1")
    path = ScheduleStore().path
    assert path.name == "schedule.json"
    assert "chiyuki-waifu-test-" in str(path)
    assert "data/plugin_data" not in str(path)


def _tick_loop_once(plugin):
    """Run one scheduler tick without the real 5s sleep."""
    ticks = iter([False, False, True])
    plugin._stop = SimpleNamespace(wait=lambda seconds: next(ticks, True))
    plugin._loop()


def test_web_toggle_off_silences_proactive_messages(tmp_path):
    plugin = _quiet_plugin(tmp_path)
    plugin.store.update({"targets": {"web:abc": False}})
    plugin._next_at = 0
    calls = []
    plugin._web_manager = lambda: SimpleNamespace(
        get_session=lambda sid: SimpleNamespace(active_mode_id="waifu"))
    plugin._web_runtime = (
        lambda sid, text, prompt, on_sent=None:
        calls.append(sid) or (on_sent() if on_sent else None) or True)
    _tick_loop_once(plugin)
    assert calls == []


def test_web_toggle_on_still_speaks(tmp_path):
    plugin = _quiet_plugin(tmp_path)
    plugin.store.update({"targets": {"web:abc": True}})
    plugin._next_at = 0
    calls = []
    plugin._web_manager = lambda: SimpleNamespace(
        get_session=lambda sid: SimpleNamespace(active_mode_id="waifu"))
    plugin._web_runtime = (
        lambda sid, text, prompt, on_sent=None:
        calls.append(sid) or (on_sent() if on_sent else None) or True)
    _tick_loop_once(plugin)
    assert calls == ["abc"]
