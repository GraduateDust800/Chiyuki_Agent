"""Turn a generated sprite into a transparent bust.

The image APIs this plugin talks to cannot promise an alpha channel, so a
sprite is *painted on a flat chroma-key backdrop* (see
:meth:`plugins.galgame.autodraw.AutoDraw._compose`) and keyed out here. The
result is a PNG with a real alpha channel that the frontend can stand in the
bottom-left corner of the dialogue box without a visible card or frame.

Two guards keep a failed key from eating the picture:

* the backdrop has to be flat — a bokeh / gradient backdrop (the model ignored
  the instruction) is left untouched and returned as-is;
* the key is only allowed to erase pixels *near the key colour*, and if it
  would erase almost everything the original bytes win.

Pillow and numpy ship with the core project, so nothing extra is installed.
"""
from __future__ import annotations

import io
from typing import Optional, Tuple

try:  # Pillow is a core dependency; degrade gracefully if it ever goes away.
    from PIL import Image, ImageFilter
except Exception:  # pragma: no cover - optional at import time
    Image = None  # type: ignore[assignment]
    ImageFilter = None  # type: ignore[assignment]

try:
    import numpy as np
except Exception:  # pragma: no cover - optional at import time
    np = None  # type: ignore[assignment]

DEFAULT_KEY_COLOR = "#00b140"  # i18n: keep

#: A border whose channels deviate more than this is not a flat backdrop.
_FLAT_SPREAD = 22.0
#: Distance (RGB euclidean) from the key colour that is still background.
_KEY_LOW = 58.0
#: Distance at which a pixel is fully opaque again (soft edge in between).
_KEY_HIGH = 142.0

RGB = Tuple[int, int, int]


def hex_to_rgb(value: str) -> Optional[RGB]:
    """``"#00b140"`` / ``"0b1"`` -> ``(0, 177, 64)``; ``None`` when unparsable."""
    text = str(value or "").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(char * 2 for char in text)
    if len(text) != 6:
        return None
    try:
        return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
    except ValueError:
        return None


def cut_out(data: bytes, key_color: str = DEFAULT_KEY_COLOR,
            *, low: float = _KEY_LOW, high: float = _KEY_HIGH) -> bytes:
    """Key the flat backdrop out of ``data``; return PNG bytes or ``b""``.

    ``b""`` means "not worth cutting" (already transparent but unreadable,
    the backdrop is not flat, or nothing else survived) — the caller should
    keep the original picture.
    """
    if not data or Image is None or np is None:
        return b""
    try:
        source = Image.open(io.BytesIO(data))
        source.load()
        image = source.convert("RGBA")
    except Exception:
        return b""

    array = np.asarray(image, dtype=np.int16)
    alpha = array[..., 3]
    # Some models already return a real alpha channel; trust it and just crop.
    if int(alpha.min()) < 250:
        return _encode_crop(image)

    rgb = array[..., :3].astype(np.float32)
    height, width = rgb.shape[:2]
    if height < 8 or width < 8:
        return b""

    border = np.concatenate([
        rgb[0, :, :], rgb[-1, :, :], rgb[:, 0, :], rgb[:, -1, :],
    ]).astype(np.float32)
    border_median = np.median(border, axis=0)
    spread = float(border.std(axis=0).max())

    key = hex_to_rgb(key_color) or hex_to_rgb(DEFAULT_KEY_COLOR) or (0, 177, 64)
    key_array = np.array(key, dtype=np.float32)
    if float(np.abs(border_median - key_array).max()) > 100.0:
        # The model painted something else; only adopt it if it is still flat.
        if spread > _FLAT_SPREAD:
            return b""
        key_array = border_median.astype(np.float32)

    distance = np.sqrt(((rgb - key_array) ** 2).sum(axis=2))
    ramp = np.clip((distance - low) / max(1.0, high - low), 0.0, 1.0)
    if float((ramp >= 0.999).mean()) < 0.06:
        return b""  # keying would erase nearly the whole picture

    rgb = _despill(rgb, key_array)
    alpha = (ramp * 255.0).astype(np.uint8)
    alpha = _eat_spill(alpha, rgb, key_array)
    mask = np.asarray(
        Image.fromarray(alpha).filter(ImageFilter.GaussianBlur(0.6))
    )
    rgba = np.dstack([rgb.clip(0, 255).astype(np.uint8), mask])
    return _encode_crop(Image.fromarray(rgba, "RGBA"))


def _spilled(rgb, key):
    """Pixels the key colour leaked into (the key channel reads highest)."""
    channel = int(np.argmax(np.asarray(key, dtype=np.float32)))
    others = [index for index in range(3) if index != channel]
    limit = np.maximum(rgb[..., others[0]], rgb[..., others[1]])
    return (rgb[..., channel] - limit) > 8.0


def _despill(rgb, key):
    """Pull the key colour out of the picture so no coloured fringe is left.

    The model bleeds the backdrop into the silhouette edge, and those pixels
    are *opaque* to a plain colour key: they survive as a green outline around
    the hair. Clamping the key channel to the other two neutralises it.
    """
    out = rgb.copy()
    channel = int(np.argmax(np.asarray(key, dtype=np.float32)))
    others = [index for index in range(3) if index != channel]
    limit = np.maximum(out[..., others[0]], out[..., others[1]])
    leaked = out[..., channel] > limit + 8.0
    out[..., channel] = np.where(leaked, limit, out[..., channel])
    return out


def _eat_spill(alpha, rgb, key, depth: Optional[int] = None):
    """Erase key-coloured pixels that touch the transparent background.

    A key-coloured sliver between two hair strands belongs to the backdrop,
    not to her. Growing the transparent area into key-coloured neighbours for a few
    pixels removes those slivers without touching the character's own colour.
    """
    height, width = alpha.shape[:2]
    if depth is None:
        depth = int(max(3, min(14, round(min(height, width) / 160))))
    hole = alpha <= 24
    if not hole.any():
        return alpha
    spilled = _spilled(rgb, key)
    out = alpha.copy()
    for _ in range(depth):
        grown = hole | (
            np.roll(hole, 1, axis=0) | np.roll(hole, -1, axis=0)
            | np.roll(hole, 1, axis=1) | np.roll(hole, -1, axis=1)
        )
        grown &= hole | spilled
        if not bool((grown & ~hole).any()):
            break
        hole = grown
    out[hole] = 0
    return out


def _encode_crop(image) -> bytes:
    """Trim the transparent margin so the bust fills whatever box CSS gives it."""
    alpha = image.getchannel("A")
    # A 256-entry lookup table is far faster than a per-pixel lambda on a
    # 3-megapixel sprite.
    opaque = [0] * 21 + [255] * (256 - 21)
    box = alpha.point(opaque).getbbox()
    if box:
        pad = 3
        box = (
            max(0, box[0] - pad), max(0, box[1] - pad),
            min(image.width, box[2] + pad), min(image.height, box[3] + pad),
        )
        image = image.crop(box)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
