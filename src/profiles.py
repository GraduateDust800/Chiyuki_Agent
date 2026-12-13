"""Per-session configuration profiles (persona / plugins / function tools).

Inspired by AstrBot's *independent configuration files*. Every inbound message
has a **UMO** (universal message origin) of the form::

    <platform>:<type>:<session_id>

e.g. ``qq:group:123456``, ``qq:private:98765``, ``web:session:ab12cd``,
``cli:local:default``. A *routing table* maps UMO glob patterns to a named
profile; a message whose UMO matches nothing uses the built-in **default**
profile (i.e. the global ``config.json`` persona and every plugin/tool).

A profile can override several independent things:

* ``persona``    — ``{character_id, system_prompt}`` (fall back to the global one)
* ``bot_name``   — display name used for the bot itself in QQ context / @ rendering
  (empty falls back to the adapter's global ``bot.nickname``)
* ``plugins``    — plugin set: ``["*"]`` (all) / ``[]`` (none) / list of names
* ``tools``      — tool allowlist: ``null`` (all) / ``[]`` (none) / list of names
* ``main_model`` — main reply model override (api_key / base_url / model / params /
  timeout / max_retries / supports_vision); empty fields inherit the global one
* ``planner``    — platform-specific overrides (QQ decision model + trigger gates)

Storage is a single JSON file owned by the core (not by any plugin)::

    data/config_profiles/profiles.json
    {
      "profiles": [ {"id": "...", "name": "...", "persona": {...},
                     "bot_name": "...", "plugins": ["*"], "tools": null,
                     "main_model": {"model": "...", "base_url": "..."},
                     "planner": {...}} ],
      "routes":   { "qq:group:123456": "<profile id>", "qq:group:*": "<id>" }
    }

The module exposes a process-wide singleton (``get_profile_manager``) so the
CLI, the QQ adapter and the WebUI admin API share one source of truth.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import copy
import fnmatch
import json
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import MODEL_OVERRIDE_FIELDS

DEFAULT_PROFILE_ID = "default"
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STORE_PATH = _PROJECT_ROOT / "data" / "config_profiles" / "profiles.json"


@dataclass
class Profile:
    """A resolved configuration profile."""

    id: str = DEFAULT_PROFILE_ID
    name: str = "default"
    persona: Optional[Dict[str, str]] = None
    # Display name used when the adapter renders the bot itself (@ mentions in
    # the injected QQ context). Empty means "inherit the global bot.nickname".
    # Deliberately independent from the wake words, which stay configured
    # per-platform (``planner.trigger.wake_words``).
    bot_name: str = ""
    plugins: List[str] = field(default_factory=lambda: ["*"])
    tools: Optional[List[str]] = None
    # Main reply model override (api_key / base_url / model / params / timeout /
    # max_retries / supports_vision). Missing or empty fields inherit the
    # global ``config.json`` main model; persona stays a separate override.
    main_model: Optional[Dict[str, Any]] = None
    # Platform-specific overrides interpreted by the adapters (currently the QQ
    # ``planner``: decision model + reply-trigger gates). Kept opaque here so
    # the core stays platform-agnostic.
    planner: Optional[Dict[str, Any]] = None

    @property
    def is_default(self) -> bool:
        return self.id == DEFAULT_PROFILE_ID

    def allows_plugin(self, name: Optional[str]) -> bool:
        """Plugin set semantics: ``["*"]`` => all, else membership.

        Core capabilities (``name is None``) are never gated. An empty list
        means "no plugins", matching AstrBot's ``plugin_set: []``.
        """
        if not name:
            return True
        if "*" in self.plugins:
            return True
        return name in self.plugins

    def allows_tool(self, name: str) -> bool:
        """Tool allowlist semantics: ``None`` => all, else membership."""
        if self.tools is None:
            return True
        return name in self.tools

    def signature(self) -> tuple:
        """Stable value for change detection when hot-reloading sessions."""
        persona = tuple(sorted((self.persona or {}).items()))
        tools = None if self.tools is None else tuple(self.tools)
        main_model = json.dumps(self.main_model or {}, sort_keys=True, ensure_ascii=False)
        planner = json.dumps(self.planner or {}, sort_keys=True, ensure_ascii=False)
        return (self.id, self.name, persona, self.bot_name, tuple(self.plugins),
                tools, main_model, planner)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "persona": dict(self.persona) if self.persona else None,
            "bot_name": self.bot_name,
            "plugins": list(self.plugins),
            "tools": None if self.tools is None else list(self.tools),
            "main_model": copy.deepcopy(self.main_model) if self.main_model else None,
            "planner": copy.deepcopy(self.planner) if self.planner else None,
            "is_default": self.is_default,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Profile":
        if not isinstance(data, dict):
            return cls()
        pid = str(data.get("id") or "").strip() or uuid.uuid4().hex[:8]
        name = str(data.get("name") or "").strip() or pid

        persona_raw = data.get("persona")
        persona: Optional[Dict[str, str]] = None
        if isinstance(persona_raw, dict):
            character_id = str(persona_raw.get("character_id") or "").strip()
            system_prompt = str(persona_raw.get("system_prompt") or "")
            if character_id or system_prompt:
                persona = {"character_id": character_id, "system_prompt": system_prompt}

        bot_name = str(data.get("bot_name") or "").strip()

        plugins_raw = data.get("plugins")
        # Missing key => all plugins; an explicit list (even empty) is honoured.
        plugins: List[str] = ["*"]
        if isinstance(plugins_raw, list):
            plugins = [str(p).strip() for p in plugins_raw if str(p).strip()]

        tools_raw = data.get("tools")
        tools: Optional[List[str]] = None
        if isinstance(tools_raw, list):
            tools = [str(t).strip() for t in tools_raw if str(t).strip()]

        main_model_raw = data.get("main_model")
        main_model: Optional[Dict[str, Any]] = None
        if isinstance(main_model_raw, dict):
            clean = {k: copy.deepcopy(v) for k, v in main_model_raw.items()
                     if k in MODEL_OVERRIDE_FIELDS and v not in (None, "")}
            if clean:
                main_model = clean

        planner_raw = data.get("planner")
        planner = copy.deepcopy(planner_raw) if isinstance(planner_raw, dict) and planner_raw else None

        return cls(id=pid, name=name, persona=persona, bot_name=bot_name,
                   plugins=plugins, tools=tools, main_model=main_model,
                   planner=planner)


DEFAULT_PROFILE = Profile()


class ConfigProfileManager:
    """Loads, matches and persists configuration profiles + their routes."""

    def __init__(self, store_path: Optional[str] = None) -> None:
        self.path = Path(store_path) if store_path else DEFAULT_STORE_PATH
        self._lock = threading.RLock()
        self._profiles: Dict[str, Profile] = {}
        self._routes: Dict[str, str] = {}
        self.reload()

    # ------------------------------------------------------------------ io

    def _read(self) -> Dict[str, Any]:
        try:
            if self.path.exists():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        return {"profiles": [], "routes": {}}

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "profiles": [p.to_dict() for p in self._profiles.values()],
            "routes": dict(self._routes),
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def reload(self) -> None:
        with self._lock:
            data = self._read()
            profiles: Dict[str, Profile] = {}
            raw_profiles = data.get("profiles")
            if isinstance(raw_profiles, list):
                for raw in raw_profiles:
                    profile = Profile.from_dict(raw)
                    if profile.id and profile.id != DEFAULT_PROFILE_ID:
                        profiles[profile.id] = profile
            raw_routes = data.get("routes")
            routes: Dict[str, str] = {}
            if isinstance(raw_routes, dict):
                for pattern, pid in raw_routes.items():
                    pid = str(pid)
                    # ``default`` is not stored in ``_profiles`` (it is the
                    # built-in fallback), so it must be allowed explicitly;
                    # otherwise a route explicitly pointing at the default
                    # profile would vanish on every reload/restart.
                    if pid == DEFAULT_PROFILE_ID or pid in profiles:
                        routes[str(pattern)] = pid
            self._profiles = profiles
            self._routes = routes

    # ------------------------------------------------------------ matching

    @staticmethod
    def _split_umo(umo: str) -> List[str]:
        parts = str(umo).split(":", 2)
        return (parts + ["", "", ""])[:3]

    @staticmethod
    def is_valid_umo(umo: str) -> bool:
        """A UMO must have exactly the form ``a:b:c`` (session may contain ':')."""
        return len(str(umo).split(":", 2)) == 3

    @classmethod
    def umo_matches(cls, pattern: str, umo: str) -> bool:
        """Whether ``umo`` satisfies ``pattern`` segment by segment.

        An empty pattern segment or ``*`` matches anything; other segments use
        :func:`fnmatch.fnmatchcase`, so ``qq:group:123*`` is valid too.
        """
        if not pattern or not umo:
            return False
        for pat, value in zip(cls._split_umo(pattern), cls._split_umo(umo)):
            if pat in ("", "*"):
                continue
            if not fnmatch.fnmatchcase(value, pat):
                return False
        return True

    @staticmethod
    def _specificity(pattern: str) -> int:
        return sum(
            1 for part in ConfigProfileManager._split_umo(pattern)
            if part and part != "*"
        )

    def resolve(self, umo: Optional[str]) -> Profile:
        """Resolve the profile for ``umo``; fall back to the default profile."""
        if not umo:
            return DEFAULT_PROFILE
        with self._lock:
            best: Optional[Profile] = None
            best_score = -1
            for pattern, pid in self._routes.items():
                if not self.umo_matches(pattern, str(umo)):
                    continue
                score = self._specificity(pattern)
                if score > best_score:
                    best_score = score
                    best = self._profiles.get(pid)
            return best or DEFAULT_PROFILE

    def route_for(self, umo: Optional[str]) -> Optional[str]:
        profile = self.resolve(umo)
        return None if profile.is_default else profile.id

    # ------------------------------------------------------------------ CRUD

    def list_profiles(self) -> List[Dict[str, Any]]:
        with self._lock:
            result = [p.to_dict() for p in self._profiles.values()]
        result.append(DEFAULT_PROFILE.to_dict())
        return result

    def get_profile(self, pid: str) -> Optional[Profile]:
        if pid == DEFAULT_PROFILE_ID:
            return DEFAULT_PROFILE
        with self._lock:
            return self._profiles.get(pid)

    def upsert_profile(self, payload: Dict[str, Any]) -> Profile:
        with self._lock:
            pid = str(payload.get("id") or "").strip()
            if pid == DEFAULT_PROFILE_ID:
                raise ValueError(_i18n_t("profiles_b6ea575a2f", "不能修改默认档案"))
            existing = self._profiles.get(pid) if pid else None
            profile = Profile.from_dict({**payload, "id": pid or None})
            if existing is not None:
                profile.id = existing.id
            if profile.id == DEFAULT_PROFILE_ID:
                raise ValueError(_i18n_t("profiles_b6ea575a2f", "不能修改默认档案"))
            self._profiles[profile.id] = profile
            self._write()
            return profile

    def delete_profile(self, pid: str) -> bool:
        if pid == DEFAULT_PROFILE_ID:
            raise ValueError(_i18n_t("profiles_5584cc4752", "不能删除默认档案"))
        with self._lock:
            if pid not in self._profiles:
                return False
            del self._profiles[pid]
            self._routes = {k: v for k, v in self._routes.items() if v != pid}
            self._write()
            return True

    def get_routes(self) -> Dict[str, str]:
        with self._lock:
            return dict(self._routes)

    def replace_routes(self, mapping: Dict[str, Any]) -> Dict[str, str]:
        if not isinstance(mapping, dict):
            raise ValueError(_i18n_t("profiles_8870737f1e", "路由表必须是对象"))
        with self._lock:
            clean: Dict[str, str] = {}
            for pattern, pid in mapping.items():
                pattern = str(pattern).strip()
                pid = str(pid).strip()
                if not pattern or not pid:
                    continue
                if not self.is_valid_umo(pattern):
                    raise ValueError(
                        _i18n_t("profiles_5a53feb360", "路由格式错误: {0}（应为 platform:type:session_id）", (pattern))
                    )
                if pid != DEFAULT_PROFILE_ID and pid not in self._profiles:
                    raise ValueError(_i18n_t("profiles_7958e35379", "档案不存在: {0}", (pid)))
                clean[pattern] = pid
            self._routes = clean
            self._write()
            return dict(clean)


# --------------------------------------------------------------- singleton

_MANAGER: Optional[ConfigProfileManager] = None
_MANAGER_LOCK = threading.Lock()


def init_profile_manager(store_path: Optional[str] = None) -> ConfigProfileManager:
    """Create (or replace) the process-wide profile manager."""
    global _MANAGER
    with _MANAGER_LOCK:
        _MANAGER = ConfigProfileManager(store_path)
    return _MANAGER


def get_profile_manager() -> ConfigProfileManager:
    """Return the process-wide profile manager, creating it on first use."""
    global _MANAGER
    if _MANAGER is None:
        with _MANAGER_LOCK:
            if _MANAGER is None:
                _MANAGER = ConfigProfileManager()
    return _MANAGER
