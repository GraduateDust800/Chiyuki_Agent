"""Vision helpers: turn images into text via a dedicated vision model.

Used when the main chat model cannot see images. Any image reference (http URL,
``file://`` URI, local path or existing ``data:`` URI) is normalised to a data
URI and sent to an OpenAI-compatible vision endpoint, which returns a short
description. Callers then inject ``[图片：<description>]`` into the prompt.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import base64
import mimetypes
import re
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

import requests

from src.image_inputs import expand_image
from src.logger import get_logger
from src.usage import extract_cache_tokens, usage_stats

log = get_logger("vision")

DEFAULT_PROMPT = (
    "请简洁地描述这张图片的关键内容：主体、场景、可见文字（原样列出）、"
    "以及可能对对话有用的细节。只输出描述本身，不要客套话。"
    "注意：如果图片中包含连续重复的字符或刷屏文本（如连续问号、重复的系统提示等），"
    "请直接概括（例如：[大量重复字符] 或 [刷屏文本]），绝对不要逐字转录，避免陷入重复。"
)

# Prompt used when several frames of *one* animation travel together in a
# single request. The model must answer once for the whole animation instead
# of captioning every frame: the chat model only needs the motion, and N
# numbered one-frame captions bury it.
_DEFAULT_GIF_PROMPT = (
    "下面这 {count} 张图片不是彼此独立的照片，而是同一段动图按时间顺序抽取的"
    "连续帧。请把它们当作一段连续动画来理解，只输出一条整体描述：画面主体、"
    "动作或变化过程（从哪里变到哪里）、场景、可见文字（原样列出）。"
    "不要逐帧分开描述，也不要输出“第 N 帧”这类编号。"
)

# 参数拆分逻辑与 openai SDK 关键字白名单统一放在 src/openai_params.py，
# 与摘要模型（src/models.py）共用，避免厂商私有字段导致 SDK 抛
# "unexpected keyword argument"。
from src.openai_params import SDK_CREATE_KWARGS, split_sdk_params

# 兼容旧名字（仓库内已无其它引用，保留以防插件侧调用）
_SDK_CREATE_KWARGS = SDK_CREATE_KWARGS
_split_params = split_sdk_params


def main_supports_vision(app_config) -> bool:
    try:
        return bool(getattr(app_config.main_model, "supports_vision", False))
    except Exception:
        return False


def _guess_mime(ref: str, fallback: str = "image/png") -> str:
    path = urlparse(ref).path if "://" in ref else ref
    mime, _ = mimetypes.guess_type(path)
    return mime or fallback


def to_data_uri(ref: str) -> Optional[str]:
    """Normalise an image reference to a ``data:`` URI (or return None)."""
    if not ref:
        return None
    ref = ref.strip()
    if ref.startswith("data:"):
        return ref

    if ref.startswith(("http://", "https://")):
        try:
            resp = requests.get(ref, timeout=20)
            resp.raise_for_status()
            mime = resp.headers.get("Content-Type", "").split(";")[0] or _guess_mime(ref)
            data = resp.content
        except Exception:
            return None
    else:
        if ref.startswith("file://"):
            ref = urlparse(ref).path
        path = Path(ref)
        if not path.is_file():
            return None
        mime = _guess_mime(str(path))
        try:
            data = path.read_bytes()
        except Exception:
            return None

    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _record_usage(model: str, role: str, response) -> None:
    """Record token usage when the endpoint reports it."""
    usage = getattr(response, "usage", None)
    if usage is None:
        return
    prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
    cache_hit, cache_miss = extract_cache_tokens(usage, prompt_tokens)
    usage_stats.record_tokens(
        model,
        role,
        prompt_tokens,
        getattr(usage, "completion_tokens", 0) or 0,
        cache_hit,
        cache_miss,
    )


def _message_text(message) -> str:
    """Visible answer text of a completion message (``content`` only)."""
    if message is None:
        return ""
    return (getattr(message, "content", "") or "").strip()


def _message_reasoning(message) -> str:
    """``reasoning_content`` of a thinking model, or ``""``."""
    if message is None:
        return ""
    return (getattr(message, "reasoning_content", "") or "").strip()


def _reasoning_fallback(reasoning: str) -> str:
    """Last-resort description built from a model's chain of thought.

    Only used when both the visible channel and the thinking-disabled retry
    came back empty. The tail paragraph is kept because a truncated CoT ends
    where the actual observation would have been written.
    """
    text = re.sub(r"</?think>", "", reasoning or "").strip()
    if not text:
        return ""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    tail = paragraphs[-1] if paragraphs else text
    return tail[:1024]


def _normalize_timeout(value):
    """Coerce a config ``timeout`` value into something httpx accepts.

    ``config.json`` commonly stores ``[connect, read]``; the OpenAI SDK hands
    the value straight to httpx, which accepts a tuple but *not* a JSON list
    ("'list' object cannot be interpreted as an integer"). Passing the list
    through made every single vision request fail before it was even sent.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (list, tuple)):
        if len(value) != 2:
            return None
        try:
            connect, read = float(value[0]), float(value[1])
        except (TypeError, ValueError):
            return None
        if connect <= 0 and read <= 0:
            return None
        return (connect, read)
    if isinstance(value, (int, float)) and value > 0:
        return float(value)
    return None


class VisionClient:
    def __init__(self, config, hook_manager=None, language: str = "zh-CN",
                 platform: str = ""):
        from openai import OpenAI
        self.model = config.model
        self.params = dict(config.params or {})
        self.timeout = _normalize_timeout(getattr(config, "timeout", None))
        self.client = OpenAI(api_key=config.api_key, base_url=config.base_url.rstrip("/"))
        # Optional ``image:expand`` hooks (see :mod:`src.image_inputs`): when a
        # frame-splitting plugin is installed, an animated image is described
        # frame by frame instead of by its (usually uninformative) first frame.
        self.hook_manager = hook_manager
        self.platform = str(platform or "")
        from src.i18n import get_i18n
        self.i18n = get_i18n(language or "zh-CN")

    def _thinking_already_off(self) -> bool:
        """True when ``params`` already asks the endpoint not to think.

        ``enable_thinking`` lives in ``params`` (it is not an OpenAI SDK
        argument, see :func:`_split_params`), so the usual retry would send an
        identical body and could never recover an empty ``content``.
        """
        value = (self.params or {}).get("enable_thinking")
        return value is False or str(value).strip().lower() in ("false", "0", "no")

    def describe(self, ref: str, prompt: str = DEFAULT_PROMPT) -> str:
        platform = self.platform
        if not platform:
            # Description usually happens inside the turn's context; fall back
            # to it when the frontend did not pin a platform at build time.
            from src import interaction
            platform = interaction.current_platform()
        expanded = expand_image(self.hook_manager, ref, platform=platform,
                                purpose="describe")
        if expanded and expanded.get("refs"):
            header = expanded.get("text") or ""
            desc = self._describe_frames(expanded["refs"], prompt)
            if desc:
                return f"{header}\n{desc}".strip() if header else desc
            return header
        return self._describe_one(ref, prompt)

    def _describe_frames(self, refs: List[str], prompt: str = DEFAULT_PROMPT) -> str:
        """Describe all sampled frames of one animation in a *single* request.

        Captioning every frame separately produced a stack of
        ``第 N 帧：…`` lines: the chat model read N unrelated pictures and
        usually lost the motion. A multi-image request lets the vision model
        see the frames side by side and answer with one description of the
        whole animation.
        """
        uris: List[str] = []
        for frame in refs:
            uri = to_data_uri(frame)
            if uri:
                uris.append(uri)
        if not uris:
            return ""
        if len(uris) == 1:
            return self._describe_one(refs[0], prompt)

        group_prompt = self.i18n.t(
            "vision_gif_prompt", _DEFAULT_GIF_PROMPT, count=len(uris))
        extra = (prompt or "").strip()
        if extra and extra != DEFAULT_PROMPT:
            # Keep a caller's custom focus (e.g. the image_viewer's note) but
            # still demand one answer for the whole animation.
            group_prompt = f"{group_prompt}\n\n{extra}"
        text = self._describe_uris(uris, group_prompt,
                                   context=_i18n_t("vision_2cc0afdf1e", "{0} 帧动图", (len(uris))))
        if text:
            return text
        # A few endpoints reject or silently drop a multi-image body. One
        # description of the first frame is still better than N separate ones
        # (and better than no image at all).
        log.warning(_i18n_t("vision_16f67d45d0", "动图整体描述失败，退化为首帧描述"))
        return self._describe_one(refs[0], prompt)

    def _describe_one(self, ref: str, prompt: str = DEFAULT_PROMPT) -> str:
        uri = to_data_uri(ref)
        if not uri:
            log.warning(_i18n_t("vision_54c8923134", "图片无法读取，跳过描述: {0}", (ref)))
            return ""
        return self._describe_uris([uri], prompt, context=ref)

    def _describe_uris(self, uris: List[str], prompt: str, *,
                       context: str = "") -> str:
        """One vision request over ``uris`` (frame group or a single image)."""
        label = context or _i18n_t("vision_be8da62ea1", "图片")
        log.debug(_i18n_t("vision_8d05d579b0", "请求视觉模型 {0} 描述图片: {1}", (self.model), (label)))
        text, reasoning, reason = self._request_description(
            uris, prompt, disable_thinking=False)
        if not text and not self._thinking_already_off():
            # Thinking-capable vision models (Qwen3.x …) sometimes spend the
            # whole token budget inside ``reasoning_content`` and hand back an
            # empty ``content``. A retry with thinking off recovers those.
            log.warning(_i18n_t("vision_b41adf8afd", "视觉模型未返回描述（{0}），关闭思考重试一次: {1}", (reason), (label)))
            retry, retry_reasoning, reason = self._request_description(
                uris, prompt, disable_thinking=True)
            text = retry
            reasoning = reasoning or retry_reasoning
        elif not text:
            # ``params.enable_thinking`` is already false, so a "retry with
            # thinking off" would send a byte-identical request and just burn
            # another 10-20 s per image. Skip straight to the reasoning
            # fallback instead.
            log.warning(_i18n_t("vision_ff60928a21", "视觉模型未返回描述（{0}），思考已关闭，不重复请求: {1}", (reason), (label)))
        if not text and reasoning:
            # Last resort: the model did think about the image, so the tail of
            # its reasoning is more useful to the chat model than a bare
            # ``[图片]``. Truncated CoT is not pretty but it is not nothing.
            text = _reasoning_fallback(reasoning)
            if text:
                log.warning(_i18n_t("vision_ccaaef823a", "使用 reasoning_content 作为图片描述: {0}", (label)))
        if not text:
            log.error(_i18n_t("vision_11a54d4704", "图片描述为空，已放弃: {0}（{1}）", (label), (reason)))
            return ""
        return text

    def _request_description(self, uris: List[str], prompt: str, *,
                             disable_thinking: bool) -> tuple:
        """Do one vision request over one or more images.

        ``uris`` holds every image of this request: a single picture, or all
        sampled frames of one animation (sent together so the model describes
        the animation as a whole instead of frame by frame). Returns
        ``(content, reasoning, reason)``; ``content`` is ``""`` when the
        endpoint reported nothing usable and ``reason`` then explains why.
        """
        sdk_kwargs, extra_body = _split_params(self.params)
        kwargs = dict(sdk_kwargs)
        kwargs.pop("stream", None)
        kwargs.setdefault("temperature", 0.2)
        kwargs.setdefault("max_tokens", 512)
        if self.timeout:
            kwargs.setdefault("timeout", self.timeout)
        if disable_thinking:
            extra_body = dict(extra_body or {})
            extra_body["enable_thinking"] = False
        if extra_body:
            kwargs["extra_body"] = extra_body
        parts: List[dict] = [
            {"type": "image_url", "image_url": {"url": uri}}
            for uri in uris if uri
        ]
        parts.append({"type": "text", "text": prompt})
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": parts}],
                **kwargs,
            )
        except Exception as exc:
            usage_stats.record_request(self.model, "vision", ok=False)
            log.error(_i18n_t("vision_afb417a86d", "图片描述失败: {0}", (exc)))
            return "", "", _i18n_t("vision_86b0e41591", "请求异常: {0}", (exc))

        message = None
        finish = ""
        try:
            choice = resp.choices[0]
            message = getattr(choice, "message", None)
            finish = getattr(choice, "finish_reason", "") or ""
        except Exception:
            pass
        content = _message_text(message)
        reasoning = _message_reasoning(message)
        # An empty description is a failure, not a success: counting it as ok
        # is what made "168 vision calls, 0 errors" coexist with 41 bare
        # ``[图片]`` markers.
        usage_stats.record_request(self.model, "vision", ok=bool(content))
        _record_usage(self.model, "vision", resp)
        if not content:
            return "", reasoning, _i18n_t("vision_89580a3f88", "模型返回空内容（finish_reason={0}）", (finish or 'unknown'))
        return content, reasoning, ""

    def describe_many(self, refs: List[str]) -> List[str]:
        return [self.describe(ref) for ref in refs]

    def complete(self, prompt: str, *, system: str = "",
                 temperature: float = 0.2, max_tokens: int = 512) -> str:
        """Text-only completion on the vision model's endpoint.

        Used for small decisions (e.g. sticker review / eviction) that do not
        need an image. Returns an empty string on any failure.
        """
        messages: List[dict] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        sdk_kwargs, extra_body = _split_params(self.params)
        kwargs = dict(sdk_kwargs)
        kwargs.pop("stream", None)
        kwargs.setdefault("temperature", temperature)
        kwargs.setdefault("max_tokens", max_tokens)
        if extra_body:
            kwargs["extra_body"] = extra_body
        try:
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                **kwargs,
            )
        except Exception as exc:
            usage_stats.record_request(self.model, "vision", ok=False)
            log.error(_i18n_t("vision_86ec0249f5", "文本决策失败: {0}", (exc)))
            return ""
        usage_stats.record_request(self.model, "vision", ok=True)
        _record_usage(self.model, "vision", resp)
        try:
            return (resp.choices[0].message.content or "").strip()
        except Exception:
            return ""


def build_vision_client(app_config, hook_manager=None,
                        platform: str = "") -> Optional[VisionClient]:
    """Build a VisionClient if ``vision_model`` is configured and complete."""
    cfg = getattr(app_config, "vision_model", None)
    if cfg is None:
        return None
    if not (getattr(cfg, "api_key", "") and getattr(cfg, "base_url", "") and getattr(cfg, "model", "")):
        return None
    try:
        return VisionClient(
            cfg,
            hook_manager=hook_manager,
            language=str(getattr(app_config, "language", "") or "zh-CN"),
            platform=platform,
        )
    except Exception as exc:
        log.error(_i18n_t("vision_22f7ac7c7f", "视觉模型初始化失败: {0}", (exc)))
        return None
