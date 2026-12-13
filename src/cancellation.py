"""Turn cancellation shared by the agent core, frontends and plugins.

A :class:`TurnCancel` merges the two ways an agent turn can be stopped:

* the frontend's own abort event (the WebUI stop button), and
* ``/stop`` from a command handler, which runs on another thread and has no
  access to that event.

It also owns a small registry of *killers*: callbacks that abort work which
cannot poll a flag. A blocking ``execute_shell`` subprocess is the typical
case -- waiting for it to finish on its own would make ``/stop`` take up to
the tool's timeout, so the token kills the process group instead.

A third, softer mode exists: :meth:`TurnCancel.interrupt` ends the turn at its
next safe boundary *without* killing anything. It is what a newer message
uses to preempt a turn that is still running (QQ / WebUI): the model stream
stops, but the tool call that is already executing is allowed to finish and
only the next model round is skipped.

The WebUI stop button uses that same soft mode for its *first* press
(``ChatSession.soft_stop_turns``): the turn ends once the running tool returns
and no reply is produced. A second press while it is still unwinding escalates
through :meth:`TurnCancel.set`, which is the hard ``/stop``: every registered
killer fires at once.

Killers run on whichever thread requested the stop (usually a command
handler), not on the turn's worker thread, and must therefore be fast and
idempotent. They are invoked at most once per token.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import threading
from typing import Any, Callable, Optional, Set

from .logger import get_logger

log = get_logger("cancellation")


class TurnCancel:
    """Cancellation token for one agent turn.

    ``is_set()`` is the single method :class:`~src.stream.StreamProcessor` and
    :meth:`MainModelClient.stream_chat` need, so neither has to know which of
    the three sources fired. Tools that spawn subprocesses call
    :meth:`register_killer` to be terminated as soon as either hard source
    fires.
    """

    def __init__(self, external: Optional[Any] = None):
        self._own = threading.Event()
        self._external = external
        self._interrupted = threading.Event()
        self._lock = threading.Lock()
        self._killers: Set[Callable[[], None]] = set()
        self._killed = False

    # ------------------------------------------------------------ poll side

    def is_set(self) -> bool:
        if self._own.is_set():
            self._kill_all()
            return True
        if self._external is not None and self._external.is_set():
            # Only the external event was set (a frontend's stop button that
            # predates ``request_stop``): register the cancellation so killers
            # fire exactly the same way ``/stop`` makes them fire.
            self._kill_all()
            return True
        # A soft interrupt ends the turn at the next boundary but deliberately
        # leaves registered work alone: the tool call in flight runs to
        # completion, the round after it is skipped.
        return self._interrupted.is_set()

    # ------------------------------------------------------------ set side

    def set(self) -> None:
        """Cancel the turn and immediately terminate registered work."""
        self._own.set()
        self._kill_all()

    def interrupt(self) -> None:
        """End the turn at its next safe boundary, keeping tools alive.

        The model stream stops at the next chunk and no further tool round is
        started, but a tool that is already running is *not* killed -- it is
        allowed to finish first (a new message must not truncate the side
        effect of a call that has already begun).
        """
        self._interrupted.set()

    @property
    def interrupted(self) -> bool:
        """Whether a soft interrupt was requested."""
        return self._interrupted.is_set()

    # ---------------------------------------------------------- killer API

    def register_killer(self, killer: Callable[[], None]) -> bool:
        """Register a callback that aborts blocking work when the turn stops.

        Returns ``True`` when it will be called later, ``False`` when the turn
        was already cancelled -- in that case ``killer`` is invoked right away,
        so callers can keep the same cleanup path either way.
        """
        if not callable(killer):
            raise TypeError("killer must be callable")
        with self._lock:
            already = self._killed
            if not already:
                self._killers.add(killer)
        if already:
            # ``_kill_all`` already drained the registry; run this one now.
            self._call_killer(killer)
            return False
        if self._own.is_set() \
                or (self._external is not None and self._external.is_set()):
            self._kill_all()
            return False
        return True

    def unregister_killer(self, killer: Callable[[], None]) -> None:
        """Forget a killer once the work it guarded has finished."""
        with self._lock:
            self._killers.discard(killer)

    @property
    def killed(self) -> bool:
        """Whether the killer registry has already been drained."""
        with self._lock:
            return self._killed

    # ------------------------------------------------------------ internals

    def _kill_all(self) -> None:
        with self._lock:
            if self._killed:
                return
            self._killed = True
            killers = list(self._killers)
            self._killers.clear()
        for killer in killers:
            self._call_killer(killer)

    @staticmethod
    def _call_killer(killer: Callable[[], None]) -> None:
        try:
            killer()
        except Exception:
            log.exception(_i18n_t("cancellation_e592708b52", "取消回调执行失败"))
