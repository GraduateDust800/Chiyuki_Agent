"""``stickers`` plugin — recognise, review, keep, manage and send 表情包.

Design notes (mirrors MaiBot's emoji system in spirit):

* The **QQ adapter plugin is the prerequisite**. This plugin never reaches into
  the adapter's pipeline; it subscribes to the generic ``qq:media`` hook the
  adapter emits and only collects media the adapter classified as a sticker /
  animated emoji. Ordinary pictures and files are ignored, so a normal photo is
  never mistaken for a sticker.
* **Permanent recognition (永久认识)** — every sticker ever seen gets a record
  keyed by content hash with a vision-generated description + emotion tags. The
  description survives after the image file is dropped, so a re-sent sticker is
  recognised instantly without another model call.
* **Decide whether to claim (据为己有)** — an inbound sticker is first recognised
  and then audited by the vision model. Only approved stickers are marked
  ``kept`` (sendable); rejected ones keep their memory but not their bytes.
* **Capacity** — when the sendable library is full the model decides whether to
  unregister an old sticker for the newcomer.
* De-duplication is by content hash; static (png/jpg/webp) and animated
  (gif/apng) stickers are both supported.
* Sending works in both frontends: in a QQ turn it pushes the image through the
  QQ adapter; otherwise it serves the sticker over its own HTTP server and
  returns a Markdown image link for the WebUI to render.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("stickers")

import re
from typing import Any, Dict, List, Optional

from src.plugin import Plugin, PluginContext, PromptInjection
from src.tools import ToolDef
from src.commands import Command

from . import store
from .config import load_config
from .manager import StickerManager
from .server import start_server, sticker_url

from src.logger import get_logger

log = get_logger("stickers")

# Regex for inline sticker markers written by the model.
_STICKER_INLINE_RE = re.compile(r"(?i)\[Sticker:([^\]]+)\]")
# A marker that owns its whole line.  Such a marker must be removed together
# with the line break that follows it: deleting only the marker would leave the
# newline in front of it plus the one after it, i.e. an empty line right in the
# middle of a paragraph.
_STICKER_LINE_RE = re.compile(r"(?im)^[ \t]*\[Sticker:[^\]\n]+\][ \t]*(?:\r?\n)?")
# Two or more blank lines left behind where a marker was removed.
_BLANK_RUN_RE = re.compile(r"[ \t]*\n(?:[ \t]*\n)+")
# Spaces glued together mid-line by a removed marker (leading indentation, e.g.
# an indented code block inside the reply, is left alone).
_SPACE_RUN_RE = re.compile(r"(?<=\S)[ \t]{2,}(?=\S)")


def tidy_spacing(text: str) -> str:
    """Collapse the whitespace a removed marker leaves behind.

    Blank newlines at the edges are trimmed and runs of blank lines collapse to
    one paragraph break, so text that was split by a dropped marker reads as one
    continuous run instead of showing empty gaps.
    """
    if not text:
        return ""
    cleaned = _BLANK_RUN_RE.sub("\n\n", text)
    cleaned = _SPACE_RUN_RE.sub(" ", cleaned)
    return cleaned.strip()


def strip_inline_markers(text: str) -> str:
    """Remove ``[Sticker:…]`` markers and tidy the whitespace they leave.

    A dropped marker must not leave a blank gap in the reply: a marker sitting
    on its own line takes that whole line with it (no empty line is left
    behind), and any blank run it still leaves collapses to a single paragraph
    break.
    """
    if not text or not _STICKER_INLINE_RE.search(text):
        return text or ""
    cleaned = _STICKER_LINE_RE.sub("", text)
    cleaned = _STICKER_INLINE_RE.sub("", cleaned)
    return tidy_spacing(cleaned)


def inline_marker_spans(text: str) -> List[tuple]:
    """Return ``(start, end, query)`` for every ``[Sticker:…]`` marker."""
    return [
        (match.start(), match.end(), match.group(1).strip())
        for match in _STICKER_INLINE_RE.finditer(text or "")
        if match.group(1).strip()
    ]


def remove_marker_at(text: str, start: int, end: int) -> tuple:
    """Remove the single marker at ``[start, end)``.

    Returns ``(new_text, offset)`` where ``offset`` is where the marker used to
    begin in ``new_text`` (so a caller walking the string keeps its bearings).

    A marker alone on its line is dropped *with* that line's newline; a marker
    glued to surrounding text is removed in place.  Either way the caller is
    expected to tidy the result (:func:`tidy_spacing`) before sending it.
    """
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_tail = len(text) if line_end == -1 else line_end
    before = text[line_start:start]
    after = text[end:line_tail]
    if not before.strip() and not after.strip():
        cut_end = len(text) if line_end == -1 else line_end + 1
        return text[:line_start] + text[cut_end:], line_start
    return text[:start] + text[end:], start


def parse_inline_markers(text: str) -> List[Dict[str, str]]:
    """Parse ``[Sticker:关键词]`` markers into alternating text / sticker segments.

    Returns a list of dicts with keys ``type`` (``"text"`` | ``"sticker"``)
    and ``content``.  When no marker is found the result is a single text
    segment, so callers can always iterate safely.
    """
    segments: List[Dict[str, str]] = []
    last_end = 0
    for match in _STICKER_INLINE_RE.finditer(text or ""):
        start, end = match.span()
        if start > last_end:
            segments.append({"type": "text", "content": text[last_end:start]})
        query = match.group(1).strip()
        if query:
            segments.append({"type": "sticker", "content": query})
        last_end = end
    if last_end < len(text or ""):
        segments.append({"type": "text", "content": text[last_end:]})
    if not segments:
        segments.append({"type": "text", "content": text or ""})
    return segments


class StickersPlugin(Plugin):
    name = "stickers"
    description = _i18n_t("stickers_0ad945414e", "表情包系统：识别并永久记住表情，审核收藏（据为己有）后管理并发送")
    help_icon = "🧸"
    help_title = _i18n_t("stickers_54c08d6f33", "表情包")

    def __init__(self):
        self._cfg: Dict[str, Any] = {}
        self._ctx: Optional[PluginContext] = None
        self._manager: Optional[StickerManager] = None
        self._vision: Any = None
        self._server_up: bool = False

    # -------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        # ``default=None`` on purpose: an argparse default would silently
        # override ``server.port`` / ``server.host`` from config.yaml.
        ctx.add_cli_argument(
            '--stickers-port', type=int, default=None,
            help='Sticker management server port (overrides config server.port, default 8091)',
        )
        ctx.add_cli_argument(
            '--stickers-host', type=str, default=None,
            help='Sticker management server host (overrides config server.host, default 0.0.0.0)',
        )
        ctx.add_cli_argument(
            '--stickers-token', type=str, default=None,
            help='Sticker management access token (overrides config server.token)',
        )
        ctx.add_cli_argument(
            '--no-stickers-web', action='store_true',
            help='Disable the sticker management WebUI',
        )

        # Ordering-independent: the QQ adapter emits this hook whenever it sees
        # inbound media, regardless of which plugin loaded first.
        ctx.hook_manager.on('qq:media', self._on_qq_media)

        # Teach opt-in chat modes how to use inline sticker markers.
        ctx.hook_manager.on('message:prompt_injections', self._on_prompt_injection,
                            owner=self)

        def on_startup(**kwargs):
            args = kwargs.get('args')
            self._cfg = load_config()
            if not self._cfg.get('enabled', True):
                log.warning(_i18n_t("stickers_fa0f06c359", "插件已在配置中禁用"))
                return

            app_config = kwargs.get('config')
            if app_config is not None:
                try:
                    from src.vision import build_vision_client
                    self._vision = build_vision_client(
                        app_config, hook_manager=ctx.hook_manager)
                except Exception:
                    self._vision = None
                # Default the eviction prompt's bot name to the character name.
                try:
                    nickname = getattr(app_config.main_model, 'character_id', '') or ''
                    replace_cfg = (self._cfg.get('auto_steal', {}) or {}).get('replace', {}) or {}
                    if nickname and not str(replace_cfg.get('nickname') or '').strip():
                        replace_cfg['nickname'] = nickname
                except Exception:
                    pass

            self._manager = StickerManager(self._cfg, vision=self._vision)

            if not getattr(args, 'no_stickers_web', False):
                server_cfg = dict(self._cfg.get('server', {}) or {})
                host = getattr(args, 'stickers_host', None) or server_cfg.get('host', '0.0.0.0')
                port = getattr(args, 'stickers_port', None) or int(server_cfg.get('port', 8091) or 8091)
                token = getattr(args, 'stickers_token', None)
                if token:
                    server_cfg['token'] = token
                    self._cfg['server'] = server_cfg
                self._server_up = start_server(lambda: self._cfg, host, port)

            tool_registry = kwargs.get('tool_registry') or ctx.tool_registry
            self._register(tool_registry, ctx)

        ctx.hook_manager.on('app:startup', on_startup)
        log.info(_i18n_t("stickers_1d1fe355a0", "stickers plugin loaded (表情包：识别 / 审核收藏 / 发送)"))

    def on_unload(self, ctx: PluginContext):
        if self._manager is not None:
            self._manager.shutdown()
            self._manager = None

    def on_config_reload(self, ctx: PluginContext):
        self._cfg = load_config()
        if self._manager is not None:
            self._manager.reload(self._cfg)
        log.info(_i18n_t("stickers_26e3becfda", "配置已重载"))

    # ------------------------------------------------------------------ hooks

    def _on_qq_media(self, media: Optional[Dict[str, Any]] = None, **_: Any) -> None:
        if self._manager is not None:
            self._manager.on_media(media)

    def _on_prompt_injection(self, target: str = "", **_kwargs) -> Optional[PromptInjection]:
        """Conversation guidance for modes that opt into plugin prompts."""
        if target != "user":
            return None
        return PromptInjection(
            tag="sticker_inline",
            content=_i18n_t(
                "stickers_bb0327aa0b",
                "## 表情包快捷发送\n"
                "除了使用 sticker_send 工具外，你还可以直接在回复中插入 ``[Sticker:关键词]`` 来发送表情包。\n"
                "- 示例：``[Sticker:开心]`` 会自动从表情包库中找一张描述/情绪匹配的表情发送\n"
                "- 只有真的匹配到才会发；匹配不到就把这个标记整个去掉，不会随机发别的表情\n"
                "- 标记请放在段末或单独一行，不要插在一句话中间\n"
                "- 一条回复最多带 2~3 个标记；每多一个标记就会多一条消息，堆太多会刷屏"
            ),
            target="user",
            position="after",
            priority=80,
        )

    # --------------------------------------------------------------- register

    def _register(self, tool_registry: Any, ctx: PluginContext) -> None:
        if not self._cfg.get('tools', True):
            return

        tool_registry.register(ToolDef(
            name="sticker_send",
            description=(
                _i18n_t("stickers_3a3ef134e6", "从表情包库里挑一张表情发出去。可选 query 按描述/情绪/名称检索，"
                "或直接给 id。QQ 会话中会直接发送；在其他前端会返回一段 Markdown，"
                "你必须把该 Markdown 原样放进回复里。")
            ),
            parameters={"type": "object", "properties": {
                "query": {"type": "string", "description": _i18n_t("stickers_984190e6d5", "检索关键词（情绪/描述），可留空随机")},
                "id": {"type": "string", "description": _i18n_t("stickers_4c83aa7067", "指定表情 id，可留空")},
            }},
            handler=self._tool_send,
        ), owner=self)

        tool_registry.register(ToolDef(
            name="sticker_steal",
            description=(
                _i18n_t("stickers_1a903f4ae8", "把一张图片收藏进表情包库（据为己有、偷表情）。ref 支持网络 URL、"
                "本地路径、file:// 或 base64://。这是显式收藏，会跳过自动审核；"
                "普通图片不会被自动收集，需要时用这个工具。")
            ),
            parameters={"type": "object", "properties": {
                "ref": {"type": "string", "description": _i18n_t("stickers_0c71c3633b", "图片 URL 或本地路径")},
                "name": {"type": "string", "description": _i18n_t("stickers_e658943b1e", "可选名称")},
            }, "required": ["ref"]},
            handler=self._tool_steal,
        ), owner=self)

        tool_registry.register(ToolDef(
            name="sticker_list",
            description=_i18n_t("stickers_2de8f7ae1e", "列出表情包库里已收藏的表情（可按关键词过滤）。"),
            parameters={"type": "object", "properties": {
                "query": {"type": "string", "description": _i18n_t("stickers_79593dfbd3", "过滤关键词，可留空")},
                "limit": {"type": "integer", "description": _i18n_t("stickers_3a028043a4", "最多返回条数，默认 20")},
            }},
            handler=self._tool_list,
        ), owner=self)

        tool_registry.register(ToolDef(
            name="sticker_recognize",
            description=(
                _i18n_t("stickers_0b7f13ab65", "识别一张表情：返回它是否见过、描述与情绪标签、是否已收藏。"
                "ref 支持网络 URL、本地路径、file:// 或 base64://。"
                "没见过的表情会被视觉模型识别并永久记住（但不收藏）。")
            ),
            parameters={"type": "object", "properties": {
                "ref": {"type": "string", "description": _i18n_t("stickers_0c71c3633b", "图片 URL 或本地路径")},
            }, "required": ["ref"]},
            handler=self._tool_recognize,
        ), owner=self)

        tool_registry.register(ToolDef(
            name="sticker_forget",
            description=(
                _i18n_t("stickers_2a054c1737", "取消收藏一个表情（忘记它但保留识别记忆，之后仍认得）。"
                "参数 id。")
            ),
            parameters={"type": "object", "properties": {
                "id": {"type": "string", "description": _i18n_t("stickers_1b5ee6f349", "要取消收藏的表情 id")},
            }, "required": ["id"]},
            handler=self._tool_forget,
        ), owner=self)

        ctx.command_registry.register(Command(
            name="stickers",
            description=_i18n_t("stickers_ac6e02e44a", "列出已收藏的表情包（可带关键词）"),
            handler=lambda args: self._command_list(args),
            usage=_i18n_t("stickers_4b1b3e395d", "[关键词]"),
            examples=[_i18n_t("stickers_8b0ad104df", "/stickers 猫")],
        ), owner=self)
        ctx.command_registry.register(Command(
            name="sticker_forget",
            description=_i18n_t("stickers_0e35e6f501", "取消收藏一个表情（保留识别记忆）"),
            handler=lambda args: self._command_forget(args),
            usage="<id>",
        ), owner=self)
        ctx.command_registry.register(Command(
            name="sticker_del",
            description=_i18n_t("stickers_d3dd015655", "彻底删除一个表情（连同识别记忆）"),
            handler=lambda args: self._command_del(args),
            usage="<id>",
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

    def _ensure_cfg(self) -> Dict[str, Any]:
        if not self._cfg:
            self._cfg = load_config()
        return self._cfg

    def _describe(self, record: Dict[str, Any]) -> str:
        desc = str(record.get('description') or '').strip()
        emotions = ", ".join(str(e) for e in record.get('emotions') or [])
        if desc and emotions:
            return f"{desc}（{emotions}）"
        return desc or emotions or record.get('id', '')

    def _send(self, record: Dict[str, Any]) -> str:
        """Send the sticker in the active frontend, returning a user-facing result."""
        path = store.local_path(record)
        if path is None:
            return _i18n_t("stickers_d75bd5ac1f", "表情包文件丢失，已跳过")

        cfg = self._ensure_cfg()
        adapter = self._find_qq_adapter()
        if adapter is not None:
            chat = adapter.current_chat()
            if chat is not None:
                # Prefer the plugin's own HTTP URL: the OneBot client downloads the
                # sticker itself instead of reading a local path it may not share.
                source = sticker_url(cfg, record) if self._server_up else str(path)
                if adapter.send_sticker(chat, source):
                    store.mark_used(record['id'])
                    return _i18n_t("stickers_afc720b2a6", "已发送表情包：{0}", (self._describe(record)))
                return _i18n_t("stickers_9f12abc565", "表情包发送失败")

        url = sticker_url(cfg, record)
        label = (str(record.get('name') or record.get('id') or 'sticker')).replace(']', '\\]')
        md = f"![{label}]({url})"
        store.mark_used(record['id'])
        return _i18n_t("stickers_0893b11918", "请把下面这行原样放进你的回复发送给用户：\n{0}", (md))

    # ------------------------------------------------------------------- tools

    def _tool_send(self, query: str = "", id: str = "") -> str:
        record = store.pick(query=query, item_id=id)
        if record is None:
            return _i18n_t("stickers_782e83ad44", "表情包库是空的，先发一张表情让我偷一下，或使用 sticker_steal 收藏。")
        return self._send(record)

    def _tool_steal(self, ref: str, name: str = "") -> str:
        manager = self._manager or StickerManager(self._ensure_cfg(), vision=self._vision)
        try:
            result = manager.steal(str(ref), source="manual", name=name, describe=True, auto=False)
        except Exception as exc:
            return _i18n_t("stickers_6caa42465b", "收藏失败: {0}", (exc))
        status = result.get("status")
        if status in ("added", "duplicate"):
            return _i18n_t("stickers_47509f5065", "已收藏表情包：{0}", (self._describe(result.get('record') or {})))
        return _i18n_t("stickers_79517c592e", "收藏失败：不是受支持的图片格式或超出大小限制")

    def _tool_list(self, query: str = "", limit: int = 20) -> str:
        records = store.find(query, int(limit) if limit else 20, kept_only=True)
        if not records:
            return _i18n_t("stickers_b9b5efec85", "表情包库为空（或没有匹配项）")
        lines = [_i18n_t("stickers_4a90c4c480", "已收藏 {0} 张（共认识 {1} 张），匹配 {2} 张：", (store.count_kept()), (store.count()), (len(records)))]
        for rec in records:
            lines.append(_i18n_t("stickers_02aa3a8cee", "- {0}  {1}  [{2}次]", (rec.get('id')), (self._describe(rec)), (rec.get('use_count', 0))))
        return "\n".join(lines)

    def _tool_recognize(self, ref: str) -> str:
        manager = self._manager or StickerManager(self._ensure_cfg(), vision=self._vision)
        try:
            result = manager.recognize(str(ref))
        except Exception as exc:
            return _i18n_t("stickers_de6c5ce0f6", "识别失败: {0}", (exc))
        if result.get("error"):
            return _i18n_t("stickers_de6c5ce0f6", "识别失败: {0}", (result['error']))
        record = result.get("record")
        if record is None:
            return _i18n_t("stickers_dc300505f8", "这张表情没见过，也没能识别（可能缺少视觉模型）。")
        state = _i18n_t("stickers_2d2cdabf29", "已收藏") if result.get("kept") else _i18n_t("stickers_57437f2956", "仅认识（未收藏）")
        return f"{'见过' if result.get('known') else '第一次见，已记住'}，{state}：{self._describe(record)}"

    def _tool_forget(self, id: str) -> str:
        if not store.forget((id or "").strip()):
            return _i18n_t("stickers_82acac5cfd", "未找到该表情")
        return _i18n_t("stickers_0fd6cb0d8f", "已取消收藏（识别记忆保留，之后仍认得它）")

    # ---------------------------------------------------------------- commands

    def _command_list(self, args: List[str]) -> str:
        query = " ".join(args).strip()
        return self._tool_list(query=query, limit=50)

    def _usage(self, name: str) -> str:
        from src.command_help import usage_for_owner

        return usage_for_owner(self._ctx, name, _i18n_t("stickers_ea86b067d2", "用法：/{0} <id>", (name)))

    def _command_forget(self, args: List[str]) -> str:
        if not args:
            return self._usage("sticker_forget")
        return self._tool_forget(args[0].strip())

    def _command_del(self, args: List[str]) -> str:
        if not args:
            return self._usage("sticker_del")
        return _i18n_t("stickers_14bcbb0d74", "已删除（连同识别记忆）") if store.delete(args[0].strip()) else _i18n_t("stickers_82acac5cfd", "未找到该表情")
