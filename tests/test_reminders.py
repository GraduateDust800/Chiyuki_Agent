"""Tests for the ``reminders`` plugin: time parsing, store, commands, tools,
delivery to QQ and the WebUI/CLI injection fallback."""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "plugins"))

from src.commands import CommandRegistry  # noqa: E402
from src.hooks import HookManager  # noqa: E402
from src.session_context import bind_session  # noqa: E402
from src.tools import ToolRegistry  # noqa: E402

import reminders  # noqa: E402
from reminders import schedule as sched  # noqa: E402
from reminders.store import ReminderStore  # noqa: E402

NOW = datetime(2026, 12, 26, 10, 0, 0)  # a Saturday


# --------------------------------------------------------------------- time

@pytest.mark.parametrize("text,kind,desc", [
    ("20:30", "once", "2026-12-26 20:30:00"),
    ("8点", "once", "2026-12-27 08:00:00"),
    ("下午3点", "once", "2026-12-26 15:00:00"),
    ("晚上8点半", "once", "2026-12-26 20:30:00"),
    ("晚上12点", "once", "2026-12-27 00:00:00"),
    ("明天早上8点", "once", "2026-12-27 08:00:00"),
    ("大后天 09:30", "once", "2026-12-29 09:30:00"),
    ("明天", "once", "2026-12-27 09:00:00"),
    ("2026-12-27 09:00", "once", "2026-12-27 09:00:00"),
    ("周一 8:00", "once", "2026-12-28 08:00:00"),
    ("下周三 18:00", "once", "2026-12-30 18:00:00"),
    ("30分钟后", "once", "2026-12-26 10:30:00"),
    ("1小时20分钟后", "once", "2026-12-26 11:20:00"),
    ("in 45 minutes", "once", "2026-12-26 10:45:00"),
    ("每天 8:00", "daily", "每天 08:00"),
    ("每周一三五 8:00", "weekly", "每周一三五 08:00"),
    ("每月1号 9:00", "monthly", "每月1号 09:00"),
    ("每30分钟", "interval", "每 30 分钟"),
    ("every 2 hours", "interval", "每 2 小时"),
])
def test_parse_when(text, kind, desc):
    spec, error = sched.parse_when(text, NOW)
    assert error is None, error
    assert spec.kind == kind
    assert sched.describe(spec) == desc


@pytest.mark.parametrize("text", ["", "abc", "8点61分", "2026-13-01 10:00", "每月31号 9:00", "今天 9:00"])
def test_parse_when_rejects(text):
    spec, error = sched.parse_when(text, NOW)
    assert spec is None
    assert error


def test_next_run_weekly_skips_passed_slot():
    spec, _ = sched.parse_when("每周六 8:00", NOW)
    assert sched.next_run(spec, NOW) == datetime(2027, 1, 2, 8, 0)


def test_time_must_consume_rest():
    spec, error = sched.parse_when("8:00 吃药", NOW)
    assert spec is None and error == "bad_time"


# -------------------------------------------------------------------- store

def test_store_roundtrip(tmp_path):
    store = ReminderStore(tmp_path / "r.json")
    store.add({"id": "a1", "status": "active", "next_run": 5})
    store.save()
    again = ReminderStore(tmp_path / "r.json")
    assert again.load() == 1
    assert again.get("a1")["next_run"] == 5
    assert again.find("a") == [again.get("a1")]
    assert again.remove("a1") is True
    assert again.find("a") == []


# ------------------------------------------------------------------ plugin

@dataclass
class FakeChat:
    adapter: object
    key: str
    message_type: str
    user_id: str
    group_id: str
    last_message_id: str = ""


class FakeAdapter:
    def __init__(self):
        self.sent = []
        self.ok = True
        self.chat = FakeChat(self, "group:123", "group", "10001", "123")

    def current_chat(self):
        from src.session_context import get_active_session
        umo = str(getattr(get_active_session(), "umo", "") or "")
        return self.chat if umo.startswith("qq:") else None

    def send_text(self, chat, text):
        if not self.ok:
            return False
        self.sent.append((chat.key, chat.message_type, text))
        return True


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    adapter = FakeAdapter()
    monkeypatch.setitem(sys.modules, "qq_adapter.adapter", SimpleNamespace(ChatContext=FakeChat))
    instance = reminders.RemindersPlugin()
    instance._store = ReminderStore(tmp_path / "reminders.json")
    ctx = SimpleNamespace(
        command_registry=CommandRegistry(), tool_registry=ToolRegistry(),
        hook_manager=HookManager(),
        plugin_manager=SimpleNamespace(plugins=[SimpleNamespace(name="qq_adapter", _adapter=adapter)]),
        i18n=None,
    )
    with bind_session(SimpleNamespace(umo="qq:group:123")):
        instance.on_load(ctx)
        yield instance, adapter, ctx
    instance.on_unload(ctx)


def test_command_add_list_remove(plugin):
    inst, adapter, ctx = plugin
    assert "已设置提醒" in inst._command_remind(["20:30", "喝水"])
    assert "私聊" in inst._command_remind(["me", "30分钟后", "取快递"])
    assert "每天" in inst._command_remind(["每天", "7:30", "吃药"])
    listing = inst._command_remind(["list"])
    assert listing.count("\n") == 3 and "→ 私聊" in listing
    reminder_id = inst._store.active()[0]["id"]
    assert "已删除" in inst._command_remind(["remove", reminder_id[:4]])
    assert len(inst._store.active()) == 2
    assert "看不懂这个时间" in inst._command_remind(["abc", "xxx"])
    assert "没有找到" in inst._command_remind(["remove", "zzzz"])


def test_command_permission_is_admin(plugin):
    _, _, ctx = plugin
    command = ctx.command_registry.unique_commands()[0]
    assert command.permission == "admin"
    assert {"reminder", "提醒"} <= set(command.aliases)


def test_tools_create_list_cancel(plugin):
    inst, _, ctx = plugin
    assert sorted(t["function"]["name"] for t in ctx.tool_registry.list_definitions()) == [
        "reminder_cancel", "reminder_create", "reminder_list"]
    assert "→ 私聊" in inst._tool_create("倒垃圾", "in 1h", target="private")
    assert "当前不在群里" not in inst._tool_create("倒垃圾", "in 1h", target="group")
    assert "提醒内容不能为空" in inst._tool_create("", "in 1h")
    assert "看不懂这个时间" in inst._tool_create("x", "sometime")
    listing = inst._tool_list("mine")
    assert "倒垃圾" in listing
    target = inst._store.active()[-1]["id"]
    assert "已删除" in inst._tool_cancel(target[:4])


def test_fire_delivers_to_qq_and_reschedules(plugin):
    inst, adapter, _ = plugin
    inst._command_remind(["20:30", "喝水"])
    inst._command_remind(["me", "30分钟后", "取快递"])
    inst._command_remind(["每天", "7:30", "吃药"])
    for item in inst._store.active():
        item["next_run"] = time.time() - 1
        inst._store.update(item)
    assert inst._tick() == 3
    keys = [entry[0] for entry in adapter.sent]
    assert keys.count("group:123") == 2 and "private:10001" in keys
    assert adapter.sent[0][2].startswith('<mention qq="10001"/> ⏰ 提醒：喝水')
    assert adapter.sent[1][2] == "⏰ 提醒：取快递"
    assert "（每天 07:30）" in adapter.sent[2][2]
    statuses = {item["content"]: item for item in inst._store.all()}
    assert statuses["喝水"]["status"] == "fired" and statuses["喝水"]["next_run"] is None
    assert statuses["吃药"]["status"] == "active" and statuses["吃药"]["next_run"] > time.time()
    assert inst._tick() == 0  # nothing double-fires


def test_delivery_failure_retries_then_gives_up(plugin):
    inst, adapter, _ = plugin
    adapter.ok = False
    record, _ = inst._create("失败测试", "in 1m")
    record["next_run"] = time.time() - 1
    inst._store.update(record)
    inst._tick()
    item = inst._store.get(record["id"])
    assert item["status"] == "active" and item["fail_count"] == 1
    item["first_miss_at"] = time.time() - 7200
    inst._store.update(item)
    inst._tick()
    assert inst._store.get(record["id"])["status"] == "failed"


def test_web_reminder_is_injected_next_turn(plugin):
    inst, adapter, _ = plugin
    with bind_session(SimpleNamespace(umo="web:session:abc")):
        record, error = inst._create("web 提醒", "in 1m")
        assert error is None and record["target"]["platform"] == "web"
        record["next_run"] = time.time() - 1
        inst._store.update(record)
        inst._tick()
        injection = inst._inject_pending()
        assert injection is not None and injection.tag == "due_reminders"
        assert "web 提醒" in injection.content
        assert inst._inject_pending() is None
    assert adapter.sent == []


def test_resync_marks_missed_one_shot_failed(plugin):
    inst, _, _ = plugin
    record, _ = inst._create("错过的", "in 1m")
    record["next_run"] = time.time() - 10 * 86400
    inst._store.update(record)
    inst._resync()
    assert inst._store.get(record["id"])["status"] == "failed"
