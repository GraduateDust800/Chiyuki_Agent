"""Hooks-driven expansion of image references before they reach a model.

Some image formats carry more information than a single still picture (an
animated GIF is a short movie, for instance) and a vision model only receives
the first frame. Plugins can subscribe to the ``image:expand`` hook and turn
one reference into several model-visible images plus an explanatory text
block, e.g.:

.. code-block:: python

    def on_image_expand(ref, platform="", purpose="model"):
        frames, hint = split_gif(ref)
        if not frames:
            return None
        return {"refs": frames, "text": hint, "kind": "gif"}

Core stays format-agnostic: every frontend (QQ adapter, WebUI, CLI, tool
attachments, vision descriptions) goes through :func:`expand_image`, so an
installed plugin behaves the same everywhere. Returning ``None`` keeps the
original reference untouched.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

__all__ = ["expand_image", "build_image_parts"]

# Defensive caps: a misbehaving plugin must not be able to inject thousands of
# frames (or a megabyte of text) into a single request.
MAX_REFS_PER_IMAGE = 32
MAX_TEXT_PER_IMAGE = 4000


def expand_image(hook_manager: Any, ref: str, *, platform: str = "",
                 purpose: str = "model") -> Optional[Dict[str, Any]]:
    """Ask plugins whether ``ref`` should be expanded.

    ``purpose`` is ``"model"`` when the image is attached to the main model
    request, or ``"describe"`` when a text-only pipeline is asking the vision
    model for a description. Returns ``{"refs", "text", "kind"}`` or ``None``
    when no plugin claims the reference.
    """
    if hook_manager is None:
        return None
    ref = str(ref or "").strip()
    if not ref:
        return None
    try:
        results = hook_manager.emit(
            "image:expand",
            ref=ref,
            platform=str(platform or ""),
            purpose=str(purpose or "model"),
        )
    except Exception:
        # A broken hook must never drop the image itself: treat it as
        # "not expanded" and let the caller attach the original reference.
        return None
    for result in results or []:
        if not isinstance(result, dict):
            continue
        refs = [
            str(item).strip()
            for item in (result.get("refs") or [])
            if isinstance(item, str) and item.strip()
        ]
        text = str(result.get("text") or "").strip()
        if not refs and not text:
            continue
        return {
            "refs": refs[:MAX_REFS_PER_IMAGE],
            "text": text[:MAX_TEXT_PER_IMAGE],
            "kind": str(result.get("kind") or ""),
        }
    return None


def build_image_parts(refs: Iterable[str], hook_manager: Any, *,
                      platform: str = "",
                      purpose: str = "model") -> List[Dict[str, Any]]:
    """Build OpenAI-style content items for ``refs``, applying expansions.

    An expanded reference contributes its hint text (if any) followed by its
    images, so the model reads "this is a GIF, here are N sampled frames"
    immediately before the frames themselves. Unexpanded references are passed
    through unchanged.
    """
    parts: List[Dict[str, Any]] = []
    for ref in refs or []:
        ref = str(ref or "").strip()
        if not ref:
            continue
        expanded = expand_image(hook_manager, ref, platform=platform,
                                purpose=purpose)
        if expanded is None:
            parts.append({"type": "image_url", "image_url": {"url": ref}})
            continue
        if expanded["text"]:
            parts.append({"type": "text", "text": expanded["text"]})
        for frame in expanded["refs"]:
            parts.append({"type": "image_url", "image_url": {"url": frame}})
    return parts
