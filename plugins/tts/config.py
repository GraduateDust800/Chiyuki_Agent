"""Configuration for the ``tts`` plugin.

The plugin ships an independent config file at
``plugins/config/tts/config.yaml`` (with a ``config_ui`` block, so the WebUI
renders a dedicated settings page).  Everything in this module is a plain
dictionary merge: unknown keys are preserved, missing keys fall back to the
defaults below.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("tts")

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("tts")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "tts" / "config.yaml"
_DEFAULT_DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "tts"


DEFAULT_CONFIG: Dict[str, Any] = {  # i18n: keep
    "enabled": True,
    "debug": False,
    # Leave empty to use ``data/plugin_data/tts``.
    "data_dir": "",

    # ---------------------------------------------------------------- trigger
    "trigger": {
        # Speak every finished reply automatically (on top of the normal text
        # reply).  Off by default: TTS is billed per character.
        "auto": False,
        # Only these frontends auto-speak.  WebUI / CLI keep the tool + command
        # because appending a voice bubble to an existing reply is not possible
        # once the text has been sent.
        "platforms": ["qq"],
        # Do not speak very short replies ("好", "嗯"), they are pointless.
        "min_chars": 6,
        # Skip longer replies entirely (0 = no limit).
        "max_chars": 900,
        # Wait for the QQ adapter to report the reply as *fully sent* before
        # uploading the voice (``qq:reply_sent``).  Without this the voice can
        # land between two text bubbles - the reply is still being segmented
        # and paced while ``message:after`` already fired.
        "after_reply": True,
        # Safety net: if that signal never arrives (turn failed, reply muted,
        # hook gated by the profile), speak anyway after this many seconds
        # (0 = wait forever).
        "reply_timeout": 20.0,
        # Pause *after* the text is out before the first voice, so the last
        # bubble is not immediately followed by a voice bar.
        "delay": 1.2,
        # Replies that are only media markers are not worth a voice message.
        "skip_contains": ["[图片]", "[表情包", "[语音]", "[文件]", "[合并转发]"],
    },

    # ------------------------------------------------------------------- text
    "text": {
        # llm    = ask a small LLM to turn the reply into a natural spoken
        #          script in ``target_language`` (recommended, default Japanese)
        # direct = read the reply itself, with Markdown / emoji / actions
        #          stripped (no extra model call)
        "mode": "llm",
        "target_language": "ja",
        # Longer replies are truncated before the rewrite (protects the bill).
        "max_input_chars": 3000,
        # Appended when the spoken script has no terminal punctuation.
        "punctuation": "。",
        # Remove *action* / （动作） descriptions before speaking.
        "remove_actions": True,
        "llm": {
            # Empty base_url / api_key / model fall back to the summary model
            # from config.json — no second key to manage.
            "base_url": "",
            "api_key": "",
            "model": "",
            "timeout": 90.0,
            "temperature": 0.3,
            # Upper bound for the spoken script (0 = no extra limit).
            "max_chars": 420,
            # Ask for a JSON array of parts, one voice message each.  Splitting
            # inside the model keeps whole sentences/phrases together, which a
            # length-based cut cannot do.
            "segments": True,
            # Read the JSON array as a stream (SSE): part 1 is complete long
            # before part 3, so synthesis can start while the model writes.
            # A gateway that ignores stream falls back to the blocking request.
            "stream": True,
            # Attach the effective persona (active profile's persona first,
            # falling back to global main_model persona per field) so the
            # rewrite matches the character's voice.  Prompts without
            # ``{persona}`` get a persona block prepended automatically.
            "include_persona": True,
            # Let the rewrite model think before answering.  Reasoning models
            # spend seconds on ``reasoning_content`` first, and *nothing* is
            # spoken until the visible answer starts - so this stays off unless
            # the rewrite actually needs the extra quality.  A gateway that
            # rejects the ``thinking`` field is retried without it.
            "thinking": False,
            # Cap on the array size (0 = no cap; audio.max_voices still wins).
            "max_segments": 3,
            # Fragments shorter than this are glued to the previous part.
            "min_segment_chars": 4,
            # The first voice is cut down to this many characters at a sentence
            # end, so playback starts ~a second after the click instead of after
            # a whole paragraph has been synthesized (0 = keep part 1 whole).
            "first_segment_chars": 40,
            "prompt": (
                "你是语音合成前的朗读稿改写器。把下面的助手回复改写成适合用{language}"
                "自然朗读的口语文本。\n"
                "要求：\n"
                "1. 只输出朗读稿本身，不要解释、标题、Markdown、引号或代码块；\n"
                "2. 不要出现表情符号、颜文字、动作或心理描写（如 *叹气*、（笑））、"
                "括号备注、URL、文件名、代码；\n"
                "3. 保留原意、语气与情绪，可以为了顺口做少量增删，不要添加原文没有的信息；\n"
                "4. 使用{language}口语，长度尽量不超过{max_chars}个字。\n"
                "助手回复：\n{text}"
            ),
            # Appended to ``prompt`` when ``segments`` is on.  The caller
            # splits the reply per voice message, so this asks for a JSON
            # string array instead of prose.
            "segment_prompt": (
                "请把上面的朗读稿按自然的语气停顿分成 1~{max_segments} 段，"
                "每段是一句或几句完整的话，单段不超过 {segment_chars} 个字。\n"
                "只输出一个 JSON 字符串数组，例如 [\"第一段。\", \"第二段。\"]，"
                "不要代码块、不要注释、不要任何解释。"
            ),
            # Let the rewrite model say *how* each part should be read.  The
            # answer becomes a JSON array of {"text", "direction"} objects
            # and every part's direction is sent as the instruction of the
            # speech provider (Doubao / StepFun stepaudio-2.5, 3 / OpenAI
            # gpt-4o understand it; the others ignore it).  Uses its own
            # prompt so the string-array path above stays untouched.
            "direction": False,
            "direction_prompt": (
                "请把上面的朗读稿按自然的语气停顿分成 1~{max_segments} 段，"
                "每段是一句或几句完整的话，单段不超过 {segment_chars} 个字。\n"
                "同时为每一段写一句朗读指导：用中文描述这一段的情绪、语气和语速，"
                "例如「开心地、语速稍快」「温柔地放轻声音」「惊讶地抬高音调」，"
                "要贴合原文的情绪，不要复述朗读稿本身。\n"
                "只输出一个 JSON 数组，每个元素是一个对象，"
                "形如 [{\"text\": \"第一段。\", \"direction\": \"平静地叙述\"}]，"
                "不要代码块、不要注释、不要任何解释。"
            ),
        },
        "direct": {
            # Hard cap for the no-LLM mode (0 = no extra limit).
            "max_chars": 500,
            # sentence = always split at sentence ends (natural pauses even in
            #            a short reply), length = only cut when over the limit.
            "segments": "sentence",
            # Fragments shorter than this are merged into the previous part.
            "min_chars": 8,
        },
    },

    # -------------------------------------------------------------- providers
    # Tried in order; the first one that returns audio wins.  A provider is
    # skipped when its required settings are empty, so leaving several empty is
    # the normal state.
    "providers": {
        "order": ["doubao_v3", "doubao", "deepseek", "stepfun", "openai", "openai_compatible",
                  "gpt_sovits", "local"],
        "doubao_v3": {
            "enabled": True,
            # Seed-TTS 3.0: the voice id goes into the URL path.  Leave empty
            # to use the documented endpoint; a template containing
            # ``{voice_id}`` is honoured as well.
            "base_url": "",
            # Empty reuses ARK_API_KEY.
            "api_key": "",
            # Vivi 3.0; any voice from the Seed-TTS 3.0 voice list works.
            "speaker": "multi_female_vv_v3_uranus_bigtts",
            "language": "auto",
            "format": "mp3",
            "sample_rate": 24000,
            "speed": 1.0,
            "volume": 1.0,
            "instruction": "",
            "extra": {},
            "audio_extra": {},
            "timeout": 120.0,
        },
        "doubao": {
            "enabled": True,
            # Ark Agent Plan dedicated HTTP endpoint; regular Ark/voice URLs
            # use different credentials and must not be substituted here.
            "base_url": "https://openspeech.bytedance.com/api/v3/plan/tts/unidirectional",
            # Empty reuses ARK_API_KEY or an /api/plan/ chat-model key.
            "api_key": "",
            "resource_id": "seed-tts-2.0",
            # Vivi 2.0 supports Chinese, Japanese and automatic multilingual input.
            "speaker": "zh_female_vv_uranus_bigtts",
            "language": "auto",
            "format": "mp3",
            "sample_rate": 24000,
            "speed": 1.0,
            "volume": 1.0,
            "instruction": "",
            "extra": {},
            "audio_extra": {},
            "timeout": 120.0,
        },
        "deepseek": {
            "enabled": True,
            "base_url": "https://api.deepseek.com",
            "endpoint": "/v1/tools/tts",
            # Empty api_key reuses the main / summary model key when its
            # base_url points at api.deepseek.com.
            "api_key": "",
            "voice_id": "stella",
            "format": "wav",
            # http      = POST /v1/tools/tts, audio read as a stream and
            #             written once the last frame lands (default)
            # websocket = wss://…/v1/tools/tts, text pushed in sentence-sized
            #             pieces, PCM frames collected as they render; a
            #             cancel stops the server instead of paying for the
            #             rest of the script.  Needs ``websockets``.
            "transport": "http",
            # Optional explicit socket URL; empty derives it from base_url.
            "ws_url": "",
            # Characters per ``text`` event on the socket.
            "ws_chunk_chars": 120,
            "timeout": 120.0,
        },
        "stepfun": {
            "enabled": True,
            # StepFun open platform.  ``/audio/speech`` on ``stepaudio-3-tts``:
            # the voice is a voice id (official or cloned) and the acting
            # direction travels in ``instruction``.  Voice cloning and
            # auditioning live in the panel's "音色" tab (or the WebUI page).
            "base_url": "https://api.stepfun.com/v1",
            # Empty api_key falls back to STEPFUN_API_KEY / STEP_API_KEY, then
            # to the StepFun model preset in data/models/models.json.
            "api_key": "",
            "model": "stepaudio-3-tts",
            # Official voice id, or the id of a voice cloned in the panel.
            "voice": "yuanqishaonv",
            # Model used by POST /audio/voices (clone) — not by /audio/speech.
            "clone_model": "step-tts-2",
            "response_format": "mp3",
            "sample_rate": 24000,
            "speed": 1.0,
            "volume": 1.0,
            # Global natural-language direction (``stepaudio-2.5`` / ``-3``).
            "instruction": "",
            "text_normalization": "enhanced",
            # Extra request fields, for models/params not covered above.
            "extra": {},
            "timeout": 60.0,
        },
        "openai": {
            "enabled": True,
            "base_url": "https://api.openai.com/v1",
            "api_key": "",
            "model": "gpt-4o-mini-tts",
            "voice": "alloy",
            "response_format": "wav",
            "speed": 1.0,
            "instructions": "",
            "timeout": 120.0,
        },
        "openai_compatible": {
            "enabled": True,
            "base_url": "",
            "api_key": "",
            "model": "",
            "voice": "",
            "response_format": "wav",
            "speed": 1.0,
            "extra": {},
            "timeout": 120.0,
        },
        "gpt_sovits": {
            "enabled": True,
            # GPT-SoVITS ``api_v2.py`` speaks its own protocol: POST /tts with
            # the reference audio on every request.  It is *not* OpenAI
            # compatible, so it cannot go through ``openai_compatible``.
            "base_url": "http://127.0.0.1:9880",
            "endpoint": "/tts",
            # Optional; only needed behind a reverse proxy.
            "api_key": "",
            # Weight files last selected through the panel.  They are only
            # *remembered* here; switching happens over the API.
            "gpt_weights": "",
            "sovits_weights": "",
            # Path on the *GPT-SoVITS server* machine, not this one.
            "ref_audio_path": "",
            "aux_ref_audio_paths": [],
            "prompt_text": "",
            "prompt_lang": "zh",
            # auto / zh / en / ja / ko / yue (v1 has no ``auto``).
            "text_lang": "auto",
            "text_split_method": "cut5",
            "media_type": "wav",
            # 0 = off, 1 = best quality, 2 = balanced, 3 = fastest.
            "streaming_mode": 0,
            "speed_factor": 1.0,
            "top_k": 15,
            "top_p": 1.0,
            "temperature": 1.0,
            "seed": -1,
            "batch_size": 1,
            # Sample rate used only when ``media_type: raw``.
            "sample_rate": 32000,
            "extra": {},
            "timeout": 180.0,
        },
        "local": {
            "enabled": True,
            # Any OpenAI-compatible local server (openedai-speech,
            # CosyVoice, ...).  ``command`` wins over the HTTP endpoint.
            "base_url": "http://127.0.0.1:8000/v1",
            "api_key": "local",
            "model": "tts-1",
            "voice": "alloy",
            "response_format": "wav",
            "timeout": 120.0,
            # Local CLI fallback, e.g.
            #   piper --model ja_JP-test-medium.onnx --output_file {output}
            # {input} = temp file with the text, {output} = output path,
            # {language} = target language code.  Text is also passed on stdin.
            "command": "",
        },
    },

    # ------------------------------------------------------------------ audio
    "audio": {
        # silk = QQ native voice (needs ``pilk``); mp3 = hand the bot an mp3 and
        # let NapCat/LLOneBot convert it.
        "qq_format": "silk",
        "sample_rate": 24000,
        "convert_mp3": True,
        "mp3_bitrate": "64k",
        # Minimum lead-in silence (ms) prepended to every segment: TTS engines
        # often start at ~1 ms, which players cut off while opening the output.
        "leading_silence_ms": 120,
        # Long scripts are split into several voice messages.
        "split_chars": 170,
        "max_voices": 3,
        # Synthesize part N+1 while part N is being uploaded, so a three-part
        # reply does not serialize "synth, send, synth, send…".
        "pipeline": True,
        "max_seconds": 120,
        "cache": {
            "enabled": True,
            "max_items": 200,
        },
    },

    # --------------------------------------------------------------- delivery
    "delivery": {
        "qq": True,
        # Outside QQ, publish the audio through file_share and return a link
        # the model can paste into its reply.
        "webui_link": True,
        "link_template": "🎧 语音：{url}",
    },

    # -------------------------------------------------------------------- web
    # WebUI only: a small speaker button under every assistant bubble.  It is
    # served by the generic plugin bridge (``/api/plugin-api/tts/speak``) and
    # never posts anything into a chat.
    "web": {
        # Show the button (the frontend also hides it while the plugin is off).
        "button": True,
        # follow = obey ``text.mode`` (default LLM rewrite)
        # direct = read the reply in its own language, no extra model call
        # llm    = always rewrite into ``language`` before speaking
        "mode": "follow",
        # Overrides ``text.target_language`` for this button ("" = same).
        "language": "",
        # Replies longer than this get no button (0 = no limit).
        "max_chars": 1200,
        # Play part 1 while part 2 is still being synthesized.  Off: synthesize
        # everything first and hand the browser the whole list at once.
        "stream": True,
    },

    # ------------------------------------------------------------------ media
    # Playback server for the WebUI speaker button.  Read-aloud segments used to
    # be published through ``file_share``, i.e. copied into
    # ``data/plugin_data/file_share/served/`` where they showed up in the file
    # browser next to real deliverables and buried them.  They now live in
    # their own directory behind their own server: no listing, auto expiry, and
    # nothing to do with ``send_file`` output.
    "media": {
        "enabled": True,
        # Bind address for the playback server (0.0.0.0 = LAN reachable).
        "host": "0.0.0.0",
        "port": 6703,
        # Address the browser can actually reach (LAN IP / domain).  Empty
        # falls back to ``http://127.0.0.1:{port}``, which only works when the
        # WebUI is opened on this machine.
        "public_base_url": "",
        # Optional token; when set, playback URLs carry ``?token=...``.
        "token": "",
        # Playback files are a cache: drop them after this many seconds ...
        "keep_seconds": 86400,
        # ... and never keep more than this many (0 = no limit).
        "keep_count": 500,
        # Fall back to ``file_share`` if this server could not start (missing
        # fastapi/uvicorn, busy port).  Set false to never touch file_share.
        "fallback_file_share": True,
    },

    # ------------------------------------------------------------------ panel
    # A small self-hosted control panel (like the QQ one) with the provider
    # settings, a GPT-SoVITS console and a test-synthesis page.  It is served
    # by its own uvicorn thread; ``--no-tts-panel`` disables it for one run.
    "panel": {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 6702,
    },
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    """Read ``config.yaml`` and merge it over the defaults."""
    cfg_path = Path(path) if path else _CONFIG_PATH
    user_cfg: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            import yaml
            with open(cfg_path, "r", encoding="utf-8") as fh:
                user_cfg = yaml.safe_load(fh) or {}
        except Exception as exc:
            log.error(_i18n_t("tts_2457d15e68", "读取 tts 配置失败 %s: %s"), cfg_path, exc)
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    # ``config_ui`` only drives the WebUI page; the plugin never reads it.
    user_cfg.pop("config_ui", None)
    return _deep_merge(DEFAULT_CONFIG, user_cfg)


def resolve_paths(config: Dict[str, Any]) -> Dict[str, Path]:
    raw = str(config.get("data_dir") or "").strip()
    root = Path(raw).expanduser() if raw else _DEFAULT_DATA_DIR
    if not root.is_absolute():
        root = (_PROJECT_ROOT / root).resolve()
    paths = {
        "root": root,
        "cache": root / "cache",
        "tmp": root / "tmp",
        "out": root / "out",
        # Served to the browser by ``plugins/tts/media.py``; a pruned cache.
        "media": root / "web_audio",
    }
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    return paths


def config_mtime() -> float:
    try:
        return _CONFIG_PATH.stat().st_mtime
    except OSError:
        return 0.0


def config_path() -> Path:
    return _CONFIG_PATH
