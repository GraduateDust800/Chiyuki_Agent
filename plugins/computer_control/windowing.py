"""Window enumeration and activation across compositors and operating systems.

Wayland has no portable window API, so each compositor gets a small adapter.
Everything is best-effort: when a source is unavailable the next one is tried,
and the final failure explains what is missing.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .base import ControlError, NotSupported, detect_env, has


@dataclass
class WinInfo:
    id: Optional[str] = None
    title: str = ""
    app: str = ""
    pid: Optional[int] = None
    x: Optional[int] = None
    y: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    active: bool = False
    minimized: bool = False
    source: str = ""

    def has_rect(self) -> bool:
        return None not in (self.x, self.y, self.width, self.height)

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"id": self.id, "title": self.title}
        if self.app:
            out["app"] = self.app
        if self.pid:
            out["pid"] = self.pid
        if self.has_rect():
            out["rect"] = [self.x, self.y, self.width, self.height]
        elif self.width and self.height:
            # Size is known but the compositor does not expose screen position
            out["size"] = [self.width, self.height]
        if self.active:
            out["active"] = True
        if self.minimized:
            out["minimized"] = True
        return out


def _json_cmd(cmd: List[str], timeout: float = 5.0) -> Any:
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
        if proc.returncode != 0:
            return None
        return json.loads(proc.stdout.decode("utf-8", "replace"))
    except Exception:
        return None


def _text_cmd(cmd: List[str], timeout: float = 5.0) -> Optional[str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
        if proc.returncode != 0:
            return None
        return proc.stdout.decode("utf-8", "replace")
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# niri
# --------------------------------------------------------------------------- #

def _niri_list() -> Optional[List[WinInfo]]:
    if not has("niri"):
        return None
    data = _json_cmd(["niri", "msg", "--json", "windows"])
    if not isinstance(data, list):
        return None
    out: List[WinInfo] = []
    for item in data:
        layout = item.get("layout") or {}
        size = layout.get("window_size") or [None, None]
        # ``tile_pos_in_workspace_view`` is a workspace-view coordinate and does
        # not account for the current scroll offset, so it must NOT be used as a
        # screen position. Only the size is reliable here.
        out.append(WinInfo(
            id=str(item.get("id")),
            title=item.get("title") or "",
            app=item.get("app_id") or "",
            pid=item.get("pid"),
            x=None, y=None,
            width=int(size[0]) if size[0] is not None else None,
            height=int(size[1]) if size[1] is not None else None,
            active=bool(item.get("is_focused")),
            source="niri",
        ))
    return out


def _niri_activate(window: WinInfo) -> None:
    proc = subprocess.run(["niri", "msg", "action", "focus-window",
                           "--id", str(window.id)],
                          capture_output=True, stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        raise ControlError(
            f"niri 无法聚焦窗口 {window.id}: "
            f"{proc.stderr.decode('utf-8', 'replace').strip()}")


# --------------------------------------------------------------------------- #
# sway
# --------------------------------------------------------------------------- #

def _sway_walk(node: Dict[str, Any], acc: List[WinInfo]) -> None:
    if node.get("pid") and (node.get("app_id") or node.get("window")):
        rect = node.get("rect") or {}
        acc.append(WinInfo(
            id=str(node.get("id")),
            title=node.get("name") or "",
            app=node.get("app_id") or (node.get("window_properties") or {}).get("class", ""),
            pid=node.get("pid"),
            x=rect.get("x"), y=rect.get("y"),
            width=rect.get("width"), height=rect.get("height"),
            active=bool(node.get("focused")),
            source="sway",
        ))
    for child in node.get("nodes", []) + node.get("floating_nodes", []):
        _sway_walk(child, acc)


def _sway_list() -> Optional[List[WinInfo]]:
    if not has("swaymsg"):
        return None
    data = _json_cmd(["swaymsg", "-t", "get_tree"])
    if not isinstance(data, dict):
        return None
    acc: List[WinInfo] = []
    _sway_walk(data, acc)
    return acc


def _sway_activate(window: WinInfo) -> None:
    proc = subprocess.run(["swaymsg", f"[con_id={window.id}]", "focus"],
                          capture_output=True, stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        raise ControlError(f"swaymsg 无法聚焦窗口 {window.id}")


# --------------------------------------------------------------------------- #
# Hyprland
# --------------------------------------------------------------------------- #

def _hypr_list() -> Optional[List[WinInfo]]:
    if not has("hyprctl"):
        return None
    data = _json_cmd(["hyprctl", "-j", "clients"])
    if not isinstance(data, list):
        return None
    out: List[WinInfo] = []
    for item in data:
        at = item.get("at") or [None, None]
        size = item.get("size") or [None, None]
        out.append(WinInfo(
            id=item.get("address"),
            title=item.get("title") or "",
            app=item.get("class") or "",
            pid=item.get("pid"),
            x=at[0], y=at[1],
            width=size[0], height=size[1],
            active=item.get("focusHistoryID") == 0,
            source="hyprland",
        ))
    return out


def _hypr_activate(window: WinInfo) -> None:
    subprocess.run(["hyprctl", "dispatch", "focuswindow",
                    f"address:{window.id}"],
                   capture_output=True, stdin=subprocess.DEVNULL)


# --------------------------------------------------------------------------- #
# X11 (wmctrl / pywinctl)
# --------------------------------------------------------------------------- #

def _pywinctl_list() -> Optional[List[WinInfo]]:
    try:
        import pywinctl  # type: ignore
    except Exception:
        return None
    try:
        active = None
        try:
            active = pywinctl.getActiveWindow()
        except Exception:
            pass
        out: List[WinInfo] = []
        for win in pywinctl.getAllWindows():
            if not getattr(win, "title", ""):
                continue
            out.append(WinInfo(
                id=str(getattr(win, "id", "") or ""),
                title=win.title,
                app=getattr(win, "title", ""),
                x=getattr(win, "left", None),
                y=getattr(win, "top", None),
                width=getattr(win, "width", None),
                height=getattr(win, "height", None),
                active=bool(active is not None and win is active),
                minimized=bool(getattr(win, "isMinimized", False)),
                source="pywinctl",
            ))
        return out
    except Exception:
        return None


def _pywinctl_activate(window: WinInfo) -> None:
    import pywinctl  # type: ignore
    for win in pywinctl.getAllWindows():
        if str(getattr(win, "id", "")) == str(window.id):
            try:
                if getattr(win, "isMinimized", False):
                    win.restore()
            except Exception:
                pass
            win.activate()
            return
    raise ControlError("pywinctl 找不到该窗口")


def _wmctrl_list() -> Optional[List[WinInfo]]:
    if not has("wmctrl"):
        return None
    text = _text_cmd(["wmctrl", "-lGp"])
    if text is None:
        return None
    out: List[WinInfo] = []
    for line in text.splitlines():
        parts = line.split(None, 8)
        if len(parts) < 9:
            continue
        try:
            out.append(WinInfo(
                id=parts[0],
                pid=int(parts[2]) or None,
                x=int(parts[3]), y=int(parts[4]),
                width=int(parts[5]), height=int(parts[6]),
                app="", title=parts[8],
                source="wmctrl",
            ))
        except ValueError:
            continue
    return out


def _wmctrl_activate(window: WinInfo) -> None:
    proc = subprocess.run(["wmctrl", "-i", "-a", str(window.id)],
                          capture_output=True, stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        raise ControlError(f"wmctrl 无法激活窗口 {window.id}")


# --------------------------------------------------------------------------- #
# macOS (AppleScript fallback)
# --------------------------------------------------------------------------- #

def _osascript_list() -> Optional[List[WinInfo]]:
    script = ('tell application "System Events" to get name of every process '
              'whose background only is false')
    text = _text_cmd(["osascript", "-e", script], timeout=8)
    if not text:
        return None
    names = [name.strip() for name in text.split(",") if name.strip()]
    return [WinInfo(id=name, title=name, app=name, source="osascript")
            for name in names]


def _osascript_activate(window: WinInfo) -> None:
    name = window.app or window.title
    script = f'tell application "System Events" to set frontmost of process "{name}" to true'
    proc = subprocess.run(["osascript", "-e", script],
                          capture_output=True, stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        raise ControlError(f"无法前置应用 {name}")


# --------------------------------------------------------------------------- #
# dispatcher
# --------------------------------------------------------------------------- #

def _win32_list() -> Optional[List[WinInfo]]:
    from . import win32
    out: List[WinInfo] = []
    for item in win32.list_windows():
        out.append(WinInfo(
            id=item.get("id"),
            title=item.get("title") or "",
            app=item.get("app") or "",
            pid=item.get("pid"),
            x=item.get("x"), y=item.get("y"),
            width=item.get("width"), height=item.get("height"),
            active=bool(item.get("active")),
            minimized=bool(item.get("minimized")),
            source="win32",
        ))
    return out


def _sources() -> List[Tuple[str, Callable[[], Optional[List[WinInfo]]]]]:
    env = detect_env()
    if env.platform == "windows":
        return [("win32", _win32_list)]
    if env.platform == "macos":
        return [("pywinctl", _pywinctl_list), ("osascript", _osascript_list)]
    if env.compositor == "niri":
        order: List[Tuple[str, Callable[[], Optional[List[WinInfo]]]]] = [
            ("niri", _niri_list)]
    elif env.compositor == "sway":
        order = [("sway", _sway_list)]
    elif env.compositor == "hyprland":
        order = [("hyprland", _hypr_list)]
    else:
        order = []
    order += [("pywinctl", _pywinctl_list), ("wmctrl", _wmctrl_list)]
    if env.compositor not in ("niri", "sway", "hyprland"):
        order += [("niri", _niri_list), ("sway", _sway_list), ("hyprland", _hypr_list)]
    return order


#: Sources that report real screen geometry (as opposed to size only).
_RECT_SOURCES = {"pywinctl", "wmctrl", "win32", "sway", "hyprland"}


def geometry_available(source: str) -> bool:
    return source in _RECT_SOURCES


def list_windows() -> Tuple[List[WinInfo], str]:
    """Return ``(windows, source)``; empty list when nothing is available."""
    errors: List[str] = []
    for name, func in _sources():
        try:
            windows = func()
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            continue
        if windows:
            return windows, name
    hint = ("Wayland 下需要 niri / sway / Hyprland 的 IPC，"
            "或安装 pywinctl（uv pip install pywinctl）")
    if errors:
        hint += "；" + "；".join(errors[:2])
    raise NotSupported("无法枚举窗口", hint=hint)


def _match(windows: List[WinInfo], title: str, mode: str,
           threshold: int) -> Optional[WinInfo]:
    if mode == "regex":
        pattern = re.compile(title, re.IGNORECASE)
        for win in windows:
            if pattern.search(win.title):
                return win
        return None
    title_lower = title.lower()
    if mode == "exact":
        for win in windows:
            if (win.title or "").lower() == title_lower:
                return win
        return None
    # contains (default): prefer substring hits, then fuzzy scoring
    for win in windows:
        if title_lower in (win.title or "").lower():
            return win
    if mode == "fuzzy" or mode == "contains":
        best, score = None, 0
        for win in windows:
            ratio = difflib.SequenceMatcher(
                None, title_lower, (win.title or "").lower()).ratio() * 100
            if ratio > score:
                best, score = win, ratio
        if best is not None and score >= threshold:
            return best
    return None


def _activate(win: WinInfo) -> None:
    source = win.source
    if source == "niri":
        return _niri_activate(win)
    if source == "sway":
        return _sway_activate(win)
    if source == "hyprland":
        return _hypr_activate(win)
    if source == "pywinctl":
        return _pywinctl_activate(win)
    if source == "wmctrl":
        return _wmctrl_activate(win)
    if source == "osascript":
        return _osascript_activate(win)
    if source == "win32":
        from . import win32
        win32.activate_window({"id": win.id, "title": win.title,
                               "minimized": win.minimized})
        return
    raise ControlError(f"无法激活来源为 {source} 的窗口")


def find_window(window_id: Optional[str] = None, title: Optional[str] = None,
                match: str = "contains",
                threshold: int = 60) -> WinInfo:
    """Locate one window by id or title (no activation)."""
    windows, _source = list_windows()
    if not windows:
        raise ControlError("当前没有可操作的窗口")
    if window_id not in (None, ""):
        for win in windows:
            if str(win.id) == str(window_id):
                return win
        raise ControlError(
            f"没有 id 为 {window_id} 的窗口",
            hint="先用 list_windows 获取最新窗口列表",
        )
    if not title:
        raise ControlError("需要提供 window_id 或 title 之一")
    win = _match(windows, title, match, threshold)
    if win is None:
        sample = "、".join((w.title or "?")[:24] for w in windows[:6])
        raise ControlError(
            f"没有匹配 \"{title}\" 的窗口",
            hint=f"现有窗口：{sample}",
        )
    return win


def activate_window(window_id: Optional[str] = None, title: Optional[str] = None,
                    match: str = "contains", threshold: int = 60) -> WinInfo:
    target = find_window(window_id=window_id, title=title,
                         match=match, threshold=threshold)
    _activate(target)
    return target


def capability() -> Tuple[bool, str]:
    """Cheap probe (no subprocess) of whether windows can be enumerated."""
    env = detect_env()
    if env.platform in ("windows", "macos"):
        return True, ""
    if env.compositor == "niri" and has("niri"):
        return True, ""
    if env.compositor == "sway" and has("swaymsg"):
        return True, ""
    if env.compositor == "hyprland" and has("hyprctl"):
        return True, ""
    try:
        import pywinctl  # noqa: F401
        return True, ""
    except Exception:
        pass
    if env.session == "x11" and has("wmctrl"):
        return True, ""
    return False, ("Wayland 窗口枚举需要 niri / sway / Hyprland 的 IPC，"
                   "或安装 pywinctl（uv pip install pywinctl）")
