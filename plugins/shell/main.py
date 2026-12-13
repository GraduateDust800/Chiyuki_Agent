from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("shell")

import json
import os
import subprocess
import time

from src import interaction, live_exec
from src.tools import ToolDef
from src.plugin import Plugin, PluginContext
from src.workspace import current_workspace

# Hook manager of the running process, filled by ``ShellPlugin.on_load``. The
# handler is a plain function, so the manager arrives through this module slot.
_HOOKS = None

# The generic process plumbing lives in ``src.live_exec`` so ``code_exec`` can
# stream its output with the same code. These aliases keep this module's
# internals readable (and the tests that poke at them honest).
_LIVE_LIMIT = live_exec.LIVE_LIMIT
_kill_process_tree = live_exec.kill_process_tree
_communicate = live_exec.communicate
_drain = live_exec.drain
_pump = live_exec.pump


def _live_emitter():
    """Callback that forwards a chunk to the frontend, or ``None``."""
    return live_exec.make_emitter(_HOOKS, "execute_shell")


def _communicate_live(proc, cancel, emit):
    """Wait for ``proc`` with no deadline, pushing output as it arrives."""
    return live_exec.communicate_live(
        proc, cancel, emit,
        # Read the module attribute at call time: a test (or a future config)
        # may lower the cap without touching the shared default.
        limit=_LIVE_LIMIT,
        cap_notice=_i18n_t("shell_0eb4a30673",
                           "…[实时输出过长，后续内容不再实时显示，完整输出见命令结束后的结果]"),
    )


def execute_shell(command: str, timeout: int = 60,
                  live_output: bool = False) -> str:
    """Run ``command`` in the session workspace.

    ``live_output`` trades the timeout for a live feed: the command runs until
    it exits (``/stop`` still kills it), its output is pushed to the frontend as
    it is produced, and the complete text becomes the tool result. Commands that
    legitimately take minutes -- a system upgrade, a build, a long script -- must
    use it, otherwise they are killed by ``timeout`` and the model only sees
    "命令执行超时".
    """
    proc = None
    try:
        # Run inside the session workspace, not the process working directory.
        cwd = current_workspace()
        timeout = max(1, int(timeout or 60))
        # The model occasionally sends the flag as a string; ``"false"`` must
        # not switch the unbounded mode on.
        live_output = live_exec.coerce_bool(live_output)
        # ``/stop`` cancels the turn from another thread; the token lets this
        # blocking tool be interrupted instead of running to completion.
        cancel = interaction.current_cancel()
        popen_kwargs = dict(
            shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, cwd=cwd,
            # Command output is not necessarily valid UTF-8 (``dmesg``, a tool
            # printing bytes); replacing bad sequences beats a crashed run.
            errors="replace",
            # The command runs in its own session (POSIX), so it must not read
            # the terminal: a background process group would be stopped with
            # SIGTTIN. EOF is the honest answer for an automated tool.
            stdin=subprocess.DEVNULL,
        )
        if os.name != "nt":
            # Own process group, so the whole tree can be signalled.
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(command, **popen_kwargs)
        killer = lambda: _kill_process_tree(proc)
        if cancel is not None:
            cancel.register_killer(killer)
        started = time.monotonic()
        try:
            if live_output:
                # No deadline: the command decides when it is done. The turn
                # stays on this tool call (there is nowhere else for the output
                # to go), but the user watches it progress instead of staring
                # at "Running...". Cancellation is still honoured -- the
                # registered killer ends the process group.
                stdout, stderr, _ = _communicate_live(
                    proc, cancel, _live_emitter())
                timed_out = False
            else:
                stdout, stderr, timed_out = _communicate(proc, timeout, cancel)
        finally:
            if cancel is not None:
                cancel.unregister_killer(killer)

        # A stop requested before the process even started: ``register_killer``
        # already killed it, but the command still launched -- report it as
        # cancelled rather than as a successful empty run.
        cancelled = cancel is not None and cancel.is_set()
        base = {
            "stdout": stdout, "stderr": stderr,
            "return_code": proc.returncode, "cwd": cwd,
        }
        if live_output:
            # Tells the model (and a human reading the transcript) which run
            # was the unbounded one, and how long it took.
            base["live_output"] = True
            base["duration_s"] = round(time.monotonic() - started, 2)
        if cancelled:
            base.update({
                "success": False, "canceled": True,
                "error": _i18n_t("shell_e3b3e9d777", "命令已被 /stop 终止"),
            })
            return json.dumps(base, ensure_ascii=False)
        if timed_out:
            base.update({
                "success": False,
                "error": _i18n_t("shell_542b6b0a0e", "命令执行超时 ({0}s)", (timeout)),
            })
            return json.dumps(base, ensure_ascii=False)
        base["success"] = proc.returncode == 0
        return json.dumps(base, ensure_ascii=False)
    except KeyboardInterrupt:
        # The child runs in its own session, so the terminal's Ctrl+C does not
        # reach it. Take the whole tree down before letting the interrupt
        # propagate, otherwise a long command would keep running detached.
        if proc is not None:
            _kill_process_tree(proc)
        raise
    except subprocess.TimeoutExpired:
        return json.dumps({"error": _i18n_t("shell_542b6b0a0e", "命令执行超时 ({0}s)", (timeout)), "success": False}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": str(e), "success": False}, ensure_ascii=False)


class ShellPlugin(Plugin):
    name = "shell"
    description = _i18n_t("shell_2d1db57cba", "Shell 命令执行")

    def on_load(self, ctx: PluginContext):
        # The handler is a module-level function (the tool registry calls it
        # with plain keyword arguments), so the hook bus is parked on the module
        # for the live output feed.
        global _HOOKS
        _HOOKS = ctx.hook_manager
        ctx.tool_registry.register(ToolDef(
            name="execute_shell",
            description=_i18n_t("shell_295347c83e", "在当前会话的工作区目录执行 Shell 命令并返回结果。"),
            parameters={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": _i18n_t("shell_a15cccd6fe", "要执行的 Shell 命令")},
                    "timeout": {"type": "integer", "description": _i18n_t("shell_65678e626c", "执行超时秒数，默认 60；live_output 为 true 时忽略")},
                    "live_output": {"type": "boolean", "description": _i18n_t("shell_9ced78a176", "是否实时返回输出：设为 true 则不设超时，命令边执行边把 stdout/stderr 推送到界面，进程退出后返回完整结果。编译、安装、下载等耗时较长、可能超过 timeout 的命令应当使用它。")},
                },
                "required": ["command"],
            },
            handler=execute_shell,
        ))
