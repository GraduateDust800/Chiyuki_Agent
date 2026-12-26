"""Long-term memory plugin (Atom + Hybrid, ported).

源自另一个桌宠的记忆系统并移植为 Chiyuki 插件，保持“仅插件、不改框架”：

- 每轮对话前用当前用户消息召回相关记忆（LLM 关键词 + BM25/向量混合检索），
  以 ``ContextInjection`` 注入上下文；
- **按人格隔离存储**：运行时从配置档案的 ``persona.character_id`` 解析当前
  人格，每个人格拥有独立的 SQLite / 向量 / 永久记忆文件；未设置人格时使用
  ``_Default``；
- 每个会话（scope）维护独立待整理缓冲，满足「每 N 轮」或「空闲 N 秒」任一条件
  就在后台线程抽取记忆原子（类型/重要性/衰减），只送上次整理后的新增消息；
- 记忆原子存于 SQLite（FTS5）并单独持久化向量；生命周期管理会衰减、清理过期、
  强化被访问的记忆；
- **分层原话档案**：``archive/<scope>/YYYY-MM-DD.md`` 是日索引，
  ``YYYY-MM-DD/HH.md`` 是小时文件，里面按 ``## HH:MM`` 切分钟节点。写入是纯
  文本追加，不调用模型、不消耗 token；回想时只读命中的那一个窗口；
- 提供 AI 工具（store_memory / search_memories / ... / recall_archive /
  search_archive）与 ``/memory`` 命令；
- 支持 ``user_memory.json`` 用户可编辑的永久记忆；
- 保留 QQ 群/私聊的 scope 隔离，并可按**平台**（web / qq / cli）与**工作区**
  （当前目录）继续细分；作用域写成 ``<会话>@<平台>:<工作区>``，见 ``scopes.py``
  与配置里的 ``isolation`` 段。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("long_term_memory")

import json
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from src.plugin import Plugin, PluginContext, ContextInjection
from src.tools import ToolDef

from src.logger import get_logger

from .persona import PersonaContext, sanitize_persona_key

log = get_logger("long_term_memory")


class LongTermMemoryPlugin(Plugin):
    name = "long_term_memory"
    description = _i18n_t("long_term_memory_d69b6bb403", "原子化长期记忆 + 分层原话档案：按人格隔离的混合检索注入、后台整理、生命周期衰减")
    help_icon = "🧠"
    help_title = _i18n_t("long_term_memory_2e42f7fd74", "长期记忆")

    def __init__(self):
        self._registry = None
        self._ctx: Optional[PluginContext] = None
        self._config: Dict[str, Any] = {}
        self._startup_kwargs: dict = {}
        # Each (persona, scope) pair has its own pending buffer. Keeping the
        # persona in the key is what prevents messages from a session that
        # switched profiles from being consolidated into the new persona.
        self._pending: Dict[Tuple[str, str], dict] = {}
        self._pending_lock = threading.Lock()
        self._pending_max = 80
        self._consolidation_interval = 5
        self._idle_seconds = 120.0
        self._sweeper: Optional[threading.Thread] = None
        self._sweeper_stop = threading.Event()
        # Runtime hooks use a separate owner so teardown/reload only removes
        # them and leaves the app:startup/app:shutdown lifecycle hooks alone.
        self._runtime_owner = None
        self._embedder = None
        self._profile_manager = None
        self._archive_cfg: Dict[str, Any] = {}

    # ------------------------------------------------------------------ setup

    def on_load(self, ctx: PluginContext):
        ctx.add_cli_argument(
            '--no-memory', action='store_true',
            help='Disable the long-term memory plugin for this run',
        )

        def on_startup(**kwargs):
            args = kwargs.get('args')
            if getattr(args, 'no_memory', False):
                log.warning("Long-term memory disabled via --no-memory")
                return
            self._start(ctx, kwargs)

        def on_shutdown(**kwargs):
            self._teardown(ctx)

        ctx.hook_manager.on('app:startup', on_startup, owner=self)
        ctx.hook_manager.on('app:shutdown', on_shutdown, owner=self)
        log.info("Long-term memory plugin loaded")

    def on_config_reload(self, ctx: PluginContext):
        self._teardown(ctx)
        self._start(ctx, self._startup_kwargs)
        log.info(_i18n_t("long_term_memory_26e3becfda", "配置已重载"))

    def _start(self, ctx: PluginContext, kwargs: dict):
        self._startup_kwargs = kwargs

        from .config import load_config, migrate_legacy_storage
        from .embedder import create_embedder
        from .registry import PersonaMemoryRegistry

        config = load_config()
        self._config = config
        self._profile_manager = getattr(ctx, "profile_manager", None)
        if not config.get("enabled", True):
            log.warning("Long-term memory disabled in config")
            return

        debug = bool(config.get("debug"))

        # summary 模型（同时用于记忆抽取与关键词提取）。
        # summarizer.provider=custom 时使用插件自带的独立 LLM/供应商，
        # 否则沿用核心配置的 summary_model。
        summary_client = None
        summary_cfg = getattr(ctx.app_config, "summary_model", None) if ctx.app_config else None
        fallback_base_url = getattr(summary_cfg, "base_url", "") or ""
        fallback_api_key = getattr(summary_cfg, "api_key", "") or ""
        summarizer_cfg = config.get("summarizer", {}) or {}
        if summarizer_cfg.get("enabled", True):
            try:
                from src.models import SummaryModelClient
                from .config import build_summary_model_config

                custom_cfg = build_summary_model_config(summarizer_cfg)
                if custom_cfg is not None:
                    summary_client = SummaryModelClient(custom_cfg)
                    fallback_base_url = custom_cfg.base_url or fallback_base_url
                    fallback_api_key = custom_cfg.api_key or fallback_api_key
                    log.info(_i18n_t(
                        "long_term_memory_custom_summarizer",
                        "记忆总结使用独立模型: {0}", (custom_cfg.model),
                    ))
                elif summary_cfg is not None:
                    summary_client = SummaryModelClient(summary_cfg)
            except Exception as exc:
                log.error(_i18n_t("long_term_memory_f91c8d786e", "summary 模型初始化失败: {0}", (exc)))

        embedder = create_embedder(
            config.get("embedding", {}),
            fallback_base_url=fallback_base_url,
            fallback_api_key=fallback_api_key,
        )
        self._embedder = embedder

        main_cfg = getattr(ctx.app_config, "main_model", None) if ctx.app_config else None
        fallback_character_id = str(
            getattr(main_cfg, "character_id", "") or ""
        ).strip()
        fallback_system_prompt = str(
            getattr(main_cfg, "system_prompt", "") or ""
        )

        # 旧版本在 persona_id 为空时直接写在根目录；这里一次性迁移到
        # 手动配置的固定人格，或当前全局人格目录，避免升级后旧记忆“消失”。
        legacy_persona = (
            str(config.get("persona_id") or "").strip()
            or fallback_character_id
            or None
        )
        try:
            migrate_legacy_storage(config, persona_id=legacy_persona)
        except Exception as exc:
            log.error(_i18n_t("long_term_memory_2aad03b185", "迁移旧记忆库失败: {0}", (exc)))

        registry = PersonaMemoryRegistry(
            config,
            embedder,
            summary_client,
            fallback_character_id=fallback_character_id,
            fallback_system_prompt=fallback_system_prompt,
            debug=debug,
        )
        self._registry = registry

        # 启动时只解析全局/默认人格，实际存储在首次使用时懒加载；
        # 这样只运行配置档案人格的部署不会多出一个空库。
        persona = registry.resolve_persona()
        paths = registry.paths_for(persona)
        startup_stats = registry.counts(persona)

        # 会话缓冲配置：每 (persona, scope) 独立的待整理队列 + 轮次/空闲双重触发
        self._pending = {}
        self._pending_max = max(2, int(config.get("recent_message_count", 40)) * 2)
        self._consolidation_interval = int(config.get("consolidation_interval", 5) or 0)
        self._idle_seconds = max(0.0, float(config.get("consolidation_idle_seconds", 120) or 0))

        # hooks（运行时钩子使用独立 owner，便于配置重载时精确清理）
        hook_manager = kwargs.get('hook_manager', ctx.hook_manager)
        runtime_owner = object()
        self._runtime_owner = runtime_owner
        hook_manager.on('message:context_injections', self._context_injection,
                        owner=runtime_owner)
        hook_manager.on('message:after', self._on_message_after,
                        owner=runtime_owner)

        # 空闲超时兜底：短对话没聊满 N 轮也能落库，且只送新增消息
        self._start_sweeper()

        # 分层原话档案：启动时回灌历史聊天（纯文件写入，不消耗 token）
        self._archive_cfg = config.get("archive", {}) or {}
        if (self._archive_cfg.get("enabled", True)
                and self._archive_cfg.get("backfill_on_startup", True)):
            threading.Thread(
                target=self._startup_backfill,
                args=(registry,),
                name="ltm-archive-backfill",
                daemon=True,
            ).start()

        self._register_command(ctx, registry)
        self._register_tools(ctx, registry)

        log.info(
            "Long-term memory ready (persona: %s, db: %s, atoms: %d, embedding: %s)",
            persona.key, paths["db_path"], startup_stats["total"],
            "on" if embedder.configured else "off",
        )

    def _teardown(self, ctx: PluginContext):
        self._stop_sweeper()
        # 退出/重载前把各 (persona, scope) 的待整理缓冲同步落库，避免丢记忆
        try:
            self._consolidate_all_now()
        except Exception:
            pass
        try:
            ctx.remove_turn_interval("ltm_consolidate")
        except Exception:
            pass
        hook_manager = getattr(ctx, "hook_manager", None)
        if hook_manager is not None and self._runtime_owner is not None:
            hook_manager.remove_owner(self._runtime_owner)
        self._runtime_owner = None
        try:
            ctx.command_registry.unregister_owner(self)
        except Exception:
            pass
        try:
            ctx.tool_registry.unregister_owner(self)
        except Exception:
            pass

        registry = self._registry
        self._registry = None
        if registry is not None:
            try:
                registry.close()
            except Exception:
                pass
        embedder = self._embedder
        self._embedder = None
        if embedder is not None:
            try:
                embedder.close()
            except Exception:
                pass

    # ---------------------------------------------------------------- hooks

    def _current_persona(self) -> Optional[PersonaContext]:
        registry = self._registry
        if registry is None:
            return None
        try:
            return registry.resolve_persona()
        except Exception as exc:
            if self._config.get("debug"):
                log.error(_i18n_t("long_term_memory_7a28daf417", "解析当前人格失败: {0}", (exc)))
            return None

    def _memory_for_current(self):
        registry = self._registry
        persona = self._current_persona()
        if registry is None or persona is None:
            return None, None
        try:
            return registry.get(persona), persona
        except Exception as exc:
            log.error(_i18n_t("long_term_memory_e58f997160", "打开人格记忆库失败 (persona={0}): {1}", (persona.key), (exc)))
            return None, persona

    def _configured_persona_keys(self) -> List[str]:
        """Persona ids declared by config profiles / WebUI personas.

        Admin views use these keys so a persona appears in the selector even
        before it has written any memory yet.
        """
        keys: List[str] = []
        manager = self._profile_manager
        if manager is not None:
            try:
                for item in manager.list_profiles():
                    persona = item.get("persona") if isinstance(item, dict) else None
                    if isinstance(persona, dict):
                        cid = str(persona.get("character_id") or "").strip()
                        if cid:
                            keys.append(cid)
            except Exception:
                pass
        try:
            from .config import data_root
            path = data_root().parent / "Web" / "personas.json"
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                for item in data.get("personas") or []:
                    if isinstance(item, dict):
                        cid = str(item.get("character_id") or "").strip()
                        if cid:
                            keys.append(cid)
        except Exception:
            pass
        return keys

    def _context_injection(self, message: str, platform: Optional[str] = None,
                           **_kwargs) -> Optional[ContextInjection]:
        memory, _persona = self._memory_for_current()
        if memory is None:
            return None
        parts: List[str] = []
        try:
            # 平台由框架传入（web / qq / cli）；工作区取自当前绑定的会话。
            # 两者一起决定本次召回能看到哪些 scope（见 scopes.py）。
            allowed = memory.allowed_scopes(message, platform=platform)
            content = memory.recall_and_format(message, allowed_scopes=allowed)
        except Exception as exc:
            if self._config.get("debug"):
                log.error(_i18n_t("long_term_memory_5585af9142", "召回失败: {0}", (exc)))
            content = ""
        if content:
            parts.append(content)
        # 用户问「刚才 / 上次 / 还记得」时，顺带贴一小段原话。
        try:
            recent = memory.archive_context(message)
        except Exception as exc:
            if self._config.get("debug"):
                log.error(_i18n_t("long_term_memory_565ea9b7da", "原话档案召回失败: {0}", (exc)))
            recent = ""
        if recent:
            parts.append(recent)
        if not parts:
            return None
        return ContextInjection(tag="memory", content="\n\n".join(parts),
                                position="before")

    def _on_message_after(self, message: str = "", answer: str = "", **_kwargs):
        registry = self._registry
        persona = self._current_persona()
        if registry is None or persona is None or not message:
            return
        from .long_term import LongTermMemory

        # 原话档案：先把这一轮写进分层档案（纯文件追加，不调用模型）。
        # scope 带上平台/工作区维度，和检索时用的是同一套规则。
        try:
            memory = registry.get(persona)
            scope, person = memory.resolve_scope(message)
            memory.record_turn(
                message, answer, scope=scope, person=person,
                assistant_name=persona.key,
            )
        except Exception as exc:
            if self._config.get("debug"):
                log.error(_i18n_t("long_term_memory_eeb2086c3e", "写入原话档案失败: {0}", (exc)))
            scope, person = LongTermMemory.extract_scope(message)

        entry: List[dict] = [{"role": "user", "content": message}]
        if answer:
            entry.append({"role": "assistant", "content": answer})

        buffer_key = (persona.key, scope)
        should_flush = False
        with self._pending_lock:
            buf = self._pending.get(buffer_key)
            if buf is None:
                buf = {
                    "messages": [],
                    "person": person,
                    "system_prompt": persona.system_prompt,
                    "last_active": 0.0,
                    "turns": 0,
                }
                self._pending[buffer_key] = buf
            buf["messages"].extend(entry)
            if self._pending_max and len(buf["messages"]) > self._pending_max:
                buf["messages"] = buf["messages"][-self._pending_max:]
            buf["person"] = person or buf.get("person", "")
            # Keep the newest prompt for this persona (profiles can edit it).
            if persona.system_prompt:
                buf["system_prompt"] = persona.system_prompt
            buf["last_active"] = time.time()
            buf["turns"] += 1
            if (self._consolidation_interval > 0
                    and buf["turns"] % self._consolidation_interval == 0):
                should_flush = True
        if should_flush:
            self._flush_scope(persona.key, scope)

    # ------------------------------------------------------- consolidation

    def _flush_scope(self, persona_key: str, scope: str) -> None:
        """把某个 (人格, scope) 的待整理缓冲丢进后台队列并清空。"""
        registry = self._registry
        if registry is None:
            return
        with self._pending_lock:
            buf = self._pending.pop((persona_key, scope), None)
        if not buf or not buf.get("messages"):
            return
        try:
            memory = registry.get(persona_key, buf.get("system_prompt", ""))
        except Exception as exc:
            log.error(_i18n_t("long_term_memory_e58f997160", "打开人格记忆库失败 (persona={0}): {1}", (persona_key), (exc)))
            return
        memory.schedule_consolidation(
            buf["messages"], scope=scope, person=buf.get("person", ""))

    def _flush_idle(self) -> None:
        """把空闲超过阈值的缓冲落库（短对话兜底）。"""
        if self._idle_seconds <= 0:
            return
        now = time.time()
        with self._pending_lock:
            stale = [
                key for key, buf in self._pending.items()
                if buf.get("messages")
                and (now - buf.get("last_active", now)) >= self._idle_seconds
            ]
        for persona_key, scope in stale:
            self._flush_scope(persona_key, scope)

    def _consolidate_all_now(self) -> int:
        """同步整理所有待处理缓冲（命令 / 退出时用）。"""
        registry = self._registry
        if registry is None:
            return 0
        with self._pending_lock:
            buffers = list(self._pending.items())
            self._pending.clear()
        stored = 0
        for (persona_key, scope), buf in buffers:
            if not buf.get("messages"):
                continue
            try:
                memory = registry.get(persona_key, buf.get("system_prompt", ""))
                stored += memory.consolidate(
                    buf["messages"], scope=scope, person=buf.get("person", ""))
            except Exception as exc:
                if self._config.get("debug"):
                    log.error(_i18n_t("long_term_memory_c16db69df7", "整理人格 {0} / {1} 失败: {2}", (persona_key), (scope), (exc)))
        return stored

    # ------------------------------------------------------------- sweeper

    def _startup_backfill(self, registry) -> None:
        """启动时把 QQ 适配器的历史聊天回灌进分层档案。"""
        try:
            from .backfill import backfill_qq_chats

            persona = registry.resolve_persona()
            memory = registry.get(persona)
            archive = memory.archive
            if archive is None:
                return
            summary = backfill_qq_chats(
                archive,
                agent_name=persona.key,
                include_noise=bool(self._archive_cfg.get("include_noise", False)),
            )
            log.info(
                _i18n_t("long_term_memory_4de36cfa60", "原话档案回灌: %s 个会话文件, 新写入 %s 条, 跳过 %s 条"),
                summary.get("files", 0), summary.get("written", 0),
                summary.get("skipped", 0),
            )
            removed = archive.cleanup()
            if removed:
                log.info(_i18n_t("long_term_memory_ff65ac5284", "原话档案清理: 删除 %s 个过期文件"), removed)
        except Exception as exc:
            log.error(_i18n_t("long_term_memory_0c7a0ec7da", "原话档案回灌失败: {0}", (exc)))

    def _start_sweeper(self) -> None:
        self._sweeper_stop.clear()
        if self._idle_seconds <= 0:
            return
        if self._sweeper is not None and self._sweeper.is_alive():
            return
        self._sweeper = threading.Thread(
            target=self._sweeper_loop, name="ltm-idle-sweep", daemon=True)
        self._sweeper.start()

    def _stop_sweeper(self) -> None:
        self._sweeper_stop.set()
        if self._sweeper is not None:
            try:
                self._sweeper.join(timeout=2.0)
            except Exception:
                pass
            self._sweeper = None

    def _sweeper_loop(self) -> None:
        interval = max(5.0, min(30.0, self._idle_seconds))
        while not self._sweeper_stop.wait(interval):
            try:
                self._flush_idle()
            except Exception:
                pass

    # --------------------------------------------------------------- command

    def _register_command(self, ctx: PluginContext, registry) -> None:
        from src.commands import Command

        self._ctx = ctx

        def usage() -> str:
            from src.command_help import usage_for_owner

            return usage_for_owner(
                ctx, "memory",
                _i18n_t("long_term_memory_ac4e0eb2d3", "用法: /memory [stats|list [N]|search <query>|consolidate|"
                "archive|clear|personas]"))

        def memory_command(args):
            sub = (args[0] if args else "").lower()
            if not sub or sub in ("help", "帮助", "?", "-h", "--help"):
                return usage()
            if sub in ("personas", "persona", "ls-personas"):
                stats = registry.aggregate_stats(self._configured_persona_keys())
                rows = []
                for key, counts in stats.get("personas", {}).items():
                    rows.append(_i18n_t("long_term_memory_81dc5ad0aa", "- {0}: {1} 条", (key), (counts['total'])))
                return _i18n_t("long_term_memory_21ab828fcc", "人格记忆库:\n") + ("\n".join(rows) if rows else _i18n_t("long_term_memory_c6db273746", "（空）"))

            persona = registry.resolve_persona()
            try:
                memory = registry.get(persona)
            except Exception as exc:
                return _i18n_t("long_term_memory_ba18f44bd6", "打开人格记忆库失败: {0}", (exc))

            if sub in ("stats", "status"):
                return f"[{persona.key}] {memory.stats()}"
            if sub in ("list", "ls"):
                limit = 20
                if len(args) > 1 and args[1].isdigit():
                    limit = int(args[1])
                return memory.list_memories(limit)
            if sub in ("search", "find", "query"):
                query = " ".join(args[1:]).strip()
                if not query:
                    return usage()
                return memory.similar_to(query)
            if sub in ("consolidate", "extract"):
                stored = self._consolidate_all_now()
                return _i18n_t("long_term_memory_1ec69dfc9a", "记忆整理完成，新增 {0} 条记忆。", (stored))
            if sub in ("archive", "原文", "原话"):
                return self._archive_command(memory, args[1:])
            if sub in ("clear", "reset"):
                removed = memory.clear()
                return _i18n_t("long_term_memory_da2e05c1fb", "已删除「{0}」的 {1} 条记忆。", (persona.key), (removed))
            return usage()

        ctx.command_registry.register(Command(
            name="memory",
            description=_i18n_t("long_term_memory_d44c4b6f14", "管理当前人格的长期记忆"),
            handler=memory_command,
            aliases=["mem"],
            subcommands=[
                ("", _i18n_t("long_term_memory_d4e82213f3", "查看统计（默认）")),
                ("list [N]", _i18n_t("long_term_memory_195a067e6d", "列出最近的记忆")),
                (_i18n_t("long_term_memory_d029a84a66", "search <关键词>"), _i18n_t("long_term_memory_9bc94e723b", "语义搜索记忆")),
                ("consolidate", _i18n_t("long_term_memory_cfb13fee26", "立即整理并提炼新记忆")),
                (_i18n_t("long_term_memory_29830a23b7", "archive [子命令]"), _i18n_t("long_term_memory_f924c39d99", "原话档案")),
                ("clear", _i18n_t("long_term_memory_36b6e8385e", "清空当前人格的记忆")),
                ("personas", _i18n_t("long_term_memory_581634e61b", "查看各人格的记忆条数")),
            ],
            examples=[_i18n_t("long_term_memory_8c8db24a82", "/memory search 咖啡"), "/memory archive recent 6"],
            note=_i18n_t("long_term_memory_45d1bc9bcc", "archive 子命令：stats / recent [小时数] / search <关键词> [天数] / "
                 "backfill / clean [天数]"),
        ), owner=self)

    # ----------------------------------------------------------------- tools

    def _archive_command(self, memory, args: List[str]) -> str:
        archive = getattr(memory, "archive", None)
        if archive is None:
            return _i18n_t("long_term_memory_a2eb1be86b", "原话档案未启用（config: archive.enabled）。")
        sub = (args[0] if args else "stats").lower()

        if sub in ("stats", "status", ""):
            stats = archive.stats()
            lines = [
                _i18n_t("long_term_memory_a2325a47d3", "原话档案: {0} 天 / {1} 个小时文件 / {2} 条原话", (stats['days']), (stats['hours']), (stats['messages'])),
            ]
            if stats["first_date"]:
                lines.append(
                    _i18n_t("long_term_memory_a11620c3ba", "范围: {0} ~ {1}", (stats['first_date']), (stats['last_date'])))
            for scope, info in (stats.get("scopes") or {}).items():
                lines.append(
                    _i18n_t("long_term_memory_3e132cf3a4", "- {0}: {1} 天 · {2} 条", (scope), (info['days']), (info['messages'])))
            lines.append(_i18n_t("long_term_memory_a4048f9419", "目录: {0}", (stats['root'])))
            return "\n".join(lines)

        if sub in ("recent", "最近"):
            hours = 2
            if len(args) > 1 and str(args[1]).isdigit():
                hours = int(args[1])
            text = archive.recent(
                memory.current_scope(), max_hours=hours, max_chars=1500)
            return text or _i18n_t("long_term_memory_df4d960b8d", "最近没有可翻的原话。")

        if sub in ("search", "find", "查"):
            keyword = " ".join(args[1:]).strip()
            if not keyword:
                return self._memory_usage()
            days = 0
            parts = keyword.split()
            if len(parts) > 1 and parts[-1].isdigit():
                days = int(parts[-1])
                keyword = " ".join(parts[:-1])
            text = memory.search_archive(
                keyword, days=days, limit=5, scope="all")
            return text or _i18n_t("long_term_memory_ab378d6528", "档案里没有找到「{0}」。", (keyword))

        if sub in ("backfill", "回灌"):
            from .backfill import backfill_qq_chats, format_backfill_summary
            summary = backfill_qq_chats(
                archive, include_noise=bool(
                    self._archive_cfg.get("include_noise", False)))
            return format_backfill_summary(summary)

        if sub in ("clean", "cleanup", "清理"):
            days = 0
            if len(args) > 1 and str(args[1]).isdigit():
                days = int(args[1])
            removed = archive.cleanup(keep_days=days)
            if not days:
                return _i18n_t("long_term_memory_e956916b8a", "保留天数 <= 0，不做清理（档案默认永久保留）。")
            return _i18n_t("long_term_memory_386941ec51", "已清理 {0} 个超过 {1} 天的档案文件。", (removed), (days))

        return self._memory_usage()

    def _memory_usage(self) -> str:
        from src.command_help import usage_for_owner

        return usage_for_owner(
            self._ctx, "memory",
            _i18n_t("long_term_memory_f2c1dfd5ab", "用法: /memory archive [stats|recent [小时数]|"
            "search <关键词> [天数]|backfill|clean [天数]]"))

    def _register_tools(self, ctx: PluginContext, registry) -> None:
        def _dumps(obj: Any) -> str:
            return json.dumps(obj, ensure_ascii=False)

        def _target():
            persona = registry.resolve_persona()
            return registry.get(persona), persona

        def store_memory(content: str, type: str = "unknown", importance: int = 5) -> str:
            try:
                memory, persona = _target()
                atom_id = memory.add_memory(
                    content=content, atom_type=type,
                    importance=float(importance), source="tool",
                    # 写进当前会话的 scope（含平台/工作区），而不是全局桶：
                    # 这样「记住这个」不会漏到别的工作区/前端去。
                    scope=memory.current_scope(),
                )
                return _dumps({
                    "success": True, "atom_id": atom_id,
                    "persona": persona.key,
                    "message": _i18n_t("long_term_memory_dbeaa08938", "已存储{0}类型记忆（重要性{1}）", (type), (importance)),
                })
            except Exception as exc:
                return _dumps({"success": False, "error": str(exc)})

        def search_memories(query: str, top_k: int = 5) -> str:
            try:
                memory, persona = _target()
                results = memory.retrieve(
                    query, top_k=top_k,
                    allowed_scopes=memory.current_allowed_scopes(),
                )
                return _dumps({
                    "success": True,
                    "persona": persona.key,
                    "count": len(results),
                    "memories": [
                        {
                            "content": r.content, "atom_type": r.atom_type.value,
                            "importance": r.importance, "topics": r.topics,
                            "key_facts": r.key_facts, "sentiment": r.sentiment,
                        }
                        for r in results
                    ],
                })
            except Exception as exc:
                return _dumps({"success": False, "error": str(exc)})

        def clear_memories(confirm: bool = False) -> str:
            if not confirm:
                return _dumps({"success": False, "error": _i18n_t("long_term_memory_81c1203107", "未确认清除操作")})
            try:
                memory, persona = _target()
                count = memory.clear()
                return _dumps({
                    "success": True,
                    "persona": persona.key,
                    "message": _i18n_t("long_term_memory_753dfc3f4f", "已清除「{0}」的 {1} 条长期记忆", (persona.key), (count)),
                })
            except Exception as exc:
                return _dumps({"success": False, "error": str(exc)})

        def recall_all_memories(include_weak: bool = False, limit: int = 100,
                                offset: int = 0) -> str:
            try:
                memory, persona = _target()
                statuses = {"active"}
                if include_weak:
                    statuses.add("weak")
                atoms = [a for a in memory.store.get_all() if a.status.value in statuses]
                total = len(atoms)
                page = atoms[offset: offset + limit] if limit and limit > 0 else atoms[offset:]
                memories = [
                    {
                        "content": a.content,
                        "atom_type": a.atom_type.value,
                        "importance": a.importance,
                        "effective_importance": round(a.effective_importance, 2),
                        "status": a.status.value,
                        "source": a.source,
                        "tags": memory.store.get_tags(a.atom_id),
                        "topics": a.topics,
                        "key_facts": a.key_facts,
                        "sentiment": a.sentiment,
                        "created_at": a.created_at,
                    }
                    for a in page
                ]
                return _dumps({
                    "success": True,
                    "persona": persona.key,
                    "total": total,
                    "returned": len(memories), "offset": offset,
                    "memories": memories,
                })
            except Exception as exc:
                return _dumps({"success": False, "error": str(exc)})

        def get_memory_stats() -> str:
            try:
                memory, persona = _target()
                stats = memory.get_statistics()
                atoms = memory.store.get_all()
                type_counts: Dict[str, int] = {}
                importance_total = 0.0
                for a in atoms:
                    type_counts[a.atom_type.value] = type_counts.get(a.atom_type.value, 0) + 1
                    importance_total += a.importance
                stats["type_distribution"] = type_counts
                stats["average_importance"] = (
                    round(importance_total / len(atoms), 1) if atoms else 0
                )
                stats["persona"] = persona.key
                stats["success"] = True
                return _dumps(stats)
            except Exception as exc:
                return _dumps({"success": False, "error": str(exc)})

        def add_persistent_memory(content: str, type: str = "unknown",
                                  importance: int = 7, tags: Optional[list] = None,
                                  note: str = "") -> str:
            try:
                persona = registry.resolve_persona()
                user_json = registry.user_json(persona)
                result = user_json.add(
                    content=content, atom_type=type,
                    importance=float(importance), tags=tags or [], note=note,
                )
                registry.sync_user_json(persona)
                result["persona"] = persona.key
                return _dumps(result)
            except Exception as exc:
                return _dumps({"success": False, "error": str(exc)})

        def list_persistent_memories() -> str:
            try:
                persona = registry.resolve_persona()
                items = registry.user_json(persona).list_all()
                return _dumps({
                    "success": True, "persona": persona.key,
                    "count": len(items), "memories": items,
                })
            except Exception as exc:
                return _dumps({"success": False, "error": str(exc)})

        def remove_persistent_memory(content: str) -> str:
            try:
                persona = registry.resolve_persona()
                memory = registry.get(persona)
                user_json = registry.user_json(persona)
                result = user_json.remove_by_content(content)
                if result.get("removed"):
                    from .json_store import _deterministic_id
                    memory.delete_memory(_deterministic_id(content))
                result["persona"] = persona.key
                return _dumps(result)
            except Exception as exc:
                return _dumps({"success": False, "error": str(exc)})

        def recall_archive(date: str = "", time: str = "",
                           scope: str = "", max_chars: int = 6000) -> str:
            try:
                memory, persona = _target()
                text = memory.recall_archive(
                    date=date, time=time, scope=scope, max_chars=max_chars)
                return _dumps({
                    "success": True, "persona": persona.key, "text": text,
                    "scope": scope or memory.current_scope(),
                })
            except Exception as exc:
                return _dumps({"success": False, "error": str(exc)})

        def search_archive(keyword: str, days: int = 0, limit: int = 10,
                           scope: str = "") -> str:
            try:
                memory, persona = _target()
                text = memory.search_archive(
                    keyword, days=days, limit=limit, scope=scope)
                return _dumps({
                    "success": True, "persona": persona.key, "text": text,
                })
            except Exception as exc:
                return _dumps({"success": False, "error": str(exc)})

        tool_defs = [
            ToolDef(
                name="store_memory",
                description=(
                    _i18n_t("long_term_memory_081ba29b66", "主动存储一条长期记忆到当前人格的记忆库。当发现用户的重要信息（事实、"
                    "事件、偏好、情绪变化）、约定、计划等值得记住的内容时使用。"
                    "content 必须用当前角色的第一人称「我」书写（「我」只能指角色本人），"
                    "提到用户时用对方的昵称或称呼，不要以「用户」「助手」「AI」作主语。")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "content": {"type": "string", "description": _i18n_t("long_term_memory_f926b6504e", "要记住的内容，用当前角色的第一人称「我」书写；提到用户时用其昵称，不要以「用户」作主语")},
                        "type": {
                            "type": "string",
                            "enum": ["factual", "episodic", "preference", "emotion", "relational", "planned"],
                            "description": _i18n_t("long_term_memory_93c3d8c034", "记忆类型"),
                        },
                        "importance": {"type": "integer", "description": _i18n_t("long_term_memory_2611fffba5", "重要性 1-10"), "minimum": 1, "maximum": 10},
                    },
                    "required": ["content", "type", "importance"],
                },
                handler=store_memory,
            ),
            ToolDef(
                name="search_memories",
                description=_i18n_t("long_term_memory_67fab01748", "在当前人格的长期记忆中搜索与查询相关的历史信息。"),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": _i18n_t("long_term_memory_e3cc9f988f", "搜索关键词或问题")},
                        "top_k": {"type": "integer", "description": _i18n_t("long_term_memory_5e4b5bfb90", "返回数量，默认5，最大20"), "minimum": 1, "maximum": 20},
                    },
                    "required": ["query"],
                },
                handler=search_memories,
            ),
            ToolDef(
                name="recall_all_memories",
                description=(
                    _i18n_t("long_term_memory_a7109a5f89", "直接召回当前人格记忆库中的全部记忆，不做相关性筛选。适用于完整回顾、"
                    "核对或确认记忆库内容。可用 limit/offset 分页。")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "include_weak": {"type": "boolean", "description": _i18n_t("long_term_memory_97b45541ea", "是否包含 weak 状态记忆，默认 false")},
                        "limit": {"type": "integer", "description": _i18n_t("long_term_memory_5ec76091e3", "最大条数，默认100，0 表示不限"), "minimum": 0, "maximum": 1000},
                        "offset": {"type": "integer", "description": _i18n_t("long_term_memory_d4414f0c01", "分页偏移，默认0"), "minimum": 0},
                    },
                    "required": [],
                },
                handler=recall_all_memories,
            ),
            ToolDef(
                name="get_memory_stats",
                description=_i18n_t("long_term_memory_d850f306a0", "查看当前人格长期记忆的统计信息（数量与类型分布）。"),
                parameters={"type": "object", "properties": {}, "required": []},
                handler=get_memory_stats,
            ),
            ToolDef(
                name="clear_memories",
                description=_i18n_t("long_term_memory_7dfd00a5c5", "清除当前人格的所有长期记忆数据。谨慎使用！"),
                parameters={
                    "type": "object",
                    "properties": {
                        "confirm": {"type": "boolean", "description": _i18n_t("long_term_memory_633635ca83", "确认清除，必须为 true 才会执行")},
                    },
                    "required": ["confirm"],
                },
                handler=clear_memories,
            ),
            ToolDef(
                name="add_persistent_memory",
                description=(
                    _i18n_t("long_term_memory_5056a8de48", "向当前人格的持久化记忆文件 (user_memory.json) 追加一条记忆。"
                    "写入此文件的记忆不会被衰减/清理，重启依然保留。"
                    "适用于用户档案、长期约定、永久偏好等不应遗忘的内容。"
                    "content 必须用当前角色的第一人称「我」书写（「我」只能指角色本人），"
                    "提到用户时用对方的昵称或称呼，不要以「用户」「助手」「AI」作主语。")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "content": {"type": "string", "description": _i18n_t("long_term_memory_2346c09faa", "要持久化记住的内容，用当前角色的第一人称「我」书写")},
                        "type": {
                            "type": "string",
                            "enum": ["factual", "episodic", "preference", "emotion", "relational", "planned"],
                            "description": _i18n_t("long_term_memory_93c3d8c034", "记忆类型"),
                        },
                        "importance": {"type": "integer", "description": _i18n_t("long_term_memory_2611fffba5", "重要性 1-10"), "minimum": 1, "maximum": 10},
                        "tags": {"type": "array", "items": {"type": "string"}, "description": _i18n_t("long_term_memory_87bec08219", "可选标签列表")},
                        "note": {"type": "string", "description": _i18n_t("long_term_memory_beac8920f7", "可选备注，仅供用户查看")},
                    },
                    "required": ["content", "type", "importance"],
                },
                handler=add_persistent_memory,
            ),
            ToolDef(
                name="list_persistent_memories",
                description=_i18n_t("long_term_memory_ef98051792", "列出当前人格持久化记忆文件 (user_memory.json) 中的所有条目。"),
                parameters={"type": "object", "properties": {}, "required": []},
                handler=list_persistent_memories,
            ),
            ToolDef(
                name="remove_persistent_memory",
                description=_i18n_t("long_term_memory_ba90b440dd", "从当前人格持久化记忆文件 (user_memory.json) 中按内容精确匹配删除一条。"),
                parameters={
                    "type": "object",
                    "properties": {
                        "content": {"type": "string", "description": _i18n_t("long_term_memory_9cb69845f8", "要删除的记忆的完整 content 字符串")},
                    },
                    "required": ["content"],
                },
                handler=remove_persistent_memory,
            ),
            ToolDef(
                name="recall_archive",
                description=(
                    _i18n_t("long_term_memory_c98bb5f997", "按日期和时间精确回想当时的原话（分层原话档案，纯文本读取，不消耗 token）。"
                    "当用户问「早上说过什么」「昨天下午那会儿」「19 点左右」这类具体时间的问题时使用。"
                    "不传 date 表示今天；不传 time 表示整天。scope 留空表示当前会话。")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "date": {"type": "string",
                                 "description": _i18n_t("long_term_memory_e1670c1057", "日期，如 2026-11-07 / 11-07 / 昨天 / 前天；留空=今天")},
                        "time": {"type": "string",
                                 "description": _i18n_t("long_term_memory_cc9c829e6b", "时间窗，如 19 / 19:00-19:30 / 19:18；留空=整天")},
                        "scope": {"type": "string",
                                  "description": _i18n_t("long_term_memory_0b8c08bd46", "会话，如 group:1127922516；留空=当前会话")},
                        "max_chars": {"type": "integer",
                                      "description": _i18n_t("long_term_memory_dea9628eba", "返回原文的最大字符数，默认 6000"),
                                      "minimum": 300, "maximum": 20000},
                    },
                    "required": [],
                },
                handler=recall_archive,
            ),
            ToolDef(
                name="search_archive",
                description=(
                    _i18n_t("long_term_memory_c596130cc4", "在分层原话档案里按关键词跨天检索原话（纯文本扫描，不消耗 token）。"
                    "适合查找「之前谁说过 XX」「有没有提过 YY」这种不确定时间、只记得内容的情况。")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "keyword": {"type": "string", "description": _i18n_t("long_term_memory_ddf8241c4b", "要查找的关键词或短语")},
                        "days": {"type": "integer",
                                 "description": _i18n_t("long_term_memory_f53964214f", "只在最近 N 天内查找，0 表示不限"),
                                 "minimum": 0, "maximum": 3650},
                        "limit": {"type": "integer",
                                  "description": _i18n_t("long_term_memory_f519c10abc", "最多返回几段，默认 10"),
                                  "minimum": 1, "maximum": 50},
                        "scope": {"type": "string",
                                  "description": _i18n_t("long_term_memory_aa039f33a2", "会话，如 group:1127922516；留空=当前会话；all=全部")},
                    },
                    "required": ["keyword"],
                },
                handler=search_archive,
            ),
        ]

        for tool in tool_defs:
            ctx.tool_registry.register(tool, owner=self)

    # ------------------------------------------------------------- webui api

    def _target_persona(self, persona_key: str = "") -> Optional[PersonaContext]:
        registry = self._registry
        if registry is None:
            return None
        current = registry.resolve_persona()
        requested = sanitize_persona_key(persona_key) if persona_key else ""
        if not requested or requested == current.key:
            return current
        return PersonaContext(key=requested, character_id=requested)

    def _web_persona_keys(self, persona_key: str = "") -> List[str]:
        registry = self._registry
        if registry is None:
            return []
        if persona_key:
            return [sanitize_persona_key(persona_key)]
        return registry.known_keys(self._configured_persona_keys())

    def web_personas(self) -> Dict[str, Any]:
        registry = self._registry
        if registry is None:
            return {"enabled": False, "personas": [], "active": ""}
        current = registry.resolve_persona()
        personas = []
        for key in registry.known_keys(self._configured_persona_keys()):
            counts = registry.counts(key)
            personas.append({
                "key": key,
                "total": counts["total"],
                "active": key == current.key,
                "current": key == current.key,
            })
        return {"enabled": True, "active": current.key, "personas": personas}

    def web_stats(self, persona: str = "") -> Dict[str, Any]:
        registry = self._registry
        if registry is None:
            return {"enabled": False}
        if persona:
            target = self._target_persona(persona)
            if target is None:
                return {"enabled": False}
            stats = registry.counts(target)
            stats["persona"] = target.key
        else:
            stats = registry.aggregate_stats(self._configured_persona_keys())
        stats["enabled"] = True
        return stats

    def web_list_atoms(self, query: str = "", include_weak: bool = True,
                       limit: int = 200, offset: int = 0,
                       persona: str = "") -> Dict[str, Any]:
        registry = self._registry
        if registry is None:
            return {"enabled": False, "total": 0, "memories": []}

        statuses = {"active", "weak", "forgotten"} if include_weak else {"active"}
        q = (query or "").strip().lower()
        collected: List[Tuple[str, Any, List[str]]] = []

        for key in self._web_persona_keys(persona):
            store, owns = registry.peek_store(key)
            if store is None:
                continue
            try:
                for atom in store.get_all():
                    if atom.status.value not in statuses:
                        continue
                    if q:
                        hay = " ".join(
                            [atom.content or ""]
                            + list(atom.topics or [])
                            + list(atom.key_facts or [])
                        ).lower()
                        if q not in hay:
                            continue
                    collected.append((key, atom, store.get_tags(atom.atom_id)))
            except Exception as exc:
                if self._config.get("debug"):
                    log.error(_i18n_t("long_term_memory_c63622733a", "读取人格记忆失败 (persona={0}): {1}", (key), (exc)))
            finally:
                if owns:
                    store.close()

        collected.sort(
            key=lambda item: getattr(item[1], "created_at", 0) or 0,
            reverse=True,
        )
        total = len(collected)
        page = collected[offset: offset + limit] if limit else collected[offset:]
        items = [
            {
                "atom_id": atom.atom_id,
                "content": atom.content,
                "type": atom.atom_type.value,
                "importance": atom.importance,
                "effective_importance": round(atom.effective_importance, 2),
                "status": atom.status.value,
                "source": atom.source,
                "scope": atom.scope,
                "person": atom.person,
                "persona": key,
                "tags": tags,
                "topics": atom.topics,
                "key_facts": atom.key_facts,
                "created_at": atom.created_at,
            }
            for key, atom, tags in page
        ]
        return {"enabled": True, "total": total, "returned": len(items), "memories": items}

    def web_add_atom(self, content: str, atom_type: str = "factual",
                     importance: float = 7, tags: Optional[list] = None,
                     scope: str = "global", person: str = "",
                     persona: str = "") -> Dict[str, Any]:
        registry = self._registry
        if registry is None:
            return {"success": False, "error": _i18n_t("long_term_memory_1e281ba5b3", "长期记忆未启用")}
        content = (content or "").strip()
        if not content:
            return {"success": False, "error": _i18n_t("long_term_memory_941053f36d", "内容不能为空")}
        target = self._target_persona(persona)
        if target is None:
            return {"success": False, "error": _i18n_t("long_term_memory_f9ef8db986", "人格不存在")}
        try:
            memory = registry.get(target)
            atom_id = memory.add_memory(
                content=content, atom_type=atom_type,
                importance=float(importance), tags=tags or [],
                scope=scope or "global", person=person or "",
                source="web",
            )
            return {"success": True, "atom_id": atom_id, "persona": target.key}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def web_delete_atom(self, atom_id: str, persona: str = "") -> Dict[str, Any]:
        registry = self._registry
        if registry is None:
            return {"success": False, "error": _i18n_t("long_term_memory_1e281ba5b3", "长期记忆未启用")}

        for key in self._web_persona_keys(persona):
            store, owns = registry.peek_store(key, load_vectors=True)
            if store is None:
                continue
            try:
                atom = store.get(atom_id)
                if atom is None:
                    continue
                content = atom.content
                removed = store.delete(atom_id)
                if atom_id.startswith("user_json_"):
                    registry.peek_user_json(key).remove_by_content(content)
                return {"success": bool(removed), "persona": key}
            finally:
                if owns:
                    store.close()
        return {"success": False, "error": _i18n_t("long_term_memory_a9f54d9cc1", "记忆不存在")}

    def web_list_persistent(self, persona: str = "") -> Dict[str, Any]:
        registry = self._registry
        if registry is None:
            return {"enabled": False, "count": 0, "memories": []}

        items: List[Dict[str, Any]] = []
        for key in self._web_persona_keys(persona):
            user_json = registry.peek_user_json(key)
            for item in user_json.list_all():
                entry = dict(item)
                entry["persona"] = key
                entry["_index"] = len(items)
                items.append(entry)
        return {"enabled": True, "count": len(items), "memories": items}

    def web_add_persistent(self, content: str, atom_type: str = "factual",
                           importance: float = 7, tags: Optional[list] = None,
                           note: str = "", persona: str = "") -> Dict[str, Any]:
        registry = self._registry
        if registry is None:
            return {"success": False, "error": _i18n_t("long_term_memory_c47442c019", "用户 JSON 记忆未启用")}
        content = (content or "").strip()
        if not content:
            return {"success": False, "error": _i18n_t("long_term_memory_941053f36d", "内容不能为空")}
        target = self._target_persona(persona)
        if target is None:
            return {"success": False, "error": _i18n_t("long_term_memory_f9ef8db986", "人格不存在")}
        try:
            user_json = registry.user_json(target)
            result = user_json.add(
                content=content, atom_type=atom_type,
                importance=float(importance), tags=tags or [], note=note,
            )
            registry.sync_user_json(target)
            result["persona"] = target.key
            return result
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def web_delete_persistent(self, content: str, persona: str = "") -> Dict[str, Any]:
        registry = self._registry
        if registry is None:
            return {"success": False, "error": _i18n_t("long_term_memory_c47442c019", "用户 JSON 记忆未启用")}

        for key in self._web_persona_keys(persona):
            user_json = registry.peek_user_json(key)
            result = user_json.remove_by_content(content)
            if not result.get("removed"):
                continue
            from .json_store import _deterministic_id
            memory = registry.get(key)
            memory.delete_memory(_deterministic_id(content))
            result["persona"] = key
            return result
        return {"success": True, "removed": 0, "persona": persona or ""}

    # ---------------------------------------------------------------- unload

    def on_unload(self, ctx: PluginContext):
        self._teardown(ctx)
