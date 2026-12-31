"""The declarative action table.

Why a table instead of one tool per operation
---------------------------------------------
Registering a dozen-plus tools would eat the model's context permanently. Here
every operation is described in one ``Action`` record that is only rendered
into the prompt when the model asks for it:

* ``list_actions``   → name + one-line summary per action (cheap)
* ``get_action_help``→ full description / params / examples (on demand)
* ``execute_action`` → validated dispatch

Adding a capability means appending one :class:`Action` — no new tool schema.
"""
from __future__ import annotations

import difflib
import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import clipboard, windowing
from .base import (ControlError, NotSupported, as_list, detect_env, has,
                   in_bounds, parse_region, screen_size)
from .capture import capture, ocr, ocr_available


# --------------------------------------------------------------------------- #
# declarative records
# --------------------------------------------------------------------------- #

_TYPE_LABELS = {
    "int": "整数",
    "float": "数字",
    "str": "字符串",
    "bool": "布尔",
    "keys": "按键",
    "region": "区域",
    "any": "任意",
}

@dataclass(frozen=True)
class Param:
    name: str
    # int / float / str / bool / enum / keys / region / any
    type: str
    desc: str
    required: bool = False
    default: Any = None
    choices: Tuple[str, ...] = ()
    example: Any = None

    def _default_text(self) -> str:
        if self.required:
            return "必填"
        if self.default is None:
            return "可选"
        if self.default == "":
            return '可选，默认 ""'
        if isinstance(self.default, bool):
            return f"可选，默认 {'true' if self.default else 'false'}"
        return f"可选，默认 {json.dumps(self.default, ensure_ascii=False)}"

    def render(self) -> str:
        type_text = _TYPE_LABELS.get(self.type, self.type)
        if self.type == "enum":
            type_text = "枚举：" + " / ".join(self.choices)
        example = ""
        if self.example is not None:
            example = f"，示例 {json.dumps(self.example, ensure_ascii=False)}"
        return (f"- `{self.name}`（{type_text}，{self._default_text()}{example}）"
                f"{self.desc}")


@dataclass(frozen=True)
class Action:
    name: str
    group: str
    summary: str
    description: str
    params: Tuple[Param, ...] = ()
    returns: str = ""
    notes: Tuple[str, ...] = ()
    examples: Tuple[Dict[str, Any], ...] = ()
    requires: Tuple[str, ...] = ()
    handler: Optional[Callable[["ActionContext", Dict[str, Any]], Any]] = None

    # -- rendering -------------------------------------------------------- #
    def render_help(self) -> str:
        lines: List[str] = []
        lines.append(f"### `{self.name}` — {self.summary}")
        meta = [f"分组 `{self.group}`"]
        if self.requires:
            meta.append("需要能力：" + ", ".join(self.requires))
        lines.append("（" + " ｜ ".join(meta) + "）")
        lines.append("")
        lines.append(self.description.strip())
        if self.params:
            lines.append("")
            lines.append("**参数**")
            lines.extend(p.render() for p in self.params)
        else:
            lines.append("")
            lines.append("**参数**：无")
        if self.returns:
            lines.append("")
            lines.append(f"**返回**：{self.returns.strip()}")
        if self.notes:
            lines.append("")
            lines.append("**注意**")
            lines.extend(f"- {note}" for note in self.notes)
        if self.examples:
            lines.append("")
            lines.append("**示例**")
            for item in self.examples:
                payload = json.dumps(item.get("params", {}), ensure_ascii=False)
                lines.append(f'- `execute_action(action="{self.name}", '
                             f'params={payload})`')
                if item.get("why"):
                    lines.append(f"  — {item['why']}")
        return "\n".join(lines)


GROUPS: Dict[str, str] = {
    "pointer": "鼠标：移动 / 点击 / 拖拽 / 滚轮",
    "keyboard": "键盘：输入文本 / 单键 / 组合键",
    "screen": "屏幕：截图 / 分辨率 / OCR",
    "window": "窗口：枚举 / 聚焦",
    "system": "系统：剪贴板 / 等待",
}


# --------------------------------------------------------------------------- #
# runtime context handed to every handler
# --------------------------------------------------------------------------- #

class ActionContext:
    """Lazily-built access to the machine, provided by the plugin."""

    def __init__(self, cfg: Dict[str, Any],
                 controller_factory: Callable[[], Any],
                 feed_image: Callable[[str], Tuple[bool, str]],
                 save_image: Callable[[bytes, str], str]):
        self.cfg = cfg or {}
        self._controller_factory = controller_factory
        self._controller_cache: Any = None
        self.feed_image = feed_image
        self.save_image = save_image

    def controller(self):
        if self._controller_cache is None:
            self._controller_cache = self._controller_factory()
        return self._controller_cache

    def close(self) -> None:
        if self._controller_cache is not None:
            try:
                self._controller_cache.close()
            except Exception:
                pass
            self._controller_cache = None


# --------------------------------------------------------------------------- #
# small helpers shared by handlers
# --------------------------------------------------------------------------- #

def _check_point(x: Any, y: Any, allow_outside: bool = False) -> Tuple[int, int]:
    try:
        px, py = int(round(float(x))), int(round(float(y)))
    except (TypeError, ValueError):
        raise ControlError(f"坐标必须是数字，收到 x={x!r} y={y!r}")
    if not allow_outside and not in_bounds(px, py):
        scr = screen_size()
        raise ControlError(
            f"坐标 ({px}, {py}) 超出屏幕范围 0..{scr.width - 1} / "
            f"0..{scr.height - 1}",
            hint="先用 screenshot 或 screen_info 确认坐标；窗口可能已移动",
        )
    return px, py


def _window_rect(title: str, match: str = "contains",
                 threshold: int = 60) -> Tuple[windowing.WinInfo, Tuple[int, int, int, int]]:
    win = windowing.find_window(title=title, match=match, threshold=threshold)
    if not win.has_rect():
        raise ControlError(
            f"窗口「{win.title}」没有可用的屏幕坐标"
            f"（{win.source} 只提供窗口尺寸，不提供屏幕位置）",
            hint="改为截取整屏（不传 region），再按画面判断位置",
        )
    width, height = int(win.width), int(win.height)
    if width <= 0 or height <= 0:
        raise ControlError(f"窗口「{win.title}」尺寸异常：{width}x{height}")
    return win, (int(win.x), int(win.y), width, height)


def _paste_via_clipboard(ctx: ActionContext, text: str) -> str:
    """Type text by putting it on the clipboard and pressing paste."""
    ok, backend = clipboard.available()
    if not ok:
        raise ControlError("无法输入该文本，且剪贴板不可用", hint=backend)
    previous: Optional[str] = None
    if ctx.cfg.get("restore_clipboard", True):
        try:
            previous = clipboard.read()
        except Exception:
            previous = None
    clipboard.write(text)
    time.sleep(0.05)
    paste_keys = ["cmd", "v"] if detect_env().platform == "macos" else ["ctrl", "v"]
    ctx.controller().key(paste_keys)
    time.sleep(0.25)
    if previous is not None:
        try:
            clipboard.write(previous)
        except Exception:
            pass
    return backend


def _screen_payload(capture_result, ctx: ActionContext, note: str = "",
                    save: Optional[bool] = None) -> Dict[str, Any]:
    """Attach a capture to the model and describe it in the tool result."""
    import base64

    if save is None:
        save = bool(ctx.cfg.get("save_screenshots", True))
    path = ""
    if save:
        try:
            path = ctx.save_image(capture_result.data, "shot")
        except Exception:
            path = ""

    data_uri = "data:image/png;base64," + base64.b64encode(
        capture_result.data).decode("ascii")
    model_visible = False
    description = ""
    if ctx.cfg.get("screen_feed", True):
        try:
            model_visible, description = ctx.feed_image(data_uri)
        except Exception:
            model_visible, description = False, ""

    payload: Dict[str, Any] = {
        "success": True,
        "width": capture_result.width,
        "height": capture_result.height,
        "method": capture_result.method,
        "capture_region": list(capture_result.region) if capture_result.region else None,
        "model_visible": model_visible,
    }
    if path:
        payload["path"] = path
    if note:
        payload["note"] = note
    if description:
        payload["description"] = description
        payload["assistant_instruction"] = (
            "主模型不支持视觉，上面的 description 是视觉模型对这张截图的转写，"
            "请据此判断界面，不要声称自己看到了图片。")
    elif model_visible:
        payload["assistant_instruction"] = (
            "截图已作为图片附件提供给你，请直接查看画面。"
            "坐标即屏幕绝对坐标（左上角为 0,0）。")
    else:
        payload["assistant_instruction"] = (
            "截图已保存，但当前无法把图片提供给你查看；"
            "可以改用 ocr 获取文字与坐标。")
    return payload


# --------------------------------------------------------------------------- #
# handlers: pointer
# --------------------------------------------------------------------------- #

def _h_mouse_move(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    x, y = _check_point(p["x"], p["y"])
    duration = float(p.get("duration", ctx.cfg.get("mouse_duration", 0.2)))
    ctx.controller().move(x, y, max(0.0, duration))
    return {"success": True, "x": x, "y": y,
            "message": f"鼠标已移动到 ({x}, {y})"}


def _h_mouse_click(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    count = max(1, int(p.get("count", 1)))
    button = p.get("button", "left")
    interval = float(p.get("interval", ctx.cfg.get("click_interval", 0.08)))
    point: Optional[Tuple[int, int]] = None
    if p.get("x") is not None and p.get("y") is not None:
        point = _check_point(p["x"], p["y"])
    elif p.get("x") is not None or p.get("y") is not None:
        raise ControlError(
            "x 和 y 需要同时提供；两个都不传表示在当前指针位置点击")
    modifiers = as_list(p.get("modifiers"))
    controller = ctx.controller()

    if modifiers:
        caps = controller.capabilities()
        if not caps.get("keyboard"):
            raise ControlError("当前环境无法按住修饰键，去掉 modifiers 再试")
        for mod in modifiers:
            controller.key_down(mod)
        time.sleep(0.03)
        try:
            controller.click(point[0] if point else None,
                             point[1] if point else None,
                             button, count, interval)
        finally:
            for mod in reversed(modifiers):
                try:
                    controller.key_up(mod)
                except Exception:
                    pass
    else:
        controller.click(point[0] if point else None,
                         point[1] if point else None, button, count, interval)

    where = f"({point[0]}, {point[1]})" if point else "当前指针位置"
    extra = f"，按住 {'+'.join(modifiers)}" if modifiers else ""
    return {"success": True, "button": button, "count": count,
            "position": list(point) if point else None,
            "message": f"已在{where}用 {button} 键点击 {count} 次{extra}"}


def _h_mouse_drag(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    x1, y1 = _check_point(p["from_x"], p["from_y"])
    x2, y2 = _check_point(p["to_x"], p["to_y"])
    duration = float(p.get("duration", ctx.cfg.get("mouse_duration", 0.4)))
    button = p.get("button", "left")
    ctx.controller().drag(x1, y1, x2, y2, max(0.05, duration), button)
    return {"success": True, "from": [x1, y1], "to": [x2, y2],
            "message": f"已从 ({x1}, {y1}) 拖拽到 ({x2}, {y2})"}


def _h_mouse_scroll(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    direction = str(p.get("direction", "down")).lower()
    amount = max(1, int(p.get("amount", 3)))
    mapping = {"up": (amount, 0), "down": (-amount, 0),
               "right": (0, amount), "left": (0, -amount)}
    if direction not in mapping:
        raise ControlError(f"未知方向：{direction}（可选 up/down/left/right）")
    dy, dx = mapping[direction]
    ctx.controller().wheel(dy, dx)
    return {"success": True, "direction": direction, "amount": amount,
            "message": f"已向 {direction} 滚动 {amount} 格"}


# --------------------------------------------------------------------------- #
# handlers: keyboard
# --------------------------------------------------------------------------- #

def _h_type_text(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    text = str(p.get("text", ""))
    if not text:
        raise ControlError("text 不能为空")
    limit = int(ctx.cfg.get("max_text_length", 20000))
    if len(text) > limit:
        raise ControlError(
            f"文本过长（{len(text)} 字符，上限 {limit}）",
            hint="可以改用 clipboard(mode=write) + hotkey ctrl+v",
        )
    method = str(p.get("method", "auto")).lower()
    interval = float(p.get("interval", 0.01))
    controller = ctx.controller()

    if method == "clipboard":
        backend = _paste_via_clipboard(ctx, text)
        return {"success": True, "method": "clipboard", "clipboard_backend": backend,
                "message": f"已通过剪贴板粘贴 {len(text)} 个字符"}

    try:
        controller.type_text(text, max(0.0, interval))
        return {"success": True, "method": "native", "chars": len(text),
                "message": f"已输入 {len(text)} 个字符"}
    except (NotSupported, ControlError) as exc:
        if method == "native":
            raise
        try:
            backend = _paste_via_clipboard(ctx, text)
        except ControlError as clip_exc:
            raise ControlError(
                f"无法输入该文本：原生输入失败（{exc.message}）；"
                f"剪贴板粘贴也失败（{clip_exc.message}）",
                hint="可先 clipboard(mode=write) 再 hotkey([\"ctrl\",\"v\"])，"
                     "或在配置里更换 input_backend",
            )
        return {"success": True, "method": "clipboard",
                "clipboard_backend": backend,
                "note": f"原生输入失败（{exc.message}），已改用剪贴板粘贴",
                "message": f"已通过剪贴板粘贴 {len(text)} 个字符"}


def _h_press_key(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    key = str(p.get("key", "")).strip()
    if not key:
        raise ControlError("key 不能为空")
    count = max(1, int(p.get("count", 1)))
    ctx.controller().press(key, count)
    return {"success": True, "key": key, "count": count,
            "message": f"已按下 {key}" + (f" {count} 次" if count > 1 else "")}


def _h_hotkey(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    keys = as_list(p.get("keys"))
    if not keys:
        raise ControlError('keys 不能为空，例如 "ctrl+shift+t" 或 ["ctrl","shift","t"]')
    ctx.controller().key(keys)
    return {"success": True, "keys": keys,
            "message": "已按下组合键 " + "+".join(keys)}


# --------------------------------------------------------------------------- #
# handlers: screen
# --------------------------------------------------------------------------- #

def _h_screenshot(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    region = parse_region(p.get("region"))
    title = p.get("window")
    note = ""
    if title:
        window, region = _window_rect(str(title), str(p.get("match", "contains")),
                                      int(p.get("threshold", 60)))
        note = f"截取了窗口「{window.title}」所在区域"
    cursor = bool(p.get("cursor", True))
    shot = capture(region=region, cursor=cursor,
                   backend=str(ctx.cfg.get("screenshot_backend", "auto")))
    return _screen_payload(shot, ctx, note=note,
                           save=p.get("save"))


def _h_screen_info(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    scr = screen_size()
    env = detect_env()
    caps = capabilities(ctx)
    return {
        "success": True,
        "screen": scr.as_dict(),
        "environment": env.as_dict(),
        "capabilities": {name: info["ok"] for name, info in caps.items()},
        "unavailable": {name: info["reason"] for name, info in caps.items()
                        if not info["ok"] and info.get("reason")},
    }


def _h_ocr(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    region = parse_region(p.get("region"))
    title = p.get("window")
    note = ""
    if title:
        window, region = _window_rect(str(title), str(p.get("match", "contains")),
                                      int(p.get("threshold", 60)))
        note = f"识别窗口「{window.title}」"
    shot = capture(region=region, cursor=False,
                   backend=str(ctx.cfg.get("screenshot_backend", "auto")))
    blocks = ocr(shot.data, origin=shot.origin,
                 lang=str(p.get("lang", ctx.cfg.get("ocr_lang", "chi_sim+eng"))))
    limit = max(1, int(ctx.cfg.get("max_ocr_blocks", 80)))
    trimmed = blocks[:limit]

    path = ""
    if ctx.cfg.get("save_screenshots", True):
        try:
            path = ctx.save_image(shot.data, "ocr")
        except Exception:
            path = ""

    texts = "\n".join(f"[{b['center'][0]},{b['center'][1]}] {b['text']}"
                      for b in trimmed)
    payload: Dict[str, Any] = {
        "success": True,
        "count": len(blocks),
        "returned": len(trimmed),
        "texts": trimmed,
    }
    if note:
        payload["note"] = note
    if path:
        payload["path"] = path
    if len(blocks) > limit:
        payload["truncated"] = f"共识别到 {len(blocks)} 块，只返回前 {limit} 块"
    if trimmed:
        payload["assistant_instruction"] = (
            "texts 里每块的 center 就是屏幕坐标，可直接用于 mouse_click。\n"
            + texts)
    else:
        payload["assistant_instruction"] = (
            "没有识别到文字。可以改用 screenshot 直接查看画面，"
            "或缩小 region 范围后重试。")
    return payload


# --------------------------------------------------------------------------- #
# handlers: window
# --------------------------------------------------------------------------- #

def _h_list_windows(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    windows, source = windowing.list_windows()
    keyword = str(p.get("keyword") or "").lower()
    limit = max(1, int(p.get("limit", ctx.cfg.get("max_windows", 30))))
    if keyword:
        windows = [w for w in windows
                   if keyword in (w.title or "").lower()
                   or keyword in (w.app or "").lower()]
    active = [w for w in windows if w.active]
    ordered = active + [w for w in windows if not w.active]
    items = [w.as_dict() for w in ordered[:limit]]
    rects = windowing.geometry_available(source)
    payload: Dict[str, Any] = {
        "success": True,
        "source": source,
        "window_geometry": "rect" if rects else "size-only",
        "count": len(windows),
        "returned": len(items),
        "windows": items,
    }
    if not items:
        payload["note"] = ("没有匹配的窗口；去掉 keyword 再试"
                           if keyword else "没有可枚举的窗口")
    else:
        hint = "用 activate_window(window_id=...) 聚焦窗口。"
        if rects:
            hint += " rect 为 [x, y, width, height]，可直接传给 screenshot 的 region。"
        else:
            hint += (" 当前合成器只提供窗口尺寸（size），没有屏幕坐标，"
                     "需要画面请截取整屏。")
        payload["assistant_instruction"] = hint
    return payload


def _h_activate_window(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    window = windowing.activate_window(
        window_id=p.get("window_id"),
        title=p.get("title"),
        match=str(p.get("match", "contains")),
        threshold=int(p.get("threshold", 60)),
    )
    return {"success": True, "window": window.as_dict(),
            "message": f"已聚焦窗口「{window.title}」"}


# --------------------------------------------------------------------------- #
# handlers: system
# --------------------------------------------------------------------------- #

def _h_clipboard(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    mode = str(p.get("mode", "read")).lower()
    if mode == "read":
        text = clipboard.read()
        limit = max(1, int(ctx.cfg.get("max_clipboard_chars", 4000)))
        payload: Dict[str, Any] = {"success": True, "mode": "read",
                                   "length": len(text)}
        if len(text) > limit:
            payload["text"] = text[:limit]
            payload["truncated"] = f"共 {len(text)} 字符，只返回前 {limit}"
        else:
            payload["text"] = text
        return payload
    if mode == "write":
        text = p.get("text")
        if text is None:
            raise ControlError("mode=write 时需要 text")
        clipboard.write(str(text))
        return {"success": True, "mode": "write",
                "length": len(str(text)), "message": "已写入剪贴板"}
    raise ControlError(f"未知 mode：{mode}（可选 read / write）")


def _h_wait(ctx: ActionContext, p: Dict[str, Any]) -> Dict[str, Any]:
    seconds = float(p.get("seconds", 0.5))
    cap = float(ctx.cfg.get("max_wait_seconds", 30))
    if seconds < 0:
        raise ControlError("seconds 不能为负数")
    if seconds > cap:
        raise ControlError(f"等待时间过长（上限 {cap} 秒）")
    time.sleep(seconds)
    return {"success": True, "seconds": seconds, "message": f"已等待 {seconds} 秒"}


# --------------------------------------------------------------------------- #
# the table
# --------------------------------------------------------------------------- #

ACTIONS: Tuple[Action, ...] = (
    Action(
        name="mouse_move",
        group="pointer",
        summary="把鼠标移动到指定屏幕坐标",
        description=(
            "移动指针但**不**点击。常用于移动后截图确认位置，"
            "或配合 mouse_drag / 悬停菜单使用。"
        ),
        params=(
            Param("x", "int", "目标 X 坐标（屏幕像素，左上角为 0）",
                  required=True, example=800),
            Param("y", "int", "目标 Y 坐标", required=True, example=450),
            Param("duration", "float", "移动耗时（秒），0 表示瞬移", default=0.2),
        ),
        returns="实际坐标。",
        notes=(
            "坐标是**屏幕绝对坐标**，不是窗口内相对坐标。",
            "多显示器时坐标可能超出单屏尺寸，screen_info 给出的是桌面总尺寸。",
        ),
        examples=({"params": {"x": 800, "y": 450},
                   "why": "把指针移到屏幕中部"},),
        requires=("pointer",),
        handler=_h_mouse_move,
    ),
    Action(
        name="mouse_click",
        group="pointer",
        summary="点击鼠标（可指定坐标、按键、次数、修饰键）",
        description=(
            "单击 / 双击 / 右键 / 中键点击。省略 x,y 时在指针当前位置点击；"
            "modifiers 可以在点击期间按住 ctrl / shift / alt。"
        ),
        params=(
            Param("x", "int", "点击的 X 坐标，省略则在当前位置点击", example=800),
            Param("y", "int", "点击的 Y 坐标", example=450),
            Param("button", "enum", "鼠标键", default="left",
                  choices=("left", "right", "middle")),
            Param("count", "int", "点击次数，2 表示双击", default=1),
            Param("interval", "float", "多次点击之间的间隔（秒）", default=0.08),
            Param("modifiers", "keys",
                  '点击期间按住的修饰键，如 "ctrl" 或 ["ctrl","shift"]'),
        ),
        returns="点击位置与参数回显。",
        notes=(
            "不确定坐标时：先 screenshot 看图，或 ocr 拿到文字的 center 坐标。",
            "右键菜单打开后记得再截图确认。",
        ),
        examples=(
            {"params": {"x": 640, "y": 360},
             "why": "在窗口中央单击"},
            {"params": {"x": 300, "y": 200, "count": 2},
             "why": "双击某个图标"},
            {"params": {"x": 900, "y": 120, "modifiers": "ctrl"},
             "why": "Ctrl+点击多选"},
        ),
        requires=("pointer",),
        handler=_h_mouse_click,
    ),
    Action(
        name="mouse_drag",
        group="pointer",
        summary="按住鼠标从一点拖到另一点",
        description="用于拖拽窗口、滑块、选择文本或框选区域。",
        params=(
            Param("from_x", "int", "起点 X", required=True, example=100),
            Param("from_y", "int", "起点 Y", required=True, example=100),
            Param("to_x", "int", "终点 X", required=True, example=600),
            Param("to_y", "int", "终点 Y", required=True, example=400),
            Param("duration", "float", "整个拖拽耗时（秒），太短可能被忽略", default=0.4),
            Param("button", "enum", "按住哪个键", default="left",
                  choices=("left", "right", "middle")),
        ),
        returns="起止坐标。",
        notes=("拖拽途中会分多步移动；某些应用需要更慢的速度，可加大 duration。",),
        examples=({"params": {"from_x": 200, "from_y": 200,
                              "to_x": 700, "to_y": 500},
                   "why": "拖动一个窗口或图标"},),
        requires=("pointer",),
        handler=_h_mouse_drag,
    ),
    Action(
        name="mouse_scroll",
        group="pointer",
        summary="滚动鼠标滚轮",
        description="在指针当前位置滚动视图（网页、列表、缩放等）。",
        params=(
            Param("direction", "enum", "滚动方向", default="down",
                  choices=("up", "down", "left", "right")),
            Param("amount", "int", "滚动格数", default=3, example=5),
        ),
        returns="滚动参数回显。",
        notes=("滚动发生在指针所在位置，先 mouse_move 到目标区域再滚动更可靠。",),
        examples=({"params": {"direction": "down", "amount": 5},
                   "why": "向下滚动 5 格"},),
        requires=("pointer",),
        handler=_h_mouse_scroll,
    ),
    Action(
        name="type_text",
        group="keyboard",
        summary="向当前焦点输入文本",
        description=(
            "把文本输入到当前获得焦点的输入框。默认自动选择方式："
            "原生输入失败（如中文/emoji）会自动改用剪贴板粘贴。"
        ),
        params=(
            Param("text", "str", "要输入的文本（支持多行，\\n 会回车）",
                  required=True, example="你好，世界"),
            Param("method", "enum",
                  "auto=失败自动回退；native=只用原生输入；clipboard=只走剪贴板粘贴",
                  default="auto", choices=("auto", "native", "clipboard")),
            Param("interval", "float", "每个字符之间的间隔（秒）", default=0.01),
        ),
        returns="实际使用的方式（native / clipboard）与字符数。",
        notes=(
            "输入前先确认目标输入框已聚焦（必要时 mouse_click 一下）。",
            "Wayland 下 CJK 文本通常只能靠剪贴板粘贴，method=clipboard 最稳。",
        ),
        examples=(
            {"params": {"text": "hello world"},
             "why": "往搜索框输入英文"},
            {"params": {"text": "你好", "method": "clipboard"},
             "why": "输入中文"},
        ),
        requires=("keyboard",),
        handler=_h_type_text,
    ),
    Action(
        name="press_key",
        group="keyboard",
        summary="按下一个按键",
        description="按下单个键，可重复多次。键名如 enter / tab / esc / backspace / up / f5 / a。",
        params=(
            Param("key", "str", "键名", required=True, example="enter"),
            Param("count", "int", "重复次数", default=1),
        ),
        returns="按键回显。",
        notes=("组合键请用 hotkey，不要写成 press_key(\"ctrl+c\")。",),
        examples=({"params": {"key": "enter"}, "why": "确认 / 提交"},),
        requires=("keyboard",),
        handler=_h_press_key,
    ),
    Action(
        name="hotkey",
        group="keyboard",
        summary="按下组合键",
        description='同时按住多个键，如 "ctrl+c"、"ctrl+shift+t"、"alt+tab"、"super+d"。',
        params=(
            Param("keys", "keys",
                  '组合键，可写 "ctrl+c" 或 ["ctrl","c"]',
                  required=True, example="ctrl+c"),
        ),
        returns="组合键回显。",
        notes=(
            "修饰键名：ctrl / alt / shift / super（macOS 用 cmd）。",
            "部分系统级快捷键会被合成器拦截，属于预期行为。",
        ),
        examples=(
            {"params": {"keys": "ctrl+c"}, "why": "复制"},
            {"params": {"keys": ["alt", "tab"]}, "why": "切换窗口"},
        ),
        requires=("keyboard",),
        handler=_h_hotkey,
    ),
    Action(
        name="screenshot",
        group="screen",
        summary="截屏并把画面交给模型查看",
        description=(
            "截取整个屏幕、指定区域或某个窗口，图片会作为附件直接给你看"
            "（主模型不支持视觉时会先由视觉模型转写成文字）。"
        ),
        params=(
            Param("region", "region",
                  '截取区域 "x,y,width,height"，省略则整屏', example="0,0,800,600"),
            Param("window", "str",
                  "按标题截取某个窗口（忽略 region；需要合成器提供窗口坐标）",
                  example="Firefox"),
            Param("match", "enum", "窗口标题匹配方式", default="contains",
                  choices=("contains", "exact", "regex", "fuzzy")),
            Param("cursor", "bool", "是否包含鼠标指针", default=True),
            Param("save", "bool",
                  "是否另存一份到 data/plugin_data/computer_control/screens/"),
        ),
        returns="尺寸、截图方式、本地路径（若保存）、model_visible。",
        notes=(
            "这是最重要的观测手段：每次点击/输入后建议重新截图确认结果。",
            "会包含鼠标指针，便于核对 mouse_move 是否到位。",
            "window 参数在 niri 上不可用（合成器不提供窗口屏幕坐标），请直接整屏截图。",
        ),
        examples=(
            {"params": {}, "why": "看一眼当前屏幕"},
            {"params": {"region": "0,0,600,400"}, "why": "只看左上角一块"},
        ),
        requires=("screenshot",),
        handler=_h_screenshot,
    ),
    Action(
        name="screen_info",
        group="screen",
        summary="查看屏幕尺寸、系统环境与各能力可用性",
        description=(
            "返回桌面逻辑分辨率（多屏为总尺寸）、OS / 会话 / 合成器，"
            "以及 pointer / keyboard / screenshot / ocr / window / clipboard "
            "各自是否可用。"
        ),
        returns="screen / environment / capabilities / unavailable。",
        notes=("坐标超出范围或某个动作报「不支持」时，先调用它排查。",),
        examples=({"params": {}, "why": "确认坐标范围与可用能力"},),
        handler=_h_screen_info,
    ),
    Action(
        name="ocr",
        group="screen",
        summary="识别屏幕上的文字并给出坐标",
        description=(
            "对整屏 / 区域 / 窗口做 OCR，返回每块文字及其屏幕坐标（center），"
            "可以直接拿去 mouse_click。"
        ),
        params=(
            Param("region", "region", '识别区域 "x,y,width,height"', example="0,0,1000,800"),
            Param("window", "str",
                  "按标题识别某个窗口（需要合成器提供窗口坐标）"),
            Param("lang", "str", "tesseract 语言包（rapidocr 忽略）",
                  default="chi_sim+eng"),
        ),
        returns="count / texts（text、center、score）/ path。",
        notes=(
            "比截图省 token，但拿不到图标、按钮形状等信息。",
            "没识别到文字时改用 screenshot。",
        ),
        examples=(
            {"params": {}, "why": "拿到屏幕上所有文字及坐标"},
            {"params": {"region": "0,0,1200,900"}, "why": "只识别主窗口"},
        ),
        requires=("ocr",),
        handler=_h_ocr,
    ),
    Action(
        name="list_windows",
        group="window",
        summary="列出当前打开的窗口",
        description=(
            "返回窗口标题、应用、坐标尺寸与是否为当前焦点。"
            "Wayland 下通过 niri / sway / Hyprland 的 IPC 获取。"
        ),
        params=(
            Param("keyword", "str", "按标题或应用名过滤（不区分大小写）"),
            Param("limit", "int", "最多返回多少个", default=30),
        ),
        returns="source / count / windows[]（id、title、app、rect 或 size、active）。",
        notes=(
            "有 rect 时可作为 screenshot 的 region；只有 size 说明该合成器"
            "（例如 niri）不暴露窗口的屏幕坐标。",
            "不在当前可见区域的窗口（其他工作区 / 滚动视图外）可能缺少位置信息。",
        ),
        examples=(
            {"params": {}, "why": "看看有哪些窗口"},
            {"params": {"keyword": "firefox"}, "why": "找浏览器窗口"},
        ),
        requires=("window",),
        handler=_h_list_windows,
    ),
    Action(
        name="activate_window",
        group="window",
        summary="把某个窗口切到前台",
        description="按窗口 id 或标题激活窗口（会一并切换工作区/桌面）。",
        params=(
            Param("window_id", "str", "list_windows 返回的 id（最精确）"),
            Param("title", "str", "窗口标题，按 match 方式匹配", example="Firefox"),
            Param("match", "enum", "标题匹配方式", default="contains",
                  choices=("contains", "exact", "regex", "fuzzy")),
            Param("threshold", "int", "fuzzy 模式的最低相似度（0-100）", default=60),
        ),
        returns="被激活窗口的信息。",
        notes=("window_id 与 title 至少给一个；优先用 window_id。",),
        examples=(
            {"params": {"window_id": "6"}, "why": "精确激活"},
            {"params": {"title": "Firefox"}, "why": "按标题模糊激活"},
        ),
        requires=("window",),
        handler=_h_activate_window,
    ),
    Action(
        name="clipboard",
        group="system",
        summary="读取或写入剪贴板",
        description="mode=read 取回文本，mode=write 把文本放进剪贴板。",
        params=(
            Param("mode", "enum", "read 或 write", default="read",
                  choices=("read", "write")),
            Param("text", "str", "mode=write 时要写入的文本"),
        ),
        returns="读取时返回 text 与长度；写入时返回长度。",
        notes=("长文本用剪贴板传递比 type_text 更快更稳。",),
        examples=(
            {"params": {"mode": "read"}, "why": "看看剪贴板里有什么"},
            {"params": {"mode": "write", "text": "你好"}, "why": "准备粘贴"},
        ),
        requires=("clipboard",),
        handler=_h_clipboard,
    ),
    Action(
        name="wait",
        group="system",
        summary="等待一段时间（界面加载 / 动画）",
        description="阻塞等待，用于等弹窗出现、页面加载完成。",
        params=(
            Param("seconds", "float", "等待秒数", default=0.5, example=1.5),
        ),
        returns="实际等待时间。",
        notes=("不要用它做长时间休眠；上限由配置 max_wait_seconds 控制。",),
        examples=({"params": {"seconds": 1}, "why": "等界面刷新"},),
        handler=_h_wait,
    ),
)

ACTION_MAP: Dict[str, Action] = {action.name: action for action in ACTIONS}


# --------------------------------------------------------------------------- #
# capabilities
# --------------------------------------------------------------------------- #

def capabilities(ctx: ActionContext) -> Dict[str, Dict[str, Any]]:
    """``{name: {"ok": bool, "reason": str}}`` for the capability table."""
    env = detect_env()
    caps: Dict[str, Dict[str, Any]] = {}

    try:
        controller_caps = ctx.controller().capabilities()
        chain = ctx.controller().describe()
    except Exception as exc:
        controller_caps = {"pointer": False, "keyboard": False}
        chain = {"error": str(exc)}

    caps["pointer"] = {
        "ok": bool(controller_caps.get("pointer")),
        "reason": "" if controller_caps.get("pointer") else
                  "没有可用的指针后端（Wayland 可安装 ydotool，或开放 /dev/uinput 写权限）",
        "backend": chain.get("pointer"),
    }
    caps["keyboard"] = {
        "ok": bool(controller_caps.get("keyboard")),
        "reason": "" if controller_caps.get("keyboard") else
                  "没有可用的键盘后端（Wayland 可安装 wtype / ydotool）",
        "backend": chain.get("keyboard"),
    }
    caps["screenshot"] = {
        "ok": env.session != "headless" or bool(has("grim")),
        "reason": "" if env.session != "headless" else "没有图形会话",
    }
    ok, detail = ocr_available()
    caps["ocr"] = {"ok": ok, "reason": "" if ok else detail}
    win_ok, win_reason = windowing.capability()
    caps["window"] = {"ok": win_ok, "reason": "" if win_ok else win_reason}
    clip_ok, clip_detail = clipboard.available()
    caps["clipboard"] = {"ok": clip_ok, "reason": "" if clip_ok else clip_detail}
    return caps


# --------------------------------------------------------------------------- #
# tools behind the three registrations
# --------------------------------------------------------------------------- #

def list_actions(ctx: ActionContext, group: Optional[str] = None,
                 keyword: Optional[str] = None) -> Dict[str, Any]:
    group = (group or "").strip().lower() or None
    keyword = (keyword or "").strip().lower() or None

    items = list(ACTIONS)
    if group and group not in GROUPS:
        raise ControlError(
            f"未知分组：{group}",
            hint="可用分组：" + " / ".join(GROUPS),
        )
    if group:
        items = [a for a in items if a.group == group]
    if keyword:
        items = [a for a in items
                 if keyword in a.name.lower() or keyword in a.summary.lower()]

    caps = capabilities(ctx)
    rows: List[Dict[str, Any]] = []
    for action in items:
        row: Dict[str, Any] = {
            "name": action.name,
            "group": action.group,
            "summary": action.summary,
        }
        for requirement in action.requires:
            info = caps.get(requirement)
            if info and not info.get("ok"):
                row["unavailable"] = info.get("reason") or "不可用"
                break
        rows.append(row)

    payload: Dict[str, Any] = {
        "environment": detect_env().as_dict(),
        "capabilities": {name: info["ok"] for name, info in caps.items()},
        "groups": GROUPS,
        "count": len(items),
        "actions": rows,
        "next": ('用 get_action_help(actions=["<name>", ...]) 查看参数与示例，'
                 '再用 execute_action 执行'),
    }
    broken = {name: info["reason"] for name, info in caps.items()
              if not info["ok"] and info.get("reason")}
    if broken:
        payload["unavailable_capabilities"] = broken
    return payload


def get_action_help(ctx: ActionContext, actions: Any) -> str:
    names = as_list(actions)
    if not names:
        raise ControlError(
            "actions 不能为空，可传动作名、分组名或 \"*\"",
            hint="例如 actions=[\"mouse_click\",\"type_text\"]",
        )

    texts: List[str] = []
    unknown: List[str] = []
    for name in names:
        key = name.strip()
        lowered = key.lower()
        if lowered in ("*", "all"):
            texts.extend(a.render_help() for a in ACTIONS)
            continue
        if lowered in GROUPS:
            texts.extend(a.render_help() for a in ACTIONS if a.group == lowered)
            continue
        action = ACTION_MAP.get(lowered)
        if action is None:
            unknown.append(key)
            continue
        texts.append(action.render_help())

    if unknown:
        suggestions = []
        for name in unknown:
            close = difflib.get_close_matches(
                name.lower(), list(ACTION_MAP), n=3, cutoff=0.5)
            suggestions.append(f"{name}（相近：{', '.join(close) or '无'}）")
        raise ControlError(
            "未知动作：" + "；".join(suggestions),
            hint="可用动作：" + ", ".join(ACTION_MAP),
        )

    caps = capabilities(ctx)
    missing = [name for name in names
               if name.lower() in ACTION_MAP
               and any(not caps.get(req, {}).get("ok", True)
                       for req in ACTION_MAP[name.lower()].requires)]
    footer = ""
    if missing:
        footer = ("\n\n> ⚠️ 注意：以上动作中有当前环境不可用的："
                  + "、".join(missing)
                  + "。原因见 list_actions 的 unavailable_capabilities。")
    return "\n\n---\n\n".join(texts) + footer


def _coerce(param: Param, value: Any) -> Any:
    if param.type in ("int",):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            raise ControlError(f"参数 {param.name} 需要整数，收到 {value!r}")
    if param.type == "float":
        try:
            return float(value)
        except (TypeError, ValueError):
            raise ControlError(f"参数 {param.name} 需要数字，收到 {value!r}")
    if param.type == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "y", "on"):
            return True
        if text in ("0", "false", "no", "n", "off", ""):
            return False
        raise ControlError(f"参数 {param.name} 需要布尔值，收到 {value!r}")
    if param.type == "enum":
        text = str(value).strip().lower()
        if text not in param.choices:
            raise ControlError(
                f"参数 {param.name} 只能是 " + " / ".join(param.choices)
                + f"，收到 {value!r}")
        return text
    if param.type == "keys":
        keys = as_list(value)
        if not keys:
            raise ControlError(f"参数 {param.name} 需要按键名或按键列表")
        return keys if isinstance(value, (list, tuple)) else value
    return value


def validate(action: Action, params: Any) -> Tuple[Dict[str, Any], List[str]]:
    if params is None:
        params = {}
    if isinstance(params, str):
        text = params.strip()
        if not text:
            params = {}
        else:
            try:
                params = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ControlError(
                    f"params 不是合法的 JSON：{exc}",
                    hint='请传对象，例如 {"x": 100, "y": 200}',
                )
    if not isinstance(params, dict):
        raise ControlError("params 必须是对象（键值对）")

    declared = {p.name: p for p in action.params}
    clean: Dict[str, Any] = {}
    ignored: List[str] = []
    for name, value in params.items():
        param = declared.get(name)
        if param is None:
            ignored.append(name)
            continue
        if value is None:
            continue
        clean[name] = _coerce(param, value)
    for name, param in declared.items():
        if param.required and name not in clean:
            raise ControlError(
                f"缺少必填参数：{name}（{param.desc}）",
                hint=f"可用参数：" + ", ".join(declared),
            )
        if name not in clean and param.default is not None:
            clean[name] = param.default
    return clean, ignored


def execute(ctx: ActionContext, name: str, params: Any = None) -> Dict[str, Any]:
    key = (name or "").strip().lower()
    if not key:
        raise ControlError("缺少 action 参数", hint="用 list_actions 查看可用动作")
    action = ACTION_MAP.get(key)
    if action is None:
        close = difflib.get_close_matches(key, list(ACTION_MAP), n=3, cutoff=0.5)
        raise ControlError(
            f"未知动作：{name}",
            hint=("是不是想用：" + ", ".join(close)) if close
            else "用 list_actions 查看可用动作",
        )

    caps = capabilities(ctx)
    for requirement in action.requires:
        info = caps.get(requirement, {"ok": True})
        if not info.get("ok"):
            raise ControlError(
                f"动作 {action.name} 需要 {requirement} 能力，当前环境不可用",
                hint=info.get("reason") or "",
            )

    clean, ignored = validate(action, params)
    if action.handler is None:
        raise ControlError(f"动作 {action.name} 没有实现")

    started = time.time()
    try:
        result = action.handler(ctx, clean)
    except ControlError:
        raise
    except NotSupported as exc:
        raise exc
    except Exception as exc:  # unexpected: keep the model in the loop
        raise ControlError(f"{action.name} 执行失败: {exc}")

    if not isinstance(result, dict):
        result = {"success": True, "result": result}
    result.setdefault("action", action.name)
    result["elapsed"] = round(time.time() - started, 3)
    if ignored:
        result["ignored_params"] = ignored
    return result
