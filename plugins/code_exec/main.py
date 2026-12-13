from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("code_exec")

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from src import interaction, live_exec
from src.tools import ToolDef
from src.plugin import Plugin, PluginContext
from src.workspace import current_workspace

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
# Absolute: the workspace cwd must not move where generated scripts are stored.
_CODE_DIR = _PROJECT_ROOT / "data" / "code_exec"

# Hook manager of the running process, filled by ``CodeExecPlugin.on_load``. The
# handler is a plain function, so the manager arrives through this module slot.
_HOOKS = None


def _prepare_code_file(code: str, continue_previous: bool = False):
    """Save ``code`` to a new file, or append it to the most recent one.

    Returns ``(path, is_appended, previous_size)``.
    """
    _CODE_DIR.mkdir(parents=True, exist_ok=True)
    if continue_previous:
        existing = sorted(
            _CODE_DIR.glob("generated_*.py"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if existing:
            path = existing[0]
            previous_size = path.stat().st_size
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n\n")
                f.write(code)
            return str(path), True, previous_size
    ts = time.strftime("%Y%m%d_%H%M%S")
    n = 0
    while True:
        suffix = f"_{n}" if n else ""
        path = _CODE_DIR / f"generated_{ts}{suffix}.py"
        if not path.exists():
            break
        n += 1
    path.write_text(code, encoding="utf-8")
    return str(path), False, 0


def _live_emitter():
    """Callback that forwards a chunk to the frontend, or ``None``."""
    return live_exec.make_emitter(_HOOKS, "execute_python_code")


def _spawn(save_path: str, cwd: str) -> subprocess.Popen:
    kwargs = dict(
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=cwd,
        # Script output is not necessarily valid UTF-8 (printing bytes, a
        # library dumping a stray buffer); replacing beats a crashed run.
        errors="replace",
        stdin=subprocess.DEVNULL,
    )
    if os.name != "nt":
        # Own process group, so ``/stop`` can take down the interpreters this
        # script may have spawned, not just the one CPython process.
        kwargs["start_new_session"] = True
    # ``-u``: a pipe is not a tty, so CPython would block-buffer stdout and the
    # live feed would only arrive as one dump at exit -- exactly what live mode
    # exists to avoid.
    return subprocess.Popen([sys.executable, "-u", save_path], **kwargs)


def execute_python_code(code: str, timeout: int = 30,
                        live_output: bool = False,
                        continue_previous: bool = False) -> str:
    """Run ``code`` in the session workspace with a fresh interpreter.

    ``live_output`` trades the timeout for a live feed: the script runs until it
    exits (``/stop`` still kills it), its stdout/stderr are pushed to the
    frontend while it runs, and the complete text becomes the tool result. Long
    jobs -- training, crawling, batch processing -- must use it, otherwise they
    are killed by ``timeout`` and the model only sees "代码执行超时".

    ``continue_previous`` appends the new code to the most recently created
    generated script instead of starting a new file. Use it when building a
    script in stages (imports → helpers → main logic) so everything ends up in
    one runnable file.
    """
    save_path, appended, previous_size = _prepare_code_file(
        code, live_exec.coerce_bool(continue_previous))
    live = live_exec.coerce_bool(live_output)
    proc = None
    try:
        # Generated scripts run inside the session workspace.
        cwd = current_workspace()
        timeout = max(1, int(timeout or 30))
        # ``/stop`` cancels the turn from another thread; the token lets this
        # blocking tool be interrupted instead of running to completion.
        cancel = interaction.current_cancel()
        proc = _spawn(save_path, cwd)
        killer = lambda: live_exec.kill_process_tree(proc)
        if cancel is not None:
            cancel.register_killer(killer)
        started = time.monotonic()
        try:
            if live:
                # No deadline: the script decides when it is done. The turn
                # stays on this tool call (there is nowhere else for the output
                # to go), but the user watches it progress instead of staring
                # at "Running...". Cancellation still ends the process group.
                stdout, stderr, _ = live_exec.communicate_live(
                    proc, cancel, _live_emitter(),
                    cap_notice=_i18n_t(
                        "code_exec_0d2a057170",
                        "…[实时输出过长，后续内容不再实时显示，完整输出见代码结束后的结果]"))
                timed_out = False
            else:
                stdout, stderr, timed_out = live_exec.communicate(
                    proc, timeout, cancel)
        finally:
            if cancel is not None:
                cancel.unregister_killer(killer)

        # A stop requested before the process even started: ``register_killer``
        # already killed it, but the script still launched -- report it as
        # cancelled rather than as an empty successful run.
        cancelled = cancel is not None and cancel.is_set()
        base = {
            "stdout": stdout, "stderr": stderr,
            "return_code": proc.returncode, "success": proc.returncode == 0,
            "saved_to": save_path, "cwd": cwd,
            "appended": appended,
        }
        if appended:
            base["previous_size"] = previous_size
        if live:
            # Tells the model (and a human reading the transcript) which run was
            # the unbounded one, and how long it took.
            base["live_output"] = True
            base["duration_s"] = round(time.monotonic() - started, 2)
        if cancelled:
            base.update({
                "success": False, "canceled": True,
                "error": _i18n_t("code_exec_82538993cb", "代码执行已被 /stop 终止"),
            })
            return json.dumps(base, ensure_ascii=False)
        if timed_out:
            base.update({
                "success": False,
                "error": _i18n_t("code_exec_a511392362", "代码执行超时 ({0}s)", (timeout)),
            })
            return json.dumps(base, ensure_ascii=False)
        return json.dumps(base, ensure_ascii=False)
    except KeyboardInterrupt:
        # The child runs in its own session, so the terminal's Ctrl+C does not
        # reach it. Take the whole tree down before letting the interrupt
        # propagate, otherwise a long script would keep running detached.
        if proc is not None:
            live_exec.kill_process_tree(proc)
        raise
    except Exception as e:
        return json.dumps({
            "error": str(e), "success": False, "saved_to": save_path,
        }, ensure_ascii=False)


def pip_install(package_name: str) -> str:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", package_name],
            capture_output=True, text=True, timeout=120,
        )
        return json.dumps({
            "stdout": result.stdout, "stderr": result.stderr,
            "return_code": result.returncode, "success": result.returncode == 0,
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"error": str(e), "success": False}, ensure_ascii=False)


class CodeExecPlugin(Plugin):
    name = "code_exec"
    description = _i18n_t("code_exec_c026333f6f", "Python 代码执行与 pip 安装工具")

    def on_load(self, ctx: PluginContext):
        # The handler is a module-level function (the tool registry calls it
        # with plain keyword arguments), so the hook bus is parked on the module
        # for the live output feed.
        global _HOOKS
        _HOOKS = ctx.hook_manager
        ctx.tool_registry.register(ToolDef(
            name="execute_python_code",
            description=_i18n_t("code_exec_d890a6b7ee", "在隔离环境中执行 Python 代码并返回执行结果，脚本在会话工作区目录下运行。"),
            parameters={
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": _i18n_t("code_exec_255998bef1", "要执行的 Python 代码")},
                    "timeout": {"type": "integer", "description": _i18n_t("code_exec_25c4d6b13d", "执行超时秒数，默认 30；live_output 为 true 时忽略")},
                    "live_output": {"type": "boolean", "description": _i18n_t("code_exec_e6d42c4abe", "是否实时返回输出：设为 true 则不设超时，代码边执行边把 stdout/stderr 推送到界面，进程退出后返回完整结果。训练、爬取、批处理等耗时较长、可能超过 timeout 的脚本应当使用它。")},
                    "continue_previous": {"type": "boolean", "description": _i18n_t("code_exec_5f3e9a1c2b", "是否续写上一段代码：设为 true 则将新代码追加到最近一次生成的脚本末尾，而不是新建文件。适合分多步构建脚本（如先写导入和函数，再写主逻辑）。")},
                },
                "required": ["code"],
            },
            handler=execute_python_code,
        ))
        ctx.tool_registry.register(ToolDef(
            name="pip_install",
            description=_i18n_t("code_exec_d3a3ac31ec", "安装 Python pip 包。"),
            parameters={
                "type": "object",
                "properties": {
                    "package_name": {"type": "string", "description": _i18n_t("code_exec_3a04df3652", "要安装的 pip 包名")},
                },
                "required": ["package_name"],
            },
            handler=pip_install,
        ))
