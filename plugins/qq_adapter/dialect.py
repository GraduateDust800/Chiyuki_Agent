"""OneBot v11 implementation dialects (NapCat / LLOneBot / generic).

NapCat and LLOneBot both speak OneBot v11, but a few message segments are
encoded differently:

* **Image stickers** — LLOneBot reports the QQ ``picSubType`` flag as
  ``subType`` (CamelCase) and only reads that spelling when sending. NapCat /
  most other implementations use ``sub_type``.
* **Market faces / 表情包** — LLOneBot reports an ``mface`` segment with
  ``emoji_id``, ``emoji_package_id``, ``key`` and ``summary``. NapCat uses the
  same segment type, but keeping all of these fields is what makes it possible
  to send the market face back as a real QQ 商城表情 instead of re-uploading a
  GIF as an ordinary image.
* **QQ system faces** — the ``face`` segment may carry a ``sub_type`` telling
  normal (1), regular (2) and super (3) faces apart.

Inbound parsing is deliberately shared by every dialect (see
``segment.normalize_segments``): aliases such as ``subType`` -> ``sub_type`` are
normalised before any consumer sees them, so a message is understood even
before the implementation has been auto-detected. The dialect object only
controls *outgoing* field spellings and optional features.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

SUPPORTED_IMPLEMENTATIONS = ("auto", "generic", "napcat", "llonebot")


def _as_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clean_mface(mface: Dict[str, Any]) -> Dict[str, Any]:
    """Return the fields LLOneBot/NapCat need to send a market face."""
    data = dict(mface or {})
    package = data.get("emoji_package_id")
    if package in (None, ""):
        package = data.get("emojiPackageId")
    package_int = _as_int(package)
    result: Dict[str, Any] = {
        "emoji_id": str(data.get("emoji_id") or data.get("emojiId") or ""),
        "emoji_package_id": package_int if package_int is not None else package,
        "key": str(data.get("key") or ""),
        "summary": str(data.get("summary") or data.get("name") or ""),
    }
    url = str(data.get("url") or data.get("file") or "")
    if url:
        result["url"] = url
    return result


class OneBotDialect:
    """Baseline OneBot v11 behaviour.

    ``generic`` keeps the standard snake_case field names and does not claim
    support for optional segments it cannot verify.
    """

    name = "generic"
    label = "OneBot v11"
    app_names: tuple = ()
    supports_mface = False

    # ------------------------------------------------------------- outgoing

    def image_data(self, file: str, name: Optional[str] = None,
                   sub_type: Optional[int] = None) -> Dict[str, Any]:
        data: Dict[str, Any] = {"file": file}
        if name:
            data["name"] = str(name)
        if sub_type is not None:
            data["sub_type"] = int(sub_type)
        return data

    def image_segment(self, file: str, name: Optional[str] = None,
                      sub_type: Optional[int] = None) -> Dict[str, Any]:
        return {"type": "image", "data": self.image_data(file, name, sub_type)}

    def sticker_segment(self, file: str, name: Optional[str] = None) -> Dict[str, Any]:
        return self.image_segment(file, name=name, sub_type=1)

    def face_data(self, face_id: Any,
                  sub_type: Optional[int] = None) -> Dict[str, Any]:
        data: Dict[str, Any] = {"id": str(face_id)}
        if sub_type is not None:
            data["sub_type"] = int(sub_type)
        return data

    def face_segment(self, face_id: Any,
                     sub_type: Optional[int] = None) -> Dict[str, Any]:
        return {"type": "face", "data": self.face_data(face_id, sub_type)}

    def mface_segment(self, mface: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return None

    def normalize_outgoing_segments(
        self, segments: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Copy outgoing segments, recursively normalising forward nodes."""
        result: List[Dict[str, Any]] = []
        for seg in segments or []:
            if not isinstance(seg, dict):
                continue
            data = seg.get("data")
            item: Dict[str, Any] = {
                "type": seg.get("type"),
                "data": dict(data) if isinstance(data, dict) else {},
            }
            if item["type"] == "node":
                content = item["data"].get("content")
                if isinstance(content, list):
                    item["data"]["content"] = self.normalize_outgoing_segments(content)
            result.append(item)
        return result


class NapCatDialect(OneBotDialect):
    """NapCat / standard OneBot v11 (snake_case image sub_type)."""

    name = "napcat"
    label = "NapCat"
    app_names = ("napcat",)
    # NapCat supports mface segments; the key still has to come from a real
    # received market face (QQ does not let bots invent it).
    supports_mface = True

    def mface_segment(self, mface: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        data = _clean_mface(mface)
        if not (data["emoji_id"] and data["key"]):
            return None
        if data.get("emoji_package_id") in (None, ""):
            return None
        return {"type": "mface", "data": data}


class LLOneBotDialect(OneBotDialect):
    """LLOneBot (LuckyLilliaBot) specific encoding."""

    name = "llonebot"
    label = "LLOneBot"
    app_names = ("llonebot", "lucky lillia", "luckylillia")
    supports_mface = True

    def normalize_outgoing_segments(
        self, segments: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        result = super().normalize_outgoing_segments(segments)
        for item in result:
            data = item.get("data")
            if not isinstance(data, dict):
                continue
            seg_type = item.get("type")
            if seg_type == "image":
                # LLOneBot reads ``subType``; keep ``sub_type`` too so the same
                # segment still works if the bot is switched back to NapCat.
                if data.get("subType") is None and data.get("sub_type") is not None:
                    data["subType"] = data["sub_type"]
                elif data.get("subType") is not None and data.get("sub_type") is None:
                    data["sub_type"] = data["subType"]
                sub_type = _as_int(data.get("subType", data.get("sub_type")))
                if sub_type and sub_type != 0:
                    if not data.get("summary") and data.get("name"):
                        data["summary"] = str(data["name"])
            elif seg_type == "mface":
                cleaned = _clean_mface(data)
                data.clear()
                data.update(cleaned)
        return result

    def mface_segment(self, mface: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        data = _clean_mface(mface)
        if not (data["emoji_id"] and data["key"]):
            return None
        if data.get("emoji_package_id") in (None, ""):
            return None
        return {"type": "mface", "data": data}


def build_dialect(implementation: Any = "auto") -> OneBotDialect:
    """Build a dialect from the ``connection.implementation`` config value."""
    name = str(implementation or "auto").strip().lower()
    if name == "llonebot":
        return LLOneBotDialect()
    if name == "napcat":
        return NapCatDialect()
    return OneBotDialect()


def dialect_for_app_name(app_name: Any) -> Optional[OneBotDialect]:
    """Map ``get_version_info``'s ``app_name`` onto a dialect.

    Returns ``None`` when the name is unknown/empty so the caller can keep the
    configured default instead of guessing.
    """
    name = str(app_name or "").strip().lower()
    if not name:
        return None
    for dialect in (LLOneBotDialect(), NapCatDialect()):
        if any(token in name for token in dialect.app_names):
            return dialect
    return None
