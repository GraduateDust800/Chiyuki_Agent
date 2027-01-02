"""``tts`` — 语音合成：把回复朗读出来发成语音。

独立插件：只加插件、不动核心。

* 触发：``tts_speak`` 工具 / ``/tts`` 命令 / 可选「每条回复自动朗读」（QQ）；
* 文本：LLM 改写为指定语言（默认日语）的朗读稿，或直接朗读去掉 Markdown 的回复；
* 服务商：DeepSeek 原生 TTS → StepFun（含音色克隆）→ OpenAI → OpenAI 兼容
  → GPT-SoVITS → 本地（HTTP 或命令），按配置顺序自动降级；
* 投递：QQ 发语音条（SILK），其他前端由本插件自己的小型服务器提供播放链接
  （独立于 file_share，朗读文件不会混进共享文件列表）。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("tts")

import base64
import contextvars
import hashlib
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.plugin import Plugin, PluginContext
from src.tools import ToolDef
from src.commands import Command
from src.logger import get_logger

log = get_logger("tts")

# Set while a turn already sent a voice message through the tool, so the
# automatic trigger does not read its own "已发送" confirmation aloud.
_SPOKEN = contextvars.ContextVar("tts_spoken", default=False)
# Effective persona snapshot travelling with a TTS job (works across
# worker threads that re-bind the ContextVar before iterating/speaking).
_PERSONA_CONTEXT: contextvars.ContextVar[Optional[Dict[str, Any]]] = \
    contextvars.ContextVar("tts_persona", default=None)

# Emitted by the QQ adapter once a reply has been *completely* delivered (every
# text bubble is gone).  The automatic voice waits for it instead of using a
# fixed delay: ``message:after`` fires while the reply is still being sent, so a
# timer can only guess, and guessing wrong puts the voice between two bubbles.
REPLY_SENT_HOOK = "qq:reply_sent"

# The QQ adapter's "say nothing" sentinel: a turn whose whole answer is this
# string is never sent to the chat, so it must never be read aloud either.
_NO_REPLY_SENTINEL = "[NO_REPLY]"


class TTSSendError(RuntimeError):
    """A part was synthesized but could not be delivered."""


class TTSPlugin(Plugin):
    name = "tts"
    description = _i18n_t("tts_dc3e43aa17", "语音合成：把回复朗读成语音（DeepSeek / StepFun / OpenAI / 兼容 / 本地）")
    help_icon = "🔊"
    help_title = _i18n_t("tts_b3496ecc82", "语音合成")

    def __init__(self):
        self._ctx: Optional[PluginContext] = None
        self._config: Dict[str, Any] = {}
        self._config_mtime: float = -1.0
        self._paths: Dict[str, Path] = {}
        self._auto_override: Optional[bool] = None
        self._lock = threading.RLock()
        # Reply text -> spoken segments.  The WebUI speaker button is clicked
        # repeatedly on the same message; without this every click would pay
        # for another LLM rewrite before even reaching the audio cache.
        self._script_cache: Dict[str, List[str]] = {}
        # WebUI streaming sessions: token -> {items, done, error, cancel, ...}.
        # A browser click cannot keep an HTTP response open through the generic
        # plugin bridge, so the worker publishes into this dict and the page
        # polls it: part 1 is playable while part 2 is still being synthesized.
        self._web_sessions: Dict[str, Dict[str, Any]] = {}
        # Auto-speech waiting for the reply text to finish: chat key ->
        # {"chat", "text", "timer"}.  A turn's ``message:after`` only *queues*
        # the job; the QQ adapter's ``qq:reply_sent`` releases it, so the voice
        # always arrives after the last text bubble.
        self._pending_auto: Dict[str, Dict[str, Any]] = {}
        # Self-hosted control panel (provider settings / GPT-SoVITS console).
        self._panel_thread: Optional[Any] = None
        self._panel_bind: Optional[tuple] = None
        # Playback server for the WebUI speaker (``plugins/tts/media.py``).
        # Audio links never go through ``file_share`` unless that server is
        # unavailable and ``media.fallback_file_share`` allows it.
        self._media_thread: Optional[Any] = None
        self._media_bind: Optional[tuple] = None

    # ------------------------------------------------------------------ setup

    def on_load(self, ctx: PluginContext) -> None:
        self._ctx = ctx
        add_arg = getattr(ctx, "add_cli_argument", None)
        if callable(add_arg):
            add_arg('--no-tts-panel', action='store_true',
                    help='Do not start the TTS control panel HTTP server')
            add_arg('--tts-panel-port', type=int, default=None,
                    help='TTS control panel port (default: 6702)')
            add_arg('--tts-panel-host', type=str, default=None,
                    help='TTS control panel bind host (default: 127.0.0.1)')
            add_arg('--no-tts-media', action='store_true',
                    help='Do not start the TTS audio playback server')
            add_arg('--tts-media-port', type=int, default=None,
                    help='TTS audio playback port (default: 6703)')
            add_arg('--tts-media-host', type=str, default=None,
                    help='TTS audio playback bind host (default: 0.0.0.0)')
        ctx.hook_manager.on("app:startup", self._on_startup, owner=self)
        ctx.hook_manager.on("message:after", self._on_message_after, owner=self)
        ctx.hook_manager.on(REPLY_SENT_HOOK, self._on_reply_sent, owner=self)
        self._register_tools(ctx)
        self._register_commands(ctx)
        self._ensure_config()
        # Tests build a fake context without ``cli_args``; a real runtime always
        # has one, so this also covers "enabled from the WebUI after startup".
        if getattr(ctx, "cli_args", None) is not None:
            self._maybe_start_panel()
            self._maybe_start_media()
        log.info(_i18n_t("tts_e41a6f9baf", "TTS plugin loaded (语音合成：%s)"),
                 " / ".join(self._provider_order()))

    def _on_startup(self, **_kwargs) -> None:
        self._ensure_config()
        self._maybe_start_panel()
        self._maybe_start_media()

    def _maybe_start_panel(self) -> None:
        ctx = self._ctx
        if ctx is None:
            return
        args = getattr(ctx, "cli_args", None)
        panel_cfg = self._ensure_config().get("panel") or {}
        disabled = (bool(getattr(args, "no_tts_panel", False))
                    or not bool(panel_cfg.get("enabled", True)))
        if disabled:
            self._stop_panel()
            return
        host = (str(getattr(args, "tts_panel_host", "") or "")
                or str(panel_cfg.get("host") or "127.0.0.1"))
        try:
            port = int(getattr(args, "tts_panel_port", None)
                       or panel_cfg.get("port") or 6702)
        except (TypeError, ValueError):
            port = 6702
        if self._panel_thread is not None:
            thread = getattr(self._panel_thread, "thread", None)
            alive = thread is not None and thread.is_alive()
            if alive and getattr(self, "_panel_bind", None) == (host, port):
                return
            # Port/host changed (or the old thread died): rebind.
            self._stop_panel()
        try:
            from .panel import create_panel

            self._panel_thread = create_panel(
                self, host=host, port=port,
                audio_dir=(self._paths or {}).get("root", Path("."))
                / "panel_audio")
            self._panel_bind = (host, port) if self._panel_thread else None
        except Exception as exc:
            log.error(_i18n_t("tts_panel_start_failed",
                              "语音合成面板启动异常: {0}", str(exc)))

    def _stop_panel(self) -> None:
        panel = self._panel_thread
        self._panel_thread = None
        self._panel_bind = None
        if panel is not None:
            try:
                panel.stop()
            except Exception:
                pass

    # ----------------------------------------------------------- media server
    #
    # The WebUI speaker needs a URL ``<audio>`` can fetch.  This server owns
    # that URL space so read-aloud segments stay out of ``file_share`` and its
    # file browser (where real deliverables used to get buried).

    def _maybe_start_media(self) -> None:
        ctx = self._ctx
        if ctx is None:
            return
        args = getattr(ctx, "cli_args", None)
        media_cfg = self._ensure_config().get("media") or {}
        disabled = (bool(getattr(args, "no_tts_media", False))
                    or not bool(media_cfg.get("enabled", True)))
        if disabled:
            self._stop_media()
            return
        host = (str(getattr(args, "tts_media_host", "") or "")
                or str(media_cfg.get("host") or "127.0.0.1"))
        try:
            port = int(getattr(args, "tts_media_port", None)
                       or media_cfg.get("port") or 6703)
        except (TypeError, ValueError):
            port = 6703
        directory = ((self._paths or {}).get("media")
                     or ((self._paths or {}).get("root") or Path(".")) / "web_audio")
        if self._media_thread is not None:
            alive = bool(getattr(self._media_thread, "alive", lambda: True)())
            if alive and getattr(self, "_media_bind", None) == (host, port):
                return
            self._stop_media()
        try:
            from . import media as medialib

            self._media_thread = medialib.start_server(
                self._ensure_config, host=host, port=port, directory=directory)
            self._media_bind = ((host, port)
                                if self._media_thread is not None else None)
        except Exception as exc:
            log.error(_i18n_t("tts_0d709504ae", "语音文件服务器启动失败: {0}",
                              str(exc)))
            self._media_thread = None
            self._media_bind = None

    def _media_base(self) -> str:
        """Public base URL of the playback server ("" when it is not running)."""
        if self._media_thread is None:
            return ""
        try:
            from . import media as medialib

            return medialib.base_url(self._ensure_config())
        except Exception:
            return ""

    def _stop_media(self) -> None:
        handle = self._media_thread
        self._media_thread = None
        self._media_bind = None
        if handle is not None:
            try:
                handle.stop()
            except Exception:
                pass

    def on_config_reload(self, ctx: PluginContext) -> None:
        self._config_mtime = -1.0
        with self._lock:
            self._script_cache.clear()
        self._ensure_config()
        self._maybe_start_panel()
        self._maybe_start_media()
        log.info(_i18n_t("tts_efb23bd4ef", "TTS 配置已重载"))

    def on_unload(self, ctx: PluginContext) -> None:
        self._stop_panel()
        self._stop_media()
        self._cancel_pending_auto()
        return None

    # ----------------------------------------------------------------- config

    def _ensure_config(self) -> Dict[str, Any]:
        from .config import config_mtime, load_config, resolve_paths

        with self._lock:
            mtime = config_mtime()
            if self._config and mtime == self._config_mtime:
                return self._config
            try:
                self._config = load_config()
                self._paths = resolve_paths(self._config)
                self._config_mtime = mtime
                # A changed prompt / language invalidates cached scripts.
                self._script_cache.clear()
            except Exception:
                log.exception(_i18n_t("tts_0fbeee46d0", "读取 TTS 配置失败"))
                if not self._config:
                    self._config = {}
            return self._config

    def _enabled(self) -> bool:
        return bool(self._ensure_config().get("enabled", True))

    def _provider_order(self) -> List[str]:
        cfg = self._config or {}
        providers = cfg.get("providers") or {}
        order = providers.get("order") or ["doubao_v3", "doubao", "deepseek", "stepfun",
                                           "openai", "gpt_sovits",
                                           "openai_compatible", "local"]
        return [str(item) for item in order]

    def _auto_enabled(self) -> bool:
        if self._auto_override is not None:
            return self._auto_override
        trigger = (self._ensure_config().get("trigger") or {})
        return bool(trigger.get("auto", False))

    # ---------------------------------------------------------------- plugins

    def _find_plugin(self, name: str) -> Any:
        pm = getattr(self._ctx, "plugin_manager", None) if self._ctx else None
        if pm is None:
            return None
        for plugin in getattr(pm, "plugins", []) or []:
            if getattr(plugin, "name", "") == name:
                return plugin
        return None

    def _adapter(self) -> Any:
        plugin = self._find_plugin("qq_adapter")
        return getattr(plugin, "_adapter", None) if plugin is not None else None

    # ------------------------------------------------------------------ text

    def _segments_for(self, text: str, language: str = "",
                      force_mode: Optional[str] = None,
                      persona: Optional[Dict[str, Any]] = None) -> List[str]:
        """Turn a reply into the parts that become individual voice messages.

        ``llm`` mode asks the rewrite model for a JSON array (semantic split);
        ``direct`` mode cuts the cleaned reply at sentence boundaries.  Any
        rewrite failure falls back to the direct path, so a broken model never
        silences the plugin.

        This is the batch form of :meth:`_iter_segments`: same rules, but it
        waits for the whole script before returning.
        """
        return list(self._iter_segments(text, language=language,
                                        force_mode=force_mode, persona=persona))

    def _iter_segments(self, text: str, language: str = "",
                       force_mode: Optional[str] = None,
                       persona: Optional[Dict[str, Any]] = None):
        """Yield the voice parts, as soon as each one is known.

        In ``llm`` mode with ``text.llm.stream`` on, the rewrite answer is read
        as SSE and every finished array element is handed over immediately, so
        synthesis of part 1 overlaps with the model still writing part 2.  An
        empty or failed rewrite falls back to splitting the cleaned reply, which
        is what keeps a broken model from silencing the plugin.
        """
        from . import llm, text as textlib

        cfg = self._ensure_config()
        text_cfg = cfg.get("text") or {}
        audio_cfg = cfg.get("audio") or {}
        cleaned = textlib.strip_markup(
            text, remove_actions=bool(text_cfg.get("remove_actions", True)))
        cleaned = textlib.truncate(
            cleaned, int(text_cfg.get("max_input_chars") or 3000))
        if not cleaned:
            return
        mode = (force_mode or str(text_cfg.get("mode") or "llm")).lower()
        split_chars = int(audio_cfg.get("split_chars") or 170)
        max_voices = int(audio_cfg.get("max_voices") or 3)
        punctuation = str(text_cfg.get("punctuation") or "。")

        if mode == "llm":
            llm_cfg = text_cfg.get("llm") or {}
            local_cfg = cfg
            if language:
                local_cfg = json.loads(json.dumps(cfg))
                local_cfg.setdefault("text", {})["target_language"] = language
            persona_info = (persona if persona is not None
                            else (_PERSONA_CONTEXT.get()
                                  or self._persona_snapshot()))
            produced = False
            try:
                pieces = llm.iter_segments(
                    local_cfg, cleaned, self._app_config(),
                    stream=bool(llm_cfg.get("stream", True)),
                    persona=persona_info)
                for chunk in textlib.stream_segments(
                        pieces, max_chars=split_chars, max_segments=max_voices,
                        min_chars=int(llm_cfg.get("min_segment_chars") or 4),
                        punctuation=punctuation,
                        first_chars=int(llm_cfg.get("first_segment_chars") or 0)):
                    produced = True
                    yield chunk
            except Exception as exc:
                log.warning(_i18n_t("tts_ecf9d6a127", "朗读稿改写失败，改为直接朗读: %s"), exc)
            if produced:
                return

        direct_cfg = text_cfg.get("direct") or {}
        source = cleaned
        if mode == "direct":
            limit = int(direct_cfg.get("max_chars") or 0)
            source = textlib.truncate(source, limit) if limit else source
        if str(direct_cfg.get("segments") or "sentence").lower() == "length":
            for chunk in textlib.split_for_voice(
                    source, max_chars=split_chars, max_segments=max_voices):
                yield chunk
            return
        for chunk in textlib.stream_segments(
                textlib.sentence_pieces(source), max_chars=split_chars,
                max_segments=max_voices,
                min_chars=int(direct_cfg.get("min_chars") or 8),
                punctuation=punctuation):
            yield chunk

    def _script_for(self, text: str, language: str = "",
                    force_mode: Optional[str] = None) -> str:
        """Full spoken script (all parts glued together)."""
        return "".join(self._segments_for(text, language=language,
                                          force_mode=force_mode))

    def _iter_segments_with_persona(self, text: str, language: str,
                                     force_mode: Optional[str],
                                     persona_info: Dict[str, Any]):
        """Iterate ``_iter_segments`` with the persona ContextVar bound.

        Keeps the legacy 3-argument ``_iter_segments(text, language,
        force_mode)`` call shape so overrides/mocks of it keep working.
        """
        token = _PERSONA_CONTEXT.set(persona_info)
        try:
            yield from self._iter_segments(text, language=language,
                                           force_mode=force_mode)
        finally:
            _PERSONA_CONTEXT.reset(token)

    def _app_config(self) -> Any:
        return getattr(self._ctx, "app_config", None) if self._ctx else None

    @staticmethod
    def _global_persona_config(main_cfg: Any, main_client: Any = None) -> tuple:
        """Current global ``(character_id, system_prompt, model)``.

        Live ``main_client`` wins when a session is around. Without a session
        (e.g. the WebUI speaker HTTP worker), read ``config.json`` fresh because
        switching the active persona hot-updates the client and file without
        rewriting the startup ``AppConfig`` object.
        """
        cid = str(getattr(main_client, "character_id", "") or "")
        prompt = str(getattr(main_client, "system_prompt", "") or "")
        model = str(getattr(main_client, "model", "") or "")
        if main_client is None:
            try:
                from src.personas import _read_core
                cfg_main = _read_core().get("main_model") or {}
                if isinstance(cfg_main, dict):
                    cid = str(cfg_main.get("character_id") or cid)
                    prompt = str(cfg_main.get("system_prompt") or prompt)
                    model = str(cfg_main.get("model") or model)
            except Exception:
                pass
        if not cid:
            cid = str(getattr(main_cfg, "character_id", "") or "")
        if not prompt:
            prompt = str(getattr(main_cfg, "system_prompt", "") or "")
        if not model:
            model = str(getattr(main_cfg, "model", "") or "")
        return cid, prompt, model

    def _persona_snapshot(self, chat: Any = None, umo: str = "",
                          session: Any = None) -> Dict[str, Any]:
        """Resolve the effective persona (profile override, else global) now.

        Captured before background worker threads start because ContextVars
        (active session / profile / mode / workspace) do not cross threads.
        The returned ``system_prompt`` already has persona placeholders such as
        ``{CHARACTER_ID}`` / ``{TIME}`` rendered, matching ``ChatSession``.

        ``session`` may be handed in explicitly (the WebUI speaker worker has
        no turn context); it is only used when nothing is bound.
        """
        from src import session_context
        from src.prompt_placeholders import build_context, render_prompt

        session = session or session_context.get_active_session()
        profile = session_context.get_active_profile()
        if profile is None and session is not None:
            profile = getattr(session, "_profile", None)

        resolved_umo = str(umo or (getattr(session, "umo", "") if session else "") or "")
        if not resolved_umo and chat is not None:
            key = str(getattr(chat, "key", "") or "")
            if key:
                resolved_umo = key if key.startswith("qq:") else f"qq:{key}"
        pm = getattr(self._ctx, "profile_manager", None) if self._ctx else None
        routed = None
        if pm is not None and resolved_umo:
            try:
                routed = pm.resolve(resolved_umo)
            except Exception:
                routed = None
        if routed is not None:
            # The routing table is the source of truth: a session object that
            # is not inside a turn may still hold the profile it resolved on
            # its previous turn, before the admin re-routed the chat.
            profile = routed

        main_cfg = getattr(self._app_config(), "main_model", None)
        main_client = getattr(session, "main_client", None) if session else None
        global_cid, global_prompt, global_model = self._global_persona_config(
            main_cfg, main_client)
        character_id = global_cid
        raw_prompt = global_prompt
        persona_raw = getattr(profile, "persona", None) if profile is not None else None
        if isinstance(persona_raw, dict):
            character_id = str(persona_raw.get("character_id") or character_id)
            raw_prompt = str(persona_raw.get("system_prompt") or raw_prompt)

        if routed is None and session is not None \
                and callable(getattr(session, "_active_persona", None)):
            # No routing answer (no profile manager / unknown UMO): let the
            # session speak for itself.
            try:
                character_id, raw_prompt = session._active_persona()
            except Exception:
                pass
        character_id = str(character_id or "")
        raw_prompt = str(raw_prompt or "")

        model_name = global_model
        if session is not None:
            try:
                model_name = str(session._effective_main_client().model or model_name)
            except Exception:
                model_name = str(getattr(main_client, "model", "") or model_name)
        mode = (getattr(session, "_mode", None) if session is not None
                else session_context.get_active_mode())
        bot_name = str(getattr(profile, "bot_name", "") or "") if profile is not None else ""
        workspace = str(getattr(session, "_workspace", "") or "") if session is not None else ""
        if not workspace:
            try:
                from src.workspace import current_workspace
                workspace = str(current_workspace() or "")
            except Exception:
                workspace = ""
        ph_context = build_context(
            character_id=character_id,
            bot_name=bot_name,
            model=model_name,
            mode=str(getattr(mode, "id", "") or "") if mode is not None else "",
            mode_name=str(getattr(mode, "name", "") or "") if mode is not None else "",
            workspace=workspace,
        )

        renderer = getattr(session, "_render_persona", None) if session is not None else None
        rendered = ""
        if callable(renderer):
            try:
                rendered = str(renderer(raw_prompt, character_id) or "")
            except Exception:
                rendered = ""
        if not rendered and raw_prompt:
            rendered = render_prompt(raw_prompt, ph_context)

        return {
            "character_id": character_id,
            "system_prompt": rendered,
            # Stable cache fingerprint (clock tokens in ``system_prompt`` would
            # otherwise invalidate the script cache on every single second).
            "raw_system_prompt": raw_prompt,
            "profile_id": str(getattr(profile, "id", "") or "") if profile is not None else "",
            "context": ph_context,
        }

    @staticmethod
    def _persona_cache_part(persona: Optional[Dict[str, Any]]) -> str:
        if not isinstance(persona, dict):
            return ""
        raw = persona.get("raw_system_prompt")
        if raw is None:
            raw = persona.get("system_prompt")
        return "\x00".join((
            str(persona.get("profile_id") or ""),
            str(persona.get("character_id") or ""),
            str(raw or ""),
        ))

    # ----------------------------------------------------------------- audio

    def _cache_key(self, script: str, language: str = "",
                   instruction: str = "") -> str:
        providers = (self._ensure_config().get("providers") or {})
        voices = []
        for name in providers.get("order") or []:
            cfg = providers.get(name) or {}
            # Everything that changes the audio must change the key: a new
            # voice, model, format, acting direction or speed has to miss the
            # cache instead of replaying the previous take.  The per-part
            # direction from the rewrite model (``text.llm.direction``) joins
            # the key as well: the same words read differently are another take.
            voices.append(name + ":" + "|".join(
                str(cfg.get(key) or "") for key in
                ("voice", "voice_id", "speaker", "model", "model_id",
                 "language", "format", "response_format", "instruction",
                 "instructions", "speed", "volume")))
        lead_ms = int(((self._ensure_config().get("audio") or {}).get("leading_silence_ms") or 0))
        raw = "\n".join(["v2", f"lead={lead_ms}", script, language,
                         ";;".join(voices + [str(instruction or "")])])
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]

    def _cache_lookup(self, key: str) -> Optional[Path]:
        audio_cfg = self._ensure_config().get("audio") or {}
        if not (audio_cfg.get("cache") or {}).get("enabled", True):
            return None
        cache_dir = (self._paths or {}).get("cache")
        if cache_dir is None:
            return None
        for suffix in (".wav", ".mp3", ".ogg", ".flac"):
            candidate = cache_dir / f"{key}{suffix}"
            if candidate.exists() and candidate.stat().st_size > 256:
                return candidate
        return None

    def _cache_store(self, key: str, src: Path) -> Path:
        audio_cfg = self._ensure_config().get("audio") or {}
        cache_cfg = audio_cfg.get("cache") or {}
        if not cache_cfg.get("enabled", True):
            return src
        cache_dir = (self._paths or {}).get("cache")
        if cache_dir is None:
            return src
        dst = cache_dir / f"{key}{src.suffix}"
        try:
            dst.write_bytes(src.read_bytes())
        except Exception:
            return src
        self._prune_cache(int(cache_cfg.get("max_items") or 200))
        return dst

    def _prune_cache(self, max_items: int) -> None:
        cache_dir = (self._paths or {}).get("cache")
        if cache_dir is None or max_items <= 0:
            return
        try:
            files = sorted(cache_dir.glob("*"), key=lambda p: p.stat().st_mtime)
        except Exception:
            return
        for path in files[: max(0, len(files) - max_items)]:
            try:
                path.unlink()
            except OSError:
                pass

    def _synthesize(self, script: str, tag: str = "speech",
                    language: str = "",
                    should_stop: Optional[Any] = None,
                    instruction: str = "") -> tuple:
        from . import audio as audiolib, providers
        from .text import direction_of

        cfg = self._ensure_config()
        audio_cfg = cfg.get("audio") or {}
        direction = str(instruction or "").strip() or direction_of(script)
        key = self._cache_key(script, language, direction)
        cached = self._cache_lookup(key)
        if cached is not None:
            log.debug(_i18n_t("tts_4291fdd218", "TTS 命中缓存: %s"), cached)
            return cached, "cache"
        tmp_dir = (self._paths or {}).get("tmp") or Path("/tmp")
        raw, provider = providers.synthesize(
            cfg, script, tmp_dir, self._app_config(),
            out_name=f"{tag}_{key[:8]}", debug=bool(cfg.get("debug")),
            should_stop=should_stop, instruction=direction)
        # Pad lead-in silence before caching/transcoding so every downstream
        # player (QQ SILK, WebUI MP3/WAV) keeps its first syllable.  Runs on
        # cache misses; cached files already carry the lead-in.
        lead_ms = int(audio_cfg.get("leading_silence_ms", 120) or 0)
        if lead_ms > 0:
            try:
                raw = audiolib.ensure_leading_silence(raw, lead_ms)
            except Exception as exc:
                log.debug("TTS 前导静音补齐失败（忽略）: %s", exc)
        stored = self._cache_store(key, raw)
        # Keep a playable copy around even when the cache is disabled.
        if bool(audio_cfg.get("convert_mp3", True)) and stored.suffix != ".mp3":
            mp3 = (self._paths or {}).get("out", tmp_dir) / f"{tag}_{key[:8]}.mp3"
            converted = audiolib.mp3_for(stored, mp3,
                                         str(audio_cfg.get("mp3_bitrate") or "64k"))
            if converted is not None:
                stored = converted
        return stored, provider

    def _record_file(self, audio_path: Path) -> Path:
        from . import audio as audiolib

        cfg = self._ensure_config()
        audio_cfg = cfg.get("audio") or {}
        fmt = str(audio_cfg.get("qq_format") or "silk").lower()
        out_dir = (self._paths or {}).get("tmp") or audio_path.parent
        if fmt == "mp3":
            if audio_path.suffix == ".mp3":
                return audio_path
            return audiolib.to_mp3(
                audio_path, out_dir / (audio_path.stem + ".mp3"),
                str(audio_cfg.get("mp3_bitrate") or "64k"))
        rate = int(audio_cfg.get("sample_rate") or 24000)
        return audiolib.to_silk(
            audio_path, out_dir / (audio_path.stem + ".silk"), rate=rate)

    # -------------------------------------------------------------- delivery

    def _send_qq_voice(self, adapter: Any, chat: Any, path: Path) -> bool:
        """Send ``path`` as a QQ voice message.

        The bytes go out inline *first*.  A local path only works when the
        OneBot implementation shares this filesystem, and LLOneBot answers any
        path it cannot see with ``retcode=1200 路径不存在`` - trying that first
        meant every single voice cost one failed upload and left an ERROR line
        in the log while the base64 retry quietly succeeded.  The plain path is
        kept as the fallback for implementations that refuse huge payloads.
        """
        refs: List[str] = []
        try:
            data = path.read_bytes()
            if data:
                refs.append("base64://" + base64.b64encode(data).decode("ascii"))
        except Exception:
            pass
        try:
            refs.append(str(path.resolve()))
        except Exception:
            pass
        last = len(refs) - 1
        for index, ref in enumerate(refs):
            try:
                ok = adapter.send_segments(
                    chat, [{"type": "record", "data": {"file": ref}}],
                    quiet=index < last)
            except Exception as exc:
                log.debug(_i18n_t("tts_254bb4c4b3", "语音发送失败（%s）: %s"), ref[:32], exc)
                ok = False
            if ok:
                return True
        return False

    def _publish_link(self, audio_path: Path, name: str = "") -> str:
        """Legacy path: host the audio through ``file_share``.

        Only used as a fallback now (see :meth:`_publish_audio`): it copies the
        file into ``file_share/served/``, where read-aloud segments mix with
        genuine deliverables in that plugin's file browser.
        """
        plugin = self._find_plugin("file_share")
        if plugin is None or not hasattr(plugin, "publish"):
            return ""
        try:
            info = plugin.publish(str(audio_path), name or audio_path.name)
            return str(info.get("url") or "")
        except Exception as exc:
            log.warning(_i18n_t("tts_96adc4875f", "发布语音文件失败: %s"), exc)
            return ""

    def _publish_audio(self, audio_path: Path) -> str:
        """Return a browser-playable URL for ``audio_path`` (``""`` on failure).

        Order: this plugin's own playback server -> ``file_share`` (only when
        ``media.fallback_file_share`` is on) -> nothing, in which case the
        caller falls back to an inline ``data:`` URI.  Keeping the normal path
        inside the plugin means a read-aloud never leaves a file behind in the
        shared file library.
        """
        cfg = self._ensure_config()
        media_cfg = cfg.get("media") or {}
        directory = (self._paths or {}).get("media")
        if self._media_thread is not None and directory is not None:
            try:
                from . import media as medialib

                url = medialib.publish(cfg, audio_path, directory)
                if url:
                    return url
            except Exception as exc:
                log.warning(_i18n_t("tts_96adc4875f", "发布语音文件失败: %s"), exc)
        if bool(media_cfg.get("fallback_file_share", True)):
            return self._publish_link(audio_path)
        return ""

    def speak(self, text: str, language: str = "",
              force_mode: Optional[str] = None,
              chat: Any = None,
              persona: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Synthesize ``text`` and deliver it; returns a result dict."""
        if not self._enabled():
            return {"success": False, "error": _i18n_t("tts_49657a3ced", "语音合成插件未启用")}
        cfg = self._ensure_config()
        audio_cfg = cfg.get("audio") or {}
        adapter = self._adapter()
        if chat is None and adapter is not None:
            # ``current_chat`` lives in a ContextVar: a background worker (the
            # automatic trigger) must pass the chat it captured explicitly.
            chat = adapter.current_chat()
        use_qq = bool(chat is not None and (cfg.get("delivery") or {}).get("qq", True))
        bitrate = str(audio_cfg.get("mp3_bitrate") or "64k")
        persona_info = (persona if persona is not None
                        else (_PERSONA_CONTEXT.get()
                              or self._persona_snapshot(chat=chat)))
        segments = self._iter_segments_with_persona(
            text, language, force_mode, persona_info)

        def deliver(index: int, chunk: str, path: Path, provider: str,
                    record: Optional[Path]) -> Dict[str, Any]:
            from .text import direction_of

            item: Dict[str, Any] = {"provider": provider, "file": str(path),
                                    "chars": len(chunk)}
            direction = direction_of(chunk)
            if direction:
                item["direction"] = direction
            if use_qq:
                item["sent"] = self._send_qq_voice(adapter, chat, record)
                if not item["sent"]:
                    raise TTSSendError(_i18n_t("tts_34b3f45694", "QQ 语音发送失败"))
            else:
                url = ""
                if (cfg.get("delivery") or {}).get("webui_link", True):
                    playable = path
                    if playable.suffix != ".mp3":
                        from . import audio as audiolib
                        mp3 = audiolib.mp3_for(
                            playable,
                            ((self._paths or {}).get("out") or playable.parent)
                            / (playable.stem + ".mp3"), bitrate)
                        playable = mp3 or playable
                    url = self._publish_audio(playable)
                item["url"] = url
            return item

        results: List[Dict[str, Any]] = []
        spoken: List[str] = []
        if bool(audio_cfg.get("pipeline", True)):
            # The parts are produced lazily now (the rewrite streams in), so a
            # producer thread pushes "segment ready" events while this thread
            # synthesizes and uploads: the rewrite, the synthesis of part N+1
            # and the upload of part N all overlap.
            import queue as queue_mod

            events: "queue_mod.Queue" = queue_mod.Queue()
            stop = threading.Event()
            executor = ThreadPoolExecutor(max_workers=1,
                                          thread_name_prefix="tts-synth")

            def produce() -> None:
                try:
                    for index, chunk in enumerate(segments):
                        if stop.is_set():
                            break
                        future = executor.submit(self._prepare_segment, chunk,
                                                 index, language, use_qq,
                                                 stop.is_set)
                        events.put((index, chunk, future))
                except Exception as exc:  # reported to the caller below
                    events.put(exc)
                finally:
                    events.put(None)

            threading.Thread(target=produce, name="tts-rewrite",
                             daemon=True).start()
            try:
                while True:
                    event = events.get()
                    if event is None:
                        break
                    if isinstance(event, Exception):
                        log.warning(_i18n_t("tts_4dd3ac2fa4", "语音合成失败: %s"), event)
                        return {"success": False, "error": str(event)}
                    index, chunk, future = event
                    try:
                        path, provider, record = future.result()
                    except Exception as exc:
                        log.warning(_i18n_t("tts_4dd3ac2fa4", "语音合成失败: %s"), exc)
                        return {"success": False, "error": str(exc)}
                    try:
                        results.append(deliver(index, chunk, path, provider,
                                               record))
                    except TTSSendError as exc:
                        return {"success": False, "error": str(exc),
                                "provider": provider}
                    spoken.append(chunk)
            finally:
                stop.set()
                executor.shutdown(wait=False, cancel_futures=True)
        else:
            for index, chunk in enumerate(segments):
                try:
                    path, provider, record = self._prepare_segment(
                        chunk, index, language, use_qq)
                except Exception as exc:
                    log.warning(_i18n_t("tts_4dd3ac2fa4", "语音合成失败: %s"), exc)
                    return {"success": False, "error": str(exc)}
                try:
                    results.append(deliver(index, chunk, path, provider, record))
                except TTSSendError as exc:
                    return {"success": False, "error": str(exc),
                            "provider": provider}
                spoken.append(chunk)
        if not results:
            return {"success": False,
                    "error": _i18n_t("tts_7f1f0fb42a", "没有可朗读的文本")}
        return {"success": True, "provider": results[0]["provider"],
                "segments": len(results), "script": "".join(spoken),
                "sent": "qq" if use_qq else "link",
                "url": results[0].get("url", ""), "items": results}

    def _prepare_segment(self, chunk: str, index: int, language: str,
                         use_qq: bool, should_stop: Optional[Any] = None) -> tuple:
        """Synthesize (and transcode) one part; runs in the pipeline worker."""
        path, provider = self._synthesize(chunk, tag=f"tts{index}",
                                          language=language,
                                          should_stop=should_stop)
        record = self._record_file(path) if use_qq else None
        return path, provider, record

    # -------------------------------------------------------------------- web
    #
    # The WebUI reaches these through the generic plugin bridge
    # ``/api/plugin-api/tts/<method>`` (any loaded plugin method named
    # ``web_<method>``).  Nothing here touches the QQ adapter: a browser click
    # must never post a voice message into a chat.

    def _web_cfg(self) -> Dict[str, Any]:
        return self._ensure_config().get("web") or {}

    def _include_persona(self) -> bool:
        llm_cfg = (self._ensure_config().get("text") or {}).get("llm") or {}
        value = llm_cfg.get("include_persona", True)
        if isinstance(value, str):
            return value.strip().lower() not in ("", "0", "false", "no", "off", "disabled")
        return bool(value)

    def _web_mode(self) -> str:
        """``follow`` defers to ``text.mode``; anything else is forced."""
        mode = str(self._web_cfg().get("mode") or "follow").lower()
        return mode if mode in ("llm", "direct") else ""

    def _web_session(self, session_id: str) -> Any:
        """The WebUI ``ChatSession`` behind a speaker click, if it is loaded."""
        sid = str(session_id or "").strip()
        if not sid:
            return None
        plugin = self._find_plugin("web_ui")
        manager = getattr(plugin, "_session_manager", None) if plugin is not None else None
        getter = getattr(manager, "get_session", None)
        if not callable(getter):
            return None
        try:
            return getter(sid)
        except Exception:
            return None

    def _web_persona(self, session_id: str = "", umo: str = "") -> Dict[str, Any]:
        """Persona for a WebUI speaker click.

        The HTTP worker runs outside any turn, so the page names the session it
        is looking at.  That UMO resolves the session's configuration profile
        (independent persona) and falls back to the global persona, exactly
        like the QQ path does for a chat.
        """
        sid = str(session_id or "").strip()
        resolved = str(umo or "").strip()
        if not resolved and sid:
            resolved = f"web:session:{sid}"
        return self._persona_snapshot(umo=resolved, session=self._web_session(sid))

    def _segments_cached(self, text: str, language: str = "",
                         force_mode: Optional[str] = None,
                         persona: Optional[Dict[str, Any]] = None) -> List[str]:
        persona_info = (persona if persona is not None
                        else self._persona_snapshot())
        cache_persona = (self._persona_cache_part(persona_info)
                         if self._include_persona() else "")
        key = hashlib.sha1(
            f"{force_mode or ''}\x00{language}\x00{cache_persona}\x00{text}".encode("utf-8")
        ).hexdigest()
        with self._lock:
            cached = self._script_cache.get(key)
        if cached is not None:
            return list(cached)
        segments = self._segments_for(text, language=language,
                                      force_mode=force_mode,
                                      persona=persona_info)
        with self._lock:
            if len(self._script_cache) > 64:
                self._script_cache.clear()
            self._script_cache[key] = list(segments)
        return segments

    def _iter_segments_cached(self, text: str, language: str = "",
                              force_mode: Optional[str] = None,
                              persona: Optional[Dict[str, Any]] = None):
        """Streaming twin of :meth:`_segments_cached`.

        A cached script is replayed instantly; otherwise the parts are yielded
        as they arrive and cached once the producer is done.  Clicking the
        speaker twice therefore still pays for a single rewrite.
        """
        persona_info = (persona if persona is not None
                        else self._persona_snapshot())
        cache_persona = (self._persona_cache_part(persona_info)
                         if self._include_persona() else "")
        key = hashlib.sha1(
            f"{force_mode or ''}\x00{language}\x00{cache_persona}\x00{text}".encode("utf-8")
        ).hexdigest()
        with self._lock:
            cached = self._script_cache.get(key)
        if cached is not None:
            for chunk in cached:
                yield chunk
            return
        parts: List[str] = []
        for chunk in self._iter_segments_with_persona(
                text, language, force_mode, persona_info):
            parts.append(chunk)
            yield chunk
        with self._lock:
            if len(self._script_cache) > 64:
                self._script_cache.clear()
            self._script_cache[key] = list(parts)

    @staticmethod
    def _data_uri(path: Path) -> str:
        """Inline fallback when ``file_share`` is not available."""
        try:
            data = path.read_bytes()
        except Exception:
            return ""
        if not data or len(data) > 4 * 1024 * 1024:
            return ""
        mime = "audio/mpeg" if path.suffix.lower() == ".mp3" else "audio/wav"
        return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")

    def web_status(self, **_kwargs) -> Dict[str, Any]:
        cfg = self._ensure_config()
        web = self._web_cfg()
        text_cfg = cfg.get("text") or {}
        mode = self._web_mode() or str(text_cfg.get("mode") or "llm")
        language = (str(web.get("language") or "")
                    or str(text_cfg.get("target_language") or ""))
        return {
            "success": True,
            "enabled": self._enabled() and bool(web.get("button", True)),
            "mode": mode,
            "language": language,
            "max_chars": int(web.get("max_chars") or 0),
            # ``stream``: the page may start playing part 1 while part 2 is
            # still being synthesized, instead of waiting for the whole reply.
            "stream": bool(web.get("stream", True)),
            # Base of the plugin-owned playback server.  Empty means the
            # fallback chain (file_share / data:) is what produced the URLs.
            "audio_base": self._media_base(),
        }

    def _web_guard(self, raw: str) -> Optional[Dict[str, Any]]:
        """Shared validation for the one-shot and the streaming endpoint."""
        if not self._enabled():
            return {"success": False,
                    "error": _i18n_t("tts_49657a3ced", "语音合成插件未启用")}
        web = self._web_cfg()
        if not bool(web.get("button", True)):
            return {"success": False,
                    "error": _i18n_t("tts_fe87adf4af", "WebUI 朗读按钮已关闭")}
        limit = int(web.get("max_chars") or 0)
        if limit and len(raw) > limit:
            return {"success": False,
                    "error": _i18n_t("tts_f1c888a6d2",
                                     "回复太长（{0} 字，上限 {1}），不适合朗读",
                                     len(raw), limit)}
        return None

    def web_speak(self, text: str = "", mode: str = "", language: str = "",
                  umo: str = "", session_id: str = "", **_kwargs) -> Dict[str, Any]:
        """Synthesize ``text`` for the WebUI speaker button; returns URLs.

        ``session_id`` (the chat the page is showing) selects the persona the
        rewrite is told to imitate: the session's profile persona when it has
        one, otherwise the global persona.
        """
        from . import audio as audiolib
        from .text import direction_of

        raw = str(text or "").strip()
        if not raw:
            return {"success": False,
                    "error": _i18n_t("tts_7f1f0fb42a", "没有可朗读的文本")}
        blocked = self._web_guard(raw)
        if blocked is not None:
            return blocked
        web = self._web_cfg()

        force = str(mode or "").strip().lower()
        if force not in ("llm", "direct"):
            force = self._web_mode()
        lang = str(language or web.get("language") or "")
        segments = self._segments_cached(raw, language=lang,
                                         force_mode=force or None,
                                         persona=self._web_persona(session_id, umo))
        script = "".join(segments)
        if not script:
            return {"success": False,
                    "error": _i18n_t("tts_7f1f0fb42a", "没有可朗读的文本")}

        cfg = self._ensure_config()
        audio_cfg = cfg.get("audio") or {}
        urls: List[str] = []
        items: List[Dict[str, Any]] = []
        provider = ""
        for index, chunk in enumerate(segments):
            try:
                path, provider = self._synthesize(
                    chunk, tag=f"web{index}", language=lang)
            except Exception as exc:
                log.warning(_i18n_t("tts_4dd3ac2fa4", "语音合成失败: %s"), exc)
                return {"success": False, "error": str(exc)}
            playable = path
            if playable.suffix != ".mp3":
                mp3 = audiolib.mp3_for(
                    playable,
                    ((self._paths or {}).get("out") or playable.parent)
                    / (playable.stem + ".mp3"),
                    str(audio_cfg.get("mp3_bitrate") or "64k"))
                playable = mp3 or playable
            url = self._publish_audio(playable) or self._data_uri(playable)
            if url:
                urls.append(url)
            items.append({"url": url, "file": str(playable),
                          "provider": provider, "chars": len(chunk),
                          "direction": direction_of(chunk)})
        if not urls:
            return {"success": False,
                    "error": _i18n_t("tts_76a4a5006e", "语音文件生成失败，无法播放")}
        return {"success": True, "urls": urls, "url": urls[0],
                "script": script, "provider": provider,
                "segments": len(urls), "items": items}

    # Streaming variant of the button.  The generic bridge answers one JSON
    # body per request, so the HTTP response cannot stay open: the worker
    # publishes finished voices into a session and the page polls for what has
    # landed.  Playback starts with part 1 while part 2 is still being made.

    _WEB_SESSION_TTL = 300.0

    def _web_session_prune(self) -> None:
        now = time.time()
        with self._lock:
            for token, session in list(self._web_sessions.items()):
                if now - float(session.get("created") or 0) > self._WEB_SESSION_TTL:
                    self._web_sessions.pop(token, None)

    def web_speak_stream(self, text: str = "", mode: str = "",
                         language: str = "", umo: str = "",
                         session_id: str = "", **_kwargs) -> Dict[str, Any]:
        """Start a streaming synthesis; returns a poll token immediately.

        ``session_id`` picks the persona the same way :meth:`web_speak` does.
        """
        raw = str(text or "").strip()
        if not raw:
            return {"success": False,
                    "error": _i18n_t("tts_7f1f0fb42a", "没有可朗读的文本")}
        blocked = self._web_guard(raw)
        if blocked is not None:
            return blocked
        web = self._web_cfg()
        force = str(mode or "").strip().lower()
        if force not in ("llm", "direct"):
            force = self._web_mode()
        lang = str(language or web.get("language") or "")
        token = uuid.uuid4().hex
        session: Dict[str, Any] = {"created": time.time(), "items": [],
                                   "done": False, "error": "", "cancel": False,
                                   "script": ""}
        self._web_session_prune()
        with self._lock:
            self._web_sessions[token] = session
        threading.Thread(target=self._web_stream_worker,
                         args=(session, raw, force or None, lang,
                               self._web_persona(session_id, umo)),
                         name="tts-web", daemon=True).start()
        return {"success": True, "token": token, "stream": True}

    def web_stream_poll(self, token: str = "", cursor: int = 0,
                        **_kwargs) -> Dict[str, Any]:
        """Return the voices finished since ``cursor`` (non-blocking)."""
        with self._lock:
            session = self._web_sessions.get(str(token or ""))
            if session is None:
                return {"success": False,
                        "error": _i18n_t("tts_5c17d0a4be",
                                         "朗读会话已过期，请重新点击朗读")}
            try:
                start = max(0, int(cursor or 0))
            except (TypeError, ValueError):
                start = 0
            items = [dict(item) for item in session["items"][start:]]
            total = len(session["items"])
            return {"success": True, "items": items, "cursor": start + len(items),
                    "done": bool(session["done"]),
                    "error": str(session["error"] or ""),
                    "script": str(session["script"] or ""), "segments": total}

    def web_stream_cancel(self, token: str = "", **_kwargs) -> Dict[str, Any]:
        """Stop a session early (the user pressed the stop button)."""
        with self._lock:
            session = self._web_sessions.get(str(token or ""))
            if session is not None:
                session["cancel"] = True
        return {"success": True}

    def _web_stream_worker(self, session: Dict[str, Any], text: str,
                           force_mode: Optional[str], language: str,
                           persona: Optional[Dict[str, Any]] = None) -> None:
        from . import audio as audiolib, providers
        from .text import direction_of

        cfg = self._ensure_config()
        audio_cfg = cfg.get("audio") or {}
        bitrate = str(audio_cfg.get("mp3_bitrate") or "64k")
        index = 0
        try:
            for chunk in self._iter_segments_cached(
                    text, language=language, force_mode=force_mode,
                    persona=persona):
                if session.get("cancel"):
                    break
                try:
                    path, provider = self._synthesize(
                        chunk, tag=f"web{index}", language=language,
                        should_stop=lambda: bool(session.get("cancel")))
                except providers.TTSAbort:
                    # The user pressed stop while the audio was streaming in:
                    # nothing was promised yet, so end the session quietly.
                    log.debug(_i18n_t("tts_afd81a16bf", "朗读已取消，停止合成"))
                    break
                playable = path
                if playable.suffix != ".mp3":
                    mp3 = audiolib.mp3_for(
                        playable,
                        ((self._paths or {}).get("out") or playable.parent)
                        / (playable.stem + ".mp3"), bitrate)
                    playable = mp3 or playable
                url = self._publish_audio(playable) or self._data_uri(playable)
                if not url:
                    raise RuntimeError(_i18n_t("tts_76a4a5006e",
                                               "语音文件生成失败，无法播放"))
                with self._lock:
                    session["items"].append({"index": index, "url": url,
                                             "file": str(playable),
                                             "provider": provider,
                                             "chars": len(chunk),
                                             "direction": direction_of(chunk)})
                    session["script"] = str(session["script"]) + chunk
                index += 1
        except Exception as exc:
            log.warning(_i18n_t("tts_4dd3ac2fa4", "语音合成失败: %s"), exc)
            with self._lock:
                session["error"] = str(exc)
        finally:
            with self._lock:
                session["done"] = True

    # ------------------------------------------------------------------ hooks

    def _on_message_after(self, message: Any = None, answer: Any = None,
                          **_kwargs) -> None:
        try:
            if _SPOKEN.get():
                _SPOKEN.set(False)
                return
            if not self._enabled() or not self._auto_enabled():
                return
            cfg = self._ensure_config()
            trigger = cfg.get("trigger") or {}
            platforms = [str(p) for p in (trigger.get("platforms") or ["qq"])]
            if "qq" not in platforms:
                return
            answer_text = str(answer or "").strip()
            if not answer_text or answer_text == _NO_REPLY_SENTINEL:
                return
            minimum = int(trigger.get("min_chars") or 0)
            maximum = int(trigger.get("max_chars") or 0)
            if len(answer_text) < minimum:
                return
            if maximum and len(answer_text) > maximum:
                log.debug(_i18n_t("tts_c81b7681ff", "回复过长（%d > %d），跳过自动语音"), len(answer_text), maximum)
                return
            for marker in trigger.get("skip_contains") or []:
                if marker and str(marker) in answer_text:
                    return
            adapter = self._adapter()
            chat = adapter.current_chat() if adapter is not None else None
            if chat is None:
                return
            # Capture inside the turn's bound context: the auto-speak worker
            # (and ``reply_sent`` / timer threads) runs after the turn unbinds.
            persona_info = self._persona_snapshot(chat=chat)
            if self._waits_for_reply_sent(adapter, trigger):
                # The voice must come *after* the text, so the job waits for
                # the adapter to report the reply as fully sent.
                self._queue_after_reply(chat, answer_text, trigger, persona_info)
                return
            delay = float(trigger.get("delay") or 0)
            worker = threading.Thread(
                target=self._run_auto_speak,
                args=(chat, answer_text, delay, persona_info),
                name="tts-auto", daemon=True)
            worker.start()
        except Exception:
            log.exception(_i18n_t("tts_297571e36e", "自动语音触发失败"))

    # ------------------------------------------------------- after-reply queue
    #
    # ``message:after`` fires *before* the reply leaves for the chat, and a
    # multi-bubble reply (smart segmentation costs a model call, then
    # ``min_interval`` paces each bubble) can take several seconds.  A fixed
    # delay therefore cannot know when the text is done and used to drop the
    # voice in the middle of it.  The adapter reports completion through
    # ``qq:reply_sent``; until then the job just sits here.

    def _waits_for_reply_sent(self, adapter: Any, trigger: Dict[str, Any]) -> bool:
        """Whether this adapter can tell us the text has been delivered."""
        if not bool(trigger.get("after_reply", True)):
            return False
        return getattr(adapter, "REPLY_SENT_HOOK", "") == REPLY_SENT_HOOK

    def _queue_after_reply(self, chat: Any, text: str,
                           trigger: Dict[str, Any],
                           persona: Optional[Dict[str, Any]] = None) -> None:
        key = str(getattr(chat, "key", "") or "")
        timeout = float(trigger.get("reply_timeout", 20.0) or 0)
        job: Dict[str, Any] = {"chat": chat, "text": text, "timer": None,
                               "persona": persona,
                               "queued_at": time.monotonic()}
        if timeout > 0:
            timer = threading.Timer(timeout, self._after_reply_timeout,
                                    args=(key,))
            timer.daemon = True
            job["timer"] = timer
        with self._lock:
            previous = self._pending_auto.get(key)
            self._pending_auto[key] = job
        if previous is not None:
            self._cancel_job(previous)
            log.debug(_i18n_t("tts_after_reply_replaced",
                              "上一条待朗读的回复还没等到文字发完，换成新的（%s）"), key)
        if job["timer"] is not None:
            job["timer"].start()
        log.debug(_i18n_t("tts_after_reply_queued",
                          "语音排队等文字发完再发（%s）"), key)

    def _on_reply_sent(self, key: str = "", answer: str = "",
                       **_kwargs) -> None:
        """``qq:reply_sent``: the text is out, so release the queued voice."""
        key = str(key or "")
        sent = str(answer or "").strip()
        with self._lock:
            job = self._pending_auto.get(key)
        if job is None:
            return
        queued = str(job.get("text") or "").strip()
        # Another turn's reply went out first (a preempted turn, or a proactive
        # opener): keep waiting for *this* reply's own signal instead of
        # speaking early.
        if sent and queued and sent != queued:
            log.debug(_i18n_t("tts_after_reply_other",
                              "先发出去的是另一条回复，继续等本次文字（%s）"), key)
            return
        job = self._pop_pending(key)
        if job is None:
            return
        self._launch_auto(job, source="reply_sent")

    def _after_reply_timeout(self, key: str) -> None:
        """Fallback when no ``qq:reply_sent`` ever arrives."""
        job = self._pop_pending(key)
        if job is None:
            return
        if not self._reply_really_sent(key, job):
            # The turn produced something the adapter never sent (``[NO_REPLY]``
            # / empty / aborted turn): speaking it would read out a reply the
            # chat never saw.
            log.debug(_i18n_t("tts_after_reply_dropped",
                              "文字始终没发出去，丢弃这次自动语音（%s）"), key)
            return
        log.debug(_i18n_t("tts_after_reply_timeout",
                          "没等到文字发完的信号，按超时直接发语音（%s）"), key)
        self._launch_auto(job, source="timeout")

    def _reply_really_sent(self, key: str, job: Dict[str, Any]) -> bool:
        """Whether the adapter delivered a reply for ``key`` after we queued."""
        adapter = self._adapter()
        check = getattr(adapter, "last_reply_sent", None)
        if not callable(check):
            # No way to verify: the job only exists because ``message:after``
            # fired for a finished turn, so trust it.
            return True
        try:
            sent_at = check(key)
        except Exception:
            return True
        if not sent_at:
            return False
        queued_at = float(job.get("queued_at") or 0.0)
        return not queued_at or float(sent_at) >= queued_at

    def _pop_pending(self, key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._pending_auto.pop(key, None)
        if job is not None:
            self._cancel_job(job, cancel_timer=False)
        return job

    @staticmethod
    def _cancel_job(job: Dict[str, Any], cancel_timer: bool = True) -> None:
        timer = job.get("timer")
        if cancel_timer and timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def _cancel_pending_auto(self) -> None:
        with self._lock:
            jobs = list(self._pending_auto.values())
            self._pending_auto.clear()
        for job in jobs:
            self._cancel_job(job)

    def _launch_auto(self, job: Dict[str, Any], source: str = "") -> None:
        self._cancel_job(job)
        chat = job.get("chat")
        text = str(job.get("text") or "")
        if chat is None or not text:
            return
        delay = float((self._ensure_config().get("trigger") or {}).get("delay") or 0)
        log.debug(_i18n_t("tts_after_reply_released",
                          "文字已发完（%s），%.1f 秒后发语音"), source, delay)
        worker = threading.Thread(
            target=self._run_auto_speak,
            args=(chat, text, delay, job.get("persona")),
            name="tts-auto", daemon=True)
        worker.start()

    def _run_auto_speak(self, chat: Any, text: str, delay: float,
                        persona_info: Optional[Dict[str, Any]]) -> None:
        token = _PERSONA_CONTEXT.set(persona_info)
        try:
            self._auto_speak(chat, text, delay)
        finally:
            _PERSONA_CONTEXT.reset(token)

    def _auto_speak(self, chat: Any, answer: str, delay: float) -> None:
        try:
            if delay > 0:
                time.sleep(min(delay, 10.0))
            adapter = self._adapter()
            if adapter is None:
                return
            result = self.speak(answer, chat=chat)
            if not result.get("success"):
                log.warning(_i18n_t("tts_09ea72defb", "自动语音失败: %s"), result.get("error"))
        except Exception:
            log.exception(_i18n_t("tts_23a89961a0", "自动语音生成失败"))

    # ------------------------------------------------------------------- tools

    def _register_tools(self, ctx: PluginContext) -> None:
        def tts_speak(text: str, language: str = "", mode: str = "") -> str:
            force = mode.strip().lower() if mode else None
            if force not in (None, "llm", "direct"):
                force = None
            result = self.speak(text, language=language, force_mode=force)
            if not result.get("success"):
                return json.dumps({"success": False, "error": result.get("error")},
                                  ensure_ascii=False)
            payload = {
                "success": True,
                "provider": result.get("provider"),
                "segments": result.get("segments"),
                "sent": result.get("sent"),
            }
            if result.get("sent") == "qq":
                _SPOKEN.set(True)
                payload["note"] = _i18n_t("tts_cd385a9667", "语音已经直接发送给用户，无需在回复里再发文件。")
            else:
                template = str((self._ensure_config().get("delivery") or {})
                               .get("link_template") or _i18n_t("tts_d125c7b73e", "🎧 语音：{url}"))
                url = str(result.get("url") or "")
                if url:
                    payload["markdown"] = template.format(url=url)
                    payload["note"] = _i18n_t("tts_c9588a21ff", "请把 markdown 字段原样放进你的回复发给用户。")
                else:
                    payload["path"] = result.get("items", [{}])[0].get("file", "")
                    payload["note"] = _i18n_t("tts_4b289f9af5", "语音文件已生成，可把 path 作为文件发送。")
            return json.dumps(payload, ensure_ascii=False)

        ctx.tool_registry.register(ToolDef(
            name="tts_speak",
            description=(
                _i18n_t("tts_17fe167990", "把一段文字合成为语音发出去。QQ 会话里直接发语音条；其他前端返回可播放链接。"
                "language 可指定朗读语言（ja / zh / en …），留空用配置的默认语言；"
                "mode=direct 直接朗读原文，mode=llm 先用模型改写成朗读稿。")),
            parameters={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": _i18n_t("tts_013ba5d36d", "要朗读的文字")},
                    "language": {"type": "string", "description": _i18n_t("tts_8c11b1cb42", "朗读语言，如 ja / zh / en，留空用默认")},
                    "mode": {"type": "string", "description": _i18n_t("tts_3b401e2d0f", "llm 或 direct，留空用配置")},
                },
                "required": ["text"],
            },
            handler=tts_speak,
        ), owner=self)

    # ---------------------------------------------------------------- commands

    def _status_text(self) -> str:
        cfg = self._ensure_config()
        text_cfg = cfg.get("text") or {}
        yes = _i18n_t("tts_30160a21b9", "是") if cfg.get("enabled", True) else _i18n_t("tts_8bf5c10ad9", "否")
        mode_label = (_i18n_t("tts_0087c16c0f", "LLM 改写")
                      if str(text_cfg.get("mode") or "llm") == "llm"
                      else _i18n_t("tts_9acd133704", "直接朗读"))
        auto_label = _i18n_t("tts_b4217093bc", "开") if self._auto_enabled() else _i18n_t("tts_a3332f1c94", "关")
        cache_on = (cfg.get("audio") or {}).get("cache", {}).get("enabled", True)
        cache_label = _i18n_t("tts_b4217093bc", "开") if cache_on else _i18n_t("tts_a3332f1c94", "关")
        lines = [
            _i18n_t("tts_62c70f9109", "语音合成配置："),
            _i18n_t("tts_b0c7a173e5", "  启用: {0}", (yes)),
            _i18n_t("tts_b1f6230358", "  服务商顺序: {0}", (' → '.join(self._provider_order()))),
            _i18n_t("tts_10e1199c45", "  文本: {0}（{1}）", (mode_label), (text_cfg.get('target_language') or 'ja')),
            _i18n_t("tts_c30cad0e6b", "  自动朗读: {0}", (auto_label)),
            _i18n_t("tts_6aab941839", "  缓存: {0}", (cache_label)),
        ]
        llm_cfg = text_cfg.get("llm") or {}
        if str(text_cfg.get("mode") or "llm") == "llm" and llm_cfg.get("segments", True):
            from .providers import supports_instruction

            direction_on = llm_cfg.get("direction", False)
            if isinstance(direction_on, str):
                direction_on = direction_on.strip().lower() in (
                    "1", "true", "yes", "on", "enabled")
            if direction_on:
                able = [name for name in self._provider_order()
                        if supports_instruction(name)]
                lines.append(_i18n_t("tts_status_direction_dynamic",
                                     "  语气指导: 由改写模型逐段给出（{0}）",
                                     ", ".join(able) or "-"))
            else:
                lines.append(_i18n_t("tts_status_direction_static",
                                     "  语气指导: 使用服务商的固定设置"))
        stepfun = (cfg.get("providers") or {}).get("stepfun") or {}
        if isinstance(stepfun, dict) and str(stepfun.get("voice") or "").strip():
            lines.append(_i18n_t(
                "tts_status_voice", "  音色: {0}（{1}）",
                stepfun.get("voice"),
                stepfun.get("model") or "stepaudio-3-tts"))
        if self._panel_bind:
            host, port = self._panel_bind
            lines.append(_i18n_t("tts_panel_status_line", "  管理面板: {0}",
                                 f"http://{host}:{port}"))
        base = self._media_base()
        if base:
            lines.append(_i18n_t("tts_26dacf3ebc", "  语音文件服务: {0}", base))
        return "\n".join(lines)

    def _register_commands(self, ctx: PluginContext) -> None:
        def tts_command(args):
            from src.command_help import is_help_request

            if not args or is_help_request(args):
                return (_i18n_t("tts_5d86d90d24", "用法: /tts <文字> | /tts on | /tts off | /tts status\n")
                        + self._status_text())
            head = str(args[0]).lower()
            if head in ("status", "状态"):
                return self._status_text()
            if head in ("on", "开"):
                self._auto_override = True
                return _i18n_t("tts_dc845733e5", "自动朗读已开启（仅本次运行，重启后恢复配置值）。")
            if head in ("off", "关"):
                self._auto_override = False
                return _i18n_t("tts_e9c4809b48", "自动朗读已关闭（仅本次运行，重启后恢复配置值）。")
            result = self.speak(" ".join(args))
            if not result.get("success"):
                return _i18n_t("tts_0af84d854a", "语音合成失败：{0}", (result.get('error')))
            if result.get("sent") == "qq":
                return _i18n_t("tts_9885fa67e2", "已发送语音（{0}，{1} 段）。", (result.get('provider')), (result.get('segments')))
            url = str(result.get("url") or "")
            if url:
                template = str((self._ensure_config().get("delivery") or {})
                               .get("link_template") or _i18n_t("tts_d125c7b73e", "🎧 语音：{url}"))
                return template.format(url=url)
            return str(result.get("items", [{}])[0].get("file", "")) or _i18n_t("tts_4c1befd8dd", "语音已生成")

        ctx.command_registry.register(Command(
            name="tts",
            description=_i18n_t("tts_06ffb1ed9c", "语音合成：朗读文字 / 开关自动朗读 / 查看状态"),
            handler=tts_command,
            usage=_i18n_t("tts_c44c53d157", "<文字> | on | off | status"),
            examples=[_i18n_t("tts_70ea228056", "/tts 晚上好呀"), "/tts status"],
            permission="admin",
        ), owner=self)
