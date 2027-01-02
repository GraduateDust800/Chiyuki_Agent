"""语音识别插件：把 QQ 用户发送的语音转成文本再交给 LLM。

- 音频预处理：QQ 的 SILK v3 语音先用 ``pilk`` 本地解码成 WAV，再送 ASR；
- ASR 后端：火山方舟 Agent Plan 豆包 ASR 2.0、OpenAI 兼容
  ``/v1/audio/transcriptions``（如 SiliconFlow / OpenAI），或本地 faster-whisper；
- 以 QQ 适配器为前置：适配器解析 ``record`` 段后发出 ``qq:transcribe`` 钩子，
  本插件返回转写文本，适配器把 ``[语音]`` 就地替换为 ``[语音：文本]``；
- 提供 ``/asr <文件或URL>`` 命令与 ``transcribe_audio`` 工具用于手动转写。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("voice_recognition")

import json
import threading
from typing import Any, Dict, Optional

from src.plugin import Plugin, PluginContext
from src.tools import ToolDef
from src.commands import Command
from src.logger import get_logger

log = get_logger("voice_recognition")


class VoiceRecognitionPlugin(Plugin):
    name = "voice_recognition"
    description = _i18n_t("voice_recognition_7a73465ddb", "语音识别：QQ 语音转文本（豆包 / OpenAI 兼容 / 本地 faster-whisper）")
    help_icon = "🎙️"
    help_title = _i18n_t("voice_recognition_df3dd6abf4", "语音识别")

    def __init__(self):
        self._config: Dict[str, Any] = {}
        self._transcriber = None
        self._ctx: Optional[PluginContext] = None
        self._started = False
        self._start_lock = threading.RLock()

    # ------------------------------------------------------------------ setup

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        ctx.hook_manager.on('app:startup', self._on_startup, owner=self)
        ctx.hook_manager.on('app:shutdown', self._on_shutdown, owner=self)
        # 在 on_load 就注册转写钩子：WebUI 里运行时启用插件不会重发
        # app:startup，只有先挂上钩子，首次收到语音时才能惰性初始化。
        ctx.hook_manager.on('qq:transcribe', self._on_qq_transcribe, owner=self)
        self._register_command(ctx)
        self._register_tools(ctx)
        log.info("Voice recognition plugin loaded")

    def _on_startup(self, **kwargs):
        self._start(kwargs)

    def _on_shutdown(self, **kwargs):
        self._teardown()

    def on_config_reload(self, ctx: PluginContext):
        self._teardown()
        self._start({})

    def _start(self, kwargs: dict) -> None:
        from .config import load_config, resolve_paths
        from .asr import create_asr, Transcriber, set_prefer_original_audio

        config = load_config()
        self._config = config
        if not config.get("enabled", True):
            log.warning("Voice recognition disabled in config")
            self._started = True
            return

        paths = resolve_paths(config)
        paths["tmp"].mkdir(parents=True, exist_ok=True)
        asr_cfg = config.get("asr", {}) or {}
        set_prefer_original_audio(bool(asr_cfg.get("prefer_original", True)))
        app_config = kwargs.get("config") or getattr(self._ctx, "app_config", None)
        summary_cfg = getattr(app_config, "summary_model", None)
        asr = create_asr(
            asr_cfg,
            fallback_base_url=getattr(summary_cfg, "base_url", "") or "",
            fallback_api_key=getattr(summary_cfg, "api_key", "") or "",
        )
        transcriber = Transcriber(
            asr, paths["cache"], config.get("cache", {}) or {},
            tmp_dir=paths["tmp"], debug=bool(config.get("debug")),
            decode_silk=bool(asr_cfg.get("decode_silk", True)),
            silk_sample_rate=int(asr_cfg.get("silk_sample_rate", 24000) or 24000),
            decode_amr=bool(asr_cfg.get("decode_amr", True)),
            amr_sample_rate=int(asr_cfg.get("amr_sample_rate", 16000) or 16000),
            min_sample_rate=int(asr_cfg.get("min_sample_rate", 16000) or 0),
            llm_fix_cfg=config.get("llm_fix", {}) or {},
            app_config=app_config)
        self._transcriber = transcriber
        self._started = True

        state = "on" if transcriber.configured else "off"
        log.info(f"Voice recognition ready (provider: {asr_cfg.get('provider')}, asr: {state})")
        log.debug("ASR provider=%s model=%s language=%s cache=%s",
                  asr_cfg.get("provider"), (asr_cfg.get("openai") or {}).get("model")
                  if isinstance(asr_cfg.get("openai"), dict) else asr_cfg.get("model"),
                  asr_cfg.get("language"), (config.get("cache") or {}).get("enabled"))

    def _teardown(self):
        transcriber = self._transcriber
        self._transcriber = None
        self._started = False
        if transcriber is not None:
            try:
                transcriber.close()
            except Exception:
                pass

    def _ensure_started(self) -> None:
        """插件在 app:startup 之后被启用/重新加载时补做初始化。

        ``PluginManager.set_plugin_enabled`` 只调用 ``on_load``，而 ``app:startup``
        在进程启动时已经发过一轮，所以 WebUI 里开关插件后 ``_start`` 不会执行，
        transcriber 一直是 None，语音消息会被静默跳过。这里做惰性初始化兜底。
        """
        if self._started:
            return
        with self._start_lock:
            if self._started:
                return
            try:
                self._start({})
            except Exception:
                log.exception(_i18n_t("voice_recognition_0d75907f6d", "语音识别初始化失败"))
                self._started = True  # 避免每条语音都重复报错

    def on_unload(self, ctx: PluginContext):
        self._teardown()

    # ---------------------------------------------------------------- hooks

    def _on_qq_transcribe(self, media: Dict[str, Any] = None, **_kwargs) -> Optional[str]:
        """QQ 适配器请求转写。返回文本或 None。"""
        self._ensure_started()
        transcriber = self._transcriber
        if transcriber is None or media is None:
            return None
        qq_cfg = self._config.get("qq", {}) or {}
        if not qq_cfg.get("enabled", True):
            return None
        if not transcriber.configured:
            log.debug(_i18n_t("voice_recognition_0ffc556fc0", "QQ 转写请求但 ASR 未配置，跳过"))
            return None
        seconds = media.get("seconds")
        max_seconds = float(qq_cfg.get("max_seconds", 0) or 0)
        try:
            if max_seconds > 0 and seconds and float(seconds) > max_seconds:
                log.debug(_i18n_t("voice_recognition_97d3617016", "跳过过长的语音 (%ss > %ss)"), seconds, max_seconds)
                return None
        except (TypeError, ValueError):
            pass

        ref = str(media.get("ref") or "").strip()
        if not ref:
            return None
        log.debug(_i18n_t("voice_recognition_81371060db", "QQ 转写请求: ref=%s seconds=%s"), ref[:200], seconds)
        asr_cfg = self._config.get("asr", {}) or {}
        try:
            text = transcriber.transcribe(
                ref,
                language=str(asr_cfg.get("language") or ""),
                prompt=str(asr_cfg.get("prompt") or ""),
            )
        except Exception as exc:
            log.warning(_i18n_t("voice_recognition_469c17f82a", "语音识别失败: %s"), exc)
            text = ""
        if text:
            log.debug(_i18n_t("voice_recognition_d882dead36", "转写: %s"), text[:200])
            return text
        return str(qq_cfg.get("fallback_text") or "") or None

    # -------------------------------------------------------------- command

    def _register_command(self, ctx: PluginContext) -> None:
        def usage() -> str:
            from src.command_help import usage_for_owner

            return usage_for_owner(ctx, "asr", _i18n_t("voice_recognition_d1be539a24", "用法: /asr <音频文件路径或URL>"))

        def asr_command(args):
            from src.command_help import is_help_request

            self._ensure_started()
            transcriber = self._transcriber
            if not args or is_help_request(args):
                if transcriber is None:
                    return usage()
                from . import llm_fix

                fix_cfg = self._config.get("llm_fix", {}) or {}
                app_config = getattr(self._ctx, "app_config", None)
                fix_state = "on" if llm_fix.is_enabled(fix_cfg, app_config) else "off"
                return (usage() + "\n\n"
                        f"provider={self._config.get('asr', {}).get('provider')}, "
                        f"asr={'on' if transcriber.configured else 'off'}, "
                        f"llm_fix={fix_state}")
            if transcriber is None:
                return _i18n_t("voice_recognition_4f9b811f3f", "语音识别未启用。")
            asr_cfg = self._config.get("asr", {}) or {}
            try:
                text = transcriber.transcribe(
                    " ".join(args), language=str(asr_cfg.get("language") or ""),
                    prompt=str(asr_cfg.get("prompt") or ""))
            except Exception as exc:
                return _i18n_t("voice_recognition_de6c5ce0f6", "识别失败: {0}", (exc))
            return _i18n_t("voice_recognition_78a29538f6", "识别结果：{0}", (text or _i18n_t("voice_recognition_c6db273746", '（空）')))

        ctx.command_registry.register(Command(
            name="asr",
            description=_i18n_t("voice_recognition_a7fa0ff5f4", "语音转文本"),
            handler=asr_command,
            usage=_i18n_t("voice_recognition_e4d35613c0", "<音频文件或URL>"),
            examples=["/asr ~/Downloads/voice.amr"],
            permission="public",
        ), owner=self)

    # ---------------------------------------------------------------- tools

    def _register_tools(self, ctx: PluginContext) -> None:
        def transcribe_audio(source: str, language: str = "") -> str:
            self._ensure_started()
            transcriber = self._transcriber
            if transcriber is None:
                return json.dumps({"success": False, "error": _i18n_t("voice_recognition_fd3c14de01", "语音识别未启用")}, ensure_ascii=False)
            asr_cfg = self._config.get("asr", {}) or {}
            try:
                text = transcriber.transcribe(
                    source,
                    language=language or str(asr_cfg.get("language") or ""),
                    prompt=str(asr_cfg.get("prompt") or ""))
                return json.dumps({"success": True, "text": text}, ensure_ascii=False)
            except Exception as exc:
                return json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False)

        ctx.tool_registry.register(ToolDef(
            name="transcribe_audio",
            description=_i18n_t("voice_recognition_615ee4bdee", "把一段音频（本地路径 / http(s) URL / data URI）转成文字。"),
            parameters={
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": _i18n_t("voice_recognition_7a0341d019", "音频文件路径或 URL")},
                    "language": {"type": "string", "description": _i18n_t("voice_recognition_318c2ef723", "语言代码，如 zh / en，留空用默认")},
                },
                "required": ["source"],
            },
            handler=transcribe_audio,
        ), owner=self)
