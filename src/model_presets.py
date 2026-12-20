"""Named model / provider presets and the ``/model`` command.

A *model preset* is a complete connection profile for one OpenAI-compatible
endpoint: model name, base URL, API key, request params, timeout and retry
settings. Presets are independent of the three fixed roles in ``config.json``
(``main_model`` / ``summary_model`` / ``vision_model``): switching the active
preset changes the **main reply client** to any configured model/provider
without restarting the process.

The selector always offers ``follow_config`` first. In that mode the main
model comes from config.json (or the active independent profile in a session).
An explicit selection is a separate overlay persisted in models.json; it never
rewrites config.json, so returning to follow mode restores the configured
model. Profile-defined main models are loaded as read-only presets.

User edits are stored in ``data/models/models.json``::

    {
      "active": "main",
      "models": [
        {
          "id": "main",
          "name": "主模型 · deepseek-flash",
          "provider": "DeepSeek",
          "model": "deepseek-flash",
          "base_url": "https://api.deepseek.com/v1",
          "api_key": "sk-...",
          "params": {"temperature": 1},
          "supports_vision": true,
          "timeout": [10, 600],
          "max_retries": 5
        }
      ]
    }

The manager seeds itself from the models already present in ``config.json`` the
first time it runs. The active selection is an overlay: it does not modify the
operator's configured main model. Persona fields (``character_id`` /
``system_prompt``) are preserved: they belong to the persona, not to the model
preset.
"""

from __future__ import annotations

from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import copy
import json
import re
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .config import MODEL_OVERRIDE_FIELDS
from .logger import get_logger

log = get_logger("model_presets")

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STORE_PATH = _PROJECT_ROOT / "data" / "models" / "models.json"
DEFAULT_CONFIG_PATH = _PROJECT_ROOT / "config.json"
DEFAULT_PROFILES_PATH = _PROJECT_ROOT / "data" / "config_profiles" / "profiles.json"
FOLLOW_CONFIG_ID = "follow_config"

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

# ``main_model`` / ``summary_model`` / ``vision_model`` -> default preset label.
_SEED_ROLES = (
    ("main", "main_model", "model_seed_main", "主模型"),
    ("summary", "summary_model", "model_seed_summary", "摘要模型"),
    ("vision", "vision_model", "model_seed_vision", "视觉模型"),
)


def normalize_preset_id(value: Any) -> str:
    """Normalise a preset id to lowercase ``[a-z0-9_-]``."""
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if not _ID_RE.match(text):
        raise ValueError(_i18n_t(
            "model_2e68e32486",
            "模型 ID 只能包含小写字母、数字、连字符和下划线: {0}", value))
    return text


def _slugify(*parts: Any) -> str:
    text = "-".join(str(part or "").strip().lower() for part in parts if part)
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return slug or uuid.uuid4().hex[:8]


def infer_provider(base_url: str) -> str:
    """Best-effort provider label from an OpenAI-compatible base URL."""
    text = str(base_url or "").strip()
    if not text:
        return ""
    try:
        from urllib.parse import urlparse

        host = urlparse(text).hostname or ""
    except Exception:
        host = ""
    if not host:
        return ""
    host = host.lower()
    aliases = {
        "api.deepseek.com": "DeepSeek",
        "api.openai.com": "OpenAI",
        "api.anthropic.com": "Anthropic",
        "api.siliconflow.cn": "SiliconFlow",
        "api.moonshot.cn": "Moonshot",
        "dashscope.aliyuncs.com": "DashScope",
        "api.groq.com": "Groq",
        "openrouter.ai": "OpenRouter",
        "api.together.xyz": "Together",
        "generativelanguage.googleapis.com": "Google",
        "api.x.ai": "xAI",
    }
    for known, label in aliases.items():
        if host == known or host.endswith("." + known):
            return label
    # Drop common prefixes so ``api.example.com`` reads as ``example.com``.
    return host[4:] if host.startswith("api.") else host


def _normalize_timeout(raw: Any) -> Any:
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        try:
            return [float(raw[0]), float(raw[1])]
        except (TypeError, ValueError):
            return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw) if raw > 0 else None
    return None


def _resolve_timeout_for_client(raw: Any, current: Any) -> Any:
    """Convert a stored timeout into the ``(connect, read)`` tuple clients use."""
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        try:
            return (float(raw[0]), float(raw[1]))
        except (TypeError, ValueError):
            return current
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        return (10.0, float(raw))
    return current


@dataclass
class ModelPreset:
    """One named model/provider connection profile."""

    id: str
    name: str
    provider: str = ""
    model: str = ""
    base_url: str = ""
    api_key: str = ""
    params: Dict[str, Any] = field(default_factory=dict)
    supports_vision: bool = False
    timeout: Any = None
    max_retries: Optional[int] = None
    resume_interrupted_stream: bool = True
    # ``config`` = auto-seeded from config.json, ``user`` = created/edited here,
    # ``profile`` = read-only, loaded from an independent configuration profile.
    source: str = "user"
    profile_id: str = ""
    read_only: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "provider": self.provider or infer_provider(self.base_url),
            "model": self.model,
            "base_url": self.base_url,
            "api_key": self.api_key,
            "has_key": bool(self.api_key),
            "params": copy.deepcopy(self.params or {}),
            "supports_vision": self.supports_vision,
            "timeout": copy.deepcopy(self.timeout),
            "max_retries": self.max_retries,
            "resume_interrupted_stream": self.resume_interrupted_stream,
            "source": self.source,
            "profile_id": self.profile_id,
            "read_only": self.read_only,
        }

    def public_dict(self) -> Dict[str, Any]:
        """Safe fields for every WebUI client (never includes the API key)."""
        return {
            "id": self.id,
            "name": self.name,
            "provider": self.provider or infer_provider(self.base_url),
            "model": self.model,
            "supports_vision": self.supports_vision,
            "source": self.source,
            "profile_id": self.profile_id,
            "read_only": self.read_only,
        }

    def config_fields(self, base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Fields to merge into ``config.json``'s ``main_model`` block."""
        base = base if isinstance(base, dict) else {}
        values = {
            "api_key": self.api_key or str(base.get("api_key") or ""),
            "base_url": (self.base_url or str(base.get("base_url") or "")).rstrip("/"),
            "model": self.model or str(base.get("model") or ""),
            "params": copy.deepcopy(self.params or {}),
            "supports_vision": self.supports_vision,
            "timeout": copy.deepcopy(self.timeout),
            "max_retries": self.max_retries,
            "resume_interrupted_stream": self.resume_interrupted_stream,
        }
        return {key: value for key, value in values.items()
                if key in MODEL_OVERRIDE_FIELDS}

    @classmethod
    def from_dict(cls, data: Dict[str, Any], source: str = "user") -> "ModelPreset":
        if not isinstance(data, dict):
            raise ValueError(_i18n_t("model_9f34d2d1f2", "模型必须是对象"))
        name = str(data.get("name") or "").strip()
        model = str(data.get("model") or "").strip()
        pid = normalize_preset_id(data.get("id"))
        if not pid:
            pid = _slugify(name or model)
        if not _ID_RE.match(pid):
            raise ValueError(_i18n_t("model_5df4807ffe", "无效的模型 ID: {0}", pid))
        if not name:
            name = model or pid

        params = data.get("params")
        if not isinstance(params, dict):
            params = {}

        raw_retries = data.get("max_retries")
        max_retries: Optional[int] = None
        if raw_retries not in (None, ""):
            try:
                max_retries = max(0, int(raw_retries))
            except (TypeError, ValueError):
                raise ValueError(_i18n_t("model_0ac6e7b7db", "max_retries 必须是数字"))

        return cls(
            id=pid,
            name=name,
            provider=str(data.get("provider") or "").strip(),
            model=model,
            base_url=str(data.get("base_url") or "").strip().rstrip("/"),
            api_key=str(data.get("api_key") or ""),
            params=copy.deepcopy(params),
            supports_vision=bool(data.get("supports_vision", False)),
            timeout=_normalize_timeout(data.get("timeout")),
            max_retries=max_retries,
            resume_interrupted_stream=bool(
                data.get("resume_interrupted_stream", True)),
            source=str(data.get("source") or source),
            profile_id=str(data.get("profile_id") or ""),
            read_only=bool(data.get("read_only", False)),
        )

    def apply_to(self, client: Any) -> None:
        """Push this preset onto a live :class:`MainModelClient`."""
        if client is None:
            return
        if self.api_key:
            client.api_key = self.api_key
        if self.base_url:
            client.base_url = self.base_url.rstrip("/")
        if self.model:
            client.model = self.model
        client.params = copy.deepcopy(self.params or {})
        client.supports_vision = bool(self.supports_vision)
        client.timeout = _resolve_timeout_for_client(
            self.timeout, getattr(client, "timeout", None))
        if self.max_retries is not None:
            client.max_retries = max(0, int(self.max_retries))
        client.resume_interrupted_stream = bool(self.resume_interrupted_stream)


class ModelPresetManager:
    """Loads, persists and activates named model presets."""

    def __init__(self, store_path: Optional[str] = None,
                 config_path: Optional[str] = None,
                 profiles_path: Optional[str] = None) -> None:
        self.path = (Path(store_path).expanduser().resolve()
                     if store_path else DEFAULT_STORE_PATH)
        self.config_path = (Path(config_path).expanduser().resolve()
                            if config_path else DEFAULT_CONFIG_PATH)
        self.profiles_path = (Path(profiles_path).expanduser().resolve()
                              if profiles_path else DEFAULT_PROFILES_PATH)
        self._lock = threading.RLock()
        self._models: Dict[str, ModelPreset] = {}
        self._profile_models: Dict[str, ModelPreset] = {}
        self._active_id = FOLLOW_CONFIG_ID
        self._listeners: List[Callable[[Dict[str, Any]], None]] = []
        self.reload()

    # ------------------------------------------------------------------ io

    def _read_store(self) -> Optional[Dict[str, Any]]:
        try:
            if not self.path.exists():
                return None
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception as exc:
            log.warning(_i18n_t("model_91d7f6db8a", "读取模型配置失败 (%s): %s"),
                        self.path, exc)
            return None

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "active": self._active_id,
            "models": [preset.to_dict() for preset in self._models.values()],
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
        tmp.replace(self.path)

    def _seed(self) -> Dict[str, ModelPreset]:
        """Build presets from the three configured model roles."""
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(raw, dict):
            return {}

        models: Dict[str, ModelPreset] = {}
        seen: set = set()
        for preset_id, key, label_key, label_default in _SEED_ROLES:
            entry = raw.get(key)
            if not isinstance(entry, dict) or not str(entry.get("model") or "").strip():
                continue
            model = str(entry.get("model") or "").strip()
            base_url = str(entry.get("base_url") or "").strip().rstrip("/")
            dedupe = (base_url, model)
            if dedupe in seen:
                continue
            seen.add(dedupe)
            label = _i18n_t(label_key, label_default)
            payload = dict(entry)
            payload.update({
                "id": preset_id,
                "name": f"{label} · {model}",
                "provider": infer_provider(base_url),
                "model": model,
                "base_url": base_url,
                "source": "config",
            })
            try:
                models[preset_id] = ModelPreset.from_dict(payload, source="config")
            except Exception as exc:
                log.warning(_i18n_t("model_0ad0e01b03", "忽略无效的模型配置 %s: %s"),
                            preset_id, exc)
        return models

    @staticmethod
    def _follow_preset(effective: Optional[ModelPreset] = None) -> ModelPreset:
        """Selector entry for the active profile, falling back to global config.

        ``effective`` is the configured main model when no profile override is
        involved. Keep the synthetic id/source so selecting this entry never
        turns into a fixed model overlay.
        """
        preset = ModelPreset(
            id=FOLLOW_CONFIG_ID,
            name=_i18n_t("model_follow_config", "跟随配置"),
            source="follow_config",
            read_only=True,
        )
        if effective is not None:
            preset.provider = effective.provider
            preset.model = effective.model
            preset.base_url = effective.base_url
            preset.supports_vision = effective.supports_vision
        return preset

    def _load_profile_models(self) -> Dict[str, ModelPreset]:
        """Build read-only presets from independent profiles' main models.

        Profile overrides are merged over the current global main model, just
        like the live per-profile clients. Profiles without an explicit model
        name do not add a duplicate selector entry.
        """
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            profiles = json.loads(self.profiles_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(raw, dict) or not isinstance(profiles, dict):
            return {}
        base = raw.get("main_model")
        base = dict(base) if isinstance(base, dict) else {}
        entries = profiles.get("profiles")
        if not isinstance(entries, list):
            return {}

        result: Dict[str, ModelPreset] = {}
        reserved = set(self._models)
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            override = entry.get("main_model")
            if not isinstance(override, dict) or not str(override.get("model") or "").strip():
                continue
            profile_id = str(entry.get("id") or "").strip()
            if not profile_id:
                continue
            profile_base = normalize_preset_id(f"profile-{_slugify(profile_id)}")
            while profile_base in reserved:
                profile_base += "-model"
            reserved.add(profile_base)
            payload = {**base, **override}
            model = str(payload.get("model") or "").strip()
            payload.update({
                "id": profile_base,
                "name": f"{_i18n_t('model_profile_prefix', '档案')} · "
                        f"{entry.get('name') or profile_id} · {model}",
                "provider": str(payload.get("provider") or "")
                            or infer_provider(str(payload.get("base_url") or "")),
                "source": "profile",
                "profile_id": profile_id,
                "read_only": True,
            })
            try:
                preset = ModelPreset.from_dict(payload, source="profile")
            except Exception as exc:
                log.warning(_i18n_t("model_0ad0e01b03", "忽略无效的模型配置 %s: %s"),
                            profile_id, exc)
                continue
            result[preset.id] = preset
        return result

    def reload(self) -> None:
        with self._lock:
            self._profile_models = self._load_profile_models()
            data = self._read_store()
            if data is None:
                self._models = self._seed()
                self._active_id = FOLLOW_CONFIG_ID
                return

            models: Dict[str, ModelPreset] = {}
            raw_models = data.get("models")
            if isinstance(raw_models, list):
                for raw in raw_models:
                    try:
                        preset = ModelPreset.from_dict(raw, source="user")
                    except Exception as exc:
                        log.warning(_i18n_t("model_0ad0e01b03", "忽略无效的模型配置 %s: %s"),
                                    raw, exc)
                        continue
                    models[preset.id] = preset
            active = str(data.get("active") or FOLLOW_CONFIG_ID).strip().lower()
            if (active != FOLLOW_CONFIG_ID
                    and active not in models and active not in self._profile_models):
                active = next(iter(models), FOLLOW_CONFIG_ID)
            self._models = models
            self._active_id = active
            self._reconcile_active_with_config()

    def refresh(self) -> None:
        """Reload external configuration (profiles/config) and notify selectors."""
        self.reload()
        self._notify()

    @staticmethod
    def _unique_id(base: str, models: Dict[str, "ModelPreset"]) -> str:
        candidate = base or uuid.uuid4().hex[:8]
        if candidate not in models:
            return candidate
        index = 2
        while f"{candidate}-{index}" in models:
            index += 1
        return f"{candidate}-{index}"

    def _reconcile_active_with_config(self) -> None:
        """Validate follow mode without overwriting an explicit selection.

        With no active conversation there is no profile context, so the
        global ``config.json`` main model is the target. Chat sessions resolve
        ``follow_config`` against their own profile first (see ChatSession).
        Explicit presets remain overlays persisted in models.json.
        """
        if self._active_id != FOLLOW_CONFIG_ID:
            return
        self._configured_main()

    # ------------------------------------------------------------- lookup

    def get(self, preset_id: Optional[str]) -> Optional[ModelPreset]:
        pid = str(preset_id or "").strip().lower()
        if not pid:
            return None
        if pid == FOLLOW_CONFIG_ID:
            return self._follow_preset()
        with self._lock:
            return self._models.get(pid) or self._profile_models.get(pid)

    def _configured_main(self) -> Optional[ModelPreset]:
        """The actual ``main_model`` from config.json, for follow mode."""
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        main = raw.get("main_model") if isinstance(raw, dict) else None
        if not isinstance(main, dict) or not str(main.get("model") or "").strip():
            return None
        model = str(main.get("model") or "").strip()
        base_url = str(main.get("base_url") or "").strip().rstrip("/")
        with self._lock:
            matched = next((preset for preset in self._models.values()
                            if preset.model == model
                            and preset.base_url.rstrip("/") == base_url), None)
        payload = dict(main)
        payload.update({
            "id": matched.id if matched is not None else "config-main",
            "name": matched.name if matched is not None
                    else f"{_i18n_t('model_seed_main', '主模型')} · {model}",
            "provider": infer_provider(base_url),
            "source": "config",
        })
        try:
            return ModelPreset.from_dict(payload, source="config")
        except Exception:
            return None

    def active(self) -> Optional[ModelPreset]:
        with self._lock:
            if self._active_id == FOLLOW_CONFIG_ID:
                preset = None
            else:
                preset = (self._models.get(self._active_id)
                          or self._profile_models.get(self._active_id))
                if preset is None:
                    preset = next(iter(self._models.values()), None)
        return preset if preset is not None else self._configured_main()

    @property
    def active_id(self) -> str:
        with self._lock:
            return self._active_id

    def list_presets(self) -> List[ModelPreset]:
        with self._lock:
            return [*self._models.values(), *self._profile_models.values()]

    def find(self, query: str) -> Optional[ModelPreset]:
        """Resolve by id, name, model or provider (case-insensitive)."""
        text = str(query or "").strip().lower()
        if not text:
            return None
        presets = self.list_presets()
        if text in (FOLLOW_CONFIG_ID, "follow", "跟随配置", "跟随"):
            return self._follow_preset()
        for preset in presets:
            candidates = (
                preset.id.lower(),
                preset.name.lower(),
                preset.model.lower(),
                preset.provider.lower(),
            )
            if text in candidates:
                return preset
        # Unique prefix match, so ``/model deep`` selects DeepSeek.
        matches = [
            preset for preset in presets
            if preset.id.lower().startswith(text)
            or preset.name.lower().startswith(text)
            or preset.model.lower().startswith(text)
        ]
        return matches[0] if len(matches) == 1 else None

    def payload(self) -> Dict[str, Any]:
        return {
            "models": [self._follow_preset(self._configured_main()).to_dict()]
                       + [preset.to_dict() for preset in self.list_presets()],
            "active_model_id": self.active_id,
        }

    def public_payload(self) -> Dict[str, Any]:
        """Browser-safe preset list for the chat selector (no secrets)."""
        return {
            "model_presets": [self._follow_preset().public_dict()]
                              + [preset.public_dict() for preset in self.list_presets()],
            "active_model_id": self.active_id,
        }

    # ------------------------------------------------------------ listeners

    def subscribe(self, callback: Callable[[Dict[str, Any]], None]) -> Callable[[], None]:
        """Register a listener called whenever the preset list/active model changes."""
        with self._lock:
            self._listeners.append(callback)

        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._listeners.remove(callback)
                except ValueError:
                    pass

        return unsubscribe

    def _notify(self) -> None:
        payload = self.public_payload()
        with self._lock:
            listeners = list(self._listeners)
        for callback in listeners:
            try:
                callback(payload)
            except Exception:
                log.exception(_i18n_t("model_4b5f0d7c21", "模型变更监听器执行失败"))

    # ------------------------------------------------------------------ CRUD

    def upsert(self, payload: Dict[str, Any]) -> ModelPreset:
        if not isinstance(payload, dict):
            raise ValueError(_i18n_t("model_9f34d2d1f2", "模型必须是对象"))
        with self._lock:
            raw_id = normalize_preset_id(payload.get("id"))
            if raw_id == FOLLOW_CONFIG_ID or raw_id in self._profile_models:
                raise ValueError(_i18n_t("model_read_only_edit", "该模型来自配置，不能在此编辑"))
            existing = self._models.get(raw_id) if raw_id else None
            merged = existing.to_dict() if existing is not None else {}
            for key, value in payload.items():
                if key in ("has_key",):
                    continue
                merged[key] = value
            if existing is not None and not str(merged.get("api_key") or ""):
                # Blank api_key on edit means "keep the saved key".
                merged["api_key"] = existing.api_key
            preset = ModelPreset.from_dict(
                {**merged, "id": raw_id or merged.get("id")}, source="user")
            if not preset.model:
                raise ValueError(_i18n_t("model_741cc2b846", "模型名不能为空"))
            if not preset.base_url:
                raise ValueError(_i18n_t("model_ded6fa2dbe", "API Base URL 不能为空"))
            preset.source = "user"
            self._models[preset.id] = preset
            if not self._active_id:
                self._active_id = preset.id
            self._write()
        self._notify()
        return preset

    def delete(self, preset_id: str) -> bool:
        pid = normalize_preset_id(preset_id)
        with self._lock:
            if pid == FOLLOW_CONFIG_ID or pid in self._profile_models:
                raise ValueError(_i18n_t("model_read_only_delete", "该模型来自配置，不能在此删除"))
            if pid not in self._models:
                return False
            del self._models[pid]
            if self._active_id == pid:
                self._active_id = FOLLOW_CONFIG_ID
            self._write()
        self._notify()
        return True

    def set_active(self, preset_id: str) -> ModelPreset:
        pid = normalize_preset_id(preset_id)
        if pid == FOLLOW_CONFIG_ID:
            preset = self._follow_preset()
        else:
            with self._lock:
                preset = self._models.get(pid) or self._profile_models.get(pid)
                if preset is None:
                    raise ValueError(_i18n_t("model_7a34ecc8f5", "模型不存在: {0}", preset_id))
        with self._lock:
            self._active_id = preset.id
            self._write()
        self._notify()
        return preset

    # ------------------------------------------------------------- applying

    def apply(self, preset: ModelPreset, client: Any) -> None:
        preset.apply_to(client)

    def apply_active(self, client: Any) -> Optional[ModelPreset]:
        """Apply the persisted active preset to a client (startup path)."""
        preset = self.active()
        if preset is not None:
            self.apply(preset, client)
        return preset

    def activate(self, preset_id: str, client: Any = None) -> ModelPreset:
        """Switch the global overlay without modifying config.json.

        ``follow_config`` restores the configured main model after an explicit
        switch. Profile presets are complete, merged connection profiles, so
        they can be activated like user presets.
        """
        preset = self.set_active(preset_id)
        if preset.id == FOLLOW_CONFIG_ID:
            preset = self._configured_main() or preset
        if client is not None:
            self.apply(preset, client)
        return preset


# --------------------------------------------------------------- singleton

_MANAGER: Optional[ModelPresetManager] = None
_MANAGER_LOCK = threading.Lock()


def init_model_manager(store_path: Optional[str] = None,
                       config_path: Optional[str] = None) -> ModelPresetManager:
    """Create (or replace) the process-wide model preset manager."""
    global _MANAGER
    with _MANAGER_LOCK:
        _MANAGER = ModelPresetManager(store_path, config_path)
    return _MANAGER


def get_model_manager() -> ModelPresetManager:
    """Return the process-wide manager, creating it on first use."""
    global _MANAGER
    if _MANAGER is None:
        with _MANAGER_LOCK:
            if _MANAGER is None:
                _MANAGER = ModelPresetManager()
    return _MANAGER


# ----------------------------------------------------------------- /model cmd

def make_model_command(manager: ModelPresetManager,
                       i18n: Any = None) -> Callable[[List[str]], str]:
    """Build the handler for the built-in ``/model`` command."""

    def tr(key: str, default: str, *args, **kwargs) -> str:
        if i18n is not None:
            try:
                return i18n.t(key, default, *args, **kwargs)
            except Exception:
                pass
        try:
            return default.format(*args, **kwargs)
        except (KeyError, IndexError, ValueError):
            return default

    def describe(preset: ModelPreset, session: Any = None) -> str:
        bits = []
        model = preset.model
        if preset.id == FOLLOW_CONFIG_ID and session is not None:
            try:
                model = session._effective_main_client().model
            except Exception:
                pass
        if model:
            bits.append(model)
        if preset.provider:
            bits.append(preset.provider)
        if preset.base_url:
            try:
                from urllib.parse import urlparse

                host = urlparse(preset.base_url).hostname or preset.base_url
            except Exception:
                host = preset.base_url
            bits.append(host)
        if preset.supports_vision:
            bits.append(tr("model_vision_tag", "视觉"))
        return " · ".join(bits)

    def handler(args: List[str]) -> str:
        from .session_context import get_active_session

        session = get_active_session()
        # Re-read config.json / the store so the list always reflects the model
        # actually in use (the "模型设置" panel can also change it).
        try:
            manager.reload()
        except Exception:
            pass

        tokens = [str(arg).strip() for arg in args if str(arg).strip()]
        query = " ".join(tokens)
        subcommand = tokens[0].lower() if tokens else ""
        active_id = (session.model_preset_id if session is not None
                     else manager.active_id)
        list_aliases = {"list", "ls", "all", "l"}
        current_aliases = {"get_current", "current", "cur", "now", "active"}

        if not query:
            # Bare ``/model`` shows the multilingual subcommand overview.
            return "\n".join([
                tr("model_help_title", "🧠 /model 子命令："),
                "  " + tr("model_help_list",
                          "list（别名 ls / all）— 列出可用模型"),
                "  " + tr("model_help_current",
                          "get_current（别名 current / now）— 查看当前使用的模型"),
                "  " + tr("model_help_switch",
                          "<模型名> — 切换当前会话的主模型"),
                "",
                tr("model_help_usage",
                   "示例：/model list、/model get_current、/model <模型名>。"),
            ])

        if subcommand in current_aliases:
            preset = None
            if session is not None:
                preset = manager.get(getattr(session, "model_preset_id", None))
            if preset is None:
                preset = manager.active()
            if preset is None:
                return tr("model_current_none", "当前还没有选择模型。")
            detail = describe(preset, session)
            if detail:
                return tr("model_current", "当前使用 {name}（{detail}）。",
                          name=preset.name, detail=detail)
            return tr("model_current_plain", "当前使用 {name}。", name=preset.name)

        if subcommand in list_aliases:
            from .command_help import (display_width, md_heading, md_quote,
                                       pad, style_for_platform)

            follow = manager._follow_preset()
            presets = [follow, *manager.list_presets()]
            entries = [(preset, f"{preset.name} ({preset.id})")
                       for preset in presets]
            if not entries:
                return tr("model_empty",
                          "还没有配置任何模型。请在管理面板的「模型切换」中添加。")

            if style_for_platform() == "markdown":
                parts = [md_heading(2, f"🧠 {tr('model_list_title', '可用模型')}")]
                items = []
                for preset, _label in entries:
                    mark = "▶ " if preset.id == active_id else ""
                    line = f"- {mark}**{preset.name}** (`{preset.id}`)"
                    detail = describe(preset, session)
                    if detail:
                        line += f" — {detail}"
                    items.append(line)
                parts.append("\n".join(items))
                parts.append(md_quote(tr(
                    "model_usage", "使用 /model <模型名> 切换主模型。")))
                return "\n\n".join(parts)

            width = max((display_width(label) for _, label in entries), default=0)
            lines = [tr("model_list_header", "可用模型：")]
            for preset, label in entries:
                mark = "▶" if preset.id == active_id else "  "
                line = f"  {mark} {pad(label, width)}"
                detail = describe(preset, session)
                if detail:
                    line += f"  {detail}"
                lines.append(line.rstrip())
            lines.append("")
            lines.append(tr("model_usage", "使用 /model <模型名> 切换主模型。"))
            return "\n".join(lines)

        preset = manager.find(query)
        if preset is None:
            names = ", ".join([FOLLOW_CONFIG_ID, *(p.id for p in manager.list_presets())])
            return tr("model_not_found",
                      "未知模型：{name}。可用模型：{models}",
                      name=query, models=names)

        session = get_active_session()
        if session is not None:
            applied = session.set_model_preset(preset.id)
            client = session._effective_main_client()
            if preset.id == FOLLOW_CONFIG_ID:
                return tr("model_following_config",
                          "已跟随配置（优先使用配置档案模型，未设置则使用全局配置），当前使用 {model}。", model=client.model)
            return tr(
                "model_switched_session",
                "当前会话已切换到 {name}（{model}，{provider}）。",
                name=applied.name, model=applied.model,
                provider=applied.provider or infer_provider(applied.base_url),
            )

        applied = manager.activate(preset.id)
        return tr(
            "model_switched_later",
            "已切换到 {name}（{model}，{provider}），下一次启动时生效。",
            name=applied.name, model=applied.model or _i18n_t("model_follow_config", "跟随配置"),
            provider=applied.provider or infer_provider(applied.base_url),
        )

    return handler
