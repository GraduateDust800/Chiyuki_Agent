"""Screen capture and OCR, with the same "try everything, never crash" spirit
as the rest of the plugin.

Capture order
-------------
================  =========================================================
Linux Wayland     ``grim`` → ``gnome-screenshot`` → ``spectacle`` → PySide6
                  → ``import`` → ``mss`` → pyautogui
Linux X11         ``mss`` → pyautogui / ImageGrab → ``import`` → ``grim``
Windows           ``ImageGrab`` → ``mss`` → pyautogui
macOS             ``screencapture`` → ``mss`` → pyautogui
================  =========================================================

OCR is optional: ``rapidocr_onnxruntime`` when installed, otherwise the
``tesseract`` CLI, otherwise a clear error that says what to install.
"""
from __future__ import annotations

import io
import os
import re
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .base import ControlError, detect_env, has

try:  # Pillow is a core dependency of the project, but stay defensive
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None  # type: ignore[assignment]


Region = Tuple[int, int, int, int]


@dataclass
class Capture:
    data: bytes                     # PNG
    width: int
    height: int
    method: str
    origin: Tuple[int, int] = (0, 0)
    region: Optional[Region] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "method": self.method,
            "origin": list(self.origin),
            "region": list(self.region) if self.region else None,
        }


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _png_size(data: bytes) -> Tuple[int, int]:
    if Image is not None:
        try:
            with Image.open(io.BytesIO(data)) as img:
                return img.size
        except Exception:
            pass
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        width, height = struct.unpack(">II", data[16:24])
        return int(width), int(height)
    return 0, 0


def _to_png(data: bytes) -> bytes:
    """Re-encode non-PNG payloads (JPEG from grim, BMP from some tools...)."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return data
    if Image is None:
        return data
    try:
        with Image.open(io.BytesIO(data)) as img:
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return data


def _crop(data: bytes, region: Region) -> Optional[bytes]:
    if Image is None:
        return None
    x, y, w, h = region
    try:
        with Image.open(io.BytesIO(data)) as img:
            box = (max(0, x), max(0, y), max(0, x) + w, max(0, y) + h)
            cropped = img.crop(box)
            buf = io.BytesIO()
            cropped.convert("RGB").save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return None


def _resize(data: bytes, width: int, height: int) -> Optional[bytes]:
    """Scale a capture into the coordinate space used for input."""
    if Image is None or width <= 0 or height <= 0:
        return None
    try:
        with Image.open(io.BytesIO(data)) as img:
            resized = img.convert("RGB").resize((width, height), Image.LANCZOS)
            buf = io.BytesIO()
            resized.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        return None


def _run(cmd: List[str], timeout: float = 15.0) -> Optional[bytes]:
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not proc.stdout or len(proc.stdout) < 100:
        return None
    return proc.stdout


def _run_to_file(cmd: List[str], suffix: str = ".png",
                 timeout: float = 15.0) -> Optional[bytes]:
    fd, path = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    try:
        proc = subprocess.run(cmd + [path], capture_output=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
        if proc.returncode == 0 and os.path.exists(path) \
                and os.path.getsize(path) > 100:
            with open(path, "rb") as fh:
                return fh.read()
        return None
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# backends: each returns raw image bytes (PNG preferred) or None
# --------------------------------------------------------------------------- #

def _grim(region: Optional[Region], cursor: bool) -> Optional[bytes]:
    if not has("grim"):
        return None
    cmd = ["grim"]
    if cursor:
        cmd.append("-c")
    if region:
        x, y, w, h = region
        cmd += ["-g", f"{x},{y} {w}x{h}"]
    cmd.append("-")
    data = _run(cmd, timeout=10)
    return _to_png(data) if data else None


def _gnome_screenshot(region=None, cursor=False) -> Optional[bytes]:
    if not has("gnome-screenshot"):
        return None
    return _run_to_file(["gnome-screenshot", "-f"])


def _spectacle(region=None, cursor=False) -> Optional[bytes]:
    if not has("spectacle"):
        return None
    return _run_to_file(["spectacle", "-b", "-n", "-f", "-o"])


def _imagemagick_import(region=None, cursor=False) -> Optional[bytes]:
    cmd_name = "import"
    if not has(cmd_name):
        return None
    return _run_to_file([cmd_name, "-window", "root"])


def _pyside6(region=None, cursor=False) -> Optional[bytes]:
    try:
        from PySide6.QtWidgets import QApplication
    except Exception:
        return None
    try:
        app = QApplication.instance()
        if not app:
            return None
        screen = app.primaryScreen()
        if not screen:
            return None
        pixmap = screen.grabWindow(0)
        if pixmap.isNull():
            return None
        buf = io.BytesIO()
        pixmap.save(buf, "PNG")
        return buf.getvalue()
    except Exception:
        return None


def _mss(region: Optional[Region], cursor: bool = False) -> Optional[bytes]:
    try:
        import mss  # type: ignore
    except Exception:
        return None
    try:
        with mss.mss() as sct:
            if region:
                x, y, w, h = region
                monitor = {"left": x, "top": y, "width": w, "height": h}
            else:
                monitor = sct.monitors[0]
            shot = sct.grab(monitor)
            if Image is not None:
                from PIL import Image as _Image
                img = _Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                return buf.getvalue()
            try:
                return mss.tools.to_png(shot.rgb, shot.size)
            except Exception:
                return None
    except Exception:
        return None


def _pil_grab(region: Optional[Region], cursor: bool = False) -> Optional[bytes]:
    if Image is None:
        return None
    try:
        from PIL import ImageGrab
    except Exception:
        return None
    try:
        box = None
        if region:
            x, y, w, h = region
            box = (x, y, x + w, y + h)
        img = ImageGrab.grab(bbox=box)
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        return None


def _screencapture_mac(region: Optional[Region], cursor: bool = False) -> Optional[bytes]:
    if not has("screencapture"):
        return None
    cmd = ["screencapture", "-x"]
    if cursor:
        cmd.append("-C")
    if region:
        x, y, w, h = region
        cmd += ["-R", f"{x},{y},{w},{h}"]
    return _run_to_file(cmd)


#: ``(name, callable, region_is_pixels)``. Backends whose region argument uses
#: *layout* coordinates (grim on a scaled output, screencapture on Retina) must
#: not receive a region: the full frame is grabbed and cropped locally instead,
#: so every coordinate stays in the same space as the input backends.
_BACKENDS: Dict[str, List[Tuple[str, Callable[..., Optional[bytes]], bool]]] = {
    "wayland": [
        ("grim", _grim, False),
        ("gnome-screenshot", _gnome_screenshot, False),
        ("spectacle", _spectacle, False),
        ("PySide6", _pyside6, False),
        ("import", _imagemagick_import, False),
        ("mss", _mss, True),
    ],
    "x11": [
        ("mss", _mss, True),
        ("ImageGrab", _pil_grab, True),
        ("import", _imagemagick_import, False),
        ("grim", _grim, False),
        ("PySide6", _pyside6, False),
    ],
    "windows": [
        ("ImageGrab", _pil_grab, True),
        ("mss", _mss, True),
    ],
    "macos": [
        ("screencapture", _screencapture_mac, False),
        ("mss", _mss, True),
        ("ImageGrab", _pil_grab, True),
    ],
}


def _candidates() -> List[Tuple[str, Callable[..., Optional[bytes]], bool]]:
    env = detect_env()
    if env.platform == "windows":
        return _BACKENDS["windows"]
    if env.platform == "macos":
        return _BACKENDS["macos"]
    if env.session == "wayland":
        return _BACKENDS["wayland"]
    if env.session == "x11":
        return _BACKENDS["x11"]
    # headless: last-ditch attempt, grim may still work through a compositor
    return [("grim", _grim, False), ("mss", _mss, True)]


def last_method() -> str:
    return _LAST[0] if _LAST else ""


_LAST: List[str] = []


def capture(region: Optional[Region] = None, cursor: bool = True,
            backend: str = "auto") -> Capture:
    """Grab the desktop (optionally a region) and return PNG bytes."""
    env = detect_env()
    # macOS captures at device pixels while input backends work in points.
    mac = env.platform == "macos"
    requested = region

    forced = str(backend or "auto").strip().lower()
    candidates = _candidates()
    if forced not in ("", "auto"):
        preferred = [c for c in candidates if c[0].lower() == forced]
        candidates = preferred or candidates

    errors: List[str] = []
    for name, func, region_is_pixels in candidates:
        # Only hand the region to backends that speak the same pixel space;
        # everything else gets a full grab that we crop ourselves.
        backend_region = region if (region_is_pixels and not mac) else None
        try:
            data = func(backend_region, cursor)
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            continue
        if not data:
            continue
        data = _to_png(data)
        width, height = _png_size(data)

        if mac:
            scr = screen_size()
            if (width, height) != (scr.width, scr.height):
                scaled = _resize(data, scr.width, scr.height)
                if scaled:
                    data = scaled
                    width, height = _png_size(data)

        # A backend that ignored the region returns the full frame: crop it.
        if requested and (width, height) != (requested[2], requested[3]):
            if width >= requested[0] + requested[2] \
                    and height >= requested[1] + requested[3]:
                cropped = _crop(data, requested)
                if cropped:
                    data = cropped
                    width, height = _png_size(data)

        _LAST[:] = [name]
        origin = (requested[0], requested[1]) if requested else (0, 0)
        return Capture(data=data, width=width, height=height, method=name,
                       origin=origin, region=requested)

    detail = "；".join(errors[:3])
    raise ControlError(
        "无法截取屏幕" + (f"（{detail}）" if detail else ""),
        hint=(
            "Wayland 请安装 grim：pacman -S grim"
            if env.platform == "linux" and env.session == "wayland"
            else "请确认当前进程能访问图形会话（DISPLAY / WAYLAND_DISPLAY）"
        ),
    )


# --------------------------------------------------------------------------- #
# OCR
# --------------------------------------------------------------------------- #

_OCR_ENGINE: Optional[Any] = None
_OCR_KIND: Optional[str] = None
_OCR_FAILED = False


def _load_ocr() -> Tuple[Optional[str], Optional[Any]]:
    global _OCR_ENGINE, _OCR_KIND, _OCR_FAILED
    if _OCR_KIND or _OCR_FAILED:
        return _OCR_KIND, _OCR_ENGINE
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore
        _OCR_ENGINE = RapidOCR()
        _OCR_KIND = "rapidocr"
        return _OCR_KIND, _OCR_ENGINE
    except Exception:
        pass
    if has("tesseract"):
        _OCR_KIND = "tesseract"
        return _OCR_KIND, None
    _OCR_FAILED = True
    return None, None


def ocr(png: bytes, origin: Tuple[int, int] = (0, 0),
        lang: str = "chi_sim+eng") -> List[Dict[str, Any]]:
    """Return ``[{"text", "box", "score"}]`` with screen-space coordinates."""
    kind, engine = _load_ocr()
    if kind is None:
        raise ControlError(
            "没有可用的 OCR 后端",
            hint=("安装 rapidocr：uv pip install rapidocr-onnxruntime opencv-python，"
                  "或安装 tesseract（pacman -S tesseract tesseract-data-chi_sim）"),
        )
    if kind == "rapidocr":
        return _ocr_rapidocr(engine, png, origin)
    return _ocr_tesseract(png, origin, lang)


def _ocr_rapidocr(engine: Any, png: bytes, origin: Tuple[int, int]) -> List[Dict[str, Any]]:
    if Image is None:
        raise ControlError("缺少 Pillow，无法进行 OCR")
    import numpy as np  # core dependency
    with Image.open(io.BytesIO(png)) as img:
        array = np.array(img.convert("RGB"))
    result = engine(array)
    rows = result[0] if isinstance(result, tuple) else getattr(result, "txts", None)
    if not rows:
        return []
    blocks: List[Dict[str, Any]] = []
    for row in rows:
        try:
            box, text, score = row[0], row[1], row[2]
        except Exception:
            continue
        points = [[float(p[0]) + origin[0], float(p[1]) + origin[1]] for p in box]
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        blocks.append({
            "text": str(text),
            "box": points,
            "center": [int((min(xs) + max(xs)) / 2), int((min(ys) + max(ys)) / 2)],
            "score": round(float(score), 3),
        })
    return blocks


def _ocr_tesseract(png: bytes, origin: Tuple[int, int],
                   lang: str) -> List[Dict[str, Any]]:
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        with open(path, "wb") as fh:
            fh.write(png)
        proc = subprocess.run(
            ["tesseract", path, "stdout", "-l", lang, "tsv"],
            capture_output=True, timeout=60, stdin=subprocess.DEVNULL,
        )
        if proc.returncode != 0:
            raise ControlError(
                f"tesseract 失败: {proc.stderr.decode('utf-8', 'replace').strip()}")
        blocks: List[Dict[str, Any]] = []
        lines = proc.stdout.decode("utf-8", "replace").splitlines()
        for line in lines[1:]:
            parts = line.split("\t")
            if len(parts) < 12:
                continue
            try:
                conf = float(parts[10])
            except ValueError:
                continue
            text = parts[11].strip()
            if not text or conf <= 0:
                continue
            left, top = int(parts[6]) + origin[0], int(parts[7]) + origin[1]
            width, height = int(parts[8]), int(parts[9])
            blocks.append({
                "text": text,
                "box": [[left, top], [left + width, top],
                        [left + width, top + height], [left, top + height]],
                "center": [left + width // 2, top + height // 2],
                "score": round(conf / 100, 3),
            })
        return blocks
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def ocr_available() -> Tuple[bool, str]:
    kind, _ = _load_ocr()
    if kind == "rapidocr":
        return True, "rapidocr"
    if kind == "tesseract":
        return True, "tesseract"
    return False, "未安装（rapidocr-onnxruntime 或 tesseract）"
