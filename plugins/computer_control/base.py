"""Shared primitives for the ``computer_control`` plugin.

Everything here is standard library only: the plugin must be importable on a
bare machine (no pyautogui / mss / pywinctl) so the tool list stays stable and
failures surface as readable messages instead of import errors.

Layering::

    base.py      errors, environment detection, screen geometry helpers
    drivers.py   input backends (ydotool / uinput / wtype / pyautogui / xdotool ...)
    win32.py     dependency-free Windows backend (SendInput / EnumWindows)
    capture.py   screenshots + OCR
    windowing.py window enumeration and activation (niri / sway / hyprland / X11 ...)
    clipboard.py clipboard read/write
    actions.py   the declarative action table + help rendering + validation
    __init__.py  the plugin: three tools (list / help / execute)
"""
from __future__ import annotations

import functools
import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from src.logger import get_logger

log = get_logger("computer_control")


# --------------------------------------------------------------------------- #
# errors
# --------------------------------------------------------------------------- #

class ControlError(Exception):
    """An action failed; ``message`` is shown to the model, ``hint`` too."""

    def __init__(self, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.hint = hint

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"success": False, "error": self.message}
        if self.hint:
            out["hint"] = self.hint
        return out


class NotSupported(ControlError):
    """This backend cannot do it — the caller may fall back to the next one."""


# --------------------------------------------------------------------------- #
# environment
# --------------------------------------------------------------------------- #

@dataclass
class Env:
    """Where we are running: OS, display session and compositor."""

    platform: str                 # linux / windows / macos
    session: str                  # wayland / x11 / native / headless
    compositor: str               # niri / sway / hyprland / gnome / kde / unknown
    notes: List[str] = field(default_factory=list)

    @property
    def is_linux(self) -> bool:
        return self.platform == "linux"

    def as_dict(self) -> Dict[str, Any]:
        return {
            "os": self.platform,
            "session": self.session,
            "compositor": self.compositor,
        }


def _which(name: str) -> Optional[str]:
    return shutil.which(name)


def _run(cmd: List[str], timeout: float = 5.0,
         stdin_data: Optional[bytes] = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, capture_output=True, timeout=timeout,
        stdin=subprocess.DEVNULL if stdin_data is None else None,
        input=stdin_data,
    )


def has(cmd: str) -> bool:
    """True when ``cmd`` is on PATH (cached)."""
    return _which(cmd) is not None


@functools.lru_cache(maxsize=1)
def detect_env() -> Env:
    system = platform.system()
    if system == "Windows":
        return Env("windows", "native", "windows")
    if system == "Darwin":
        return Env("macos", "native", "aqua")

    notes: List[str] = []
    if os.environ.get("WAYLAND_DISPLAY"):
        session = "wayland"
    elif os.environ.get("DISPLAY"):
        session = "x11"
    elif os.environ.get("XDG_SESSION_TYPE"):
        session = os.environ["XDG_SESSION_TYPE"]
    else:
        session = "headless"

    if os.environ.get("NIRI_SOCKET") or (session == "wayland" and has("niri")):
        compositor = "niri"
    elif os.environ.get("SWAYSOCK"):
        compositor = "sway"
    elif os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        compositor = "hyprland"
    elif os.environ.get("KDE_FULL_SESSION"):
        compositor = "kde"
    elif "GNOME" in (os.environ.get("XDG_CURRENT_DESKTOP") or ""):
        compositor = "gnome"
    else:
        compositor = "unknown"

    if session == "headless":
        notes.append("没有检测到图形会话（DISPLAY / WAYLAND_DISPLAY 均为空）")
    return Env("linux", session, compositor, notes)


# --------------------------------------------------------------------------- #
# screen geometry
# --------------------------------------------------------------------------- #

@dataclass
class Screen:
    width: int
    height: int
    x: int = 0
    y: int = 0
    source: str = "guess"
    scale: float = 1.0

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"width": self.width, "height": self.height,
                               "x": self.x, "y": self.y, "source": self.source}
        if self.scale and abs(self.scale - 1.0) > 0.01:
            out["scale"] = self.scale
            out["note"] = ("坐标使用物理像素（与截图一致）；界面缩放 "
                           f"{self.scale}x 时，逻辑坐标需乘以该值")
        return out


def _json(cmd: List[str], timeout: float = 4.0) -> Any:
    try:
        proc = _run(cmd, timeout=timeout)
        if proc.returncode != 0:
            return None
        return __import__("json").loads(proc.stdout.decode("utf-8", "replace"))
    except Exception:
        return None


def _union(outputs: List[Tuple[float, float, float, int, int]]) -> Tuple[int, int, float]:
    """Union ``(logical_x, logical_y, scale, physical_w, physical_h)`` in pixels."""
    right = bottom = 0.0
    scale = 1.0
    for lx, ly, sc, pw, ph in outputs:
        right = max(right, lx * sc + pw)
        bottom = max(bottom, ly * sc + ph)
        scale = max(scale, sc or 1.0)
    return int(round(right)), int(round(bottom)), scale


def _niri_screen() -> Optional[Screen]:
    """niri reports logical geometry + scale; coordinates need physical pixels."""
    data = _json(["niri", "msg", "--json", "outputs"])
    if not isinstance(data, dict) or not data:
        return None
    outputs: List[Tuple[float, float, float, int, int]] = []
    for out in data.values():
        logical = out.get("logical") or {}
        modes = out.get("modes") or []
        index = out.get("current_mode")
        if index is None or not isinstance(index, int) or not (0 <= index < len(modes)):
            continue
        mode = modes[index]
        scale = float(logical.get("scale") or 1.0)
        outputs.append((float(logical.get("x", 0)), float(logical.get("y", 0)),
                        scale, int(mode.get("width", 0)), int(mode.get("height", 0))))
    if not outputs:
        return None
    width, height, scale = _union(outputs)
    return Screen(width, height, 0, 0, "niri msg", scale)


def _sway_screen() -> Optional[Screen]:
    data = _json(["swaymsg", "-t", "get_outputs"])
    if not isinstance(data, list):
        return None
    outputs: List[Tuple[float, float, float, int, int]] = []
    for out in data:
        if not out.get("active"):
            continue
        rect = out.get("rect") or {}
        mode = out.get("current_mode") or {}
        scale = float(out.get("scale") or 1.0)
        width = int(mode.get("width") or rect.get("width") or 0)
        height = int(mode.get("height") or rect.get("height") or 0)
        if width and height:
            outputs.append((float(rect.get("x", 0)), float(rect.get("y", 0)),
                            scale, width, height))
    if not outputs:
        return None
    width, height, scale = _union(outputs)
    return Screen(width, height, 0, 0, "swaymsg", scale)


def _hypr_screen() -> Optional[Screen]:
    data = _json(["hyprctl", "-j", "monitors"])
    if not isinstance(data, list):
        return None
    outputs: List[Tuple[float, float, float, int, int]] = []
    for mon in data:
        if mon.get("disabled"):
            continue
        width = int(mon.get("width", 0))
        height = int(mon.get("height", 0))
        if width and height:
            outputs.append((float(mon.get("x", 0)), float(mon.get("y", 0)),
                            float(mon.get("scale") or 1.0), width, height))
    if not outputs:
        return None
    width, height, scale = _union(outputs)
    return Screen(width, height, 0, 0, "hyprctl", scale)


def _drm_screen() -> Optional[Screen]:
    try:
        root = "/sys/class/drm"
        best = (0, 0)
        for name in sorted(os.listdir(root)):
            if not re.match(r"^card\d+-", name):
                continue
            status_path = os.path.join(root, name, "status")
            modes_path = os.path.join(root, name, "modes")
            try:
                with open(status_path) as fh:
                    if fh.read().strip() != "connected":
                        continue
                with open(modes_path) as fh:
                    first = fh.readline().strip()
            except OSError:
                continue
            m = re.match(r"^(\d+)x(\d+)", first)
            if m:
                w, h = int(m.group(1)), int(m.group(2))
                if w * h > best[0] * best[1]:
                    best = (w, h)
        if best[0]:
            return Screen(best[0], best[1], 0, 0, "drm modes")
    except Exception:
        pass
    return None


def _x11_screen() -> Optional[Screen]:
    try:
        proc = _run(["xrandr"], timeout=3)
        m = re.search(rb"current\s+(\d+)\s*x\s*(\d+)", proc.stdout)
        if m:
            return Screen(int(m.group(1)), int(m.group(2)), 0, 0, "xrandr")
    except Exception:
        pass
    return None


@functools.lru_cache(maxsize=1)
def screen_size() -> Screen:
    """Best-effort logical size of the whole desktop (all outputs unioned)."""
    env = detect_env()
    if env.is_linux:
        if env.compositor == "niri":
            found = _niri_screen()
            if found:
                return found
        if has("swaymsg"):
            found = _sway_screen()
            if found:
                return found
        if has("hyprctl"):
            found = _hypr_screen()
            if found:
                return found
        if env.session == "x11":
            found = _x11_screen()
            if found:
                return found
        found = _drm_screen()
        if found:
            # DRM reports physical pixels; without scale info this is a guess.
            return found

    if env.platform == "windows":
        try:
            from .win32 import screen_size as _win_screen
            return _win_screen()
        except Exception:
            pass

    if env.platform == "macos":
        # pyautogui works in points, which is what input backends use there.
        try:
            import pyautogui  # type: ignore
            size = pyautogui.size()
            return Screen(int(size[0]), int(size[1]), 0, 0, "pyautogui")
        except Exception:
            pass
        try:
            proc = _run(["system_profiler", "SPDisplaysDataType"], timeout=8)
            m = re.search(rb"Resolution:\s*(\d+)\s*x\s*(\d+)", proc.stdout)
            if m:
                return Screen(int(m.group(1)), int(m.group(2)), 0, 0, "system_profiler")
        except Exception:
            pass

    if env.session != "headless":
        try:
            import pyautogui  # type: ignore
            size = pyautogui.size()
            return Screen(int(size[0]), int(size[1]), 0, 0, "pyautogui")
        except Exception:
            pass
    return Screen(1920, 1080, 0, 0, "guess")


def in_bounds(x: int, y: int) -> bool:
    scr = screen_size()
    return 0 <= x < scr.width and 0 <= y < scr.height


def reset_cache() -> None:
    """Drop cached environment/geometry (used by config reload / tests)."""
    detect_env.cache_clear()
    screen_size.cache_clear()


# --------------------------------------------------------------------------- #
# misc helpers
# --------------------------------------------------------------------------- #

def as_list(value: Any) -> List[str]:
    """Normalise ``"ctrl+c"`` / ``["ctrl", "c"]`` into a list of names."""
    if value is None:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split("+") if part.strip()]
    if isinstance(value, (list, tuple)):
        out: List[str] = []
        for item in value:
            out.extend(as_list(item))
        return out
    return [str(value)]


def parse_region(value: Any) -> Optional[Tuple[int, int, int, int]]:
    """Accept ``"x,y,w,h"``, ``[x, y, w, h]``, ``{"x":..,"y":..,"width":..,"height":..}``."""
    if value is None or value == "":
        return None
    if isinstance(value, dict):
        try:
            return (int(value["x"]), int(value["y"]),
                    int(value.get("width", value.get("w"))),
                    int(value.get("height", value.get("h"))))
        except Exception:
            raise ControlError("region 字典需要 x / y / width / height 四个整数")
    if isinstance(value, str):
        parts = [p for p in re.split(r"[,\sx]+", value.strip()) if p]
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        raise ControlError("region 格式无法识别，请使用 \"x,y,width,height\"")
    if len(parts) != 4:
        raise ControlError("region 需要 4 个数字：x,y,width,height")
    try:
        x, y, w, h = (int(float(p)) for p in parts)
    except Exception:
        raise ControlError("region 必须都是数字")
    if w <= 0 or h <= 0:
        raise ControlError("region 的宽高必须大于 0")
    return (x, y, w, h)


def python_hint(*packages: str) -> str:
    return "uv pip install " + " ".join(packages)
