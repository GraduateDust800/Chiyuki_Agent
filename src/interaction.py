"""Per-turn runtime context shared by the agent core, frontends and plugins.

Three facilities live here, all scoped to one agent turn via ``ContextVar``:

* ``current_platform`` — which frontend drives the turn (``cli`` / ``web`` /
  ``qq``). Plugins use it to deliver media the right way.
* **model image queue** — a tool can ask for an image to be attached to the
  conversation as a user message so a vision-capable main model can actually
  see it (the tool result itself only carries metadata).
* **ask bus** — a tool can ask the user a question and block until an answer
  arrives. Frontends install a platform-specific *asker* for the turn; the
  CLI falls back to stdin.
* **cancellation token** — the turn's :class:`~src.cancellation.TurnCancel`.
  Tools that spawn blocking work (subprocesses, long-running helpers) register
  a killer on it so ``/stop`` can abort them instead of waiting for a timeout.

Frontends should wrap their turn with :func:`turn_context`. The core already
does this in ``ChatSession._process_message_internal``.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, List, Optional

from .cancellation import TurnCancel

_PLATFORM: ContextVar[str] = ContextVar("turn_platform", default="cli")
_IMAGES: ContextVar[Optional[List[str]]] = ContextVar("turn_model_images", default=None)
_ASKER: ContextVar[Optional[Callable[..., str]]] = ContextVar("turn_asker", default=None)
_CANCEL: ContextVar[Optional[TurnCancel]] = ContextVar("turn_cancel", default=None)

# Sub-agent turns run *inside* a main-model tool call, on the same thread. When
# a sub-agent is processing, queued images must go to that sub-agent's own
# message list instead of the outer turn's bucket. These two ContextVars track
# the active sub-agent's image bucket and whether its model can see images.
_SUBAGENT_IMAGES: ContextVar[Optional[List[str]]] = ContextVar(
    "subagent_model_images", default=None)
_SUBAGENT_VISION: ContextVar[bool] = ContextVar(
    "subagent_supports_vision", default=False)

AskHandler = Callable[..., str]


def current_platform() -> str:
    """Frontend driving the current turn: ``"cli"``, ``"web"`` or ``"qq"``."""
    return _PLATFORM.get() or "cli"


def queue_model_image(ref: str) -> bool:
    """Queue an image reference to be attached to the model on the next step.

    When a sub-agent is active the image is routed to that sub-agent's own
    bucket, otherwise it goes to the current turn's bucket.

    Returns ``False`` when called outside a managed turn (nothing is queued),
    so tool handlers can degrade gracefully.
    """
    ref = (ref or "").strip()
    if not ref:
        return False
    sub_bucket = _SUBAGENT_IMAGES.get()
    if sub_bucket is not None:
        if ref not in sub_bucket:
            sub_bucket.append(ref)
        return True
    bucket = _IMAGES.get()
    if bucket is None:
        return False
    if ref not in bucket:
        bucket.append(ref)
    return True


def drain_model_images() -> List[str]:
    """Pop every image queued since the last drain for the current turn."""
    bucket = _IMAGES.get()
    if not bucket:
        return []
    out = list(bucket)
    bucket.clear()
    return out


@contextmanager
def subagent_image_context(supports_vision: bool):
    """Install a per-sub-agent image bucket for the duration of its turn.

    Yields the bucket list so the sub-agent loop can drain it and attach the
    images to its own messages. ``queue_model_image`` transparently routes to
    this bucket while active.
    """
    bucket: List[str] = []
    token_images = _SUBAGENT_IMAGES.set(bucket)
    token_vision = _SUBAGENT_VISION.set(bool(supports_vision))
    try:
        yield bucket
    finally:
        _SUBAGENT_VISION.reset(token_vision)
        _SUBAGENT_IMAGES.reset(token_images)


def in_subagent_image_context() -> bool:
    """True while a sub-agent turn is processing on this thread."""
    return _SUBAGENT_IMAGES.get() is not None


def subagent_supports_vision() -> bool:
    """Whether the active sub-agent's model can view images natively."""
    return _SUBAGENT_VISION.get()


def has_asker() -> bool:
    return _ASKER.get() is not None or current_platform() == "cli"


def current_cancel() -> Optional[TurnCancel]:
    """The current turn's cancellation token (``None`` outside a turn)."""
    return _CANCEL.get()


def is_cancelled() -> bool:
    """Whether ``/stop`` (or a frontend's stop button) ended the current turn."""
    token = _CANCEL.get()
    return bool(token is not None and token.is_set())


def on_cancel(callback: Callable[[], None]) -> bool:
    """Register a killer for blocking work in the current turn.

    The callback runs once as soon as the turn is cancelled, on whichever
    thread requested the stop. Returns ``False`` when there is no managed turn
    or it was already cancelled -- in the latter case ``callback`` has already
    been invoked.
    """
    token = _CANCEL.get()
    if token is None:
        return False
    return token.register_killer(callback)


def off_cancel(callback: Callable[[], None]) -> None:
    """Unregister a killer once the work it guarded has finished."""
    token = _CANCEL.get()
    if token is not None:
        token.unregister_killer(callback)


def ask(question: str, options: Optional[List[str]] = None,
        multi: bool = False, timeout: float = 600.0) -> str:
    """Ask the user a question and block until an answer is available.

    Returns an empty string when the current turn has no way to reach the
    user. ``options`` renders as selectable choices when the frontend supports
    them; ``multi`` allows more than one selection.
    """
    handler = _ASKER.get()
    if handler is None:
        if current_platform() == "cli":
            return _cli_asker(question=question, options=list(options or []),
                              multi=multi, timeout=timeout)
        return ""
    return handler(question=question, options=list(options or []),
                   multi=multi, timeout=timeout)


@contextmanager
def turn_context(platform: str = "cli", asker: Optional[AskHandler] = None,
                 cancel: Optional[TurnCancel] = None):
    """Install the per-turn platform, image queue, asker and cancel token."""
    token_platform = _PLATFORM.set(platform or "cli")
    token_images = _IMAGES.set([])
    token_asker = _ASKER.set(asker)
    token_cancel = _CANCEL.set(cancel)
    try:
        yield
    finally:
        _CANCEL.reset(token_cancel)
        _ASKER.reset(token_asker)
        _IMAGES.reset(token_images)
        _PLATFORM.reset(token_platform)


def _cli_asker(question: str, options: Optional[List[str]] = None,
               multi: bool = False, timeout: float = 0.0) -> str:
    """Default interactive asker used on the terminal."""
    lines = ["", _i18n_t("interaction_436b6483cf", "[AI 提问] ") + str(question or "")]
    if options:
        for index, option in enumerate(options, 1):
            lines.append(f"  {index}. {option}")
        hint = _i18n_t("interaction_773ebbce3f", "可多选（用逗号分隔）") if multi else _i18n_t("interaction_3e886a9ca6", "单选")
        lines.append(_i18n_t("interaction_88117a802b", "请输入选项编号或直接输入回答（{0}）：", (hint)))
    else:
        lines.append(_i18n_t("interaction_62117f8cc7", "请输入回答："))
    print("\n".join(lines))
    try:
        raw = input("?> ").strip()
    except (EOFError, KeyboardInterrupt):
        return ""
    if not options or not raw:
        return raw
    picked: List[str] = []
    for part in re.split(r"[,，、\s]+", raw):
        part = part.strip()
        if not part:
            continue
        if part.isdigit() and 1 <= int(part) <= len(options):
            picked.append(options[int(part) - 1])
        else:
            picked.append(part)
    if not picked:
        return raw
    if not multi:
        return picked[0]
    return "、".join(dict.fromkeys(picked))
