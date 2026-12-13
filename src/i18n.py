"""Lightweight i18n system for Chiyuki.

Usage::

    from src.i18n import I18n, get_i18n, t, make_t

    # Core catalog (src/i18n/<language>.json)
    print(t("loading_plugins"))
    print(t("greeting", "hello {name}", name="Chiyuki"))

    # A plugin catalog (plugins/i18n/<plugin>/<language>.json) that falls back
    # to the core catalog for keys it does not define.
    todo_t = make_t("todo")
    print(todo_t("todo_updated", "待办已更新"))

Translation file location::

    Core:   src/i18n/<language_code>.json
    Plugin: plugins/i18n/<plugin_name>/<language_code>.json

Lookup order for a plugin key (first hit wins)::

    plugin catalog in the requested language
    other plugin catalogs that define the key (English last)
    core catalog in the requested language
    other core catalogs that define the key (English last)
    the ``default`` passed by the caller, or the key itself

Language catalogs are discovered from disk on every load, so adding a new
language does not require changing the lookup code. English is always the
last language tried. An explicitly supplied caller default is retained for
backwards compatibility.
"""

import json
import threading
from pathlib import Path
from typing import Any, Dict, Optional

_BASE_DIR = Path(__file__).resolve().parent.parent

# The active UI language. ``set_language`` is called once from the entry point
# after the config is loaded; the default keeps the historical behaviour for
# tests and for code imported before the config is read.
_LANGUAGE: str = "zh-CN"
_LANGUAGE_LOCK = threading.Lock()


def normalize_language(language: Optional[str]) -> str:
    """Map aliases (``zh``, ``zh_CN``, ``en-US``) onto a catalog name."""
    value = str(language or "").strip().lower().replace("_", "-")
    if not value:
        return "zh-CN"
    if value.startswith("zh"):
        return "zh-CN"
    if value.startswith("en"):
        return "en"
    return value


def set_language(language: Optional[str]) -> str:
    """Set the process-wide language and drop cached catalogs."""
    global _LANGUAGE
    with _LANGUAGE_LOCK:
        _LANGUAGE = normalize_language(language)
        clear_cache()
    return _LANGUAGE


def current_language() -> str:
    return _LANGUAGE


class I18n:
    def __init__(self, language: str = "en", plugin_name: Optional[str] = None):
        self.language = normalize_language(language)
        self.plugin_name = plugin_name
        self._data: Dict[str, str] = {}
        # Fallback catalogs in priority order: other languages first, then
        # English. ``_fallback`` remains an alias for the English catalog for
        # callers that inspect it.
        self._fallbacks: list[Dict[str, str]] = []
        self._core_fallbacks: list[Dict[str, str]] = []
        self._fallback: Dict[str, str] = {}
        self._core: Dict[str, str] = {}
        self._core_fallback: Dict[str, str] = {}
        self._load()

    # ------------------------------------------------------------- loading
    @staticmethod
    def _read(path: Path) -> Dict[str, str]:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return {str(k): str(v) for k, v in data.items()
                    if isinstance(k, str) and isinstance(v, str)}
        except Exception:
            return {}

    @staticmethod
    def _catalog_dir(plugin_name: Optional[str]) -> Path:
        if plugin_name:
            return _BASE_DIR / "plugins" / "i18n" / plugin_name
        return _BASE_DIR / "src" / "i18n"

    @classmethod
    def _read_language_chain(cls, plugin_name: Optional[str],
                             language: str) -> list[Dict[str, str]]:
        """Load available catalogs, requested language first and English last.

        Missing or malformed catalogs are simply skipped. Sorting the other
        language codes makes the result deterministic when several translated
        languages define the same missing key.
        """
        directory = cls._catalog_dir(plugin_name)
        try:
            paths = sorted(directory.glob("*.json"))
        except OSError:
            return []
        others = [p for p in paths
                  if p.stem not in {language, "en"}
                  and p.stem == normalize_language(p.stem)]
        others.sort(key=lambda p: (p.stem == "en", p.stem))
        return [cls._read(path) for path in others]

    def _resolve_paths(self):
        directory = self._catalog_dir(self.plugin_name)
        primary = directory / f"{self.language}.json"
        fallback = directory / "en.json" if self.plugin_name else None
        core = _BASE_DIR / "src" / "i18n" / f"{self.language}.json"
        core_fallback = _BASE_DIR / "src" / "i18n" / "en.json"
        return primary, fallback, core, core_fallback

    def _load(self):
        primary, fallback, core, core_fallback = self._resolve_paths()
        # ``_path`` is the file the WebUI watcher stats to hot-reload wording
        # edits without restarting the process.
        self._path = primary
        self._data = self._read(primary) if primary.exists() else {}
        self._fallback = self._read(fallback) if fallback and fallback.exists() else {}
        self._core = self._read(core) if self.plugin_name and core.exists() else {}
        self._core_fallback = (self._read(core_fallback)
                               if core_fallback.exists() else {})
        self._fallbacks = self._read_language_chain(self.plugin_name, self.language)
        self._core_fallbacks = (self._read_language_chain(None, self.language)
                                if self.plugin_name else [])

    def _catalog_chain(self) -> list[Dict[str, str]]:
        """Return the namespace-aware catalogs used by every lookup method."""
        chain = [self._data, *self._fallbacks]
        if self.plugin_name:
            chain.extend([self._fallback, self._core, *self._core_fallbacks])
        else:
            chain.append(self._core_fallback)
        return chain

    def get_fallbacks(self) -> Dict[str, str]:
        """Return merged fallback text for frontend injection.

        The active catalog is intentionally excluded. The merge order matches
        :meth:`_catalog_chain`, with English winning only when no other
        fallback language defines a key.
        """
        merged: Dict[str, str] = {}
        for data in reversed(self._catalog_chain()[1:]):
            merged.update(data)
        return merged

    # ---------------------------------------------------------- translation
    def t(self, key: str, default: Optional[str] = None, *args: Any,
          **kwargs) -> str:
        """Translate a key.

        Placeholders use ``str.format`` syntax and may be positional
        (``{0}``, ``{1}``) or named (``{name}``)::

            t("error", "failed: {0}", exc)
            t("greeting", "hello {name}", name="Chiyuki")

        A missing key falls back through the catalog chain and finally to
        ``default`` (or the key itself); a malformed placeholder is left
        untouched instead of raising.
        """
        for data in self._catalog_chain():
            val = data.get(key)
            if val is not None:
                break
        if val is None:
            val = default if default is not None else key
        if args or kwargs:
            try:
                val = val.format(*args, **kwargs)
            except (KeyError, IndexError, ValueError, AttributeError):
                pass
        return val

    def get(self, key: str, default: Optional[str] = None) -> Optional[str]:
        """Get a raw translation value without substitution."""
        for data in self._catalog_chain():
            if key in data:
                return data[key]
        return default

    def get_all(self) -> Dict[str, str]:
        """Return every visible entry (all fallback catalogs included)."""
        merged: Dict[str, str] = {}
        for data in reversed(self._catalog_chain()):
            merged.update(data)
        return merged

    def keys(self):
        return set(self.get_all())

    def has(self, key: str) -> bool:
        return self.get(key) is not None

    def missing_keys(self, wanted) -> list:
        return sorted(k for k in wanted if self.get(k) is None)

    def catalog_stamp(self):
        """Return a change token for the active catalog and all fallbacks."""
        paths = [self._path]
        for directory in (self._catalog_dir(self.plugin_name),
                          _BASE_DIR / "src" / "i18n"):
            try:
                paths.extend(directory.glob("*.json"))
            except OSError:
                pass
        stamp = []
        for path in sorted(set(paths)):
            try:
                stat = path.stat()
                stamp.append((str(path), stat.st_mtime_ns, stat.st_size))
            except OSError:
                stamp.append((str(path), None, None))
        return tuple(stamp)

    def reload(self):
        self._load()


# Global singleton cache for performance
_global_i18n_cache: Dict[str, I18n] = {}


def get_i18n(language: str = "en", plugin_name: Optional[str] = None) -> I18n:
    """Get or create a cached I18n instance."""
    language = normalize_language(language)
    cache_key = f"{language}:{plugin_name or 'core'}"
    if cache_key not in _global_i18n_cache:
        _global_i18n_cache[cache_key] = I18n(language=language,
                                             plugin_name=plugin_name)
    return _global_i18n_cache[cache_key]


def make_t(plugin_name: Optional[str] = None):
    """Return a callable bound to the active language (and plugin catalog).

    Used by plugin modules::

        from src.i18n import make_t
        _i18n_t = make_t("todo")
        _i18n_t("todo_updated", "待办已更新", count=3)
    """
    def translate(key: str, default: Optional[str] = None, *args: Any,
                  **kwargs) -> str:
        return get_i18n(_LANGUAGE, plugin_name).t(key, default, *args, **kwargs)

    return translate


# Core-catalog shortcut: ``from src.i18n import t``.
t = make_t()


def clear_cache():
    _global_i18n_cache.clear()
