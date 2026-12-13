"""Anthropomorphic (拟人) plugin.

Disabled by default: it is listed in ``plugins/config/disabled_plugins.json``.
When enabled it patches the QQ adapter's planner and reply pipeline at class
level, then restores the original methods on unload. See ``runtime.py`` for the
patch lifecycle and ``config.py`` for the tuning knobs.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("anthropomorphic")

from typing import Any, List, Optional

from src.commands import Command
from src.plugin import Plugin, PluginContext
from src.logger import get_logger

from .config import CONFIG_PATH, load_config
from .runtime import (
    AnthropomorphicRuntime,
    clear_runtime,
    get_runtime,
    set_runtime,
)

log = get_logger("anthropomorphic")


class AnthropomorphicPlugin(Plugin):
    name = "anthropomorphic"
    description = _i18n_t("anthropomorphic_829a6c9219", "拟人化聊天：MaiBot 风格动态 planner + 错别字/打字延迟/引用/风格漂移（默认禁用）")
    help_icon = "🎭"
    help_title = _i18n_t("anthropomorphic_5ea9768e4c", "拟人化")

    def __init__(self):
        self.runtime: Optional[AnthropomorphicRuntime] = None
        self._ctx: Optional[PluginContext] = None

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        self.runtime = AnthropomorphicRuntime(self)
        self.runtime.usage_provider = self._usage_text
        set_runtime(self.runtime)
        # Install immediately: the QQ adapter plugin may be loaded after this
        # one (alphabetical discovery), and class-level patching is safe even
        # before an adapter instance exists.
        self.runtime.install_patches()

        ctx.hook_manager.on("app:startup", self._on_startup)
        ctx.hook_manager.on("app:shutdown", self._on_shutdown)
        ctx.hook_manager.on("message:context_injections", self._inject_style)
        ctx.command_registry.register(Command(
            name="humanize",
            description=_i18n_t("anthropomorphic_d7e9f3ba3c", "拟人插件状态 / 重载 / 开关 / 风格列表"),
            handler=self._command,
            aliases=["拟人"],
            subcommands=[
                ("", _i18n_t("anthropomorphic_53c8b386ce", "显示帮助（默认）")),
                ("status", _i18n_t("anthropomorphic_964f21f5d1", "查看状态与统计")),
                ("reload", _i18n_t("anthropomorphic_5401e6c932", "重载配置")),
                ("on", _i18n_t("anthropomorphic_82a08ea847", "本进程内开启")),
                ("off", _i18n_t("anthropomorphic_0a42d15fea", "本进程内关闭")),
                ("reset", _i18n_t("anthropomorphic_fa5e16f7f5", "清空会话状态")),
                ("styles", _i18n_t("anthropomorphic_7c4c7c2d6a", "查看备用表达风格")),
            ],
            examples=["/humanize status", "/humanize off"],
        ), owner=self)
        log.info(_i18n_t("anthropomorphic_9317ff697e", "Anthropomorphic plugin loaded (配置: {0})", (CONFIG_PATH)))

    def on_unload(self, ctx: PluginContext):
        if self.runtime is not None:
            self.runtime.uninstall_patches()
            clear_runtime(self.runtime)
        log.info(f"Unloaded plugin: {self.name}")

    def on_config_reload(self, ctx: PluginContext):
        if self.runtime is None:
            return
        self.runtime.configure(load_config())
        self.runtime.install_patches()
        log.info(_i18n_t("anthropomorphic_26e3becfda", "配置已重载"))

    # ------------------------------------------------------------- hooks

    def _on_startup(self, **kwargs: Any) -> None:
        if self.runtime is not None:
            self.runtime.install_patches()

    def _on_shutdown(self, **kwargs: Any) -> None:
        if self.runtime is not None:
            self.runtime.uninstall_patches()

    def _inject_style(self, message: str = "", platform: Optional[str] = None,
                      **kwargs: Any):
        if self.runtime is None:
            return None
        return self.runtime.context_injection(platform)

    # ----------------------------------------------------------- commands

    def _usage_text(self) -> str:
        from src.command_help import usage_for_owner

        return usage_for_owner(
            self._ctx, "humanize",
            _i18n_t("anthropomorphic_3384410227", "用法：/humanize [status|reload|on|off|reset|styles]"))

    def _command(self, args: List[str]) -> str:
        if self.runtime is None:
            return _i18n_t("anthropomorphic_2948decedc", "拟人插件尚未加载。")
        first = str(args[0]).strip().lower() if args else ""
        if not first or first in ("help", "帮助", "?", "-h", "--help"):
            return self._usage_text()
        return self.runtime.command(args)
