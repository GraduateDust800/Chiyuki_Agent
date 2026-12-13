from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("admin")

from src.plugin import Plugin, PluginContext
from src.commands import Command
from src.chat import ChatSession
from src.history_view import MAX_PAGE_SIZE, render_history_page
from src.session_context import get_active_session
from datetime import datetime


def _short_time(value) -> str:
    """``2026-11-13T23:55:12`` -> ``11-13 23:55`` (raw text when unparsable)."""
    text = str(value or "").strip()
    if not text:
        return "-"
    try:
        return datetime.fromisoformat(text).strftime("%m-%d %H:%M")
    except ValueError:
        return text


def _profile_persona_override(session):
    """``(profile, persona dict)`` when the session's profile pins a persona."""
    profile = getattr(session, "profile", None) if session is not None else None
    persona = getattr(profile, "persona", None) if profile is not None else None
    if isinstance(persona, dict) and persona:
        return profile, persona
    return profile, None


def _profile_label(profile) -> str:
    if profile is None:
        return "-"
    return str(getattr(profile, "name", "") or getattr(profile, "id", "") or "-")


def _persona_override_warning(ctx, session) -> str:
    """Warn that a profile-pinned persona wins over the global one."""
    profile, persona = _profile_persona_override(session)
    if not persona:
        return ""
    return ctx.t(
        "persona_profile_override",
        "⚠️ 当前会话的配置档案「{profile}」单独设置了人格「{character}」，"
        "修改全局人格对当前会话不生效；需要改动请在配置档案里调整。",
        profile=_profile_label(profile),
        character=str(persona.get("character_id") or "-"),
    )


def _render_persona_list(ctx, entries, active_id, session) -> str:
    from src.command_help import (display_width, md_heading, md_quote, pad,
                                  style_for_platform)

    title = ctx.t("persona_list_title", "人格")
    hint = ctx.t("persona_usage", "使用 /persona <名称或ID> 切换全局人格。")
    profile, override = _profile_persona_override(session)
    if override:
        source = ctx.t("persona_source_profile", "配置档案「{profile}」覆盖",
                       profile=_profile_label(profile))
    else:
        source = ctx.t("persona_source_global", "全局")
    effective = "-"
    if session is not None and hasattr(session, "_active_persona"):
        try:
            effective = str(session._active_persona()[0] or "-")
        except Exception:
            effective = "-"
    effective_line = ctx.t("persona_effective",
                           "当前会话生效：{name}（{source}）",
                           name=effective, source=source)
    warning = _persona_override_warning(ctx, session)

    if style_for_platform() == "markdown":
        parts = [md_heading(2, f"🎭 {title} · {len(entries)}")]
        items = []
        for persona in entries:
            mark = "▶ " if persona.get("id") == active_id else ""
            line = (f"- {mark}**{persona.get('name')}** "
                    f"(`{persona.get('id')}`)")
            character_id = str(persona.get("character_id") or "").strip()
            if character_id and character_id != persona.get("name"):
                line += f" — {character_id}"
            items.append(line)
        parts.append("\n".join(items) or ctx.t("persona_none", "（人格库为空）"))
        notes = [effective_line]
        if warning:
            notes.append(warning)
        notes.append(f"💡 {hint}")
        parts.append(md_quote("\n".join(notes)))
        return "\n\n".join(parts)

    rows = []
    for persona in entries:
        mark = "▶" if persona.get("id") == active_id else " "
        label = f"{persona.get('name')} ({persona.get('id')})"
        character_id = str(persona.get("character_id") or "").strip()
        meta = "" if not character_id or character_id == persona.get("name") else character_id
        rows.append((mark, label, meta))
    width = max((display_width(label) for _, label, _ in rows), default=0)
    lines = [f"🎭 {title} · {len(entries)}"]
    if rows:
        for mark, label, meta in rows:
            line = f"  {mark} {pad(label, width)}"
            if meta:
                line += f"  {meta}"
            lines.append(line.rstrip())
    else:
        lines.append(ctx.t("persona_none", "（人格库为空）"))
    lines.append(effective_line)
    if warning:
        lines.append(warning)
    lines.append(f"💡 {hint}")
    return "\n".join(lines)


def _render_session_list(ctx, data, hint: str = "") -> str:
    from src.command_help import (display_width, md_heading, md_quote, pad,
                                  style_for_platform)

    topics = data.get("topics") or []
    current = data.get("current")
    title = ctx.t("session_list_title", "会话")
    # WebUI 的列表说明要怎么切会话（侧边栏），CLI/QQ 则是 /session switch。
    hint = hint or ctx.t(
        "session_usage", "使用 /session switch <ID|名称|序号> 切换会话。")
    count_tpl = ctx.t("session_count", "{count} 条消息")
    updated_tpl = ctx.t("session_updated", "更新于 {time}")

    def _meta(topic) -> str:
        try:
            count = count_tpl.format(count=int(topic.get("message_count") or 0))
        except (KeyError, ValueError):
            count = f"{topic.get('message_count') or 0}"
        try:
            updated = updated_tpl.format(time=_short_time(topic.get("updated_at")))
        except (KeyError, ValueError):
            updated = _short_time(topic.get("updated_at"))
        return f"{count} · {updated}"

    if style_for_platform() == "markdown":
        parts = [md_heading(2, f"🗂️ {title} · {len(topics)}")]
        items = []
        for index, topic in enumerate(topics, 1):
            mark = "▶ " if topic.get("id") == current else ""
            items.append(
                f"- {mark}**{index}. {topic.get('name')}** "
                f"(`{topic.get('id')}`) — {_meta(topic)}"
            )
        parts.append("\n".join(items))
        parts.append(md_quote(f"💡 {hint}"))
        return "\n\n".join(parts)

    rows = []
    for index, topic in enumerate(topics, 1):
        mark = "▶" if topic.get("id") == current else " "
        rows.append((mark, f"{index}. {topic.get('name')} ({topic.get('id')})",
                     _meta(topic)))
    width = max((display_width(label) for _, label, _ in rows), default=0)
    lines = [f"🗂️ {title} · {len(topics)}"]
    for mark, label, meta in rows:
        line = f"  {mark} {pad(label, width)}  {meta}"
        lines.append(line.rstrip())
    lines.append(f"💡 {hint}")
    return "\n".join(lines)


def _session_platform(umo: str) -> str:
    """Which frontend a session UMO belongs to (``web`` / ``qq`` / ``cli``)."""
    raw = str(umo or "")
    for name in ("web", "qq", "cli"):
        if raw.startswith(name + ":"):
            return name
    return ""


def _web_session_id(umo: str) -> str:
    """The WebUI session id inside ``web:session:<sid>`` (``""`` otherwise)."""
    raw = str(umo or "")
    prefix = "web:session:"
    return raw[len(prefix):] if raw.startswith(prefix) else ""


def _web_session_index(sid: str):
    """Look a WebUI session up in the per-account index the sidebar reads.

    Returns ``(owner, entry, sessions)``. Everything is empty/``None`` when the
    WebUI plugin is unavailable, or when the id is not persisted yet -- a
    brand-new conversation is saved on its first turn, not when it is created,
    so the caller must still handle "only the live session" gracefully.
    """
    if not sid:
        return None, None, []
    try:
        from plugins.web_ui import storage as web_storage
    except Exception:
        return None, None, []
    try:
        owners = [None] + list(web_storage.list_owners())
    except Exception:
        owners = [None]
    for owner in owners:
        try:
            sessions = web_storage.load_index(owner)
        except Exception:
            continue
        entry = next((item for item in sessions if item.get("id") == sid), None)
        if entry is not None:
            return owner, entry, sessions
    return None, None, []


def _render_session_info(ctx, session, umo: str, history,
                         topic=None, name: str = "") -> str:
    """One conversation's identity: platform, session id, topic and counts."""
    from src.command_help import (display_width, md_heading, md_quote, pad,
                                  style_for_platform)
    from src.session_topics import count_messages

    topic = topic or {}
    platform = _session_platform(umo)
    platform_label = {"web": "WebUI", "qq": "QQ", "cli": "CLI"}.get(
        platform, platform or "-")
    sid = _web_session_id(umo)
    topic_id = str(topic.get("id") or "")
    topic_name = str(topic.get("name") or "")
    session_id = sid or topic_id or umo
    try:
        count_text = ctx.t("session_count", "{count} 条消息").format(
            count=count_messages(history))
    except (KeyError, ValueError):
        count_text = str(count_messages(history))

    id_label = ctx.t("session_info_id", "会话 ID")
    workspace_label = ctx.t("session_info_workspace", "工作目录")
    rows = [(ctx.t("session_info_platform", "平台"), platform_label),
            (id_label, session_id)]
    if str(name or "").strip():
        rows.append((ctx.t("session_info_name", "名称"), str(name).strip()))
    if topic_id:
        rows.append((ctx.t("session_info_topic", "当前话题"),
                     f"{topic_name or '-'} ({topic_id})"))
    rows.append((ctx.t("session_info_count", "消息数"), count_text))
    mode = str(getattr(session, "active_mode_id", "") or "").strip()
    if mode:
        rows.append((ctx.t("session_info_mode", "模式"), mode))
    workspace = str(getattr(session, "workspace", "") or "").strip()
    if workspace:
        rows.append((workspace_label, workspace))
    if umo:
        rows.append((ctx.t("session_info_key", "存储键"), umo))

    if platform == "web":
        hint = ctx.t(
            "session_web_hint",
            "在侧边栏切换会话；/session list 可查看全部会话。")
    else:
        hint = ctx.t(
            "session_usage", "使用 /session switch <ID|名称|序号> 切换会话。")
    title = ctx.t("session_info_title", "当前会话")

    if style_for_platform() == "markdown":
        body = []
        for key, value in rows:
            if key in (id_label, workspace_label):
                body.append(f"- **{key}**: `{value}`")
            else:
                body.append(f"- **{key}**: {value}")
        return "\n\n".join([
            md_heading(2, f"🪪 {title}"),
            "\n".join(body),
            md_quote(f"💡 {hint}"),
        ])

    width = max((display_width(key) for key, _ in rows), default=0)
    lines = [f"🪪 {title}"]
    lines.extend(f"  {pad(key + ':', width + 1)} {value}" for key, value in rows)
    lines.append(f"💡 {hint}")
    return "\n".join(lines)


def _render_web_session_list(ctx, session, umo: str, history=None) -> str:
    """``/session list`` inside the WebUI: the sidebar's conversations.

    Switching/creating/deleting still belongs to the sidebar -- the browser only
    learns about it through a socket event, so a server-side swap would desync
    an open tab. Reading the list (and the current id) from the chat is still
    useful for bug reports, scripts and "which conversation am I in?".
    """
    from src.session_topics import count_messages

    sid = _web_session_id(umo)
    _owner, entry, sessions = _web_session_index(sid)
    if sessions:
        items = [dict(item) for item in sessions]
    else:
        # Not in the index yet: show the live conversation by itself.
        items = [{
            "id": sid or umo,
            "name": str((entry or {}).get("name") or "")
            or ctx.t("session_web_unnamed", "未命名会话"),
            "message_count": count_messages(history),
            "updated_at": datetime.now().isoformat(),
        }]
    for item in items:
        if item.get("id") == sid and history is not None:
            # The index snapshot can lag one turn behind the live history.
            item["message_count"] = count_messages(history)
    items.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return _render_session_list(
        ctx, {"topics": items, "current": sid},
        hint=ctx.t(
            "session_web_hint_more",
            "WebUI 的切换 / 新建 / 删除请在侧边栏操作；"
            "/session id 可查看当前会话 ID。"))


def _replace_history(session, history) -> None:
    """Install ``history`` as the live conversation, in place.

    Frontends hold a reference to ``conversation_history`` (the QQ adapter saves
    it, the CLI prints from it), so it must be mutated instead of rebound. An
    interrupted-turn checkpoint belongs to the previous topic and is dropped.
    """
    target = getattr(session, "conversation_history", None)
    if target is None:
        return
    target[:] = list(history or [])
    if hasattr(session, "pending_resume"):
        session.pending_resume = None
    # The steps captured from a preempted turn belong to the old topic too.
    reset_context = getattr(session, "reset_turn_context", None)
    if callable(reset_context):
        reset_context()


def _guarded_command(ctx, key: str, handler):
    """Wrap a command handler so an unexpected exception becomes a reply.

    Commands run inside frontend loops (the CLI REPL, QQ/WebUI workers); an
    exception escaping them takes down the conversation instead of printing one
    error line. Disk-full, permissions or a malformed JSON store must not do
    that.
    """
    def wrapper(args):
        try:
            return handler(args)
        except Exception as exc:  # pragma: no cover - defensive
            return ctx.t(key, "操作失败：{error}", error=exc)
    return wrapper


def _flatten_injection_text(value) -> str:
    """Flatten one ``message:system_injections`` result into plain text.

    Plugins may return a string, a tuple/list of strings, or ``None`` (nothing
    to inject). Remote hooks relay their result list as-is, so a single opted
    out hook can surface a nested ``[None]`` here -- joining that blindly raises
    ``TypeError`` and takes down system prompt construction (and therefore
    every new WebUI session) instead of just skipping one injection.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (tuple, list, set)):
        parts = [_flatten_injection_text(item) for item in value]
        return "\n".join(part for part in parts if part.strip())
    return str(value)


class AdminPlugin(Plugin):
    name = "admin"
    description = "Plugin management and system information"
    help_icon = "🛠️"
    help_title = _i18n_t("admin_4989b5cf94", "管理")
    _system_message = None

    def on_load(self, ctx: PluginContext):
        # Fix: normalize message:system_injections returns (handles plugins that
        # return tuple/list instead of str, like Basic_Rules.py)
        original_emit = ctx.hook_manager.emit

        def wrapped_emit(event, **kwargs):
            results = original_emit(event, **kwargs)
            if event == 'message:system_injections':
                normalized = []
                for r in results:
                    text = _flatten_injection_text(r)
                    if text:
                        normalized.append(text)
                return normalized
            return results

        ctx.hook_manager.emit = wrapped_emit

        original_build = ChatSession._build_system_message

        def patched_build(self):
            result = original_build(self)
            AdminPlugin._system_message = result
            return result

        ChatSession._build_system_message = patched_build

        pm = ctx.plugin_manager

        def show_help(args: list[str]) -> str:
            from src.command_help import (render_command_overview,
                                          render_command_usage)
            from src.commands import COMMAND_DENIED, COMMAND_DISABLED

            registry = ctx.command_registry
            query = next(
                (str(a).strip() for a in (args or []) if str(a).strip()), ""
            ).lstrip("/")
            if not query:
                return render_command_overview(registry, ctx.i18n)

            cmd, status = registry.resolve(query)
            if status == COMMAND_DENIED:
                return ctx.t(
                    "command_forbidden",
                    "Command /{cmd} requires administrator permission. "
                    "Send /help to see the commands available to you.",
                    cmd=query,
                )
            if status == COMMAND_DISABLED:
                return ctx.t(
                    "command_unavailable",
                    "Command /{cmd} exists but the plugin that owns it is not "
                    "enabled in the active profile",
                    cmd=query,
                )
            if cmd is not None:
                text = render_command_usage(registry, cmd.name, ctx.i18n)
                if text:
                    return text

            # Unknown command: offer the closest names instead of a bare error.
            import difflib

            candidates: list[str] = []
            for c in registry.list_all():
                candidates.append(c.name)
                candidates.extend(c.aliases)
            matches = difflib.get_close_matches(query, candidates, n=3, cutoff=0.5)
            message = ctx.t("help_unknown_command", "No command named /{cmd}.",
                            cmd=query)
            if matches:
                message += "\n" + ctx.t(
                    "help_did_you_mean", "Did you mean: {suggestions}?",
                    suggestions=", ".join("/" + m for m in matches),
                )
            return message

        ctx.command_registry.register(Command(
            name="help",
            description=ctx.t("help_command", "List all available commands"),
            handler=show_help,
            aliases=["h", "commands"],
            usage=_i18n_t("admin_0c566552a0", "[命令名]"),
            note=_i18n_t("admin_286892a54d", "不带参数按插件分组列出全部命令；带命令名查看该命令的详细用法。"),
            examples=["/help", "/help kb"],
            # Public: strangers need a way to discover their own command set.
            permission="public",
        ))

        def list_plugins(args: list[str]) -> str:
            from src.command_help import render_plugin_list
            from src.session_context import plugin_allowed

            if not pm or not pm.plugins:
                return ctx.t("no_plugins", "No plugins loaded.")
            plugins = [p for p in pm.plugins if plugin_allowed(getattr(p, "name", None))]
            return render_plugin_list(plugins, ctx.i18n)

        ctx.command_registry.register(Command(
            name="plugins",
            description=ctx.t("plugins_title", "List all loaded plugins"),
            handler=list_plugins,
            aliases=["pl"],
        ))

        def list_tools(args: list[str]) -> str:
            from src.command_help import render_tool_list

            # Every tool the current profile/mode enables, not just the ones
            # already loaded on demand: this command is for discovery.
            tools = ctx.tool_registry.list_all_definitions()
            return render_tool_list(tools, ctx.i18n)

        ctx.command_registry.register(Command(
            name="tools",
            description=ctx.t("tools_title", "List all registered tool functions"),
            handler=list_tools,
            aliases=["functions", "funcs"],
        ))

        def show_system(args: list[str]) -> str:
            if AdminPlugin._system_message is None:
                return "System message not yet built. Send a message first."
            content = AdminPlugin._system_message.get('content', '')
            return f"=== System Prompt ===\n\n{content}"

        ctx.command_registry.register(Command(
            name="system",
            description=_i18n_t("admin_1877dc5152", "查看完整系统提示词（含插件注入）"),
            handler=show_system,
            aliases=["sysprompt", "sp"],
        ))

        def show_history(args: list[str]) -> str:
            """Print the active session's transcript, one page per call.

            Every frontend binds the session around command execution (the CLI
            in ``ChatSession._handle_slash_command``, the WebUI and the QQ
            adapter in their command workers), so ``get_active_session()`` is
            all this needs — no per-platform branch here.
            """
            from src.command_help import is_help_request, usage_for_owner

            if is_help_request(args):
                return usage_for_owner(
                    ctx, "history", _i18n_t("admin_1495b5cc6c", "用法：/history [页码] [每页条数]"))

            page, size = 1, None
            try:
                if args:
                    page = int(args[0])
                if len(args) > 1:
                    size = int(args[1])
                if page < 1 or (size is not None and not 1 <= size <= MAX_PAGE_SIZE):
                    raise ValueError
            except (TypeError, ValueError):
                return ctx.t(
                    "history_bad_args",
                    "参数无效：/history [页码] [每页条数]（每页 1–50 条），"
                    "例如 /history 2 30",
                )

            session = get_active_session()
            if session is None:
                return ctx.t("mode_no_session",
                             "当前没有活动会话，请在对话中使用该命令。")
            history = getattr(session, "conversation_history", None) or []
            return render_history_page(
                history, page=page, page_size=size, i18n=ctx.i18n)

        ctx.command_registry.register(Command(
            name="history",
            description=ctx.t("history_command",
                              "查看当前会话的完整对话记录（分页）"),
            handler=show_history,
            aliases=["hist"],
            usage=_i18n_t("admin_538558284c", "[页码] [每页条数]"),
            examples=["/history", "/history 2", "/history 2 30"],
            note=ctx.t(
                "history_note",
                "第 1 页是最新的一页，页码越大越早；被上下文压缩替换掉的早期消息"
                "会显示为「已压缩」摘要块。默认每页 20 条（QQ 10 条），最多 50 条。"
                "只包含当前仍在上下文中的记录（更早的已被裁剪或压缩）。",
            ),
        ))

        def handle_persona(args: list[str]) -> str:
            """List the persona library, or switch the active persona.

            The persona store is the same one the WebUI admin panel edits; an
            activation mirrors the character into ``config.json`` and updates
            the shared ``MainModelClient`` so the next turn already speaks as
            the new character. When the session's configuration profile pins
            its own persona, that override wins -- say so instead of pretending
            the switch took effect here.
            """
            from src import personas as persona_store
            from src.chat import live_sessions
            from src.command_help import is_help_request, usage_for_owner

            if is_help_request(args):
                return usage_for_owner(ctx, "persona", _i18n_t("admin_f03f3f13d9", "用法：/persona [名称或ID]"))

            session = get_active_session()
            # The QQ command worker does not re-resolve profiles per command;
            # do it here so the "profile pins a persona" warning is accurate.
            refresh_profile = getattr(session, "_refresh_profile", None)
            if callable(refresh_profile):
                try:
                    refresh_profile()
                except Exception:
                    pass
            query = " ".join(str(a) for a in (args or [])).strip()
            try:
                state = persona_store.list_personas()
            except Exception as exc:
                return ctx.t("persona_store_error", "读取人格库失败：{error}",
                             error=exc)
            entries = list(state.get("personas") or [])
            active_id = state.get("active")

            if not query:
                return _render_persona_list(ctx, entries, active_id, session)
            if not entries:
                return ctx.t("persona_none", "（人格库为空）")

            target = persona_store.find_persona(query)
            if target is None:
                names = "、".join(
                    f"{p.get('name')}({p.get('id')})" for p in entries)
                return ctx.t("persona_not_found",
                             "未找到人格：{name}。可用（名称(ID)）：{personas}",
                             name=query, personas=names)
            try:
                persona = persona_store.activate(str(target.get("id")))
            except Exception as exc:
                return ctx.t("persona_switch_failed", "切换人格失败：{error}",
                             error=exc)

            # Every session rebuilds its system prompt from the shared
            # MainModelClient at the start of a turn; update it here and drop
            # the per-profile cloned clients so no session keeps the old
            # character until it restarts.
            character_id = str(persona.get("character_id") or "")
            system_prompt = str(persona.get("system_prompt") or "")
            sessions = live_sessions()
            base = (getattr(session, "main_client", None)
                    if session is not None else None)
            if base is None:
                base = next((getattr(s, "main_client", None) for s in sessions
                             if getattr(s, "main_client", None) is not None), None)
            if base is not None:
                try:
                    base.character_id = character_id or "(Default)"
                    base.system_prompt = system_prompt or "(Default)"
                except Exception:
                    pass
            for live in sessions:
                try:
                    live._main_client_override = None
                except Exception:
                    pass

            message = ctx.t(
                "persona_switched",
                "已切换到人格「{name}」（character_id={character_id}），"
                "下一轮对话生效。",
                name=str(persona.get("name") or character_id or "-"),
                character_id=character_id or "-",
            )
            warning = _persona_override_warning(ctx, session)
            if warning:
                message += "\n\n" + warning
            return message

        ctx.command_registry.register(Command(
            name="persona",
            description=ctx.t("persona_command",
                              "列出或切换人格（/persona <名称或ID>）"),
            handler=_guarded_command(ctx, "persona_error", handle_persona),
            usage=_i18n_t("admin_82a4f6a653", "[名称或ID]"),
            examples=["/persona", "/persona ShirohaMiyu"],
            note=ctx.t(
                "persona_note",
                "人格库位于 data/plugin_data/Web/personas.json，与 WebUI「人格管理」"
                "共用；切换后会写入 config.json 并立即对之后的对话生效。"
                "若当前会话的配置档案单独设置了人格，改全局人格对它不生效。",
            ),
        ))

        def handle_session(args: list[str]) -> str:
            """Manage this chat's conversation topics (list/switch/new/delete).

            CLI and QQ chats own a live ``ChatSession`` whose history can be
            swapped, so they get the full topic store. The WebUI keeps its
            conversations in its own per-account store and switches them from
            the sidebar, so there only the read-only views (``list`` / ``id``)
            are served from chat.
            """
            from src.command_help import is_help_request, usage_for_owner
            from src.session_topics import ChatTopicStore

            if is_help_request(args):
                return usage_for_owner(
                    ctx, "session",
                    _i18n_t("admin_594e4aebe8", "用法：/session list | id | switch <ID|名称|序号> | "
                    "new [名称] | delete <ID|名称|序号>"))

            session = get_active_session()
            if session is None:
                return ctx.t("mode_no_session",
                             "当前没有活动会话，请在对话中使用该命令。")
            umo = str(getattr(session, "umo", "") or "")
            history = getattr(session, "conversation_history", None)
            if not umo:
                return ctx.t("session_no_chat",
                             "当前会话缺少 UMO 标识，无法管理多份历史。")

            web = _session_platform(umo) == "web"
            template = ctx.t("session_default_name", "会话 {n}")
            sub = str(args[0] if args else "list").strip().lower()
            rest = args[1:] if args else []

            if sub in ("id", "sid", "info", "status"):
                topic = None
                name = ""
                if web:
                    _owner, entry, _sessions = _web_session_index(
                        _web_session_id(umo))
                    name = str((entry or {}).get("name") or "")
                elif history is not None:
                    data = ChatTopicStore(umo).list(
                        history, name_template=template)
                    topic = next(
                        (item for item in data.get("topics") or []
                         if item.get("id") == data.get("current")), None)
                return _render_session_info(
                    ctx, session, umo, history, topic=topic, name=name)

            if web:
                if sub in ("list", "ls"):
                    return _render_web_session_list(ctx, session, umo, history)
                return ctx.t(
                    "session_web_unsupported",
                    "WebUI 的会话请在侧边栏切换 / 新建 / 删除；"
                    "/session 在 WebUI 支持 list（列出会话）和 id（当前会话 ID）。",
                )

            if history is None:
                return ctx.t("session_no_chat",
                             "当前会话缺少 UMO 标识，无法管理多份历史。")

            store = ChatTopicStore(umo)

            if sub in ("list", "ls"):
                return _render_session_list(
                    ctx, store.list(history, name_template=template))

            if sub == "switch":
                query = " ".join(str(a) for a in rest).strip()
                if not query:
                    return ctx.t("session_switch_usage",
                                 "用法：/session switch <ID|名称|序号>")
                topic, new_history, changed = store.switch(
                    query, history, name_template=template)
                if topic is None:
                    return ctx.t("session_not_found",
                                 "未找到会话：{name}。用 /session list 查看。",
                                 name=query)
                if changed:
                    _replace_history(session, new_history)
                    return ctx.t("session_switched",
                                 "已切换到会话「{name}」（{count} 条消息）。",
                                 name=str(topic.get("name") or "-"),
                                 count=int(topic.get("message_count") or 0))
                return ctx.t("session_already",
                             "当前已在会话「{name}」（{count} 条消息）。",
                             name=str(topic.get("name") or "-"),
                             count=int(topic.get("message_count") or 0))

            if sub == "new":
                name = " ".join(str(a) for a in rest).strip()
                topic = store.create(name or None, history,
                                     name_template=template)
                _replace_history(session, [])
                return ctx.t("session_created",
                             "已新建会话「{name}」并切换过去。",
                             name=str(topic.get("name") or "-"))

            if sub in ("delete", "rm", "del"):
                query = " ".join(str(a) for a in rest).strip()
                if not query:
                    return ctx.t("session_delete_usage",
                                 "用法：/session delete <ID|名称|序号>")
                result = store.delete(query, history, name_template=template)
                if not result.get("ok"):
                    return ctx.t("session_not_found",
                                 "未找到会话：{name}。用 /session list 查看。",
                                 name=query)
                deleted = result.get("deleted") or {}
                if result.get("was_current"):
                    next_topic = result.get("next") or {}
                    _replace_history(session, result.get("history") or [])
                    return ctx.t(
                        "session_deleted_current",
                        "已删除当前会话「{name}」，已切换到「{next}」。",
                        name=str(deleted.get("name") or "-"),
                        next=str(next_topic.get("name") or "-"),
                    )
                return ctx.t("session_deleted", "已删除会话「{name}」。",
                             name=str(deleted.get("name") or "-"))

            return ctx.t(
                "session_unknown_subcommand",
                "未知子命令：{cmd}。用法：/session list | id | switch <ID|名称|序号> "
                "| new [名称] | delete <ID|名称|序号>",
                cmd=sub,
            )

        ctx.command_registry.register(Command(
            name="session",
            description=ctx.t(
                "session_command",
                "管理当前聊天的多份历史（list / id / switch / new / delete；"
                "WebUI 仅支持查询）"),
            handler=_guarded_command(ctx, "session_error", handle_session),
            subcommands=[
                ("list | ls",
                 ctx.t("session_sub_list", "列出本聊天的全部会话历史")),
                ("id | sid | info | status",
                 ctx.t("session_sub_id",
                       "查看当前会话 ID、消息数与工作目录")),
                (_i18n_t("admin_016007133a", "switch <ID|名称|序号>"),
                 ctx.t("session_sub_switch", "切换到指定会话历史")),
                (_i18n_t("admin_22ef35e634", "new [名称]"),
                 ctx.t("session_sub_new", "新建一份会话历史并切换过去")),
                (_i18n_t("admin_81607379d2", "delete <ID|名称|序号> | rm | del"),
                 ctx.t("session_sub_delete", "删除指定会话历史")),
            ],
            examples=[
                "/session list",
                "/session id",
                "/session switch 2",
                _i18n_t("admin_edbf41728b", "/session new 新话题"),
                "/session rm 3",
            ],
            note=ctx.t(
                "session_note",
                "每个 CLI / QQ 聊天可以保存多份互不干扰的历史；切换前会先把当前"
                "对话存回它所属的会话，不会丢消息。删除当前会话会丢弃其上下文并"
                "自动切到另一份（没有其他会话时新建一份空的）。WebUI 在聊天里"
                "可用 list / id 查询侧边栏会话与当前会话 ID，切换 / 新建 / 删除"
                "仍在侧边栏操作。",
            ),
        ))

        def handle_stop(args: list[str]) -> str:
            """Stop everything the current session is doing.

            The turn's cancellation token cuts the main-model stream, kills
            tools that registered a cancellation hook (``execute_shell``
            terminates its whole process group), drops queued messages and
            releases a blocked ``ask_user``. Auxiliary model calls (thinking
            summaries, vision, memory) are left alone. The CLI generates
            synchronously, so there is nothing a command could interrupt there.
            """
            from src.command_help import is_help_request, usage_for_owner

            if is_help_request(args):
                return usage_for_owner(ctx, "stop", _i18n_t("admin_ca366e1839", "用法：/stop"))

            session = get_active_session()
            if session is None:
                return ctx.t("mode_no_session",
                             "当前没有活动会话，请在对话中使用该命令。")
            umo = str(getattr(session, "umo", "") or "")
            if umo.startswith("cli:"):
                return ctx.t(
                    "stop_cli_unsupported",
                    "CLI 是同步生成，命令无法在生成过程中打断；请按 Ctrl+C 中止。",
                )
            request_stop = getattr(session, "request_stop", None)
            if not callable(request_stop):
                return ctx.t("stop_error", "当前会话不支持停止。")
            count = request_stop()
            if count:
                return ctx.t(
                    "stop_requested",
                    "⏹ 已停止 {count} 个进行中的回合：主模型生成已中断，"
                    "正在执行的工具已被终止。",
                    count=count,
                )
            return ctx.t("stop_idle", "当前没有正在生成的内容。")

        ctx.command_registry.register(Command(
            name="stop",
            description=ctx.t(
                "stop_command",
                "停止当前会话的全部任务（主模型生成、正在执行的工具、排队消息）"),
            handler=_guarded_command(ctx, "stop_error", handle_stop),
            usage="",
            examples=["/stop"],
            note=ctx.t(
                "stop_note",
                "停止当前会话的全部任务：主模型的流式生成立即中断；正在执行的"
                "工具（包括 execute_shell 启动的子进程）会被终止；QQ 里尚未处理"
                "的消息和阻塞中的提问也会一并释放；支持取消的子代理等长任务同样"
                "结束。摘要模型、视觉模型与记忆整理等辅助调用不受影响。CLI 为"
                "同步生成，请用 Ctrl+C。",
            ),
        ))

        def persist_cli_topic(**kwargs):
            """Keep the CLI's current topic on disk after every turn.

            The CLI has no other history persistence, so without this a
            conversation held after ``/session new`` would disappear on exit and
            its stored topic would look empty. QQ is skipped on purpose: the
            adapter already saves the live history itself, and the topic store
            refreshes the current topic at the next ``/session`` call.
            """
            session = get_active_session()
            umo = str(getattr(session, "umo", "") or "")
            if not umo.startswith("cli:"):
                return None
            history = kwargs.get("history")
            if history is None:
                history = getattr(session, "conversation_history", None)
            if history is None:
                return None
            try:
                from src.session_topics import ChatTopicStore

                ChatTopicStore(umo).list(
                    history,
                    name_template=ctx.t("session_default_name", "会话 {n}"),
                )
            except Exception:
                pass
            return None

        ctx.hook_manager.on("conversation:after_turn", persist_cli_topic)

