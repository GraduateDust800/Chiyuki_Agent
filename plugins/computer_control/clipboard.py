"""Clipboard read/write using the platform's own tools (no extra packages).

``read``/``write`` raise :class:`ControlError` with an install hint when no
backend is present; ``available()`` reports the backend name for the
capability table.
"""
from __future__ import annotations

import subprocess
from typing import List, Optional, Tuple

from .base import ControlError, detect_env, has


def _run(cmd: List[str], stdin: Optional[bytes] = None,
         timeout: float = 5.0) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout,
                          input=stdin,
                          stdin=subprocess.DEVNULL if stdin is None else None)


def _candidates() -> List[Tuple[str, List[str], List[str]]]:
    """``[(name, read_cmd, write_cmd)]`` in priority order."""
    env = detect_env()
    if env.platform == "windows":
        return [("powershell",
                 ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                 ["powershell", "-NoProfile", "-Command", "$input | Set-Clipboard"])]
    if env.platform == "macos":
        return [("pbcopy", ["pbpaste"], ["pbcopy"])]

    out: List[Tuple[str, List[str], List[str]]] = []
    if env.session == "wayland":
        if has("wl-paste") and has("wl-copy"):
            out.append(("wl-clipboard", ["wl-paste", "--no-newline"],
                        ["wl-copy"]))
    if has("xclip"):
        out.append(("xclip", ["xclip", "-selection", "clipboard", "-o"],
                    ["xclip", "-selection", "clipboard"]))
    if has("xsel"):
        out.append(("xsel", ["xsel", "--clipboard", "--output"],
                    ["xsel", "--clipboard", "--input"]))
    if has("wl-paste") and has("wl-copy") and not out:
        out.append(("wl-clipboard", ["wl-paste", "--no-newline"], ["wl-copy"]))
    return out


def available() -> Tuple[bool, str]:
    candidates = _candidates()
    for name, read_cmd, _write in candidates:
        if has(read_cmd[0]):
            return True, name
    return False, "未安装（Linux: wl-clipboard / xclip / xsel）"


def _pick() -> Tuple[str, List[str], List[str]]:
    env = detect_env()
    for name, read_cmd, write_cmd in _candidates():
        if has(read_cmd[0]):
            return name, read_cmd, write_cmd
    hint = ("安装 wl-clipboard（pacman -S wl-clipboard）或 xclip"
            if env.is_linux else "系统缺少剪贴板工具")
    raise ControlError("没有可用的剪贴板工具", hint=hint)


def read() -> str:
    name, read_cmd, _write = _pick()
    try:
        proc = _run(read_cmd)
    except FileNotFoundError:
        raise ControlError(f"{name} 不可用")
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise ControlError(f"读取剪贴板失败: {err or proc.returncode}")
    return proc.stdout.decode("utf-8", "replace")


def write(text: str) -> None:
    name, _read, write_cmd = _pick()
    # Clipboard writers (wl-copy, xclip, xsel) fork a daemon that keeps serving
    # the selection and inherits our pipes. Capturing output would block until
    # that daemon exits, so redirect to /dev/null and detach the session.
    try:
        proc = subprocess.run(
            write_cmd, input=str(text).encode("utf-8"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=8, start_new_session=True,
        )
    except FileNotFoundError:
        raise ControlError(f"{name} 不可用")
    except subprocess.TimeoutExpired:
        raise ControlError(f"{name} 写入剪贴板超时")
    if proc.returncode != 0:
        raise ControlError(f"写入剪贴板失败（{name} 返回 {proc.returncode}）")
