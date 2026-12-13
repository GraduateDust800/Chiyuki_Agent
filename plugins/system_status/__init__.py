"""``system_status`` plugin — report adapters and system state via ``/status``.

The command produces **one plain text block** that the frontend sends as a
normal reply; it never reaches the model and cannot trigger a tool call:

* **adapters** — QQ (live ``get_status`` / ``get_version_info`` via OneBot,
  panel address, account ids), WebUI (bind address, accounts on/off) and CLI;
  future adapters can report themselves through ``system:status:adapters``;
* **runtime** — PID, uptime, profile, mode, model names, plugin/command/tool
  counts, live sessions per frontend;
* **system** — OS/kernel/Python, CPU load, memory, disk, log size;
* **usage** — last 24h / today / all-time requests, tokens, messages, tools;
* **remote** — configured remote plugin hosts and their latency.

Config: ``plugins/config/system_status/config.yaml`` (auto-generated). The
command is admin-only because the report contains host and account details.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("system_status")

from typing import Any, Dict, List, Optional

from src.command_help import style_for_platform, usage_for_owner
from src.commands import Command
from src.logger import get_logger
from src.plugin import Plugin, PluginContext

from .config import (ALL_SECTIONS, SECTION_ALIASES, load_config)
from .report import collect, render

log = get_logger("system_status")

_SUBCOMMANDS = [
    ("", _i18n_t("system_status_80f0297e12", "完整报告（默认显示配置里启用的区块）")),
    ("adapters", _i18n_t("system_status_b60906428d", "消息适配器：QQ / WebUI / CLI 及连接状态")),
    ("runtime", _i18n_t("system_status_fb55d6713b", "运行时：进程、档案、模式、模型、插件 / 命令 / 工具、会话")),
    ("system", _i18n_t("system_status_5b4ecbbdac", "系统资源：系统、内核、CPU、内存、磁盘、日志")),
    ("usage", _i18n_t("system_status_3dcf2b79bb", "用量：最近窗口 / 今日 / 历史累计")),
    ("remote", _i18n_t("system_status_a758227a8c", "远程插件宿主连接状态")),
    ("help", _i18n_t("system_status_c8ca2d64b2", "显示这张用法卡片")),
]

_FALLBACK_USAGE = (
    _i18n_t("system_status_956cec35dd", "## 📊 /status\n"
    "报告消息适配器、运行时、系统资源与用量统计。\n\n"
    "用法：/status [adapters|runtime|system|usage|remote|help]")
)


class SystemStatusPlugin(Plugin):
    name = "system_status"
    description = (_i18n_t("system_status_77ba18e31d", "系统状态报告：消息适配器 / 运行时 / 系统资源 / 用量 / 远程宿主"
                   "（管理员 /status）"))
    help_icon = "📊"
    help_title = _i18n_t("system_status_d27e7c5033", "系统状态")

    def __init__(self):
        self._ctx: Optional[PluginContext] = None
        self._cfg: Dict[str, Any] = {}
        self._registered = False

    # ------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        self._cfg = load_config()
        if self._cfg.get("enabled", True):
            self._register()
        else:
            log.info(_i18n_t("system_status_ec9dd6a4c1", "system_status 已在配置中禁用"))

    def on_unload(self, ctx: PluginContext):
        self._unregister()
        self._ctx = None

    def on_config_reload(self, ctx: PluginContext):
        """Apply ``enabled`` changes without restarting the process."""
        self._cfg = load_config()
        if self._cfg.get("enabled", True):
            self._register()
        else:
            self._unregister()
        log.info(_i18n_t("system_status_15c4d8bc80", "系统状态配置已重载"))

    # ---------------------------------------------------------------- command

    def _register(self) -> None:
        ctx = self._ctx
        if ctx is None or self._registered:
            return
        ctx.command_registry.register(Command(
            name="status",
            aliases=["sys", "sysinfo", "状态"],
            description=_i18n_t("system_status_268ec4c3c6", "报告消息适配器、运行时、系统资源与用量统计"),
            handler=self._handle,
            permission="admin",
            usage="[adapters|runtime|system|usage|remote|help]",
            subcommands=list(_SUBCOMMANDS),
            examples=["/status", "/status adapters", "/status usage"],
            note=(_i18n_t("system_status_5b78683d45", "结果作为一条文本直接发送，不经过模型；区块和字符上限可在 "
                  "plugins/config/system_status/config.yaml 调整。")),
            pending_notice=_i18n_t("system_status_e5fe3c9f25", "正在收集系统状态…"),
        ), owner=self)
        self._registered = True

    def _unregister(self) -> None:
        if self._ctx is not None and self._registered:
            self._ctx.command_registry.unregister("status")
        self._registered = False

    def _usage(self) -> str:
        return usage_for_owner(self._ctx, "status", _FALLBACK_USAGE)

    def _handle(self, args: List[str]) -> str:
        try:
            return self._report(args)
        except Exception as exc:  # pragma: no cover - defensive
            log.exception(_i18n_t("system_status_5fa7c541c5", "生成系统状态失败: %s"), exc)
            return _i18n_t("system_status_26d24d2391", "状态收集失败：{0}", (exc))

    def _report(self, args: List[str]) -> str:
        query = str((args or [""])[0] or "").strip().lower()
        if query in ("help", "-h", "--help", "?", "？"):
            return self._usage()
        if query:
            section = SECTION_ALIASES.get(query)
            if section is None:
                return (_i18n_t("system_status_6a54395a6f", "未知子命令：{0}\n\n", (query)) + self._usage())
            sections = (list(self._cfg.get("sections") or ALL_SECTIONS)
                        if section == "all" else [section])
        else:
            sections = list(self._cfg.get("sections") or ALL_SECTIONS)

        snapshot = collect(self._ctx, self._cfg, sections)
        style = "markdown" if style_for_platform() == "markdown" else "plain"
        return render(snapshot, self._cfg, style)
