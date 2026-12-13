"""Runtime glue for the anthropomorphic plugin.

This module owns the monkey patches. It patches ``QQAdapter`` at class level
(not per instance) so the patch is in place no matter whether the QQ adapter
starts before or after this plugin. Every wrapper checks the runtime and the
active configuration profile first, so disabled sessions fall straight through
to the original implementation.

The patches are always removed in ``on_unload`` / ``app:shutdown``. That is
what makes hot-disabling safe: the project keeps running exactly as before.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("anthropomorphic")

import asyncio
import contextvars
import json
import random
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from src.logger import get_logger

from .config import CONFIG_PATH, deep_merge, load_config
from .planner import HumanPlanner
from .state import REPLY_WINDOW_SECONDS, StateStore
from .style import build_style_block
from .typo import ChineseTypoGenerator, build_typo_generator

log = get_logger("anthropomorphic")

_RUNTIME_LOCK = threading.RLock()
_RUNTIME: Optional["AnthropomorphicRuntime"] = None
_ORIGINALS: Dict[str, Any] = {}
_PATCHED = False

_HUMAN_SEND_ACTIVE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "anthropomorphic_human_send", default=False
)


def set_runtime(runtime: "AnthropomorphicRuntime") -> None:
    global _RUNTIME
    with _RUNTIME_LOCK:
        _RUNTIME = runtime


def get_runtime() -> Optional["AnthropomorphicRuntime"]:
    return _RUNTIME


def clear_runtime(runtime: Optional["AnthropomorphicRuntime"] = None) -> None:
    global _RUNTIME
    with _RUNTIME_LOCK:
        if runtime is None or _RUNTIME is runtime:
            _RUNTIME = None


class AnthropomorphicRuntime:
    def __init__(self, plugin: Any):
        self.plugin = plugin
        # Set by the owning plugin so usage errors share the registry-rendered
        # card. Optional: the runtime stays usable (and testable) without it.
        self.usage_provider: Optional[Any] = None
        self.rng = random.Random()
        self.config: Dict[str, Any] = load_config()
        planner_cfg = self.config.get("planner", {}) or {}
        gate_cfg = planner_cfg.get("gate", {}) or {}
        self.state = StateStore(
            gate_window_seconds=float(gate_cfg.get("window_seconds", REPLY_WINDOW_SECONDS) or REPLY_WINDOW_SECONDS),
            backoff_cfg=planner_cfg.get("idle_backoff", {}) or {},
        )
        self.typo: ChineseTypoGenerator = build_typo_generator(
            (self.config.get("postprocess", {}) or {}).get("typo", {}) or {}
        )
        self.planner = HumanPlanner(self)
        self._decider_lock = threading.RLock()
        self._deciders: Dict[str, Tuple[str, Any]] = {}
        self.stats: Dict[str, int] = {
            "planner_calls": 0,
            "gate_skips": 0,
            "llm_replies": 0,
            "llm_skips": 0,
            "typoed": 0,
            "corrections": 0,
        }

    # ------------------------------------------------------------- lifecycle

    def configure(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or load_config()
        planner_cfg = self.config.get("planner", {}) or {}
        gate_cfg = planner_cfg.get("gate", {}) or {}
        self.state.reconfigure(
            gate_window_seconds=float(gate_cfg.get("window_seconds", REPLY_WINDOW_SECONDS) or REPLY_WINDOW_SECONDS),
            backoff_cfg=planner_cfg.get("idle_backoff", {}) or {},
        )
        self.typo = build_typo_generator(
            (self.config.get("postprocess", {}) or {}).get("typo", {}) or {}
        )
        with self._decider_lock:
            self._deciders.clear()

    def reload(self) -> None:
        self.configure(load_config())

    def set_enabled(self, enabled: bool) -> None:
        self.config["enabled"] = bool(enabled)

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("enabled", True))

    def install_patches(self) -> bool:
        global _PATCHED, _ORIGINALS
        with _RUNTIME_LOCK:
            try:
                from qq_adapter.adapter import QQAdapter
            except Exception as exc:
                log.debug(_i18n_t("anthropomorphic_b2b8bbaec4", "QQ 适配器不可用，拟人插件不安装 patch: %s"), exc)
                return False

            if _PATCHED and getattr(QQAdapter, "_anthropomorphic_wrapped", False):
                if QQAdapter._decide is _decide_wrapper:
                    return True

            _ORIGINALS = {
                "_decide": QQAdapter._decide,
                "_send_reply": QQAdapter._send_reply,
                "_send_segments": QQAdapter._send_segments,
            }
            QQAdapter._decide = _decide_wrapper  # type: ignore[method-assign]
            QQAdapter._send_reply = _send_reply_wrapper  # type: ignore[method-assign]
            QQAdapter._send_segments = _send_segments_wrapper  # type: ignore[method-assign]
            QQAdapter._anthropomorphic_wrapped = True  # type: ignore[attr-defined]
            _PATCHED = True
            log.info(_i18n_t("anthropomorphic_2a05b5c04d", "拟人插件已接管 QQ planner / 回复后处理"))
            return True

    def uninstall_patches(self) -> None:
        global _PATCHED, _ORIGINALS
        with _RUNTIME_LOCK:
            try:
                from qq_adapter.adapter import QQAdapter
            except Exception:
                _PATCHED = False
                _ORIGINALS = {}
                return
            decide = _ORIGINALS.get("_decide")
            send_reply = _ORIGINALS.get("_send_reply")
            send_segments = _ORIGINALS.get("_send_segments")
            if QQAdapter._decide is _decide_wrapper and decide is not None:
                QQAdapter._decide = decide  # type: ignore[method-assign]
            if QQAdapter._send_reply is _send_reply_wrapper and send_reply is not None:
                QQAdapter._send_reply = send_reply  # type: ignore[method-assign]
            if QQAdapter._send_segments is _send_segments_wrapper and send_segments is not None:
                QQAdapter._send_segments = send_segments  # type: ignore[method-assign]
            if getattr(QQAdapter, "_anthropomorphic_wrapped", False):
                try:
                    delattr(QQAdapter, "_anthropomorphic_wrapped")
                except Exception:
                    pass
            _PATCHED = False
            _ORIGINALS = {}

    def clear_states(self) -> None:
        self.state.clear()

    # -------------------------------------------------------------- gating

    def is_active_for(self, adapter: Any, key: str) -> bool:
        if not self.enabled:
            return False
        profile = None
        try:
            profile = adapter.sessions.profile_for(key)
        except Exception:
            profile = None
        if profile is not None and not profile.allows_plugin("anthropomorphic"):
            return False
        return True

    # ------------------------------------------------------------- planner

    def decider_for(self, adapter: Any, key: str) -> Any:
        planner_cfg = self.config.get("planner", {}) or {}
        if not bool(planner_cfg.get("use_llm", True)):
            return None

        try:
            existing = adapter._effective_decider(key)
        except Exception:
            existing = None
        if existing is not None:
            return existing

        profile = None
        try:
            profile = adapter.sessions.profile_for(key)
        except Exception:
            profile = None
        override = getattr(profile, "planner", None) if profile is not None else None
        override = override if isinstance(override, dict) else {}
        if override.get("enabled") is False:
            return None

        model_cfg = dict(planner_cfg.get("model") or {})
        model_override = override.get("model")
        if isinstance(model_override, dict):
            model_cfg = deep_merge(model_cfg, model_override)
        for name in ("history_size", "system_prompt", "timeout", "params", "allow_at"):
            if name in override:
                model_cfg[name] = override[name]

        # Read-only tool catalogue for the planner prompt: this plugin's own
        # defaults, overridable per configuration profile.
        catalog_cfg = deep_merge(
            planner_cfg.get("tool_catalog") or {},
            override.get("tool_catalog") if isinstance(override.get("tool_catalog"), dict) else {},
        )

        # Planner ``action: "wait"`` policy (same semantics as qq_adapter's
        # ``decision.wait``). Per-profile ``planner.wait`` wins.
        wait_cfg = deep_merge(
            planner_cfg.get("wait") or {},
            override.get("wait") if isinstance(override.get("wait"), dict) else {},
        )

        persona = ""
        if profile is not None and getattr(profile, "persona", None):
            persona = str(profile.persona.get("system_prompt") or "")
        if not persona:
            persona = str(getattr(adapter, "_base_persona", "") or "")

        signature = json.dumps(
            [model_cfg, persona, override.get("enabled"), catalog_cfg, wait_cfg],
            sort_keys=True, ensure_ascii=False, default=str,
        )
        cache_key = str(getattr(profile, "id", "") or "__default__")
        with self._decider_lock:
            cached = self._deciders.get(cache_key)
            if cached is not None and cached[0] == signature:
                return cached[1]

            from qq_adapter.decider import build_decider

            cfg = {
                "enabled": True,
                "api_key": str(model_cfg.get("api_key") or ""),
                "base_url": str(model_cfg.get("base_url") or ""),
                "model": str(model_cfg.get("model") or ""),
                "params": model_cfg.get("params") or {"temperature": 0.3, "max_tokens": 1024},
                "timeout": model_cfg.get("timeout"),
                "history_size": int(model_cfg.get("history_size", 30) or 30),
                "system_prompt": str(model_cfg.get("system_prompt") or ""),
                "allow_at": bool(model_cfg.get("allow_at", True)),
                "tool_catalog": catalog_cfg,
                "wait": wait_cfg,
            }
            try:
                decider = build_decider(cfg, getattr(adapter, "_app_config", None), persona=persona)
            except Exception as exc:
                log.warning(_i18n_t("anthropomorphic_e452ccb740", "构建拟人 planner 模型失败: %s"), exc)
                decider = None
            self._deciders[cache_key] = (signature, decider)
            return decider

    def style_block(self, alternate_style: Optional[str] = None) -> str:
        return build_style_block(self.config, alternate_style)

    def context_injection(self, platform: Optional[str]) -> Optional[Any]:
        if not self.enabled:
            return None
        cfg = self.config.get("style_injection", {}) or {}
        if not bool(cfg.get("enabled", True)):
            return None
        platforms = [str(p).strip().lower() for p in (cfg.get("platforms") or ["qq"])]
        if platforms and str(platform or "").lower() not in platforms:
            return None
        block = self.style_block(None)
        if not block.strip():
            return None
        try:
            from src.plugin import ContextInjection

            return ContextInjection(tag="human_style", content=block, position="before")
        except Exception:
            return None

    # -------------------------------------------------------------- sending

    def _resolve_quote(self, context: Any, quote_id: Optional[str],
                       quote: Optional[bool]) -> Tuple[Optional[str], Optional[bool]]:
        cfg = self.config.get("quote", {}) or {}
        if not bool(cfg.get("enabled", True)):
            return quote_id, quote
        if quote is False:
            return None, False
        message_type = str(getattr(context, "message_type", "group"))
        policy = str(cfg.get("group" if message_type == "group" else "private", "occasionally"))
        if policy == "never":
            return None, False
        if quote_id:
            return quote_id, True
        if quote is True:
            return quote_id, True
        if policy == "often":
            probability = float(cfg.get("often_probability", 0.6) or 0.0)
        elif policy == "occasionally":
            probability = float(cfg.get("occasionally_probability", 0.25) or 0.0)
        else:
            probability = 0.0
        if probability > 0 and self.rng.random() < probability:
            last_id = getattr(context, "last_message_id", None)
            if last_id:
                return str(last_id), True
        return None, False

    def typing_delay(self, text: str) -> float:
        timing = (self.config.get("postprocess", {}) or {}).get("timing", {}) or {}
        if not bool(timing.get("enabled", True)):
            return 0.0
        try:
            speed = float(timing.get("typing_speed", 1.0) or 0.0)
        except (TypeError, ValueError):
            speed = 1.0
        if speed <= 0:
            return 0.0
        chinese_seconds = float(timing.get("chinese_seconds", 0.18) or 0.18)
        english_seconds = float(timing.get("english_seconds", 0.08) or 0.08)
        chinese = sum(1 for char in text if "\u4e00" <= char <= "\u9fff")
        other = sum(1 for char in text if not char.isspace() and not ("\u4e00" <= char <= "\u9fff"))
        delay = (chinese * chinese_seconds + other * english_seconds) * speed
        minimum = float(timing.get("min_delay", 0.0) or 0.0)
        maximum = float(timing.get("max_delay", 6.0) or 6.0)
        return max(minimum, min(maximum, delay))

    def initial_delay(self) -> float:
        timing = (self.config.get("postprocess", {}) or {}).get("timing", {}) or {}
        if not bool(timing.get("enabled", True)):
            return 0.0
        try:
            speed = float(timing.get("typing_speed", 1.0) or 0.0)
        except (TypeError, ValueError):
            speed = 1.0
        if speed <= 0:
            return 0.0
        delay = float(timing.get("initial_delay", 0.4) or 0.0) * speed
        maximum = float(timing.get("max_delay", 6.0) or 6.0)
        return max(0.0, min(maximum, delay))

    def segment_delay(self, text: str) -> float:
        timing = (self.config.get("postprocess", {}) or {}).get("timing", {}) or {}
        if not bool(timing.get("enabled", True)):
            return 0.0
        try:
            speed = float(timing.get("typing_speed", 1.0) or 0.0)
        except (TypeError, ValueError):
            speed = 1.0
        if speed <= 0:
            return 0.0
        extra = float(timing.get("segment_delay", 0.2) or 0.0) * speed
        return self.typing_delay(text) + max(0.0, extra)

    @staticmethod
    def segments_text(segments: List[Dict[str, Any]]) -> str:
        parts: List[str] = []
        for segment in segments or []:
            seg_type = str(segment.get("type") or "text")
            data = segment.get("data") or {}
            if seg_type == "text":
                parts.append(str(data.get("text") or ""))
            elif seg_type == "at":
                parts.append("@" + str(data.get("qq") or ""))
            elif seg_type in ("image", "mface", "emoji", "face"):
                parts.append(_i18n_t("anthropomorphic_8e1571d03b", "嗯"))
            elif seg_type == "record":
                parts.append(_i18n_t("anthropomorphic_7a73e125c1", "语音"))
        return "".join(parts)

    async def handle_send_reply(self, adapter: Any, context: Any, text: str,
                                at_user_id: Optional[str], quote_id: Optional[str],
                                quote: Optional[bool], segment: Optional[bool],
                                original: Any, *,
                                record: bool = True) -> Any:
        cfg = self.config.get("postprocess", {}) or {}
        if segment is False:
            # Command output and error notices must stay literal and immediate.
            return await original(
                adapter, context, text, at_user_id=at_user_id,
                quote_id=quote_id, quote=quote, segment=segment, record=record,
            )
        if not bool(cfg.get("enabled", True)) or not self.is_active_for(adapter, context.key):
            return await original(
                adapter, context, text, at_user_id=at_user_id,
                quote_id=quote_id, quote=quote, segment=segment, record=record,
            )

        quote_id, quote = self._resolve_quote(context, quote_id, quote)

        typo_cfg = cfg.get("typo", {}) or {}
        processed = text
        correction: Optional[str] = None
        if bool(typo_cfg.get("enabled", True)):
            processed, correction = await asyncio.to_thread(
                self.typo.create_typo_sentence, text
            )
            if processed != text:
                self.stats["typoed"] += 1

        timing_enabled = bool((cfg.get("timing", {}) or {}).get("enabled", True))
        if timing_enabled:
            delay = self.initial_delay()
            if delay > 0:
                await asyncio.sleep(delay)

        token = _HUMAN_SEND_ACTIVE.set(timing_enabled)
        try:
            await original(
                adapter, context, processed, at_user_id=at_user_id,
                quote_id=quote_id, quote=quote, segment=segment, record=record,
            )
        except Exception:
            log.exception(_i18n_t("anthropomorphic_f02a983c67", "拟人回复发送失败"))
            return None
        finally:
            _HUMAN_SEND_ACTIVE.reset(token)

        muted = False
        try:
            muted = bool(getattr(adapter, "_is_muted", lambda _gid: False)(
                getattr(context, "group_id", None)
            ))
        except Exception:
            muted = False

        now = time.time()
        try:
            state = self.state.get(context.key)
            state.last_self_reply = now
            if not muted:
                state.gate.record_reply(now)
                state.backoff.reset()
        except Exception:
            pass

        correction_enabled = bool(typo_cfg.get("correction_enabled", True))
        if correction_enabled and correction and correction.strip() and processed != text:
            if muted:
                return None
            await asyncio.sleep(max(self.segment_delay(correction), 0.2))
            correction_text = str(typo_cfg.get("correction_template", "{correction}") or "{correction}")
            try:
                correction_text = correction_text.format(correction=correction)
            except Exception:
                correction_text = correction
            correction_quote = bool(typo_cfg.get("correction_quote", True))
            if correction_quote:
                probability = float(typo_cfg.get("correction_quote_probability", 1.0) or 0.0)
                correction_quote = self.rng.random() < probability
            self.stats["corrections"] += 1
            try:
                await original(
                    adapter, context, correction_text, at_user_id=None,
                    quote_id=None, quote=correction_quote, segment=False,
                )
            except Exception:
                # The main reply was already sent; never let this bubble up to
                # the wrapper's "fall back and retry" path, which would send
                # the whole reply a second time.
                log.exception(_i18n_t("anthropomorphic_1a280cfbe8", "拟人纠正消息发送失败"))
        return None

    def delay_for_segments(self, segments: List[Dict[str, Any]]) -> float:
        text = self.segments_text(segments)
        delay = self.segment_delay(text)
        if delay > 0:
            return delay
        return 0.0

    # -------------------------------------------------------------- command

    def _usage_text(self) -> str:
        provider = self.usage_provider
        if provider is not None:
            try:
                text = provider()
                if text:
                    return text
            except Exception:
                pass
        return _i18n_t("anthropomorphic_3384410227", "用法：/humanize [status|reload|on|off|reset|styles]")

    def command(self, args: List[str]) -> str:
        sub = (args[0].lower() if args else "").strip()
        if sub in ("help", "帮助", "?", "-h", "--help"):
            return self._usage_text()
        if sub in ("reload", "重载"):
            self.reload()
            return _i18n_t("anthropomorphic_dc22ebaccf", "拟人插件配置已重载。")
        if sub in ("on", "enable", "开启"):
            self.set_enabled(True)
            return _i18n_t("anthropomorphic_80ed36f082", "拟人插件已在本进程内开启（重启后仍以配置/禁用列表为准）。")
        if sub in ("off", "disable", "关闭"):
            self.set_enabled(False)
            return _i18n_t("anthropomorphic_8c17e76866", "拟人插件已在本进程内关闭，QQ 将走原 planner。")
        if sub in ("reset", "重置"):
            self.clear_states()
            return _i18n_t("anthropomorphic_9283ef516c", "已清空拟人插件的会话状态。")
        if sub in ("styles", "风格"):
            planner = self.config.get("planner", {}) or {}
            styles = planner.get("styles") or []
            if not styles:
                return _i18n_t("anthropomorphic_689aa3d474", "未配置备用表达风格。")
            return _i18n_t("anthropomorphic_7e60272d25", "备用表达风格：\n") + "\n".join(f"- {s}" for s in styles)
        if sub not in ("status", "状态"):
            return self._usage_text()

        planner = self.config.get("planner", {}) or {}
        gate = (planner.get("gate", {}) or {})
        post = self.config.get("postprocess", {}) or {}
        snapshot = self.state.snapshot()
        lines = [
            _i18n_t("anthropomorphic_e12070a5fc", "拟人插件状态"),
            _i18n_t("anthropomorphic_2a9956b149", "- 配置：{0}", (CONFIG_PATH)),
            _i18n_t("anthropomorphic_56c3a8ebf5", "- 运行：{0}；QQ patch：{1}", (_i18n_t("anthropomorphic_256783b7d4", '开启') if self.enabled else _i18n_t("anthropomorphic_6c14bd7f6f", '关闭')), (_i18n_t("anthropomorphic_eb88ff57c9", '已安装') if _PATCHED else _i18n_t("anthropomorphic_6f7dc945ae", '未安装'))),
            _i18n_t("anthropomorphic_b03d1c02a4", "- planner：LLM={0}，动态门控={1}，频率={2}", (_i18n_t("anthropomorphic_b4217093bc", '开') if planner.get('use_llm', True) else _i18n_t("anthropomorphic_a3332f1c94", '关')), (_i18n_t("anthropomorphic_b4217093bc", '开') if gate.get('enabled', True) else _i18n_t("anthropomorphic_a3332f1c94", '关')), (gate.get('frequency', 0.9))),
            _i18n_t("anthropomorphic_d065b8d0d0", "- 后处理：错别字={0}，打字延迟={1}", (_i18n_t("anthropomorphic_b4217093bc", '开') if (post.get('typo', {}) or {}).get('enabled', True) else _i18n_t("anthropomorphic_a3332f1c94", '关')), (_i18n_t("anthropomorphic_b4217093bc", '开') if (post.get('timing', {}) or {}).get('enabled', True) else _i18n_t("anthropomorphic_a3332f1c94", '关'))),
            _i18n_t("anthropomorphic_7d2eac478f", "- 统计：planner={0} gate跳过={1} 错字={2} 纠正={3}", (self.stats['planner_calls']), (self.stats['gate_skips']), (self.stats['typoed']), (self.stats['corrections'])),
        ]
        if snapshot:
            lines.append(_i18n_t("anthropomorphic_d88cd93a14", "- 会话状态：{0} 个", (len(snapshot))))
        return "\n".join(lines)


# --------------------------------------------------------------------- patches

async def _decide_wrapper(self: Any, key: str, pending: List[Any]) -> Any:
    runtime = get_runtime()
    original = _ORIGINALS.get("_decide")
    if original is None:
        return None
    if runtime is None or not runtime.enabled:
        return await original(self, key, pending)
    runtime.stats["planner_calls"] += 1
    try:
        result = await runtime.planner.decide(self, key, pending, original)
        if result is not None and not bool(getattr(result, "reply", False)):
            runtime.stats["gate_skips"] += 1
        elif result is not None:
            runtime.stats["llm_replies"] += 1
        return result
    except Exception:
        log.exception(_i18n_t("anthropomorphic_d9c97ab935", "拟人 planner patch 失败，回退原逻辑"))
        return await original(self, key, pending)


async def _send_reply_wrapper(self: Any, context: Any, text: str,
                              at_user_id: Optional[str] = None,
                              quote_id: Optional[str] = None,
                              quote: Optional[bool] = None,
                              segment: Optional[bool] = None,
                              record: bool = True) -> Any:
    runtime = get_runtime()
    original = _ORIGINALS.get("_send_reply")
    if original is None:
        return None
    if runtime is None or not runtime.enabled:
        return await original(
            self, context, text, at_user_id=at_user_id,
            quote_id=quote_id, quote=quote, segment=segment, record=record,
        )
    try:
        return await runtime.handle_send_reply(
            self, context, text, at_user_id, quote_id, quote, segment, original,
            record=record,
        )
    except Exception:
        log.exception(_i18n_t("anthropomorphic_17a845f07b", "拟人回复后处理失败，回退原逻辑"))
        return await original(
            self, context, text, at_user_id=at_user_id,
            quote_id=quote_id, quote=quote, segment=segment, record=record,
        )


async def _send_segments_wrapper(self: Any, context: Any,
                                 segments: List[Dict[str, Any]],
                                 record: bool = True) -> Any:
    runtime = get_runtime()
    original = _ORIGINALS.get("_send_segments")
    if original is None:
        return None
    if runtime is None or not runtime.enabled or not _HUMAN_SEND_ACTIVE.get():
        return await original(self, context, segments, record=record)
    if not runtime.is_active_for(self, context.key):
        return await original(self, context, segments, record=record)
    try:
        delay = runtime.delay_for_segments(segments)
        if delay > 0:
            await asyncio.sleep(delay)
    except Exception:
        log.debug(_i18n_t("anthropomorphic_dfb73a5d9f", "拟人打字延迟计算失败"), exc_info=True)
    return await original(self, context, segments, record=record)
