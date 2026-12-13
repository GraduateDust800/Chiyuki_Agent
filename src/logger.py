"""Global logging built on `loguru`.

All diagnostics in the project go through this module so every log line has
the same format, timestamp and destination. Each call site binds a tag (usually
the plugin name) which is shown in the ``name`` column of loguru's default
format.

Typical use::

    from src.logger import get_logger

    log = get_logger("qq_adapter")
    log.info("started")
    log.debug("raw event: %s", payload)          # only when --debug
    log.warning("no backend configured")
    log.exception("request failed")              # includes the traceback

``log.debug`` is a no-op unless :func:`enable_debug` was called (``main.py``
does this when ``--debug`` is passed). Callers may force a single line with
``log.debug(..., force=True)``.

The ``CHIYUKI_DEBUG`` environment variable (``1`` / ``true``) also turns debug
on, which is handy for subprocesses or the web server.

落盘策略（一次运行 = 一个文件 = 归档包里的一个成员）:

* 启动时永远从空的 ``logs/latest.log`` 开始写。上一次运行残留的内容（例如被
  ``kill -9`` 打断）会先被归档，不会被悄悄覆盖掉。
* 正常退出时把本次运行的 ``latest.log`` 追加进 ``logs/archive/app_<日期>.zip``，
  同一天多次启动的日志都进同一个压缩包，包内每个成员就是一次运行。
* 归档保留 10 天；旧版本的 ``logs/app_YYYY-MM-DD*.log(.zip)`` 会在启动时被自动
  收进归档，不再散落在 ``logs/`` 里。

因为文件在启动时被截断，它的大小天然有上限（等于一次运行的日志量），所以不需要
再按时间/大小切分。异常退出没有走到归档逻辑时，下次启动会补做归档。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import atexit
import os
import re
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Iterable, Optional

from loguru import logger as _loguru

# 日志默认写在项目根目录下的 logs/，与启动时的工作目录无关。
# 可用 ``CHIYUKI_LOG_DIR`` 改目录、``CHIYUKI_LOG_FILE=0`` 关闭文件日志。
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_LOG_DIR = Path(
    os.environ.get("CHIYUKI_LOG_DIR") or (_PROJECT_ROOT / "logs")
).expanduser()

_DEFAULT_FILE_NAME = "latest.log"     # 当前这次运行写的文件，每次启动清空
_ARCHIVE_DIR_NAME = "archive"         # archive/app_YYYY-MM-DD.zip
_ARCHIVE_STEM = "app"
_MEMBER_SUFFIX = ".log"
_RETENTION_SECONDS = 10 * 24 * 3600   # 归档保留 10 天
# 旧格式（app_YYYY-MM-DD*.log）至少空闲这么久才迁移，避免抢正在写的文件。
_LEGACY_MIN_AGE = 60
_DAY_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")

_LOG_FILE_ENABLED = str(os.environ.get("CHIYUKI_LOG_FILE", "")).strip().lower() not in (
    "0", "false", "off", "no")

_DEBUG = False
# 当前日志文件路径；None 表示不写文件。
_LOG_FILE: Optional[str] = (
    str(_LOG_DIR / _DEFAULT_FILE_NAME) if _LOG_FILE_ENABLED else None)
_STDERR_ID: Optional[int] = None
_FILE_ID: Optional[int] = None

# 本次运行的状态：正在写的文件、启动时间、启动日期（决定归档进哪个包）。
_session_file: Optional[str] = None
_session_start: Optional[float] = None
_session_day: Optional[str] = None
# True 表示 ``latest.log`` 是本次运行创建的，退出时才由我们归档并删除。
# 脚本/测试导入本模块时会自动装 handler；如果那个文件正被另一个进程（真正
# 在跑的主程序）写入，我们只能跟着追加，绝不能把它归档走 —— 否则主程序的
# 文件描述符会指向已被删除的 inode，日志从此全部丢失。
_session_owned = False
_shutdown_done = False


def _env_debug() -> bool:
    return str(os.environ.get("CHIYUKI_DEBUG", "")).strip().lower() in (
        "1", "true", "yes", "on", "debug")


def _append_requested() -> bool:
    """``CHIYUKI_LOG_APPEND=1`` 时不清空上一次运行的日志（调试用）。"""
    return str(os.environ.get("CHIYUKI_LOG_APPEND", "")).strip().lower() in (
        "1", "true", "yes", "on")


def _patch_record(record: dict) -> None:
    """Use the bound tag as the logger name (keeps loguru's default layout)."""
    tag = record["extra"].get("tag")
    if tag:
        record["name"] = str(tag)


# --------------------------------------------------------------------------- #
# 归档
# --------------------------------------------------------------------------- #
def _archive_dir(log_dir: Optional[Path] = None) -> Path:
    return (log_dir or Path(_LOG_FILE or _LOG_DIR / _DEFAULT_FILE_NAME).parent
            ) / _ARCHIVE_DIR_NAME


def _day_of(path: Path) -> str:
    """文件名里的日期，取不到就用 mtime —— 决定归档进哪个压缩包。"""
    match = _DAY_RE.search(path.name)
    if match:
        return match.group(1)
    try:
        return time.strftime("%Y-%m-%d", time.localtime(path.stat().st_mtime))
    except OSError:
        return time.strftime("%Y-%m-%d")


def _unique_member(names: Iterable[str], base: str) -> str:
    """同一天里可能启动多次，成员名撞了就加 -1、-2。"""
    taken = set(names)
    if base not in taken:
        return base
    stem = base[:-len(_MEMBER_SUFFIX)] if base.endswith(_MEMBER_SUFFIX) else base
    index = 1
    while f"{stem}-{index}{_MEMBER_SUFFIX}" in taken:
        index += 1
    return f"{stem}-{index}{_MEMBER_SUFFIX}"


def _zip_path(day: str, log_dir: Optional[Path] = None) -> Path:
    return _archive_dir(log_dir) / f"{_ARCHIVE_STEM}_{day}.zip"


def _append_member(zip_path: Path, source: Path, stamp: float) -> None:
    """把 source 作为一个成员追加进 zip（已存在的包不会被覆盖）。"""
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    member = f"{_ARCHIVE_STEM}_{time.strftime('%Y-%m-%d_%H-%M-%S', time.localtime(stamp))}"
    with zipfile.ZipFile(zip_path, "a", compression=zipfile.ZIP_DEFLATED) as bundle:
        name = _unique_member(bundle.namelist(), member + _MEMBER_SUFFIX)
        bundle.write(source, arcname=name)


def _archive(path: str, day: Optional[str] = None,
             started: Optional[float] = None) -> bool:
    """把 ``path`` 收进当天压缩包并删除原文件，成功返回 True。

    空文件直接当成功（没什么可归档的）。
    """
    source = Path(path)
    try:
        stat = source.stat()
    except OSError:
        return True
    if not source.is_file() or stat.st_size == 0:
        return True
    target = _zip_path(day or _day_of(source), source.parent)
    try:
        _append_member(target, source, started or stat.st_mtime)
    except Exception as exc:                                  # noqa: BLE001
        _loguru.bind(tag="logger").warning(_i18n_t("logger_5472d9105b", "日志归档失败 {}: {}"), source, exc)
        return False
    try:
        source.unlink()
    except OSError as exc:
        _loguru.bind(tag="logger").warning(_i18n_t("logger_faf4a198d1", "归档后无法删除 {}: {}"), source, exc)
    return True


def _legacy_files(log_dir: Path) -> list[Path]:
    """旧版本（按天分文件 + 每分钟 zip）遗留的日志。"""
    files: list[Path] = []
    try:
        for pattern in ("app_*.log", "app_*.log.zip", "app_*.zip"):
            files.extend(log_dir.glob(pattern))
    except OSError:
        return []
    return sorted({p for p in files if p.is_file()})


def _migrate_legacy(log_dir: Path) -> None:
    """把旧格式日志收进 ``archive/``，让 logs/ 只剩 latest.log。

    仅处理已经"凉"了至少 ``_LEGACY_MIN_AGE`` 秒的文件，避免和仍在使用旧代码
    的进程抢文件。
    """
    now = time.time()
    for path in _legacy_files(log_dir):
        try:
            stat = path.stat()
        except OSError:
            continue
        # 旧格式的 .zip 是 rotation 产出的完整文件，写完就不会再变；
        # 只有直接追加的 .log 需要等它"凉"下来，以免抢正在写的文件。
        if stat.st_size == 0:
            continue
        if path.suffix != ".zip" and now - stat.st_mtime < _LEGACY_MIN_AGE:
            continue
        day = _day_of(path)
        target = _zip_path(day, log_dir)
        ok = False
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(target, "a",
                                 compression=zipfile.ZIP_DEFLATED) as bundle:
                names = bundle.namelist()
                if path.suffix == ".zip":
                    # 旧代码 rotation 出来的包：把里面每个成员原样搬进去。
                    with zipfile.ZipFile(path) as old:
                        for info in old.infolist():
                            if info.is_dir():
                                continue
                            data = old.read(info.filename)
                            name = _unique_member(names + bundle.namelist(),
                                                  Path(info.filename).name)
                            bundle.writestr(name, data)
                else:
                    bundle.write(path, arcname=_unique_member(names, path.name))
            ok = True
        except Exception as exc:                              # noqa: BLE001
            _loguru.bind(tag="logger").warning(_i18n_t("logger_7aa11e3f4b", "旧日志迁移失败 {}: {}"), path, exc)
        if ok:
            try:
                path.unlink()
            except OSError:
                pass


def _prune_archives(log_dir: Path) -> None:
    """删掉超过保留期的归档包（按文件名里的日期判断）。"""
    cutoff_day = time.strftime(
        "%Y-%m-%d", time.localtime(time.time() - _RETENTION_SECONDS))
    for path in _archive_dir(log_dir).glob("*.zip"):
        day = _DAY_RE.search(path.name)
        try:
            if day:
                if day.group(1) < cutoff_day:
                    path.unlink()
            elif path.stat().st_mtime < time.time() - _RETENTION_SECONDS:
                path.unlink()
        except (OSError, ValueError):
            pass


def get_archive_dir() -> str:
    """返回归档目录（``logs/archive``）。"""
    return str(_archive_dir(Path(_LOG_FILE).parent if _LOG_FILE else _LOG_DIR))


# --------------------------------------------------------------------------- #
# handlers
# --------------------------------------------------------------------------- #
def _remove_handlers() -> None:
    global _STDERR_ID, _FILE_ID
    for handler_id in (_STDERR_ID, _FILE_ID):
        if handler_id is not None:
            try:
                _loguru.remove(handler_id)
            except ValueError:
                pass
    _STDERR_ID = None
    _FILE_ID = None


def _remove_file_handler() -> None:
    global _FILE_ID
    if _FILE_ID is not None:
        try:
            _loguru.remove(_FILE_ID)
        except ValueError:
            pass
        _FILE_ID = None


def _held_by_other_process(path: Path) -> bool:
    """True when a live process other than us has ``path`` open.

    ``/proc/<pid>/fd`` is the cheapest reliable way to tell "this file is
    currently being written by the running app" from "this is a stale leftover
    from a crashed run". Non-Linux or permission errors degrade to False.
    """
    proc = Path("/proc")
    if not proc.is_dir():
        return False
    try:
        target = str(Path(path).resolve())
    except OSError:
        target = str(path)
    me = os.getpid()
    try:
        entries = list(proc.iterdir())
    except OSError:
        return False
    for entry in entries:
        if not entry.name.isdigit() or int(entry.name) == me:
            continue
        try:
            for fd in (entry / "fd").iterdir():
                try:
                    if os.readlink(fd) == target:
                        return True
                except OSError:
                    continue
        except OSError:
            continue
    return False


def _prepare_session(path: str) -> tuple:
    """启动新一次运行：先归档上次残留，再决定以什么模式打开文件。

    返回 ``(mode, owned)``；``owned`` 为 False 时表示文件属于另一个正在运行
    的进程，本次运行只是搭便车追加，退出时不得归档/删除它。
    """
    log_dir = Path(path).parent
    _migrate_legacy(log_dir)
    try:
        leftover = Path(path).is_file() and Path(path).stat().st_size > 0
    except OSError:
        leftover = False
    if not leftover:
        return "w", True
    if _append_requested():
        return "a", False
    if _held_by_other_process(Path(path)):
        # 主程序正在写这个文件（常见于脚本 import 了本模块）。
        return "a", False
    # 归档失败就退回追加模式，宁可多留一份旧内容也不要丢日志。
    return ("w", True) if _archive(path) else ("a", False)


def _install_handlers() -> None:
    global _STDERR_ID, _FILE_ID, _session_file, _session_start, _session_day
    global _shutdown_done, _session_owned
    if _session_file:
        # 重装 handler 前先把队列里积压的行写完，避免中途 configure() 丢日志。
        try:
            _loguru.complete()
        except Exception:                               # noqa: BLE001
            pass
    _remove_handlers()
    # Sink level stays at DEBUG; the ``Logger`` adapter below is responsible
    # for hiding debug lines unless --debug is active. This keeps ``force=True``
    # working without letting third-party debug noise through.
    _STDERR_ID = _loguru.add(sys.stderr, level="DEBUG")
    if not _LOG_FILE:
        return

    path = str(_LOG_FILE)
    if _session_file != path:
        if _session_file and _session_owned:
            # 运行途中换了目标文件（例如 --log-file）：把之前的先归档掉。
            _archive(_session_file, day=_session_day, started=_session_start)
        mode, owned = _prepare_session(path)
        _session_file = path
        _session_owned = owned
        _session_start = time.time()
        _session_day = time.strftime("%Y-%m-%d", time.localtime(_session_start))
        _shutdown_done = False
    else:
        # 同一次运行里重复调用 configure()（例如中途开 --debug），继续追加。
        mode = "a"

    try:
        _FILE_ID = _loguru.add(
            path,
            level="DEBUG",
            encoding="utf-8",
            mode=mode,
            delay=True,                 # 真正有日志时才创建文件，不产生空文件
            enqueue=True,               # 线程安全，写入不阻塞主程序
            backtrace=False,
            diagnose=False,
        )
        _prune_archives(Path(path).parent)
    except Exception as exc:                                  # noqa: BLE001
        _FILE_ID = None
        _loguru.bind(tag="logger").warning(_i18n_t("logger_4a39666e30", "无法打开日志文件 {}: {}"), path, exc)


def shutdown() -> None:
    """Flush 并归档本次运行的日志，然后关掉文件 sink。

    正常退出时会自动调用（``atexit``）。被 ``kill -9`` 时来不及执行也没关系：
    下次启动会先归档残留的 ``latest.log``。
    """
    global _shutdown_done, _session_file, _session_owned
    if _shutdown_done:
        return
    _shutdown_done = True
    try:
        _loguru.complete()          # enqueue=True：等队列里的行落到磁盘
    except Exception:                                   # noqa: BLE001
        pass
    _remove_file_handler()
    if _session_file and _session_owned:
        _archive(_session_file, day=_session_day, started=_session_start)
    _session_file = None


def flush() -> None:
    """Wait for queued lines to reach their sinks without archiving.

    Used right before :func:`os.execv` on restart: the process image is
    replaced, so ``atexit`` handlers would never run, but the log file should
    still contain everything up to the restart. The *new* process archives the
    leftover ``latest.log`` during its own startup.
    """
    try:
        _loguru.complete()
    except Exception:                                   # noqa: BLE001
        pass


def enable_debug(enabled: bool = True) -> None:
    """Turn verbose (``log.debug``) output on or off globally."""
    global _DEBUG
    _DEBUG = bool(enabled)


def is_debug() -> bool:
    return _DEBUG or _env_debug()


def set_log_file(path: Optional[str]) -> None:
    """Mirror every log line to ``path`` (``None`` disables file logging)."""
    global _LOG_FILE
    _LOG_FILE = path or None
    _install_handlers()


def get_log_file() -> Optional[str]:
    """返回当前日志文件路径（未启用时为 ``None``）。"""
    return _LOG_FILE


def configure(debug: bool = False, log_file: Optional[str] = None) -> None:
    """One-shot setup used by ``main.py``."""
    enable_debug(debug)
    if log_file is not None:
        global _LOG_FILE
        # 不清 _session_file：路径变了由 _install_handlers 负责先归档旧文件。
        _LOG_FILE = log_file or None
    _install_handlers()


def _format_message(message: Any, args: tuple, kwargs: dict) -> str:
    """Render ``%``-style (legacy) or ``{}``-style (loguru) placeholders."""
    text = str(message)
    if args:
        try:
            text = text % args
        except Exception:
            try:
                text = text.format(*args, **kwargs)
            except Exception:
                text = text + " " + " ".join(str(a) for a in args)
    elif kwargs:
        try:
            text = text.format(**kwargs)
        except Exception:
            pass
    # Plugin/i18n strings often carry the old CLI indentation. Drop it for
    # single-line messages; multi-line payloads (prompts, JSON) keep their layout.
    if "\n" not in text:
        text = text.strip()
    return text


def _exception_kwarg(exc_info: Any) -> Any:
    if exc_info is None or exc_info is False:
        return None
    if isinstance(exc_info, BaseException):
        return exc_info
    return True


class Logger:
    """A thin, backwards-compatible wrapper around a tag-bound loguru logger."""

    __slots__ = ("tag", "_logger")

    def __init__(self, tag: str):
        self.tag = str(tag or "app")
        self._logger = _loguru.bind(tag=self.tag)

    def is_debug(self) -> bool:
        return is_debug()

    def _prepare(self, message: Any, args: tuple, kwargs: dict):
        kwargs.pop("force", None)
        exc_info = kwargs.pop("exc_info", None)
        return _format_message(message, args, kwargs), _exception_kwarg(exc_info)

    def _log(self, level: str, message: Any, args: tuple, kwargs: dict) -> None:
        text, exception = self._prepare(message, args, kwargs)
        logger = self._logger.opt(depth=2)
        if exception is not None:
            logger = logger.opt(exception=exception)
        logger.log(level, text)

    def debug(self, message: Any, *args: Any, **kwargs: Any) -> None:
        force = bool(kwargs.get("force", False))
        if not (force or is_debug()):
            return
        self._log("DEBUG", message, args, kwargs)

    def info(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self._log("INFO", message, args, kwargs)

    def success(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self._log("SUCCESS", message, args, kwargs)

    def warning(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self._log("WARNING", message, args, kwargs)

    warn = warning

    def error(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self._log("ERROR", message, args, kwargs)

    def critical(self, message: Any, *args: Any, **kwargs: Any) -> None:
        self._log("CRITICAL", message, args, kwargs)

    def exception(self, message: Any, *args: Any, **kwargs: Any) -> None:
        """Log an error together with the current traceback."""
        text, _ = self._prepare(message, args, kwargs)
        self._logger.opt(depth=1, exception=True).error(text)


_loguru.configure(patcher=_patch_record)
_loguru.remove()
_install_handlers()
atexit.register(shutdown)


def get_logger(tag: str) -> Logger:
    return Logger(tag)


log = get_logger("app")
