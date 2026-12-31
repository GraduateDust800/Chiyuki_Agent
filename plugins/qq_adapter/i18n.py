"""Translation helpers for the QQ adapter plugin.

The adapter is constructed before most of its submodules do any work, while
some of those submodules (``segment`` / ``quoted`` / ``panel``) are plain
module-level helpers without a plugin context. A single module-level language
keeps every one of them in sync with ``config.json``'s ``language`` setting.

Usage::

    from .i18n import configure, tr

    configure("en")                     # called once when the plugin starts
    tr("qq_command_unknown", "未知命令：/{name}", name="help")
    tr("qq_media_image", "图片")         # raw label, no brackets

Log messages and model-facing prompts deliberately do not use these helpers;
only text that a human can see (QQ messages, panel API errors, panel labels)
is translated.
"""
from __future__ import annotations

from typing import Any, Optional

from src.i18n import get_i18n

_PLUGIN_NAME = "qq_adapter"
_DEFAULT_LANGUAGE = "zh-CN"

_language = _DEFAULT_LANGUAGE


def configure(language: Optional[str]) -> None:
    """Set the language used by every helper in this package."""
    global _language
    language = str(language or "").strip()
    _language = language or _DEFAULT_LANGUAGE


def current_language() -> str:
    """Return the language currently used by the QQ adapter."""
    return _language


def tr(key: str, default: Optional[str] = None, **kwargs: Any) -> str:
    """Translate ``key`` with the plugin's current language.

    Falls back to ``default`` (or the key) when the translation file is
    missing or broken, and never raises.
    """
    fallback = default if default is not None else key
    try:
        return get_i18n(_language, plugin_name=_PLUGIN_NAME).t(
            key, fallback, **kwargs)
    except Exception:  # pragma: no cover - i18n must never break a reply
        try:
            return fallback.format(**kwargs) if kwargs else fallback
        except (KeyError, IndexError, ValueError, AttributeError):
            return fallback


# --------------------------------------------------------------------------
# Media placeholders
#
# ``segment`` / ``quoted`` / ``adapter`` all build the same ``[图片]`` style
# markers. Keeping the mapping in one place makes the labels agree (an English
# run must match them when substituting descriptions back into the text).
# --------------------------------------------------------------------------

_MEDIA_KINDS = {
    "image": ("qq_media_image", "图片"),
    "emoji": ("qq_media_emoji", "表情包"),
    "face": ("qq_media_face", "表情"),
    "voice": ("qq_media_voice", "语音"),
    "video": ("qq_media_video", "视频"),
    "file": ("qq_media_file", "文件"),
    "forward": ("qq_media_forward", "合并转发"),
    "card": ("qq_media_card", "卡片消息"),
    "share": ("qq_media_share", "分享"),
    "music": ("qq_media_music", "音乐"),
    "location": ("qq_media_location", "位置"),
    "contact": ("qq_media_contact", "名片"),
    "poke": ("qq_media_poke", "戳一戳"),
    "anonymous": ("qq_media_anonymous", "匿名"),
    "rps": ("qq_media_rps", "猜拳"),
    "dice": ("qq_media_dice", "骰子"),
    "shake": ("qq_media_shake", "窗口抖动"),
    "flash_file": ("qq_media_flash_file", "闪传文件"),
    "markdown": ("qq_media_markdown", "Markdown"),
    "keyboard": ("qq_media_keyboard", "按钮消息"),
    "reply": ("qq_media_reply", "回复"),
    # OneBot aliases that share a label with a canonical kind.
    "record": ("qq_media_voice", "语音"),
    "mface": ("qq_media_emoji", "表情包"),
    "json": ("qq_media_card", "卡片消息"),
    "xml": ("qq_media_card", "卡片消息"),
}


def media_label(kind: str) -> str:
    """Raw, un-bracketed label for a message segment kind."""
    key, default = _MEDIA_KINDS.get(kind, (f"qq_media_{kind}", kind))
    return tr(key, default)


def media_placeholder(kind: str) -> str:
    """``[图片]`` / ``[Image]`` style placeholder for a segment kind."""
    return f"[{media_label(kind)}]"


def media_file_named(name: str) -> str:
    return tr("qq_media_file_named", "[文件：{name}]", name=name)


def media_video_named(name: str) -> str:
    if not str(name or "").strip():
        return media_placeholder("video")
    return tr("qq_media_video_named", "[视频：{name}]", name=name)


def media_card_named(text: str) -> str:
    if not str(text or "").strip():
        return media_placeholder("card")
    return tr("qq_media_card_named", "[卡片：{text}]", text=text)


def media_share_named(title: str) -> str:
    if not str(title or "").strip():
        return media_placeholder("share")
    return tr("qq_media_share_named", "[分享：{title}]", title=title)


def media_music_named(title: str, artist: str = "") -> str:
    title = str(title or "").strip()
    artist = str(artist or "").strip()
    if not title and not artist:
        return media_placeholder("music")
    if title and artist:
        return tr("qq_media_music_named", "[音乐：{title} - {artist}]",
                  title=title, artist=artist)
    return tr("qq_media_music_title_only", "[音乐：{title}]", title=title or artist)


def media_location_named(title: str, address: str = "") -> str:
    title = str(title or "").strip()
    address = str(address or "").strip()
    if title and address and address != title:
        return tr("qq_media_location_full", "[位置：{title}（{address}）]",
                  title=title, address=address)
    if title or address:
        return tr("qq_media_location_named", "[位置：{place}]", place=title or address)
    return media_placeholder("location")


def media_emoji_named(name: str) -> str:
    return tr("qq_media_emoji_named", "[表情包：{name}]", name=name)


def media_image_described(desc: str) -> str:
    return tr("qq_media_image_named", "[图片：{desc}]", desc=desc)


def media_emoji_described(desc: str) -> str:
    return tr("qq_media_emoji_desc", "[表情包：{desc}]", desc=desc)


def media_image_failed() -> str:
    """Placeholder for an image the vision model failed to describe."""
    return tr("qq_media_image_failed", "[图片：未能识别]")


def media_emoji_failed() -> str:
    """Placeholder for a sticker the vision model failed to describe."""
    return tr("qq_media_emoji_failed", "[表情包：未能识别]")


def media_voice_transcribed(text: str) -> str:
    return tr("qq_media_voice_named", "[语音：{text}]", text=text)


def media_dice(seg_type: str, result: Any = None) -> str:
    label = media_label("dice" if seg_type == "dice" else "rps")
    if result not in (None, ""):
        return f"[{label}:{result}]"
    return f"[{label}]"
