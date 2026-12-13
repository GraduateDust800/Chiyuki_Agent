"""``todo`` plugin — workspace-scoped task list for the agent.

Registers two tools (``todo_write`` replaces the list, ``todo_read`` returns
it), a ``/todo`` slash command for manual CRUD, and injects the active tasks
into each turn so the model keeps them in mind. Output is plain text, so it
renders identically on the CLI, the WebUI and QQ.

Storage is per workspace (see :mod:`store`): moving a session to another
folder switches to that folder's own list.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("todo")

import uuid
from typing import Any, Dict, List, Optional

from src.plugin import Plugin, PluginContext, ContextInjection
from src.tools import ToolDef
from src.commands import Command
from src.workspace import current_workspace

from . import store

from src.logger import get_logger

log = get_logger("todo")

_MARKS = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}
_PRIORITY_MARKS = {"high": "!", "medium": "", "low": "·"}
_MAX_INJECTED = 20


def _new_id() -> str:
    return uuid.uuid4().hex[:8]


def _normalize(status: Any, priority: Any) -> tuple[str, str]:
    status = str(status or "pending").strip().lower()
    if status not in store.VALID_STATUS:
        status = "pending"
    priority = str(priority or "medium").strip().lower()
    if priority not in store.VALID_PRIORITY:
        priority = "medium"
    return status, priority


class TodoPlugin(Plugin):
    name = "todo"
    description = _i18n_t("todo_869d982856", "代办事项：工作区级任务清单（todo_write / todo_read + /todo 命令）")
    help_icon = "✅"
    help_title = _i18n_t("todo_f38aef0f95", "待办")

    def __init__(self):
        self._ctx: Optional[PluginContext] = None

    # -------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        ctx.tool_registry.register(ToolDef(
            name="todo_write",
            description=(
                _i18n_t("todo_ef38e763cb", "创建或更新当前工作区的待办清单（整表覆盖）。这是任务规划工具："
                "开始多步任务前先写一份清单，之后每完成一步就更新状态。"
                "条目状态：pending=待办、in_progress=进行中、completed=已完成；"
                "同一时间最好只有一个 in_progress。传空数组表示清空。")
            ),
            parameters={"type": "object", "properties": {
                "todos": {
                    "type": "array",
                    "description": _i18n_t("todo_f08d4e9024", "完整的待办清单（将覆盖旧清单）"),
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {"type": "string", "description": _i18n_t("todo_a8766fd548", "任务内容")},
                            "status": {
                                "type": "string",
                                "enum": ["pending", "in_progress", "completed"],
                            },
                            "priority": {
                                "type": "string",
                                "enum": ["high", "medium", "low"],
                            },
                            "id": {
                                "type": "string",
                                "description": _i18n_t("todo_6fb5e21ab0", "可选。已有条目的 id，更新时请原样带回"),
                            },
                        },
                        "required": ["content"],
                    },
                },
            }, "required": ["todos"]},
            handler=self._tool_write,
        ), owner=self)

        ctx.tool_registry.register(ToolDef(
            name="todo_read",
            description=_i18n_t("todo_644f78553d", "读取当前工作区的待办清单及其状态。"),
            parameters={"type": "object", "properties": {}},
            handler=self._tool_read,
        ), owner=self)

        ctx.command_registry.register(Command(
            name="todo",
            description=_i18n_t("todo_851c3bbea3", "工作区待办事项"),
            handler=self._command_todo,
            subcommands=[
                ("", _i18n_t("todo_53c8b386ce", "显示帮助（默认）")),
                ("list", _i18n_t("todo_2ddf434ce8", "列出待办")),
                (_i18n_t("todo_4655f49de8", "add <内容>"), _i18n_t("todo_372470b6dc", "添加一条待办")),
                ("start <id>", _i18n_t("todo_b8b7b37a8d", "标记为进行中")),
                ("done <id>", _i18n_t("todo_3ff1ba47a0", "标记为已完成")),
                ("undone <id>", _i18n_t("todo_90c1ca9985", "退回待办")),
                ("remove <id>", _i18n_t("todo_6801f1fe5e", "删除一条待办")),
                ("clear", _i18n_t("todo_65fceb242c", "清空清单")),
            ],
            examples=[_i18n_t("todo_32908e0b1f", "/todo add 写单元测试"), "/todo done 75f2dd4e"],
            note=_i18n_t("todo_6fb6fa04ff", "id 可只写前几位；用 /todo list 查看。"),
        ), owner=self)

        ctx.hook_manager.on(
            "message:context_injections", self._inject_todos, owner=self)
        log.info(_i18n_t("todo_156836e3e5", "todo plugin loaded (代办事项)"))

    # ------------------------------------------------------------------ tools

    def _tool_write(self, todos: List[Dict[str, Any]]) -> str:
        workspace = current_workspace()
        known_ids = [t.get("id") for t in store.load(workspace) if t.get("id")]
        used: set = set()
        normalized: List[Dict[str, Any]] = []
        for item in todos or []:
            if not isinstance(item, dict):
                continue
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            status, priority = _normalize(item.get("status"), item.get("priority"))
            item_id = str(item.get("id") or "").strip()
            if item_id and item_id in known_ids:
                used.add(item_id)
            else:
                # Preserve ids positionally when the model rewrites the list
                # without echoing ids, so references stay stable.
                item_id = next((i for i in known_ids if i not in used), None) or _new_id()
                used.add(item_id)
            normalized.append({
                "id": item_id,
                "content": content,
                "status": status,
                "priority": priority,
            })
        store.save(workspace, normalized)
        return _i18n_t("todo_8826c427bf", "已更新待办清单：\n") + self._render(normalized)

    def _tool_read(self) -> str:
        todos = store.load(current_workspace())
        if not todos:
            return _i18n_t("todo_999c0e7111", "当前工作区没有待办事项。")
        return self._render(todos)

    # ------------------------------------------------------------------- web

    def web_snapshot(self, workspace: str) -> List[Dict[str, Any]]:
        """Raw todo list for a workspace, used by the WebUI progress panel."""
        return store.load(workspace)

    # ---------------------------------------------------------------- command

    def _command_todo(self, args: List[str]) -> str:
        workspace = current_workspace()
        todos = store.load(workspace)
        action = (args[0].lower() if args else "")
        if not action or action in ("help", "帮助", "?", "-h", "--help"):
            return self._usage()

        if action in ("list", "ls"):
            if not todos:
                return _i18n_t("todo_572d43cafa", "当前工作区没有待办事项。用 /todo add <内容> 添加。")
            return self._render(todos)

        if action == "add":
            content = " ".join(args[1:]).strip()
            if not content:
                return self._usage()
            todos.append({"id": _new_id(), "content": content,
                          "status": "pending", "priority": "medium"})
            store.save(workspace, todos)
            return _i18n_t("todo_d9ec1185f4", "已添加：{0}", (content))

        if action == "clear":
            store.save(workspace, [])
            return _i18n_t("todo_d701042313", "待办清单已清空。")

        if action in ("done", "undone", "start", "remove", "rm") and len(args) > 1:
            target = args[1].strip()
            matched = [t for t in todos if t["id"].startswith(target)]
            if not matched:
                return _i18n_t("todo_23b0737759", "未找到匹配的待办：{0}", (target))
            if action == "remove" or action == "rm":
                todos = [t for t in todos if t not in matched]
            else:
                status = {"done": "completed", "undone": "pending",
                          "start": "in_progress"}[action]
                for t in matched:
                    t["status"] = status
            store.save(workspace, todos)
            return _i18n_t("todo_7c91d633ba", "已更新：\n") + self._render(store.load(workspace))

        return self._usage()

    def _usage(self) -> str:
        from src.command_help import usage_for_owner

        return usage_for_owner(
            self._ctx, "todo",
            _i18n_t("todo_76c6be1947", "用法：/todo [list|add <内容>|done <id>|undone <id>|"
            "start <id>|remove <id>|clear]"))

    # ------------------------------------------------------------- injections

    def _inject_todos(self, message: str = "", platform: str = ""):
        todos = store.load(current_workspace())
        active = [t for t in todos if t.get("status") != "completed"]
        if not active:
            return None
        return ContextInjection(
            tag="todos",
            content=_i18n_t("todo_ed24951517", "当前工作区的待办事项（来自 todo 插件）：\n")
                    + self._render(todos[:_MAX_INJECTED]),
            position="before",
        )

    # ----------------------------------------------------------------- render

    @staticmethod
    def _render(todos: List[Dict[str, Any]]) -> str:
        if not todos:
            return _i18n_t("todo_c6db273746", "（空）")
        lines: List[str] = []
        for todo in todos:
            mark = _MARKS.get(todo.get("status"), "[ ]")
            prio = _PRIORITY_MARKS.get(todo.get("priority"), "")
            suffix = f" {prio}" if prio else ""
            lines.append(f"{mark} {todo.get('id', '?')} {todo.get('content', '')}{suffix}")
        return "\n".join(lines)
