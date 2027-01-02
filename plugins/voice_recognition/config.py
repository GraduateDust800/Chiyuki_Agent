"""voice_recognition 插件配置。

配置位于 ``plugins/config/voice_recognition/config.yaml``；下载/缓存落在
``data/plugin_data/voice_recognition/``。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("voice_recognition")

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("voice_recognition")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "voice_recognition" / "config.yaml"
_DEFAULT_DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "voice_recognition"


DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "debug": False,
    "data_dir": "",

    "asr": {
        # doubao：火山方舟 Agent Plan 的豆包流式语音识别 2.0
        # openai：OpenAI 兼容的 /v1/audio/transcriptions（SiliconFlow / OpenAI 等）
        # local ：faster-whisper 本地识别（需自行安装 faster-whisper）
        # off   ：禁用
        "provider": "openai",
        # 目标语言：zh / en / auto（留空为 auto）
        "language": "zh",
        # 可选的转写提示词，帮助模型识别专有名词
        "prompt": "",
        # 腾讯下载链接默认带 format=amr（会被服务端转码成 8kHz/5.15kbps 的
        # AMR-NB，音质很糊）。开启后先尝试去掉 format=amr 拿原始 SILK（24kHz），
        # 失败再退回原链接。后台播放与 ASR 都会因此清晰很多。
        "prefer_original": True,
        # QQ 语音是 SILK v3，接口无法直接识别；开启后先本地解码成 WAV 再送 ASR
        "decode_silk": True,
        # SILK 解码后的采样率（QQ 语音通常为 24000）
        "silk_sample_rate": 24000,
        # LLOneBot / NapCat 常把语音转成 AMR-NB；开启后同样先解码成 WAV
        "decode_amr": True,
        # AMR-NB 原始只有 8kHz，解码后重采样到这个采样率
        "amr_sample_rate": 16000,
        # 送识别前把采样率低于该值的 WAV 重采样上来（0 = 关闭）。
        # 例：SiliconFlow 的 XingChenGSR-V1.0 只接受 ≥16k，8k 直接返回 500。
        "min_sample_rate": 16000,
        "doubao": {
            # Agent Plan high-accuracy, non-streaming-output WebSocket mode.
            "ws_url": "wss://openspeech.bytedance.com/api/v3/plan/sauc/bigmodel_nostream",
            # Empty reuses the summary model's dedicated Agent Plan key.
            "api_key": "",
            "resource_id": "volc.seedasr.sauc.duration",
            # SAUC uses bigmodel here; resource_id selects Doubao ASR 2.0.
            "model": "bigmodel",
            "segment_ms": 200,
            "realtime": False,
            "enable_itn": True,
            "enable_punc": True,
            "enable_ddc": False,
            "timeout": 120.0,
        },
        "openai": {
            # 留空 base_url/api_key 自动复用 config.json 的 summary 模型端点
            "base_url": "",
            "api_key": "",
            # 常见可选：whisper-1 / FunAudioLLM/SenseVoiceSmall
            "model": "whisper-1",
            "timeout": 120.0,
            "response_format": "json",
        },
        "local": {
            "model": "small",
            "device": "cpu",
            "compute_type": "int8",
            "download_root": "",
        },
    },

    # ASR 之后的 LLM 二次校对：修正同音字、专有名词误写和标点断句。
    # 要求模型返回 JSON（{"text": "..."}），解析或请求失败时回退原始转写。
    "llm_fix": {
        "enabled": True,
        # 以下三项留空时复用 config.json 的 summary_model
        "base_url": "",
        "api_key": "",
        "model": "",
        "timeout": 30.0,
        "temperature": 0.0,
        "max_tokens": 1024,
        # 自定义校对提示词（留空使用内置提示词）
        "prompt": "",
    },

    "cache": {
        # 按音频内容哈希缓存转写结果，避免重复计费
        "enabled": True,
        "max_items": 500,
    },

    # QQ 语音自动识别
    "qq": {
        "enabled": True,
        # 转写失败时的占位文本（留空则保持 [语音]）
        "fallback_text": "",
        # 超过该秒数的语音跳过识别，0 不限制
        "max_seconds": 120,
    },

    "server": {
        # 语音插件不提供独立页面，这里仅保留开关以便将来扩展
        "enabled": False,
        "host": "127.0.0.1",
        "port": 8095,
        "token": "",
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
    cfg_path = Path(path) if path else _CONFIG_PATH
    user_cfg: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            import yaml
            with open(cfg_path, "r", encoding="utf-8") as fh:
                user_cfg = yaml.safe_load(fh) or {}
        except Exception as exc:  # pragma: no cover
            log.error(_i18n_t("voice_recognition_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    return _deep_merge(DEFAULT_CONFIG, user_cfg)


def resolve_paths(config: Dict[str, Any]) -> Dict[str, Path]:
    raw = str(config.get("data_dir") or "").strip()
    base = Path(raw).expanduser() if raw else _DEFAULT_DATA_DIR
    persona = "".join(c for c in str(config.get("persona_id") or "") if c.isalnum() or c in "_-")
    if persona:
        base = base / persona
    return {"base": base, "cache": base / "asr_cache.json", "tmp": base / "tmp"}
