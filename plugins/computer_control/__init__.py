"""``computer_control`` plugin — drive the desktop with three tools.

The whole point of this plugin is *context economy*: instead of registering one
tool per operation (click / type / scroll / screenshot / ocr / windows ...),
it registers exactly three:

1. ``list_actions``    — a compact catalogue (name + one-line summary)
2. ``get_action_help`` — full documentation for one or more actions, on demand
3. ``execute_action``  — validated execution with a ``params`` object

New capabilities are added as entries in :mod:`actions`, never as new tools.

Everything is cross-platform and dependency-optional:

* Linux/Wayland — ``ydotool`` or a built-in ``/dev/uinput`` virtual device
  (pointer + keyboard, no daemon), ``wtype`` for text, ``grim`` for screenshots
* Linux/X11 — ``pyautogui``, ``xdotool`` or the same ``uinput`` device
* Windows — ``ctypes`` ``SendInput`` / ``EnumWindows`` (no extra packages)
* macOS — ``pyautogui``, or ``osascript`` for keyboard input

Optional accelerators are picked up automatically when present. They are
declared in this plugin's ``requirements.txt`` (installed by the framework on
startup, failures are non-fatal): ``pyautogui`` on macOS only, where it is the
sole mouse backend; ``rapidocr-onnxruntime`` / ``mss`` stay commented out
because they are heavy and not needed on the zero-dependency paths.
"""
from __future__ import annotations

import base64
import datetime
import json
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from src.plugin import ContextInjection, Plugin, PluginContext
from src.tools import ToolDef
from src.session_context import get_active_session
from src.vision import build_vision_client, main_supports_vision
from src.interaction import queue_model_image
from src.logger import get_logger

from . import actions as actions_mod
from .actions import ActionContext, ControlError
from .base import detect_env, reset_cache, screen_size
from .config import ensure_data_dir, load_config
from .drivers import Controller

log = get_logger("computer_control")

_GUIDE_HEADER = """【computer_control 电脑操作插件】
你可以直接操作本机图形界面：鼠标、键盘、截图、OCR、窗口、剪贴板。
工作方式（三个工具，动作说明按需加载，不要凭猜测填参数）：
  1. list_actions(group=None, keyword=None) → 动作清单（名字 + 一句话）
  2. get_action_help(actions=["动作名", ...]) → 参数、返回、示例（可传分组名）
  3. execute_action(action="动作名", params={...}) → 执行
推荐节奏：screenshot 看清画面 → 点击/输入 → 再 screenshot 复核结果。
坐标是屏幕绝对坐标（左上角为 0,0）；鼠标点击/输入前先确认目标窗口已聚焦。"""


class ComputerControlPlugin(Plugin):
    name = "computer_control"
    description = "电脑操作：鼠标 / 键盘 / 截图 / OCR / 窗口 / 剪贴板（三工具 + 动作表）"

    def __init__(self):
        self._ctx: Optional[PluginContext] = None
        self._cfg: Dict[str, Any] = {}
        self._vision: Any = None
        self._actions: Optional[ActionContext] = None
        # Keep one bound-method object so the hook can be removed again
        # (``handler.off`` compares callbacks by identity).
        self._guide_hook = self._inject_guide

    # -------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        self._cfg = load_config()
        self._vision = build_vision_client(ctx.app_config)
        self._actions = self._build_action_ctx()

        if self._cfg.get("tools", True):
            self._register_tools(ctx)

        ctx.hook_manager.on("message:context_injections", self._guide_hook,
                            owner=self)
        log.info("computer_control plugin loaded (环境: %s)", self._describe_env())

    def on_config_reload(self, ctx: PluginContext):
        old = self._cfg
        self._cfg = load_config()
        self._vision = build_vision_client(ctx.app_config)
        reset_cache()
        if self._actions is not None:
            self._actions.close()
        self._actions = self._build_action_ctx()
        if old.get("tools", True) != self._cfg.get("tools", True):
            log.info("tools 开关变化，重新注册工具")
            self._ctx.tool_registry.unregister_owner(self)
            self._register_tools(ctx)
        log.info("computer_control 配置已重载")

    def on_unload(self, ctx: PluginContext):
        try:
            ctx.hook_manager.off("message:context_injections", self._guide_hook)
        except Exception:
            pass
        if self._actions is not None:
            self._actions.close()
            self._actions = None
        log.info("computer_control plugin unloaded")

    # ----------------------------------------------------------------- tools

    def _register_tools(self, ctx: PluginContext) -> None:
        ctx.tool_registry.register(ToolDef(
            name="list_actions",
            description=(
                "列出 computer_control 插件支持的所有电脑操作动作"
                "（鼠标 / 键盘 / 截图 / OCR / 窗口 / 剪贴板）。"
                "只返回动作名与一句话摘要，动作的完整说明请用 get_action_help 获取。"
                "同时返回当前环境（OS / 会话 / 合成器）与各项能力的可用性。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "group": {
                        "type": "string",
                        "description": "只列出某个分组：pointer / keyboard / screen / window / system",
                    },
                    "keyword": {
                        "type": "string",
                        "description": "按动作名或摘要过滤",
                    },
                },
                "required": [],
            },
            handler=self._tool_list,
        ), owner=self)

        ctx.tool_registry.register(ToolDef(
            name="get_action_help",
            description=(
                "获取一个或多个动作的完整说明：用途、参数（类型 / 必填 / 默认值）、"
                "返回值、注意事项和执行示例。可以传动作名、分组名"
                "（pointer / keyboard / screen / window / system），"
                "或 \"*\" 取全部（内容较长，非必要不要用）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "actions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "动作名或分组名列表，例如 [\"mouse_click\",\"ocr\"]",
                    },
                },
                "required": ["actions"],
            },
            handler=self._tool_help,
        ), owner=self)

        ctx.tool_registry.register(ToolDef(
            name="execute_action",
            description=(
                "执行一个电脑操作动作。先用 list_actions 找到动作名，"
                "再用 get_action_help 确认参数，然后调用本工具。"
                "params 是动作参数对象，例如 mouse_click 的 {\"x\":100,\"y\":200}。"
                "截图类动作会把画面作为附件提供给你查看。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "description": "动作名，例如 mouse_click / type_text / screenshot",
                    },
                    "params": {
                        "type": "object",
                        "description": "动作参数（键值对，可省略表示无参数）",
                        "additionalProperties": True,
                    },
                },
                "required": ["action"],
            },
            handler=self._tool_execute,
        ), owner=self)

    # ------------------------------------------------------------ tool bodies

    def _tool_list(self, group: Optional[str] = None,
                   keyword: Optional[str] = None) -> str:
        ctx = self._action_ctx()
        try:
            payload = actions_mod.list_actions(ctx, group, keyword)
        except ControlError as exc:
            return json.dumps(exc.as_dict(), ensure_ascii=False)
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("list_actions 失败")
            return json.dumps({"success": False, "error": str(exc)},
                              ensure_ascii=False)
        return json.dumps(payload, ensure_ascii=False)

    def _tool_help(self, actions: Any = None) -> str:
        ctx = self._action_ctx()
        try:
            return actions_mod.get_action_help(ctx, actions)
        except ControlError as exc:
            return "获取动作说明失败：" + exc.message + (
                f"\n提示：{exc.hint}" if exc.hint else "")
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("get_action_help 失败")
            return f"获取动作说明失败：{exc}"

    def _tool_execute(self, action: str = "", params: Any = None) -> str:
        ctx = self._action_ctx()
        try:
            result = actions_mod.execute(ctx, action, params)
        except ControlError as exc:
            return json.dumps(exc.as_dict(), ensure_ascii=False)
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("execute_action 失败: %s", action)
            return json.dumps({"success": False, "error": str(exc)},
                              ensure_ascii=False)

        # Optionally re-capture the screen so the model sees the result at once.
        if self._should_auto_shot(action):
            extra = self._auto_screenshot()
            if extra:
                result["after_screenshot"] = extra
        return json.dumps(result, ensure_ascii=False)

    # ----------------------------------------------------------------- hooks

    def _inject_guide(self, message: str = "", **_kwargs):
        if not self._cfg.get("context_injection", True):
            return None
        env = detect_env()
        scr = screen_size()
        content = (
            f"{_GUIDE_HEADER}\n"
            f"当前环境：{env.platform} / {env.session} / {env.compositor}，"
            f"屏幕 {scr.width}x{scr.height}"
            f"{'（推算）' if scr.source in ('guess', 'drm modes') else ''}"
        )
        return ContextInjection(tag="computer_control", content=content,
                                position="before")

    # --------------------------------------------------------------- helpers

    def _action_ctx(self) -> ActionContext:
        if self._actions is None:
            self._actions = self._build_action_ctx()
        return self._actions

    def _build_action_ctx(self) -> ActionContext:
        return ActionContext(
            cfg=self._cfg,
            controller_factory=lambda: Controller(self._cfg),
            feed_image=self._feed_image,
            save_image=self._save_image,
        )

    def _describe_env(self) -> str:
        env = detect_env()
        scr = screen_size()
        return f"{env.platform}/{env.session}/{env.compositor} {scr.width}x{scr.height}"

    def _should_auto_shot(self, action: str) -> bool:
        if not self._cfg.get("auto_screenshot_after_action", False):
            return False
        return (action or "").strip().lower() in {
            "mouse_click", "type_text", "press_key", "hotkey",
            "mouse_drag", "mouse_scroll",
        }

    def _auto_screenshot(self) -> Optional[Dict[str, Any]]:
        try:
            from .capture import capture
            shot = capture(cursor=True)
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        data_uri = "data:image/png;base64," + base64.b64encode(shot.data).decode("ascii")
        model_visible, description = self._feed_image(data_uri)
        payload: Dict[str, Any] = {
            "width": shot.width,
            "height": shot.height,
            "model_visible": model_visible,
        }
        if description:
            payload["description"] = description
        return payload

    # -- model image feed -------------------------------------------------- #
    def _feed_image(self, data_uri: str) -> Tuple[bool, str]:
        """Hand a screenshot to the main model (or to the vision model)."""
        native = main_supports_vision(self._ctx.app_config) if self._ctx else False
        session = get_active_session()
        if session is not None:
            try:
                native = bool(getattr(session._effective_main_client(),
                                      "supports_vision", False))
            except Exception:
                pass
        if self._cfg.get("screen_feed", True) and native:
            if queue_model_image(data_uri):
                return True, ""
        if self._cfg.get("describe_with_vision", True) and self._vision is not None:
            try:
                description = self._vision.describe(data_uri) or ""
            except Exception as exc:
                log.warning("视觉模型转写失败: %s", exc)
                description = ""
            return False, description
        return False, ""

    # -- disk ------------------------------------------------------------- #
    def _save_image(self, data: bytes, prefix: str = "shot") -> str:
        directory = ensure_data_dir()
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"{prefix}_{stamp}_{uuid.uuid4().hex[:8]}.png"
        path: Path = directory / filename
        path.write_bytes(data)
        return str(path)
