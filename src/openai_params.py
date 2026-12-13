"""Shared helper for calling the OpenAI-compatible SDK with vendor params.

``openai`` 的 ``chat.completions.create()`` 只接受一组固定的关键字参数。
国内 / 自建服务（DeepSeek、Qwen、vLLM …）常会提供一些私有请求体字段，例如
``thinking``、``enable_thinking``、``chat_template_kwargs``、``top_k``。
若直接 ``**params`` 传进去，SDK 会在**请求发出之前**抛错：

    TypeError: Completions.create() got an unexpected keyword argument 'thinking'

把它们拆进 ``extra_body`` 后，SDK 会原样写进 JSON 请求体，服务端照样收得到，
既不报错也不丢参数。
"""
from __future__ import annotations

# openai SDK 的 chat.completions.create() 官方支持的关键字参数白名单。
# 只有出现在这里的字段才作为关键字参数传递，其余一律进 extra_body。
SDK_CREATE_KWARGS = {
    "messages", "model", "temperature", "top_p", "n", "stream",
    "stop", "max_tokens", "max_completion_tokens", "presence_penalty",
    "frequency_penalty", "logit_bias", "user", "seed", "response_format",
    "tools", "tool_choice", "parallel_tool_calls", "reasoning_effort",
    "service_tier", "metadata", "store", "logprobs", "top_logprobs",
    "modalities", "audio", "prediction",
}


def split_sdk_params(params: dict | None) -> tuple[dict, dict]:
    """把参数字典拆成 ``(SDK 关键字参数, 额外的请求体字段)``。

    ``params`` 中若已经写了 ``extra_body`` 字典，它的内容会被合并进返回的
    额外字段里，而不是形成嵌套的 ``extra_body: {extra_body: ...}``。
    """
    sdk_kwargs: dict = {}
    extra: dict = {}
    for key, value in (params or {}).items():
        if key == "extra_body":
            if isinstance(value, dict):
                extra.update(value)
            else:
                # 非字典型无法合并，交给 SDK 原样处理
                sdk_kwargs[key] = value
        elif key in SDK_CREATE_KWARGS:
            sdk_kwargs[key] = value
        else:
            extra[key] = value
    return sdk_kwargs, extra


def attach_extra_body(kwargs: dict, extra_body: dict | None) -> dict:
    """把额外请求体字段合并进 ``kwargs["extra_body"]``（原地修改并返回）。"""
    if not extra_body:
        return kwargs
    existing = kwargs.get("extra_body")
    merged = dict(existing) if isinstance(existing, dict) else {}
    merged.update(extra_body)
    kwargs["extra_body"] = merged
    return kwargs
