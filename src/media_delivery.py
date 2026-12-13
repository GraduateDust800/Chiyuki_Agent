"""Platform-aware media delivery shared by media-producing plugins.

A plugin that produced a local image (screenshot, generated picture, ...) can
hand it here and get back a ``{"kind", "text"}`` record describing how it
reached the user:

* ``qq``       — pushed straight through the QQ adapter (when driving a chat).
* ``markdown`` — re-hosted by ``file_share`` and returned as ``![](url)`` for
  the WebUI; the model is expected to include it verbatim.
* ``path``     — the local path, for the CLI or when no frontend helper exists.

HTML artifacts can never be "viewed" in a QQ chat, so :func:`deliver_file`
renders ``.html``/``.htm`` to a full-page PNG with headless Chromium and/or
attaches the document, depending on ``file_share.html.qq_delivery``.

The function only relies on the public plugin list, so it never imports a
plugin module directly (plugins are discovered at runtime).
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

from pathlib import Path
from typing import Any, Optional

from . import interaction

from .html_render import default_screenshot_path, is_html_file, render_html_screenshot

from src.logger import get_logger

log = get_logger("media_delivery")

# ------------------------------------------------------------------ dedupe
# Shared delivery deduplication so that ``image_gen``, ``file_share``, and
# automatic HTML hooks never push the same file to QQ twice within a window.
_DELIVERY_TTL = 180.0
_RECENT_DELIVERIES: dict = {}


def _delivery_key(path: Any) -> Optional[tuple]:
    try:
        resolved = Path(path).expanduser().resolve()
        return (str(resolved), int(resolved.stat().st_mtime))
    except Exception:
        return None


def recently_delivered(path: Any) -> bool:
    key = _delivery_key(path)
    if key is None:
        return False
    stamp = _RECENT_DELIVERIES.get(key)
    if stamp is None:
        return False
    import time
    if time.monotonic() - stamp > _DELIVERY_TTL:
        _RECENT_DELIVERIES.pop(key, None)
        return False
    return True


def mark_delivered(path: Any) -> None:
    key = _delivery_key(path)
    if key is not None:
        import time
        _RECENT_DELIVERIES[key] = time.monotonic()


# ------------------------------------------------------------------ plugins

def _find_plugin(plugin_manager: Any, name: str) -> Optional[Any]:
    if plugin_manager is None:
        return None
    for plugin in getattr(plugin_manager, "plugins", []) or []:
        if getattr(plugin, "name", "") == name:
            return plugin
    return None


def find_qq_adapter(plugin_manager: Any) -> Optional[Any]:
    plugin = _find_plugin(plugin_manager, "qq_adapter")
    return getattr(plugin, "_adapter", None) if plugin is not None else None


def deliver_image(plugin_manager: Any, path: Any, name: str = "") -> dict:
    """Deliver a local image to the active frontend."""
    path = Path(path)
    filename = name or path.name

    # On a remote plugin host there is no QQ adapter and no WebUI to talk to;
    # register the file with the active artifact collector instead, so it is
    # downloaded and delivered by the main process.
    from .remote.artifacts import register_delivered_file

    marker = register_delivered_file(path, filename, kind="image")
    if marker is not None:
        return marker

    adapter = find_qq_adapter(plugin_manager)
    if adapter is not None:
        try:
            chat = adapter.current_chat()
        except Exception:
            chat = None
        if chat is not None:
            if recently_delivered(path):
                return {"kind": "qq", "text": _i18n_t("media_delivery_7a8c3e2b1d", "该图片刚才已经发送过了，无需重复发送。")}
            ok = adapter.send_image(chat, str(path), filename)
            if ok:
                mark_delivered(path)
            return {"kind": "qq", "text": _i18n_t("media_delivery_afb62932a7", "已发送") if ok else _i18n_t("media_delivery_e767d34c78", "发送失败")}

    if interaction.current_platform() == "web":
        file_share = _find_plugin(plugin_manager, "file_share")
        if file_share is not None:
            try:
                markdown = file_share.markdown_for(str(path), filename, as_image=True)
                return {"kind": "markdown", "text": markdown}
            except Exception as exc:  # pragma: no cover - defensive
                log.warning(_i18n_t("media_delivery_8ced491c51", "file_share 托管失败，回退本地路径: %s"), exc)

    return {"kind": "path", "text": str(path)}


def deliver_file(plugin_manager: Any, path: Any, name: str = "", *,
                 adapter: Any = None, chat: Any = None,
                 html_options: Optional[dict] = None) -> dict:
    """Deliver a non-image local file to the active frontend.

    ``.html``/``.htm`` files get special care on QQ: the chat cannot open a
    document, so the file is rendered to a PNG by headless Chromium (see
    :mod:`src.html_render`) according to the ``file_share.html.qq_delivery``
    setting — screenshot only, file only, or both.

    ``adapter`` / ``chat`` let a caller that already resolved the QQ target
    pass it in, so the plugin manager is not needed a second time.
    ``html_options`` overrides the ``file_share.html`` settings (e.g. when the
    caller already normalised them).
    """
    path = Path(path)
    filename = name or path.name

    from .remote.artifacts import register_delivered_file

    marker = register_delivered_file(path, filename, kind="file")
    if marker is not None:
        return marker

    if adapter is None:
        adapter = find_qq_adapter(plugin_manager)
    if adapter is not None:
        if chat is None:
            try:
                chat = adapter.current_chat()
            except Exception:
                chat = None
        if chat is not None:
            if is_html_file(path):
                return _deliver_html_to_qq(
                    plugin_manager, adapter, chat, path, filename,
                    options=html_options)
            if recently_delivered(path):
                return {"kind": "qq", "text": _i18n_t("media_delivery_8d3e7c2a1f", "该文件刚才已经发送过了，无需重复发送。")}
            ok = adapter.send_file(chat, str(path), filename)
            if ok:
                mark_delivered(path)
            return {"kind": "qq", "text": _i18n_t("media_delivery_afb62932a7", "已发送") if ok else _i18n_t("media_delivery_e767d34c78", "发送失败")}

    if interaction.current_platform() == "web":
        file_share = _find_plugin(plugin_manager, "file_share")
        if file_share is not None:
            try:
                url = file_share.markdown_for(str(path), filename, as_image=False)
                return {"kind": "markdown", "text": url}
            except Exception as exc:  # pragma: no cover - defensive
                log.warning(_i18n_t("media_delivery_8ced491c51", "file_share 托管失败，回退本地路径: %s"), exc)

    return {"kind": "path", "text": str(path)}


# --------------------------------------------------------------------- html

_DEFAULT_HTML_OPTIONS: dict = {
    "mode": "both",
    "width": 1280,
    "max_height": 20000,
    "wait_ms": 500,
    "timeout": 30,
    "scale": 1,
}


def _html_options(plugin_manager: Any) -> dict:
    """Read ``html`` settings from the ``file_share`` plugin (best effort)."""
    options = dict(_DEFAULT_HTML_OPTIONS)
    plugin = _find_plugin(plugin_manager, "file_share")
    getter = getattr(plugin, "html_options", None) if plugin is not None else None
    if callable(getter):
        try:
            options.update(getter() or {})
        except Exception as exc:  # pragma: no cover - defensive
            log.warning(_i18n_t("media_delivery_00b5c3acd5", "读取 html 投递配置失败，使用默认值: %s"), exc)
    if options.get("mode") not in {"screenshot", "file", "both"}:
        options["mode"] = "both"
    return options


def _screenshot_dir(plugin_manager: Any) -> Path:
    plugin = _find_plugin(plugin_manager, "file_share")
    getter = getattr(plugin, "screenshot_dir", None) if plugin is not None else None
    if callable(getter):
        try:
            return Path(getter())
        except Exception:  # pragma: no cover - defensive
            pass
    import tempfile

    return Path(tempfile.gettempdir()) / "chiyuki-html-screenshots"


def _deliver_html_to_qq(plugin_manager: Any, adapter: Any, chat: Any,
                        path: Path, filename: str,
                        options: Optional[dict] = None) -> dict:
    """Send an HTML artifact to a QQ chat per the configured mode."""
    options = dict(options) if options else _html_options(plugin_manager)
    mode = options.get("mode", "both")

    def _send_file() -> bool:
        try:
            return bool(adapter.send_file(chat, str(path), filename))
        except Exception as exc:  # pragma: no cover - defensive
            log.warning(_i18n_t("media_delivery_2c4038ece9", "HTML 文件发送失败: %s"), exc)
            return False

    if mode == "file":
        ok = _send_file()
        return {
            "kind": "qq",
            "text": (
                _i18n_t("media_delivery_3fba992d96", "已把网页文件「{0}」发给用户（可直接下载打开）。无需在回复里再输出链接。", (filename)) if ok
                else _i18n_t("media_delivery_667025e12c", "网页文件发送失败。")
            ),
        }

    screenshot_sent = False
    shot_error = ""
    try:
        shot_path = default_screenshot_path(path, _screenshot_dir(plugin_manager))
        render_html_screenshot(
            path,
            shot_path,
            width=int(options.get("width", 1280)),
            full_page=True,
            timeout=float(options.get("timeout", 30)),
            wait_ms=int(options.get("wait_ms", 500)),
            max_height=int(options.get("max_height", 20000)),
            scale=int(options.get("scale", 1)),
        )
        screenshot_sent = bool(adapter.send_image(chat, str(shot_path), shot_path.name))
        if not screenshot_sent:
            shot_error = _i18n_t("media_delivery_c2e56ddcb0", "图片发送失败")
    except Exception as exc:
        shot_error = str(exc) or exc.__class__.__name__
        log.warning(_i18n_t("media_delivery_d8821c4335", "HTML 截图失败，回退发送文件: %s"), exc)

    if mode == "screenshot":
        if screenshot_sent:
            return {"kind": "qq", "text": _i18n_t("media_delivery_be6a853c5e", "已发送网页截图，无需在回复里再输出图片链接。")}
        ok = _send_file()
        return {
            "kind": "qq",
            "text": (
                _i18n_t("media_delivery_ec6a16dced", "网页截图失败（{0}），已改为发送 HTML 文件「{1}」。", (shot_error), (filename))
                if ok else _i18n_t("media_delivery_9c60ded876", "网页截图失败（{0}），HTML 文件也没发出去。", (shot_error))
            ),
        }

    # mode == "both"
    file_sent = _send_file()
    if screenshot_sent and file_sent:
        text = _i18n_t("media_delivery_9eec8827b8", "已发送网页截图和 HTML 源文件，无需在回复里再输出链接。")
    elif screenshot_sent:
        text = _i18n_t("media_delivery_f9cc185a3e", "已发送网页截图；HTML 源文件发送失败，无需在回复里再输出链接。")
    elif file_sent:
        text = _i18n_t("media_delivery_ec6a16dced", "网页截图失败（{0}），已改为发送 HTML 文件「{1}」。", (shot_error), (filename))
    else:
        text = _i18n_t("media_delivery_d88e859735", "网页截图和 HTML 文件都没发出去（{0}）。", (shot_error))
    return {"kind": "qq", "text": text}

