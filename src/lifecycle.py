"""进程级生命周期控制：重启与退出。

WebUI 的管理面板可以要求当前进程“原地重启”（``os.execv``）或退出。
用 ``exec`` 而不是“启动新进程 + 老进程退出”，有三个好处：

* PID 不变，systemd / tmux / screen / 终端都还能盯着同一个进程，不会把它
  当成崩溃；
* 不会有两个实例同时抢 WebUI / OneBot 端口 —— ``exec`` 会关闭所有
  非继承的文件描述符（Python 3.4+ 的 socket 默认就是非继承的），新镜像
  绑定端口前旧的监听套接字已经释放；
* 原来的 argv 与环境变量原样保留，``--web`` / ``--qq`` 这些启动参数不用
  重新拼。

代价是 ``exec`` 不会执行 ``atexit`` 回调，所以调用方要传一个 ``cleanup``
回调：:func:`cleanup_runtime` 负责拼出常规的退出清理（停止会话任务、
``app:shutdown`` 钩子、卸载插件、停远程宿主），本模块再额外 flush 用量
统计与日志。

Linux / macOS 用 ``os.execv``；Windows 上 ``execv`` 对带控制台的 Python
进程不可靠，改为启动一个替代进程后 ``os._exit``。
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import os
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Union

from .logger import flush as flush_logs
from .logger import get_logger
from .usage import usage_stats

log = get_logger("lifecycle")

#: 本模块被导入的时刻（≈ 进程启动时间）。WebUI 把它当作“重启标记”：
#: 重启后必然是一个不同的值，前端据此判断服务已经回来。
STARTED_AT: float = time.time()

_LOCK = threading.Lock()
_RESTARTING = False
_SHUTTING_DOWN = False
_REASON = ""
_LAST_ERROR: Optional[str] = None

Cleanup = Callable[[], None]
SessionsSource = Union[Iterable[Any], Callable[[], Iterable[Any]], None]


# --------------------------------------------------------------------------- #
# state
# --------------------------------------------------------------------------- #
def state() -> Dict[str, Any]:
    """A JSON-friendly snapshot of the current lifecycle state."""
    now = time.time()
    return {
        "pid": os.getpid(),
        "started": int(STARTED_AT),
        "uptime": max(0, int(now - STARTED_AT)),
        "restarting": _RESTARTING,
        "shutting_down": _SHUTTING_DOWN,
        "reason": _REASON,
        "error": _LAST_ERROR,
    }


def is_busy() -> bool:
    """True while a restart or shutdown has been requested but not finished."""
    return _RESTARTING or _SHUTTING_DOWN


# --------------------------------------------------------------------------- #
# command line
# --------------------------------------------------------------------------- #
def build_restart_argv() -> List[str]:
    """重建启动本进程的命令行（供 ``os.execv`` 使用）。

    ``sys.argv[0]`` 可能是相对路径（``main.py``）；重启前把它转成绝对路径，
    避免将来工作目录变化后找不到入口。从网页触发的重启会补上
    ``--no-browser``，否则新进程会在用户眼前再开一个浏览器标签页。
    """
    raw = [str(item) for item in sys.argv]
    if not raw:
        raw = ["main.py"]

    if getattr(sys, "frozen", False):          # PyInstaller 之类的打包产物
        return [sys.executable, *raw[1:]]

    script = raw[0]
    if script in ("", "-"):
        # 用 `python -` / `python -c` 启动时没有可重放的入口文件，退回到
        # 项目根目录的 main.py（实际部署不会这样启动，但不要让重启静默失败）。
        fallback = os.path.abspath("main.py")
        script = fallback if os.path.exists(fallback) else script
    if not os.path.isabs(script):
        candidate = os.path.abspath(script)
        if os.path.exists(candidate):
            script = candidate

    args = [script, *raw[1:]]
    if "--web" in args and "--no-browser" not in args:
        args.append("--no-browser")
    return [sys.executable, *args]


# --------------------------------------------------------------------------- #
# cleanup helper
# --------------------------------------------------------------------------- #
def _resolve_sessions(source: SessionsSource) -> List[Any]:
    if source is None:
        return []
    try:
        items = source() if callable(source) else source
        return list(items or ())
    except Exception:
        log.exception(_i18n_t("lifecycle_8f1b758f3a", "读取会话列表失败"))
        return []


def cleanup_runtime(
    *,
    hooks: Any = None,
    plugins: Any = None,
    sessions: SessionsSource = None,
    extra: Optional[Cleanup] = None,
) -> Cleanup:
    """拼出“正常退出时该做的事”，返回一个可传给重启 / 关闭的回调。

    Args:
        hooks: ``HookManager``；会触发 ``app:shutdown``（QQ 适配器、长期记忆
            等插件在这里收尾）。
        plugins: ``PluginManager``；会 ``unload_all()``。
        sessions: 会话的迭代器，或返回迭代器的函数；每个会话的
            ``request_stop()`` 会杀掉工具子进程。
        extra: 额外的清理动作，最后执行。
    """

    def cleanup() -> None:
        for session in _resolve_sessions(sessions):
            stopper = getattr(session, "request_stop", None)
            if not callable(stopper):
                continue
            try:
                stopper()
            except Exception:
                log.exception(
                    _i18n_t("lifecycle_7ad05b9086", "停止会话任务失败: %s"), getattr(session, "umo", "?"))

        if hooks is not None:
            try:
                hooks.emit("app:shutdown")
            except Exception:
                log.exception(_i18n_t("lifecycle_6f8fb13caf", "触发 app:shutdown 失败"))

        if plugins is not None:
            try:
                plugins.unload_all()
            except Exception:
                log.exception(_i18n_t("lifecycle_ada081cb9b", "卸载插件失败"))

        try:
            from .remote import get_remote_manager

            manager = get_remote_manager()
            if manager is not None:
                manager.stop()
        except Exception:
            log.debug(_i18n_t("lifecycle_1f07be1a22", "停止远程插件管理器失败"), exc_info=True)

        if extra is not None:
            try:
                extra()
            except Exception:
                log.exception(_i18n_t("lifecycle_b8826ff638", "退出前的额外清理失败"))

    return cleanup


# --------------------------------------------------------------------------- #
# workers
# --------------------------------------------------------------------------- #
def _run_cleanup(cleanup: Optional[Cleanup], timeout: float) -> None:
    """Run ``cleanup`` in a helper thread, never blocking longer than ``timeout``.

    第三方插件（尤其是长期记忆整理）可能在退出时访问网络；重启不该因此
    永远卡住，所以超时后记录一条警告直接继续。
    """
    if cleanup is None:
        return
    done = threading.Event()

    def runner() -> None:
        try:
            cleanup()
        except Exception:
            log.exception(_i18n_t("lifecycle_3969e391f6", "退出前清理失败（继续执行）"))
        finally:
            done.set()

    thread = threading.Thread(target=runner, name="chiyuki-cleanup", daemon=True)
    thread.start()
    if not done.wait(max(0.0, float(timeout))):
        log.warning(_i18n_t("lifecycle_dee53b5e25", "退出前清理超过 %.0f 秒，跳过剩余步骤继续"), timeout)


def _drain_state() -> None:
    """把内存里的待写数据落盘（``exec`` 之后 atexit 不会再执行）。"""
    try:
        usage_stats.flush()
    except Exception:
        log.exception(_i18n_t("lifecycle_ca760c2140", "写入用量统计失败"))
    try:
        flush_logs()
    except Exception:
        log.exception(_i18n_t("lifecycle_2223fd1981", "刷新日志失败"))


def _restart_worker(cleanup: Optional[Cleanup], delay: float,
                    cleanup_timeout: float) -> None:
    global _RESTARTING, _REASON, _LAST_ERROR
    time.sleep(max(0.0, delay))
    _run_cleanup(cleanup, cleanup_timeout)

    argv = build_restart_argv()
    log.info(_i18n_t("lifecycle_7183af7865", "正在重启进程: %s"), " ".join(argv))
    _drain_state()

    try:
        if os.name == "nt":
            # Windows 下 os.execv 对交互式 Python 进程并不可靠：新进程继承
            # 不了控制台句柄时会把终端弄坏。直接拉起替代进程后退出。
            subprocess.Popen(argv)
            os._exit(0)
        os.execv(argv[0], argv)          # 成功时不会返回
    except Exception as exc:                                  # noqa: BLE001
        _LAST_ERROR = str(exc)
        log.exception(_i18n_t("lifecycle_f8e260acfa", "重启失败，程序继续运行（部分插件可能已被停止）"))
        with _LOCK:
            _RESTARTING = False
            _REASON = ""


def _shutdown_worker(cleanup: Optional[Cleanup], delay: float,
                     cleanup_timeout: float, reason: str) -> None:
    time.sleep(max(0.0, delay))
    _run_cleanup(cleanup, cleanup_timeout)
    log.info(_i18n_t("lifecycle_5129b65bc1", "收到关闭请求，进程即将退出%s"), f"（{reason}）" if reason else "")
    _drain_state()
    os._exit(0)


# --------------------------------------------------------------------------- #
# public requests
# --------------------------------------------------------------------------- #
def request_restart(
    cleanup: Optional[Cleanup] = None,
    *,
    delay: float = 1.2,
    cleanup_timeout: float = 20.0,
    reason: str = "",
) -> bool:
    """重启当前进程（后台线程执行）。

    Returns:
        ``True`` 表示请求已接受；``False`` 表示已有重启 / 关闭正在进行。
    """
    global _RESTARTING, _REASON, _LAST_ERROR
    with _LOCK:
        if _RESTARTING or _SHUTTING_DOWN:
            return False
        _RESTARTING = True
        _REASON = reason
        _LAST_ERROR = None

    threading.Thread(
        target=_restart_worker,
        args=(cleanup, delay, cleanup_timeout),
        name="chiyuki-restart",
        daemon=True,
    ).start()
    log.info(_i18n_t("lifecycle_79ff567cfa", "收到重启请求%s"), f"（{reason}）" if reason else "")
    return True


def request_shutdown(
    cleanup: Optional[Cleanup] = None,
    *,
    delay: float = 1.2,
    cleanup_timeout: float = 20.0,
    reason: str = "",
) -> bool:
    """停止当前进程（后台线程执行，不返回给调用方之外的人）。"""
    global _SHUTTING_DOWN, _REASON
    with _LOCK:
        if _RESTARTING or _SHUTTING_DOWN:
            return False
        _SHUTTING_DOWN = True
        _REASON = reason

    threading.Thread(
        target=_shutdown_worker,
        args=(cleanup, delay, cleanup_timeout, reason),
        name="chiyuki-shutdown",
        daemon=True,
    ).start()
    log.info(_i18n_t("lifecycle_e0255bea0e", "收到关闭请求%s"), f"（{reason}）" if reason else "")
    return True
