"""``silent_treatment`` — let the character cold-shoulder someone on QQ.

The idea: "冷暴力" as an in-character choice, not a moderation tool. The model
can decide mid-turn that it has had enough of a particular person, and from the
next messages on the adapter stops answering them — without pretending the
messages never arrived, and without losing the ability to come back.

How it plugs in
---------------
* The QQ adapter emits ``qq:before_reply`` for every planner decision (see
  ``plugins/qq_adapter/adapter.py``). This plugin answers with ``reply=False``
  to force silence, or with a ``direction`` hint to keep a *cold* reply curt.
  It never imports or monkey-patches the adapter; if the adapter is absent the
  plugin simply never fires.
* Rules are persisted in ``data/plugin_data/silent_treatment/targets.json`` and
  scoped either to one chat key (``group:<id>`` / ``private:<id>``) or to
  ``"*"`` (all chats).
* The model drives it through the ``silent_treatment`` tool; humans through the
  ``/cold`` command (alias ``/silent`` — per *person*, unlike the QQ adapter's
  chat-wide ``/mute``). Both share ``RuleStore`` so they see each other's changes.

Two intensities
---------------
* ``silent`` — do not answer at all, not even @s or private messages.
* ``cold``   — ignore ordinary group chatter, but a direct @ / private message
  still gets one or two words, with a "be cold" direction injected.

Safety valves (all configurable)
--------------------------------
* every rule expires (default 30 min; ``-1`` = permanent when allowed);
* ``give_in_after`` releases a rule after N unanswered messages, so the bot can
  finally break its silence with a curt line;
* while a rule is active the model is told *who* it is ignoring, so it does not
  accidentally answer that person in a later turn.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("silent_treatment")

import re
import time
from typing import Any, Dict, List, Optional

from src.commands import Command
from src.plugin import ContextInjection, Plugin, PluginContext, detect_platform
from src.tools import ToolDef
from src.logger import get_logger

from .config import load_config
from .store import (
    GLOBAL_CHAT,
    MODE_COLD,
    MODE_SILENT,
    MODES,
    Rule,
    RuleStore,
)

log = get_logger("silent_treatment")

_DIGITS_RE = re.compile(r"^\d{4,}$")
_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_PAREN_ID_RE = re.compile(r"[（(]\s*(\d{4,})\s*[)）]")

USAGE = (
    _i18n_t("silent_treatment_aa713abcb2", "冷暴力（冷处理）用法：\n"
    "  /cold                               查看当前名单\n"
    "  /cold <QQ号> [silent|cold] [分钟] [原因]   添加或覆盖规则\n"
    "  /cold stop <QQ号> [global]          解除（默认本会话，找不到再退到全局）\n"
    "  /cold clear [all]                   清空本会话（all=全部）\n"
    "silent=完全不回（连 @ 和私聊也不回）；cold=群里不理，被 @/私聊时冷淡地回一两个字。\n"
    "分钟留空用默认时长，-1 表示永久。\n"
    "「/silent」是 /cold 的别名（针对某个人）；想让机器人在整个聊天里都不说话，\n"
    "请用 QQ 适配器的 /mute。")
)


class SilentTreatmentPlugin(Plugin):
    name = "silent_treatment"
    description = (
        _i18n_t("silent_treatment_40665fcf9a", "冷暴力：允许 AI 在某些情况下对某人已读不回（依赖 QQ 适配器；"
        "silent=完全沉默，cold=只冷淡地回一句）")
    )
    help_icon = "🧊"
    help_title = _i18n_t("silent_treatment_8a97a01f5d", "冷处理")

    def __init__(self):
        self._ctx: Optional[PluginContext] = None
        self._cfg: Dict[str, Any] = load_config()
        self._store = RuleStore(
            max_recent=int((self._cfg.get("hints") or {}).get("max_recent_texts", 3) or 3)
        )

    # -------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        self._cfg = load_config()
        self._store.load()
        self._sync_static_targets()

        ctx.hook_manager.on("qq:before_reply", self._on_before_reply, owner=self)
        ctx.hook_manager.on("message:context_injections", self._inject_prompt,
                            owner=self)
        if (self._cfg.get("tools") or {}).get("enabled", True):
            self._register_tool(ctx)
        self._register_command(ctx)

        enabled = self._is_enabled()
        log.info(_i18n_t("silent_treatment_89455e7d43", "silent_treatment 插件已加载（enabled=%s，规则文件: %s）"),
                 enabled, self._store.path)

    def on_config_reload(self, ctx: PluginContext):
        self._cfg = load_config()
        self._store.max_recent = max(
            1, int((self._cfg.get("hints") or {}).get("max_recent_texts", 3) or 3))
        self._sync_static_targets()
        if (self._cfg.get("tools") or {}).get("enabled", True):
            self._register_tool(ctx)
        else:
            ctx.tool_registry.unregister("silent_treatment")
        log.info(_i18n_t("silent_treatment_3858be4fb3", "silent_treatment 配置已重载（enabled=%s）"), self._is_enabled())

    # ----------------------------------------------------------- registration

    def _register_tool(self, ctx: PluginContext) -> None:
        ctx.tool_registry.register(ToolDef(
            name="silent_treatment",
            description=(
                _i18n_t("silent_treatment_d62867c6b7", "冷暴力 / 已读不回：让机器人暂时不回应某个 QQ 用户，用沉默表达不满。"
                "action=ignore 开始（user_id 填上下文里昵称后面的 QQ 号）；"
                "action=stop 解除；action=list 查看当前名单。"
                "只有真的被对方惹烦、或你想用沉默表达态度时才用，正常聊天不要用。"
                "开始后从下一批消息起生效，本轮回复仍会照常发出。")
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["ignore", "stop", "list"],
                        "description": _i18n_t("silent_treatment_19e41f1bea", "操作类型"),
                    },
                    "user_id": {
                        "type": "string",
                        "description": _i18n_t("silent_treatment_779378e3cd", "目标 QQ 号（纯数字），ignore / stop 必填"),
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["silent", "cold"],
                        "description": (
                            _i18n_t("silent_treatment_6b532414fd", "silent=完全不回复（含 @ 与私聊）；"
                            "cold=群里普通消息不理，被 @ 或私聊时只冷淡地回一两个字")
                        ),
                    },
                    "duration_minutes": {
                        "type": "number",
                        "description": _i18n_t("silent_treatment_44f26673d0", "持续时长（分钟）：0=用默认时长，-1=永不自动解除"),
                    },
                    "scope": {
                        "type": "string",
                        "enum": ["chat", "global"],
                        "description": _i18n_t("silent_treatment_617f8a5f8a", "chat=只影响当前会话（默认），global=影响所有会话"),
                    },
                    "reason": {
                        "type": "string",
                        "description": _i18n_t("silent_treatment_0bd85f851c", "冷处理原因（可选，方便以后查看）"),
                    },
                },
                "required": ["action"],
            },
            handler=self._tool,
        ), owner=self)

    def _register_command(self, ctx: PluginContext) -> None:
        ctx.command_registry.register(Command(
            name="cold",
            description=_i18n_t("silent_treatment_7fcd093c35", "冷暴力名单：查看 / 添加 / 解除（依赖 QQ 适配器）"),
            handler=self._command,
            aliases=["silent", "冷处理", "冷暴力"],
            subcommands=[
                ("", _i18n_t("silent_treatment_2d02135d2d", "查看当前会话的名单（默认）")),
                (_i18n_t("silent_treatment_62a984c9ce", "<QQ号> [silent|cold] [分钟] [原因]"), _i18n_t("silent_treatment_127bfc643c", "添加或覆盖规则")),
                (_i18n_t("silent_treatment_3a9ff17cc9", "stop <QQ号> [global]"), _i18n_t("silent_treatment_8e9ecc8535", "解除对某人的冷处理")),
                ("clear [all]", _i18n_t("silent_treatment_62c0ed2113", "清空本会话（all=全部会话）")),
                ("list", _i18n_t("silent_treatment_670888b086", "查看名单")),
            ],
            examples=[_i18n_t("silent_treatment_58713cfcd4", "/cold 123456 cold 30 刷屏"), "/cold stop 123456"],
            note=(_i18n_t("silent_treatment_82a27b7661", "silent=完全不回（连 @ 和私聊也不回）；"
                  "cold=群里不理，被 @/私聊时冷淡地回一两个字。\n"
                  "分钟留空用默认时长，-1 表示永久。\n"
                  "「/silent」是本命令的别名，只针对某个人；"
                  "让整个聊天都不说话请用 QQ 适配器的 /mute。")),
        ), owner=self)

    # ------------------------------------------------------------------ hook

    def _inject_prompt(self, message: str = "", platform: Optional[str] = None,
                       **_kwargs: Any):
        """Tell the model the tool exists — only in QQ conversations."""
        if not self._is_enabled():
            return None
        cfg = self._cfg.get("prompt") or {}
        if not bool(cfg.get("enabled", True)):
            return None
        text = str(cfg.get("text") or "").strip()
        if not text:
            return None
        plat = platform or detect_platform(message)
        if plat != "qq":
            return None
        return ContextInjection(tag="silent_treatment", content=text, position="before")

    def _on_before_reply(self, key: str = "", pending: Optional[List[Any]] = None,
                         decision: Any = None, self_ids: Optional[List[str]] = None,
                         **_kwargs: Any) -> Optional[Dict[str, Any]]:
        """Answer the adapter's ``qq:before_reply``: silence or a cold nudge."""
        if not self._is_enabled():
            return None

        own = {str(x) for x in (self_ids or [])}
        by_user: Dict[str, List[Any]] = {}
        for message in pending or []:
            if getattr(message, "system", False):
                continue
            uid = str(getattr(message, "user_id", "") or "").strip()
            if not uid or uid in own:
                continue
            by_user.setdefault(uid, []).append(message)
        if not by_user:
            return None

        now = time.time()
        held: Dict[str, Rule] = {}
        silenced: Dict[str, Rule] = {}
        released: List[Rule] = []
        for uid, messages in by_user.items():
            rule = self._store.match(key, uid, now=now)
            if rule is None:
                continue
            if self._should_give_in(rule):
                # 被无视太久了，这次终于忍不住可以回一句（规则同时解除）。
                if self._store.release(rule):
                    released.append(rule)
                continue
            held[uid] = rule
            if self._is_silenced(rule, messages, own):
                silenced[uid] = rule

        if not held and not released:
            return None

        # 沉默的人不是「没看见消息」：他的消息计入 ignored_count，供 hints /
        # give_in_after 使用。即使这一批最终回复了别人，对他来说也还是没回。
        for uid, rule in list(silenced.items()):
            texts = [self._text(m) for m in by_user.get(uid, [])]
            silenced[uid] = self._store.note_ignored(rule, texts, now=now)
            held[uid] = silenced[uid]

        strict = str(self._cfg.get("strictness", "all") or "all").strip().lower()
        others = [uid for uid in by_user if uid not in silenced]
        block = bool(silenced) and (strict == "any" or not others)

        if block:
            names = "、".join(
                self._label(by_user.get(uid), rule) for uid, rule in silenced.items()
            )
            log.info(_i18n_t("silent_treatment_48838e30db", "冷处理生效 %s：%s（本批 %d 条）"), key, names,
                     sum(len(by_user.get(uid, [])) for uid in silenced))
            return {
                "reply": False,
                "source": "silent_treatment",
                "reason": _i18n_t("silent_treatment_6bb2dedd97", "冷处理：{0}", (names)),
            }

        # 不沉默时（在回别人 / cold 模式被点名 / 心软），把「你正在冷处理谁」
        # 告诉主模型，避免它下一句又自然地接上被无视的人。
        if decision is None or not getattr(decision, "reply", False):
            return None
        hint = self._build_hint(silenced, held, released, by_user)
        if not hint:
            return None
        base_direction = str(getattr(decision, "direction", "") or "")
        return {"direction": (base_direction + "\n" + hint).strip()}

    # ------------------------------------------------------------ rule helpers

    def _is_silenced(self, rule: Rule, messages: List[Any], own: set) -> bool:
        """Whether this sender's batch should be dropped under ``rule``."""
        private = self._is_private(messages)
        at_bot = self._mentions_bot(messages, own)
        if rule.mode == MODE_COLD:
            cold = self._cfg.get("cold") or {}
            if private and bool(cold.get("reply_private", True)):
                return False
            if at_bot and bool(cold.get("reply_at", True)):
                return False
            return True
        silent = self._cfg.get("silent") or {}
        if private and not bool(silent.get("ignore_private", True)):
            return False
        if at_bot and not bool(silent.get("ignore_at", True)):
            return False
        return True

    def _should_give_in(self, rule: Rule) -> bool:
        try:
            threshold = int(self._cfg.get("give_in_after", 0) or 0)
        except (TypeError, ValueError):
            threshold = 0
        return threshold > 0 and rule.ignored_count >= threshold

    def _add_rule(self, user_id: str, *, mode: str = MODE_SILENT,
                  minutes: float = 0.0, reason: str = "", scope: str = "chat",
                  chat_key: str = "", created_by: str = "ai") -> Rule:
        now = time.time()
        try:
            minutes = float(minutes or 0)
        except (TypeError, ValueError):
            minutes = 0.0
        if minutes < 0:
            if not bool(self._cfg.get("allow_permanent", True)):
                raise ValueError(_i18n_t("silent_treatment_992146a9c9", "配置不允许永久冷处理，请给出一个时长。"))
            expires_at = 0.0
        else:
            if minutes <= 0:
                minutes = float(self._cfg.get("default_duration_minutes", 30) or 0)
            cap = float(self._cfg.get("max_duration_minutes", 240) or 0)
            if cap > 0 and minutes > cap:
                minutes = cap
            expires_at = now + minutes * 60 if minutes > 0 else 0.0

        key = GLOBAL_CHAT if str(scope).lower() in ("global", "all", "全局") \
            else (chat_key or self._chat_key())
        rule = self._store.upsert(
            user_id, key, mode=mode, reason=reason, created_by=created_by,
            expires_at=expires_at, now=now,
        )
        log.info(_i18n_t("silent_treatment_148b408fd8", "开始冷处理 %s（by=%s chat=%s mode=%s reason=%r）"),
                 user_id, created_by, key, mode, reason)
        return rule

    def _sync_static_targets(self) -> None:
        """Import ``static_targets`` from the config (never clobbers runtime rules)."""
        entries = self._cfg.get("static_targets") or []
        if not isinstance(entries, list):
            return
        # 先清掉已过期的旧规则，否则它们会挡住同名预置项重新导入。
        self._store.all()
        for item in entries:
            if not isinstance(item, dict):
                continue
            uid = self._normalize_uid(item.get("user_id"))
            if not uid:
                continue
            chat_key = str(item.get("chat_key") or GLOBAL_CHAT) or GLOBAL_CHAT
            if self._store.get(chat_key, uid) is not None:
                continue
            mode = str(item.get("mode") or MODE_SILENT).strip().lower()
            raw_minutes = item.get("duration_minutes", None)
            if raw_minutes is None:
                # 预置名单默认永久（否则重启后规则会先过期再被重新导入）。
                minutes = -1.0
            else:
                try:
                    minutes = float(raw_minutes or 0)
                except (TypeError, ValueError):
                    minutes = 0.0
            try:
                self._add_rule(
                    uid, mode=mode if mode in MODES else MODE_SILENT,
                    minutes=minutes,
                    reason=str(item.get("reason") or _i18n_t("silent_treatment_bfa42eb826", "配置预置")),
                    scope="global" if chat_key == GLOBAL_CHAT else "chat",
                    chat_key=chat_key, created_by="config",
                )
            except ValueError as exc:
                log.warning(_i18n_t("silent_treatment_9834cc099a", "预置冷处理规则无效 %s: %s"), uid, exc)

    # ------------------------------------------------------------- tool entry

    def _tool(self, action: str = "list", user_id: str = "",
              mode: str = MODE_SILENT, duration_minutes: float = 0,
              scope: str = "chat", reason: str = "") -> str:
        if not self._is_enabled():
            return _i18n_t("silent_treatment_c992b5db5c", "冷暴力插件当前已在配置中禁用。")
        if not (self._cfg.get("tools") or {}).get("enabled", True):
            return _i18n_t("silent_treatment_415d8adc9e", "冷暴力工具已在配置中禁用。")

        act = str(action or "list").strip().lower()
        if act in ("list", "status", "查看", "名单"):
            return self._list_text()

        chat_key = self._chat_key()
        if chat_key == GLOBAL_CHAT:
            return _i18n_t("silent_treatment_7a57d0996d", "冷处理只能在 QQ 会话里操作（当前不在 QQ 对话中）。")

        if act in ("stop", "release", "解除", "off"):
            uid = self._resolve_uid(user_id, chat_key)
            if not uid:
                return f"没找到用户 {user_id!r}，请直接填 QQ 号（上下文里昵称后面的数字）。"
            removed = self._store.remove(chat_key, uid)
            if not removed:
                removed = self._store.remove(GLOBAL_CHAT, uid)
            return (_i18n_t("silent_treatment_d37216c584", "已解除对 {0} 的冷处理。", (uid)) if removed
                    else _i18n_t("silent_treatment_868e4d65f5", "{0} 不在冷处理名单里。", (uid)))

        if act in ("clear", "清空"):
            removed = self._store.clear(chat_key)
            return _i18n_t("silent_treatment_0437635679", "已清空本会话的 {0} 条冷处理规则。", (removed))

        if act not in ("ignore", "start", "冷暴力", "冷处理"):
            return _i18n_t("silent_treatment_5577e5f50e", "action 只能是 ignore / stop / list。")

        uid = self._resolve_uid(user_id, chat_key)
        if not uid:
            return f"没找到用户 {user_id!r}，请直接填 QQ 号（上下文里昵称后面的数字）。"
        mode = str(mode or MODE_SILENT).strip().lower()
        if mode not in MODES:
            mode = MODE_SILENT
        scope = str(scope or "chat").strip().lower()
        try:
            rule = self._add_rule(
                uid, mode=mode, minutes=duration_minutes,
                reason=str(reason or "").strip(), scope=scope,
                chat_key=chat_key, created_by="ai",
            )
        except ValueError as exc:
            return str(exc)
        return (_i18n_t("silent_treatment_92997d9a3f", "已开始冷处理：") + self._describe_rule(rule) +
                _i18n_t("silent_treatment_f05d988e76", "。本轮回复仍会照常发出，从下一批消息起按规则处理。"))

    # ----------------------------------------------------------- command entry

    def _usage(self) -> str:
        """Unified usage card; falls back to the module constant without ctx."""
        from src.command_help import usage_for_owner

        return usage_for_owner(self._ctx, "cold", USAGE)

    def _command(self, args: List[str]) -> str:
        tokens = [str(a).strip() for a in (args or []) if str(a).strip()]
        if not tokens:
            return self._usage()
        sub = tokens[0].lower()
        if sub in ("help", "帮助", "?", "-h", "--help"):
            return self._usage()
        if sub in ("list", "ls", "status", "状态", "名单"):
            return self._list_text()

        if sub in ("clear", "清空", "reset"):
            if len(tokens) > 1 and tokens[1].lower() in ("all", "全部", "global"):
                removed = self._store.clear(None)
                return _i18n_t("silent_treatment_5d2e02b30f", "已清空全部 {0} 条冷处理规则。", (removed))
            chat_key = self._chat_key()
            removed = self._store.clear(chat_key)
            if chat_key == GLOBAL_CHAT:
                return _i18n_t("silent_treatment_5d2e02b30f", "已清空全部 {0} 条冷处理规则。", (removed))
            return _i18n_t("silent_treatment_0437635679", "已清空本会话的 {0} 条冷处理规则。", (removed))

        if sub in ("stop", "off", "解除", "remove", "rm"):
            if len(tokens) < 2:
                return self._usage()
            uid = self._normalize_uid(tokens[1])
            if not uid:
                return _i18n_t("silent_treatment_e09f6da8e7", "QQ 号只能由数字组成。")
            chat_key = self._chat_key()
            want_global = len(tokens) > 2 and tokens[2].lower() in ("global", "全局", "all")
            if want_global:
                removed = self._store.remove(GLOBAL_CHAT, uid)
                scope = _i18n_t("silent_treatment_a5644f4bbf", "全局")
            else:
                removed = self._store.remove(chat_key, uid)
                scope = _i18n_t("silent_treatment_19672af85d", "本会话")
                if not removed and chat_key != GLOBAL_CHAT:
                    removed = self._store.remove(GLOBAL_CHAT, uid)
                    scope = _i18n_t("silent_treatment_a5644f4bbf", "全局")
            if removed:
                return _i18n_t("silent_treatment_df5e48896a", "已解除对 {0} 的冷处理（{1}）。", (uid), (scope))
            return _i18n_t("silent_treatment_868e4d65f5", "{0} 不在冷处理名单里。", (uid))

        uid = self._normalize_uid(tokens[0])
        if not uid:
            return _i18n_t("silent_treatment_aebe87c743", "QQ 号只能由数字组成。\n\n") + self._usage()

        rest = tokens[1:]
        mode = MODE_SILENT
        if rest and rest[0].lower() in MODES:
            mode = rest.pop(0).lower()
        minutes = 0.0
        if rest and _NUMBER_RE.match(rest[0]):
            try:
                minutes = float(rest.pop(0))
            except ValueError:
                minutes = 0.0
        reason = " ".join(rest).strip()
        try:
            rule = self._add_rule(
                uid, mode=mode, minutes=minutes, reason=reason,
                chat_key=self._chat_key(), created_by="command",
            )
        except ValueError as exc:
            return str(exc)
        return _i18n_t("silent_treatment_cca5778619", "已加入冷处理：") + self._describe_rule(rule)

    # ---------------------------------------------------------------- output

    def _list_text(self) -> str:
        chat_key = self._chat_key()
        rules = self._store.rules_for_chat(chat_key)
        where = _i18n_t("silent_treatment_ea680f8349", "当前会话") if chat_key != GLOBAL_CHAT else _i18n_t("silent_treatment_a5644f4bbf", "全局")
        if not rules:
            return _i18n_t("silent_treatment_187d3fc71d", "冷处理名单为空（{0}）。", (where))
        lines = [_i18n_t("silent_treatment_847de21882", "冷处理名单（{0}）：", (where))]
        lines.extend("  " + self._describe_rule(rule) for rule in rules)
        return "\n".join(lines)

    def _describe_rule(self, rule: Rule) -> str:
        scope = _i18n_t("silent_treatment_a5644f4bbf", "全局") if rule.chat_key == GLOBAL_CHAT else _i18n_t("silent_treatment_19672af85d", "本会话")
        mode = _i18n_t("silent_treatment_b0ef6e9f9a", "完全不回") if rule.mode == MODE_SILENT else _i18n_t("silent_treatment_dcdece5bbf", "只冷淡地回")
        if rule.expires_at:
            remain = _i18n_t("silent_treatment_a3b2f7abd9", "{0} 分钟后解除", (max(1, int(round(rule.remaining_seconds() / 60.0)))))
        else:
            remain = _i18n_t("silent_treatment_40975243bf", "永久")
        parts = [f"{rule.user_id}（{scope} / {mode} / {remain}"]
        if rule.ignored_count:
            parts.append(_i18n_t("silent_treatment_b5db5788a9", " / 已无视 {0} 条", (rule.ignored_count)))
        text = "".join(parts) + "）"
        if rule.reason:
            text += f"：{rule.reason}"
        return text

    # ----------------------------------------------------------------- hints

    def _build_hint(self, silenced: Dict[str, Rule], held: Dict[str, Rule],
                    released: List[Rule], by_user: Dict[str, List[Any]]) -> str:
        cfg = self._cfg.get("hints") or {}
        hints_on = bool(cfg.get("enabled", True))
        cold_direction = str((self._cfg.get("cold") or {}).get("direction") or "").strip()
        parts: List[str] = []
        for uid, rule in held.items():
            if uid in silenced:
                # 这一批确实没理他：提醒模型保持沉默、别顺手接话。
                part = self._render_hint(cfg.get("silent"), rule, by_user.get(uid), cfg) \
                    if hints_on else ""
                parts.append(part)
                continue
            # 规则生效但这次破例放行（@ / 私聊 / 关掉了对应开关）：
            # 仍然按冷淡处理，而不是让模型恢复热络。
            part = self._render_hint(cfg.get("cold"), rule, by_user.get(uid), cfg) \
                if hints_on else ""
            if cold_direction:
                part = (part + "\n" + cold_direction).strip()
            parts.append(part)
        if hints_on:
            for rule in released:
                parts.append(self._render_hint(cfg.get("released"), rule,
                                               by_user.get(rule.user_id), cfg))
        return "\n".join(part for part in parts if part)

    def _render_hint(self, template: Any, rule: Rule, messages: Optional[List[Any]],
                     cfg: Dict[str, Any]) -> str:
        template = str(template or "").strip()
        if not template:
            return ""
        name = self._name_of(messages) or rule.user_id
        try:
            minutes = int(round(rule.remaining_seconds() / 60.0)) if rule.expires_at else 0
        except Exception:
            minutes = 0
        text = self._safe_format(template, name=name, user_id=rule.user_id,
                                 count=rule.ignored_count, minutes=minutes, last="")
        last_template = str(cfg.get("last_text") or "").strip()
        last = (rule.last_text or "").strip()
        if last and last_template:
            try:
                limit = int(cfg.get("last_text_chars", 60) or 0)
            except (TypeError, ValueError):
                limit = 60
            snippet = " ".join(last.split())
            if limit > 0 and len(snippet) > limit:
                snippet = snippet[:limit] + "…"
            text += self._safe_format(last_template, last=snippet, name=name,
                                      user_id=rule.user_id, count=rule.ignored_count,
                                      minutes=minutes)
        return text

    # --------------------------------------------------------------- helpers

    def _is_enabled(self) -> bool:
        return bool(self._cfg.get("enabled", True))

    @staticmethod
    def _text(message: Any) -> str:
        parsed = getattr(message, "parsed", None)
        text = getattr(parsed, "text", "") or getattr(message, "text", "")
        return str(text or "").strip()

    @staticmethod
    def _name_of(messages: Optional[List[Any]]) -> str:
        for message in messages or []:
            name = str(getattr(message, "display_name", "") or "").strip()
            if name:
                return name
        return ""

    @classmethod
    def _label(cls, messages: Optional[List[Any]], rule: Rule) -> str:
        name = cls._name_of(messages)
        return f"{name}({rule.user_id})" if name else rule.user_id

    @staticmethod
    def _is_private(messages: List[Any]) -> bool:
        return all(str(getattr(m, "message_type", "") or "") == "private"
                   for m in messages)

    @staticmethod
    def _mentions_bot(messages: List[Any], own: set) -> bool:
        if not own:
            return False
        for message in messages:
            parsed = getattr(message, "parsed", None)
            is_at = getattr(parsed, "is_at", None)
            if not callable(is_at):
                continue
            for self_id in own:
                try:
                    if is_at(self_id):
                        return True
                except Exception:
                    continue
        return False

    @staticmethod
    def _safe_format(template: str, **kwargs: Any) -> str:
        try:
            return template.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return template

    @staticmethod
    def _normalize_uid(raw: Any) -> str:
        text = str(raw or "").strip()
        return text if _DIGITS_RE.match(text) else ""

    def _resolve_uid(self, raw: Any, chat_key: str) -> str:
        """Accept a QQ number, ``昵称(123456)`` or a nickname from recent history."""
        text = str(raw or "").strip()
        if not text:
            return ""
        if _DIGITS_RE.match(text):
            return text
        paren = _PAREN_ID_RE.search(text)
        if paren and _DIGITS_RE.match(paren.group(1)):
            return paren.group(1)
        lowered = text.lower()
        recent = []
        adapter = self._qq_adapter()
        if adapter is not None:
            try:
                # Same lock the adapter uses for ``_recent``: tools run on the
                # turn's executor thread while the loop keeps appending.
                lock = getattr(adapter, "_lock", None)
                if lock is not None:
                    with lock:
                        recent = list((getattr(adapter, "_recent", {}) or {}).get(chat_key, []))
                else:
                    recent = list((getattr(adapter, "_recent", {}) or {}).get(chat_key, []))
            except Exception:
                recent = []
        for entry in reversed(recent):
            name = str(getattr(entry, "name", "") or "").strip()
            uid = str(getattr(entry, "user_id", "") or "").strip()
            if name and uid and name.lower() == lowered:
                return uid
        for entry in reversed(recent):
            name = str(getattr(entry, "name", "") or "").strip().lower()
            uid = str(getattr(entry, "user_id", "") or "").strip()
            if name and uid and (lowered in name or name in lowered):
                return uid
        return ""

    def _chat_key(self) -> str:
        chat = self._current_chat()
        return str(getattr(chat, "key", "") or "") or GLOBAL_CHAT

    def _current_chat(self) -> Any:
        adapter = self._qq_adapter()
        if adapter is None:
            return None
        try:
            return adapter.current_chat()
        except Exception:
            return None

    def _qq_adapter(self) -> Any:
        pm = getattr(self._ctx, "plugin_manager", None) if self._ctx else None
        if pm is None:
            return None
        for plugin in pm.plugins:
            if getattr(plugin, "name", "") == "qq_adapter":
                return getattr(plugin, "_adapter", None)
        return None
