from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("web_ui")

from src.plugin import Plugin, PluginContext, PromptInjection
from src.session_context import get_active_session
from src.i18n import get_i18n

from src.logger import get_logger
import time

log = get_logger("web_ui")


class WebUIPlugin(Plugin):
    name = "web_ui"
    description = "Modern WebUI with persistent sessions and auto-naming"

    def __init__(self):
        # Reported by the ``system_status`` plugin through ``status()``. Kept
        # here (not in the server) so it is readable even before the socket is
        # bound, and so a bind failure shows up instead of looking "running".
        self._status: dict = {
            "running": False,
            "host": "",
            "port": None,
            "auth_enabled": None,
            "started_at": None,
            "error": "",
        }

    def status(self) -> dict:
        """Snapshot used by ``/status`` and the system-status report."""
        return dict(self._status)

    def _prompt_guidance(self, *, target: str = "", **_kwargs):
        """Conversation guidance for opt-in chat modes (daily / companion).

        ``message:prompt_injections`` is only emitted when the active mode sets
        ``guidance_injections=True``, so Build/Plan and other task modes never
        receive this. Restricting it to WebUI sessions keeps the same guidance
        out of QQ/CLI turns that share the process.
        """
        if target != "system" or not self._status.get("running"):
            return None
        session = get_active_session()
        umo = str(getattr(session, "umo", "") or "")
        if not umo.startswith("web:"):
            return None
        return PromptInjection(
            tag="web_ui_guidance",
            content=_i18n_t(
                "web_ui_split_bubbles",
                "WebUI 聊天中，如果你想一次回复分成多条气泡发送，可以在断点单独一行写 [SPLIT]（该行只写标志，不要加别的字），显示前会移除标志。一般 1~3 段即可；普通回复不要写。",
            ),
            target="system",
            position="after",
            priority=60,
        )

    def on_load(self, ctx: PluginContext):
        ctx.add_cli_argument(
            '--web', action='store_true',
            help='Start WebUI server (browser access)',
        )
        ctx.add_cli_argument(
            '--port', type=int, default=8080,
            help='WebUI server port (default: 8080)',
        )
        ctx.add_cli_argument(
            '--host', type=str, default='0.0.0.0',
            help='WebUI server host (default: 0.0.0.0)',
        )
        ctx.add_cli_argument(
            '--no-browser', action='store_true',
            help='Do not auto-open browser in web mode',
        )
        ctx.add_cli_argument(
            '--no-web-auth', action='store_true',
            help='Disable WebUI accounts (single-user mode, no login required)',
        )

        def start_web_server(**kwargs):
            from .session_manager import SessionManager
            from .server import create_server
            from . import settings as settings_api

            # Get language from config or i18n
            i18n = kwargs.get('i18n', ctx.i18n)
            web_i18n = get_i18n(
                language=i18n.language if i18n else "en",
                plugin_name="web_ui",
            )

            session_manager = SessionManager()
            summary_client = kwargs.get('summary_client')
            app_config_for_flags = kwargs.get('config')
            self._session_manager = session_manager
            session_manager.configure(
                main_client=kwargs['main_client'],
                summarizer=kwargs['summarizer'],
                cmd_registry=kwargs['cmd_registry'],
                tool_registry=kwargs['tool_registry'],
                hook_manager=kwargs['hook_manager'],
                summary_client=summary_client,
                thinking_summarize=bool(
                    getattr(app_config_for_flags, 'thinking_summarize', True)
                ),
                plugin_manager=ctx.plugin_manager,
                profile_manager=getattr(ctx, 'profile_manager', None),
                mode_manager=getattr(ctx, 'mode_manager', None),
            )

            app_config = kwargs.get('config')
            vision = None
            supports_vision = False
            if app_config is not None:
                from src.vision import build_vision_client, main_supports_vision
                vision = build_vision_client(
                    app_config, hook_manager=kwargs.get('hook_manager'),
                    platform="web")
                supports_vision = main_supports_vision(app_config)

            # ``--no-web-auth`` wins over the config file: it restores the old
            # single-user behaviour for a trusted / isolated host. Otherwise
            # ``auth.enabled`` in the config decides (also documented as the
            # equivalent switch).
            from . import auth as web_auth
            auth_config = settings_api.get_auth_config()
            auth_enabled = web_auth.resolve_enabled(
                bool(kwargs.get('no_web_auth')), auth_config)

            host = kwargs.get('host', '0.0.0.0')
            port = kwargs.get('port', 8080)
            self._status.update(
                running=True, host=str(host), port=port,
                auth_enabled=bool(auth_enabled),
                started_at=time.time(), error="",
            )
            try:
                create_server(
                    session_manager,
                    host=host,
                    port=port,
                    no_browser=kwargs.get('no_browser', False),
                    i18n=web_i18n,
                    plugin_manager=ctx.plugin_manager,
                    vision=vision,
                    main_supports_vision=supports_vision,
                    auth_config=auth_config,
                    auth_enabled=auth_enabled,
                )
            except Exception as exc:
                self._status.update(running=False, error=str(exc))
                log.exception(_i18n_t("web_ui_7d78568ae4", "WebUI 服务启动失败: %s"), exc)
                raise
            finally:
                # ``create_server`` blocks in uvicorn; reaching here means the
                # server stopped (shutdown or failure).
                self._status["running"] = False
        ctx.hook_manager.on('web:start_server', start_web_server)
        ctx.hook_manager.on('message:prompt_injections', self._prompt_guidance,
                            owner=self)
        log.info(f"WebUI plugin registered (use --web to start)")
