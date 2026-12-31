"""Configuration for the ``computer_control`` plugin.

Defaults live here; ``plugins/config/computer_control/config.yaml`` overrides
them (the WebUI panel writes the same file through ``config_ui``).
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("computer_control")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "computer_control" / "config.yaml"
DATA_DIR = _PROJECT_ROOT / "data" / "plugin_data" / "computer_control" / "screens"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    # 是否注册三个工具（list_actions / get_action_help / execute_action）
    "tools": True,
    # 是否在每轮注入简短的使用提示
    "context_injection": True,
    # 输入后端：auto 表示按平台自动选择
    "input_backend": "auto",
    # 鼠标移动 / 拖拽的默认耗时（秒）
    "mouse_duration": 0.2,
    # 多次点击之间的间隔（秒）
    "click_interval": 0.08,
    # 截图后端：auto / grim / mss / ImageGrab / import / screencapture ...
    "screenshot_backend": "auto",
    # 截图是否作为图片附件交给主模型
    "screen_feed": True,
    # 主模型不支持视觉时，是否用视觉模型转写成文字
    "describe_with_vision": True,
    # 是否把截图另存到 data/plugin_data/computer_control/screens/
    "save_screenshots": True,
    # 指针 / 键盘动作执行后是否自动再截一张图（会增加图片 token 消耗）
    "auto_screenshot_after_action": False,
    # OCR 语言（仅 tesseract 后端使用）
    "ocr_lang": "chi_sim+eng",
    # OCR 结果最多返回多少块
    "max_ocr_blocks": 80,
    # list_windows 最多返回多少条
    "max_windows": 30,
    # clipboard 读取最多返回多少字符
    "max_clipboard_chars": 4000,
    # wait 动作的上限（秒）
    "max_wait_seconds": 30,
    # type_text 单次最多输入多少字符
    "max_text_length": 20000,
    # 用剪贴板粘贴输入文本后，是否把原来的剪贴板内容还原
    "restore_clipboard": True,
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    cfg_path = Path(path) if path else _CONFIG_PATH
    user_cfg: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            import yaml
            with open(cfg_path, "r", encoding="utf-8") as fh:
                user_cfg = yaml.safe_load(fh) or {}
        except Exception as exc:  # pragma: no cover - best effort
            log.error(f"读取配置失败 {cfg_path}: {exc}")
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    return _deep_merge(DEFAULT_CONFIG, user_cfg)


def ensure_data_dir() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR
