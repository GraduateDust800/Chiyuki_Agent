"""Remote plugin hosts: run plugins on another machine, register them locally.

Public entry points::

    from src.remote import init_remote_manager, get_remote_manager

    manager = init_remote_manager(plugin_manager, config.remote_plugins)

The host side is a separate process, started with
``python -m src.remote.host_main --config plugin_host.json``.
"""

from __future__ import annotations

from .config import (PluginHostConfig, RemoteHostConfig, RemotePluginsConfig,
                     SUPPORTED_HOOK_EVENTS)
from .manager import (RemotePluginManager, get_remote_manager,
                      init_remote_manager, make_remote_command)
from .protocol import PROTOCOL_VERSION, DEFAULT_PORT, RemoteError

__all__ = [
    "DEFAULT_PORT",
    "PROTOCOL_VERSION",
    "PluginHostConfig",
    "RemoteError",
    "RemoteHostConfig",
    "RemotePluginManager",
    "RemotePluginsConfig",
    "SUPPORTED_HOOK_EVENTS",
    "get_remote_manager",
    "init_remote_manager",
    "make_remote_command",
]
