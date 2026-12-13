"""Collect and render the ``/status`` report.

Everything here is **read-only and best-effort**:

* each section is collected inside its own ``try/except`` -- a missing
  ``remote_manager`` or an unreadable ``/proc/meminfo`` only costs that one
  line, never the whole report;
* no network call is made except the optional OneBot probe, which goes through
  the QQ adapter's own cached ``status(probe=True)`` path;
* no secret is ever rendered: model configs contribute names only, and the
  ``api_key`` is never read.

The report is built as a neutral ``(title, lines)`` block model and rendered
for Markdown frontends (WebUI / CLI) or plain text (QQ).
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("system_status")

import os
import platform as _platform
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.logger import get_logger

log = get_logger("system_status")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]

SECTION_TITLES = {
    "adapters": _i18n_t("system_status_92403d9a91", "消息适配器"),
    "runtime": _i18n_t("system_status_cef8154370", "运行时"),
    "system": _i18n_t("system_status_1a1f6dff78", "系统"),
    "usage": _i18n_t("system_status_cecb406cf6", "用量"),
    "remote": _i18n_t("system_status_c90bf7e793", "远程插件宿主"),
}

_STATE_MARK = {
    "online": "🟢",
    "idle": "🟡",
    "offline": "⚪",
    "unknown": "❔",
}


# --------------------------------------------------------------------------- #
# small formatters
# --------------------------------------------------------------------------- #
def _fmt_int(value: Any) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "-"


def _fmt_uptime(seconds: Any) -> str:
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return "-"
    if total < 60:
        return _i18n_t("system_status_99598b798a", "{0} 秒", (total))
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return _i18n_t("system_status_76dfb6ee25", "{0} 分 {1} 秒", (minutes), (sec)) if sec else _i18n_t("system_status_db74ac7c68", "{0} 分", (minutes))
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return _i18n_t("system_status_1cf4ee42ad", "{0} 小时 {1} 分", (hours), (minutes)) if minutes else _i18n_t("system_status_5247a4adb7", "{0} 小时", (hours))
    days, hours = divmod(hours, 24)
    return _i18n_t("system_status_468f8c0cb3", "{0} 天 {1} 小时", (days), (hours)) if hours else _i18n_t("system_status_5834f54606", "{0} 天", (days))


def _fmt_bytes(value: Any) -> str:
    try:
        size = float(value)
    except (TypeError, ValueError):
        return "-"
    if size < 0:
        return "-"
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    index = 0
    while size >= 1024 and index < len(units) - 1:
        size /= 1024.0
        index += 1
    if index == 0:
        return f"{int(size)} B"
    return f"{size:.1f} {units[index]}"


def _fmt_ratio(used: Any, total: Any) -> str:
    try:
        used_f, total_f = float(used), float(total)
    except (TypeError, ValueError):
        return "-"
    if total_f <= 0:
        return "-"
    return f"{_fmt_bytes(used_f)} / {_fmt_bytes(total_f)}（{used_f / total_f:.0%}）"


def _fmt_clock(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return "-"


def _project_version() -> str:
    path = _PROJECT_ROOT / "pyproject.toml"
    try:
        try:
            import tomllib  # Python 3.11+
            with open(path, "rb") as fh:
                data = tomllib.load(fh)
            return str((data.get("project") or {}).get("version") or "").strip()
        except ModuleNotFoundError:  # pragma: no cover - old Python
            import re
            text = path.read_text(encoding="utf-8")
            match = re.search(r'^\s*version\s*=\s*"([^"]+)"', text, re.M)
            return match.group(1) if match else ""
    except Exception:
        return ""


def _safe(callable_obj, default=None, *args, **kwargs):
    try:
        return callable_obj(*args, **kwargs)
    except Exception as exc:  # pragma: no cover - defensive
        log.debug(_i18n_t("system_status_e73c9b7024", "状态采集跳过一项: %s"), exc)
        return default


def _proc_meminfo() -> Dict[str, int]:
    info: Dict[str, int] = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                parts = rest.strip().split()
                if not parts:
                    continue
                try:
                    info[key.strip()] = int(parts[0]) * 1024
                except ValueError:
                    continue
    except Exception:
        return {}
    return info


def _process_rss() -> int:
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except Exception:
        pass
    return 0


def _load_average() -> Optional[Tuple[float, float, float]]:
    try:
        return os.getloadavg()
    except (OSError, AttributeError):
        return None


def _adapter_plugin_objects(ctx: Any) -> List[Any]:
    manager = getattr(ctx, "plugin_manager", None)
    value = getattr(manager, "plugins", None)
    # ``PluginManager.plugins`` is a property (a list); a stub manager may expose
    # a callable instead. Accept both so the report works in tests and in prod.
    if callable(value):
        try:
            value = value()
        except Exception:
            return []
    try:
        return list(value or [])
    except TypeError:
        return []


def _plugin_named(ctx: Any, name: str) -> Optional[Any]:
    for plugin in _adapter_plugin_objects(ctx):
        if str(getattr(plugin, "name", "") or "") == name:
            return plugin
    return None


# --------------------------------------------------------------------------- #
# collectors
# --------------------------------------------------------------------------- #
def _flatten_adapter_hook(results: Iterable[Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []

    def walk(item: Any) -> None:
        if isinstance(item, (list, tuple, set)):
            for sub in item:
                walk(sub)
            return
        if isinstance(item, str):
            text = item.strip()
            if text:
                out.append({"name": "adapter", "state": "online", "detail": text})
            return
        if isinstance(item, dict):
            name = str(item.get("name") or item.get("id") or "").strip()
            if not name:
                return
            out.append(item)

    for item in results or []:
        walk(item)
    return out


def collect_adapters(ctx: Any, cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Message frontends: QQ, WebUI, CLI (+ plugin-provided hook entries)."""
    items: List[Dict[str, Any]] = []
    args = getattr(ctx, "cli_args", None)
    probe = bool(cfg.get("probe_onebot", True))
    seen: set[str] = set()

    # ---- QQ ---------------------------------------------------------------
    qq_plugin = _plugin_named(ctx, "qq_adapter")
    adapter = getattr(qq_plugin, "adapter", None) if qq_plugin is not None else None
    if adapter is not None and callable(getattr(adapter, "status", None)):
        try:
            if probe:
                try:
                    state = adapter.status(probe=True)
                except TypeError:  # older adapter without the probe kwarg
                    state = adapter.status()
            else:
                try:
                    state = adapter.status(probe=False, refresh=False)
                except TypeError:  # older adapter: cannot opt out of probing
                    state = adapter.status()
        except Exception as exc:
            state = {"connected": False, "onebot_error": str(exc)}
        connected = bool(state.get("connected"))
        entry: Dict[str, Any] = {
            "name": "QQ",
            "plugin": "qq_adapter",
            "state": "online" if connected else "offline",
            "lines": [],
        }
        head = _i18n_t("system_status_65fe35c45e", "已连接") if connected else _i18n_t("system_status_f2f3e9803c", "未连接")
        if state.get("started") is False and not connected:
            head = _i18n_t("system_status_5464aca4a1", "未启动")
        head_parts = [head]
        if state.get("implementation_label") or state.get("implementation"):
            head_parts.append(str(state.get("implementation_label")
                                   or state.get("implementation")))
        mode = str(state.get("mode") or "").strip()
        if mode:
            head_parts.append(_i18n_t("system_status_b9c4a827cb", "{0} 模式", (mode)))
        accounts = [str(x) for x in (state.get("self_ids") or []) if str(x).strip()]
        if accounts:
            head_parts.append(_i18n_t("system_status_92e0f80752", "账号 ") + "、".join(accounts))
        entry["lines"].append(" · ".join(head_parts))

        live = state.get("onebot") if isinstance(state.get("onebot"), dict) else {}
        if live:
            bits: List[str] = []
            app_name = str(live.get("app_name") or "").strip()
            app_version = str(live.get("app_version") or "").strip()
            if app_name:
                bits.append(app_name + (f" {app_version}" if app_version else ""))
            online = live.get("online")
            good = live.get("good")
            if online is not None:
                if online and (good is None or good):
                    bits.append(_i18n_t("system_status_2d818c4554", "OneBot 在线"))
                elif online:
                    bits.append(_i18n_t("system_status_559f9c86ab", "OneBot 在线（状态异常）"))
                else:
                    bits.append(_i18n_t("system_status_87b4201e2c", "OneBot 离线"))
            stat = live.get("stat") if isinstance(live.get("stat"), dict) else {}
            recv = stat.get("message_received")
            sent = stat.get("message_sent")
            if recv is not None or sent is not None:
                bits.append(_i18n_t("system_status_150de4b36a", "收 {0} / 发 {1}", (_fmt_int(recv or 0)), (_fmt_int(sent or 0))))
            if bits:
                entry["lines"].append("OneBot：" + " · ".join(bits))
        elif state.get("onebot_probing"):
            entry["lines"].append(_i18n_t("system_status_5dbfd6cffe", "OneBot：正在查询…"))
        err = str(state.get("onebot_error") or "").strip()
        if err and not live:
            entry["lines"].append("OneBot：" + err[:120])
        checked = state.get("onebot_checked")
        if checked:
            entry["lines"].append(_i18n_t("system_status_4e3ee153ac", "状态查询：") + _fmt_clock(checked))

        if getattr(args, "qq", False):
            panel_off = bool(getattr(args, "no_qq_panel", False))
            host = str(getattr(args, "qq_panel_host", "127.0.0.1") or "127.0.0.1")
            port = getattr(args, "qq_panel_port", 6701)
            entry["lines"].append(
                _i18n_t("system_status_417365d48c", "控制面板：") + (_i18n_t("system_status_568ad8be40", "已关闭（--no-qq-panel）") if panel_off
                              else _i18n_t("system_status_e593de5abe", "{0}:{1} · 运行中", (host), (port))))
        items.append(entry)
        seen.add("qq_adapter")
    else:
        items.append({
            "name": "QQ",
            "plugin": "qq_adapter",
            "state": "offline",
            "lines": [_i18n_t("system_status_7cdc033dd5", "未启动（需要 --qq）")],
        })
        seen.add("qq_adapter")

    # ---- WebUI ------------------------------------------------------------
    web_plugin = _plugin_named(ctx, "web_ui")
    web_state = None
    if web_plugin is not None and callable(getattr(web_plugin, "status", None)):
        web_state = _safe(web_plugin.status)
    if isinstance(web_state, dict):
        running = bool(web_state.get("running"))
        host = str(web_state.get("host") or "0.0.0.0")
        port = web_state.get("port") or 8080
        auth = web_state.get("auth_enabled")
        lines = []
        if running:
            line = _i18n_t("system_status_88c9c8fa50", "运行中 · {0}:{1}", (host), (port))
            if auth is not None:
                line += _i18n_t("system_status_7a563835c5", " · 账号鉴权") + (_i18n_t("system_status_256783b7d4", "开启") if auth else _i18n_t("system_status_6c14bd7f6f", "关闭"))
            lines.append(line)
        else:
            lines.append(_i18n_t("system_status_5c8a9d5d3b", "未启动（需要 --web）"))
        items.append({
            "name": "WebUI",
            "plugin": "web_ui",
            "state": "online" if running else "offline",
            "lines": lines,
        })
    else:
        web_arg = bool(getattr(args, "web", False)) if args is not None else False
        host = str(getattr(args, "host", "0.0.0.0") or "0.0.0.0")
        port = getattr(args, "port", 8080)
        items.append({
            "name": "WebUI",
            "plugin": "web_ui",
            "state": "online" if web_arg else "offline",
            "lines": [_i18n_t("system_status_88c9c8fa50", "运行中 · {0}:{1}", (host), (port)) if web_arg
                      else _i18n_t("system_status_71115bb0ae", "未启用（需要 --web）")],
        })

    # ---- CLI --------------------------------------------------------------
    if args is None:
        cli_state, cli_line = "unknown", _i18n_t("system_status_b769f6e082", "未知（无启动参数）")
    elif bool(getattr(args, "qq_only", False)):
        cli_state, cli_line = "offline", _i18n_t("system_status_06bfeb9db4", "已停用（--qq-only 无头模式）")
    elif bool(getattr(args, "web", False)):
        cli_state, cli_line = "offline", _i18n_t("system_status_f7e60fea14", "已停用（--web 模式）")
    else:
        cli_state, cli_line = "online", _i18n_t("system_status_3837f3ea62", "运行中（终端）")
    items.append({"name": "CLI", "plugin": None,
                  "state": cli_state, "lines": [cli_line]})

    # ---- plugin-provided adapters ----------------------------------------
    if cfg.get("adapter_hook", True):
        hook = getattr(ctx, "hook_manager", None)
        results = _safe(hook.emit, [], "system:status:adapters") if hook else []
        for extra in _flatten_adapter_hook(results or []):
            name = str(extra.get("name") or "")
            if not name or name in seen:
                continue
            seen.add(name)
            state = str(extra.get("state") or "").lower()
            state = state if state in _STATE_MARK else (
                "online" if extra.get("online") else "unknown")
            detail = extra.get("detail") or extra.get("message") or ""
            items.append({
                "name": name,
                "plugin": extra.get("plugin") or name,
                "state": state,
                "lines": [str(detail)] if detail else [_i18n_t("system_status_dac26da2c4", "已上报")],
            })

    # Explicit extra plugins with a ``status()`` method.
    for name in cfg.get("extra_adapter_plugins") or []:
        plugin = _plugin_named(ctx, str(name))
        if plugin is None or name in seen:
            continue
        status_fn = getattr(plugin, "status", None)
        if not callable(status_fn):
            continue
        state = _safe(status_fn, {}) or {}
        if not isinstance(state, dict):
            continue
        seen.add(name)
        detail = state.get("detail") or state.get("message") or ""
        items.append({
            "name": str(state.get("name") or name),
            "plugin": name,
            "state": "online" if state.get("connected", state.get("running")) else "offline",
            "lines": [str(detail)] if detail else [],
        })

    return items


def collect_runtime(ctx: Any) -> Dict[str, Any]:
    from src import lifecycle
    from src.chat import live_sessions
    from src.session_context import get_active_mode, get_active_profile, get_active_session

    state = _safe(lifecycle.state, {}) or {}
    session = get_active_session()
    profile = get_active_profile() or getattr(session, "profile", None)
    mode = get_active_mode() or getattr(session, "active_mode", None)

    model_name = ""
    summary_name = ""
    vision_name = ""
    if session is not None:
        try:
            model_name = str(session._effective_main_client().model or "")
        except Exception:
            model_name = ""
    app_config = getattr(ctx, "app_config", None)
    if app_config is not None:
        main_cfg = getattr(app_config, "main_model", None)
        if not model_name:
            model_name = str(getattr(main_cfg, "model", "") or "")
        summary_name = str(getattr(getattr(app_config, "summary_model", None),
                                   "model", "") or "")
        vision_name = str(getattr(getattr(app_config, "vision_model", None),
                                  "model", "") or "")

    manager = getattr(ctx, "plugin_manager", None)
    loaded = len(_adapter_plugin_objects(ctx))
    discovered = loaded
    disabled = 0
    if manager is not None and callable(getattr(manager, "list_plugin_states", None)):
        states = _safe(manager.list_plugin_states, []) or []
        discovered = len(states)
        disabled = sum(1 for item in states if not item.get("enabled", True))

    commands = 0
    registry = getattr(ctx, "command_registry", None)
    if registry is not None and callable(getattr(registry, "unique_commands", None)):
        commands = len(_safe(registry.unique_commands, []) or [])

    tools_total = 0
    tools_active = 0
    tool_registry = getattr(ctx, "tool_registry", None)
    if tool_registry is not None:
        names = _safe(tool_registry.names, []) or []
        tools_total = len(names)
        tools_active = len(_safe(tool_registry.iter_available, []) or [])

    sessions = _safe(live_sessions, []) or []
    by_platform = {"qq": 0, "web": 0, "cli": 0, "other": 0}
    for live in sessions:
        umo = str(getattr(live, "umo", "") or "")
        for prefix in ("qq", "web", "cli"):
            if umo.startswith(prefix + ":"):
                by_platform[prefix] += 1
                break
        else:
            by_platform["other"] += 1

    return {
        "pid": state.get("pid"),
        "uptime": state.get("uptime"),
        "started": state.get("started"),
        "profile_name": str(getattr(profile, "name", "") or ""),
        "profile_id": str(getattr(profile, "id", "") or ""),
        "mode_name": str(getattr(mode, "name", "") or ""),
        "mode_id": str(getattr(mode, "id", "") or ""),
        "model": model_name,
        "summary_model": summary_name,
        "vision_model": vision_name,
        "plugins_loaded": loaded,
        "plugins_discovered": discovered,
        "plugins_disabled": disabled,
        "commands": commands,
        "tools_total": tools_total,
        "tools_active": tools_active,
        "sessions": by_platform,
        "sessions_total": len(sessions),
    }


def collect_system(cfg: Dict[str, Any]) -> Dict[str, Any]:
    from src.logger import get_log_file

    data: Dict[str, Any] = {
        "system": _platform.system(),
        "kernel": _platform.release(),
        "machine": _platform.machine(),
        "python": _platform.python_version(),
        "cpu_count": os.cpu_count(),
        "version": _project_version(),
    }
    load = _load_average()
    if load:
        data["load"] = load

    meminfo = _proc_meminfo()
    if meminfo:
        total = int(meminfo.get("MemTotal") or 0)
        available = int(meminfo.get("MemAvailable") or 0)
        if total:
            data["memory_total"] = total
            data["memory_used"] = max(0, total - available)
    rss = _process_rss()
    if rss:
        data["process_rss"] = rss

    try:
        usage = shutil.disk_usage(str(_PROJECT_ROOT))
        data["disk_total"] = usage.total
        data["disk_used"] = usage.used
        data["disk_free"] = usage.free
    except Exception:
        pass

    log_file = _safe(get_log_file)
    if log_file:
        try:
            size = Path(log_file).stat().st_size
        except Exception:
            size = 0
        data["log_size"] = size
        if cfg.get("include_paths"):
            data["log_path"] = str(log_file)

    if cfg.get("include_paths"):
        from src.workspace import current_workspace
        data["paths"] = {
            "root": str(_PROJECT_ROOT),
            "workspace": _safe(current_workspace, "") or "",
        }
    return data


def collect_usage(cfg: Dict[str, Any]) -> Dict[str, Any]:
    from src.usage import usage_stats

    seconds = int(cfg.get("usage_window_seconds", 86400) or 86400)
    snapshot = _safe(usage_stats.snapshot, None, seconds)
    if not isinstance(snapshot, dict):
        return {}
    window = snapshot.get("window") or {}
    today = snapshot.get("today") or {}
    totals = snapshot.get("totals") or {}
    return {
        "seconds": snapshot.get("seconds", seconds),
        "window": window,
        "today": today,
        "totals": totals,
    }


def collect_remote(ctx: Any) -> List[Dict[str, Any]]:
    manager = getattr(ctx, "remote_manager", None)
    if manager is None or not callable(getattr(manager, "states", None)):
        return []
    states = _safe(manager.states, []) or []
    return [state for state in states if isinstance(state, dict)]


def collect(ctx: Any, cfg: Dict[str, Any],
            sections: Optional[List[str]] = None) -> Dict[str, Any]:
    """Collect the whole snapshot; each section fails independently."""
    wanted = list(sections or cfg.get("sections") or [])
    snapshot: Dict[str, Any] = {"generated_at": time.time()}

    for section in wanted:
        try:
            if section == "adapters":
                snapshot["adapters"] = collect_adapters(ctx, cfg)
            elif section == "runtime":
                snapshot["runtime"] = collect_runtime(ctx)
            elif section == "system":
                snapshot["system"] = collect_system(cfg)
            elif section == "usage":
                snapshot["usage"] = collect_usage(cfg)
            elif section == "remote":
                snapshot["remote"] = collect_remote(ctx)
        except Exception as exc:  # pragma: no cover - defensive
            log.exception(_i18n_t("system_status_e1a5d3b906", "状态区块 %s 采集失败: %s"), section, exc)
            snapshot[section] = None
    return snapshot


# --------------------------------------------------------------------------- #
# rendering
# --------------------------------------------------------------------------- #
def _adapter_lines(item: Dict[str, Any]) -> List[str]:
    state = str(item.get("state") or "unknown")
    mark = _STATE_MARK.get(state, _STATE_MARK["unknown"])
    name = str(item.get("name") or _i18n_t("system_status_9c89c975a7", "适配器"))
    plugin = str(item.get("plugin") or "").strip()
    label = f"{name} ({plugin})" if plugin and plugin != name else name
    details = [str(line) for line in (item.get("lines") or ["-"])
               if str(line).strip()] or ["-"]
    lines = [f"- {mark} **{label}** — {details[0]}"]
    for extra in details[1:]:
        lines.append(f"  - {extra}")
    return lines


def _usage_line(title: str, counters: Dict[str, Any]) -> str:
    if not isinstance(counters, dict):
        return _i18n_t("system_status_7bcf68aec7", "- {0}：无数据", (title))
    messages = (int(counters.get("user_messages") or 0)
                + int(counters.get("assistant_messages") or 0))
    line = (
        _i18n_t("system_status_d073428849", "- {0}：请求 {1}（失败 {2}） · Token {3} · 消息 {4} · 工具调用 {5}", (title), (_fmt_int(counters.get('requests'))), (_fmt_int(counters.get('errors'))), (_fmt_int(counters.get('total_tokens'))), (_fmt_int(messages)), (_fmt_int(counters.get('tool_calls'))))
    )
    rate = counters.get("cache_hit_rate")
    if isinstance(rate, (int, float)):
        line += f" · 缓存命中 {rate * 100:.1f}%"
    return line


def build_blocks(snapshot: Dict[str, Any]) -> List[Tuple[str, List[str]]]:
    """Translate the snapshot into ``(title, lines)`` blocks."""
    blocks: List[Tuple[str, List[str]]] = []

    adapters = snapshot.get("adapters")
    if adapters is not None:
        lines: List[str] = []
        for item in adapters:
            lines.extend(_adapter_lines(item))
        blocks.append((SECTION_TITLES["adapters"], lines or [_i18n_t("system_status_0edd38b26d", "- 没有可报告的适配器")]))

    runtime = snapshot.get("runtime")
    if runtime is not None:
        profile = runtime.get("profile_name") or "-"
        if runtime.get("profile_id"):
            profile += f"（{runtime['profile_id']}）"
        mode = runtime.get("mode_name") or "-"
        if runtime.get("mode_id"):
            mode += f"（{runtime['mode_id']}）"
        lines = [
            _i18n_t("system_status_9dc008d953", "- 进程：PID {0} · 已运行 {1}", (runtime.get('pid') or '-'), (_fmt_uptime(runtime.get('uptime')))),
            _i18n_t("system_status_d0a89b4155", "- 配置档案：{0} · 模式：{1}", (profile), (mode)),
        ]
        models = [_i18n_t("system_status_3266f5f43d", "主 {0}", (runtime.get('model') or _i18n_t("system_status_63595e95b7", '未配置')))]
        if runtime.get("summary_model"):
            models.append(_i18n_t("system_status_f570df140f", "摘要 {0}", (runtime['summary_model'])))
        if runtime.get("vision_model"):
            models.append(_i18n_t("system_status_e12a651bf3", "视觉 {0}", (runtime['vision_model'])))
        lines.append(_i18n_t("system_status_f3a391bad1", "- 模型：") + " · ".join(models))
        lines.append(
            _i18n_t("system_status_d93066eb5e", "- 插件：{0} 已加载 / {1} 已发现（{2} 禁用） · 命令 {3} · 工具 {4}/{5}", (runtime.get('plugins_loaded', 0)), (runtime.get('plugins_discovered', 0)), (runtime.get('plugins_disabled', 0)), (runtime.get('commands', 0)), (runtime.get('tools_active', 0)), (runtime.get('tools_total', 0))))
        sessions = runtime.get("sessions") or {}
        lines.append(
            _i18n_t("system_status_112bb7a975", "- 活动会话：{0}（QQ {1} / Web {2} / CLI {3}）", (runtime.get('sessions_total', 0)), (sessions.get('qq', 0)), (sessions.get('web', 0)), (sessions.get('cli', 0))))
        blocks.append((SECTION_TITLES["runtime"], lines))

    system = snapshot.get("system")
    if system is not None:
        lines = []
        head = f"- {system.get('system') or '-'} {system.get('kernel') or ''}"
        if system.get("machine"):
            head += f" ({system['machine']})"
        head += f" · Python {system.get('python') or '-'}"
        if system.get("version"):
            head += f" · Chiyuki {system['version']}"
        lines.append(head)
        load = system.get("load")
        cpu = system.get("cpu_count") or "-"
        if load:
            lines.append(f"- CPU：{cpu} 核 · 负载 "
                         f"{load[0]:.2f} / {load[1]:.2f} / {load[2]:.2f}")
        else:
            lines.append(_i18n_t("system_status_d142295df1", "- CPU：{0} 核", (cpu)))
        if system.get("memory_total"):
            mem = _fmt_ratio(system.get("memory_used"), system.get("memory_total"))
            if system.get("process_rss"):
                mem += _i18n_t("system_status_e288687a1a", " · 本进程 {0}", (_fmt_bytes(system['process_rss'])))
            lines.append(_i18n_t("system_status_a33e90aa3b", "- 内存：{0}", (mem)))
        elif system.get("process_rss"):
            lines.append(_i18n_t("system_status_1921b6b34d", "- 内存：本进程 {0}", (_fmt_bytes(system['process_rss']))))
        if system.get("disk_total"):
            lines.append(_i18n_t("system_status_2d1c8ed9d9", "- 磁盘：") + _fmt_ratio(system.get("disk_used"),
                                               system.get("disk_total"))
                         + _i18n_t("system_status_79962a6bd3", " · 可用 {0}", (_fmt_bytes(system.get('disk_free')))))
        if system.get("log_size") is not None:
            log_line = _i18n_t("system_status_5c3b8a7cff", "- 日志：{0}", (_fmt_bytes(system['log_size'])))
            if system.get("log_path"):
                log_line += f" · {system['log_path']}"
            lines.append(log_line)
        paths = system.get("paths") or {}
        if paths.get("root"):
            lines.append(_i18n_t("system_status_cdfa2d14d0", "- 项目目录：{0}", (paths['root'])))
        blocks.append((SECTION_TITLES["system"], lines))

    usage = snapshot.get("usage")
    if usage is not None:
        seconds = int(usage.get("seconds") or 86400)
        label = _i18n_t("system_status_05c6f396a2", "近 24 小时") if seconds == 86400 else _i18n_t("system_status_690c3ab2b6", "近 {0}", (_fmt_uptime(seconds)))
        lines = [
            _usage_line(label, usage.get("window") or {}),
            _usage_line(_i18n_t("system_status_574cd4fb79", "今日"), usage.get("today") or {}),
            _usage_line(_i18n_t("system_status_2cfadeb747", "历史累计"), usage.get("totals") or {}),
        ]
        blocks.append((SECTION_TITLES["usage"], lines))

    remote = snapshot.get("remote")
    if remote is not None:
        if not remote:
            lines = [_i18n_t("system_status_7e4f9f46e9", "- 未配置远程插件宿主")]
        else:
            lines = []
            for state in remote:
                mark = "🟢" if state.get("connected") else "⚪"
                latency = state.get("latency_ms")
                lat = f" · {latency:.0f}ms" if isinstance(latency, (int, float)) else ""
                lines.append(
                    _i18n_t("system_status_00a62db32c", "- {0} {1} ({2}:{3}) · {4}{5} · {6} 插件 / {7} 工具", (mark), (state.get('id')), (state.get('host')), (state.get('port')), (state.get('state') or (_i18n_t("system_status_65fe35c45e", '已连接') if state.get('connected') else _i18n_t("system_status_f2f3e9803c", '未连接'))), (lat), (state.get('plugin_count', 0)), (state.get('tool_count', 0))))
        blocks.append((SECTION_TITLES["remote"], lines))

    return blocks


def _plain_text(text: str) -> str:
    return text.replace("**", "")


def render(snapshot: Dict[str, Any], cfg: Dict[str, Any],
           style: str = "markdown") -> str:
    """Paint the snapshot for ``markdown`` (WebUI/CLI) or ``plain`` (QQ)."""
    now = datetime.fromtimestamp(float(snapshot.get("generated_at") or time.time()))
    header = _i18n_t("system_status_31d43386ad", "📊 系统状态 · {0}", (now.strftime('%Y-%m-%d %H:%M')))
    runtime = snapshot.get("runtime") or {}
    subtitle_bits = []
    if runtime.get("pid"):
        subtitle_bits.append(f"PID {runtime['pid']}")
    if runtime.get("uptime") is not None:
        subtitle_bits.append(_i18n_t("system_status_b7012e5795", "已运行 {0}", (_fmt_uptime(runtime['uptime']))))
    subtitle = " · ".join(subtitle_bits)

    blocks = build_blocks(snapshot)
    lines: List[str] = []
    if style == "markdown":
        lines.append(f"## {header}")
        if subtitle:
            lines.append("")
            lines.append(subtitle)
        for title, body in blocks:
            lines.append("")
            lines.append(f"### {title}")
            lines.extend(body)
    else:
        lines.append(header)
        if subtitle:
            lines.append(subtitle)
        for title, body in blocks:
            lines.append("")
            lines.append(f"【{title}】")
            lines.extend(_plain_text(line) for line in body)
    text = "\n".join(lines).strip()

    max_chars = int(cfg.get("max_chars", 2000) or 0)
    if max_chars and len(text) > max_chars:
        cut = max_chars - 30
        text = text[:max(0, cut)].rstrip() + _i18n_t("system_status_d721ec9e4d", "\n…（已截断，共 {0} 字符）", (len(text)))
    return text
