"""当前人格解析与人格键规范化。

长期记忆的隔离键必须来自**运行时**的人格，而不是插件启动时的全局配置：

* 正在执行的会话若绑定了配置档案（``src.session_context.bind_profile``），
  优先使用该档案的 ``persona.character_id``；
* 否则回退到 ``config.json`` 的 ``main_model.character_id``；
* 两者都没有时落到 ``_Default``。

人格键用于组成存储目录名，因此只保留字母/数字/汉字/``_``/``-``，并限制
长度，避免路径穿越与超长路径。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

DEFAULT_PERSONA_KEY = "_Default"
_MAX_KEY_LENGTH = 64

# 这些值在历史配置或 ``MainModelClient`` 里被当作“没有设置人格”。
_DEFAULT_ALIASES = {
    "",
    "default",
    "_default",
    "(default)",
    "默认",
    "默认人格",
    "未命名人格",
}


def sanitize_persona_key(value: object) -> str:
    """Return a filesystem-safe persona key, falling back to ``_Default``."""
    raw = str(value or "").strip()
    if raw.casefold() in _DEFAULT_ALIASES:
        return DEFAULT_PERSONA_KEY

    safe = "".join(
        ch for ch in raw
        if ch.isalnum() or ch in "_-"
    ).strip("_-")
    if not safe:
        # A non-empty id made entirely of stripped characters (emoji, path
        # punctuation, ...) still needs a stable, unique directory. Hashing
        # avoids collapsing unrelated personas into one folder.
        return "_p_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    if safe.casefold() in _DEFAULT_ALIASES:
        return DEFAULT_PERSONA_KEY
    return safe[:_MAX_KEY_LENGTH]


@dataclass(frozen=True)
class PersonaContext:
    """The persona that owns the current turn's memories."""

    key: str
    character_id: str
    system_prompt: str = ""
    profile_id: str = ""

    @property
    def display_name(self) -> str:
        return self.character_id or self.key


def resolve_persona_context(
    *,
    fallback_character_id: str = "",
    fallback_system_prompt: str = "",
    fixed_persona_id: str = "",
) -> PersonaContext:
    """Resolve the active persona for the current turn.

    ``fixed_persona_id`` is the legacy ``long_term_memory.persona_id`` config
    override. When it is set every session intentionally shares one store.
    """
    profile = None
    try:
        # Imported lazily so this module can be used without the core running
        # (e.g. from a standalone migration script).
        from src.session_context import get_active_profile

        profile = get_active_profile()
    except Exception:
        profile = None

    profile_id = ""
    character_id = ""
    system_prompt = ""

    if profile is not None:
        profile_id = str(getattr(profile, "id", "") or "")
        persona = getattr(profile, "persona", None)
        if isinstance(persona, dict):
            character_id = str(persona.get("character_id") or "").strip()
            system_prompt = str(persona.get("system_prompt") or "")

    character_id = character_id or str(fallback_character_id or "").strip()
    system_prompt = system_prompt or str(fallback_system_prompt or "")

    fixed = str(fixed_persona_id or "").strip()
    if fixed:
        key = sanitize_persona_key(fixed)
        return PersonaContext(
            key=key,
            character_id=character_id or key,
            system_prompt=system_prompt,
            profile_id=profile_id,
        )

    key = sanitize_persona_key(character_id or DEFAULT_PERSONA_KEY)
    return PersonaContext(
        key=key,
        character_id=character_id or key,
        system_prompt=system_prompt,
        profile_id=profile_id,
    )
