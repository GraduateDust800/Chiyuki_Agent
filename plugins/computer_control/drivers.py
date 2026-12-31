"""Input backends: move the pointer and type on any desktop we can reach.

Design notes
------------
*Every* backend is optional. ``Controller`` keeps an ordered chain per
capability (pointer / keyboard) and falls through to the next backend when one
reports :class:`NotSupported`, so a machine with only ``wtype`` still gets
keyboard support, and a bare Linux box with ``/dev/uinput`` gets both without
installing anything.

Backend priority
----------------
================  ======================================================
Linux Wayland     ``ydotool`` → ``uinput`` / ``ydotool`` → ``wtype`` → ``uinput``
Linux X11         ``pyautogui`` → ``xdotool`` → ``uinput``
Windows           ``pyautogui`` → ``win32`` (ctypes SendInput, no deps)
macOS             ``pyautogui`` → ``osascript`` (keyboard only)
================  ======================================================

``input_backend`` in the config pins one backend (``auto`` keeps the table
above).
"""
from __future__ import annotations

import os
import struct
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from .base import ControlError, NotSupported, detect_env, has, screen_size


# --------------------------------------------------------------------------- #
# backend interface
# --------------------------------------------------------------------------- #

class InputBackend:
    name = "base"
    supports_pointer = False
    supports_keyboard = False

    def __init__(self, cfg: Optional[Dict[str, Any]] = None):
        self.cfg = cfg or {}

    def available(self) -> bool:
        return False

    # -- pointer ---------------------------------------------------------- #
    def move(self, x: int, y: int, duration: float = 0.2) -> None:
        raise NotSupported(f"{self.name} 不支持鼠标移动")

    def click(self, x: Optional[int], y: Optional[int], button: str = "left",
              count: int = 1, interval: float = 0.08) -> None:
        raise NotSupported(f"{self.name} 不支持鼠标点击")

    def button(self, button: str, pressed: bool) -> None:
        raise NotSupported(f"{self.name} 不支持鼠标按下/松开")

    def wheel(self, dy: int, dx: int = 0) -> None:
        raise NotSupported(f"{self.name} 不支持滚轮")

    def drag(self, x1: int, y1: int, x2: int, y2: int,
             duration: float = 0.4, button: str = "left") -> None:
        steps = max(2, min(30, int(duration * 30) or 2))
        self.move(x1, y1, 0)
        time.sleep(0.05)
        self.button(button, True)
        try:
            for i in range(1, steps + 1):
                x = x1 + (x2 - x1) * i / steps
                y = y1 + (y2 - y1) * i / steps
                self.move(int(x), int(y), 0)
                time.sleep(max(0.01, duration / steps))
        finally:
            self.button(button, False)

    # -- keyboard --------------------------------------------------------- #
    def type_text(self, text: str, interval: float = 0.01) -> None:
        raise NotSupported(f"{self.name} 不支持键盘输入")

    def press(self, key: str, count: int = 1) -> None:
        raise NotSupported(f"{self.name} 不支持按键")

    def key(self, keys: List[str]) -> None:
        raise NotSupported(f"{self.name} 不支持组合键")

    def key_down(self, key: str) -> None:
        raise NotSupported(f"{self.name} 不支持按住按键")

    def key_up(self, key: str) -> None:
        raise NotSupported(f"{self.name} 不支持释放按键")

    # -- helpers ---------------------------------------------------------- #
    def _run(self, cmd: List[str], stdin: Optional[bytes] = None,
             timeout: float = 10.0) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                cmd, capture_output=True, timeout=timeout,
                input=stdin,
                stdin=subprocess.DEVNULL if stdin is None else None,
            )
        except FileNotFoundError:
            raise NotSupported(f"{cmd[0]} 未安装")
        except subprocess.TimeoutExpired:
            raise ControlError(f"{cmd[0]} 执行超时")


BUTTON_CODES = {"left": 1, "middle": 2, "right": 3}


def _check_button(button: str) -> str:
    btn = (button or "left").lower()
    if btn not in ("left", "middle", "right"):
        raise ControlError(f"未知鼠标键：{button}（可选 left / middle / right）")
    return btn


# --------------------------------------------------------------------------- #
# Linux: /dev/uinput (zero dependencies, works on Wayland and X11)
# --------------------------------------------------------------------------- #

class UinputBackend(InputBackend):
    """Virtual absolute-pointer + keyboard device created via ``/dev/uinput``.

    The kernel device is created once and kept open for the process lifetime;
    it disappears when the file descriptor is closed. Absolute coordinates use
    the same 0..32767 convention as ``ydotool`` (``INPUT_PROP_DIRECT``), which
    compositors map onto the output.
    """

    name = "uinput"
    supports_pointer = True
    supports_keyboard = True

    UINPUT = "/dev/uinput"
    UI_SET_EVBIT = 0x40045564
    UI_SET_KEYBIT = 0x40045565
    UI_SET_RELBIT = 0x40045566
    UI_SET_ABSBIT = 0x40045567
    UI_SET_PROPBIT = 0x4004556E
    UI_ABS_SETUP = 0x401C5504
    UI_DEV_SETUP = 0x405C5503
    UI_DEV_CREATE = 0x5501
    UI_DEV_DESTROY = 0x5502

    EV_SYN, EV_KEY, EV_REL, EV_ABS = 0, 1, 2, 3
    ABS_X, ABS_Y = 0, 1
    REL_WHEEL, REL_HWHEEL = 8, 6
    BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 272, 273, 274
    PROP_DIRECT = 1
    ABS_MAX = 0x7FFF

    #: evdev key codes (Linux input-event-codes.h)
    KEYS = {
        "esc": 1, "escape": 1,
        "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9,
        "9": 10, "0": 11, "minus": 12, "equal": 13, "backspace": 14, "tab": 15,
        "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "y": 21, "u": 22, "i": 23,
        "o": 24, "p": 25, "bracketleft": 26, "bracketright": 27,
        "enter": 28, "return": 28, "ctrl": 29, "control": 29,
        "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35, "j": 36, "k": 37,
        "l": 38, "semicolon": 39, "apostrophe": 40, "grave": 41, "shift": 42,
        "backslash": 43, "z": 44, "x": 45, "c": 46, "v": 47, "b": 48, "n": 49,
        "m": 50, "comma": 51, "period": 52, "slash": 53, "rightshift": 54,
        "alt": 56, "space": 57, "capslock": 58,
        "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64, "f7": 65,
        "f8": 66, "f9": 67, "f10": 68, "numlock": 69, "scrolllock": 70,
        "f11": 87, "f12": 88, "rightctrl": 97, "rightalt": 100,
        "home": 102, "up": 103, "pageup": 104, "left": 105, "right": 106,
        "end": 107, "down": 108, "pagedown": 109, "insert": 110, "delete": 111,
        "super": 125, "win": 125, "meta": 125, "menu": 139,
    }
    SHIFTED = {
        "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7",
        "*": "8", "(": "9", ")": "0", "_": "minus", "+": "equal",
        "{": "bracketleft", "}": "bracketright", "|": "backslash",
        ":": "semicolon", '"': "apostrophe", "~": "grave",
        "<": "comma", ">": "period", "?": "slash",
    }
    PLAIN = {
        "-": "minus", "=": "equal", "[": "bracketleft", "]": "bracketright",
        "\\": "backslash", ";": "semicolon", "'": "apostrophe",
        "`": "grave", ",": "comma", ".": "period", "/": "slash",
        " ": "space",
    }

    def __init__(self, cfg=None):
        super().__init__(cfg)
        self._fd: Optional[int] = None
        self._lock = None
        self._size: Optional[Tuple[int, int]] = None

    # -- device lifecycle ------------------------------------------------- #
    def available(self) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        return os.path.exists(self.UINPUT) and os.access(self.UINPUT, os.W_OK)

    def _ensure_device(self) -> int:
        if self._fd is not None:
            return self._fd
        import fcntl

        try:
            fd = os.open(self.UINPUT, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as exc:
            raise NotSupported(
                f"无法打开 {self.UINPUT}: {exc}",
                hint="把当前用户加入 uinput 组（udev 规则）后重登录，或安装 ydotool",
            )

        def ctl(req: int, val: Any = 0):
            fcntl.ioctl(fd, req, val)

        try:
            for ev in (self.EV_SYN, self.EV_KEY, self.EV_ABS, self.EV_REL):
                ctl(self.UI_SET_EVBIT, ev)
            for rel in (self.REL_WHEEL, self.REL_HWHEEL):
                ctl(self.UI_SET_RELBIT, rel)
            for axis in (self.ABS_X, self.ABS_Y):
                # struct input_absinfo {value, min, max, fuzz, flat, resolution}
                ctl(self.UI_ABS_SETUP, struct.pack(
                    "H2xiiiiii", axis, 0, 0, self.ABS_MAX, 0, 0, 0))
                ctl(self.UI_SET_ABSBIT, axis)
            for btn in (self.BTN_LEFT, self.BTN_RIGHT, self.BTN_MIDDLE):
                ctl(self.UI_SET_KEYBIT, btn)
            for code in set(self.KEYS.values()):
                ctl(self.UI_SET_KEYBIT, code)
            ctl(self.UI_SET_PROPBIT, self.PROP_DIRECT)
            name = b"chiyuki-computer-control"
            ctl(self.UI_DEV_SETUP, struct.pack("HHHH", 3, 1, 1, 1)
                + name.ljust(80, b"\0") + struct.pack("I", 0))
            ctl(self.UI_DEV_CREATE)
        except Exception as exc:
            os.close(fd)
            raise NotSupported(f"创建 uinput 设备失败: {exc}")

        time.sleep(0.25)
        self._fd = fd
        return fd

    def close(self) -> None:
        if self._fd is not None:
            import fcntl
            try:
                fcntl.ioctl(self._fd, self.UI_DEV_DESTROY, 0)
            except Exception:
                pass
            try:
                os.close(self._fd)
            except Exception:
                pass
            self._fd = None

    # -- low level -------------------------------------------------------- #
    def _emit(self, type_: int, code: int, value: int) -> None:
        fd = self._ensure_device()
        try:
            os.write(fd, struct.pack("llHHi", 0, 0, type_, code, value))
        except OSError as exc:
            raise ControlError(f"写入 uinput 事件失败: {exc}")

    def _sync(self) -> None:
        self._emit(self.EV_SYN, 0, 0)

    def _abs(self, x: int, y: int) -> None:
        if self._size is None:
            scr = screen_size()
            self._size = (max(1, scr.width - 1), max(1, scr.height - 1))
        w, h = self._size
        vx = max(0, min(self.ABS_MAX, round(x * self.ABS_MAX / w)))
        vy = max(0, min(self.ABS_MAX, round(y * self.ABS_MAX / h)))
        self._emit(self.EV_ABS, self.ABS_X, vx)
        self._emit(self.EV_ABS, self.ABS_Y, vy)
        self._sync()

    def _btn_code(self, button: str) -> int:
        return {"left": self.BTN_LEFT, "right": self.BTN_RIGHT,
                "middle": self.BTN_MIDDLE}[button]

    def _keycode(self, key: str) -> Tuple[int, bool]:
        """``"A"`` → ``(30, True)``; ``"enter"`` → ``(28, False)``."""
        # Single characters must not be stripped: " " is a space key.
        name = key if len(key) <= 1 else key.strip()
        if not name:
            raise ControlError("按键名不能为空")
        if len(name) == 1:
            if "a" <= name <= "z":
                return self.KEYS[name], False
            if "A" <= name <= "Z":
                return self.KEYS[name.lower()], True
            if name in self.SHIFTED:
                return self.KEYS[self.SHIFTED[name]], True
            if name in self.PLAIN:
                return self.KEYS[self.PLAIN[name]], False
            if name in self.KEYS:
                return self.KEYS[name], False
        lowered = name.lower()
        if lowered in self.KEYS:
            return self.KEYS[lowered], False
        if len(name) == 1 and ord(name) > 127:
            raise ControlError(
                f"uinput 后端无法直接输入非 ASCII 字符：{name}",
                hint="用 type_text 的 method=clipboard（剪贴板粘贴）来输入中文/emoji",
            )
        raise ControlError(
            f"不认识按键：{name}",
            hint="可用形如 a / A / enter / tab / esc / up / f5 / ctrl 的键名",
        )

    # -- pointer ---------------------------------------------------------- #
    def move(self, x: int, y: int, duration: float = 0.2) -> None:
        self._abs(int(x), int(y))

    def click(self, x: Optional[int], y: Optional[int], button: str = "left",
              count: int = 1, interval: float = 0.08) -> None:
        button = _check_button(button)
        if x is not None and y is not None:
            self.move(int(x), int(y), 0)
            time.sleep(0.02)
        code = self._btn_code(button)
        for i in range(max(1, int(count))):
            self._emit(self.EV_KEY, code, 1)
            self._sync()
            self._emit(self.EV_KEY, code, 0)
            self._sync()
            if i + 1 < count:
                time.sleep(max(0.01, interval))

    def button(self, button: str, pressed: bool) -> None:
        self._emit(self.EV_KEY, self._btn_code(_check_button(button)),
                   1 if pressed else 0)
        self._sync()

    def wheel(self, dy: int, dx: int = 0) -> None:
        if dy:
            self._emit(self.EV_REL, self.REL_WHEEL, int(dy))
        if dx:
            self._emit(self.EV_REL, self.REL_HWHEEL, int(dx))
        self._sync()

    # -- keyboard --------------------------------------------------------- #
    def type_text(self, text: str, interval: float = 0.01) -> None:
        for ch in text:
            if ch == "\n":
                code, shift = self.KEYS["enter"], False
            elif ch == "\t":
                code, shift = self.KEYS["tab"], False
            else:
                code, shift = self._keycode(ch)
            if shift:
                self._emit(self.EV_KEY, self.KEYS["shift"], 1)
            self._emit(self.EV_KEY, code, 1)
            self._sync()
            self._emit(self.EV_KEY, code, 0)
            if shift:
                self._emit(self.EV_KEY, self.KEYS["shift"], 0)
            self._sync()
            if interval:
                time.sleep(interval)

    def press(self, key: str, count: int = 1) -> None:
        code, shift = self._keycode(key)
        for _ in range(max(1, int(count))):
            if shift:
                self._emit(self.EV_KEY, self.KEYS["shift"], 1)
            self._emit(self.EV_KEY, code, 1)
            self._sync()
            self._emit(self.EV_KEY, code, 0)
            if shift:
                self._emit(self.EV_KEY, self.KEYS["shift"], 0)
            self._sync()

    def key(self, keys: List[str]) -> None:
        if not keys:
            raise ControlError("hotkey 需要至少一个键")
        codes = [self._keycode(k) for k in keys]
        held: List[int] = []
        for code, shift in codes:
            if shift and self.KEYS["shift"] not in held:
                self._emit(self.EV_KEY, self.KEYS["shift"], 1)
                held.append(self.KEYS["shift"])
            self._emit(self.EV_KEY, code, 1)
            self._sync()
            held.append(code)
        for code in reversed(held):
            self._emit(self.EV_KEY, code, 0)
            self._sync()

    def key_down(self, key: str) -> None:
        code, shift = self._keycode(key)
        if shift:
            self._emit(self.EV_KEY, self.KEYS["shift"], 1)
        self._emit(self.EV_KEY, code, 1)
        self._sync()

    def key_up(self, key: str) -> None:
        code, shift = self._keycode(key)
        self._emit(self.EV_KEY, code, 0)
        if shift:
            self._emit(self.EV_KEY, self.KEYS["shift"], 0)
        self._sync()


# --------------------------------------------------------------------------- #
# Linux: ydotool
# --------------------------------------------------------------------------- #

class YdotoolBackend(InputBackend):
    name = "ydotool"
    supports_pointer = True
    supports_keyboard = True

    BTN = {"left": "0xC0", "right": "0xC2", "middle": "0xC1"}

    def available(self) -> bool:
        return sys.platform.startswith("linux") and has("ydotool")

    def _call(self, args: List[str], stdin: Optional[bytes] = None) -> None:
        proc = self._run(["ydotool"] + args, stdin=stdin)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()
            raise NotSupported(
                f"ydotool 执行失败: {err or proc.returncode}",
                hint="确认 ydotoold 正在运行（systemctl --user enable --now ydotoold）",
            )

    def move(self, x: int, y: int, duration: float = 0.2) -> None:
        self._call(["mousemove", "--absolute", str(int(x)), str(int(y))])

    def click(self, x: Optional[int], y: Optional[int], button: str = "left",
              count: int = 1, interval: float = 0.08) -> None:
        button = _check_button(button)
        if x is not None and y is not None:
            self.move(x, y)
            time.sleep(0.02)
        for i in range(max(1, int(count))):
            self._call(["click", self.BTN[button]])
            if i + 1 < count:
                time.sleep(max(0.01, interval))

    def button(self, button: str, pressed: bool) -> None:
        self._call([
            "mousedown" if pressed else "mouseup",
            self.BTN[_check_button(button)],
        ])

    def wheel(self, dy: int, dx: int = 0) -> None:
        self._call(["scroll", "--dx", str(int(dx)), "--dy", str(int(dy))])

    def type_text(self, text: str, interval: float = 0.01) -> None:
        self._call(["type", "--file", "-"], stdin=text.encode("utf-8"))

    def press(self, key: str, count: int = 1) -> None:
        for _ in range(max(1, int(count))):
            self._call(["key", _ydotool_key(key)])

    def key(self, keys: List[str]) -> None:
        self._call(["key", "+".join(_ydotool_key(k) for k in keys)])

    def key_down(self, key: str) -> None:
        self._call(["key", f"{_ydotool_key(key)}:1"])

    def key_up(self, key: str) -> None:
        self._call(["key", f"{_ydotool_key(key)}:0"])


def _ydotool_key(key: str) -> str:
    mapping = {
        "return": "enter", "escape": "esc", "control": "ctrl",
        "win": "meta", "super": "meta", "pageup": "pageup",
        "pagedown": "pagedown",
    }
    return mapping.get(key.strip().lower(), key.strip().lower())


# --------------------------------------------------------------------------- #
# Linux Wayland: wtype (keyboard only)
# --------------------------------------------------------------------------- #

class WtypeBackend(InputBackend):
    name = "wtype"
    supports_keyboard = True

    KEYSYMS = {
        "ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift",
        "super": "logo", "win": "logo", "meta": "logo",
        "enter": "Return", "return": "Return", "tab": "Tab",
        "esc": "Escape", "escape": "Escape", "backspace": "BackSpace",
        "delete": "Delete", "space": "space", "insert": "Insert",
        "up": "Up", "down": "Down", "left": "Left", "right": "Right",
        "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next",
        "minus": "minus", "equal": "equal", "comma": "comma",
        "period": "period", "slash": "slash", "semicolon": "semicolon",
        "apostrophe": "apostrophe", "bracketleft": "bracketleft",
        "bracketright": "bracketright", "backslash": "backslash",
        "grave": "grave", "capslock": "Caps_Lock", "menu": "Menu",
    }

    def available(self) -> bool:
        return sys.platform.startswith("linux") and has("wtype")

    def _keysym(self, key: str) -> str:
        name = key.strip()
        if not name:
            raise ControlError("按键名不能为空")
        lowered = name.lower()
        if lowered in self.KEYSYMS:
            return self.KEYSYMS[lowered]
        if lowered.startswith("f") and lowered[1:].isdigit():
            return "F" + lowered[1:]
        if len(name) == 1:
            return name
        return name

    def _call(self, args: List[str]) -> None:
        proc = self._run(["wtype"] + args)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()
            raise ControlError(f"wtype 执行失败: {err or proc.returncode}")

    def type_text(self, text: str, interval: float = 0.01) -> None:
        if not text:
            return
        delay = str(max(0, int(interval * 1000)))
        # A lone "-" makes wtype read the text from stdin, which survives
        # leading dashes and unusual characters better than argv.
        proc = self._run(["wtype", "-d", delay, "-"], stdin=text.encode("utf-8"))
        if proc.returncode != 0:
            self._call(["-d", delay, "--", text])

    def press(self, key: str, count: int = 1) -> None:
        sym = self._keysym(key)
        for _ in range(max(1, int(count))):
            self._call(["-k", sym])

    def key(self, keys: List[str]) -> None:
        if not keys:
            raise ControlError("hotkey 需要至少一个键")
        syms = [self._keysym(k) for k in keys]
        args: List[str] = []
        for sym in syms[:-1]:
            args += ["-M", sym]
        args += ["-k", syms[-1]]
        for sym in reversed(syms[:-1]):
            args += ["-m", sym]
        self._call(args)


# --------------------------------------------------------------------------- #
# pyautogui (X11 / Windows / macOS; optional dependency)
# --------------------------------------------------------------------------- #

class PyAutoGUIBackend(InputBackend):
    name = "pyautogui"
    supports_pointer = True
    supports_keyboard = True

    def __init__(self, cfg=None):
        super().__init__(cfg)
        self._gui = None

    def available(self) -> bool:
        if detect_env().session == "headless":
            return False
        try:
            import pyautogui  # noqa: F401
        except Exception:
            return False
        return True

    def _g(self):
        if self._gui is None:
            import pyautogui
            pyautogui.FAILSAFE = False
            pyautogui.PAUSE = 0.02
            self._gui = pyautogui
        return self._gui

    def move(self, x: int, y: int, duration: float = 0.2) -> None:
        self._g().moveTo(int(x), int(y), duration=max(0.0, float(duration)))

    def click(self, x: Optional[int], y: Optional[int], button: str = "left",
              count: int = 1, interval: float = 0.08) -> None:
        gui = self._g()
        button = _check_button(button)
        kwargs = {"button": button, "clicks": max(1, int(count)),
                  "interval": max(0.01, interval)}
        if x is not None and y is not None:
            kwargs.update({"x": int(x), "y": int(y)})
        gui.click(**kwargs)

    def button(self, button: str, pressed: bool) -> None:
        gui = self._g()
        button = _check_button(button)
        gui.mouseDown(button=button) if pressed else gui.mouseUp(button=button)

    def wheel(self, dy: int, dx: int = 0) -> None:
        gui = self._g()
        if dy:
            gui.scroll(int(dy))
        if dx:
            gui.hscroll(int(dx))

    def type_text(self, text: str, interval: float = 0.01) -> None:
        gui = self._g()
        try:
            gui.write(text, interval=max(0.0, interval))
        except Exception as exc:  # non-ASCII on some platforms
            raise NotSupported(f"pyautogui 无法输入该文本: {exc}")

    def press(self, key: str, count: int = 1) -> None:
        self._g().press(key, presses=max(1, int(count)))

    def key(self, keys: List[str]) -> None:
        if not keys:
            raise ControlError("hotkey 需要至少一个键")
        self._g().hotkey(*[k.lower() for k in keys])

    def key_down(self, key: str) -> None:
        self._g().keyDown(key)

    def key_up(self, key: str) -> None:
        self._g().keyUp(key)


# --------------------------------------------------------------------------- #
# X11: xdotool (command based)
# --------------------------------------------------------------------------- #

class XdotoolBackend(InputBackend):
    name = "xdotool"
    supports_pointer = True
    supports_keyboard = True

    def available(self) -> bool:
        env = detect_env()
        return env.is_linux and env.session == "x11" and has("xdotool")

    def _call(self, args: List[str], stdin: Optional[bytes] = None) -> None:
        proc = self._run(["xdotool"] + args, stdin=stdin)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()
            raise ControlError(f"xdotool 执行失败: {err or proc.returncode}")

    def move(self, x: int, y: int, duration: float = 0.2) -> None:
        self._call(["mousemove", str(int(x)), str(int(y))])

    def click(self, x: Optional[int], y: Optional[int], button: str = "left",
              count: int = 1, interval: float = 0.08) -> None:
        args = ["click", "--repeat", str(max(1, int(count))),
                "--delay", str(int(max(0.01, interval) * 1000)),
                str(BUTTON_CODES[_check_button(button)])]
        if x is not None and y is not None:
            args = ["mousemove", str(int(x)), str(int(y))] + args
        self._call(args)

    def button(self, button: str, pressed: bool) -> None:
        self._call(["mousedown" if pressed else "mouseup",
                    str(BUTTON_CODES[_check_button(button)])])

    def wheel(self, dy: int, dx: int = 0) -> None:
        if dy:
            self._call(["click", "--repeat", str(abs(int(dy))),
                        "4" if dy > 0 else "5"])
        if dx:
            self._call(["click", "--repeat", str(abs(int(dx))),
                        "6" if dx > 0 else "7"])

    def type_text(self, text: str, interval: float = 0.01) -> None:
        if not text:
            return
        self._call(["type", "--clearmodifiers",
                    "--delay", str(max(0, int(interval * 1000))), "--", text])

    def press(self, key: str, count: int = 1) -> None:
        for _ in range(max(1, int(count))):
            self._call(["key", "--clearmodifiers", key])

    def key(self, keys: List[str]) -> None:
        self._call(["key", "--clearmodifiers", "+".join(keys)])

    def key_down(self, key: str) -> None:
        self._call(["keydown", key])

    def key_up(self, key: str) -> None:
        self._call(["keyup", key])


# --------------------------------------------------------------------------- #
# macOS: osascript fallback (keyboard only, no extra dependencies)
# --------------------------------------------------------------------------- #

class OsascriptBackend(InputBackend):
    name = "osascript"
    supports_keyboard = True

    KEYCODES = {
        "enter": 36, "return": 36, "tab": 48, "space": 49, "delete": 51,
        "backspace": 51, "esc": 53, "escape": 53, "left": 123, "right": 124,
        "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116,
        "pagedown": 121, "f1": 122, "f2": 120, "f3": 99, "f4": 118,
        "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
        "f11": 103, "f12": 111,
    }

    def available(self) -> bool:
        env = detect_env()
        return env.platform == "macos" and has("osascript")

    def _osascript(self, script: str) -> None:
        proc = self._run(["osascript", "-e", script])
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()
            raise ControlError(
                f"osascript 执行失败: {err}",
                hint="需要在「系统设置 → 隐私与安全性 → 辅助功能」中授权终端/应用",
            )

    def type_text(self, text: str, interval: float = 0.01) -> None:
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        self._osascript(
            f'tell application "System Events" to keystroke "{escaped}"')

    def press(self, key: str, count: int = 1) -> None:
        code = self.KEYCODES.get(key.strip().lower())
        if code is None:
            if len(key) == 1:
                return self.type_text(key * max(1, int(count)))
            raise ControlError(f"osascript 后端不认识按键：{key}")
        for _ in range(max(1, int(count))):
            self._osascript(
                f'tell application "System Events" to key code {code}')

    def key(self, keys: List[str]) -> None:
        if not keys:
            raise ControlError("hotkey 需要至少一个键")
        mods = [k.lower() for k in keys[:-1]]
        final = keys[-1]
        table = {"ctrl": "control down", "control": "control down",
                 "alt": "option down", "option": "option down",
                 "shift": "shift down", "super": "command down",
                 "cmd": "command down", "command": "command down",
                 "meta": "command down", "win": "command down"}
        using = ", ".join(table[m] for m in mods if m in table)
        code = self.KEYCODES.get(final.strip().lower())
        with_clause = f" using {{{using}}}" if using else ""
        if code is not None:
            self._osascript(
                f'tell application "System Events" to key code {code}{with_clause}')
        elif len(final) == 1:
            escaped = final.replace("\\", "\\\\").replace('"', '\\"')
            self._osascript(
                f'tell application "System Events" to keystroke "{escaped}"{with_clause}')
        else:
            raise ControlError(f"osascript 后端不认识按键：{final}")


# --------------------------------------------------------------------------- #
# controller
# --------------------------------------------------------------------------- #

class Controller:
    """Dispatches pointer/keyboard calls along a fallback chain."""

    def __init__(self, cfg: Optional[Dict[str, Any]] = None):
        self.cfg = cfg or {}
        self._pointer: List[InputBackend] = []
        self._keyboard: List[InputBackend] = []
        self._build()

    # -- construction ----------------------------------------------------- #
    def _candidates(self) -> List[InputBackend]:
        env = detect_env()
        from . import win32  # local import: only touches ctypes on Windows

        pools = {
            "ydotool": YdotoolBackend,
            "uinput": UinputBackend,
            "wtype": WtypeBackend,
            "pyautogui": PyAutoGUIBackend,
            "xdotool": XdotoolBackend,
            "osascript": OsascriptBackend,
            "win32": win32.Win32Backend,
        }
        if env.platform == "windows":
            order = ["pyautogui", "win32"]
        elif env.platform == "macos":
            order = ["pyautogui", "osascript"]
        elif env.session == "wayland":
            order = ["ydotool", "uinput", "wtype", "pyautogui"]
        elif env.session == "x11":
            order = ["pyautogui", "xdotool", "uinput"]
        else:
            order = ["uinput", "pyautogui"]

        forced = str(self.cfg.get("input_backend") or "auto").strip().lower()
        if forced not in ("", "auto") and forced in pools:
            order = [forced] + [name for name in order if name != forced]

        backends: List[InputBackend] = []
        for name in order:
            factory = pools.get(name)
            if factory is None:
                continue
            try:
                backend = factory(self.cfg)
                if backend.available():
                    backends.append(backend)
            except Exception as exc:  # never break plugin load
                from .base import log
                log.debug("输入后端 %s 不可用: %s", name, exc)
        return backends

    def _build(self) -> None:
        candidates = self._candidates()
        self._pointer = [b for b in candidates if b.supports_pointer]
        self._keyboard = [b for b in candidates if b.supports_keyboard]

    # -- introspection ---------------------------------------------------- #
    def capabilities(self) -> Dict[str, bool]:
        return {"pointer": bool(self._pointer), "keyboard": bool(self._keyboard)}

    def describe(self) -> Dict[str, Any]:
        return {
            "pointer": self._pointer[0].name if self._pointer else None,
            "keyboard": self._keyboard[0].name if self._keyboard else None,
            "pointer_chain": [b.name for b in self._pointer],
            "keyboard_chain": [b.name for b in self._keyboard],
        }

    # -- dispatch --------------------------------------------------------- #
    def _dispatch(self, chain: List[InputBackend], method: str,
                  *args, **kwargs):
        if not chain:
            raise NotSupported(
                "当前系统没有可用的输入后端",
                hint=self._missing_hint(),
            )
        last: Optional[ControlError] = None
        for backend in chain:
            func = getattr(backend, method, None)
            if func is None:
                continue
            try:
                return func(*args, **kwargs)
            except NotSupported as exc:
                last = exc
                continue
        raise last or NotSupported("操作不被支持")

    def _missing_hint(self) -> str:
        env = detect_env()
        if env.platform == "windows":
            return "安装 pyautogui：uv pip install pyautogui"
        if env.platform == "macos":
            return "安装 pyautogui：uv pip install pyautogui（并授予辅助功能权限）"
        if env.session == "wayland":
            return ("安装 ydotool 并启动 ydotoold，或给 /dev/uinput 写权限"
                    "（usermod -aG uinput，或 udev 规则）")
        return "安装 pyautogui：uv pip install pyautogui；或安装 xdotool"

    # -- pointer ---------------------------------------------------------- #
    def move(self, x: int, y: int, duration: float = 0.2) -> None:
        self._dispatch(self._pointer, "move", x, y, duration)

    def click(self, x: Optional[int], y: Optional[int], button: str = "left",
              count: int = 1, interval: float = 0.08) -> None:
        self._dispatch(self._pointer, "click", x, y, button, count, interval)

    def wheel(self, dy: int, dx: int = 0) -> None:
        self._dispatch(self._pointer, "wheel", dy, dx)

    def drag(self, x1: int, y1: int, x2: int, y2: int,
             duration: float = 0.4, button: str = "left") -> None:
        self._dispatch(self._pointer, "drag", x1, y1, x2, y2, duration, button)

    def button_down(self, button: str = "left") -> None:
        self._dispatch(self._pointer, "button", button, True)

    def button_up(self, button: str = "left") -> None:
        self._dispatch(self._pointer, "button", button, False)

    # -- keyboard --------------------------------------------------------- #
    def type_text(self, text: str, interval: float = 0.01) -> None:
        self._dispatch(self._keyboard, "type_text", text, interval)

    def press(self, key: str, count: int = 1) -> None:
        self._dispatch(self._keyboard, "press", key, count)

    def key(self, keys: List[str]) -> None:
        self._dispatch(self._keyboard, "key", keys)

    def key_down(self, key: str) -> None:
        self._dispatch(self._keyboard, "key_down", key)

    def key_up(self, key: str) -> None:
        self._dispatch(self._keyboard, "key_up", key)

    def close(self) -> None:
        for backend in {id(b): b for b in self._pointer + self._keyboard}.values():
            try:
                backend.close()  # type: ignore[attr-defined]
            except Exception:
                pass
