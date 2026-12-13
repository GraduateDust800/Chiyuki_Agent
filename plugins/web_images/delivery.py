"""Deliver downloaded images through the host, mirroring ``image_gen``.

QQ conversations get the image sent directly; the WebUI falls back to a
Markdown link handled by the ``file_share`` plugin; if neither is available the
local path (or the source URL) is returned so the caller can still surface it.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("web_images")

from pathlib import Path
from typing import Any, Optional

from src.logger import get_logger

log = get_logger("web_images")


def _find_plugin(ctx: Any, name: str) -> Optional[Any]:
    manager = getattr(ctx, "plugin_manager", None) if ctx is not None else None
    if manager is None:
        return None
    for plugin in manager.plugins:
        if getattr(plugin, "name", "") == name:
            return plugin
    return None


def deliver(ctx: Any, cfg: dict, path: Path, source_url: Optional[str] = None) -> dict:
    delivery = cfg.get("delivery", {}) or {}

    if delivery.get("send_to_qq", True):
        adapter_plugin = _find_plugin(ctx, "qq_adapter")
        adapter = getattr(adapter_plugin, "_adapter", None) if adapter_plugin else None
        if adapter is not None:
            chat = adapter.current_chat()
            if chat is not None:
                ok = adapter.send_image(chat, str(path), path.name)
                return {"kind": "qq", "text": _i18n_t("web_images_afb62932a7", "已发送") if ok else _i18n_t("web_images_e767d34c78", "发送失败")}

    file_share = _find_plugin(ctx, "file_share")
    if file_share is not None:
        try:
            markdown = file_share.markdown_for(str(path), path.name, as_image=True)
            return {"kind": "markdown", "text": markdown}
        except Exception as exc:
            log.warning(_i18n_t("web_images_44b1f6d3ef", "file_share 托管失败，回退: %s"), exc)
        return {"kind": "url", "text": f"![]({source_url})"}
    return {"kind": "path", "text": str(path)}
