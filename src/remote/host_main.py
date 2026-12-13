"""Entry point for a standalone plugin host process.

Usage::

    python -m src.remote.host_main --config plugin_host.json
    python -m src.remote.host_main --config plugin_host.json --debug

The process loads the plugins selected in ``plugin_host.json`` and listens on
TCP until interrupted (``Ctrl+C`` / SIGTERM). It is intentionally independent
from ``main.py``: the main bot can restart without disturbing long-running
remote work, and the host can live on a machine that is never rebooted.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import argparse
import json
import os
import signal
import sys
from typing import Optional

from .config import PluginHostConfig
from .server import PluginHostServer

from src.logger import configure as configure_logging, get_logger, shutdown as shutdown_logging

log = get_logger("remote.host_main")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="chiyuki-plugin-host",
        description=_i18n_t("host_main_69ff915d56", "运行独立的插件宿主进程，供主程序通过 TCP 注册远程插件/工具。"),
    )
    parser.add_argument("--config", default="plugin_host.json",
                        help=_i18n_t("host_main_cd45f6348f", "宿主配置文件（默认 plugin_host.json）"))
    parser.add_argument("--plugins-dir", default=None,
                        help=_i18n_t("host_main_6403ff9aa0", "覆盖配置里的插件目录"))
    parser.add_argument("--host", default=None, help=_i18n_t("host_main_1ea47f1d28", "覆盖监听地址"))
    parser.add_argument("--port", type=int, default=None, help=_i18n_t("host_main_1f429086ba", "覆盖监听端口"))
    parser.add_argument("--token", default=None, help=_i18n_t("host_main_189351e4e8", "覆盖共享 token（不推荐，优先用环境变量）"))
    parser.add_argument("--debug", action="store_true", help=_i18n_t("host_main_f73f9c283a", "输出调试日志"))
    parser.add_argument("--list-plugins", action="store_true",
                        help=_i18n_t("host_main_27580ef137", "只加载并列出插件目录，不监听端口"))
    return parser


def main(argv: Optional[list] = None) -> int:
    args = _build_parser().parse_args(argv)
    configure_logging(debug=bool(args.debug))
    path = args.config
    if not os.path.isfile(path):
        log.error(_i18n_t("host_main_f2c3644cc1", "找不到宿主配置: %s"), path)
        log.error(_i18n_t("host_main_fd0733c135", "可以先复制模板: cp plugin_host.template.json plugin_host.json"))
        return 2
    try:
        config = PluginHostConfig.from_file(path)
    except Exception as exc:
        log.error(_i18n_t("host_main_54e39453c6", "读取宿主配置失败: %s"), exc)
        return 2
    if args.plugins_dir:
        config.plugins_dir = args.plugins_dir
    if args.host:
        config.listen_host = args.host
    if args.port:
        config.listen_port = args.port
    if args.token:
        config.token = args.token
    if args.debug:
        config.debug = True

    # ``PluginManager`` and friends resolve relative paths against the cwd;
    # a host is commonly started from another directory, so pin it to the
    # config file's directory.
    base_dir = os.path.dirname(os.path.abspath(path)) or os.getcwd()
    os.chdir(base_dir)

    server = PluginHostServer(config, base_dir=base_dir)
    try:
        server.build()
    except Exception:
        log.exception(_i18n_t("host_main_21b737291e", "插件宿主启动失败"))
        return 1

    if args.list_plugins:
        print(json.dumps(server.catalog(), ensure_ascii=False, indent=2))
        return 0

    def _stop(signum, _frame):
        log.info(_i18n_t("host_main_be401a2bf3", "收到信号 %s，正在停止插件宿主"), signum)
        server.shutdown()

    try:
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
    except (ValueError, OSError):
        pass

    log.info(_i18n_t("host_main_4fc1498bea", "插件宿主就绪: host_id=%s"), config.host_id)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        shutdown_logging()
    return 0


if __name__ == "__main__":
    sys.exit(main())
