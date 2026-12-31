"""QQ adapter plugin (OneBot v11).

Start Chiyuki with ``--qq`` to bring up the adapter. It runs alongside the
CLI/web modes, so you can chat in the terminal and on QQ at the same time.
Connection and behaviour are configured in
``plugins/config/qq_adapter/config.yaml``.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

from src.plugin import Plugin, PluginContext
from src.i18n import get_i18n
from src.logger import get_logger

from .i18n import configure as configure_i18n, tr

log = get_logger("qq_adapter")


class QQAdapterPlugin(Plugin):
    name = "qq_adapter"
    description = ("QQ adapter via OneBot v11 (NapCat / LLOneBot / Lagrange): "
                   "planner-gated replies with full tool access")

    def __init__(self):
        self._adapter = None
        self._startup_kwargs: dict = {}
        self._panel_thread = None

    @property
    def adapter(self):
        """The running ``QQAdapter``, or ``None`` when ``--qq`` is not enabled."""
        return self._adapter

    def on_load(self, ctx: PluginContext):
        ctx.add_cli_argument(
            '--qq', action='store_true',
            help='Enable the QQ adapter (OneBot v11, see plugins/config/qq_adapter/config.yaml)',
        )
        ctx.add_cli_argument(
            '--qq-debug', action='store_true',
            help='Log all raw OneBot events for the QQ adapter (also enables global --debug)',
        )
        ctx.add_cli_argument(
            '--qq-only', action='store_true',
            help='Headless: keep only the QQ adapter running (skip the terminal chat loop)',
        )
        ctx.add_cli_argument(
            '--no-qq-panel', action='store_true',
            help='Do not start the QQ control panel HTTP server',
        )
        ctx.add_cli_argument(
            '--qq-panel-port', type=int, default=6701,
            help='QQ control panel port (default: 6701)',
        )
        ctx.add_cli_argument(
            '--qq-panel-host', type=str, default='127.0.0.1',
            help='QQ control panel bind host (default: 127.0.0.1)',
        )

        def on_startup(**kwargs):
            args = kwargs.get('args')
            if not getattr(args, 'qq', False):
                return
            self._start_adapter(ctx, kwargs)

        def on_shutdown(**kwargs):
            if self._adapter is not None:
                try:
                    self._adapter.stop()
                except Exception:
                    pass

        def on_before_loop(**kwargs):
            # In --qq-only mode the terminal chat loop would block on stdin.
            # Since --web already bypasses the loop, this path is for plain
            # headless deployments: park the CLI thread and let the adapter run.
            if not getattr(ctx.cli_args, 'qq', False):
                return
            if not getattr(ctx.cli_args, 'qq_only', False):
                return
            import time
            log.info(_i18n_t("qq_adapter_e444e7e22b", "--qq-only: 仅运行 QQ 适配器，Ctrl+C 退出"))
            try:
                while True:
                    time.sleep(3600)
            except (KeyboardInterrupt, SystemExit):
                pass

        def on_prompt_injection(target: str = "", **_kwargs):
            # Conversation guidance for opt-in modes (the 「日常」 mode enables
            # ``guidance_injections``). Only the system target is produced: the
            # QQ user message already carries these hints.
            if target != "system" or self._adapter is None:
                return None
            return self._adapter.prompt_guidance()

        ctx.hook_manager.on('app:startup', on_startup)
        ctx.hook_manager.on('app:shutdown', on_shutdown)
        ctx.hook_manager.on('chat:before_loop', on_before_loop)
        ctx.hook_manager.on('message:prompt_injections', on_prompt_injection,
                            owner=self)

        # Admin commands that drive this adapter's own configuration.
        # Registered unconditionally (they exist even in CLI/WebUI runs), and
        # they answer "adapter not started" when ``--qq`` was not passed.
        from .commands import register_commands

        configure_i18n(getattr(ctx.i18n, 'language', 'zh-CN'))
        register_commands(ctx, self)
        log.info("QQ adapter plugin loaded (use --qq to start)")

    def on_config_reload(self, ctx: PluginContext):
        if self._adapter is None:
            return
        try:
            self._adapter.stop()
        except Exception:
            pass
        self._adapter = None
        self._start_adapter(ctx, self._startup_kwargs)
        log.info(_i18n_t("qq_adapter_26e3becfda", "配置已重载"))

    def _start_adapter(self, ctx: PluginContext, kwargs: dict):
        self._startup_kwargs = kwargs
        from src.models import MainModelClient, SummaryModelClient
        from src.summarizer import ThinkingSummarizer

        from .config import load_config
        from .session import QQSessionManager
        from .adapter import QQAdapter
        from .decider import build_decider
        from .segmenter import build_segmenter
        from .workspace import configure as configure_workspaces

        # Resolve the language before loading the config: the config defaults
        # carry translated intermediate-message templates.
        i18n = kwargs.get('i18n', ctx.i18n)
        configure_i18n(
            getattr(i18n, 'language', 'zh-CN') if i18n else 'zh-CN')

        config = load_config()
        log.debug("qq_adapter config: %s", config)

        # Every group / private chat gets its own workspace directory (see
        # ``workspace.py``). This also feeds ``context_compactor`` so workspace
        # digests are cached per chat instead of for the whole project.
        workspace_store = configure_workspaces(config)

        plugin_i18n = get_i18n(
            language=getattr(i18n, 'language', 'zh-CN') if i18n else 'zh-CN',
            plugin_name="qq_adapter",
        )

        main_client = MainModelClient(ctx.app_config.main_model)
        summary_client = SummaryModelClient(ctx.app_config.summary_model)
        summarizer = ThinkingSummarizer(
            summary_client,
            language=getattr(ctx.app_config, 'language', 'en') or 'en',
        )

        manager = QQSessionManager(
            main_client=main_client,
            summarizer=summarizer,
            cmd_registry=kwargs.get('cmd_registry', ctx.command_registry),
            tool_registry=kwargs.get('tool_registry', ctx.tool_registry),
            hook_manager=kwargs.get('hook_manager', ctx.hook_manager),
            plugin_manager=ctx.plugin_manager,
            i18n=plugin_i18n,
            workspace_root=None,
            thinking_summarize=bool(getattr(ctx.app_config, 'thinking_summarize', True)),
            profile_manager=getattr(ctx, 'profile_manager', None),
            mode_manager=getattr(ctx, 'mode_manager', None),
            workspace_store=workspace_store,
        )

        main = ctx.app_config.main_model
        persona = getattr(main, "system_prompt", "") or ""
        character_id = str(getattr(main, "character_id", "") or "")
        # The global nickname is what the base decider's ``{bot_name}`` resolves
        # to; a profile that sets ``bot_name`` gets its own decider.
        bot_nickname = str(((config.get("bot") or {}).get("nickname")) or "")
        decider = build_decider(config.get("decision", {}), ctx.app_config, persona=persona,
                                character_id=character_id, bot_name=bot_nickname)
        segment_cfg = (config.get("reply", {}) or {}).get("segmentation", {}) or {}
        segmenter = build_segmenter(segment_cfg.get("smart", {}) or {}, ctx.app_config)

        from src.vision import build_vision_client, main_supports_vision
        vision = build_vision_client(
            ctx.app_config,
            hook_manager=kwargs.get('hook_manager', ctx.hook_manager),
            platform="qq")
        supports_vision = main_supports_vision(ctx.app_config)

        adapter = QQAdapter(config, manager, i18n=plugin_i18n, decider=decider, persona=persona,
                            vision=vision, main_supports_vision=supports_vision,
                            segmenter=segmenter,
                            hook_manager=kwargs.get('hook_manager', ctx.hook_manager),
                            app_config=ctx.app_config, character_id=character_id)
        adapter.register_tools(kwargs.get('tool_registry', ctx.tool_registry))

        if getattr(ctx.cli_args, 'qq_debug', False):
            adapter.config.setdefault('debug', {})['log_events'] = True

        try:
            adapter.start()
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_4cc2c05280", "启动失败: {0}", (exc)))
            return

        self._adapter = adapter
        mode = config.get('connection', {}).get('mode', 'forward')
        target = config.get('connection', {}).get('url') if mode == 'forward' else (
            f"{config.get('connection', {}).get('listen_host')}:"
            f"{config.get('connection', {}).get('listen_port')}"
        )
        log.info(f"{tr('qq_started', 'QQ 适配器已启动。')} (mode={mode}, {target})")

        self._maybe_start_panel(ctx)

    def _maybe_start_panel(self, ctx: PluginContext) -> None:
        if self._panel_thread is not None:
            thread = getattr(self._panel_thread, "thread", None)
            if thread is None or thread.is_alive():
                return
            # 上一次绑定失败（例如端口仍被旧实例占用）→ 这里重试。
            self._panel_thread = None
        if getattr(ctx.cli_args, 'no_qq_panel', False):
            return
        try:
            from .panel import create_panel
            self._panel_thread = create_panel(
                lambda: self._adapter,
                plugin_manager=ctx.plugin_manager,
                host=getattr(ctx.cli_args, 'qq_panel_host', '127.0.0.1'),
                port=getattr(ctx.cli_args, 'qq_panel_port', 6701),
                locked_plugins=['qq_adapter'],
            )
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_86736f39d3", "面板启动异常: {0}", (exc)))

    def on_unload(self, ctx: PluginContext):
        panel = self._panel_thread
        self._panel_thread = None
        if panel is not None:
            try:
                panel.stop()
            except Exception:
                pass
        if self._adapter is not None:
            try:
                self._adapter.stop()
            except Exception:
                pass
            self._adapter = None
            log.info(f"Unloaded plugin: {self.name}")
