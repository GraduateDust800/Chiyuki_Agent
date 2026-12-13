"""Hook forwarding between the main process and a plugin host.

The main process registers one :class:`RemoteHookBridge` per (remote plugin,
event). The bridge serialises the payload, ships it over the connection and
decodes the host's return value back into the objects the core expects
(``ContextInjection`` instances, plain strings, ...).

Two properties matter:

* **Per-plugin targeting.** The host must run only the hooks owned by the
  plugin that triggered the RPC, not every hook registered for that event.
  That is what ``hooks/emit``'s ``plugin`` argument is for, matched on the
  host side by ``HookManager.emit_owned``.
* **Never break a turn.** A dead host, a timeout or a malformed reply is
  logged and treated as "no result". Hook results are advisory; a chat turn
  must not fail because a GPU box went offline.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from .config import HookBridgeConfig
from .protocol import json_safe

from src.logger import get_logger

log = get_logger("remote.hooks")


def build_call_context(platform: Optional[str] = None) -> Dict[str, Any]:
    """Snapshot the per-turn context sent with every RPC.

    The host uses it to bind the right workspace and to report the platform to
    plugins that behave differently per frontend. ``cli`` is reported as
    ``remote``: the host has no terminal the user can answer on, so a plugin
    must not fall back to stdin.
    """
    from src import interaction
    from src.workspace import current_workspace
    from src.session_context import get_active_profile, get_active_session

    try:
        current_platform = interaction.current_platform() or "cli"
    except Exception:
        current_platform = "cli"
    session = get_active_session()
    profile = get_active_profile()
    profile_id = ""
    if profile is not None:
        profile_id = str(getattr(profile, "id", "") or getattr(profile, "name", "") or "")

    # The effective persona must travel with the RPC. Remote plugins (notably
    # long_term_memory) resolve their per-turn persona from the bound profile,
    # and a host has no profile routes of its own: without this block every
    # session on the host falls back to the host's global character_id, which
    # mixes different personas/profiles into one memory store.
    persona: Dict[str, str] = {}
    getter = getattr(session, "_active_persona", None)
    if callable(getter):
        try:
            character_id, system_prompt = getter()
            character_id = str(character_id or "").strip()
            system_prompt = str(system_prompt or "")
            if character_id or system_prompt:
                persona = {
                    "character_id": character_id,
                    "system_prompt": system_prompt,
                }
        except Exception:
            persona = {}
    if not persona and profile is not None:
        raw = getattr(profile, "persona", None)
        if isinstance(raw, dict):
            character_id = str(raw.get("character_id") or "").strip()
            system_prompt = str(raw.get("system_prompt") or "")
            if character_id or system_prompt:
                persona = {
                    "character_id": character_id,
                    "system_prompt": system_prompt,
                }

    return {
        "workspace": current_workspace(),
        "platform": platform or ("remote" if current_platform == "cli" else current_platform),
        "umo": str(getattr(session, "umo", "") or ""),
        "profile": profile_id,
        "persona": persona,
        "session_id": str(getattr(session, "session_id", "") or ""),
    }


def encode_hook_payload(kwargs: Dict[str, Any], history_limit: int = 50) -> Dict[str, Any]:
    """Convert hook kwargs into JSON-safe data.

    ``history`` is the conversation list; a long session can hold megabytes of
    it, so only the tail is sent unless ``history_limit`` is 0 (unlimited).
    """
    payload: Dict[str, Any] = {}
    for key, value in kwargs.items():
        if key == "history" and history_limit:
            try:
                value = list(value)[-history_limit:]
            except TypeError:
                pass
        payload[str(key)] = json_safe(value)
    return payload


def _decode_injection(item: Any) -> Any:
    from src.plugin import ContextInjection

    if not isinstance(item, dict):
        return None
    kind = item.get("type")
    if kind == "context_injection":
        position = item.get("position") or "before"
        return ContextInjection(
            tag=str(item.get("tag") or "context_injection"),
            content=str(item.get("content") or ""),
            position="after" if position == "after" else "before",
        )
    return None


def _decode_string_item(item: Any) -> Optional[str]:
    """Decode one string-ish list element, or ``None`` when it is not text."""
    if isinstance(item, str):
        return item
    if item is None:
        return None
    if isinstance(item, dict) and item.get("type") == "str":
        value = item.get("value")
        return "" if value is None else str(value)
    return None


def decode_hook_results(event: str, results: Any) -> List[Any]:
    """Turn the host's normalised result list into local objects.

    ``None`` entries are dropped instead of being forwarded: a hook that opts
    out (returns ``None``, e.g. a remote ``context_compactor`` with no summary
    client) is normalised by the host as a bare ``null`` in the result list.
    Consumers treat a *list* result as a collection of strings (the admin
    wrapper does ``"".join(result)``), so forwarding that ``null`` turns an
    unrelated "nothing to inject" into a ``TypeError`` that aborts system
    prompt construction -- and with it every new WebUI session.
    """
    from src.plugin import ContextInjection

    decoded: List[Any] = []
    for item in results or []:
        if item is None:
            continue
        if not isinstance(item, dict):
            decoded.append(item)
            continue
        kind = item.get("type")
        if kind == "context_injection":
            injection = _decode_injection(item)
            if injection is not None:
                decoded.append(injection)
            continue
        if event == "message:context_injections":
            # Remote plugins may return a list of injections; older ones return
            # a single ContextInjection. Anything else is ignored.
            if kind == "list":
                for sub in item.get("items") or []:
                    injection = _decode_injection(sub)
                    if injection is not None:
                        decoded.append(injection)
            continue
        if kind == "str":
            value = item.get("value")
            decoded.append("" if value is None else str(value))
        elif kind == "list":
            values = [text for text in
                      (_decode_string_item(sub) for sub in (item.get("items") or []))
                      if text is not None]
            if values:
                decoded.append(values)
        elif kind == "bool":
            decoded.append(bool(item.get("value")))
    return decoded


class RemoteHookBridge:
    """One callable registered in the local ``HookManager`` for a remote hook."""

    def __init__(self, host: Any, plugin_name: str, event: str,
                 hooks_cfg: HookBridgeConfig,
                 executor: Optional[ThreadPoolExecutor] = None):
        self._host = host
        self._plugin_name = plugin_name
        self._event = event
        self._cfg = hooks_cfg
        self._async = event in hooks_cfg.async_events
        self._executor = executor

    @property
    def event(self) -> str:
        return self._event

    def __call__(self, **kwargs) -> Any:
        host = self._host
        if not getattr(host, "connected", False):
            return None
        params = {
            "plugin": self._plugin_name,
            "event": self._event,
            "payload": encode_hook_payload(kwargs, self._cfg.history_limit),
            "context": build_call_context(),
        }
        if self._async:
            self._submit(params)
            return None
        try:
            result = host.request("hooks/emit", params, timeout=self._cfg.timeout)
        except Exception as exc:
            log.debug(_i18n_t("hooks_0b78c396cb", "远程钩子 %s/%s 失败: %s"), self._host.config.label,
                      self._event, exc)
            return None
        results = (result or {}).get("results") if isinstance(result, dict) else None
        decoded = decode_hook_results(self._event, results)
        if not decoded:
            return None
        if self._event in {"message:system_injections",
                           "message:context_injections"}:
            # Hand back the whole list: one remote plugin may produce several
            # injections, and the core flattens lists from both event kinds.
            return decoded
        return decoded[0]

    def _submit(self, params: Dict[str, Any]) -> None:
        executor = self._executor
        if executor is None:
            return

        def run() -> None:
            try:
                self._host.request("hooks/emit", params, timeout=self._cfg.timeout)
            except Exception as exc:
                log.debug(_i18n_t("hooks_da1d39d289", "远程异步钩子 %s/%s 失败: %s"), self._host.config.label,
                          self._event, exc)

        try:
            executor.submit(run)
        except RuntimeError:
            # Executor already shut down (process exiting); dropping is fine.
            pass


def make_hook_executor(workers: int = 4) -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=max(1, workers),
                              thread_name_prefix="remote-hook")


__all__ = [
    "RemoteHookBridge",
    "build_call_context",
    "decode_hook_results",
    "encode_hook_payload",
    "make_hook_executor",
]
