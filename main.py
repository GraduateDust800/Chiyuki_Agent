import argparse
import json
import sys
import os

from src.config import AppConfig
from src.profiles import init_profile_manager
from src.modes import init_mode_manager, make_mode_command
from src.models import MainModelClient, SummaryModelClient
from src.model_presets import init_model_manager, make_model_command
from src.summarizer import ThinkingSummarizer
from src.stream import StreamProcessor
from src.chat import ChatSession
from src.commands import CommandRegistry, Command, COMMAND_DENIED
from src import permissions
from src.plugin import PluginManager
from src.tools import ToolRegistry
from src.hooks import HookManager
from src.i18n import get_i18n, make_t as _i18n_make_t, set_language
from src.logger import (configure as configure_logging, get_archive_dir,
                        get_log_file, get_logger, set_log_file,
                        shutdown as shutdown_logging)

log = get_logger("main")
_i18n_t = _i18n_make_t(None)


def _bootstrap_language(config_path: str) -> None:
    """Pick the UI language before the config object exists.

    Startup lines are logged before :meth:`AppConfig.from_file` runs, so the
    language is read straight from the JSON file. An unreadable config keeps
    the default and the real load reports the error as usual.
    """
    try:
        with open(config_path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except Exception:                                   # noqa: BLE001
        set_language(None)
        return
    set_language(raw.get("language") if isinstance(raw, dict) else None)


def _build_help(cmd_registry: CommandRegistry, i18n, args=None) -> str:
    """``/help`` fallback for when the admin plugin is not loaded.

    The admin plugin registers its own richer ``/help``; this one keeps working
    when it is disabled, and both go through the same renderer.
    """
    from src.command_help import render_command_overview, render_command_usage

    query = next((str(a).strip() for a in (args or []) if str(a).strip()), "").lstrip("/")
    if query:
        # Role is checked first: a stranger asking about an admin command must be
        # told "no permission" rather than have the query silently fall through
        # to the full (already filtered) overview.
        _, status = cmd_registry.resolve(query)
        if status == COMMAND_DENIED:
            if i18n:
                return i18n.t(
                    "command_forbidden",
                    "Command /{cmd} requires administrator permission. "
                    "Send /help to see the commands available to you.",
                    cmd=query,
                )
            return (f"Command /{query} requires administrator permission. "
                    "Send /help to see the commands available to you.")
        text = render_command_usage(cmd_registry, query, i18n)
        if text:
            return text
    return render_command_overview(cmd_registry, i18n)


def main():
    pre_parser = argparse.ArgumentParser(add_help=False)
    pre_parser.add_argument('--config', type=str, default='config.json',
                            help='Path to config file (default: config.json)')
    pre_parser.add_argument('--debug', action='store_true',
                            help='Enable verbose debug logging (planner prompts/replies, '
                                 'message contents, raw events, ...)')
    pre_parser.add_argument('--log-file', type=str, default='',
                            help='Also append all log lines to this file')
    pre_parser.add_argument('--no-log-file', action='store_true',
                            help='Disable writing logs to logs/ (stderr only)')
    pre_parser.add_argument('--no-remote-plugins', action='store_true',
                            help='Ignore remote_plugins and run with local plugins only')
    pre_args, remaining = pre_parser.parse_known_args()
    # Startup logs are part of the UI: read the language before they are written.
    _bootstrap_language(pre_args.config)

    # Configure logging before plugins load so on_load/startup logs obey --debug.
    configure_logging(debug=bool(getattr(pre_args, 'debug', False)),
                      log_file=(getattr(pre_args, 'log_file', '') or None))
    if getattr(pre_args, 'no_log_file', False):
        set_log_file(None)
    log.info(_i18n_t("main_577a9a6810", "Chiyuki Agent 启动 (config=%s)"), pre_args.config)
    log.info(_i18n_t("main_ddf83d00a0", "日志输出: %s"), get_log_file() or _i18n_t("main_d93ab60b43", "仅终端"))
    if get_log_file():
        log.info(_i18n_t("main_4876217908", "退出时归档到: %s"), get_archive_dir())

    try:
        config = AppConfig.from_file(pre_args.config)
    except Exception:
        log.exception(_i18n_t("main_141f4d1918", "加载配置文件失败: %s"), pre_args.config)
        raise
    log.debug(_i18n_t("main_d8aede14bc", "配置加载完成 (language=%s, model=%s)"),
              config.language, getattr(config.main_model, "model", "?"))

    # Slash-command permissions: per-command defaults live on ``Command``, the
    # optional ``command_permissions`` block in config.json can override them.
    permissions.configure(getattr(config, "command_permissions", None))

    # Per-session configuration profiles (persona / plugins / tools). Owned by
    # the core and shared with every frontend + the WebUI admin API.
    profile_manager = init_profile_manager()

    # Initialize i18n. ``set_language`` also drives every plugin catalog and
    # the module-level ``make_t`` bindings, so it must run before plugins load.
    language = set_language(config.language)
    i18n = get_i18n(language)

    # Execution modes (Build / Plan + plugin-defined). Shared by every
    # frontend and hot-updated in the WebUI.
    mode_manager = init_mode_manager()

    # Named model / provider presets (``/model``). New installations follow
    # config.json by default; an explicit selection is a persisted overlay.
    model_manager = init_model_manager(config_path=pre_args.config)
    main_client = MainModelClient(config.main_model)
    active_preset = model_manager.apply_active(main_client)
    if active_preset is not None:
        log.info(_i18n_t("main_5a4e3d8c11", "当前模型预设: %s (%s)"),
                 active_preset.name, active_preset.model)
    summary_client = SummaryModelClient(config.summary_model)

    summarizer = ThinkingSummarizer(summary_client, language=config.language)
    stream_processor = StreamProcessor(
        summarizer, i18n=i18n,
        summarize_thinking=config.thinking_summarize,
    )

    cmd_registry = CommandRegistry()
    tool_registry = ToolRegistry()
    # On-demand tool loading (see ``src.tool_discovery``). Enabled by default:
    # the model gets a compact index in the system prompt and loads tools with
    # ``load_tools``; ``"tools": {"progressive": {"enabled": false}}`` in
    # config.json restores the old "advertise every tool" behaviour.
    tool_disclosure = tool_registry.set_disclosure(getattr(config, "tools", None))
    hook_manager = HookManager()

    cmd_registry.register(Command(
        name="help",
        description="Show this help message",
        handler=lambda args: _build_help(cmd_registry, i18n, args),
        aliases=["h", "commands"],
        usage=_i18n_t("main_0c566552a0", "[命令名]"),
        note=_i18n_t("main_93296df09a", "不带参数列出全部命令，带命令名查看该命令的详细用法。"),
        examples=["/help", "/help kb"],
        # Public: a stranger must be able to discover what they *can* run.
        # ``list_all()`` is role-filtered, so this never leaks admin commands.
        permission="public",
    ))

    cmd_registry.register(Command(
        name="mode",
        description=i18n.t(
            "mode_command_description",
            "List or switch execution mode (/mode <name>)",
        ),
        handler=make_mode_command(mode_manager, i18n),
        aliases=["modes"],
        usage=_i18n_t("main_85afc3ea3a", "[模式名]"),
        examples=["/mode", "/mode plan"],
        permission="public",
    ))

    cmd_registry.register(Command(
        name="model",
        description=i18n.t(
            "model_command_description",
            "List or switch the main model/provider (/model <name>)",
        ),
        handler=make_model_command(model_manager, i18n),
        aliases=["models", "provider"],
        usage=_i18n_t("main_1f1c8f3b7e", "[list | get_current | 模型名]"),
        examples=["/model list", "/model get_current", "/model deepseek-flash"],
        note=_i18n_t(
            "main_7d2a4e6c90",
            "为当前会话选择模型；默认跟随配置档案 / 全局配置，不影响其他会话。",
        ),
        # Switching the model changes billing and affects every conversation.
        permission="admin",
    ))

    plugin_manager = PluginManager(
        cmd_registry, tool_registry,
        hook_manager=hook_manager,
        app_config=config,
        i18n=i18n,
        mode_manager=mode_manager,
    )
    plugin_manager.ctx.debug = bool(getattr(pre_args, 'debug', False))
    plugin_manager.ctx.profile_manager = profile_manager

    log.info(i18n.t("loading_plugins"))
    # Plugins may ship ``plugins/<name>/config.schema.yaml``; generate the
    # matching ``plugins/config/<name>/config.yaml`` when it is missing so a new
    # or freshly-updated plugin is configurable without a manual copy. Existing
    # files are never touched.
    try:
        from src.config_schema import ensure_plugin_configs

        for report in ensure_plugin_configs():
            if report.get("status") == "created":
                log.info(_i18n_t("main_55423a5161", "已根据 Schema 生成插件配置: %s"), report.get("target"))
            elif report.get("status") == "error":
                log.warning(_i18n_t("main_7a63ef0d5c", "插件配置生成失败 (%s): %s"),
                            report.get("plugin"), report.get("error"))
    except Exception:
        log.exception(_i18n_t("main_bd2c7feb79", "扫描插件配置 Schema 失败（不影响启动）"))
    plugin_manager.discover("plugins")
    loaded = plugin_manager.plugins
    if loaded:
        for p in loaded:
            log.info(i18n.t("loaded_plugin", name=p.name, description=p.description))
    else:
        log.info(i18n.t("no_plugins_found"))

    # Registered after discovery so a plugin cannot accidentally shadow the
    # doorway. Only meaningful while on-demand loading is enabled; otherwise
    # the registry hides meta tools anyway.
    if tool_disclosure.get("enabled"):
        from src.tool_discovery import TOOL_LOADER_NAME, make_tool_loader

        tool_registry.register(make_tool_loader(tool_registry))
        defer = tool_disclosure.get("defer") or {}
        log.info(_i18n_t("main_2b38e744cf", "工具按需加载已启用 (%s, defer=%s, context=%s)"),
                 TOOL_LOADER_NAME, defer.get("strategy", "auto"),
                 defer.get("context_window", 32000))

    # Remote plugin hosts. Started *after* local discovery so local plugins own
    # their names first (remote proxies get a suffix on conflict). Connections
    # are asynchronous: an unreachable host never delays startup.
    remote_manager = None
    if not getattr(pre_args, 'no_remote_plugins', False):
        try:
            from src.remote import init_remote_manager, make_remote_command

            remote_manager = init_remote_manager(
                plugin_manager, getattr(config, 'remote_plugins', None))
        except Exception:
            log.exception(_i18n_t("main_44dc5314f1", "初始化远程插件失败（本地插件不受影响）"))
        if remote_manager is not None:
            plugin_manager.ctx.remote_manager = remote_manager
            cmd_registry.register(Command(
                name="remote",
                description=_i18n_t("main_2aad0b48bb", "查看/重连远程插件宿主"),
                handler=make_remote_command(remote_manager, i18n),
                aliases=["hosts"],
                usage="[reconnect|reload <host-id>]",
                examples=["/remote", "/remote reconnect gpu-box"],
                note=_i18n_t("main_84a6d964f2", "远程插件在另一台机器上运行，通过 TCP 注册到本程序。"),
                permission="admin",
            ))

    parser = argparse.ArgumentParser(
        parents=[pre_parser],
        description=i18n.t("app_description"),
    )
    parser.add_argument('--no-thinking', action='store_true',
                        help='Collapse/hide thinking process display')

    for name_or_flags, kwargs in plugin_manager.get_cli_arguments():
        parser.add_argument(*name_or_flags, **kwargs)

    args = parser.parse_args(remaining)

    # ``--qq-debug`` is a per-plugin legacy flag; treat it as global debug too so
    # the QQ adapter's verbose paths (and every other plugin's) light up.
    # ``--debug`` itself was already consumed by the pre-parser, so read it there.
    debug_on = bool(getattr(pre_args, 'debug', False) or getattr(args, 'qq_debug', False))
    if debug_on:
        configure_logging(debug=True)
    plugin_manager.ctx.debug = debug_on
    plugin_manager.ctx.cli_args = args

    hook_manager.emit('app:startup', config=config, cmd_registry=cmd_registry,
                      tool_registry=tool_registry, args=args, i18n=i18n,
                      hook_manager=hook_manager)

    if getattr(args, 'web', False) and hook_manager.has('web:start_server'):
        log.info(_i18n_t("main_844979f587", "启动 WebUI 模式 (host=%s, port=%s)"),
                 getattr(args, 'host', '0.0.0.0'), getattr(args, 'port', 8080))
        hook_manager.emit('web:start_server',
                          host=getattr(args, 'host', '0.0.0.0'),
                          port=getattr(args, 'port', 8080),
                          no_browser=getattr(args, 'no_browser', False),
                          main_client=main_client,
                          summary_client=summary_client,
                          summarizer=summarizer,
                          cmd_registry=cmd_registry,
                          tool_registry=tool_registry,
                          hook_manager=hook_manager,
                          config=config,
                          args=args,
                          i18n=i18n)
    else:
        log.info(_i18n_t("main_0b61c5b6ee", "启动 CLI 模式"))
        session = ChatSession(
            main_client, stream_processor, summarizer,
            cmd_registry, plugin_manager, tool_registry,
            hook_manager=hook_manager,
            show_thinking=not args.no_thinking,
            i18n=i18n,
            profile_manager=profile_manager,
            umo="cli:local:default",
            mode_manager=mode_manager,
        )
        session.chat_loop()

    hook_manager.emit('app:shutdown')
    plugin_manager.unload_all()
    if remote_manager is not None:
        try:
            remote_manager.stop()
        except Exception:
            log.exception(_i18n_t("main_1f07be1a22", "停止远程插件管理器失败"))
    log.info(_i18n_t("main_1f2b9a64ad", "Chiyuki Agent 已退出"))
    # 把本次运行的日志收进当天的归档包（atexit 里也会兜一次，这里是显式保证）。
    shutdown_logging()


if __name__ == "__main__":
    main()
