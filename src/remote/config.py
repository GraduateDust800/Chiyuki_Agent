"""Configuration objects for remote plugin hosts.

Two configs live here:

* :class:`RemotePluginsConfig` — the ``remote_plugins`` block of the main
  process's ``config.json``. It lists the hosts to connect to.
* :class:`PluginHostConfig` — the standalone ``plugin_host.json`` read by the
  host process. It says which plugins to load and which socket to listen on.

Everything is validated leniently: a malformed host entry must never stop the
main program from starting, so callers get ``errors`` (human-readable strings)
and a host that fails validation is skipped by :class:`RemotePluginManager`.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .protocol import DEFAULT_PORT, PROTOCOL_VERSION, sanitize_name

_TOKEN_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env(value: str) -> str:
    """Expand ``${VAR}`` placeholders so tokens need not live in the file."""

    def repl(match: re.Match) -> str:
        return os.environ.get(match.group(1), "")

    return _TOKEN_ENV_RE.sub(repl, str(value or ""))


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


# Events the main process forwards to hosts, grouped by how they are waited
# for. Anything not in this table is rejected at config time: the host can't
# receive a payload shape we never defined.
SYNC_HOOK_EVENTS: Tuple[str, ...] = (
    "message:system_injections",
    "message:context_injections",
    "message:before",
    "message:before_process",
    "tool:before_exec",
    "qq:transcribe",
)

ASYNC_HOOK_EVENTS: Tuple[str, ...] = (
    "message:after",
    "conversation:before_turn",
    "conversation:after_turn",
    "tool:after_exec",
    "session:end",
    "context:compacted",
    "qq:media",
    # A reply has been fully delivered to the chat (all text bubbles are out).
    # Follow-up plugins - the TTS voice, for one - wait for this instead of a
    # timer, so they never drop a message between two bubbles.
    "qq:reply_sent",
)

SUPPORTED_HOOK_EVENTS: Tuple[str, ...] = SYNC_HOOK_EVENTS + ASYNC_HOOK_EVENTS


@dataclass
class RemoteTLSConfig:
    enabled: bool = False
    ca_file: str = ""
    server_hostname: str = ""
    insecure_skip_verify: bool = False

    @classmethod
    def from_dict(cls, data: Any) -> "RemoteTLSConfig":
        data = data if isinstance(data, dict) else {}
        return cls(
            enabled=_as_bool(data.get("enabled"), False),
            ca_file=str(data.get("ca_file") or ""),
            server_hostname=str(data.get("server_hostname") or ""),
            insecure_skip_verify=_as_bool(data.get("insecure_skip_verify"), False),
        )


@dataclass
class RemoteArtifactConfig:
    """How downloaded artifacts are stored on the main-process side."""

    enabled: bool = True
    max_files: int = 8
    max_bytes: int = 50 * 1024 * 1024
    cleanup_days: int = 7

    @classmethod
    def from_dict(cls, data: Any) -> "RemoteArtifactConfig":
        data = data if isinstance(data, dict) else {}
        return cls(
            enabled=_as_bool(data.get("enabled"), True),
            max_files=max(0, int(data.get("max_files", 8) or 0)),
            max_bytes=max(0, int(data.get("max_bytes", 50 * 1024 * 1024) or 0)),
            cleanup_days=max(0, int(data.get("cleanup_days", 7) or 0)),
        )


@dataclass
class HookBridgeConfig:
    enabled: bool = True
    events: List[str] = field(default_factory=lambda: list(SUPPORTED_HOOK_EVENTS))
    async_events: List[str] = field(default_factory=lambda: list(ASYNC_HOOK_EVENTS))
    timeout: float = 10.0
    history_limit: int = 50

    @classmethod
    def from_dict(cls, data: Any) -> "HookBridgeConfig":
        data = data if isinstance(data, dict) else {}
        events = _as_list(data.get("events")) or list(SUPPORTED_HOOK_EVENTS)
        unknown = [e for e in events if e not in SUPPORTED_HOOK_EVENTS]
        events = [e for e in events if e in SUPPORTED_HOOK_EVENTS]
        async_events = [e for e in (_as_list(data.get("async_events"))
                                    or list(ASYNC_HOOK_EVENTS))
                        if e in events]
        return cls(
            enabled=_as_bool(data.get("enabled"), True),
            events=list(dict.fromkeys(events)),
            async_events=list(dict.fromkeys(async_events)),
            timeout=max(0.1, float(data.get("timeout", 10) or 10)),
            history_limit=max(0, int(data.get("history_limit", 50) or 0)),
        )


@dataclass
class RemoteHostConfig:
    id: str = ""
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    token: str = ""
    enabled: bool = True
    namespace: str = ""
    plugins_include: List[str] = field(default_factory=lambda: ["*"])
    plugins_exclude: List[str] = field(default_factory=list)
    connect_timeout: float = 5.0
    call_timeout: float = 600.0
    retry_interval: float = 2.0
    retry_max_interval: float = 60.0
    tag_descriptions: bool = True
    hooks: HookBridgeConfig = field(default_factory=HookBridgeConfig)
    artifacts: RemoteArtifactConfig = field(default_factory=RemoteArtifactConfig)
    tls: RemoteTLSConfig = field(default_factory=RemoteTLSConfig)

    @property
    def label(self) -> str:
        return self.id or f"{self.host}:{self.port}"

    @property
    def effective_namespace(self) -> str:
        return sanitize_name(self.namespace or self.label, fallback="host")

    def allows_plugin(self, name: str) -> bool:
        """Whether this host may expose plugin ``name`` (fnmatch patterns)."""
        import fnmatch

        name = str(name or "")
        if any(fnmatch.fnmatchcase(name, pat) for pat in self.plugins_exclude):
            return False
        if not self.plugins_include:
            return True
        return any(fnmatch.fnmatchcase(name, pat) for pat in self.plugins_include)

    @classmethod
    def from_dict(cls, data: Any, index: int = 0,
                  errors: Optional[List[str]] = None) -> "RemoteHostConfig":
        errors = errors if errors is not None else []
        data = data if isinstance(data, dict) else {}
        cfg = cls()
        raw_id = str(data.get("id") or "").strip()
        cfg.host = str(data.get("host") or "127.0.0.1").strip()
        try:
            cfg.port = int(data.get("port", DEFAULT_PORT))
        except (TypeError, ValueError):
            errors.append(_i18n_t("config_be8e38018b", "hosts[{0}]: port 不是整数", (index)))
            cfg.port = DEFAULT_PORT
        if not (1 <= cfg.port <= 65535):
            errors.append(_i18n_t("config_225ae73736", "hosts[{0}]: port 超出范围 1-65535", (index)))
        cfg.id = sanitize_name(raw_id or f"{cfg.host}_{cfg.port}", fallback=f"host{index}")
        cfg.token = _expand_env(str(data.get("token") or "")).strip()
        cfg.enabled = _as_bool(data.get("enabled"), True)
        cfg.namespace = str(data.get("namespace") or "").strip()
        plugins = data.get("plugins") if isinstance(data.get("plugins"), dict) else {}
        cfg.plugins_include = _as_list(plugins.get("include")) or ["*"]
        cfg.plugins_exclude = _as_list(plugins.get("exclude"))
        cfg.connect_timeout = max(0.2, float(data.get("connect_timeout", 5) or 5))
        cfg.call_timeout = max(1.0, float(data.get("call_timeout", 600) or 600))
        cfg.retry_interval = max(0.2, float(data.get("retry_interval", 2) or 2))
        cfg.retry_max_interval = max(cfg.retry_interval,
                                     float(data.get("retry_max_interval", 60) or 60))
        cfg.tag_descriptions = _as_bool(data.get("tag_descriptions"), True)
        cfg.hooks = HookBridgeConfig.from_dict(data.get("hooks"))
        cfg.artifacts = RemoteArtifactConfig.from_dict(data.get("artifacts"))
        cfg.tls = RemoteTLSConfig.from_dict(data.get("tls"))
        if not cfg.token:
            errors.append(_i18n_t("config_4abcc5855e", "hosts[{0}]: 缺少 token（远程插件等价于远程代码执行权限）", (index)))
        return cfg


@dataclass
class RemotePluginsConfig:
    enabled: bool = False
    hosts: List[RemoteHostConfig] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def active_hosts(self) -> List[RemoteHostConfig]:
        if not self.enabled:
            return []
        return [h for h in self.hosts if h.enabled and h.token]

    @classmethod
    def from_dict(cls, data: Any) -> "RemotePluginsConfig":
        if not isinstance(data, dict):
            return cls()
        errors: List[str] = []
        hosts: List[RemoteHostConfig] = []
        for index, entry in enumerate(data.get("hosts") or []):
            cfg = RemoteHostConfig.from_dict(entry, index=index, errors=errors)
            hosts.append(cfg)
        # Duplicate ids would make the panel ambiguous and profiles unstable.
        seen: Dict[str, int] = {}
        for index, cfg in enumerate(hosts):
            if cfg.id in seen:
                cfg.id = f"{cfg.id}_{index}"
                errors.append(_i18n_t("config_b03f881555", "hosts[{0}]: id 重复，已重命名为 {1}", (index), (cfg.id)))
            seen[cfg.id] = index
        return cls(
            enabled=_as_bool(data.get("enabled"), False),
            hosts=hosts,
            errors=errors,
        )


@dataclass
class HostArtifactsConfig:
    roots: List[str] = field(default_factory=lambda: [".", "data"])
    scan_output: bool = True
    max_files: int = 16
    max_bytes: int = 50 * 1024 * 1024
    ttl: int = 300
    chunk_bytes: int = 1024 * 1024

    @classmethod
    def from_dict(cls, data: Any) -> "HostArtifactsConfig":
        data = data if isinstance(data, dict) else {}
        return cls(
            roots=_as_list(data.get("roots")) or [".", "data"],
            scan_output=_as_bool(data.get("scan_output"), True),
            max_files=max(0, int(data.get("max_files", 16) or 0)),
            max_bytes=max(0, int(data.get("max_bytes", 50 * 1024 * 1024) or 0)),
            ttl=max(0, int(data.get("ttl", 300) or 0)),
            chunk_bytes=max(1024, int(data.get("chunk_bytes", 1024 * 1024) or 1024 * 1024)),
        )


@dataclass
class PluginHostConfig:
    host_id: str = "local"
    listen_host: str = "127.0.0.1"
    listen_port: int = DEFAULT_PORT
    token: str = ""
    tls_enabled: bool = False
    cert_file: str = ""
    key_file: str = ""
    config_file: str = "config.json"
    plugins_dir: str = "plugins"
    include: List[str] = field(default_factory=lambda: ["*"])
    exclude: List[str] = field(default_factory=list)
    deny_frontend: bool = True
    install_requirements: bool = True
    disabled_file: str = "data/plugin_host/disabled_plugins.json"
    workspace: str = ""
    workspace_mode: str = "host"
    workspace_map: Dict[str, str] = field(default_factory=dict)
    language: str = "zh-CN"
    concurrency: int = 8
    call_timeout: float = 600.0
    max_result_bytes: int = 2 * 1024 * 1024
    artifacts: HostArtifactsConfig = field(default_factory=HostArtifactsConfig)
    args: Dict[str, Any] = field(default_factory=dict)
    debug: bool = False
    allow_remote_shutdown: bool = False

    def map_workspace(self, client_workspace: Optional[str]) -> str:
        """Resolve the workspace a remote call should run in.

        ``host`` mode always uses the host's own directory (the two machines
        may not share a filesystem at all). ``client`` mode honours the path
        the main process sends, applying prefix rewrites from
        ``workspace_map`` first so a shared mount with a different mountpoint
        still lines up.
        """
        if self.workspace_mode == "client" and client_workspace:
            path = str(client_workspace)
            for source, target in sorted(self.workspace_map.items(),
                                         key=lambda kv: len(kv[0]), reverse=True):
                if path == source or path.startswith(source.rstrip("/") + "/"):
                    path = target.rstrip("/") + path[len(source.rstrip("/")):]
                    break
            return path
        return self.workspace or os.getcwd()

    @classmethod
    def from_file(cls, path: str) -> "PluginHostConfig":
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: Any) -> "PluginHostConfig":
        data = data if isinstance(data, dict) else {}
        listen = data.get("listen") if isinstance(data.get("listen"), dict) else {}
        tls = data.get("tls") if isinstance(data.get("tls"), dict) else {}
        plugins = data.get("plugins") if isinstance(data.get("plugins"), dict) else {}
        port = int(listen.get("port", DEFAULT_PORT) or DEFAULT_PORT)
        if not (1 <= port <= 65535):
            raise ValueError(_i18n_t("config_3bb13ad991", "listen.port 超出范围: {0}", (port)))
        token = _expand_env(str(listen.get("token") or "")).strip()
        if not token:
            raise ValueError(_i18n_t("config_624aac6aed", "listen.token 不能为空（它保护远程代码执行权限）"))
        deny = _as_list(plugins.get("deny_frontend"))
        if _as_bool(plugins.get("deny_frontend"), True):
            deny = deny or ["qq_adapter", "web_ui"]
        workspace_mode = str(data.get("workspace_mode") or "host").strip().lower()
        if workspace_mode not in {"host", "client"}:
            workspace_mode = "host"
        return cls(
            host_id=sanitize_name(data.get("host_id") or "local", fallback="local"),
            listen_host=str(listen.get("host") or "127.0.0.1").strip(),
            listen_port=port,
            token=token,
            tls_enabled=_as_bool(tls.get("enabled"), False),
            cert_file=str(tls.get("cert_file") or ""),
            key_file=str(tls.get("key_file") or ""),
            config_file=str(data.get("config_file") or "config.json"),
            plugins_dir=str(data.get("plugins_dir") or "plugins"),
            include=_as_list(plugins.get("include")) or ["*"],
            exclude=[n for n in _as_list(plugins.get("exclude")) + deny],
            install_requirements=_as_bool(plugins.get("install_requirements"), True),
            disabled_file=str(plugins.get("disabled_file")
                              or "data/plugin_host/disabled_plugins.json"),
            workspace=str(data.get("workspace") or ""),
            workspace_mode=workspace_mode,
            workspace_map={str(k): str(v) for k, v in
                           (data.get("workspace_map") or {}).items()},
            language=str(data.get("language") or "zh-CN"),
            concurrency=max(1, min(64, int(data.get("concurrency", 8) or 8))),
            call_timeout=max(1.0, float(data.get("call_timeout", 600) or 600)),
            max_result_bytes=max(4096, int(data.get("max_result_bytes", 2 * 1024 * 1024)
                                           or 2 * 1024 * 1024)),
            artifacts=HostArtifactsConfig.from_dict(data.get("artifacts")),
            args=data.get("args") if isinstance(data.get("args"), dict) else {},
            debug=_as_bool(data.get("debug"), False),
            allow_remote_shutdown=_as_bool(data.get("allow_remote_shutdown"), False),
        )

    def to_dict(self) -> Dict[str, Any]:
        """Shape reported to the main process (never includes the token)."""
        return {
            "host_id": self.host_id,
            "protocol": PROTOCOL_VERSION,
            "workspace_mode": self.workspace_mode,
            "workspace": self.map_workspace(None),
            "language": self.language,
            "plugins_dir": os.path.abspath(self.plugins_dir),
            "concurrency": self.concurrency,
        }
