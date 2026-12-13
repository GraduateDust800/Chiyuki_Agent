"""``image_viewer`` plugin — show a local image to a model.

Two modes, chosen from the current model's capabilities:

* **Native vision** — the main model (or a vision-capable sub-agent) can see
  images, so the ``view_image`` tool queues the picture and the core attaches it
  to the conversation. The tool itself only returns metadata.
* **Vision-model fallback** — a text-only main model still gets a usable
  ``view_image``: the configured ``vision_model`` transcribes the image and the
  description is returned as text, mirroring how the ``screenshot`` plugin
  handles text-only models.

The tool is only disabled when neither native vision nor a ``vision_model`` is
available.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("image_viewer")

import json
import mimetypes
from pathlib import Path
from typing import Any, Dict, Optional

from src.plugin import Plugin, PluginContext
from src.tools import ToolDef
from src.commands import Command
from src.attachments import path_to_data_uri
from src.vision import build_vision_client, main_supports_vision, DEFAULT_PROMPT
from src.workspace import current_workspace
from src.session_context import get_active_session
from src import interaction

from .config import load_config

from src.logger import get_logger

log = get_logger("image_viewer")


def _resolve(path: str) -> Path:
    target = Path(str(path)).expanduser()
    if not target.is_absolute():
        target = Path(current_workspace()) / target
    return target


def _dimensions(path: Path) -> tuple[Optional[int], Optional[int]]:
    try:
        from PIL import Image
        with Image.open(path) as img:
            return img.width, img.height
    except Exception:
        return None, None


class ImageViewerPlugin(Plugin):
    name = "image_viewer"
    description = _i18n_t("image_viewer_0b68174abf", "图片查看：把本地图片给主模型（原生视觉）或视觉模型（转写）查看")
    help_icon = "🖼️"
    help_title = _i18n_t("image_viewer_9f634880b7", "看图")

    def __init__(self):
        self._ctx: Optional[PluginContext] = None
        self._cfg: Dict[str, Any] = {}
        self._native_vision = False
        self._vision: Any = None

    # -------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        self._cfg = load_config()
        self._native_vision = main_supports_vision(ctx.app_config)
        self._vision = build_vision_client(ctx.app_config)

        if not self._native_vision and self._vision is None:
            log.warning(_i18n_t("image_viewer_2f303ba86f", "主模型不支持视觉且未配置 vision_model，"
                  "view_image 工具未启用"))
            return

        if self._cfg.get("tools", True):
            ctx.tool_registry.register(ToolDef(
                name="view_image",
                description=(
                    _i18n_t("image_viewer_785e1f3444", "查看本地磁盘上的图片文件。传入路径后：若当前模型支持视觉，"
                    "图片会附加到对话中供你直接查看；否则由视觉模型转写成文字描述"
                    "返回给你。适用于用户让你看某张本地图片，或查看从视频里拆出的帧。"
                    "支持相对路径（相对于当前工作区）和绝对路径。")
                ),
                parameters={"type": "object", "properties": {
                    "path": {
                        "type": "string",
                        "description": _i18n_t("image_viewer_7e0b04fe37", "图片文件路径（相对工作区或绝对路径）"),
                    },
                    "note": {
                        "type": "string",
                        "description": _i18n_t("image_viewer_ffbc147f85", "可选：你想重点关注图片的哪个方面"),
                    },
                }, "required": ["path"]},
                handler=self._tool_view,
            ), owner=self)

        ctx.command_registry.register(Command(
            name="view",
            description=_i18n_t("image_viewer_57f1f01634", "查看本地图片"),
            handler=self._command_view,
            usage=_i18n_t("image_viewer_845d5b055e", "<路径>"),
            examples=["/view screenshots/cat.png"],
        ), owner=self)
        mode = _i18n_t("image_viewer_604cdc7418", "原生视觉") if self._native_vision else _i18n_t("image_viewer_5391db178e", "视觉模型转写")
        log.info(_i18n_t("image_viewer_2de233275e", "image_viewer plugin loaded (图片查看，{0})", (mode)))

    def on_config_reload(self, ctx: PluginContext):
        self._cfg = load_config()
        self._native_vision = main_supports_vision(ctx.app_config)
        self._vision = build_vision_client(ctx.app_config)
        log.info(_i18n_t("image_viewer_26e3becfda", "配置已重载"))

    # ----------------------------------------------------------------- helpers

    def _viewer_supports_vision(self) -> bool:
        """Native vision for the *current* viewer (sub-agent or main model).

        The main model can be overridden per configuration profile, so the
        active session's effective client wins over the startup config.
        """
        if interaction.in_subagent_image_context():
            return interaction.subagent_supports_vision()
        session = get_active_session()
        if session is not None:
            try:
                return bool(getattr(session._effective_main_client(),
                                    "supports_vision", False))
            except Exception:
                pass
        return self._native_vision

    def _prepare(self, path: str) -> Dict[str, Any]:
        cfg = self._cfg or load_config()
        target = _resolve(path)
        if not target.is_file():
            return {"success": False, "error": _i18n_t("image_viewer_d3afd69d2f", "文件不存在：{0}", (target))}

        extensions = {str(e).lower() for e in cfg.get("extensions", [])}
        suffix = target.suffix.lower()
        mime, _ = mimetypes.guess_type(str(target))
        if suffix not in extensions and not (mime or "").startswith("image/"):
            return {"success": False, "error": _i18n_t("image_viewer_d55f170c47", "不是支持的图片格式：{0}", (suffix or _i18n_t("image_viewer_d9c32a4c3d", '未知')))}

        try:
            size = target.stat().st_size
        except OSError as exc:
            return {"success": False, "error": _i18n_t("image_viewer_607d06d74f", "无法读取文件：{0}", (exc))}

        max_bytes = int(cfg.get("max_bytes", 0) or 0)
        if max_bytes and size > max_bytes:
            return {"success": False,
                    "error": _i18n_t("image_viewer_14847b68b3", "图片过大（{0} 字节，上限 {1}）", (size), (max_bytes))}

        data_uri = path_to_data_uri(target)
        if not data_uri:
            return {"success": False, "error": _i18n_t("image_viewer_7b96a416ff", "图片读取失败")}

        width, height = _dimensions(target)
        return {
            "success": True,
            "path": str(target),
            "name": target.name,
            "size_bytes": size,
            "mime": mime or "image/*",
            "width": width,
            "height": height,
            "data_uri": data_uri,
        }

    def _describe(self, data_uri: str, note: str = "") -> str:
        if self._vision is None:
            return ""
        prompt = DEFAULT_PROMPT
        if note:
            prompt = _i18n_t("image_viewer_cc8293b488", "{0}\n重点关注：{1}", (DEFAULT_PROMPT), (note))
        return self._vision.describe(data_uri, prompt) or ""

    # ------------------------------------------------------------------- tool

    def _tool_view(self, path: str, note: str = "") -> str:
        result = self._prepare(path)
        if not result.get("success"):
            return json.dumps({"success": False, "error": result.get("error")},
                              ensure_ascii=False)

        data_uri = result.pop("data_uri")
        if note:
            result["note"] = note

        if self._viewer_supports_vision() and interaction.queue_model_image(data_uri):
            result["model_visible"] = True
            result["assistant_instruction"] = _i18n_t("image_viewer_c2b5c8aeee", "图片已附加，接下来你可以直接看到它。")
            return json.dumps(result, ensure_ascii=False)

        if self._vision is not None:
            description = self._describe(data_uri, note)
            result["model_visible"] = False
            result["description"] = description or _i18n_t("image_viewer_9411ac526d", "(视觉模型未能生成描述)")
            result["assistant_instruction"] = (
                _i18n_t("image_viewer_3edda02c62", "当前模型不支持视觉，图片已由视觉模型转写为上面的 description，"
                "请依据该描述回答用户，不要声称自己看到了图片。"))
            return json.dumps(result, ensure_ascii=False)

        return json.dumps({
            "success": False,
            "error": _i18n_t("image_viewer_f7b0646fed", "当前回合无法查看图片（无原生视觉，也未配置 vision_model）"),
        }, ensure_ascii=False)

    # ---------------------------------------------------------------- command

    def _command_view(self, args) -> str:
        from src.command_help import is_help_request

        if not args or is_help_request(args):
            from src.command_help import usage_for_owner

            return usage_for_owner(self._ctx, "view", _i18n_t("image_viewer_82db962570", "用法：/view <图片路径>"))
        result = self._prepare(" ".join(args))
        if not result.get("success"):
            return _i18n_t("image_viewer_2e2c18ea5e", "查看失败：{0}", (result.get('error')))

        data_uri = result.pop("data_uri")
        meta = (_i18n_t("image_viewer_63df12adbd", "{0} ({1}x{2}, {3} 字节)", (result['path']), (result.get('width')), (result.get('height')), (result['size_bytes'])))

        if self._native_vision and interaction.queue_model_image(data_uri):
            return _i18n_t("image_viewer_07d2fe0194", "已附加图片：{0}", (meta))

        if self._vision is not None:
            description = self._describe(data_uri)
            if description:
                return _i18n_t("image_viewer_662594ffb9", "图片描述（{0}）：\n{1}", (result['path']), (description))
            return _i18n_t("image_viewer_b474fb4eb0", "图片描述失败：{0}", (result['path']))

        return _i18n_t("image_viewer_0c5b20260a", "图片已保存：{0}（当前无视觉能力）", (meta))
