"""LLM-based reply segmentation.

When enabled, a finished reply is handed to a separate model that decides
whether it should go out as one message or several, and returns the split as
JSON. The adapter validates the result (the segments must reassemble into the
original text) and falls back to the rule-based :mod:`.segmentation` whenever
the model is unconfigured, disabled, or returns something unusable.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

import json
import re
from typing import Any, Dict, List, Optional

from src.config import ModelConfig
from src.models import SummaryModelClient

from src.logger import get_logger

log = get_logger("qq_adapter")


def _extract_json(text: str) -> Any:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    match = re.search(r"[\[{].*[\]}]", text, re.DOTALL)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except Exception:
        return None


def _normalize(text: str) -> str:
    """Collapse all whitespace so stricter formatting differences are ignored."""
    return re.sub(r"\s+", "", text or "")


class ReplySegmenter:
    DEFAULT_SYSTEM = (
        _i18n_t("qq_adapter_f7e150a0a4", "你是聊天回复的分段模块，负责把一条已经写好的回复切成若干条要连续发送的"
        "聊天消息。你只输出一个 JSON 对象，不要输出任何解释或多余文字。")
    )

    def __init__(self, client: SummaryModelClient, cfg: Dict[str, Any]):
        self.client = client
        self.cfg = cfg or {}
        params = self.cfg.get("params") or {}
        self.temperature = float(params.get("temperature", 0.3) or 0.3)
        self.max_tokens = int(params.get("max_tokens", 1024) or 1024)
        self.system_prompt = str(self.cfg.get("system_prompt") or "") or self.DEFAULT_SYSTEM

    def segment(self, text: str, max_segments: int = 3) -> Optional[List[str]]:
        """Return the messages to send, or ``None`` to fall back to rules."""
        text = (text or "").strip()
        if not text:
            return []
        if max_segments < 1:
            max_segments = 1

        try:
            raw = self.client.summarize(
                self.system_prompt,
                self._build_user(text, max_segments),
                temperature=self.temperature,
                max_tokens=self.max_tokens,
            )
        except Exception as exc:
            log.error(_i18n_t("qq_adapter_51ecf241cd", "分段模型调用失败: {0}", (exc)))
            return None

        data = _extract_json(raw)
        if isinstance(data, list):
            return self._validate_text(text, data, max_segments)
        if not isinstance(data, dict):
            # Falling back to rule segmentation is the designed behaviour, not
            # a failure: an empty body (upstream truncation / rate limit) or a
            # prose answer used to be logged at ERROR, which made a normal
            # fallback look like a broken segmenter in the logs.
            if not str(raw or "").strip():
                log.warning(_i18n_t("qq_adapter_2b7ac41f9d",
                                    "分段模型返回空内容，已回退到规则分段"))
            else:
                log.warning(_i18n_t("qq_adapter_9c4e6d1b83",
                                    "分段模型返回无法解析，已回退到规则分段: {0}"),
                            str(raw)[:200])
            return None

        if not data.get("segment"):
            return [text]

        return self._validate_text(text, data.get("segments"), max_segments)

    def _validate_text(self, original: str, segments: Any,
                       max_segments: int) -> Optional[List[str]]:
        """Keep the model's split only if it is a lossless partition."""
        if not isinstance(segments, list):
            return None
        cleaned = [str(s).strip() for s in segments if str(s or "").strip()]
        if not cleaned:
            return None
        if len(cleaned) > max_segments:
            return None
        if _normalize("".join(cleaned)) != _normalize(original):
            log.warning(_i18n_t("qq_adapter_57c4b9e049", "分段模型改动/丢失了原文，回退到规则分段"))
            return None
        return cleaned

    def _build_user(self, text: str, max_segments: int) -> str:
        return (
            _i18n_t("qq_adapter_8f16fad4ce", "请判断下面这条回复是否需要分成多条消息发送，并按需切分。\n\n【回复正文】\n{0}\n\n只输出如下 JSON：\n{{\"segment\": true/false, \"segments\": [\"第一段\", \"第二段\"], \"reason\": \"简要理由\"}}\n规则：\n- 只能原样切分正文，禁止改写、增删、润色或调整顺序；把所有 segments 按顺序拼接后必须与正文完全一致（首尾空白可忽略）。\n- 如果分段不自然（例如回复很短、只有一句话，或本来就是完整一体的内容），返回 {{\"segment\": false, \"segments\": [\"<完整正文>\"]}}。\n- 如果需要分段，segment=true，并按自然语义边界切分，最多 {1} 段。\n- 绝不要在成对的括号、引号内部切分，也不要在逗号处把一句话切断；每段要能独立读懂。\n- 不要在段与段之间留下多余空行。\n- 只输出 JSON。", (text), (max_segments))
        )


def build_segmenter(cfg: Dict[str, Any], app_config: Any) -> Optional[ReplySegmenter]:
    """Create a :class:`ReplySegmenter` from config, falling back to the main model."""
    if not cfg or not cfg.get("enabled"):
        return None

    api_key = str(cfg.get("api_key") or "")
    base_url = str(cfg.get("base_url") or "")
    model = str(cfg.get("model") or "")
    if app_config is not None and not (api_key and base_url and model):
        main = app_config.main_model
        api_key = api_key or main.api_key
        base_url = base_url or main.base_url
        model = model or main.model

    if not (api_key and base_url and model):
        log.warning(_i18n_t("qq_adapter_dba2b7f25a", "分段模型配置不完整，已禁用（使用规则分段）"))
        return None

    params = cfg.get("params") or {}
    model_config = ModelConfig(
        api_key=api_key,
        base_url=base_url.rstrip("/"),
        model=model,
        params={
            "temperature": params.get("temperature", 0.3),
            "max_tokens": params.get("max_tokens", 1024),
        },
    )
    client = SummaryModelClient(model_config)
    timeout = cfg.get("timeout")
    if timeout:
        try:
            client.client.timeout = float(timeout)
        except Exception:
            pass
    return ReplySegmenter(client, cfg)
