"""知识库插件（Markdown 文件库 + 关键词/语义检索）。

参考 miyu-agent 的知识库设计，用纯插件方式实现：

- Markdown/TXT 文件库，元数据与分块存 SQLite；
- 关键词检索（文件名 + 内容加权），可选向量语义检索（OpenAI 兼容 /
  sentence-transformers），关键词较弱时才混合语义；
- 每轮对话自动检索相关知识并以 ``ContextInjection`` 注入；
- 提供 AI 工具（kb_search / kb_read / kb_add / kb_edit ...）与 ``/kb`` 命令；
- 自带独立管理页面（默认 http://127.0.0.1:8092），不改动核心 WebUI。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("knowledge_base")

import json
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.plugin import Plugin, PluginContext, ContextInjection
from src.tools import ToolDef
from src.commands import Command

from src.logger import get_logger

log = get_logger("knowledge_base")


class KnowledgeBasePlugin(Plugin):
    name = "knowledge_base"
    description = _i18n_t("knowledge_base_4e1d426005", "知识库：Markdown 文件库 + 关键词/语义检索 + 自动注入 + 管理页")
    help_icon = "📚"
    help_title = _i18n_t("knowledge_base_1dda51f9e3", "知识库")

    def __init__(self):
        self._config: Dict[str, Any] = {}
        self._store = None
        self._embedder = None
        self._server_thread = None
        self._runtime_owner = None

    # ------------------------------------------------------------------ setup

    def on_load(self, ctx: PluginContext):
        ctx.add_cli_argument(
            '--no-kb', action='store_true',
            help='Disable the knowledge_base plugin for this run',
        )
        ctx.add_cli_argument(
            '--kb-host', type=str, default=None,
            help='Knowledge-base admin page bind host (overrides config server.host)',
        )
        ctx.add_cli_argument(
            '--kb-port', type=int, default=None,
            help='Knowledge-base admin page port (overrides config server.port, default 8092)',
        )
        ctx.add_cli_argument(
            '--kb-token', type=str, default=None,
            help='Knowledge-base admin page access token (overrides config server.token)',
        )
        ctx.hook_manager.on('app:startup', self._on_startup, owner=self)
        ctx.hook_manager.on('app:shutdown', self._on_shutdown, owner=self)
        self._register_command(ctx)
        self._register_tools(ctx)
        log.info("Knowledge base plugin loaded")

    def _on_startup(self, **kwargs):
        args = kwargs.get('args')
        if getattr(args, 'no_kb', False):
            log.warning("Knowledge base disabled via --no-kb")
            return
        self._start(kwargs)

    def _on_shutdown(self, **kwargs):
        self._teardown()

    def on_config_reload(self, ctx: PluginContext):
        self._teardown()
        self._start({})

    def _start(self, kwargs: dict) -> None:
        from .config import load_config, resolve_paths

        # Remember --kb-host/--kb-port/--kb-token so a config hot-reload keeps
        # honouring the command line instead of silently reverting to the file.
        cli_args = kwargs.get("args")
        if cli_args is not None:
            self._cli_args = cli_args
        from .embedder import create_embedder

        config = load_config()
        self._config = config
        if not config.get("enabled", True):
            log.warning("Knowledge base disabled in config")
            return

        paths = resolve_paths(config)
        embedder = None
        emb_cfg = config.get("embedding", {}) or {}
        if emb_cfg.get("enabled"):
            app_config = kwargs.get("config")
            summary_cfg = getattr(app_config, "summary_model", None)
            embedder = create_embedder(
                emb_cfg,
                fallback_base_url=getattr(summary_cfg, "base_url", "") or "",
                fallback_api_key=getattr(summary_cfg, "api_key", "") or "",
            )
            if not getattr(embedder, "configured", False):
                log.info(_i18n_t("knowledge_base_a639cb57ef", "embedding 未配置，退回关键词检索"))

        from .store import KnowledgeStore
        store = KnowledgeStore(
            files_dir=paths["files"],
            db_path=paths["db"],
            semantic_path=paths["semantic"],
            config=config,
            embedder=embedder,
        )
        self._store = store
        self._embedder = embedder

        try:
            imported = self._scan_watch_dirs(config)
            if imported:
                log.info(_i18n_t("knowledge_base_ef10ee8ca2", "从 watch_dirs 导入 {0} 个文件", (imported)))
        except Exception as exc:
            log.error(_i18n_t("knowledge_base_48616ce558", "watch_dirs 扫描失败: {0}", (exc)))
        store.reindex(force=False)

        runtime_owner = object()
        self._runtime_owner = runtime_owner
        hook_manager = kwargs.get("hook_manager")
        if hook_manager is not None:
            hook_manager.on('message:context_injections', self._context_injection,
                            owner=runtime_owner)
            hook_manager.on('message:system_injections', self._system_injection,
                            owner=runtime_owner)

        self._start_server()

        stats = store.stats()
        log.info(f"Knowledge base ready (files: {stats['files']}, "
              f"semantic: {'on' if stats['semantic_enabled'] else 'off'})")

    def _scan_watch_dirs(self, config: Dict[str, Any]) -> int:
        store = self._store
        if store is None:
            return 0
        existing = {f["name"] for f in store.list_files()}
        imported = 0
        for raw in config.get("watch_dirs") or []:
            root = Path(str(raw)).expanduser()
            if not root.is_dir():
                continue
            for path in sorted(root.rglob("*")):
                if not path.is_file() or not store._allowed(path.name):
                    continue
                if path.name in existing:
                    continue
                result = store.import_path(str(path))
                if result.get("success"):
                    imported += 1
                    existing.add(result["name"])
        return imported

    def _teardown(self):
        store = self._store
        self._store = None
        if self._embedder is not None:
            try:
                self._embedder.close()
            except Exception:
                pass
            self._embedder = None
        if store is not None:
            try:
                store.close()
            except Exception:
                pass

    def on_unload(self, ctx: PluginContext):
        self._teardown()

    # ---------------------------------------------------------------- hooks

    def _context_injection(self, message: str, platform: str = "cli",
                           **_kwargs) -> Optional[ContextInjection]:
        store = self._store
        if store is None:
            return None
        retrieval = self._config.get("retrieval", {}) or {}
        if not retrieval.get("enabled", True):
            return None
        if retrieval.get("trigger_only") and not self._looks_like_query(message):
            return None
        try:
            results = store.search(
                message,
                top_k=int(retrieval.get("top_k", 5) or 5),
                min_score=float(retrieval.get("min_score", 20) or 0),
            )
        except Exception as exc:
            if self._config.get("debug"):
                log.error(_i18n_t("knowledge_base_6689ac2a2c", "检索失败: {0}", (exc)))
            return None
        if not results:
            return None
        content = self._format_results(results, int(retrieval.get("max_chars", 1800) or 0))
        if not content:
            return None
        return ContextInjection(tag="knowledge_base", content=content, position="before")

    def _system_injection(self) -> Optional[str]:
        cfg = self._config.get("system_injection", {}) or {}
        if not cfg.get("enabled", True) or self._store is None:
            return None
        return str(cfg.get("text") or "").strip() or None

    @staticmethod
    def _looks_like_query(message: str) -> bool:
        text = (message or "").strip()
        if not text:
            return False
        hints = ("?", "？", _i18n_t("knowledge_base_6f409884bb", "怎么"), _i18n_t("knowledge_base_5f39cd7e7a", "如何"), _i18n_t("knowledge_base_c98bd1e6b6", "为什么"), _i18n_t("knowledge_base_1a288a77f1", "是什么"), _i18n_t("knowledge_base_098e3be9f2", "什么是"), _i18n_t("knowledge_base_cd963c6bfd", "哪"),
                 _i18n_t("knowledge_base_6c999d484a", "多少"), _i18n_t("knowledge_base_a4f0863f4b", "查"), _i18n_t("knowledge_base_35d70d63b7", "搜"), _i18n_t("knowledge_base_45fa4e00db", "介绍"), _i18n_t("knowledge_base_26670dda42", "说明"), _i18n_t("knowledge_base_b6edf34dba", "教程"), _i18n_t("knowledge_base_47f85c21d3", "报错"), _i18n_t("knowledge_base_b859c7be75", "错误"))
        return any(h in text for h in hints)

    @staticmethod
    def _format_results(results: List[Dict[str, Any]], max_chars: int) -> str:
        lines: List[str] = []
        used = 0
        for item in results:
            block = (_i18n_t("knowledge_base_f6a53fbfdc", "### {0}（第 {1}-{2} 行）\n{3}", (item['file']), (item['start_line']), (item['end_line']), (item['snippet'])))
            for extra in item.get("extra_snippets") or []:
                block += f"\n...\n{extra}"
            if max_chars and used + len(block) > max_chars:
                break
            lines.append(block)
            used += len(block)
        return "\n\n".join(lines)

    # -------------------------------------------------------------- command

    def _register_command(self, ctx: PluginContext) -> None:
        def usage() -> str:
            from src.command_help import usage_for_owner

            return usage_for_owner(
                ctx, "kb",
                _i18n_t("knowledge_base_29e7281ca9", "用法: /kb [stats|list|search <词>|read <文件>|remove <文件>|reindex]"))

        def kb_command(args):
            sub = (args[0] if args else "").lower()
            # No arguments (or an explicit help word) shows the usage card:
            # `/kb` is a multi-action command, so the bare form is the natural
            # place to explain the sub-commands instead of dumping statistics.
            if not sub or sub in ("help", "帮助", "?", "-h", "--help"):
                return usage()
            store = self._store
            if store is None:
                return _i18n_t("knowledge_base_3ea225c86b", "知识库未启用。")
            rest = args[1:]
            if sub in ("stats", "status"):
                s = store.stats()
                return (_i18n_t("knowledge_base_e117a7da00", "知识库：{0} 个文件 / {1} 个分块，语义检索 {2}。", (s['files']), (s['chunks']), (_i18n_t("knowledge_base_256783b7d4", '开启') if s['semantic_enabled'] else _i18n_t("knowledge_base_6c14bd7f6f", '关闭'))))
            if sub in ("list", "ls"):
                files = store.list_files()
                if not files:
                    return _i18n_t("knowledge_base_7dff80796a", "知识库为空。")
                return "\n".join(
                    f"- {f['name']} ({f.get('chunk_count', 0)} 块)" for f in files[:50])
            if sub in ("search", "find"):
                query = " ".join(rest).strip()
                if not query:
                    return usage()
                results = store.search(query, top_k=5, min_score=0)
                if not results:
                    return _i18n_t("knowledge_base_b109029317", "没有找到相关内容。")
                return "\n\n".join(
                    f"[{r['score']}] {r['file']} L{r['start_line']}-{r['end_line']}\n{r['snippet']}"
                    for r in results)
            if sub in ("read", "cat"):
                if not rest:
                    return usage()
                name = rest[0]
                start = int(rest[1]) if len(rest) > 1 and rest[1].isdigit() else 1
                lines = int(rest[2]) if len(rest) > 2 and rest[2].isdigit() else 200
                result = store.read_lines(name, start=start, lines=lines)
                if not result.get("success"):
                    return result.get("error", _i18n_t("knowledge_base_d9f607a200", "读取失败"))
                return (f"# {result['name']} (L{result['start_line']}-{result['end_line']}"
                        f"/{result['total_lines']})\n{result['content']}")
            if sub in ("remove", "rm", "delete"):
                if not rest:
                    return usage()
                result = store.remove(rest[0])
                return _i18n_t("knowledge_base_d415ff1777", "已删除。") if result.get("success") else result.get("error", _i18n_t("knowledge_base_72250c5922", "删除失败"))
            if sub in ("reindex", "rebuild"):
                result = store.reindex(force=True)
                return _i18n_t("knowledge_base_89a2d523c6", "重建完成：{0} 个文件，更新 {1} 个。", (result['files']), (result['updated']))
            return usage()

        ctx.command_registry.register(Command(
            name="kb",
            description=_i18n_t("knowledge_base_1bf07768f7", "管理知识库"),
            handler=kb_command,
            aliases=["knowledge"],
            subcommands=[
                ("", _i18n_t("knowledge_base_d4e82213f3", "查看统计（默认）")),
                ("list", _i18n_t("knowledge_base_64e86e0d07", "列出文件")),
                (_i18n_t("knowledge_base_d029a84a66", "search <关键词>"), _i18n_t("knowledge_base_9131beb744", "搜索内容")),
                (_i18n_t("knowledge_base_7386958d0d", "read <文件名> [起始行] [行数]"), _i18n_t("knowledge_base_38011e7c3c", "读取文件内容")),
                (_i18n_t("knowledge_base_a667f7e1e0", "remove <文件名>"), _i18n_t("knowledge_base_935cd54eec", "删除文件")),
                ("reindex", _i18n_t("knowledge_base_b717b869d7", "重建索引")),
            ],
            examples=[_i18n_t("knowledge_base_847f3902f0", "/kb search 字体"), _i18n_t("knowledge_base_1f346cdd45", "/kb read 笔记.md 1 50")],
            note=_i18n_t("knowledge_base_a45d986f88", "文件名可用 /kb list 查看；行数默认 200。"),
        ), owner=self)

    # ---------------------------------------------------------------- tools

    def _register_tools(self, ctx: PluginContext) -> None:
        def dumps(obj: Any) -> str:
            return json.dumps(obj, ensure_ascii=False)

        def kb_search(query: str, top_k: int = 5) -> str:
            store = self._store
            if store is None:
                return dumps({"success": False, "error": _i18n_t("knowledge_base_96a5578052", "知识库未启用")})
            try:
                results = store.search(query, top_k=top_k, min_score=0)
                return dumps({"success": True, "count": len(results), "results": results})
            except Exception as exc:
                return dumps({"success": False, "error": str(exc)})

        def kb_find(query: str = "", limit: int = 20) -> str:
            store = self._store
            if store is None:
                return dumps({"success": False, "error": _i18n_t("knowledge_base_96a5578052", "知识库未启用")})
            try:
                return dumps({"success": True, "files": store.find(query, limit=limit)})
            except Exception as exc:
                return dumps({"success": False, "error": str(exc)})

        def kb_read(name: str, start: int = 1, lines: int = 200) -> str:
            store = self._store
            if store is None:
                return dumps({"success": False, "error": _i18n_t("knowledge_base_96a5578052", "知识库未启用")})
            return dumps(store.read_lines(name, start=start, lines=lines))

        def kb_list() -> str:
            store = self._store
            if store is None:
                return dumps({"success": False, "error": _i18n_t("knowledge_base_96a5578052", "知识库未启用")})
            return dumps({"success": True, "files": store.list_files()})

        def kb_add(name: str, content: str, overwrite: bool = False) -> str:
            store = self._store
            if store is None:
                return dumps({"success": False, "error": _i18n_t("knowledge_base_96a5578052", "知识库未启用")})
            return dumps(store.add_text(name, content, overwrite=overwrite))

        def kb_import(path: str, overwrite: bool = False) -> str:
            store = self._store
            if store is None:
                return dumps({"success": False, "error": _i18n_t("knowledge_base_96a5578052", "知识库未启用")})
            return dumps(store.import_path(path, overwrite=overwrite))

        def kb_edit(name: str, content: str, start: int = 0, end: int = 0) -> str:
            store = self._store
            if store is None:
                return dumps({"success": False, "error": _i18n_t("knowledge_base_96a5578052", "知识库未启用")})
            record = store.get_file(name)
            if not record:
                return dumps({"success": False, "error": _i18n_t("knowledge_base_ffcf0a1eb0", "文件不存在")})
            path = store.files_dir / record["name"]
            try:
                original = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except Exception as exc:
                return dumps({"success": False, "error": str(exc)})
            if start and end and 1 <= start <= end <= len(original):
                merged = original[:start - 1] + content.splitlines() + original[end:]
                new_text = "\n".join(merged)
            else:
                new_text = content
            return dumps(store.add_text(record["name"], new_text, overwrite=True))

        def kb_remove(name: str) -> str:
            store = self._store
            if store is None:
                return dumps({"success": False, "error": _i18n_t("knowledge_base_96a5578052", "知识库未启用")})
            return dumps(store.remove(name))

        def kb_stats() -> str:
            store = self._store
            if store is None:
                return dumps({"success": False, "error": _i18n_t("knowledge_base_96a5578052", "知识库未启用")})
            return dumps(store.stats())

        tools = [
            ToolDef(
                name="kb_search",
                description=(_i18n_t("knowledge_base_a0854d0c13", "在知识库中检索与查询最相关的资料片段。回答系统/软件问题时优先使用；"
                             "返回文件名、行号与摘要，可再用 kb_read 读取完整上下文。")),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": _i18n_t("knowledge_base_db6b283be9", "检索关键词或自然语言问题")},
                        "top_k": {"type": "integer", "description": _i18n_t("knowledge_base_b3fca8e6b1", "返回条数，默认5"),
                                  "minimum": 1, "maximum": 20},
                    },
                    "required": ["query"],
                },
                handler=kb_search,
            ),
            ToolDef(
                name="kb_find",
                description=_i18n_t("knowledge_base_27dbaf9f2f", "按文件名/标题查找知识库中的文件，返回文件列表。"),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": _i18n_t("knowledge_base_ef112968d9", "文件名关键词，留空列出全部")},
                        "limit": {"type": "integer", "description": _i18n_t("knowledge_base_d0f20d5b5e", "返回条数，默认20"),
                                  "minimum": 1, "maximum": 200},
                    },
                    "required": [],
                },
                handler=kb_find,
            ),
            ToolDef(
                name="kb_read",
                description=_i18n_t("knowledge_base_2856f6176a", "读取知识库中某个文件的指定行范围内容。"),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": _i18n_t("knowledge_base_ef713bd98b", "文件名（可用 kb_find/kb_search 获得）")},
                        "start": {"type": "integer", "description": _i18n_t("knowledge_base_6b66e7ff98", "起始行（1-based），默认1"), "minimum": 1},
                        "lines": {"type": "integer", "description": _i18n_t("knowledge_base_1e040863c0", "读取行数，默认200"),
                                  "minimum": 1, "maximum": 2000},
                    },
                    "required": ["name"],
                },
                handler=kb_read,
            ),
            ToolDef(
                name="kb_list",
                description=_i18n_t("knowledge_base_8a2b5dc690", "列出知识库中的所有文件。"),
                parameters={"type": "object", "properties": {}, "required": []},
                handler=kb_list,
            ),
            ToolDef(
                name="kb_add",
                description=_i18n_t("knowledge_base_f15ccd1145", "向知识库新增一个 Markdown/TXT 文件（内容由你提供）。"),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": _i18n_t("knowledge_base_bcb74743b2", "文件名，建议以 .md 结尾")},
                        "content": {"type": "string", "description": _i18n_t("knowledge_base_653879ff4d", "文件的完整文本内容")},
                        "overwrite": {"type": "boolean", "description": _i18n_t("knowledge_base_1cc5e75013", "同名时是否覆盖，默认 false")},
                    },
                    "required": ["name", "content"],
                },
                handler=kb_add,
            ),
            ToolDef(
                name="kb_import",
                description=_i18n_t("knowledge_base_cfe4ae8f0d", "把本地磁盘上的一个文件导入知识库（复制到知识库目录并索引）。"),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": _i18n_t("knowledge_base_450b573509", "本地文件路径")},
                        "overwrite": {"type": "boolean", "description": _i18n_t("knowledge_base_1cc5e75013", "同名时是否覆盖，默认 false")},
                    },
                    "required": ["path"],
                },
                handler=kb_import,
            ),
            ToolDef(
                name="kb_edit",
                description=(_i18n_t("knowledge_base_d6b3fa4c63", "编辑知识库文件。给 start/end（1-based，含端点）可只替换该行区间，"
                             "否则用 content 整体覆盖文件。")),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": _i18n_t("knowledge_base_1275f6feb7", "文件名")},
                        "content": {"type": "string", "description": _i18n_t("knowledge_base_a1fba724af", "替换用的新内容")},
                        "start": {"type": "integer", "description": _i18n_t("knowledge_base_72a5d74353", "替换起始行，默认0表示整体覆盖"),
                                  "minimum": 0},
                        "end": {"type": "integer", "description": _i18n_t("knowledge_base_8dee651db0", "替换结束行（含），默认0表示整体覆盖"),
                                "minimum": 0},
                    },
                    "required": ["name", "content"],
                },
                handler=kb_edit,
            ),
            ToolDef(
                name="kb_remove",
                description=_i18n_t("knowledge_base_c4a1a62598", "从知识库删除一个文件（同时删除其索引）。"),
                parameters={
                    "type": "object",
                    "properties": {"name": {"type": "string", "description": _i18n_t("knowledge_base_38f218e302", "要删除的文件名")}},
                    "required": ["name"],
                },
                handler=kb_remove,
            ),
            ToolDef(
                name="kb_stats",
                description=_i18n_t("knowledge_base_2bf659879c", "查看知识库统计信息（文件数、分块数、语义索引状态等）。"),
                parameters={"type": "object", "properties": {}, "required": []},
                handler=kb_stats,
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
            log.error(_i18n_t("knowledge_base_f61f16c42d", "管理服务不可用: {0}", (exc)))
            return
        cli = getattr(self, "_cli_args", None)
        host = str(getattr(cli, "kb_host", None) or server_cfg.get("host", "127.0.0.1"))
        port = int(getattr(cli, "kb_port", None) or server_cfg.get("port", 8092) or 8092)
        token = str(getattr(cli, "kb_token", None) or server_cfg.get("token") or "")
        self._server_thread = start_server(lambda: (self._store, self._config), host, port, token)
