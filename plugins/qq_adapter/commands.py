"""Admin commands owned by the QQ adapter.

Four commands that let an administrator drive the adapter without editing
``plugins/config/qq_adapter/config.yaml`` by hand:

``/mute``
    Toggle "the character is here but not speaking" for the current QQ chat.
    Every missed message is buffered; resuming can recall them into the model
    context (``silent.recall_enabled``).

    The command is *not* called ``/silent``: ``silent_treatment`` already
    registers that word as an alias of its per-user ``/cold`` command, and the
    registry lets a later registration win an alias — so the two silently
    fought over the same name. Chat-wide silence is an operator switch (like
    ``/stop`` and ``/blacklist``), hence ``/mute`` here, while "stay silent with
    this one person" stays a role-play mechanic in ``silent_treatment``.

``/blacklist`` / ``/whitelist``
    ``list``, ``group`` and ``user`` views with ``add`` / ``remove``. The change
    is written back to ``config.yaml`` (comments preserved) and applied to the
    running adapter immediately - no restart, no plugin reload.

``/probability``
    The reply-probability dice (``trigger.reply_probability``), applied after
    *both* the planner (LLM decision) and the rule-based scoring gate.

They are registered by :func:`register_commands` from the plugin's ``on_load``,
so they exist for CLI / QQ / WebUI alike; only the QQ ones need ``--qq``.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

import re
from typing import Any, Dict, List, Optional, Tuple

from src.command_help import is_help_request, usage_for_owner
from src.commands import Command
from src.session_context import get_active_session

from .i18n import tr

_ID_RE = re.compile(r"^\d{5,12}$")
# ``group:1127922516`` / ``private:1299168661`` — a QQ conversation key.
_CHAT_KEY_RE = re.compile(r"^(?:group|private):\d{5,12}$")

_GROUP_WORDS = {"group", "groups", "g", "群", "群聊", "群号"}
_USER_WORDS = {"user", "users", "u", "用户", "人", "成员", "qq", "QQ"}
_ADD_WORDS = {"add", "+", "加", "添加", "加入"}
_REMOVE_WORDS = {"remove", "rm", "del", "delete", "-", "删", "删除", "移除"}
_LIST_WORDS = {"list", "ls", "列表"}

# command name -> the lists it owns as (config key, kind) pairs
_ACCESS_COMMANDS: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "blacklist": (("group_blacklist", "group"), ("user_blacklist", "user")),
    "whitelist": (("group_whitelist", "group"), ("user_whitelist", "user")),
}


# --------------------------------------------------------------------- helpers


def _guarded(handler):
    """Turn an unexpected exception into a chat reply instead of a traceback."""

    def wrapper(args: List[str]) -> str:
        try:
            return handler(args)
        except Exception as exc:  # pragma: no cover - defensive
            return tr("qq_admin_error", "操作失败：{error}", error=exc)

    return wrapper


def _qq_chat_key() -> Optional[str]:
    """``group:<id>`` / ``private:<id>`` of the active QQ chat, else ``None``."""
    session = get_active_session()
    umo = str(getattr(session, "umo", "") or "")
    if not umo.startswith("qq:"):
        return None
    key = umo[len("qq:"):].strip()
    return key or None


def _list_label(name: str) -> str:
    return {
        "group_whitelist": tr("qq_acl_label_group_whitelist", "群白名单"),
        "group_blacklist": tr("qq_acl_label_group_blacklist", "群黑名单"),
        "user_whitelist": tr("qq_acl_label_user_whitelist", "用户白名单"),
        "user_blacklist": tr("qq_acl_label_user_blacklist", "用户黑名单"),
    }.get(name, name)


def _render_list(name: str, values: List[str]) -> str:
    title = _list_label(name)
    if not values:
        return tr("qq_acl_list_empty", "📋 {title}：空", title=title)
    lines = [tr("qq_acl_list_title", "📋 {title}（{count}）",
                title=title, count=len(values))]
    for index, value in enumerate(values, 1):
        lines.append(f"  {index}. {value}")
    return "\n".join(lines)


def _render_lists(lists: Dict[str, List[str]],
                  names: Tuple[str, ...]) -> str:
    return "\n".join(_render_list(name, lists.get(name) or []) for name in names)


def _semantics_note() -> str:
    return tr(
        "qq_acl_semantics",
        "规则：黑名单优先于白名单；白名单为空表示不限制。修改立即生效。",
    )


def _parse_ratio(raw: str) -> Optional[float]:
    """Parse ``0.35`` / ``35%`` / ``35`` into 0..1, or ``None``."""
    text = str(raw or "").strip().lower()
    percent = text.endswith("%")
    text = text.rstrip("%").strip()
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    if percent or value > 1.0:
        value = value / 100.0
    if value < 0.0 or value > 1.0:
        return None
    return value


def _format_ratio(value: float) -> str:
    return f"{value * 100:.0f}%"


# ---------------------------------------------------------------- registration


def register_commands(ctx: Any, plugin: Any) -> None:
    """Register ``/mute``, ``/blacklist``, ``/whitelist`` and ``/probability``."""
    registry = ctx.command_registry

    def adapter():
        return getattr(plugin, "adapter", None)

    no_adapter = tr("qq_admin_no_adapter",
                    "QQ 适配器未启动（启动时加 --qq），因此没有可修改的运行配置。")

    # ------------------------------------------------------------- /mute

    def silent_resume_text(result: Dict[str, Any]) -> str:
        missed = int(result.get("missed") or 0)
        recalled = int(result.get("recalled") or 0)
        if not missed:
            return tr("qq_silent_resumed_empty",
                      "🔊 已恢复：静默期间没有新消息，我照常回复。")
        if recalled:
            return tr(
                "qq_silent_resumed_recalled",
                "🔊 已恢复：静默期间有 {missed} 条消息，已召回 {recalled} 条到上下文里，"
                "接下来我会接着聊。",
                missed=missed, recalled=recalled,
            )
        if not result.get("recall_enabled"):
            return tr(
                "qq_silent_resumed_no_recall",
                "🔊 已恢复：静默期间有 {missed} 条消息（自动召回已关闭，我没有读它们）。",
                missed=missed,
            )
        return tr("qq_silent_resumed_recall_failed",
                  "🔊 已恢复：静默期间有 {missed} 条消息，但召回失败（详见控制台日志）。",
                  missed=missed)

    def handle_mute(args: List[str]) -> str:
        if is_help_request(args):
            return usage_for_owner(
                ctx, "mute",
                tr("qq_silent_usage_card", "用法：/mute [on|off|status]"))
        instance = adapter()
        if instance is None:
            return no_adapter
        key = _qq_chat_key()
        if key is None:
            return tr("qq_silent_not_qq",
                      "静默模式按 QQ 聊天生效，请在要静默的群聊或私聊里发送 /mute。")
        sub = str(args[0]).strip().lower() if args else ""
        state = instance.silence_state(key)

        if sub in ("status", "state", "查看", "状态"):
            if not state:
                return tr("qq_silent_status_off", "当前没有静默：机器人会正常回复。")
            return tr(
                "qq_silent_status_on",
                "⏸ 静默中（自 {since} 起），已记录 {count} 条未回复的消息。"
                "发送 /mute 恢复。",
                since=state.get("since") or "-",
                count=int(state.get("count") or 0),
            )
        if sub in ("on", "start", "enable", "开", "开启"):
            if state:
                return tr("qq_silent_already", "已经在静默中了。发送 /mute 恢复。")
            instance.enter_silence(key)
            return tr(
                "qq_silent_entered",
                "🤫 已进入静默：接下来我不再回复任何消息（包括 @ 和私聊），"
                "但会照常记录聊天内容。想恢复时再发一次 /mute。",
            )
        if sub in ("off", "stop", "disable", "关", "关闭"):
            if not state:
                return tr("qq_silent_not_silent", "当前没有处于静默状态。")
            return silent_resume_text(instance.resume_silence(key))
        if sub and sub not in ("toggle", "切换"):
            return tr("qq_silent_bad_arg", "用法：/mute [on|off|status]")

        # Bare ``/mute`` toggles.
        if state:
            return silent_resume_text(instance.resume_silence(key))
        instance.enter_silence(key)
        return tr(
            "qq_silent_entered",
            "🤫 已进入静默：接下来我不再回复任何消息（包括 @ 和私聊），"
            "但会照常记录聊天内容。想恢复时再发一次 /mute。",
        )

    registry.register(Command(
        name="mute",
        aliases=["静默"],
        description=tr(
            "qq_silent_command",
            "让机器人在本聊天保持安静；再发一次恢复，并（按配置）召回错过的消息"),
        handler=_guarded(handle_mute),
        subcommands=[
            ("", tr("qq_silent_sub_toggle", "切换：安静 ↔ 恢复")),
            ("on", tr("qq_silent_sub_on", "进入静默，不再回复任何消息")),
            ("off", tr("qq_silent_sub_off", "退出静默，并按配置召回静默期间的消息")),
            ("status", tr("qq_silent_sub_status", "查看静默状态与已缓存的消息数")),
        ],
        examples=["/mute", "/mute status", "/mute off"],
        note=tr(
            "qq_silent_note",
            "静默按 QQ 聊天（群 / 私聊）生效：静默期间消息照常记录，命令仍然可用，"
            "只是不再产生任何回复。恢复时若 silent.recall_enabled 为 true，"
            "静默期间的消息会以一条上下文消息追加到会话历史，"
            "条数与字符上限见 silent.max_recall_messages / max_recall_chars。\n"
            "与 /cold（别名 /silent，按人冷处理）不同，/mute 作用于整个聊天。",
        ),
    ))

    # ------------------------------------------------- /blacklist /whitelist

    def make_access_handler(name: str, owned: Tuple[Tuple[str, str], ...]):
        names = tuple(list_name for list_name, _ in owned)
        kinds = {kind: list_name for list_name, kind in owned}
        usage_default = tr(
            "qq_acl_usage_card",
            "用法：/{cmd} [list] | /{cmd} group add|remove <群号>… | "
            "/{cmd} user add|remove <QQ号>…",
            cmd=name,
        )

        def handle(args: List[str]) -> str:
            if is_help_request(args):
                return usage_for_owner(ctx, name, usage_default)
            instance = adapter()
            if instance is None:
                return no_adapter
            lists = instance.access_lists()
            tokens = [str(a).strip() for a in (args or []) if str(a).strip()]
            if not tokens:
                return _render_lists(lists, names) + "\n" + _semantics_note()

            first = tokens[0].lower()
            if first in _LIST_WORDS:
                if len(tokens) > 1:
                    kind = _kind_of(tokens[1])
                    if kind:
                        return _render_list(kinds[kind], lists.get(kinds[kind]) or [])
                return _render_lists(lists, names) + "\n" + _semantics_note()

            kind = _kind_of(first)
            if kind is None:
                return tr(
                    "qq_acl_bad_kind",
                    "无法识别「{token}」。用法：/{cmd} [list] | /{cmd} group add|remove "
                    "<群号> | /{cmd} user add|remove <QQ号>",
                    token=tokens[0], cmd=name,
                )
            list_name = kinds[kind]
            rest = tokens[1:]
            if not rest or rest[0].lower() in _LIST_WORDS:
                return _render_list(list_name, lists.get(list_name) or [])

            action = rest[0].lower()
            if action not in _ADD_WORDS and action not in _REMOVE_WORDS:
                return tr(
                    "qq_acl_bad_action",
                    "无法识别「{token}」。用法：/{cmd} {kind} add|remove <号码>…",
                    token=rest[0], cmd=name, kind=kind,
                )
            add = action in _ADD_WORDS
            ids = rest[1:]
            if not ids:
                return tr(
                    "qq_acl_missing_id",
                    "请给出号码。用法：/{cmd} {kind} add|remove <号码>…",
                    cmd=name, kind=kind,
                )
            invalid = [value for value in ids if not _ID_RE.match(value)]
            if invalid:
                return tr("qq_acl_bad_id",
                          "号码无效：{ids}（应为 5–12 位数字）",
                          ids="、".join(invalid))

            current = list(lists.get(list_name) or [])
            changed: List[str] = []
            for value in ids:
                if add:
                    if value not in current:
                        current.append(value)
                        changed.append(value)
                elif value in current:
                    current.remove(value)
                    changed.append(value)
            if not changed:
                return tr("qq_acl_unchanged", "名单没有变化。\n{listing}",
                          listing=_render_list(list_name, current))

            try:
                instance.update_access_list(list_name, current)
            except Exception as exc:
                return tr("qq_acl_write_failed", "写入配置失败：{error}", error=exc)

            action_text = (tr("qq_acl_action_added", "加入")
                           if add else tr("qq_acl_action_removed", "移出"))
            text = tr(
                "qq_acl_updated",
                "✅ 已{action} {title}：{ids}\n{listing}",
                action=action_text, title=_list_label(list_name),
                ids="、".join(changed), listing=_render_list(list_name, current),
            )
            text += "\n" + _semantics_note()
            if list_name.endswith("_whitelist"):
                if not current:
                    text += "\n" + tr(
                        "qq_acl_whitelist_empty_warn",
                        "⚠️ 白名单现在为空：表示不限制，所有{scope}都会放行。",
                        scope=(tr("qq_acl_scope_group", "群") if kind == "group"
                               else tr("qq_acl_scope_user", "用户")),
                    )
                elif add and len(current) == len(changed):
                    text += "\n" + tr(
                        "qq_acl_whitelist_first_warn",
                        "⚠️ 白名单非空后，不在名单里的{scope}会被拒绝。",
                        scope=(tr("qq_acl_scope_group", "群") if kind == "group"
                               else tr("qq_acl_scope_user", "用户")),
                    )
            return text

        return handle

    def _kind_of(token: str) -> Optional[str]:
        text = str(token or "").strip().lower()
        if text in _GROUP_WORDS:
            return "group"
        if text in _USER_WORDS:
            return "user"
        return None

    for name, aliases in (("blacklist", ["bl"]), ("whitelist", ["wl"])):
        owned = _ACCESS_COMMANDS[name]
        handler = make_access_handler(name, owned)
        title = tr("qq_blacklist_title", "黑名单") if name == "blacklist" \
            else tr("qq_whitelist_title", "白名单")
        registry.register(Command(
            name=name,
            description=tr(
                "qq_acl_command",
                "查看 / 修改{title}（group / user 分别 add、remove），修改立即生效",
                title=title,
            ),
            handler=_guarded(handler),
            aliases=aliases,
            subcommands=[
                ("list [group|user]", tr("qq_acl_sub_list", "列出名单，默认列出全部")),
                (_i18n_t("qq_adapter_7f56e27678", "group add <群号>…"), tr("qq_acl_sub_group_add", "把群加入名单")),
                (_i18n_t("qq_adapter_f855d32b89", "group remove <群号>…"), tr("qq_acl_sub_group_remove", "把群移出名单")),
                (_i18n_t("qq_adapter_e7767a98e6", "user add <QQ号>…"), tr("qq_acl_sub_user_add", "把用户加入名单")),
                (_i18n_t("qq_adapter_7d8878a279", "user remove <QQ号>…"), tr("qq_acl_sub_user_remove", "把用户移出名单")),
            ],
            examples=[
                f"/{name}",
                f"/{name} group add 1127922516",
                f"/{name} user remove 3846613703",
            ],
            note=tr(
                "qq_acl_note",
                "名单保存在 plugins/config/qq_adapter/config.yaml 的 access 段，"
                "命令只改这一项、不会动文件里的其它注释。黑名单优先于白名单；"
                "白名单为空表示不限制。修改立刻对后续消息生效，无需重启。",
            ),
        ))

    # -------------------------------------------------------- /probability

    def render_probability(instance: Any, key: Optional[str]) -> str:
        global_value = instance.reply_probability()
        effective = instance.effective_reply_probability(key) if key else global_value
        exempt = bool(instance._trigger.get("probability_exempt_direct", True))
        lines = [tr("qq_prob_title", "🎲 触发概率")]
        lines.append(tr("qq_prob_global", "  全局：{value}", value=_format_ratio(global_value)))
        if key:
            source = (tr("qq_prob_source_profile", "配置档案覆盖")
                      if abs(effective - global_value) > 0.0005
                      else tr("qq_prob_source_global", "跟随全局"))
            lines.append(tr("qq_prob_effective",
                            "  当前会话生效：{value}（{source}）",
                            value=_format_ratio(effective), source=source))
        lines.append(tr(
            "qq_prob_exempt",
            "  直接 @ / 唤醒词 / 私聊：{state}",
            state=(tr("qq_prob_exempt_yes", "不受概率影响，始终回复")
                   if exempt else tr("qq_prob_exempt_no", "同样会按概率被跳过")),
        ))
        lines.append(tr(
            "qq_prob_note",
            "说明：这个概率在决策之后掷骰子，planner（决策模型）与回复必要性评分"
            "两条路径都受它约束；1.0（100%）表示不干预。"
            "想完全不说话请用 /mute。",
        ))
        return "\n".join(lines)

    def handle_probability(args: List[str]) -> str:
        if is_help_request(args):
            return usage_for_owner(
                ctx, "probability",
                tr("qq_prob_usage_card",
                   "用法：/probability [0-1 | 0%–100% | reset]"))
        instance = adapter()
        if instance is None:
            return no_adapter
        key = _qq_chat_key()
        tokens = [str(a).strip() for a in (args or []) if str(a).strip()]
        if not tokens or tokens[0].lower() in ("show", "status", "查看"):
            return render_probability(instance, key)

        raw = tokens[0]
        if raw.lower() in ("reset", "default", "默认", "重置"):
            value = instance.set_reply_probability(1.0)
            return tr("qq_prob_reset", "🎲 触发概率已重置为 {value}（不干预）。",
                      value=_format_ratio(value)) + "\n" + render_probability(instance, key)

        value = _parse_ratio(raw)
        if value is None:
            return tr("qq_prob_bad_value",
                      "无法识别的概率：{value}。用法：/probability [0-1 | 0%–100% | reset]",
                      value=raw)
        try:
            instance.set_reply_probability(value)
        except Exception as exc:
            return tr("qq_prob_write_failed", "写入配置失败：{error}", error=exc)

        text = tr("qq_prob_updated", "🎲 触发概率已设为 {value}。",
                  value=_format_ratio(value))
        if key:
            effective = instance.effective_reply_probability(key)
            if abs(effective - value) > 0.0005:
                text += "\n" + tr(
                    "qq_prob_profile_override",
                    "⚠️ 当前会话的配置档案覆盖了触发概率（{value}），"
                    "这里的修改对本聊天不生效。",
                    value=_format_ratio(effective),
                )
        return text + "\n" + render_probability(instance, key)

    registry.register(Command(
        name="probability",
        description=tr(
            "qq_prob_command",
            "查看或修改回复触发概率（planner 与评分两条路径同时生效）"),
        handler=_guarded(handle_probability),
        aliases=["prob"],
        usage="[0-1 | 0%–100% | reset]",
        examples=["/probability", "/probability 0.4", "/probability 30%", "/probability reset"],
        note=tr(
            "qq_prob_note",
            "概率在决策之后掷骰子，planner（决策模型）与回复必要性评分两条路径"
            "都受它约束；1.0（100%）表示不干预。直接 @ / 唤醒词 / 私聊默认豁免"
            "（trigger.probability_exempt_direct）。想完全不说话请用 /mute。",
        ),
    ))

    # ----------------------------------------------------------- /workspace

    _WS_LIST_WORDS = {"list", "ls", "列表", "查看全部"}
    _WS_USE_WORDS = {"use", "switch", "cd", "切换", "进入", "打开"}
    _WS_NEW_WORDS = {"new", "create", "mkdir", "新建", "创建"}
    _WS_RESET_WORDS = {"reset", "default", "默认", "重置", "恢复"}
    _WS_STATUS_WORDS = {"status", "show", "info", "查看", "状态", "当前"}

    def _scope_label(key: str) -> str:
        kind, _, target = str(key).partition(":")
        if kind == "group":
            return tr("qq_ws_scope_group", "群 {id}", id=target)
        return tr("qq_ws_scope_private", "私聊 {id}", id=target)

    def _render_workspace_status(sessions: Any, key: str) -> str:
        info = sessions.workspace_info(key)
        if info is None:
            return tr(
                "qq_ws_disabled",
                "没有启用「每会话独立工作区」：当前所有会话都运行在同一个目录里。",
            )
        if info.get("overridden"):
            source = tr("qq_ws_source_custom", "手动指定（/workspace reset 可恢复默认）")
        elif info.get("mode") == "shared":
            source = tr("qq_ws_source_shared", "共享目录（workspace.mode = shared）")
        else:
            source = tr("qq_ws_source_default", "本会话的独立目录（per_chat）")
        lines = [
            tr("qq_ws_title", "🗂 工作区"),
            tr("qq_ws_scope", "  会话：{scope}", scope=_scope_label(key)),
            tr("qq_ws_path", "  目录：{path}", path=info["path"]),
            tr("qq_ws_source", "  来源：{source}", source=source),
            tr("qq_ws_root", "  根目录：{root}", root=info["root"]),
            tr(
                "qq_ws_hint",
                "  /workspace list 查看全部目录，/workspace use <目录名> 切换，"
                "/workspace new <名字> 新建。",
            ),
        ]
        return "\n".join(lines)

    def _render_workspace_list(sessions: Any, key: str) -> str:
        snapshot = sessions.workspace_snapshot()
        if snapshot is None:
            return tr(
                "qq_ws_disabled",
                "没有启用「每会话独立工作区」：当前所有会话都运行在同一个目录里。",
            )
        current = sessions.workspace_for(key)
        entries = sessions.list_workspaces()
        mode = snapshot.get("mode") or "per_chat"
        lines = [tr(
            "qq_ws_list_title",
            "📁 工作区目录（模式：{mode}）\n  根目录：{root}",
            mode=mode, root=snapshot.get("root") or "-",
        )]
        if not entries:
            lines.append(tr("qq_ws_list_empty", "  （还没有目录：收到第一条消息时会自动创建）"))
        limit = 30
        for entry in entries[:limit]:
            marker = " *" if entry.get("path") == current else "  "
            suffix = ""
            if entry.get("path") == current:
                suffix += " " + tr("qq_ws_mark_current", "← 当前")
            if entry.get("chats"):
                suffix += " " + tr(
                    "qq_ws_mark_used", "（{chats}）", chats=", ".join(entry["chats"]))
            if not entry.get("inside_root"):
                suffix += " " + tr("qq_ws_mark_external", "[root 之外]")
            lines.append(f"{marker} {entry.get('name')}{suffix}")
        if len(entries) > limit:
            lines.append(tr("qq_ws_list_more", "  …还有 {count} 个目录",
                            count=len(entries) - limit))
        lines.append(tr(
            "qq_ws_list_hint",
            "  切到某个目录：/workspace use <目录名>；新建：/workspace new <名字>。",
        ))
        return "\n".join(lines)

    def handle_workspace(args: List[str]) -> str:
        if is_help_request(args):
            return usage_for_owner(
                ctx, "workspace",
                tr("qq_ws_usage_card",
                   "用法：/workspace [status|list|use <目录|路径>|new <名字>|reset] [会话]"))
        instance = adapter()
        if instance is None:
            return no_adapter
        sessions = getattr(instance, "sessions", None)
        if sessions is None or not hasattr(sessions, "workspace_info"):
            return tr("qq_ws_unavailable", "当前适配器不支持工作区切换。")

        tokens = [str(a).strip() for a in (args or []) if str(a).strip()]
        target = _qq_chat_key()
        # Optional explicit conversation, accepted either before the verb
        # (``/workspace group:123 list``) or right after it
        # (``/workspace use group:123 <path>``).
        if tokens and _CHAT_KEY_RE.match(tokens[0]):
            target = tokens[0]
            tokens = tokens[1:]
        sub = tokens[0].lower() if tokens else ""
        rest = tokens[1:]
        if rest and _CHAT_KEY_RE.match(rest[0]):
            target = rest[0]
            rest = rest[1:]

        if not target:
            return tr(
                "qq_ws_not_qq",
                "工作区按 QQ 会话生效，请在要设置的群聊或私聊里发送 /workspace，"
                "或显式给出会话：/workspace use group:<群号> <目录>。",
            )
        if sessions.workspace_info(target) is None:
            return tr(
                "qq_ws_disabled",
                "没有启用「每会话独立工作区」：当前所有会话都运行在同一个目录里。",
            )

        if not sub or sub in _WS_STATUS_WORDS:
            return _render_workspace_status(sessions, target)

        if sub in _WS_LIST_WORDS:
            return _render_workspace_list(sessions, target)

        if sub in _WS_USE_WORDS:
            target_path = " ".join(rest).strip()
            if not target_path:
                return tr("qq_ws_use_missing",
                          "请给出要切换到的目录：/workspace use <目录名|路径>")
            existed = False
            try:
                resolved = sessions.resolve_workspace_target(target_path)
                import os as _os

                existed = _os.path.isdir(resolved)
            except Exception:
                existed = False
            before = sessions.workspace_for(target)
            try:
                path = sessions.set_workspace(target, target_path)
            except Exception as exc:
                return tr("qq_ws_switch_failed", "切换工作区失败：{error}", error=exc)
            text = tr(
                "qq_ws_switched",
                "✅ 工作区已切换\n  会话：{scope}\n  原目录：{before}\n  新目录：{after}",
                scope=_scope_label(target), before=before, after=path,
            )
            if not existed:
                text += "\n" + tr("qq_ws_switched_created", "（目录不存在，已自动创建）")
            text += "\n" + tr(
                "qq_ws_switch_note",
                "历史消息不会清空；模型从下一轮开始在这个目录里工作。",
            )
            return text

        if sub in _WS_NEW_WORDS:
            name = " ".join(rest).strip()
            if not name:
                return tr("qq_ws_new_missing",
                          "请给出目录名：/workspace new <名字>")
            import os as _os

            if (_os.path.isabs(_os.path.expanduser(name)) or name in (".", "..")
                    or "/" in name or "\\" in name):
                return tr(
                    "qq_ws_bad_name",
                    "目录名只能是 root 下的一个名字（不能是路径）。"
                    "要切到已有目录请用 /workspace use。",
                )
            try:
                resolved = sessions.resolve_workspace_target(name)
                existed = _os.path.isdir(resolved)
                path = sessions.set_workspace(target, name)
            except Exception as exc:
                return tr("qq_ws_switch_failed", "切换工作区失败：{error}", error=exc)
            message = ("qq_ws_new_existing" if existed else "qq_ws_new_created")
            note = (_i18n_t("qq_adapter_968b5371df", "目录已存在，已切过去。") if existed else _i18n_t("qq_adapter_922759771c", "已新建并切换。"))
            return tr(
                message,
                "✅ {note}\n  会话：{scope}\n  目录：{path}",
                note=note, scope=_scope_label(target), path=path,
            )

        if sub in _WS_RESET_WORDS:
            try:
                path = sessions.reset_workspace(target)
            except Exception as exc:
                return tr("qq_ws_switch_failed", "切换工作区失败：{error}", error=exc)
            info = sessions.workspace_info(target) or {}
            scope = _scope_label(target)
            if info.get("mode") == "shared":
                return tr(
                    "qq_ws_reset_shared",
                    "↩️ 已恢复共享目录（workspace.mode = shared）\n  会话：{scope}\n  目录：{path}",
                    scope=scope, path=path,
                )
            return tr(
                "qq_ws_reset",
                "↩️ 已回到本会话的独立目录\n  会话：{scope}\n  目录：{path}",
                scope=scope, path=path,
            )

        return tr(
            "qq_ws_usage_card",
            "用法：/workspace [status|list|use <目录|路径>|new <名字>|reset] [会话]",
        )

    registry.register(Command(
        name="workspace",
        aliases=["ws", "工作区"],
        description=tr(
            "qq_ws_command",
            "查看 / 切换当前 QQ 会话（群或私聊）的工作区目录"),
        handler=_guarded(handle_workspace),
        subcommands=[
            ("", tr("qq_ws_sub_status", "查看当前会话的工作区")),
            ("list", tr("qq_ws_sub_list", "列出 root 下的所有工作区目录")),
            (_i18n_t("qq_adapter_a0c34ac4d4", "use <目录名|路径>"), tr("qq_ws_sub_use", "切换到这个目录（不存在会自动创建）")),
            (_i18n_t("qq_adapter_9b875e5312", "new <名字>"), tr("qq_ws_sub_new", "在 root 下新建目录并切过去")),
            ("reset", tr("qq_ws_sub_reset", "回到本会话的默认独立目录")),
        ],
        examples=[
            "/workspace",
            "/workspace list",
            "/workspace use group_1127922516",
            "/workspace use /home/richard/projects/demo",
            "/workspace new bot-project",
            "/workspace reset",
        ],
        note=tr(
            "qq_ws_note",
            "默认每个群 / 私聊一个独立目录（workspace.mode = per_chat）："
            "data/plugin_data/qq_adapter/workspaces/group_<群号> 或 private_<QQ号>。"
            "不同会话互相看不到对方的文件，context_compactor 的工作区摘要也按目录"
            "隔离；用 use 把多个会话指到同一目录时才会共享。"
            "切换即时生效并持久化到 workspaces.json，重启后保持；历史消息不清空。"
            "管理命令，仅管理员可用。",
        ),
    ))

