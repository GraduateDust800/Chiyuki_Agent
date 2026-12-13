"""Per-persona long-term memory stores.

Each persona gets its own ``LongTermMemory`` instance, SQLite database, vector
file and ``user_memory.json``. Instances are created lazily the first time a
persona is used, because a single process can route different sessions to
different personas at the same time.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("long_term_memory")

import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .archive import LayeredArchive
from .atom_store import AtomStore
from .config import data_root, render_summarizer_prompt, resolve_paths
from .json_store import UserJsonMemory
from .long_term import LongTermMemory
from .persona import (
    DEFAULT_PERSONA_KEY,
    PersonaContext,
    resolve_persona_context,
    sanitize_persona_key,
)

from src.logger import get_logger

log = get_logger("long_term_memory")


def _counts_zero() -> Dict[str, int]:
    return {"total": 0, "active": 0, "weak": 0, "forgotten": 0}


class PersonaMemoryRegistry:
    """Lazily open one isolated memory store per persona key."""

    def __init__(
        self,
        config: Dict[str, Any],
        embedder: Any,
        summary_client: Any = None,
        *,
        fallback_character_id: str = "",
        fallback_system_prompt: str = "",
        debug: bool = False,
    ):
        self._config = config
        self._embedder = embedder
        self._summary = summary_client
        self._fallback_character_id = fallback_character_id or ""
        self._fallback_system_prompt = fallback_system_prompt or ""
        self._debug = bool(debug)
        self._fixed_persona_id = str(config.get("persona_id") or "").strip()

        summarizer_cfg = config.get("summarizer", {}) or {}
        self._prompt_template = str(summarizer_cfg.get("system_prompt") or "")
        self._summarizer_temperature = float(summarizer_cfg.get("temperature", 0.5))
        self._summarizer_max_tokens = int(summarizer_cfg.get("max_tokens", 4096))

        self._memories: Dict[str, LongTermMemory] = {}
        self._user_jsons: Dict[str, UserJsonMemory] = {}
        self._prompts: Dict[str, str] = {}
        self._lock = threading.RLock()
        self._closed = False

    # ------------------------------------------------------------ resolution

    def resolve_persona(self) -> PersonaContext:
        return resolve_persona_context(
            fallback_character_id=self._fallback_character_id,
            fallback_system_prompt=self._fallback_system_prompt,
            fixed_persona_id=self._fixed_persona_id,
        )

    @staticmethod
    def normalize_key(persona: PersonaContext | str) -> str:
        if isinstance(persona, PersonaContext):
            return sanitize_persona_key(persona.key)
        return sanitize_persona_key(persona)

    # --------------------------------------------------------------- storage

    def get(self, persona: PersonaContext | str,
            system_prompt: str = "") -> LongTermMemory:
        """Return (and lazily create) the memory store for ``persona``."""
        if isinstance(persona, PersonaContext):
            key = sanitize_persona_key(persona.key)
            prompt = persona.system_prompt or system_prompt
        else:
            key = sanitize_persona_key(persona)
            prompt = system_prompt

        with self._lock:
            if self._closed:
                raise RuntimeError("long-term memory registry is closed")

            prompt = prompt or self._fallback_system_prompt
            existing = self._memories.get(key)
            if existing is not None:
                # A profile can change the prompt without changing character_id;
                # keep the provider's template source up to date.
                if prompt and prompt != self._prompts.get(key):
                    self._prompts[key] = prompt
                return existing

            paths = resolve_paths(self._config, key)
            store = AtomStore(
                db_path=str(paths["db_path"]),
                vector_path=str(paths["vector_path"]),
                debug=self._debug,
            )
            user_json = UserJsonMemory(str(paths["user_json_path"]), debug=self._debug)
            user_json.ensure_exists()
            try:
                user_json.sync_to_store(store)
            except Exception as exc:
                log.error(_i18n_t("long_term_memory_9e53e270dc", "同步永久记忆失败 (persona={0}): {1}", (key), (exc)))

            self._prompts[key] = prompt
            archive_cfg = self._config.get("archive", {}) or {}
            archive = None
            if archive_cfg.get("enabled", True):
                archive = LayeredArchive(
                    paths["archive_dir"],
                    retention_days=int(archive_cfg.get("retention_days", 0) or 0),
                    max_message_chars=int(
                        archive_cfg.get("max_message_chars", 1500) or 1500),
                    agent_label=key,
                    debug=self._debug,
                )
            memory = LongTermMemory(
                store=store,
                embedder=self._embedder,
                summary_client=self._summary,
                consolidation_interval=self._config.get("consolidation_interval", 5),
                recent_message_count=self._config.get("recent_message_count", 40),
                retrieval_top_k=self._config.get("retrieval_top_k", 5),
                retrieval_enabled=(self._config.get("retrieval", {}) or {}).get(
                    "enabled", True),
                use_keyword_extractor=(self._config.get("retrieval", {}) or {}).get(
                    "use_keyword_extractor", True),
                include_global=(self._config.get("retrieval", {}) or {}).get(
                    "include_global", True),
                isolation_platform=bool(
                    (self._config.get("isolation", {}) or {}).get("platform", True)),
                isolation_workspace=bool(
                    (self._config.get("isolation", {}) or {}).get("workspace", True)),
                legacy_scopes=bool(
                    (self._config.get("isolation", {}) or {}).get("legacy", True)),
                share_global=bool(
                    (self._config.get("isolation", {}) or {}).get("share_global", True)),
                decay_interval=(self._config.get("lifespan", {}) or {}).get(
                    "decay_interval", 3600),
                cleanup_threshold=(self._config.get("lifespan", {}) or {}).get(
                    "cleanup_threshold", 0.3),
                cleanup_days=(self._config.get("lifespan", {}) or {}).get(
                    "cleanup_days", 30),
                max_chars=(self._config.get("retrieval", {}) or {}).get(
                    "max_chars", 1200),
                summarizer_system_prompt=render_summarizer_prompt(
                    self._prompt_template, prompt),
                summarizer_prompt_provider=lambda k=key: render_summarizer_prompt(
                    self._prompt_template,
                    self._prompts.get(k) or self._fallback_system_prompt,
                ),
                summarizer_temperature=self._summarizer_temperature,
                summarizer_max_tokens=self._summarizer_max_tokens,
                debug=self._debug,
            )
            memory.attach_archive(
                archive,
                auto_inject=bool(archive_cfg.get("auto_inject", True)),
                inject_max_chars=int(archive_cfg.get("inject_max_chars", 600) or 600),
                inject_max_hours=int(archive_cfg.get("inject_max_hours", 2) or 2),
            )
            memory.start()
            self._memories[key] = memory
            self._user_jsons[key] = user_json
            log.info(_i18n_t("long_term_memory_7155b85a78", "人格记忆库已打开: persona={0} db={1}", (key), (paths['db_path'])))
            return memory

    def user_json(self, persona: PersonaContext | str) -> UserJsonMemory:
        """Return the persona's editable ``user_memory.json`` manager."""
        key = self.normalize_key(persona)
        self.get(persona)  # ensure the store exists and initial sync ran
        with self._lock:
            user_json = self._user_jsons.get(key)
            if user_json is None:
                paths = resolve_paths(self._config, key)
                user_json = UserJsonMemory(
                    str(paths["user_json_path"]), debug=self._debug)
                user_json.ensure_exists()
                self._user_jsons[key] = user_json
            return user_json

    def sync_user_json(self, persona: PersonaContext | str) -> int:
        key = self.normalize_key(persona)
        memory = self.get(persona)
        user_json = self.user_json(persona)
        return user_json.sync_to_store(memory.store)

    # -------------------------------------------------------------- discovery

    def loaded_keys(self) -> List[str]:
        with self._lock:
            return list(self._memories)

    def known_keys(self, extra_keys: Optional[Iterable[str]] = None) -> List[str]:
        """Every persona that has data on disk, plus configured personas."""
        keys = set(self.loaded_keys())
        try:
            root = data_root()
            if root.is_dir():
                for entry in root.iterdir():
                    if not entry.is_dir():
                        continue
                    if any((entry / name).exists() for name in (
                        "atoms.db", "vectors.npy", "user_memory.json"
                    )):
                        keys.add(sanitize_persona_key(entry.name))
        except Exception as exc:
            if self._debug:
                log.error(_i18n_t("long_term_memory_3b69a8ed42", "扫描人格记忆目录失败: {0}", (exc)))
        for raw in extra_keys or ():
            if str(raw or "").strip():
                keys.add(sanitize_persona_key(raw))
        keys.add(self.resolve_persona().key)
        return sorted(keys, key=lambda k: (k != DEFAULT_PERSONA_KEY, k.casefold()))

    def counts(self, persona: PersonaContext | str) -> Dict[str, int]:
        """Read status counts without loading vectors or starting workers."""
        key = self.normalize_key(persona)
        paths = resolve_paths(self._config, key)
        db_path: Path = paths["db_path"]
        if not db_path.exists():
            return _counts_zero()
        try:
            conn = sqlite3.connect(str(db_path))
            try:
                rows = conn.execute(
                    "SELECT status, COUNT(*) FROM atoms GROUP BY status"
                ).fetchall()
            finally:
                conn.close()
        except Exception:
            return _counts_zero()

        result = _counts_zero()
        for status, count in rows:
            result["total"] += int(count or 0)
            status = str(status or "active")
            if status in result:
                result[status] += int(count or 0)
        return result

    def aggregate_stats(self, extra_keys: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        totals = _counts_zero()
        by_persona: Dict[str, Dict[str, int]] = {}
        for key in self.known_keys(extra_keys):
            counts = self.counts(key)
            by_persona[key] = counts
            for name, value in counts.items():
                totals[name] += value
        return {**totals, "personas": by_persona}

    def peek_store(self, persona: PersonaContext | str,
                   load_vectors: bool = False
                   ) -> Tuple[Optional[AtomStore], bool]:
        """Return ``(store, owns_store)`` for admin reads.

        Loaded personas reuse their live store. Others are opened without
        vectors by default and must be closed by the caller
        (``owns_store=True``). Pass ``load_vectors=True`` before mutating
        vector-backed data so the on-disk vector file is preserved.
        """
        key = self.normalize_key(persona)
        with self._lock:
            memory = self._memories.get(key)
            if memory is not None:
                return memory.store, False
        paths = resolve_paths(self._config, key)
        if not paths["db_path"].exists():
            return None, False
        try:
            store = AtomStore(
                db_path=str(paths["db_path"]),
                vector_path=str(paths["vector_path"]),
                debug=self._debug,
                load_vectors=load_vectors,
            )
        except Exception as exc:
            log.error(_i18n_t("long_term_memory_e58f997160", "打开人格记忆库失败 (persona={0}): {1}", (key), (exc)))
            return None, False
        return store, True

    def peek_user_json(self, persona: PersonaContext | str) -> UserJsonMemory:
        key = self.normalize_key(persona)
        paths = resolve_paths(self._config, key)
        return UserJsonMemory(str(paths["user_json_path"]), debug=self._debug)

    def paths_for(self, persona: PersonaContext | str) -> Dict[str, Path]:
        return resolve_paths(self._config, self.normalize_key(persona))

    # ---------------------------------------------------------------- teardown

    def close(self) -> None:
        with self._lock:
            memories = list(self._memories.items())
            self._memories.clear()
            self._user_jsons.clear()
            self._prompts.clear()
            self._closed = True
        for key, memory in memories:
            try:
                memory.stop()
            except Exception:
                pass
            try:
                memory.store.close()
            except Exception:
                pass
            if self._debug:
                log.debug(_i18n_t("long_term_memory_3d0a1adb35", "人员记忆库已关闭: persona={0}", (key)))
