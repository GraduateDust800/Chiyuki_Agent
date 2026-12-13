from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)
import inspect
from collections import defaultdict
from typing import Any, Callable, Dict, List, Optional

from .ownership import CURRENT_OWNER
from . import session_context

from src.logger import get_logger

log = get_logger("hooks")


HookCallback = Callable[..., Any]


def _call_with_supported_kwargs(callback: HookCallback, kwargs: Dict[str, Any]) -> Any:
    """Invoke ``callback`` with only the keyword arguments it declares.

    Local emissions always pass exactly the documented kwargs for an event.
    The remote bridge, however, forwards whatever the main process sent for
    that event -- and a plugin written against an older/newer payload shape
    would blow up on an unexpected keyword. Filtering by signature keeps such
    plugins working instead of silently dropping their hook.
    """
    try:
        signature = inspect.signature(callback)
    except (TypeError, ValueError):
        return callback(**kwargs)
    parameters = signature.parameters
    if any(p.kind is p.VAR_KEYWORD for p in parameters.values()):
        return callback(**kwargs)
    accepted = {
        name for name, param in parameters.items()
        if param.kind in (param.POSITIONAL_OR_KEYWORD, param.KEYWORD_ONLY)
    }
    return callback(**{k: v for k, v in kwargs.items() if k in accepted})


class HookManager:
    def __init__(self):
        self._hooks: Dict[str, List[HookCallback]] = defaultdict(list)
        self._owners: Dict[str, List[Any]] = defaultdict(list)

    # ------------------------------------------------------------ ownership

    @staticmethod
    def _resolve_owner(callback: HookCallback, owner: Any) -> Any:
        """Recover the owning plugin even for anonymous cleanup objects.

        Some plugins register ``owner=object()`` so they can remove the hook
        later; in that case the bound method's instance carries the name, and
        profile/mode filtering must still see it.
        """
        if getattr(owner, "name", None) is not None:
            return owner
        candidate = getattr(callback, "__self__", None)
        if getattr(candidate, "name", None):
            return candidate
        return owner

    def _pairs_for(self, event: str, target: Any) -> List[tuple]:
        """``(callback, resolved_owner)`` pairs for ``event``.

        ``target`` may be a plugin object (identity match, used locally) or a
        plugin *name* (used by the host, which only receives the name over the
        wire).
        """
        hooks = list(self._hooks.get(event, []))
        owners = list(self._owners.get(event, []))
        pairs: List[tuple] = []
        for index, cb in enumerate(hooks):
            resolved = self._resolve_owner(
                cb, owners[index] if index < len(owners) else None)
            if isinstance(target, str):
                matched = getattr(resolved, "name", None) == target
            else:
                matched = resolved is target
            if matched:
                pairs.append((cb, resolved))
        return pairs

    def events_for_owner(self, owner: Any) -> List[str]:
        """Every event ``owner`` has at least one callback registered for.

        Used when a plugin host advertises which hooks it can serve, so the
        main process only bridges events that actually exist remotely.
        """
        if owner is None:
            return []
        return sorted(event for event in self._hooks
                      if self._pairs_for(event, owner))

    def emit_owned(self, event: str, owner: Any, **kwargs) -> List[Any]:
        """Emit ``event`` only for hooks owned by ``owner``.

        This is what makes remote hook forwarding per-plugin: the host may run
        several plugins that all subscribe to ``message:after``, and only the
        one whose proxy triggered the RPC should run. ``owner`` is either the
        plugin object or its name.
        """
        results: List[Any] = []
        if owner is None:
            return results
        pairs = self._pairs_for(event, owner)
        if not pairs:
            return results
        plugin_name = (owner if isinstance(owner, str)
                       else getattr(owner, "name", None))
        if not session_context.plugin_allowed(plugin_name):
            return results
        for callback, resolved in pairs:
            token = CURRENT_OWNER.set(resolved if getattr(resolved, "name", None) else None)
            try:
                results.append(_call_with_supported_kwargs(callback, kwargs))
            except Exception as exc:
                name = plugin_name or getattr(callback, "__qualname__", None) or repr(callback)
                log.exception(_i18n_t("hooks_12610a7585", "'%s' 钩子执行失败 (%s): %s"), event, name, exc)
            finally:
                CURRENT_OWNER.reset(token)
        return results

    # -------------------------------------------------------------- register

    def on(self, event: str, callback: HookCallback, owner: Optional[Any] = None):
        if owner is None:
            owner = CURRENT_OWNER.get()
        self._hooks[event].append(callback)
        self._owners[event].append(owner)

    def off(self, event: str, callback: HookCallback):
        if event not in self._hooks:
            return
        hooks = self._hooks[event]
        owners = self._owners[event]
        for index, cb in enumerate(hooks):
            if cb is callback:
                del hooks[index]
                del owners[index]
                break
        if not hooks:
            self._hooks.pop(event, None)
            self._owners.pop(event, None)

    def remove_owner(self, owner: Any) -> None:
        if owner is None:
            return
        for event in list(self._hooks.keys()):
            hooks = self._hooks[event]
            owners = self._owners[event]
            kept = [(cb, ow) for cb, ow in zip(hooks, owners)
                    if self._resolve_owner(cb, ow) is not owner]
            if kept:
                self._hooks[event] = [cb for cb, _ in kept]
                self._owners[event] = [ow for _, ow in kept]
            else:
                self._hooks.pop(event, None)
                self._owners.pop(event, None)

    def emit(self, event: str, **kwargs) -> List[Any]:
        results = []
        hooks = list(self._hooks.get(event, []))
        owners = list(self._owners.get(event, []))
        for index, cb in enumerate(hooks):
            owner = owners[index] if index < len(owners) else None
            owner_obj = self._resolve_owner(cb, owner)
            plugin_name = getattr(owner_obj, "name", None)
            # Skip capabilities that the active per-session profile disables.
            if not session_context.plugin_allowed(plugin_name):
                continue
            # Expose the owning plugin as CURRENT_OWNER for the duration of the
            # callback so anything it registers (commands/tools/hooks) inside a
            # startup hook inherits the correct owner and profile gating.
            token = CURRENT_OWNER.set(owner_obj if plugin_name else None)
            try:
                results.append(cb(**kwargs))
            except Exception as exc:
                name = plugin_name or getattr(cb, "__qualname__", None) or repr(cb)
                log.exception(_i18n_t("hooks_12610a7585", "'%s' 钩子执行失败 (%s): %s"), event, name, exc)
            finally:
                CURRENT_OWNER.reset(token)
        return results

    def has(self, event: str) -> bool:
        return event in self._hooks and len(self._hooks[event]) > 0

    def clear(self, event: str = None):
        if event:
            self._hooks.pop(event, None)
            self._owners.pop(event, None)
        else:
            self._hooks.clear()
            self._owners.clear()
