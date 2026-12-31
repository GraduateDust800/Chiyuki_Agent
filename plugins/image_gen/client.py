"""SiliconFlow-compatible image generation client.

Mirrors the request/response handling of the reference MCP server
(``MCP_Image_Generation/mcp_server.py``) but runs synchronously so it can be
called directly from a tool handler.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("image_gen")

import json
from typing import Any, Dict, List, Optional

import httpx


class ImageGenError(RuntimeError):
    """A generation request failed with a user-presentable message."""


_STATUS_MESSAGES = {
    400: _i18n_t("image_gen_4fb70b44ed", "请求参数有误，请检查提示词与参数。"),
    401: _i18n_t("image_gen_c1d15f930c", "鉴权失败：请检查 image_gen 的 api_key 配置或 IMAGE_API_KEY 环境变量。"),
    403: _i18n_t("image_gen_a5f06f6dbc", "无权访问该资源，当前 API Key 可能没有对应模型权限。"),
    404: _i18n_t("image_gen_05ec9b7b3b", "接口不存在，请检查 base_url 配置。"),
    429: _i18n_t("image_gen_02f4477d8f", "请求过于频繁（限流），请稍后重试。"),
    503: _i18n_t("image_gen_f5adc5018f", "服务暂时不可用，上游模型可能过载。"),
    504: _i18n_t("image_gen_5fac03a85a", "上游模型超时，可尝试减少步数或降低分辨率。"),
}

# Fields forwarded verbatim to /v1/images/generations when present.
_OPTIONAL_FIELDS = (
    "negative_prompt",
    "image_size",
    # Ark / Doubao Seedream call the resolution field ``size`` and silently
    # ignore ``image_size`` — leaving the model to pick the aspect ratio from
    # the prompt (which turns every character-focused CG into a portrait).
    "size",
    "batch_size",
    "seed",
    "num_inference_steps",
    "guidance_scale",
    "cfg",
    "image",
    "image2",
    "image3",
)


def _extract_detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except Exception:
        return response.text[:500]
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or json.dumps(err, ensure_ascii=False))
        if "message" in body:
            return str(body["message"])
        return json.dumps(body, ensure_ascii=False)
    return str(body)


class ImageClient:
    def __init__(self, api_key: str, base_url: str, model: str,
                 timeout: float = 180.0):
        self.api_key = str(api_key or "").strip()
        self.base_url = str(base_url or "https://api.siliconflow.cn/v1").rstrip("/")
        self.model = str(model or "Kwai-Kolors/Kolors")
        self.timeout = float(timeout or 180.0)

    def _uses_size_field(self, model: str = "") -> bool:
        """Whether this endpoint expects ``size`` instead of ``image_size``.

        Volcengine Ark's Seedream models accept ``image_size`` without error
        but ignore it; the real field is ``size``. Sending ``size`` keeps the
        requested aspect ratio (otherwise Seedream invents one from the prompt
        and character illustrations come back vertical).
        """
        name = str(model or self.model or "").lower()
        base = str(self.base_url or "").lower()
        return ("seedream" in name or "volces.com" in base
                or "ark.cn-beijing" in base)

    def generate(self, prompt: str, model: Optional[str] = None,
                 image: Optional[List[Any]] = None,
                 **overrides: Any) -> Dict[str, Any]:
        if not self.api_key:
            raise ImageGenError(
                _i18n_t("image_gen_191f213ea4", "未配置图片模型 API Key：请在 plugins/config/image_gen/config.yaml "
                "的 api.api_key 中填写，或设置环境变量 IMAGE_API_KEY。")
            )
        if not str(prompt or "").strip():
            raise ImageGenError(_i18n_t("image_gen_4a2e9ede47", "prompt 不能为空。"))

        target_model = str(model or self.model)
        payload: Dict[str, Any] = {
            "model": target_model,
            "prompt": prompt,
        }
        pending = dict(overrides)
        # Image-to-image: Ark (doubao-seedream) takes ``image`` as a list of
        # public URLs or ``data:`` URIs. Raw base64 without the data-uri prefix
        # is rejected with InvalidParameter, so callers must pass either a URL
        # or an already-prefixed data URI.
        if image:
            payload["image"] = [str(item) for item in image if str(item or "").strip()]
        if self._uses_size_field(target_model):
            # Translate the shared ``image_size`` parameter to Ark's ``size``.
            requested = pending.get("size") or pending.get("image_size")
            pending.pop("image_size", None)
            if requested is not None:
                pending["size"] = requested
        for key in _OPTIONAL_FIELDS:
            value = pending.get(key)
            if value is not None:
                payload[key] = value

        url = f"{self.base_url}/images/generations"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise ImageGenError(
                f"请求超时（>{self.timeout:.0f}s），可尝试减少 num_inference_steps "
                f"或使用更小的 image_size。"
            ) from exc
        except httpx.RequestError as exc:
            raise ImageGenError(_i18n_t("image_gen_090c8e1615", "网络连接失败：{0}", (exc))) from exc
        except json.JSONDecodeError as exc:
            raise ImageGenError(_i18n_t("image_gen_062437fea1", "接口返回了无法解析的 JSON。")) from exc

        if resp.status_code >= 400:
            detail = _extract_detail(resp)
            message = _STATUS_MESSAGES.get(
                resp.status_code, _i18n_t("image_gen_8c23f25f56", "HTTP {0} 错误。", (resp.status_code))
            )
            if detail:
                message = _i18n_t("image_gen_5ec457f5ad", "{0}\n详情: {1}", (message), (detail))
            raise ImageGenError(message)

        try:
            data = resp.json()
        except json.JSONDecodeError as exc:
            raise ImageGenError(_i18n_t("image_gen_062437fea1", "接口返回了无法解析的 JSON。")) from exc
        if not isinstance(data, dict):
            raise ImageGenError(_i18n_t("image_gen_fefa46182a", "接口返回格式异常。"))
        return data

    def list_models(self) -> List[Dict[str, Any]]:
        """Fetch the model list from ``{base_url}/models``.

        OpenAI / SiliconFlow / 火山 Ark 的 ``/v1/models`` 接口都返回
        ``{"data": [{"id": ...}, ...]}``；这里也兼容 ``{"models": [...]}``
        以及裸数组的形式，统一归一化成 ``[{"id", "name", ...}]``。
        """
        if not self.api_key:
            raise ImageGenError(
                _i18n_t("image_gen_191f213ea4", "未配置图片模型 API Key：请在 plugins/config/image_gen/config.yaml "
                "的 api.api_key 中填写，或设置环境变量 IMAGE_API_KEY。")
            )

        url = f"{self.base_url}/models"
        headers = {"Authorization": f"Bearer {self.api_key}"}

        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(url, headers=headers)
        except httpx.TimeoutException as exc:
            raise ImageGenError(
                f"获取模型列表超时（>{self.timeout:.0f}s）。"
            ) from exc
        except httpx.RequestError as exc:
            raise ImageGenError(_i18n_t("image_gen_090c8e1615", "网络连接失败：{0}", (exc))) from exc

        if resp.status_code >= 400:
            detail = _extract_detail(resp)
            message = _STATUS_MESSAGES.get(
                resp.status_code, _i18n_t("image_gen_8c23f25f56", "HTTP {0} 错误。", (resp.status_code))
            )
            if detail:
                message = _i18n_t("image_gen_5ec457f5ad", "{0}\n详情: {1}", (message), (detail))
            raise ImageGenError(message)

        try:
            data = resp.json()
        except json.JSONDecodeError as exc:
            raise ImageGenError(_i18n_t("image_gen_062437fea1", "接口返回了无法解析的 JSON。")) from exc

        raw: Any = data
        if isinstance(data, dict):
            raw = data.get("data")
            if raw is None:
                raw = data.get("models")
        models: List[Dict[str, Any]] = []
        for item in raw or []:
            if isinstance(item, dict):
                models.append(item)
            elif isinstance(item, str):
                models.append({"id": item})
        return models
