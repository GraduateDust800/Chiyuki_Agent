"""Shared machinery for tools that stream a child process's output live.

Two tools want the same thing: run a process, forward stdout/stderr to the UI
*while it runs*, and still return the complete output as the tool result.
``execute_shell`` (``live_output: true``) and ``execute_python_code``
(``live_output: true``) both need it, so the mechanics live here instead of
being copied into each plugin:

* :func:`pump` -- incremental pipe reading (``read1``, so a progress line
  without a trailing newline shows up immediately);
* :func:`communicate_live` -- no deadline, but ``/stop`` still wins;
* :func:`communicate` -- the ordinary timed wait;
* :func:`kill_process_tree` -- take down grandchildren, not just the wrapper;
* :func:`make_emitter` -- bridge to the ``tool:live_output`` hook, addressing
  the right tool card through the call id;
* :func:`activate_emitter` / :func:`emit_live` -- a per-call sink any tool can
  push progress into, plus a ``sys.stdout``/``sys.stderr`` proxy so a tool that
  simply ``print``s gets a live feed without touching the WebUI.

Nothing here knows about a specific plugin's translations: the caller passes
the wording (``cap_notice``) it wants shown when the live feed is capped.
"""

from __future__ import annotations

import codecs
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from contextvars import ContextVar
from typing import Callable, Optional

from src.tools import current_call_id

# How much output is mirrored to the UI. A runaway process (``yes``, a build
# spewing thousands of lines) must not flood the socket or the browser; the
# tool *result* still carries everything, the live view just stops at the cap.
LIVE_LIMIT = 200_000

# Coalescing window for live chunks: ~12 updates a second is comfortably live
# while keeping one emit per token of output from becoming a per-line socket
# round trip.
FLUSH_INTERVAL = 0.08
FLUSH_CHARS = 1200

# Emitter of the tool call running on this thread. ``ToolRegistry`` installs it
# for any tool whose schema declares ``live_output`` and whose call opted in;
# tools can then push progress with :func:`emit_live` without knowing about the
# hook bus or the frontend.
_CURRENT_EMITTER: ContextVar[Optional[Callable[[str], None]]] = ContextVar(
    "tool_live_emitter", default=None)


def coerce_bool(value) -> bool:
    """Read a model-supplied flag.

    Models occasionally send ``"false"`` as a string; a plain ``bool()`` would
    turn that into ``True`` and silently switch a bounded run into an
    unbounded one.
    """
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "y", "on")
    return bool(value)


def kill_process_tree(proc: subprocess.Popen) -> None:
    """Terminate a child process and everything it spawned.

    The child is started in its own session (POSIX), so signalling the group
    reaches grandchildren too: killing only the ``sh`` wrapper would leave the
    real command (``python train.py``, ``ffmpeg``, ...) running. Called from the
    thread that handles ``/stop``, hence the bounded grace period.
    """
    if proc.poll() is not None:
        return
    if os.name == "nt":
        # ``terminate`` only kills the shell; ``taskkill /T`` takes the tree.
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=5,
            )
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        return
    try:
        pgid = os.getpgid(proc.pid)
    except Exception:
        pgid = None
    try:
        if pgid is not None:
            os.killpg(pgid, signal.SIGTERM)
        else:
            proc.terminate()
    except ProcessLookupError:
        return
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    # Give the group a brief moment to exit cleanly, then make sure nothing in
    # it survives (a child that ignores SIGTERM must not outlive ``/stop``).
    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline and proc.poll() is None:
        time.sleep(0.02)
    try:
        if pgid is not None:
            os.killpg(pgid, signal.SIGKILL)
        else:
            proc.kill()
    except ProcessLookupError:
        pass
    except Exception:
        pass


def communicate(proc: subprocess.Popen, timeout: int, cancel):
    """Wait for ``proc``, polling for cancellation and the timeout.

    ``communicate`` may be retried after ``TimeoutExpired`` without losing
    output, so short polls keep ``/stop`` responsive even for tools that do
    not register a killer (an externally set abort event is noticed here too).
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            stdout, stderr = proc.communicate(timeout=0.25)
            return stdout or "", stderr or "", False
        except subprocess.TimeoutExpired:
            pass
        if cancel is not None and cancel.is_set():
            kill_process_tree(proc)
            return drain(proc) + (False,)
        if time.monotonic() >= deadline:
            kill_process_tree(proc)
            return drain(proc) + (True,)


def drain(proc: subprocess.Popen):
    """Collect whatever a killed process wrote before it died."""
    try:
        stdout, stderr = proc.communicate(timeout=5)
        return stdout or "", stderr or ""
    except subprocess.TimeoutExpired:
        return "", ""
    except Exception:
        return "", ""


def pump(stream, kind: str, out: "queue.Queue") -> None:
    """Forward one pipe's output to ``out`` until EOF.

    Reads go through the *binary* buffer: ``TextIOWrapper.read(n)`` blocks until
    it has ``n`` characters or EOF, which would turn a live feed into a
    post-mortem dump. ``BufferedReader.read1`` returns as soon as any bytes are
    available -- so a progress line written without a trailing newline
    (``ffmpeg``, ``curl``, a spinner) shows up immediately. Decoding is
    incremental, so a multi-byte character split across two reads survives.
    ``None`` marks the end of this pipe.
    """
    encoding = getattr(stream, "encoding", None) or "utf-8"
    decoder = codecs.getincrementaldecoder(encoding)("replace")
    raw = getattr(stream, "buffer", stream)

    def decode(data: bytes, final: bool = False) -> str:
        try:
            return decoder.decode(data, final)
        except (LookupError, UnicodeError):
            return data.decode("utf-8", "replace")

    try:
        while True:
            data = raw.read1(4096) if hasattr(raw, "read1") else raw.read(1)
            if not data:
                break
            text = decode(data)
            if text:
                out.put((kind, text))
        tail = decode(b"", final=True)
        if tail:
            out.put((kind, tail))
    except Exception:
        pass
    finally:
        out.put((kind, None))


def make_emitter(hooks, name: str) -> Optional[Callable[[str], None]]:
    """Callback that forwards a chunk to the frontend, or ``None``.

    ``name`` is the tool the chunk belongs to (the UI keys its preview off it).
    Nothing subscribes in the CLI/TUI, so the process then pays nothing for
    live mode beyond the buffered pipes.
    """
    if hooks is None or not hooks.has("tool:live_output"):
        return None
    call_id = current_call_id() or ""

    def emit(text: str) -> None:
        hooks.emit("tool:live_output", call_id=call_id, name=name, text=text)

    return emit


def capped_emitter(emit: Optional[Callable[[str], None]], *,
                   limit: int = LIVE_LIMIT,
                   cap_notice: Optional[str] = None,
                   ) -> Optional[Callable[[str], None]]:
    """Wrap ``emit`` so one call cannot flood the socket.

    ``communicate_live`` already coalesces and caps child-process output; this
    is for the generic path (a tool printing progress itself). The tool's
    *result* is never touched, only the mirror shown while it runs.
    """
    if emit is None:
        return None
    sent = 0
    capped = False

    def push(text: str) -> None:
        nonlocal sent, capped
        if not text or capped:
            return
        if limit <= 0:
            sent += len(text)
            emit(text)
            return
        room = limit - sent
        if room <= 0:
            capped = True
            if cap_notice:
                emit("\n" + cap_notice)
            return
        if len(text) > room:
            text = text[:room]
        sent += len(text)
        emit(text)
        if sent >= limit:
            capped = True
            if cap_notice:
                emit("\n" + cap_notice)

    return push


def activate_emitter(emit: Callable[[str], None]):
    """Make ``emit`` the live sink for this thread until :func:`reset_emitter`."""
    return _CURRENT_EMITTER.set(emit)


def reset_emitter(token) -> None:
    _CURRENT_EMITTER.reset(token)


def current_emitter() -> Optional[Callable[[str], None]]:
    """Emitter installed by the tool registry for this call, if any."""
    return _CURRENT_EMITTER.get()


def emit_live(text: str) -> None:
    """Push ``text`` to the frontend if the current tool call is live.

    A no-op in the CLI/TUI (no listener) and for tools that did not opt in, so
    a handler can always call it without guards.
    """
    emit = _CURRENT_EMITTER.get()
    if emit is None or not text:
        return
    try:
        emit(text)
    except Exception:
        # A broken frontend connection must not abort the tool itself.
        pass


class _LiveStream:
    """``sys.stdout``/``sys.stderr`` proxy for the generic live path.

    Writes made by the thread running a live tool are mirrored to the frontend;
    every other thread (and every call that did not opt in) falls through to
    the original stream. A plain attribute swap would be global, but the
    ContextVar check happens per write, so concurrent turns stay isolated.
    """

    def __init__(self, fallback, kind: str):
        self._fallback = fallback
        self._kind = kind

    def write(self, text):  # noqa: D401 - file-like protocol
        if text:
            emit = _CURRENT_EMITTER.get()
            if emit is not None:
                try:
                    emit(text)
                except Exception:
                    pass
                return len(text)
        return self._fallback.write(text)

    def flush(self):
        if _CURRENT_EMITTER.get() is None:
            flush = getattr(self._fallback, "flush", None)
            if callable(flush):
                flush()

    def __getattr__(self, name):
        return getattr(self._fallback, name)


_STREAM_LOCK = threading.Lock()


def install_stream_capture() -> None:
    """Route this process's ``print`` through the live sink while one is active.

    Installed lazily (only when a live call actually has a listener) and kept
    in place: the proxy is transparent when no emitter is bound, so the cost
    for ordinary runs is one ContextVar lookup per write.
    """
    with _STREAM_LOCK:
        if not isinstance(sys.stdout, _LiveStream):
            sys.stdout = _LiveStream(sys.stdout, "stdout")
        if not isinstance(sys.stderr, _LiveStream):
            sys.stderr = _LiveStream(sys.stderr, "stderr")


def communicate_live(proc: subprocess.Popen, cancel,
                     emit: Optional[Callable[[str], None]], *,
                     limit: int = LIVE_LIMIT,
                     flush_interval: float = FLUSH_INTERVAL,
                     flush_chars: int = FLUSH_CHARS,
                     cap_notice: Optional[str] = None):
    """Wait for ``proc`` with no deadline, pushing output as it arrives.

    Returns ``(stdout, stderr, interrupted)``. Two reader threads pump the
    pipes into a queue so this loop keeps polling the turn's cancel token even
    while the process is silent -- ``/stop`` therefore works exactly as it does
    for a timed run, just without a clock deciding when to give up.
    """
    events: "queue.Queue" = queue.Queue()
    readers = [
        threading.Thread(target=pump, args=(proc.stdout, "stdout", events),
                         daemon=True),
        threading.Thread(target=pump, args=(proc.stderr, "stderr", events),
                         daemon=True),
    ]
    for reader in readers:
        reader.start()

    output = {"stdout": [], "stderr": []}
    open_pipes = 2
    pending = ""
    sent = 0
    capped = False
    last_flush = time.monotonic()
    deadline = None

    def push(text: str) -> None:
        """Emit ``text`` to the UI, honouring the live budget."""
        nonlocal sent, capped
        if emit is None or not text or capped:
            return
        # ``limit <= 0`` means "no cap" — everything is forwarded.
        if limit <= 0:
            sent += len(text)
            emit(text)
            return
        room = limit - sent
        if room <= 0:
            capped = True
            emit("\n" + (cap_notice or ""))
            return
        if len(text) > room:
            text = text[:room]
        sent += len(text)
        emit(text)
        if sent >= limit:
            capped = True
            emit("\n" + (cap_notice or ""))

    while open_pipes > 0 or not events.empty():
        try:
            kind, chunk = events.get(timeout=0.1)
        except queue.Empty:
            kind, chunk = None, None
        if kind is not None:
            if chunk is None:
                open_pipes -= 1
            else:
                output[kind].append(chunk)
                pending += chunk
        now = time.monotonic()
        if pending and (len(pending) >= flush_chars
                        or now - last_flush >= flush_interval):
            push(pending)
            pending = ""
            last_flush = now
        if deadline is None:
            if cancel is not None and cancel.is_set():
                # The registered killer already SIGTERMed the group; give the
                # pipes a bounded moment to deliver what was written, then stop
                # reading even if a grandchild still holds them open.
                deadline = time.monotonic() + 5.0
            elif open_pipes > 0 and proc.poll() is not None:
                deadline = time.monotonic() + 5.0
        elif now >= deadline:
            break
    push(pending)
    for reader, stream in zip(readers, (proc.stdout, proc.stderr)):
        reader.join(timeout=1.0)
        if not reader.is_alive():
            # Nobody else owns these wrappers now; leaving them to the garbage
            # collector leaks a file descriptor per live run.
            try:
                stream.close()
            except Exception:
                pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass
    interrupted = cancel is not None and cancel.is_set()
    return "".join(output["stdout"]), "".join(output["stderr"]), interrupted
