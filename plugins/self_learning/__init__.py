"""self_learning 插件：从聊天中学习用户画像 / 表达风格 / 群组黑话 / 对话示例。

升级版（参考 AstrBot astrbot_plugin_self_learning 的成熟设计）：

1. 采集 ``message:after``（按 scope 隔离，支持 QQ 群/私聊、WebUI、CLI），
   并做样本质量过滤（命令 / 日志 / 灌水不进学习）；
2. 每 N 轮或空闲 N 秒触发：LLM 提取 profile / expressions；
3. 群内黑话由 jieba 词频统计预筛（IDF / 爆发度 / 用户集中度），只让模型
   对高分候选词推断含义，避免凭空编造；
4. 从相邻 ``user -> assistant`` 轮次本地构造 few-shot 对话对，零 LLM 成本；
5. 可选审核：新条目为 pending，管理页通过后才是 approved；
6. 每轮按「置信度 × 活跃权重 × 查询相关度」加权检索并注入；
7. 时间衰减 + 隐式强化：长期不用的知识权重下降，被引用的保持活跃；
8. ``/learn`` 命令与 AI 工具，自带独立管理页面（默认 127.0.0.1:8093）。

未配置摘要模型时进入「统计模式」：照常记录对话对、统计黑话词频，仅跳过
LLM 提取与含义推断。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("self_learning")

import json
import threading
from typing import Any, Dict, List, Optional

from src.plugin import Plugin, PluginContext, ContextInjection
from src.tools import ToolDef
from src.commands import Command

from src.logger import get_logger

log = get_logger("self_learning")


class SelfLearningPlugin(Plugin):
    name = "self_learning"
    description = _i18n_t("self_learning_5efd665607", "自学习：用户画像 / 表达风格 / 群组黑话 / 对话示例（过滤 + 提取 + 审核 + 加权注入 + 衰减）")
    help_icon = "🎓"
    help_title = _i18n_t("self_learning_477898fe36", "自学习")

    def __init__(self):
        self._config: Dict[str, Any] = {}
        self._store = None
        self._learner = None
        self._jargon = None
        self._server_thread = None
        self._sweeper: Optional[threading.Thread] = None
        self._sweeper_stop = threading.Event()
        self._runtime_owner = None
        self._app_config = None

    # ------------------------------------------------------------------ setup

    def on_load(self, ctx: PluginContext):
        self._app_config = ctx.app_config
        self._hook_manager = ctx.hook_manager
        ctx.add_cli_argument(
            '--no-self-learning', action='store_true',
            help='Disable the self_learning plugin for this run',
        )
        ctx.add_cli_argument(
            '--self-learning-host', type=str, default=None,
            help='Self-learning admin page bind host (overrides config server.host)',
        )
        ctx.add_cli_argument(
            '--self-learning-port', type=int, default=None,
            help='Self-learning admin page port (overrides config server.port, default 8093)',
        )
        ctx.add_cli_argument(
            '--self-learning-token', type=str, default=None,
            help='Self-learning admin page access token (overrides config server.token)',
        )
        ctx.hook_manager.on('app:startup', self._on_startup, owner=self)
        ctx.hook_manager.on('app:shutdown', self._on_shutdown, owner=self)
        self._register_command(ctx)
        self._register_tools(ctx)
        log.info("Self-learning plugin loaded")

    def _on_startup(self, **kwargs):
        args = kwargs.get('args')
        if getattr(args, 'no_self_learning', False):
            log.warning("Self-learning disabled via --no-self-learning")
            return
        self._start(kwargs)

    def _on_shutdown(self, **kwargs):
        self._teardown()

    def on_config_reload(self, ctx: PluginContext):
        self._teardown()
        self._start({})

    def _start(self, kwargs: dict) -> None:
        from .config import load_config, resolve_paths
        from .store import LearningStore
        from .learner import Learner
        from .jargon import JargonMiner

        # Remember --self-learning-host/--self-learning-port/--self-learning-token
        # so a config hot-reload keeps honouring the command line.
        cli_args = kwargs.get("args")
        if cli_args is not None:
            self._cli_args = cli_args

        config = load_config()
        self._config = config
        if not config.get("enabled", True):
            log.warning("Self-learning disabled in config")
            return

        paths = resolve_paths(config)
        paths["base"].mkdir(parents=True, exist_ok=True)
        store = LearningStore(str(paths["db"]), debug=bool(config.get("debug")))

        summary_client = None
        app_config = kwargs.get("config") or self._app_config
        summary_cfg = getattr(app_config, "summary_model", None)
        if summary_cfg is not None:
            try:
                from src.models import SummaryModelClient
                summary_client = SummaryModelClient(summary_cfg)
            except Exception as exc:
                log.error(_i18n_t("self_learning_f91c8d786e", "summary 模型初始化失败: {0}", (exc)))

        jargon = JargonMiner(config, store)
        jargon.warm_up()
        learner = Learner(store, summary_client, config, jargon_miner=jargon)
        learner.start()
        self._store = store
        self._jargon = jargon
        self._learner = learner

        runtime_owner = object()
        self._runtime_owner = runtime_owner
        hook_manager = kwargs.get("hook_manager") or getattr(self, "_hook_manager", None)
        self._hook_manager = hook_manager
        if hook_manager is not None:
            hook_manager.on('message:context_injections', self._context_injection,
                            owner=runtime_owner)
            hook_manager.on('message:system_injections', self._system_injection,
                            owner=runtime_owner)
            hook_manager.on('message:after', self._on_message_after,
                            owner=runtime_owner)

        self._start_sweeper()
        self._start_server()
        stats = store.stats()
        model_state = "on" if summary_client is not None else _i18n_t("self_learning_73dca14d9b", "off (统计模式)")
        log.info(f"Self-learning ready (model: {model_state}, profiles: {stats['profiles']}, "
              f"expressions: {stats['expressions']}, jargon: {stats['jargon']}, "
              f"dialogues: {stats['dialogues']})")

    def _teardown(self):
        self._stop_sweeper()
        # 移除上一轮运行时注册的钩子，避免热重载后重复触发。
        owner = self._runtime_owner
        self._runtime_owner = None
        hook_manager = getattr(self, "_hook_manager", None)
        if owner is not None and hook_manager is not None:
            try:
                hook_manager.remove_owner(owner)
            except Exception:
                pass
        jargon = self._jargon
        self._jargon = None
        if jargon is not None:
            try:
                jargon.flush()
            except Exception:
                pass
        learner = self._learner
        self._learner = None
        if learner is not None:
            try:
                learner.flush_all_now()
            except Exception:
                pass
            try:
                learner.stop()
            except Exception:
                pass
        store = self._store
        self._store = None
        if store is not None:
            try:
                store.close()
            except Exception:
                pass

    def on_unload(self, ctx: PluginContext):
        self._teardown()

    # ---------------------------------------------------------------- hooks

    def _on_message_after(self, message: str = "", answer: str = "", **_kwargs):
        learner = self._learner
        if learner is None or not message:
            return
        from .scoping import clean_message, extract_scope, extract_source, is_command

        collect = self._config.get("collect", {}) or {}
        if collect.get("ignore_commands", True) and is_command(message):
            return
        text = clean_message(message)
        min_chars = int(collect.get("min_message_chars", 2) or 0)
        max_chars = int(collect.get("max_message_chars", 2000) or 0)
        if len(text) < min_chars:
            return
        if max_chars and len(text) > max_chars:
            text = text[:max_chars]
        scope, person = extract_scope(message)
        source = extract_source(message)
        kind = scope.split(":", 1)[0]
        allowed = collect.get("scopes") or ["group", "person", "global"]
        if kind not in allowed:
            return
        learner.record(scope, person, text, str(answer or ""), source)

    def _context_injection(self, message: str, platform: str = "cli",
                           **_kwargs) -> Optional[ContextInjection]:
        learner = self._learner
        if learner is None:
            return None
        from .scoping import clean_message, extract_scope

        text = clean_message(message)
        if not text:
            return None
        scope, _person = extract_scope(message)
        try:
            content = learner.retrieve(scope, text)
        except Exception as exc:
            if self._config.get("debug"):
                log.error(_i18n_t("self_learning_6689ac2a2c", "检索失败: {0}", (exc)))
            return None
        if not content:
            return None
        return ContextInjection(tag="learned_knowledge", content=content, position="before")

    def _system_injection(self) -> Optional[str]:
        cfg = self._config.get("system_injection", {}) or {}
        if not cfg.get("enabled", False) or self._store is None:
            return None
        return str(cfg.get("text") or "").strip() or None

    # -------------------------------------------------------------- sweeper

    def _start_sweeper(self) -> None:
        idle = float((self._config.get("consolidation", {}) or {}).get("idle_seconds", 0) or 0)
        if idle <= 0:
            return
        self._sweeper_stop.clear()
        self._sweeper = threading.Thread(target=self._sweeper_loop, name="self-learning-sweep",
                                         daemon=True)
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
        idle = float((self._config.get("consolidation", {}) or {}).get("idle_seconds", 0) or 30)
        interval = max(5.0, min(30.0, idle))
        while not self._sweeper_stop.wait(interval):
            try:
                if self._learner is not None:
                    self._learner.flush_idle()
                    self._learner.run_decay()
            except Exception:
                pass
            try:
                if self._jargon is not None:
                    self._jargon.flush()
            except Exception:
                pass

    # -------------------------------------------------------------- command

    def _register_command(self, ctx: PluginContext) -> None:
        def usage() -> str:
            from src.command_help import usage_for_owner

            return usage_for_owner(
                ctx, "learn",
                _i18n_t("self_learning_fcba8d5d34", "用法: /learn [stats|search [scope=xx] [关键词]|"
                "candidates <scope> [词]|flush|decay|clear|"
                "approve <kind> <id>|reject <kind> <id>|delete <kind> <id>]"))

        def learn_command(args):
            store = self._store
            learner = self._learner
            sub = (args[0] if args else "").lower()
            if not sub or sub in ("help", "帮助", "?", "-h", "--help"):
                return usage()
            if store is None:
                return _i18n_t("self_learning_97aeb1e8c8", "自学习未启用。")
            if sub in ("stats", "status"):
                s = store.stats()
                return (_i18n_t("self_learning_518e147cd0", "自学习：画像 {0} / 表达 {1} / 黑话 {2} / 对话 {3}，待审核 {4}，scope {5} 个，黑话词表 {6} 词。", (s['profiles']), (s['expressions']), (s['jargon']), (s['dialogues']), (s['pending']), (len(s['scopes'])), (s['terms'])))
            if sub in ("search", "list"):
                query = " ".join(args[1:]).strip()
                scope = ""
                if query.startswith("scope="):
                    parts = query.split(" ", 1)
                    scope = parts[0].split("=", 1)[1]
                    query = parts[1] if len(parts) > 1 else ""
                items = []
                for kind in ("profile", "expression", "jargon", "dialogue"):
                    for item in store.list_items(kind, scope=scope or None, query=query, limit=30):
                        items.append(f"[{kind}#{item['id']}] {self._format_item(kind, item)}")
                return "\n".join(items) if items else _i18n_t("self_learning_f26823c62d", "没有匹配的学习条目。")
            if sub in ("candidates", "cand"):
                if learner is None or self._jargon is None:
                    return _i18n_t("self_learning_3a601536f0", "黑话挖掘未启用。")
                scope = args[1] if len(args) > 1 else ""
                query = " ".join(args[2:]).strip() if len(args) > 2 else ""
                if not scope:
                    return usage()
                cands = learner.jargon_candidates(scope, top_k=30, query=query)
                if not cands:
                    return _i18n_t("self_learning_e59fe95b59", "{0} 暂无黑话候选（词频或得分不足）。", (scope))
                return "\n".join(
                    f"- {c['term']}（出现 {c['frequency']} 次, 得分 {c['score']}, "
                    f"{c['unique_users']} 人用）" for c in cands)
            if sub in ("flush", "consolidate", "now"):
                n = learner.flush_all_now() if learner else 0
                return _i18n_t("self_learning_261a44672e", "已触发 {0} 个 scope 的后台学习。", (n))
            if sub == "decay":
                if learner is None:
                    return _i18n_t("self_learning_97aeb1e8c8", "自学习未启用。")
                res = learner.run_decay(force=True)
                if not res:
                    return _i18n_t("self_learning_a80190fae1", "时间衰减已关闭。")
                parts = [_i18n_t("self_learning_53f3948d6b", "{0}: 更新 {1}", (k), (v['updated'])) for k, v in res.items()]
                return _i18n_t("self_learning_c25bf49930", "时间衰减完成（") + "，".join(parts) + "）。"
            if sub in ("clear", "reset"):
                removed = store.clear()
                return _i18n_t("self_learning_1e3010d97f", "已清除 {0} 条学习数据。", (removed))
            if sub in ("approve", "reject", "delete"):
                if len(args) < 3:
                    return usage()
                kind = args[1].lower()
                kind = {"profile": "profile", "expression": "expression",
                        "jargon": "jargon", "dialogue": "dialogue"}.get(kind, kind)
                try:
                    item_id = int(args[2])
                except ValueError:
                    return _i18n_t("self_learning_dcc76cdd41", "id 必须是数字。")
                if sub == "delete":
                    ok = store.delete(kind, item_id)
                else:
                    ok = store.set_status(kind, item_id, "approved" if sub == "approve" else "rejected")
                return _i18n_t("self_learning_050ddff02a", "已处理。") if ok else _i18n_t("self_learning_caa2e9e866", "未找到该条目。")
            return usage()

        ctx.command_registry.register(Command(
            name="learn",
            description=_i18n_t("self_learning_fc41ed7d84", "自学习管理"),
            handler=learn_command,
            aliases=["learning"],
            subcommands=[
                ("", _i18n_t("self_learning_d4e82213f3", "查看统计（默认）")),
                (_i18n_t("self_learning_5d4b2e358a", "search [scope=xx] [关键词]"), _i18n_t("self_learning_e4430d9103", "检索学习条目")),
                (_i18n_t("self_learning_56d0e2f623", "candidates <scope> [关键词]"), _i18n_t("self_learning_c8ab5ec888", "查看黑话候选")),
                ("flush", _i18n_t("self_learning_1406cc2726", "立即触发后台学习")),
                ("decay", _i18n_t("self_learning_fff0bbef84", "执行时间衰减")),
                ("clear", _i18n_t("self_learning_3ef2f98f54", "清空学习数据")),
                ("approve <kind> <id>", _i18n_t("self_learning_b8016f190e", "通过待审核条目")),
                ("reject <kind> <id>", _i18n_t("self_learning_8695cf7829", "拒绝待审核条目")),
                ("delete <kind> <id>", _i18n_t("self_learning_97470a5159", "删除条目")),
            ],
            examples=[_i18n_t("self_learning_c0c7b133a3", "/learn search scope=group:123 咖啡"), "/learn candidates group:123"],
            note=_i18n_t("self_learning_15cd10bb5e", "kind 取值：profile / expression / jargon / dialogue。\n"
                 "scope 形如 group:123 或 private:456，省略则查询当前会话。"),
        ), owner=self)

    @staticmethod
    def _format_item(kind: str, item: Dict[str, Any]) -> str:
        if kind == "profile":
            return f"{item.get('subject_name') or item.get('subject')} {item.get('field')}={item.get('value')}"
        if kind == "expression":
            return f"{item.get('text')}（{item.get('style') or ''}）"
        if kind == "dialogue":
            return _i18n_t("self_learning_970586c531", "用户：{0} ⇒ 助手：{1}", (item.get('user_text')), (item.get('reply_text')))
        return f"{item.get('term')}: {item.get('meaning')}"

    # ---------------------------------------------------------------- tools

    def _register_tools(self, ctx: PluginContext) -> None:
        def dumps(obj: Any) -> str:
            return json.dumps(obj, ensure_ascii=False)

        _KINDS = ("profile", "expression", "jargon", "dialogue")

        def learning_search(query: str = "", scope: str = "", kind: str = "",
                            limit: int = 20) -> str:
            store = self._store
            if store is None:
                return dumps({"success": False, "error": _i18n_t("self_learning_71bf963b64", "自学习未启用")})
            kinds = [kind] if kind in _KINDS else list(_KINDS)
            out: Dict[str, Any] = {}
            for k in kinds:
                out[k] = store.list_items(
                    k, scope=scope or None, query=query,
                    limit=max(1, min(int(limit or 20), 100)))
            return dumps({"success": True, **out})

        def learning_stats() -> str:
            store = self._store
            if store is None:
                return dumps({"success": False, "error": _i18n_t("self_learning_71bf963b64", "自学习未启用")})
            return dumps(store.stats())

        def jargon_candidates(scope: str = "", limit: int = 20) -> str:
            learner = self._learner
            if learner is None or self._jargon is None:
                return dumps({"success": False, "error": _i18n_t("self_learning_e32ae1f8f5", "黑话挖掘未启用")})
            cands = learner.jargon_candidates(
                scope, top_k=max(1, min(int(limit or 20), 100)))
            return dumps({"success": True, "scope": scope, "candidates": cands})

        def learn_now() -> str:
            learner = self._learner
            if learner is None:
                return dumps({"success": False, "error": _i18n_t("self_learning_71bf963b64", "自学习未启用")})
            n = learner.flush_all_now()
            return dumps({"success": True, "queued_scopes": n,
                          "message": _i18n_t("self_learning_48c5b1a2c8", "已提交后台学习，稍后可用 learning_search 查看")})

        def learning_forget(kind: str, item_id: int = 0, query: str = "") -> str:
            store = self._store
            if store is None:
                return dumps({"success": False, "error": _i18n_t("self_learning_71bf963b64", "自学习未启用")})
            if item_id:
                ok = store.delete(kind, int(item_id))
                return dumps({"success": bool(ok)})
            if query:
                items = store.list_items(kind, query=query, limit=100)
                removed = sum(1 for i in items if store.delete(kind, int(i["id"])))
                return dumps({"success": True, "removed": removed})
            return dumps({"success": False, "error": _i18n_t("self_learning_5ae1d39981", "需要 item_id 或 query")})

        tools = [
            ToolDef(
                name="learning_search",
                description=(_i18n_t("self_learning_4b03909d29", "检索你从长期聊天中学到的知识：用户画像、表达风格、群内黑话。"
                             "当你需要回忆某个用户是谁、偏好什么，或某个词在群里的含义时使用。")),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": _i18n_t("self_learning_6b9c16c8e8", "关键词，留空列出最近条目")},
                        "scope": {"type": "string", "description": _i18n_t("self_learning_00d760149b", "限定 scope，如 group:123 或 global")},
                        "kind": {"type": "string", "enum": ["profile", "expression", "jargon", "dialogue"]},
                        "limit": {"type": "integer", "description": _i18n_t("self_learning_19faee9270", "每类条数，默认20"), "minimum": 1, "maximum": 100},
                    },
                    "required": [],
                },
                handler=learning_search,
            ),
            ToolDef(
                name="learning_stats",
                description=_i18n_t("self_learning_f1bbbb4611", "查看自学习系统统计（画像/表达/黑话/对话数量、待审核数）。"),
                parameters={"type": "object", "properties": {}, "required": []},
                handler=learning_stats,
            ),
            ToolDef(
                name="jargon_candidates",
                description=(_i18n_t("self_learning_0d46c90076", "查看某个会话由统计挖掘出的黑话候选词（尚未确认含义）。"
                             "当你想知道群里最近流行什么词、但库里还没有解释时使用。")),
                parameters={
                    "type": "object",
                    "properties": {
                        "scope": {"type": "string", "description": _i18n_t("self_learning_0436831307", "如 group:123")},
                        "limit": {"type": "integer", "description": _i18n_t("self_learning_dfd9c1f53c", "候选数，默认20"), "minimum": 1, "maximum": 100},
                    },
                    "required": ["scope"],
                },
                handler=jargon_candidates,
            ),
            ToolDef(
                name="learn_now",
                description=_i18n_t("self_learning_5f17d6c525", "立即触发一次后台学习：把当前缓冲的对话提取为长期知识。"),
                parameters={"type": "object", "properties": {}, "required": []},
                handler=learn_now,
            ),
            ToolDef(
                name="learning_forget",
                description=_i18n_t("self_learning_648648965c", "从自学习库中删除知识。给 item_id 删除单条；给 query 批量删除匹配项。谨慎使用。"),
                parameters={
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": ["profile", "expression", "jargon", "dialogue"]},
                        "item_id": {"type": "integer", "description": _i18n_t("self_learning_ddcdd5df70", "要删除的条目 id")},
                        "query": {"type": "string", "description": _i18n_t("self_learning_4d90a75654", "按关键词批量删除")},
                    },
                    "required": ["kind"],
                },
                handler=learning_forget,
            ),
        ]
        for tool in tools:
            ctx.tool_registry.register(tool, owner=self)

    # --------------------------------------------------------------- server

    def _start_server(self) -> None:
        server_cfg = self._config.get("server", {}) or {}
        if not server_cfg.get("enabled", True):
            return
        if self._server_thread is not None and self._server_thread.is_alive():
            return
        try:
            from .server import start_server
        except Exception as exc:
            log.error(_i18n_t("self_learning_f61f16c42d", "管理服务不可用: {0}", (exc)))
            return
        cli = getattr(self, "_cli_args", None)
        host = str(getattr(cli, "self_learning_host", None)
                   or server_cfg.get("host", "127.0.0.1"))
        port = int(getattr(cli, "self_learning_port", None)
                   or server_cfg.get("port", 8093) or 8093)
        token = str(getattr(cli, "self_learning_token", None)
                    or server_cfg.get("token") or "")
        self._server_thread = start_server(lambda: (self._store, self._config, self._learner),
                                           host, port, token)
