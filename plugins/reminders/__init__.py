"""``reminders`` plugin — scheduled reminders, alarms and memos.

The model gets three tools (``reminder_create`` / ``reminder_list`` /
``reminder_cancel``) so anyone chatting with it can say "明天早上八点提醒我
吃药" and have it actually happen. Administrators additionally get a
``/remind`` slash command for direct CRUD.

A daemon thread polls the store; when a reminder is due it is pushed to the
QQ chat chosen when it was created (the group it was asked in, or the
requester's private chat). Reminders born on the WebUI / CLI cannot be pushed
out of band, so they are injected into that session's next turn instead.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("reminders")

import importlib
import sys
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from src.plugin import Plugin, PluginContext, ContextInjection
from src.tools import ToolDef
from src.commands import Command
from src.logger import get_logger
from src.session_context import get_active_session

from . import schedule as sched
from .config import load_config
from .store import (ReminderStore, STATUS_ACTIVE, STATUS_CANCELLED, STATUS_FAILED,
                    STATUS_FIRED, new_id)

log = get_logger("reminders")

TARGET_CURRENT = "current"
TARGET_PRIVATE = "private"
TARGET_GROUP = "group"
_TARGETS = (TARGET_CURRENT, TARGET_PRIVATE, TARGET_GROUP)

_HELP_WORDS = ("help", "帮助", "?", "-h", "--help")  # i18n: keep - command grammar
_LIST_WORDS = ("list", "ls", "列表")  # i18n: keep
_REMOVE_WORDS = ("remove", "rm", "del", "delete", "cancel", "删除", "取消")  # i18n: keep
_CLEAR_WORDS = ("clear", "清空")  # i18n: keep
_TEST_WORDS = ("test", "测试")  # i18n: keep
_ME_WORDS = ("me", "dm", "私聊")  # i18n: keep


def _fmt_stamp(stamp: float) -> str:
    try:
        return datetime.fromtimestamp(float(stamp or 0)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return "-"


class RemindersPlugin(Plugin):
    name = "reminders"
    description = _i18n_t("reminders_desc", "定时提醒：到点在 QQ 群/私聊提醒（reminder_create 等工具 + /remind 命令）")
    help_icon = "⏰"
    help_title = _i18n_t("reminders_title", "提醒")

    def __init__(self):
        self._ctx: Optional[PluginContext] = None
        self._cfg: Dict[str, Any] = {}
        self._store = ReminderStore()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._sending: set = set()

    # ------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        self._cfg = load_config()
        self._store.load()
        if self._store.prune(int(self._cfg.get("keep_fired_days", 7))):
            self._store.save()
        self._resync()
        self._register_tools(ctx)
        self._register_commands(ctx)
        ctx.hook_manager.on("message:context_injections", self._inject_pending, owner=self)
        self._start()
        log.info(_i18n_t("reminders_loaded", "reminders plugin loaded ({0} active)"),
                 len(self._store.active()))

    def on_config_reload(self, ctx: PluginContext):
        """Re-read config in place; the scheduler thread keeps running."""
        self._cfg = load_config()
        if not self._cfg.get("enabled", True):
            self._stop.set()
        else:
            self._start()

    def on_unload(self, ctx: PluginContext):
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3)

    def _resync(self) -> None:
        """Recompute schedules after downtime so nothing fires in a burst."""
        now = time.time()
        retry_window = max(1, int(self._cfg.get("retry_minutes", 60))) * 60
        changed = False
        for item in self._store.active():
            spec = sched.WhenSpec.from_dict(item.get("when"))
            next_at = float(item.get("next_run") or 0)
            touched = False
            if spec is None:
                item["status"] = STATUS_FAILED
                item["finished_at"] = now
                item["next_run"] = None
                touched = True
            elif spec.kind != "once" and next_at < now - 60:
                item["next_run"] = self._stamp(sched.next_run(spec, datetime.now()))
                touched = True
            elif spec.kind == "once" and next_at < now - retry_window:
                item["status"] = STATUS_FAILED
                item["finished_at"] = now
                item["next_run"] = None
                item["note"] = "missed while offline"
                touched = True
            if touched:
                self._store.update(item)
                changed = True
        if changed:
            self._store.save()

    # ----------------------------------------------------------- scheduler

    def _start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="reminders-scheduler",
                                        daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        interval = max(5, int(self._cfg.get("poll_interval", 20) or 20))
        while not self._stop.wait(interval):
            interval = max(5, int(self._cfg.get("poll_interval", 20) or 20))
            if not self._cfg.get("enabled", True):
                continue
            try:
                self._tick()
            except Exception:
                log.exception(_i18n_t("reminders_tick_error", "reminders scheduler tick failed"))

    def _tick(self, now: Optional[float] = None) -> int:
        """Fire everything that is due. Returns how many reminders were handled."""
        now = time.time() if now is None else now
        fired = 0
        for item in self._store.due(now):
            if not self._cfg.get("enabled", True):
                break
            self._fire(item, now)
            fired += 1
        return fired

    def _fire(self, item: Dict[str, Any], now: float) -> None:
        reminder_id = str(item.get("id"))
        if reminder_id in self._sending:
            return
        self._sending.add(reminder_id)
        try:
            delivered = self._deliver(item)
        finally:
            self._sending.discard(reminder_id)

        if not delivered:
            item["fail_count"] = int(item.get("fail_count", 0)) + 1
            first_miss = float(item.get("first_miss_at") or 0) or now
            item["first_miss_at"] = first_miss
            window = max(1, int(self._cfg.get("retry_minutes", 60))) * 60
            if now - first_miss > window:
                item["status"] = STATUS_FAILED
                item["finished_at"] = now
                item["next_run"] = None
                item["note"] = "delivery failed"
                log.warning(_i18n_t("reminders_gave_up", "reminders: gave up on {0} after repeated failures"), reminder_id)
            self._store.update(item)
            self._store.save()
            return

        item["pending"] = item.get("target", {}).get("platform") != "qq"
        item["last_fired_at"] = now
        item["fire_count"] = int(item.get("fire_count", 0)) + 1
        item["fail_count"] = 0
        item.pop("first_miss_at", None)
        spec = sched.WhenSpec.from_dict(item.get("when"))
        if spec is not None and spec.kind != "once":
            item["next_run"] = self._stamp(sched.next_run(spec, datetime.fromtimestamp(now + 1)))
        else:
            item["status"] = STATUS_FIRED
            item["next_run"] = None
            item["finished_at"] = now
        self._store.update(item)
        self._store.save()

    def _deliver(self, item: Dict[str, Any]) -> bool:
        """Push one reminder. ``False`` means "try again later"."""
        target = item.get("target") or {}
        if target.get("platform") != "qq":
            return True  # injected into the session's next turn by ``_inject_pending``
        adapter = self._adapter()
        chat_cls = self._chat_context_class()
        if adapter is None or chat_cls is None:
            return False
        key = str(target.get("session") or "")
        key = key[len("qq:"):] if key.startswith("qq:") else key
        message_type = str(target.get("type") or ("group" if key.startswith("group:") else "private"))
        chat = chat_cls(
            adapter=adapter, key=key, message_type=message_type,
            user_id=str(target.get("user_id") or target.get("created_by") or ""),
            group_id=(str(target.get("group_id") or "") or None) if message_type == "group" else None,
            last_message_id="",
        )
        try:
            return bool(adapter.send_text(chat, self._render_fire(item)))
        except Exception as exc:
            log.warning(_i18n_t("reminders_send_failed", "reminders: send failed for {0}: {1}"),
                        item.get("id"), exc)
            return False

    # ---------------------------------------------------------- environment

    def _adapter(self):
        manager = getattr(self._ctx, "plugin_manager", None) if self._ctx else None
        for plugin in getattr(manager, "plugins", None) or []:
            if getattr(plugin, "name", "") == "qq_adapter":
                return getattr(plugin, "_adapter", None) or getattr(plugin, "adapter", None)
        return None

    @staticmethod
    def _chat_context_class():
        for name in ("qq_adapter.adapter", "plugins.qq_adapter.adapter"):
            module = sys.modules.get(name)
            cls = getattr(module, "ChatContext", None) if module else None
            if cls is not None:
                return cls
        try:
            return importlib.import_module("qq_adapter.adapter").ChatContext
        except Exception:
            return None

    def _current_chat(self) -> Dict[str, str]:
        """Where the running turn lives: platform, session (umo), type, ids."""
        adapter = self._adapter()
        chat = adapter.current_chat() if adapter is not None else None
        if chat is not None and getattr(chat, "key", ""):
            message_type = str(getattr(chat, "message_type", "") or "")
            group_id = str(getattr(chat, "group_id", "") or "") if message_type == "group" else ""
            return {"platform": "qq", "session": f"qq:{chat.key}", "type": message_type,
                    "user_id": str(getattr(chat, "user_id", "") or ""), "group_id": group_id}
        umo = str(getattr(get_active_session(), "umo", "") or "")
        if umo.startswith("qq:"):
            kind, _, ident = umo[3:].partition(":")
            return {"platform": "qq", "session": umo, "type": kind,
                    "user_id": "", "group_id": ident if kind == "group" else ""}
        if umo.startswith("web:session:"):
            return {"platform": "web", "session": umo, "type": "", "user_id": "", "group_id": ""}
        return {"platform": "cli", "session": umo or "cli:local:default",
                "type": "", "user_id": "", "group_id": ""}

    @staticmethod
    def _resolve_target(kind: str, chat: Dict[str, str]) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
        kind = str(kind or TARGET_CURRENT).strip().lower()
        if kind not in _TARGETS:
            return None, _i18n_t("reminders_bad_target", "未知的发送目标：{0}", kind)
        if kind == TARGET_CURRENT:
            return dict(chat), None
        if chat.get("platform") != "qq":
            return dict(chat), None  # web / cli have only one place to speak
        if kind == TARGET_GROUP:
            if chat.get("type") != "group":
                return None, _i18n_t("reminders_not_in_group", "当前不在群里，无法发到群聊。")
            return dict(chat), None
        user_id = chat.get("user_id", "")
        if not user_id:
            return None, _i18n_t("reminders_no_user", "不知道你的 QQ 号，无法私聊。")
        return {"platform": "qq", "session": f"qq:private:{user_id}", "type": "private",
                "user_id": user_id, "group_id": ""}, None

    @staticmethod
    def _stamp(value: Optional[datetime]) -> float:
        return value.timestamp() if value else time.time() + 86400

    # --------------------------------------------------------------- create

    def _create(self, content: str, when: str, target_kind: str = TARGET_CURRENT,
                mention: Optional[bool] = None, chat: Optional[Dict[str, str]] = None,
                spec: Optional[sched.WhenSpec] = None) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        content = str(content or "").strip()
        if not content:
            return None, _i18n_t("reminders_no_content", "提醒内容不能为空。")
        if spec is None:
            spec, reason = sched.parse_when(when)
            if spec is None:
                if reason == "past":
                    return None, _i18n_t("reminders_time_past", "这个时间已经过去了：{0}", when)
                return None, _i18n_t("reminders_bad_time", "看不懂这个时间：「{0}」。可以写 20:30、明天早上8点、30分钟后、每天 8:00、每周一三五 9:00、每30分钟。", when)
        chat = chat or self._current_chat()
        target, error = self._resolve_target(target_kind, chat)
        if error:
            return None, error
        active = self._store.active()
        limit = int(self._cfg.get("max_active", 200) or 200)
        if limit > 0 and len(active) >= limit:
            return None, _i18n_t("reminders_too_many", "有效提醒已达上限（{0} 条），先删掉一些吧。", limit)
        next_at = sched.next_run(spec)
        if next_at is None:
            return None, _i18n_t("reminders_time_past", "这个时间已经过去了：{0}", when)
        want_mention = self._cfg.get("mention_in_group", True) if mention is None else bool(mention)
        record = {
            "id": new_id(),
            "content": content,
            "when": spec.to_dict(),
            "target": target,
            "created_by": chat.get("user_id", ""),
            "created_in": chat.get("session", ""),
            "mention": bool(want_mention and target.get("type") == "group" and chat.get("user_id")),
            "status": STATUS_ACTIVE,
            "next_run": next_at.timestamp(),
            "created_at": time.time(),
            "last_fired_at": 0,
            "fire_count": 0,
            "pending": False,
            "fail_count": 0,
            "finished_at": 0,
        }
        self._store.add(record)
        self._store.save()
        return record, None

    # --------------------------------------------------------------- render

    def _render_fire(self, item: Dict[str, Any]) -> str:
        spec = sched.WhenSpec.from_dict(item.get("when"))
        text = f"{self._cfg.get('prefix', '⏰')} " + _i18n_t("reminders_fire", "提醒：{0}", item.get("content", ""))
        if spec is not None and spec.kind != "once":
            text += "\n" + _i18n_t("reminders_fire_repeat", "（{0}）", sched.describe(spec))
        if item.get("mention") and item.get("created_by"):
            text = f'<mention qq="{item["created_by"]}"/> ' + text
        return text

    def _render_list(self, items: List[Dict[str, Any]], title: str) -> str:
        if not items:
            return _i18n_t("reminders_list_empty", "📭 {0}：没有提醒。", title)
        lines = [_i18n_t("reminders_list_title", "📋 {0}（{1}）", title, len(items))]
        for item in items:
            spec = sched.WhenSpec.from_dict(item.get("when"))
            when = sched.describe(spec) if spec else "?"
            target = item.get("target") or {}
            tail = ""
            if target.get("type") == "private":
                tail += " → " + _i18n_t("reminders_private", "私聊")
            if item.get("mention"):
                tail += " @" + _i18n_t("reminders_me", "我")
            status = ""
            if item.get("status") == STATUS_FIRED:
                status = " [" + _i18n_t("reminders_done", "已完成 {0}", _fmt_stamp(item.get("finished_at"))) + "]"
            elif item.get("status") == STATUS_CANCELLED:
                status = " [" + _i18n_t("reminders_cancelled_mark", "已取消") + "]"
            elif item.get("status") == STATUS_FAILED:
                status = " [" + _i18n_t("reminders_failed", "失败") + "]"
            next_text = ("" if item.get("status") != STATUS_ACTIVE or not item.get("next_run")
                         else _i18n_t("reminders_next", "下次 {0}  ", _fmt_stamp(item.get("next_run"))))
            lines.append(f"  {item.get('id')}  {when}  {next_text}{item.get('content', '')}{tail}{status}")
        return "\n".join(lines)

    def _session_items(self, chat: Optional[Dict[str, str]] = None,
                       include_finished: bool = False) -> List[Dict[str, Any]]:
        """Reminders that belong to this chat: sent here, or asked for here."""
        chat = chat or self._current_chat()
        session = chat.get("session", "")
        items = self._store.all() if include_finished else self._store.active()
        return sorted((item for item in items
                       if session and session in ((item.get("target") or {}).get("session"),
                                                  item.get("created_in"))),
                      key=lambda item: float(item.get("next_run") or 0))

    # ----------------------------------------------------------------- tools

    def _register_tools(self, ctx: PluginContext) -> None:
        ctx.tool_registry.register(ToolDef(
            name="reminder_create",
            description=_i18n_t(
                "reminders_tool_create",
                "创建一条定时提醒（闹钟/备忘录）。到点后会自动把内容发到指定会话：默认发到用户当前所在的"
                "会话（群聊或私聊）；target=private 则私聊提醒提问的人，target=group 发到当前群。"
                "when 支持一次性（\"20:30\"、\"明天早上8点\"、\"30分钟后\"、\"2026-12-31 23:59\"）"
                "和重复（\"每天 8:00\"、\"每周一三五 9:00\"、\"每月1号 9:00\"、\"每30分钟\"）。"
                "用户说\"提醒我/到点叫我/闹钟\"时用它。"),
            parameters={"type": "object", "properties": {
                "content": {"type": "string", "description": _i18n_t("reminders_p_content", "要提醒的内容")},
                "when": {"type": "string", "description": _i18n_t(
                    "reminders_p_when", "什么时候提醒，例如 \"20:30\"、\"明天 8:00\"、\"30分钟后\"、\"每天 7:30\"、\"每周一 9:00\"")},
                "target": {"type": "string", "enum": list(_TARGETS), "description": _i18n_t(
                    "reminders_p_target", "发到哪里：current=当前会话（默认）；private=私聊提问的人；group=当前群")},
                "mention": {"type": "boolean", "description": _i18n_t(
                    "reminders_p_mention", "群聊里是否 @ 设置提醒的人，默认 true")},
            }, "required": ["content", "when"]},
            handler=self._tool_create,
        ), owner=self)

        ctx.tool_registry.register(ToolDef(
            name="reminder_list",
            description=_i18n_t("reminders_tool_list", "查看提醒列表。scope=chat（默认）只看当前会话的，mine=当前用户创建的，all=全部。"),
            parameters={"type": "object", "properties": {
                "scope": {"type": "string", "enum": ["chat", "mine", "all"], "description": _i18n_t("reminders_p_scope", "范围")},
            }},
            handler=self._tool_list,
        ), owner=self)

        ctx.tool_registry.register(ToolDef(
            name="reminder_cancel",
            description=_i18n_t("reminders_tool_cancel", "删除一条提醒（id 可用 reminder_list 查到，可只写前几位）。"),
            parameters={"type": "object", "properties": {
                "id": {"type": "string", "description": _i18n_t("reminders_p_id", "提醒 id")},
            }, "required": ["id"]},
            handler=self._tool_cancel,
        ), owner=self)

    def _tool_create(self, content: str, when: str, target: str = TARGET_CURRENT,
                     mention: Optional[bool] = None) -> str:
        record, error = self._create(content, when, target, mention)
        if error:
            return error
        spec = sched.WhenSpec.from_dict(record["when"])
        where = (_i18n_t("reminders_private", "私聊") if record["target"].get("type") == "private"
                 else (_i18n_t("reminders_group", "群聊") if record["target"].get("type") == "group"
                       else _i18n_t("reminders_here", "当前会话")))
        return _i18n_t("reminders_created",
                       "✅ 已设置提醒（{0} → {1}）：{2}\n   id：{3}  下次：{4}",
                       sched.describe(spec), where, record["content"], record["id"],
                       _fmt_stamp(record["next_run"]))

    def _tool_list(self, scope: str = "chat") -> str:
        chat = self._current_chat()
        items = self._scoped(scope, chat)
        title = {"mine": _i18n_t("reminders_scope_mine", "我创建的提醒"),
                 "all": _i18n_t("reminders_scope_all", "全部提醒")}.get(
                     str(scope or "chat").lower(), _i18n_t("reminders_scope_chat", "当前会话的提醒"))
        return self._render_list(items, title)

    def _tool_cancel(self, id: str) -> str:  # noqa: A002 - tool parameter name
        return self._cancel(str(id or ""))

    def _scoped(self, scope: str, chat: Dict[str, str]) -> List[Dict[str, Any]]:
        scope = str(scope or "chat").lower()
        if scope == "all":
            items = self._store.active()
        elif scope == "mine":
            user = chat.get("user_id", "")
            items = [item for item in self._store.active()
                     if user and item.get("created_by") == user]
        else:
            return self._session_items(chat)
        return sorted(items, key=lambda item: float(item.get("next_run") or 0))

    def _cancel(self, key: str) -> str:
        matched = self._store.find(key)
        if not matched:
            return _i18n_t("reminders_not_found", "没有找到 id 为「{0}」的提醒。", key)
        for item in matched:
            self._store.remove(item["id"])
        self._store.save()
        if len(matched) == 1:
            return _i18n_t("reminders_cancelled", "🗑️ 已删除：{0}", matched[0].get("content", ""))
        return _i18n_t("reminders_cancelled_many", "🗑️ 已删除 {0} 条提醒。", len(matched))

    # -------------------------------------------------------------- commands

    def _register_commands(self, ctx: PluginContext) -> None:
        ctx.command_registry.register(Command(
            name="remind",
            description=_i18n_t("reminders_cmd_desc", "定时提醒（管理员）"),
            handler=self._command_remind,
            aliases=["reminder", "提醒"],
            subcommands=[
                ("", _i18n_t("reminders_sub_default", "显示帮助（默认）")),
                (_i18n_t("reminders_sub_add", "<时间> <内容>"), _i18n_t("reminders_sub_add_d", "添加提醒，发到当前会话")),
                (_i18n_t("reminders_sub_me_syntax", "me <时间> <内容>"), _i18n_t("reminders_sub_me_d", "添加提醒，到点私聊我")),
                ("list", _i18n_t("reminders_sub_list_d", "列出当前会话的提醒")),
                ("remove <id>", _i18n_t("reminders_sub_remove_d", "删除一条提醒")),
                ("clear", _i18n_t("reminders_sub_clear_d", "清空当前会话的提醒")),
                (_i18n_t("reminders_sub_test_syntax", "test [内容]"), _i18n_t("reminders_sub_test_d", "立即发一条测试提醒")),
            ],
            examples=[_i18n_t("reminders_ex1", "/remind 20:30 喝水"),
                      _i18n_t("reminders_ex2", "/remind 明天早上8点 开会"),
                      _i18n_t("reminders_ex3", "/remind me 30分钟后 取快递"),
                      _i18n_t("reminders_ex4", "/remind 每天 7:30 吃药")],
            note=_i18n_t("reminders_note", "时间写法：20:30 / 明天 8:00 / 下周一 9:00 / 30分钟后 / 每天 8:00 / 每周一三五 9:00 / 每30分钟。"
                       "id 可只写前几位。AI 也能通过 reminder_create 工具替普通用户设置提醒。"),
        ), owner=self)

    def _usage(self) -> str:
        from src.command_help import usage_for_owner
        return usage_for_owner(self._ctx, "remind",
                               _i18n_t("reminders_usage", "用法：/remind [me] <时间> <内容> | list | remove <id> | clear | test"))

    def _command_remind(self, args: List[str]) -> str:
        args = [str(a).strip() for a in (args or []) if str(a).strip()]
        if not args or args[0].lower() in _HELP_WORDS:
            return self._usage()
        action = args[0].lower()
        chat = self._current_chat()

        if action in _LIST_WORDS:
            return self._render_list(self._session_items(chat), _i18n_t("reminders_scope_chat", "当前会话的提醒"))

        if action in _REMOVE_WORDS:
            if len(args) < 2:
                return self._usage()
            return self._cancel(args[1])

        if action in _CLEAR_WORDS:
            items = self._session_items(chat)
            for item in items:
                self._store.remove(item["id"])
            self._store.save()
            return _i18n_t("reminders_cleared", "🧹 已清空当前会话的 {0} 条提醒。", len(items))

        if action in _TEST_WORDS:
            return self._command_test(" ".join(args[1:]))

        target_kind = TARGET_CURRENT
        if action in _ME_WORDS:
            target_kind = TARGET_PRIVATE
            args = args[1:]
            if not args:
                return self._usage()
            action = args[0].lower()
            if action in _HELP_WORDS:
                return self._usage()

        # The time may span several words ("明天 早上 8点"): try the longest
        # split first so "每天 8:00 吃药" is not read as "每天" + "8:00 吃药".
        for take in range(min(3, len(args) - 1), 0, -1):
            when_text = " ".join(args[:take])
            content = " ".join(args[take:]).strip()
            if not content:
                continue
            spec, reason = sched.parse_when(when_text)
            if spec is None:
                continue
            record, error = self._create(content, when_text, target_kind, chat=chat, spec=spec)
            if error:
                return error
            return self._tool_create_report(record)
        return _i18n_t("reminders_bad_time_cmd",
                       "看不懂这个时间：「{0}」。可以写 20:30、明天早上8点、30分钟后、每天 8:00、每周一三五 9:00。\n{1}",
                       " ".join(args[:2]), self._usage())

    def _command_test(self, content: str) -> str:
        chat = self._current_chat()
        item = {"id": "test", "content": content or _i18n_t("reminders_test_content", "这是一条测试提醒"),
                "when": {"kind": "once"}, "target": chat, "created_by": chat.get("user_id", ""),
                "mention": False}
        if chat.get("platform") != "qq":
            return _i18n_t("reminders_test_non_qq", "✅ 调度器正常。当前不是 QQ 会话，到点提醒会在你下一轮对话时转达。")
        ok = self._deliver(item)
        return (_i18n_t("reminders_test_ok", "✅ 测试提醒已发送。") if ok
                else _i18n_t("reminders_test_fail", "❌ 发送失败：QQ 适配器未连接或该会话不可用。"))

    def _tool_create_report(self, record: Dict[str, Any]) -> str:
        spec = sched.WhenSpec.from_dict(record["when"])
        where = (_i18n_t("reminders_private", "私聊") if record["target"].get("type") == "private"
                 else (_i18n_t("reminders_group", "群聊") if record["target"].get("type") == "group"
                       else _i18n_t("reminders_here", "当前会话")))
        return _i18n_t("reminders_created",
                       "✅ 已设置提醒（{0} → {1}）：{2}\n   id：{3}  下次：{4}",
                       sched.describe(spec), where, record["content"], record["id"],
                       _fmt_stamp(record["next_run"]))

    # ------------------------------------------------------------ injection

    def _inject_pending(self, message: str = "", platform: str = "") -> Optional[ContextInjection]:
        """Hand fired reminders to the model on WebUI / CLI, where nothing else can push."""
        chat = self._current_chat()
        if chat.get("platform") == "qq":
            return None
        items = self._store.pending_for(chat.get("session", ""))
        if not items:
            return None
        lines = [_i18n_t("reminders_inject_head",
                         "以下是刚刚到点的提醒，请现在转达给用户（保留内容和时间，语气可以自然一些）：")]
        for item in items:
            spec = sched.WhenSpec.from_dict(item.get("when"))
            when = f"（{sched.describe(spec)}）" if spec is not None and spec.kind != "once" else ""
            lines.append(f"- [{_fmt_stamp(item.get('last_fired_at'))}] {item.get('content', '')}{when}")
            item["pending"] = False
            item["delivered_at"] = time.time()
            self._store.update(item)
        self._store.save()
        return ContextInjection(tag="due_reminders", content="\n".join(lines), position="after")
