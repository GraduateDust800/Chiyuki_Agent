"""``ask`` plugin — let the model ask the user a question and wait.

Registers an ``ask_user`` tool backed by :mod:`src.interaction`. The turn
blocks until the user answers on whichever frontend is active:

* CLI — question is printed and read from stdin;
* WebUI — an interactive card is rendered in the chat;
* QQ — the question is sent to the chat and the next message is the answer.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("ask")

import json
from typing import Any, Dict, List, Optional

from src.plugin import Plugin, PluginContext
from src.tools import ToolDef
from src import interaction

from .config import load_config

from src.logger import get_logger

log = get_logger("ask")


class AskPlugin(Plugin):
    name = "ask"
    description = _i18n_t("ask_30d65a89aa", "向用户提问并等待回答（Ask，跨 CLI / Web / QQ）")

    def __init__(self):
        self._ctx: Optional[PluginContext] = None
        self._cfg: Dict[str, Any] = {}

    # -------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        self._cfg = load_config()
        if self._cfg.get("tools", True):
            ctx.tool_registry.register(ToolDef(
                name="ask_user",
                description=(
                    _i18n_t("ask_7fcf004190", "向用户提问并阻塞等待其回答（类似 opencode 的 Ask）。当需求不确定、"
                    "需要在多个方案中选择、或缺失关键信息时使用。回答会作为本工具的"
                    "结果返回给你。options 可选：给出候选项让用户点选；multi=true 允许"
                    "多选。不要用它做普通闲聊。")
                ),
                parameters={"type": "object", "properties": {
                    "question": {
                        "type": "string",
                        "description": _i18n_t("ask_aded6fa0f0", "要问用户的问题"),
                    },
                    "options": {
                        "type": "array",
                        "description": _i18n_t("ask_64b63f0f27", "可选候选项；提供后用户可直接选择"),
                        "items": {"type": "string"},
                    },
                    "multi": {
                        "type": "boolean",
                        "description": _i18n_t("ask_97d90334ce", "是否允许多选，默认 false"),
                    },
                    "timeout": {
                        "type": "number",
                        "description": _i18n_t("ask_2a8e09c0cb", "等待秒数，默认取插件配置（600）"),
                    },
                }, "required": ["question"]},
                handler=self._tool_ask,
            ), owner=self)
        log.info("ask plugin loaded (Ask)")

    def on_config_reload(self, ctx: PluginContext):
        self._cfg = load_config()
        log.info(_i18n_t("ask_26e3becfda", "配置已重载"))

    # ------------------------------------------------------------------- tool

    def _tool_ask(self, question: str, options: Optional[List[str]] = None,
                  multi: bool = False, timeout: Optional[float] = None) -> str:
        question = str(question or "").strip()
        if not question:
            return json.dumps({"success": False, "error": _i18n_t("ask_6668f8c029", "question 不能为空")},
                              ensure_ascii=False)

        if not interaction.has_asker():
            return json.dumps({
                "success": False,
                "answered": False,
                "question": question,
                "error": _i18n_t("ask_368d12f7dc", "当前平台无法交互提问，请直接在回复里向用户提问。"),
            }, ensure_ascii=False)

        wait = timeout if timeout is not None else self._cfg.get("timeout", 600)
        try:
            wait = max(float(wait), 1.0)
        except (TypeError, ValueError):
            wait = 600.0

        answer = interaction.ask(question, options=options or [],
                                 multi=bool(multi), timeout=wait)
        answered = bool(str(answer or "").strip())
        result: Dict[str, Any] = {
            "success": True,
            "answered": answered,
            "question": question,
            "answer": answer or "",
        }
        if not answered:
            result["note"] = _i18n_t("ask_954fdf7f5c", "用户未在时限内回答，请根据已有信息继续或稍后再问。")
        return json.dumps(result, ensure_ascii=False)
