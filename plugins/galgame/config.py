"""Configuration for the ``galgame`` (视觉小说) plugin.

Defaults live in code; ``plugins/config/galgame/config.yaml`` overrides them.
The plugin is self-contained: its own FastAPI server serves a Vue 3 frontend,
its own save store keeps scene progress, and image generation reuses the
credentials of the ``image_gen`` plugin (or the ``IMAGE_*`` environment
variables) so a single API key powers both.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("galgame")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "galgame" / "config.yaml"
DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "galgame"
SAVES_DIR = DATA_DIR / "saves"
GENERATED_DIR = DATA_DIR / "generated"
AUDIO_DIR = DATA_DIR / "audio"
DYNAMIC_DIR = DATA_DIR / "dynamic"
# Finished playthroughs ("场景回顾"), one JSON document per run per story.
REPLAYS_DIR = DATA_DIR / "replays"
TTS_DIR = DATA_DIR / "tts"
# Stories written by the assistant through the ``galgame_*`` authoring tools.
# Kept under data/ (git-ignored) so updates never touch them and they can
# never overwrite a story bundled under plugins/galgame/story/.
USER_STORY_DIR = DATA_DIR / "stories"
STATIC_DIR = Path(__file__).resolve().parent / "static"
STORY_DIR = Path(__file__).resolve().parent / "story"
# Model presets managed by the WebUI ("模型切换"): data/models/models.json.
MODELS_PATH = _PROJECT_ROOT / "data" / "models" / "models.json"

DEFAULT_CONFIG: Dict[str, Any] = {  # i18n: keep
    "enabled": True,
    # ---- HTTP server (the plugin's own frontend) --------------------------
    "server": {
        "host": "0.0.0.0",
        "port": 8096,
        # Open the game in the default browser on first startup.
        "open_browser": False,
    },
    # ---- Story / dialogue -------------------------------------------------
    "story": {
        # Story id under plugins/galgame/story/<id>.json (without extension).
        "default": "default",
        # How many recent lines to replay into the model context.
        "replay_messages": 24,
        # Fallback reply when the model is unavailable.
        "offline_reply": "（千雪歪了歪头，耳朵轻轻抖了一下）……信号好像有点飘，能再说一次吗？",
    },
    # ---- Character --------------------------------------------------------
    "character": {
        "name": "猫宫千雪",
        "display_name": "千雪",
        # Spoken-name used inside prompts; affects nothing else.
        "address_user": "主人",
        # Emotion labels the frontend can render. Order matters: the first
        # label is the neutral fallback.
        "emotions": ["normal", "smile", "shy", "sad", "surprised", "angry", "think"],
        # Default StepFun voice; a story's own ``character.voice`` wins, and
        # ``tts.voice`` is the fallback for stories that leave it empty.
        "voice": "",
        # Fixed appearance description for sprite generation; emotion
        # fragments are appended by the plugin.
        "sprite_prompt": "",
    },
    # ---- Language ---------------------------------------------------------
    # Only two languages are offered: Simplified Chinese and Japanese.
    # ``ui``  — what the player reads (built-in scripts are translated on
    #           demand; AI continuations are written in it).
    # ``tts`` — what the voice reads. When the line on screen is not in this
    #           language it is translated in character (never rewritten).
    # Both are initial values: the in-game settings panel writes
    # data/plugin_data/galgame/settings.json and always wins afterwards.
    "language": {
        "ui": "zh",
        "tts": "ja",
    },
    # ---- Text generation model (free chat / continuation / suggestions) ----
    "llm": {
        # ``follow_main`` — reuse config.json's main_model (default)
        # ``preset``      — use a named preset from data/models/models.json
        # ``custom``      — use api_key / base_url / model below
        "provider": "follow_main",
        "preset": "",
        "api_key": "",
        "base_url": "",
        "model": "",
        # Extra request params merged over the resolved model's params. A key
        # set to null is removed (so {"thinking": null} drops inherited
        # thinking options instead of trying to send them).
        "params": {},
        # 0 / empty = keep the model's own timeout (seconds).
        "timeout": 0,
        # null = keep the model's own retry count.
        "max_retries": None,
    },
    # ---- Finished runs ("场景回顾") ---------------------------------------
    "replay": {
        # Archive the whole playthrough when the story reaches an ending, so
        # "再读一遍" can start clean without taking the story just played.
        "enabled": True,
        # How many archived runs to keep per story (oldest are removed first).
        "max_keep": 30,
    },
    # ---- Auto illustration ------------------------------------------------
    "autodraw": {
        "enabled": True,
        # Reuse image_gen credentials by default.
        "use_image_gen_config": True,
        "api_key": "",
        "base_url": "",
        "model": "",
        "timeout": 180,
        # Backgrounds are wide; sprites are portrait. These defaults are in
        # the resolution allow-list of MOSS-Image / SiliconFlow; if you change
        # them keep to: 1024x1024, 832x1216, 1216x832, 896x1152, 1152x896,
        # 768x1344, 1344x768, 1568x672. Other sizes fall back automatically.
        "background_size": "1216x832",
        "sprite_size": "896x1152",
        # Sprites are painted on a flat backdrop and keyed out locally, so the
        # bust can sit in the corner of the dialogue box without a card.
        "sprite_cutout": True,
        "sprite_key_color": "#00b140",
        "num_inference_steps": 28,
        "guidance_scale": 7,
        "negative_prompt": (
            "lowres, bad anatomy, bad hands, text, error, missing fingers, "
            "extra digit, fewer digits, cropped, worst quality, low quality, "
            "normal quality, jpeg artifacts, signature, watermark, username, blurry"
        ),
        # Shared style suffix appended to every generated prompt.
        "style_suffix": (
            "，日系视觉小说插画风格，细腻色彩，高质量，干净构图，无文字"
        ),
        # Cap the number of generated images kept on disk (0 = unlimited).
        "max_images": 200,
        # A CG is a full illustration, not a background: it gets its own size
        # and its own extra negatives (watermarks, comic panels, broken hands).
        "cg_size": "1344x768",
        "cg_negative_prompt": "",
        # Reuse a picture whose prompt is nearly identical to a recent one, so
        # a hallway described in two slightly different ways is not repainted.
        "reuse_similar": True,
        "reuse_ratio": 0.72,
        # Warm the cache while the player is still on the title screen.
        "prefetch": True,
        "prefetch_backgrounds": 4,
        "prefetch_sprites": ["normal", "smile", "sad", "surprised"],
    },
    # ---- Audio ------------------------------------------------------------
    "audio": {
        # Prefer the Blue Archive pack when it has been fetched; otherwise the
        # procedurally synthesised cues are used.
        "use_blue_archive": True,
        # Initial slider positions of the in-game settings panel (0..1). The
        # player's own values in data/plugin_data/galgame/settings.json win.
        "bgm_volume": 0.35,
        "sfx_volume": 0.6,
    },
    # ---- Character voice (StepFun TTS / existing tts plugin) --------------
    "tts": {
        "enabled": True,
        # ``auto``     — StepFun when a StepFun key can be found, else the tts plugin
        # ``stepfun``  — always StepFun (``/audio/speech``)
        # ``plugin``   — always the existing ``plugins/tts`` provider chain
        "provider": "auto",
        # StepFun open platform. Leave api_key empty to reuse the key of the
        # StepFun model preset in data/models/models.json.
        "api_key": "",
        "base_url": "https://api.stepfun.com/v1",
        "model": "stepaudio-3-tts",
        "voice": "yuanqishaonv",
        # Voice cloning (POST /files -> POST /audio/voices).
        "clone_model": "step-tts-2",
        "response_format": "mp3",
        "sample_rate": 24000,
        "speed": 1.0,
        "volume": 1.0,
        "timeout": 60,
        # Keep at most this many synthesized clips on disk (0 = unlimited).
        "cache_max": 600,
        # Start reading a line aloud as soon as it appears.
        "auto_play": True,
        # Global natural-language direction handed to stepaudio-3-tts.
        "instruction": "用温柔、轻快、带一点俏皮的少女语气朗读，像在跟喜欢的人说话，语速自然。",
        # Let the *model* add its own direction per line (the ``delivery``
        # field of a continuation). Only the stepaudio-2.5 / stepaudio-3
        # series accept an ``instruction``; elsewhere it is dropped.
        "line_instruction": True,
        # Per-emotion direction appended to the global instruction.
        "emotion_instructions": {
            "normal": "语气平静温柔。",
            "smile": "嘴角带着笑意，声音轻快。",
            "happy": "开心得语调上扬，尾音带着笑。",
            "shy": "害羞地小声说话，气息有点不稳。",
            "sad": "声音低下去，带一点鼻音。",
            "surprised": "惊讶地轻轻吸气，语速变快。",
            "angry": "鼓起脸颊，语气带着不服气。",
            "think": "若有所思地放慢语速。",
            "love": "声音软下来，像在耳边低语。",
            "question": "带着疑问的上扬尾音。",
            "sigh": "轻轻叹气，语气放松。",
            "sweat": "尴尬地干笑，语速有点乱。",
            "awkward": "局促地吞吞吐吐。",
            "speechless": "无奈地停顿一下。",
            "shock": "震惊得失声。",
            "disgust": "嫌弃地皱眉说话。",
        },
        # Used by the plugin provider: TTS plugins dislike long inputs.
        "plugin_max_chars": 180,
    },
    # ---- AI continuation --------------------------------------------------
    "branch": {
        "enabled": True,
        # How many improvised beats to keep per story (disk cap).
        "max_nodes": 600,
        # Recent dialogue lines replayed into the branching prompt.
        "context_messages": 16,
        # Rolling "story so far" summary: keeps long storylines coherent
        # without paying for a bigger replay window. One cheap LLM call is
        # spent only every ``update_every`` new lines beyond the window.
        "memory": {
            "enabled": True,
            "update_every": 8,
            "max_chars": 300,
        },
        # How many options the model should invent.
        "options": 3,
        # Fallback beat when the model is unavailable.
        "offline_text": "（她眨了眨眼，像是在重新组织语言）……唔，那我们换个话题，好不好？",
        # Let improvised beats move to a new background when the story does
        # (a walk to the kitchen, dusk turning into night, rain starting...).
        "scene_change": True,
        # Two scene descriptions this similar are treated as the same place,
        # so an improvised beat never pays for a duplicate illustration.
        "scene_reuse_ratio": 0.72,
        # Let the model write a third-person narration line that carries the
        # scene between the player's action and the heroine's reply.
        "narration": True,
        # Let the model pick the background-music mood of the beat
        # (theme / rain / festival / silence).
        "music": True,
        # Let the model paint people into the picture. Off = backgrounds only
        # (the heroine is always shown as her own sprite).
        "cg": True,
        # A CG stays on screen while the beats keep revisiting the same frame.
        # After this many beats it retires and the sprite comes back — a CG
        # that never leaves freezes the stage and stops the model from
        # considering new ones. 0 = show a CG for a single beat only.
        "cg_max_hold": 3,
        # Minimum beats between two CGs. Requests closer than this are dropped
        # (so the model cannot turn every scene into an illustration).
        "cg_min_gap": 3,
        # Expand a short chosen option into what the player actually does
        # before it is fed back to the model as the next beat's cause.
        "refine": {
            "enabled": True,
        },
        # "Give me a few ideas": ask the model what the *player* could do next.
        "suggest": {
            "enabled": True,
            # How many ideas to ask for (2..4).
            "count": 3,
            # Used when the model cannot be reached, so the button still helps.
            "offline": [
                "轻轻握住她的手",
                "笑着把话题岔开",
                "什么也不说，安静地看着她",
            ],
        },
    },
    # ---- Tools / commands -------------------------------------------------
    # ``false`` keeps /galgame but stops exposing the ``open_galgame`` tool to
    # the model (some players dislike the agent advertising the game).
    "tools": True,
    # Authoring tools (galgame_story_guide / galgame_write_story / …) let the
    # assistant write its own stories. Independent from ``tools`` so turning
    # off the gateway does not disable authoring.
    "story_tools": True,
}


SUPPORTED_LANGUAGES = ("zh", "ja")


def normalise_language(value: Any, default: str = "zh") -> str:
    """Map user/config values to ``zh`` or ``ja`` (aliases allowed)."""
    raw = str(value or "").strip().lower()
    if raw in ("zh", "zh-cn", "zh_cn", "cn", "chinese", "chinese simplified",
               "中文", "简体中文", "汉语", "国语"):
        return "zh"
    if raw in ("ja", "jp", "ja-jp", "ja_jp", "japanese", "日语", "日文",
               "日本語", "にほんご"):
        return "ja"
    return default if default in SUPPORTED_LANGUAGES else "zh"


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    cfg_path = Path(path) if path else CONFIG_PATH
    user_cfg: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            import yaml

            with open(cfg_path, "r", encoding="utf-8") as fh:
                user_cfg = yaml.safe_load(fh) or {}
        except Exception as exc:  # pragma: no cover - best effort
            log.error("读取 galgame 配置失败 %s: %s", cfg_path, exc)  # i18n: keep
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    cfg = _deep_merge(DEFAULT_CONFIG, user_cfg)
    _apply_env(cfg)
    language = cfg.setdefault("language", {})
    if not isinstance(language, dict):
        language = {}
        cfg["language"] = language
    language["ui"] = normalise_language(language.get("ui"), "zh")
    language["tts"] = normalise_language(language.get("tts"), "ja")
    return cfg


def _apply_env(cfg: Dict[str, Any]) -> None:
    draw = cfg.setdefault("autodraw", {})
    if not str(draw.get("api_key") or "").strip():
        draw["api_key"] = os.getenv("IMAGE_API_KEY", "")
    if not str(draw.get("base_url") or "").strip():
        draw["base_url"] = os.getenv("IMAGE_BASE_URL", "")
    if not str(draw.get("model") or "").strip():
        draw["model"] = os.getenv("IMAGE_MODEL", "")

    tts = cfg.setdefault("tts", {})
    if not str(tts.get("api_key") or "").strip():
        tts["api_key"] = (os.getenv("STEPFUN_API_KEY", "")
                          or os.getenv("STEP_API_KEY", ""))
    if not str(tts.get("base_url") or "").strip():
        tts["base_url"] = os.getenv("STEPFUN_BASE_URL", "")


def _stepfun_key_from_models() -> Dict[str, str]:
    """Find a StepFun key in the model-preset store the WebUI maintains.

    A working install usually already has a ``step-5`` preset pointing at
    ``api.stepfun.com``; asking the player to paste the same key a second time
    just to hear a line read aloud would be silly.
    """
    path = _PROJECT_ROOT / "data" / "models" / "models.json"
    try:
        import json

        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        return {}
    active = str(data.get("active") or "")
    ordered = sorted(
        models,
        key=lambda item: 0 if str(item.get("id") or "") == active else 1,
    )
    for item in ordered:
        if not isinstance(item, dict):
            continue
        base = str(item.get("base_url") or "")
        key = str(item.get("api_key") or "").strip()
        if key and "stepfun" in base:
            return {"api_key": key, "base_url": base or "https://api.stepfun.com/v1"}
    return {}


def _stepfun_key_from_tts_plugin() -> Dict[str, str]:
    """Check the existing ``tts`` plugin for a StepFun-compatible provider."""
    try:
        from plugins.tts.config import load_config as load_tts_config

        cfg = load_tts_config()
    except Exception:
        return {}
    providers = cfg.get("providers") or {}
    for name in ("stepfun", "openai_compatible", "openai"):
        block = providers.get(name)
        if not isinstance(block, dict):
            continue
        base = str(block.get("base_url") or "")
        key = str(block.get("api_key") or "").strip()
        if key and "stepfun" in base:
            return {"api_key": key, "base_url": base}
    return {}


def tts_credentials(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve everything :mod:`plugins.galgame.tts` needs to call StepFun.

    Order: this plugin's own block -> environment -> the ``tts`` plugin ->
    the WebUI model-preset store. The first key found wins; the base URL and
    model keep their own defaults so a partial override (just a key) works.
    """
    tts = cfg.get("tts", {}) or {}
    api_key = str(tts.get("api_key") or "").strip()
    base_url = str(tts.get("base_url") or "").strip()
    model = str(tts.get("model") or "").strip()

    if not api_key:
        found = _stepfun_key_from_tts_plugin() or _stepfun_key_from_models()
        api_key = str(found.get("api_key") or "").strip()
        base_url = base_url or str(found.get("base_url") or "").strip()

    return {
        "api_key": api_key,
        "base_url": base_url or "https://api.stepfun.com/v1",
        "model": model or "stepaudio-3-tts",
        "clone_model": str(tts.get("clone_model") or "step-tts-2").strip(),
        "timeout": float(tts.get("timeout") or 60),
    }


def image_credentials(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve the image API credentials.

    Prefer this plugin's own ``autodraw`` block, then (when
    ``use_image_gen_config`` is on) the ``image_gen`` plugin's config so a
    working setup does not have to be duplicated, then the environment.
    """
    draw = cfg.get("autodraw", {}) or {}
    api_key = str(draw.get("api_key") or "").strip()
    base_url = str(draw.get("base_url") or "").strip()
    model = str(draw.get("model") or "").strip()
    timeout = float(draw.get("timeout") or 180)

    if draw.get("use_image_gen_config", True):
        try:
            from plugins.image_gen.config import load_config as load_image_config

            image_cfg = load_image_config()
            api = image_cfg.get("api", {}) or {}
            api_key = api_key or str(api.get("api_key") or "").strip()
            base_url = base_url or str(api.get("base_url") or "").strip()
            model = model or str(api.get("model") or "").strip()
            if not draw.get("timeout"):
                timeout = float(api.get("timeout") or timeout)
        except Exception:
            pass

    return {
        "api_key": api_key,
        "base_url": base_url or "https://api.siliconflow.cn/v1",
        "model": model or "Kwai-Kolors/Kolors",
        "timeout": timeout,
    }
