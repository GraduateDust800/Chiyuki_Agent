"""``thinking_gate`` — let a small LLM decide whether a turn needs deep thinking.

How it works:

1. ``model:before_request`` fires once per turn, before the main model (and
   before every tool round of that turn).
2. The plugin asks a small classifier model for a JSON decision
   (``{"need_thinking": true/false}``). Simple greetings / short factual
   questions skip thinking; multi-step reasoning, coding and analysis get it.
3. If thinking is needed, the plugin returns request-body params that enable it;
   otherwise it can explicitly disable it (``disable_when_not_needed``).
4. The core tries the configured params first and can fall back to alternate
   spellings (``thinking`` / ``enable_thinking`` / ``chat_template_kwargs`` …)
   when a platform rejects one of them with HTTP 400/422.

Two switches must both be on:

* ``plugins/config/thinking_gate/config.yaml`` → ``enabled: true``
  (「深度思考可开关」/ the plugin-side switch);
* ``config.json`` → ``deep_thinking.enabled: true`` (the core master switch).

Thinking params are read from the plugin config first, then from the core
``deep_thinking`` block, then from built-in shapes. See the config schema and
the generated YAML for comments.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("thinking_gate")

import copy
import hashlib
import json
import re
import threading
import time
from typing import Any, Dict, List, Optional

from src.logger import get_logger
from src.plugin import Plugin, PluginContext
from src.session_context import get_active_session

from .classifier import classify, extract_reason
from .config import as_bool, load_config

log = get_logger("thinking_gate")

# Built-in fallback shapes, used only after the user's plugin/core lists when
# ``auto_fallback`` is on. Ordered from the most explicit to the most portable.
BUILTIN_THINKING_PARAMS: List[Dict[str, Any]] = [
    {"thinking": {"type": "enabled"}, "reasoning_effort": "high"},
    {"enable_thinking": True},
    {"chat_template_kwargs": {"enable_thinking": True}},
    {"reasoning_effort": "high"},
]
BUILTIN_DISABLE_PARAMS: List[Dict[str, Any]] = [
    # ``None`` removes a key that may be baked into main_model.params.
    {"thinking": {"type": "disabled"}, "reasoning_effort": None},
    {"enable_thinking": False},
]


def _as_candidates(value: Any) -> List[Dict[str, Any]]:
    if isinstance(value, dict):
        return [copy.deepcopy(value)] if value else []
    if isinstance(value, list):
        return [copy.deepcopy(item) for item in value
                if isinstance(item, dict) and item]
    return []


def _dedupe(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    unique: List[Dict[str, Any]] = []
    seen = set()
    for candidate in candidates:
        try:
            import json
            signature = json.dumps(candidate, sort_keys=True,
                                   ensure_ascii=False, default=str)
        except Exception:
            signature = repr(candidate)
        if signature in seen:
            continue
        seen.add(signature)
        unique.append(candidate)
    return unique


def _matches(patterns: Any, text: str) -> bool:
    if not isinstance(patterns, list):
        patterns = [patterns] if patterns else []
    low = text.lower()
    for pattern in patterns:
        pattern = str(pattern or "").strip()
        if not pattern:
            continue
        try:
            if re.search(pattern, text, re.IGNORECASE):
                return True
        except re.error:
            if pattern.lower() in low:
                return True
    return False


def _last_user_text(messages: Any) -> str:
    if not isinstance(messages, list):
        return ""
    for entry in reversed(messages):
        if not isinstance(entry, dict) or entry.get("role") != "user":
            continue
        content = entry.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [str(part.get("text") or "") for part in content
                     if isinstance(part, dict) and part.get("type") == "text"]
            return " ".join(part for part in parts if part)
    return ""


class ThinkingGatePlugin(Plugin):
    name = "thinking_gate"
    description = _i18n_t(
        "thinking_gate_description",
        "用另一个 LLM 判定问题是否需要深度思考，按需向请求参数中注入思考开关")
    help_icon = "🧠"
    help_title = _i18n_t("thinking_gate_title", "深度思考门控")

    def __init__(self):
        self._ctx: Optional[PluginContext] = None
        self._cfg: Dict[str, Any] = {}
        self._registered = False
        self._cache: Dict[str, tuple] = {}
        self._cache_lock = threading.Lock()

    # --------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        self._cfg = load_config()
        self._sync_registration()

    def on_unload(self, ctx: PluginContext):
        self._unregister()
        self._ctx = None
        with self._cache_lock:
            self._cache.clear()

    def on_config_reload(self, ctx: PluginContext):
        self._cfg = load_config()
        self._sync_registration()
        log.info(_i18n_t("thinking_gate_reloaded", "深度思考门控配置已重载"))

    def _unregister(self) -> None:
        if self._ctx is not None:
            self._ctx.hook_manager.remove_owner(self)
        self._registered = False

    def _sync_registration(self) -> None:
        self._unregister()
        if not as_bool(self._cfg.get("enabled"), True):
            log.info(_i18n_t("thinking_gate_disabled",
                             "深度思考门控已在插件配置中关闭"))
            return
        if self._ctx is None:
            return
        self._ctx.hook_manager.on(
            "model:before_request", self._on_before_request, owner=self)
        self._registered = True
        log.info(_i18n_t("thinking_gate_loaded",
                         "深度思考门控已加载（判定模型按需开启思考）"))

    # ------------------------------------------------------------------ config

    def _core_section(self) -> Dict[str, Any]:
        app_config = getattr(self._ctx, "app_config", None) if self._ctx else None
        section = getattr(app_config, "deep_thinking", None)
        return section if isinstance(section, dict) else {}

    def _core_enabled(self) -> bool:
        return as_bool(self._core_section().get("enabled"), False)

    def _param_candidates(self, need_thinking: bool) -> List[Dict[str, Any]]:
        """Plugin config first, then the core block, then built-in shapes."""
        cfg = self._cfg
        core = self._core_section()
        plugin_key = "thinking_params" if need_thinking else "disable_params"
        core_key = "params" if need_thinking else "disable_params"

        candidates = _as_candidates(cfg.get(plugin_key))
        if as_bool(cfg.get("auto_fallback"), True):
            candidates += _as_candidates(core.get(core_key))
            candidates += copy.deepcopy(
                BUILTIN_THINKING_PARAMS if need_thinking
                else BUILTIN_DISABLE_PARAMS)
        return _dedupe(candidates)

    def _error_candidates(self) -> Optional[List[Dict[str, Any]]]:
        policy = str(self._cfg.get("on_error") or "disabled").strip().lower()
        if policy == "inherit":
            return None
        if policy == "enabled":
            return self._param_candidates(True)
        if not as_bool(self._cfg.get("disable_when_not_needed"), True):
            return None
        return self._param_candidates(False)

    # ---------------------------------------------------------------- decision

    def _cache_key(self, session: Any, text: str) -> str:
        umo = str(getattr(session, "umo", "") or "default")
        digest = hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()
        return f"{umo}:{digest}"

    def _classify(self, text: str, session: Any):
        """Return ``(decision, reason, source, model, elapsed_ms, raw)``."""
        classifier_cfg = self._cfg.get("classifier") or {}
        cache_seconds = float(classifier_cfg.get("cache_seconds") or 0)
        key = self._cache_key(session, text)
        now = time.time()
        if cache_seconds > 0:
            with self._cache_lock:
                cached = self._cache.get(key)
                if cached and now - cached[0] <= cache_seconds:
                    # cached = (ts, decision, reason, model, raw)
                    raw = cached[4] if len(cached) > 4 else ""
                    model = cached[3] if len(cached) > 3 else ""
                    return cached[1], cached[2], "cache", model, 0.0, raw

        history = getattr(session, "conversation_history", None)
        if history is None:
            fallback_session = get_active_session()
            history = getattr(fallback_session, "conversation_history", None)
        app_config = getattr(self._ctx, "app_config", None) if self._ctx else None
        result = classify(text, classifier_cfg, app_config, history)
        if isinstance(result, tuple):
            decision, reason = result
            model, elapsed_ms, raw = "", 0.0, reason
        else:
            decision, reason = result.decision, result.reason
            model, elapsed_ms, raw = result.model, result.elapsed_ms, result.raw

        if cache_seconds > 0 and decision is not None:
            with self._cache_lock:
                self._cache[key] = (now, decision, reason, model, raw)
                if len(self._cache) > 512:
                    # Keep the cache bounded; a long-lived bot can otherwise
                    # accumulate one entry per unique message forever.
                    oldest = sorted(self._cache.items(),
                                    key=lambda item: item[1][0])[:128]
                    for old_key, _ in oldest:
                        self._cache.pop(old_key, None)
        return decision, reason, "llm", model, elapsed_ms, raw

    def _log_enabled(self) -> bool:
        return (as_bool(self._cfg.get("log_decisions"), True)
                or as_bool(self._cfg.get("debug"), False))

    def _log_decision(self, *, source: str, need: Optional[bool], reason: str,
                      text: str, platform: Optional[str], session: Any,
                      model: str = "", elapsed_ms: float = 0.0, raw: str = "",
                      params: Any = None) -> None:
        if not self._log_enabled():
            return
        label = (_i18n_t("thinking_gate_need", "需要思考") if need
                 else _i18n_t("thinking_gate_no_need", "不需要思考"))
        if need is None:
            policy = str(self._cfg.get("on_error") or "disabled").strip().lower()
            label = _i18n_t("thinking_gate_log_fallback",
                            "判定失败→按 on_error={0} 处理", policy)
        umo = str(getattr(session, "umo", "") or "-")
        preview = " ".join(str(text or "").split())[:80]
        param_preview = json.dumps(params, ensure_ascii=False)[:200] \
            if params else "inherit"
        log.info(
            _i18n_t(
                "thinking_gate_decision_log",
                "决策[{source}] {label} | 消息={preview!r} | 理由={reason} "
                "| 模型={model} 耗时={elapsed:.0f}ms | 平台={platform} "
                "会话={umo} | 注入参数={params}",
                source=source, label=label, preview=preview, reason=reason,
                model=model or "-", elapsed=elapsed_ms,
                platform=platform or "-", umo=umo, params=param_preview))
        if raw and (as_bool(self._cfg.get("log_raw_response"), False)
                    or as_bool(self._cfg.get("debug"), False)):
            log.info(_i18n_t("thinking_gate_raw_log", "判定模型原始返回: {0}"),
                     raw.strip()[:1000])

    def _on_before_request(self, messages: Any = None, message: str = "",
                           platform: Optional[str] = None,
                           session: Any = None, **_kwargs):
        """Return extra request-body params, or ``None`` to leave defaults."""
        text = str(message or "").strip() or _last_user_text(messages).strip()
        try:
            return self._decide(messages, message, session, platform=platform)
        except Exception as exc:
            log.exception(_i18n_t("thinking_gate_decide_failed",
                                  "深度思考判定失败，按 on_error 策略处理"))
            params = self._error_candidates()
            self._log_decision(
                source="exception", need=None, reason=str(exc), text=text,
                platform=platform, session=session, params=params)
            return params

    def _decide(self, messages: Any, message: str, session: Any,
                platform: Optional[str] = None):
        text = str(message or "").strip() or _last_user_text(messages).strip()
        if not as_bool(self._cfg.get("enabled"), True) or not self._core_enabled():
            if self._log_enabled():
                switch = ("plugin" if not as_bool(self._cfg.get("enabled"), True)
                          else "core deep_thinking.enabled")
                log.info(_i18n_t(
                    "thinking_gate_skip_switch",
                    "跳过判定：{0} 未开启（消息={1!r}）",
                    switch, " ".join(text.split())[:80]))
            return None
        if not text:
            return None

        model, elapsed_ms, raw = "", 0.0, ""
        if _matches(self._cfg.get("always_think_patterns"), text):
            need, reason, source = True, _i18n_t(
                "thinking_gate_force_on", "命中 always_think_patterns"), "rule"
        elif _matches(self._cfg.get("never_think_patterns"), text):
            need, reason, source = False, _i18n_t(
                "thinking_gate_force_off", "命中 never_think_patterns"), "rule"
        else:
            min_chars = int(self._cfg.get("min_chars") or 0)
            if min_chars and len(text) < min_chars:
                need, reason, source = False, _i18n_t(
                    "thinking_gate_too_short",
                    "消息短于 min_chars，直接不思考"), "min_chars"
            else:
                need, reason, source, model, elapsed_ms, raw = self._classify(
                    text, session)
                if need is not None and raw:
                    reason = extract_reason(raw) or reason

        if need is None:
            params = self._error_candidates()
            log.warning(_i18n_t("thinking_gate_failed",
                                "判定失败，沿用 on_error 策略: %s"), reason)
            self._log_decision(
                source=source, need=None, reason=reason, text=text,
                platform=platform, session=session, model=model,
                elapsed_ms=elapsed_ms, raw=raw, params=params)
            return params

        if need:
            params = self._param_candidates(True)
        elif as_bool(self._cfg.get("disable_when_not_needed"), True):
            params = self._param_candidates(False)
        else:
            params = None

        self._log_decision(
            source=source, need=need, reason=reason, text=text,
            platform=platform, session=session, model=model,
            elapsed_ms=elapsed_ms, raw=raw, params=params)
        return params
