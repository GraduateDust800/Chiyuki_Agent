"""``file_share`` plugin — send files/images to the user in the WebUI.

The plugin runs its own small HTTP server so files have a stable download
URL. The ``send_file`` tool copies/downloads the file and returns a Markdown
link (``![](url)`` for images, ``[name](url)`` for files) that the model
pastes into its reply. The WebUI renders the link inline inside the message
bubble instead of auto-appending attachment cards at the end.

Online URLs are supported: by default they are downloaded and re-hosted so
the link does not rot; set ``proxy_urls: false`` to return the original URL
directly.

When the same tool is invoked during a QQ turn (the QQ adapter is the
prerequisite for that path), the file is pushed straight to the QQ chat
instead of returning a link. A shared delivery deduplication window prevents
``image_gen`` and ``send_file`` from pushing the same file twice.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("file_share")

import json
import mimetypes
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

from src import interaction
from src.plugin import Plugin, PluginContext
from src.tools import ToolDef
from src.commands import Command

from .config import SERVED_DIR, SCREENSHOTS_DIR, load_config
from . import store
from .server import file_url, start_server

from src.logger import get_logger

log = get_logger("file_share")

#: Tools whose output may mention a freshly written HTML artifact. The
#: ``html-artifacts`` skill ends with a helper that prints the saved path, so
#: watching shell output lets QQ deliver the page without an extra tool call.
_SHELL_TOOL_NAMES = {"execute_shell", "shell", "bash", "run_command", "terminal"}

_HTML_PATH_RE = re.compile(r"(?P<path>(?:~|/)[^\s\"'`<>|()\[\]]+?\.html?)",
                           re.IGNORECASE)

class FileSharePlugin(Plugin):
    name = "file_share"
    description = _i18n_t("file_share_0e0318ec7c", "WebUI 文件发送：独立文件服务器 + send_file 工具（支持本地文件与线上 URL）")
    help_icon = "📤"
    help_title = _i18n_t("file_share_a5e6cb1a78", "文件分享")

    def __init__(self):
        self._cfg: Dict[str, Any] = {}
        self._started = False
        self._ctx: Optional[PluginContext] = None

    # -------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        # ``default=None`` on purpose: an argparse default would silently
        # override ``server.port`` / ``server.host`` from config.yaml.
        ctx.add_cli_argument(
            '--file-share-port', type=int, default=None,
            help='File-share HTTP server port (overrides config server.port, default 8090)',
        )
        ctx.add_cli_argument(
            '--file-share-host', type=str, default=None,
            help='File-share HTTP server host (overrides config server.host, default 0.0.0.0)',
        )
        ctx.add_cli_argument(
            '--file-share-token', type=str, default=None,
            help='File-share access token (overrides config server.token)',
        )
        ctx.add_cli_argument(
            '--no-file-share', action='store_true',
            help='Disable the file-share HTTP server',
        )

        def on_startup(**kwargs):
            args = kwargs.get('args')
            self._cfg = load_config()
            if not self._cfg.get('enabled', True):
                log.warning(_i18n_t("file_share_fa0f06c359", "插件已在配置中禁用"))
                return

            if not getattr(args, 'no_file_share', False):
                server_cfg = dict(self._cfg.get('server', {}) or {})
                host = getattr(args, 'file_share_host', None) or server_cfg.get('host', '0.0.0.0')
                port = getattr(args, 'file_share_port', None) or int(server_cfg.get('port', 8090) or 8090)
                token = getattr(args, 'file_share_token', None)
                if token:
                    # Keep the token in the live config so generated download
                    # links carry it too, exactly like config server.token.
                    server_cfg['token'] = token
                    self._cfg['server'] = server_cfg
                start_server(lambda: self._cfg, host, port)
                self._started = True

            tool_registry = kwargs.get('tool_registry') or ctx.tool_registry
            self._register(tool_registry, ctx)

        ctx.hook_manager.on('app:startup', on_startup)
        # QQ cannot open a webpage, so when a shell tool prints a freshly
        # written .html path (the html-artifacts skill does exactly that) the
        # page is delivered automatically per the ``html`` config.
        ctx.hook_manager.on('tool:after_exec', self._on_tool_after_exec,
                            owner=self)
        log.info("file_share plugin loaded (WebUI file sending)")

    def on_config_reload(self, ctx: PluginContext):
        self._cfg = load_config()
        log.info(_i18n_t("file_share_26e3becfda", "配置已重载"))

    # --------------------------------------------------------------- register

    def _register(self, tool_registry: Any, ctx: PluginContext) -> None:
        tool_registry.register(ToolDef(
            name="send_file",
            description=(
                _i18n_t("file_share_ae1e4cfa03", "把一个文件发送给用户。file 可以是本地绝对路径或线上 http(s) URL。"
                "在 WebUI 中文件会自动附在你的回复末尾展示，工具只返回发送结果和文件元数据，"
                "不要在回复里再输出链接或 Markdown。"
                "在 QQ 会话中会直接发送文件并返回结果；如果是 .html/.htm 网页产物，"
                "会按配置自动截图和/或发送源文件（QQ 打不开网页，截图能让用户直接看到效果）。")
            ),
            parameters={"type": "object", "properties": {
                "file": {"type": "string", "description": _i18n_t("file_share_079bbdba32", "本地文件绝对路径或线上 URL")},
                "name": {"type": "string", "description": _i18n_t("file_share_df043afc0b", "可选的文件显示名")},
                "as_image": {"type": "boolean", "description": _i18n_t("file_share_640ac531db", "强制按图片内联展示")},
            }, "required": ["file"]},
            handler=self._tool_send_file,
        ), owner=self)

        ctx.command_registry.register(Command(
            name="share",
            description=_i18n_t("file_share_94945831e0", "生成一个文件的下载/预览链接（本地路径或 URL）"),
            handler=self._command_share,
            usage=_i18n_t("file_share_41c1475975", "<本地路径或URL> [显示名]"),
            examples=[_i18n_t("file_share_f2cfb0cfaf", "/share ~/Desktop/report.pdf 月报")],
        ), owner=self)

    # ----------------------------------------------------------------- helpers

    def _find_qq_adapter(self) -> Any:
        pm = getattr(self._ctx, 'plugin_manager', None) if self._ctx else None
        if pm is None:
            return None
        for plugin in pm.plugins:
            if getattr(plugin, 'name', '') == 'qq_adapter':
                return getattr(plugin, '_adapter', None)
        return None

    def _make_markdown(self, name: str, url: str, as_image: bool) -> str:
        label = (name or 'file').replace(']', '\\]')
        if as_image:
            return f"![{label}]({url})"
        return f"[{label}]({url})"

    def _ensure_cfg(self) -> Dict[str, Any]:
        if not self._cfg:
            self._cfg = load_config()
        return self._cfg

    # ------------------------------------------------------------------- html

    def html_options(self) -> Dict[str, Any]:
        """Normalised ``html`` config used by ``src.media_delivery``.

        QQ has no browser, so an ``.html`` artifact is optionally turned into a
        full-page PNG by headless Chromium. The mode decides what actually
        lands in the chat:

        * ``screenshot`` — only the rendered picture
        * ``file``       — only the ``.html`` document
        * ``both``       — picture first, then the document
        """
        cfg = self._ensure_cfg()
        raw = dict(cfg.get('html', {}) or {})

        mode = str(raw.get('qq_delivery', 'both') or 'both').strip().lower()
        aliases = {
            'off': 'file', 'none': 'file', 'disable': 'file',
            'disabled': 'file', 'source': 'file', 'html': 'file',
            'document': 'file', 'attach': 'file',
            'image': 'screenshot', 'png': 'screenshot', 'shot': 'screenshot',
            'screenshot_only': 'screenshot', 'screenshot-only': 'screenshot',
        }
        mode = aliases.get(mode, mode)
        if mode not in {'screenshot', 'file', 'both'}:
            mode = 'both'

        def _num(key: str, default: Any, minimum: int = 1) -> int:
            try:
                return max(minimum, int(raw.get(key, default)))
            except (TypeError, ValueError):
                return int(default)

        def _bool(key: str, default: bool = True) -> bool:
            value = raw.get(key, default)
            if isinstance(value, bool):
                return value
            if isinstance(value, str):
                return value.strip().lower() not in {
                    '', '0', 'false', 'no', 'off', 'none'}
            return bool(default if value is None else value)

        return {
            'mode': mode,
            'width': _num('screenshot_width', 1280, 320),
            'max_height': _num('screenshot_max_height', 20000, 480),
            'wait_ms': _num('screenshot_wait_ms', 500, 0),
            'timeout': _num('screenshot_timeout', 30, 1),
            'scale': _num('screenshot_scale', 1, 1),
            'auto_send': _bool('auto_send', True),
            'auto_max_age': _num('auto_max_age', 300, 0),
        }

    def screenshot_dir(self) -> Path:
        """Directory that caches rendered HTML screenshots."""
        return SCREENSHOTS_DIR

    # -------------------------------------------------------------- auto send

    def _html_paths_from_output(self, output: Any, options: Dict[str, Any]) -> list:
        """Fresh ``.html`` files mentioned in a tool's output, newest first."""
        text = str(output or "")
        if not text:
            return []
        max_age = float(options.get('auto_max_age', 300) or 300)
        now = time.time()
        found: Dict[str, Path] = {}
        for match in _HTML_PATH_RE.finditer(text):
            raw = match.group('path').rstrip('.,;:')
            try:
                path = Path(raw).expanduser()
                if not path.is_file():
                    continue
                path = path.resolve()
                if now - path.stat().st_mtime > max_age:
                    continue
            except Exception:
                continue
            found[str(path)] = path
        if not found:
            return []
        return sorted(found.values(), key=lambda p: p.stat().st_mtime,
                      reverse=True)

    def _on_tool_after_exec(self, name: Any = "", arguments: Any = None,
                            output: Any = None, **_: Any) -> None:
        """Deliver a freshly written HTML artifact to an active QQ chat."""
        try:
            if str(name or "") not in _SHELL_TOOL_NAMES:
                return
            options = self.html_options()
            if not options.get('auto_send', True):
                return
            adapter = self._find_qq_adapter()
            if adapter is None:
                return
            chat = adapter.current_chat()
            if chat is None:
                return
            paths = self._html_paths_from_output(output, options)
            if not paths:
                return
            # Only the newest artifact: a directory listing must not flood the
            # chat with every page ever built.
            path = paths[0]
            from src.media_delivery import recently_delivered, mark_delivered
            if recently_delivered(path):
                return
            from src import media_delivery

            pm = getattr(self._ctx, 'plugin_manager', None) if self._ctx else None
            media_delivery.deliver_file(
                pm, path, path.name, adapter=adapter, chat=chat,
                html_options=options)
            mark_delivered(path)
            log.info(_i18n_t("file_share_90a0e842c9", "QQ 自动投递 HTML 产物: %s"), path)
        except Exception as exc:  # pragma: no cover - never break the turn
            log.warning(_i18n_t("file_share_363f88b895", "HTML 产物自动投递失败: %s"), exc)

    def publish(self, value: str, name: str = "") -> Dict[str, Any]:
        """Host ``value`` and return ``{name, url, stored, is_image, size, mime}``.

        ``name`` is a *display* label only. The URL always points at the file
        that actually landed in ``SERVED_DIR`` (its name is sanitised, so a
        label such as ``报告（终稿）.pdf`` must never be used as the path).

        Public so other plugins (e.g. stickers) can reuse the same server.
        """
        cfg = self._ensure_cfg()
        max_bytes = int(cfg.get('max_bytes', 0) or 0)
        value = (value or '').strip()
        if not value:
            raise ValueError("empty file reference")

        if store.is_url(value):
            if cfg.get('proxy_urls', True):
                path, _ = store.download_url(
                    value, SERVED_DIR, max_bytes=max_bytes,
                    timeout=float(cfg.get('download_timeout', 30) or 30),
                )
            else:
                final_name = store.safe_name(name or store.derive_name(value))
                mime, _ = mimetypes.guess_type(final_name)
                return {
                    "name": final_name,
                    "url": value,
                    "stored": "",
                    "is_image": store.is_image(final_name, cfg),
                    "size": None,
                    "mime": mime or "",
                }
        else:
            path = store.copy_local(value, SERVED_DIR, max_bytes=max_bytes)

        # ``path.name`` is what the server can actually open; the caller's
        # ``name`` only becomes the label shown to the user.
        stored = path.name
        display = store.clean_display_name(name, stored) if name else stored
        try:
            size: Optional[int] = path.stat().st_size
        except OSError:
            size = None
        mime, _ = mimetypes.guess_type(display)
        if not mime:
            mime, _ = mimetypes.guess_type(stored)
        is_image = store.is_image(display, cfg) or store.is_image(stored, cfg)
        return {
            "name": display,
            "url": file_url(cfg, stored, size=size, mime=mime or "",
                            kind="image" if is_image else "file",
                            display_name=display,
                            # <audio>/<video> cannot play an attachment, and
                            # Safari refuses even to try.
                            inline=bool(mime) and mime.startswith(("audio/", "video/"))),
            "stored": stored,
            "is_image": is_image,
            "size": size,
            "mime": mime or "",
        }

    def markdown_for(self, value: str, name: str = "", as_image: bool = False) -> str:
        info = self.publish(value, name)
        return self._make_markdown(info["name"], info["url"], bool(as_image or info["is_image"]))

    # ------------------------------------------------------------------- tools

    def _tool_send_file(self, file: str, name: str = "", as_image: bool = False) -> str:
        # In a QQ turn, send the file directly through the QQ adapter.
        adapter = self._find_qq_adapter()
        if adapter is not None:
            try:
                chat = adapter.current_chat()
            except Exception:
                chat = None
            if chat is not None:
                from src.media_delivery import recently_delivered, mark_delivered
                # An HTML artifact cannot be "opened" in a QQ chat, so hand it
                # to the shared delivery helper which screenshots it according
                # to the ``html`` config (screenshot / file / both).
                from src.html_render import is_html_file
                if is_html_file(file):
                    if recently_delivered(file):
                        return _i18n_t("file_share_f371fb9ca5", "这张网页刚才已经自动发送过了（截图/文件已送达），无需重复发送。")
                    from src import media_delivery
                    pm = getattr(self._ctx, 'plugin_manager', None) if self._ctx else None
                    result = media_delivery.deliver_file(
                        pm, file, name, adapter=adapter, chat=chat,
                        html_options=self.html_options())
                    mark_delivered(file)
                    return result.get("text") or _i18n_t("file_share_afb62932a7", "已发送")
                if recently_delivered(file):
                    return _i18n_t("file_share_8d3e7c2a1f", "该文件刚才已经发送过了，无需重复发送。")
                ok = adapter.send_file(chat, str(file), name)
                if ok:
                    mark_delivered(file)
                return _i18n_t("file_share_f293701995", "已发送文件") if ok else _i18n_t("file_share_11e28982fb", "文件发送失败或文件不存在")

        try:
            info = self.publish(str(file), name)
        except Exception as exc:
            return _i18n_t("file_share_28310022f4", "发送文件失败: {0}", (exc))

        # WebUI / CLI: let the model place the Markdown link inside its reply so
        # the image renders inline within the bubble instead of auto-appending
        # an attachment card at the end.
        md = self._make_markdown(
            info["name"], info["url"], bool(as_image or info["is_image"]))
        return _i18n_t("file_share_0893b11918", "请把下面这行原样放进你的回复发送给用户：\n{0}", (md))

    def _command_share(self, args) -> str:
        from src.command_help import is_help_request

        if not args or is_help_request(args):
            from src.command_help import usage_for_owner

            return usage_for_owner(
                self._ctx, "share", _i18n_t("file_share_4ac3cf9017", "用法：/share <本地路径或URL> [显示名]"))
        value = args[0]
        name = args[1] if len(args) > 1 else ""
        try:
            md = self.markdown_for(value, name)
        except Exception as exc:
            return _i18n_t("file_share_5dc639c96e", "生成链接失败: {0}", (exc))
        return md
