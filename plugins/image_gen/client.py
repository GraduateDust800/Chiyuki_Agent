"""SiliconFlow-compatible image generation client.

Mirrors the request/response handling of the reference MCP server
(``MCP_Image_Generation/mcp_server.py``) but runs synchronously so it can be
called directly from a tool handler.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("image_gen")

import base64
import json
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlsplit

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
    "image2",
    "image3",
)

_DEFAULT_MAX_INPUT_BYTES = 20 * 1024 * 1024
_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}


def _guess_mime(data: bytes, suffix: str = "") -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    return _MIME_BY_SUFFIX.get(suffix.lower(), "image/png")


def resolve_image_ref(value: Any,
                      max_bytes: int = _DEFAULT_MAX_INPUT_BYTES) -> str:
    """Turn one image reference into an API-ready URL or ``data:`` URI.

    ``http(s)://`` URLs and ``data:`` URIs pass through unchanged; local paths
    (including ``file://`` URIs and ``~``) are read from disk and base64-encoded.
    """
    raw = str(value or "").strip()
    if not raw:
        raise ImageGenError(
            _i18n_t("image_gen_e200ff517e", "参考图不存在或不是文件：{0}", (raw or "(empty)")))
    if raw.startswith(("http://", "https://")):
        return raw
    if raw.startswith("data:"):
        header, sep, payload = raw.partition(",")
        if not sep or not payload.strip() or ";base64" not in header.lower():
            raise ImageGenError(_i18n_t(
                "image_gen_886bb692d6",
                "参考图 data URI 格式无效（缺少 base64 数据）。",
            ))
        return raw

    path_str = raw
    if raw.lower().startswith("file://"):
        parsed = urlsplit(raw)
        path_str = unquote(parsed.path or "")
        if parsed.netloc and parsed.netloc != "localhost":
            path_str = f"//{parsed.netloc}{path_str}"
    path = Path(path_str).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    if not path.is_file():
        raise ImageGenError(
            _i18n_t("image_gen_e200ff517e", "参考图不存在或不是文件：{0}", (path_str)))
    try:
        size = path.stat().st_size
        if max_bytes and size > max_bytes:
            raise ImageGenError(_i18n_t(
                "image_gen_1a7e12de36",
                "参考图超过大小上限（{0} 字节 > {1} 字节）：{2}",
                (size, max_bytes, path_str),
            ))
        data = path.read_bytes()
    except ImageGenError:
        raise
    except OSError as exc:
        raise ImageGenError(
            _i18n_t("image_gen_e185557fb2", "读取参考图失败：{0}", (f"{path_str}: {exc}")))
    mime = _guess_mime(data, path.suffix)
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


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
                 image: Any = None,
                 max_input_bytes: int = _DEFAULT_MAX_INPUT_BYTES,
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
        # public URLs or ``data:`` URIs. Local paths are converted to data URIs
        # here; passing a single string (instead of a list) is also accepted.
        if image is None:
            raw_images: List[Any] = []
        elif isinstance(image, (list, tuple, set)):
            raw_images = list(image)
        else:
            raw_images = [image]
        refs = [
            resolve_image_ref(item, max_bytes=max_input_bytes)
            for item in raw_images
            if item is not None and str(item).strip()
        ]
        if refs:
            payload["image"] = refs
        for slot in ("image2", "image3"):
            if pending.get(slot):
                pending[slot] = resolve_image_ref(
                    pending[slot], max_bytes=max_input_bytes)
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
