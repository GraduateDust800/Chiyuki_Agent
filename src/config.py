from dataclasses import dataclass, field
import json
from typing import Optional


@dataclass
class ModelConfig:
    api_key: str
    base_url: str
    model: str
    params: dict = None
    system_prompt: str = None
    character_id: str = None
    supports_vision: bool = False
    # Streaming reliability. ``timeout`` may be a number (read timeout in
    # seconds) or [connect, read]. Long reasoning turns often idle before the
    # first token, so the read timeout is generous by default.
    timeout: object = None
    max_retries: int = 3
    # When a streamed reply is cut off after partial *visible* text, replay the
    # partial reply and ask the model to continue it instead of restarting.
    resume_interrupted_stream: bool = True


# Fields a per-profile main-model override may change. Persona (character_id /
# system_prompt) is deliberately excluded: it is configured separately in the
# profile's ``persona`` block.
MODEL_OVERRIDE_FIELDS = (
    "api_key",
    "base_url",
    "model",
    "params",
    "timeout",
    "max_retries",
    "supports_vision",
    "resume_interrupted_stream",
)


@dataclass
class AppConfig:
    main_model: ModelConfig
    summary_model: ModelConfig
    language: str = "en"
    vision_model: Optional[ModelConfig] = None
    # When true, the internal thinking trace is condensed by the summary model
    # before display; when false the raw thinking stream is shown as-is.
    thinking_summarize: bool = True
    # Optional slash-command permission overrides, applied on top of the
    # per-command defaults: {"public": [...names...], "admin": [...names...]}.
    # See ``src.permissions``.
    command_permissions: Optional[dict] = None
    # Remote plugin hosts (see ``src.remote``): the raw ``remote_plugins``
    # block. Parsed/validated by ``src.remote.config.RemotePluginsConfig`` so a
    # malformed entry can be reported without failing the whole config load.
    remote_plugins: Optional[dict] = None
    # Tool-system settings (``tools.progressive``): on-demand tool loading.
    # Normalised by ``src.tool_discovery.normalize_disclosure``.
    tools: Optional[dict] = None
    # Deep-thinking policy (``deep_thinking``): the core-side master switch and
    # the request params that may be used to turn thinking on/off. Plugins such
    # as ``thinking_gate`` read this; the plugin's own config keeps the per-turn
    # classifier and its preferred param candidates.
    deep_thinking: Optional[dict] = None

    @classmethod
    def from_file(cls, path: str) -> "AppConfig":
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        vision = data.get('vision_model')
        overrides = data.get('command_permissions')
        remote = data.get('remote_plugins')
        tools = data.get('tools')
        # Fold deep-thinking keys written at the top level by older editors
        # back into the ``deep_thinking`` block.
        try:
            from src.core_config_schema import migrate_legacy
            data = migrate_legacy(data)
        except Exception:
            pass
        deep_thinking = data.get('deep_thinking')
        # Accept the compact form ``"deep_thinking": true`` as well as the
        # full block with ``params`` / ``disable_params``.
        if isinstance(deep_thinking, bool):
            deep_thinking = {"enabled": deep_thinking}
        return cls(
            main_model=ModelConfig(**data['main_model']),
            summary_model=ModelConfig(**data['summary_model']),
            language=data.get('language', 'en'),
            vision_model=ModelConfig(**vision) if isinstance(vision, dict) else None,
            thinking_summarize=bool(data.get('thinking_summarize', True)),
            command_permissions=overrides if isinstance(overrides, dict) else None,
            remote_plugins=remote if isinstance(remote, dict) else None,
            tools=tools if isinstance(tools, (dict, bool)) else None,
            deep_thinking=deep_thinking if isinstance(deep_thinking, dict) else None,
        )
