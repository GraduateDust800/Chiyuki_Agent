"""Dependency-free Windows backend (``ctypes`` + user32/kernel32).

Importable on any platform: nothing is loaded until a function is actually
called, so the plugin can be inspected on Linux/macOS.
"""
from __future__ import annotations

import ctypes
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from .base import ControlError, NotSupported, Screen


def _is_windows() -> bool:
    return sys.platform.startswith("win")


def _user32():
    if not _is_windows():
        raise NotSupported("当前系统不是 Windows")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    from ctypes import wintypes
    user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
    user32.SetCursorPos.restype = ctypes.c_bool
    # Declare signatures so 64-bit handles are never truncated to 32 bits.
    user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
    user32.GetSystemMetrics.restype = ctypes.c_int
    for fn in ("IsWindowVisible", "IsIconic", "BringWindowToTop"):
        getattr(user32, fn).argtypes = (wintypes.HWND,)
        getattr(user32, fn).restype = ctypes.c_bool
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.GetWindowRect.restype = ctypes.c_bool
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND,
                                                ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user32.SetForegroundWindow.restype = ctypes.c_bool
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.AttachThreadInput.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
    user32.SendInput.argtypes = (wintypes.UINT, ctypes.c_void_p, ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT
    return user32


# --------------------------------------------------------------------------- #
# SendInput plumbing
# --------------------------------------------------------------------------- #

if _is_windows():  # pragma: no cover - only compiles on Windows
    from ctypes import wintypes

    # ULONG_PTR is pointer-sized: c_ulong would be 32 bits on Windows and
    # corrupt the INPUT layout, so use c_size_t.
    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                    ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT),
                    ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x01000
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

VK = {
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B,
    "super": 0x5B, "meta": 0x5B, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
    "esc": 0x1B, "escape": 0x1B, "space": 0x20, "backspace": 0x08,
    "delete": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28,
    "left": 0x25, "right": 0x27, "capslock": 0x14, "menu": 0x5D,
    "printscreen": 0x2C, "numlock": 0x90,
}
for _i in range(1, 13):
    VK[f"f{_i}"] = 0x6F + _i


def _send_inputs(inputs: List["INPUT"]) -> None:
    user32 = _user32()
    if not inputs:
        return
    array = (input_type * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), array, ctypes.sizeof(input_type))
    if sent != len(inputs):
        raise ControlError(f"SendInput 只发送了 {sent}/{len(inputs)} 个事件",
                           hint="某些以管理员权限运行的程序会拦截模拟输入")


input_type = INPUT if _is_windows() else None  # type: ignore[assignment]


def _key_event(vk: int = 0, scan: int = 0, flags: int = 0) -> "INPUT":
    item = INPUT()
    item.type = INPUT_KEYBOARD
    item.u.ki.wVk = vk
    item.u.ki.wScan = scan
    item.u.ki.dwFlags = flags
    return item


def _mouse_event(flags: int, data: int = 0) -> "INPUT":
    item = INPUT()
    item.type = INPUT_MOUSE
    item.u.mi.dwFlags = flags
    item.u.mi.mouseData = data & 0xFFFFFFFF
    return item


def _vk_for(key: str) -> Tuple[int, bool]:
    name = key.strip()
    lowered = name.lower()
    if lowered in VK:
        return VK[lowered], False
    if len(name) == 1:
        user32 = _user32()
        user32.VkKeyScanW.argtypes = (ctypes.c_wchar,)
        user32.VkKeyScanW.restype = ctypes.c_short
        scanned = user32.VkKeyScanW(name)
        if scanned == -1:
            raise ControlError(f"Windows 后端无法映射按键：{name}")
        vk = scanned & 0xFF
        shift = bool((scanned >> 8) & 0x01)
        return vk, shift
    raise ControlError(f"Windows 后端不认识按键：{name}")


def _send_unicode(text: str) -> None:
    events: List["INPUT"] = []
    data = text.encode("utf-16-le")
    units = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
    for unit in units:
        events.append(_key_event(scan=unit, flags=KEYEVENTF_UNICODE))
        events.append(_key_event(scan=unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
    _send_inputs(events)


# --------------------------------------------------------------------------- #
# geometry
# --------------------------------------------------------------------------- #

def screen_size() -> Screen:
    user32 = _user32()
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass
    width = user32.GetSystemMetrics(0)
    height = user32.GetSystemMetrics(1)
    return Screen(int(width), int(height), 0, 0, "GetSystemMetrics")


# --------------------------------------------------------------------------- #
# input backend
# --------------------------------------------------------------------------- #

from .drivers import InputBackend, _check_button  # noqa: E402  (cycle-safe)


class Win32Backend(InputBackend):
    name = "win32"
    supports_pointer = True
    supports_keyboard = True

    BUTTONS = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }

    def available(self) -> bool:
        return _is_windows()

    def move(self, x: int, y: int, duration: float = 0.2) -> None:
        if not _user32().SetCursorPos(int(x), int(y)):
            raise ControlError(f"无法移动鼠标到 ({x}, {y})")

    def click(self, x: Optional[int], y: Optional[int], button: str = "left",
              count: int = 1, interval: float = 0.08) -> None:
        button = _check_button(button)
        if x is not None and y is not None:
            self.move(x, y)
            time.sleep(0.02)
        down, up = self.BUTTONS[button]
        events: List["INPUT"] = []
        for i in range(max(1, int(count))):
            events.append(_mouse_event(down))
            events.append(_mouse_event(up))
            if i + 1 < count:
                _send_inputs(events)
                events = []
                time.sleep(max(0.01, interval))
        _send_inputs(events)

    def button(self, button: str, pressed: bool) -> None:
        down, up = self.BUTTONS[_check_button(button)]
        _send_inputs([_mouse_event(down if pressed else up)])

    def wheel(self, dy: int, dx: int = 0) -> None:
        events = []
        if dy:
            events.append(_mouse_event(MOUSEEVENTF_WHEEL, int(dy) * 120))
        if dx:
            events.append(_mouse_event(MOUSEEVENTF_HWHEEL, int(dx) * 120))
        _send_inputs(events)

    def type_text(self, text: str, interval: float = 0.01) -> None:
        for ch in text:
            _send_unicode(ch)
            if interval:
                time.sleep(interval)

    def press(self, key: str, count: int = 1) -> None:
        vk, shift = _vk_for(key)
        events: List["INPUT"] = []
        for _ in range(max(1, int(count))):
            if shift:
                events.append(_key_event(vk=VK["shift"]))
            events.append(_key_event(vk=vk))
            events.append(_key_event(vk=vk, flags=KEYEVENTF_KEYUP))
            if shift:
                events.append(_key_event(vk=VK["shift"], flags=KEYEVENTF_KEYUP))
        _send_inputs(events)

    def key(self, keys: List[str]) -> None:
        if not keys:
            raise ControlError("hotkey 需要至少一个键")
        events: List["INPUT"] = []
        for key in keys:
            vk, shift = _vk_for(key)
            if shift:
                events.append(_key_event(vk=VK["shift"]))
            events.append(_key_event(vk=vk))
        for key in reversed(keys):
            vk, shift = _vk_for(key)
            events.append(_key_event(vk=vk, flags=KEYEVENTF_KEYUP))
            if shift:
                events.append(_key_event(vk=VK["shift"], flags=KEYEVENTF_KEYUP))
        _send_inputs(events)

    def key_down(self, key: str) -> None:
        vk, shift = _vk_for(key)
        events = []
        if shift:
            events.append(_key_event(vk=VK["shift"]))
        events.append(_key_event(vk=vk))
        _send_inputs(events)

    def key_up(self, key: str) -> None:
        vk, shift = _vk_for(key)
        events = [_key_event(vk=vk, flags=KEYEVENTF_KEYUP)]
        if shift:
            events.append(_key_event(vk=VK["shift"], flags=KEYEVENTF_KEYUP))
        _send_inputs(events)


# --------------------------------------------------------------------------- #
# windows
# --------------------------------------------------------------------------- #

def list_windows() -> List[Dict[str, Any]]:
    user32 = _user32()
    if not _is_windows():  # pragma: no cover
        raise NotSupported("当前系统不是 Windows")

    fore = user32.GetForegroundWindow()
    results: List[Dict[str, Any]] = []

    from ctypes import wintypes
    WNDENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        results.append({
            "id": hex(int(hwnd)) if hwnd else None,
            "title": buf.value,
            "app": "",
            "pid": int(pid.value),
            "x": rect.left, "y": rect.top,
            "width": rect.right - rect.left, "height": rect.bottom - rect.top,
            "active": int(hwnd) == int(fore),
            "minimized": bool(user32.IsIconic(hwnd)),
        })
        return True

    user32.EnumWindows.argtypes = (WNDENUMPROC, wintypes.LPARAM)
    user32.EnumWindows.restype = ctypes.c_bool
    user32.EnumWindows(WNDENUMPROC(_callback), 0)
    return results


def activate_window(window: Dict[str, Any]) -> str:
    user32 = _user32()
    if not window.get("id"):
        raise ControlError("Windows 窗口缺少句柄，无法激活")
    hwnd = int(window["id"], 16)
    SW_RESTORE = 9
    if window.get("minimized"):
        user32.ShowWindow(hwnd, SW_RESTORE)
    if not user32.SetForegroundWindow(hwnd):
        # Foreground lock: attach to the foreground thread and retry once.
        try:
            fg = user32.GetForegroundWindow()
            fg_thread = user32.GetWindowThreadProcessId(fg, None)
            target_thread = user32.GetWindowThreadProcessId(hwnd, None)
            user32.AttachThreadInput(fg_thread, target_thread, True)
            user32.SetForegroundWindow(hwnd)
            user32.AttachThreadInput(fg_thread, target_thread, False)
        except Exception:
            pass
    user32.BringWindowToTop(hwnd)
    return window.get("title", "")
