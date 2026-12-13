"""``system_status`` plugin config.

The config lives in ``plugins/config/system_status/config.yaml`` and is
auto-generated from ``config.schema.yaml`` on first start. Every key has an
in-code default here too, so a deleted config file (or a headless test) still
produces a useful report.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("system_status")

import copy
from pathlib import Path
from typing import Any, Dict, Optional

from src.logger import get_logger

log = get_logger("system_status")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "system_status" / "config.yaml"

#: Canonical section ids, in display order.
ALL_SECTIONS = ("adapters", "runtime", "system", "usage", "remote")

#: Human spellings accepted on the command line and in the config file.
SECTION_ALIASES = {
    "adapter": "adapters",
    "adapters": "adapters",
    "消息适配器": "adapters",
    "适配器": "adapters",
    "runtime": "runtime",
    "运行": "runtime",
    "运行时": "runtime",
    "system": "system",
    "sys": "system",
    "系统": "system",
    "usage": "usage",
    "用量": "usage",
    "统计": "usage",
    "remote": "remote",
    "远程": "remote",
    "all": "all",
    "全部": "all",
}

DEFAULT_CONFIG: Dict[str, Any] = {
    # 插件总开关。false 时不注册 /status（配置热重载后立即生效）。
    "enabled": True,
    # 报告包含哪些区块，顺序即输出顺序；"all" 只是命令行的快捷写法。
    "sections": list(ALL_SECTIONS),
    # 单条报告的最大字符数（超出后截断并注明）。QQ 的分段长度默认 1200，
    # 想让 /status 永远是一条消息可以调到 1200 以内。
    "max_chars": 2000,
    # 是否显示工作区 / 日志文件 / 数据目录等本机路径。
    "include_paths": False,
    # 用量统计窗口（秒）：默认最近 24 小时。
    "usage_window_seconds": 86400,
    # 是否主动调用 QQ 适配器的 status(probe=True)，通过 OneBot 的
    # get_status / get_version_info 查询实时状态（最多阻塞约 2×timeout）。
    "probe_onebot": True,
    # 是否收集 system:status:adapters 钩子，让其它前端 / 插件上报自己的状态。
    "adapter_hook": True,
    # 额外把哪些插件当作「消息适配器」检查：插件对象只要提供 status() 即可。
    # 内置会自动识别 qq_adapter / web_ui，这里用于将来的第三方适配器。
    "extra_adapter_plugins": [],
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def normalize_sections(raw: Any) -> list[str]:
    """Normalise a section list, dropping unknown / duplicate entries."""
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple, set)):
        return list(ALL_SECTIONS)
    result: list[str] = []
    for item in raw:
        key = SECTION_ALIASES.get(str(item or "").strip().lower())
        if key is None and str(item or "").strip() in SECTION_ALIASES:
            key = SECTION_ALIASES[str(item).strip()]
        if key and key != "all" and key not in result:
            result.append(key)
    return result or list(ALL_SECTIONS)


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    cfg_path = Path(path) if path else _CONFIG_PATH
    user_cfg: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            import yaml
            with open(cfg_path, "r", encoding="utf-8") as fh:
                user_cfg = yaml.safe_load(fh) or {}
        except Exception as exc:  # pragma: no cover - config is best effort
            log.error(_i18n_t("system_status_8937fda9c9", "读取配置失败 %s: %s"), cfg_path, exc)
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    config = _deep_merge(DEFAULT_CONFIG, user_cfg)
    config["sections"] = normalize_sections(config.get("sections"))
    try:
        config["max_chars"] = max(200, int(config.get("max_chars", 2000) or 2000))
    except (TypeError, ValueError):
        config["max_chars"] = 2000
    try:
        config["usage_window_seconds"] = max(
            60, int(config.get("usage_window_seconds", 86400) or 86400))
    except (TypeError, ValueError):
        config["usage_window_seconds"] = 86400
    return config
