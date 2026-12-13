"""The i18n layer must cover every user-visible string in the code base.

Two kinds of guarantees are pinned here:

* runtime behaviour -- language normalisation, the plugin -> core -> default
  fallback chain, and placeholder substitution that never raises;
* catalog integrity -- every ``_i18n_t("key", "中文")`` reference has an entry
  in both catalogs, the Chinese entry still matches the literal it replaced
  (so an edited string cannot silently keep a stale translation), the two
  catalogs expose the same keys, and no English value leaked Chinese text.

The audit walks the sources, so a new plugin that forgets its catalog fails
here instead of shipping half-translated output.
"""
from __future__ import annotations

import ast
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.i18n import (I18n, clear_cache, current_language, get_i18n, make_t,
                      normalize_language, set_language)

ROOT = Path(__file__).resolve().parents[1]
HAN = re.compile(r"[\u4e00-\u9fff]")

# Modules that carry the language plumbing itself rather than translatable text.
_SKIP_STEMS = {"i18n"}


def _namespace_of(path: Path):
    rel = path.relative_to(ROOT).parts
    if rel[0] == "src":
        return "core"
    if rel == ("main.py",):
        return "core"
    return path.stem if len(rel) == 2 else rel[1]


def _catalog(namespace: str, language: str) -> dict:
    if namespace == "core":
        path = ROOT / "src" / "i18n" / f"{language}.json"
    else:
        path = ROOT / "plugins" / "i18n" / namespace / f"{language}.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _source_files():
    yield ROOT / "main.py"
    for base in (ROOT / "src", ROOT / "plugins"):
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            if "i18n" in path.relative_to(ROOT).parts:
                continue
            if path.stem in _SKIP_STEMS:
                continue
            yield path


def _i18n_calls():
    """Yield ``(namespace, key, default, file, line)`` for every lookup."""
    for path in _source_files():
        namespace = _namespace_of(path)
        if namespace is None:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else ""
            if name != "_i18n_t" or len(node.args) < 2:
                continue
            key, default = node.args[0], node.args[1]
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                continue
            text = default.value if isinstance(default, ast.Constant) else None
            if not isinstance(text, str):
                # Template of a rewritten f-string.
                continue
            yield namespace, key.value, text, path, node.lineno


class NormalizeTest(unittest.TestCase):
    def test_aliases(self):
        self.assertEqual(normalize_language("zh"), "zh-CN")
        self.assertEqual(normalize_language("zh_CN"), "zh-CN")
        self.assertEqual(normalize_language("zh-TW"), "zh-CN")
        self.assertEqual(normalize_language("en-US"), "en")
        self.assertEqual(normalize_language(None), "zh-CN")
        self.assertEqual(normalize_language(""), "zh-CN")

    def test_set_language_drives_bindings(self):
        translate = make_t("todo")
        try:
            set_language("zh-CN")
            chinese = translate("todo_851c3bbea3", "需要内容")
            set_language("en")
            self.assertEqual(current_language(), "en")
            english = translate("todo_851c3bbea3", "需要内容")
            self.assertNotEqual(chinese, english)
            self.assertFalse(HAN.search(english))
        finally:
            set_language("zh-CN")
            clear_cache()


class FallbackTest(unittest.TestCase):
    def test_missing_key_falls_back_to_default(self):
        i18n = I18n("en")
        self.assertEqual(i18n.t("definitely_missing_key", "默认文本"),
                         "默认文本")
        self.assertEqual(i18n.t("definitely_missing_key"), "definitely_missing_key")

    def test_plugin_catalog_falls_back_to_core(self):
        # ``loading_plugins`` lives only in the core catalog.
        i18n = get_i18n("en", "todo")
        self.assertNotEqual(i18n.t("loading_plugins", "x"), "x")

    def test_english_catalog_is_loaded(self):
        i18n = get_i18n("en")
        value = i18n.t("main_577a9a6810", "fallback")
        self.assertNotEqual(value, "fallback")


class LanguageFallbackTest(unittest.TestCase):
    """Missing keys use another available language before English."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.core = self.base / "src" / "i18n"
        self.plugin = self.base / "plugins" / "i18n" / "demo"
        self.core.mkdir(parents=True)
        self.plugin.mkdir(parents=True)
        self.patch = patch("src.i18n._BASE_DIR", self.base)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def write(self, directory, language, values):
        (directory / f"{language}.json").write_text(
            json.dumps(values, ensure_ascii=False), encoding="utf-8")

    def test_requested_language_wins(self):
        self.write(self.core, "fr", {"greeting": "Bonjour"})
        self.write(self.core, "de", {"greeting": "Hallo"})
        self.write(self.core, "en", {"greeting": "Hello"})
        self.assertEqual(I18n("fr").t("greeting"), "Bonjour")

    def test_other_language_precedes_english_and_is_deterministic(self):
        self.write(self.core, "de", {"only_de": "Hallo", "shared": "Deutsch"})
        self.write(self.core, "fr", {"only_fr": "Salut", "shared": "Français"})
        self.write(self.core, "en", {"only_de": "Hello", "only_fr": "Hello",
                                    "shared": "English"})
        i18n = I18n("es")
        self.assertEqual(i18n.t("only_de"), "Hallo")
        self.assertEqual(i18n.t("only_fr"), "Salut")
        self.assertEqual(i18n.t("shared"), "Deutsch")

    def test_english_is_used_when_no_other_language_has_key(self):
        self.write(self.core, "de", {"other": "Andere"})
        self.write(self.core, "en", {"english_only": "English"})
        self.assertEqual(I18n("fr").t("english_only"), "English")

    def test_missing_requested_catalog_still_uses_fallbacks(self):
        self.write(self.core, "en", {"hello": "Hello"})
        self.assertEqual(I18n("ja").t("hello"), "Hello")

    def test_missing_everywhere_returns_key(self):
        self.write(self.core, "fr", {"other": "Autre"})
        self.assertEqual(I18n("fr").t("missing_key"), "missing_key")

    def test_plugin_namespace_precedence_is_preserved(self):
        self.write(self.core, "fr", {"plugin_first": "Core français",
                                    "core_only": "Core only"})
        self.write(self.plugin, "en", {"plugin_first": "Plugin English"})
        i18n = I18n("fr", "demo")
        self.assertEqual(i18n.t("plugin_first"), "Plugin English")
        self.assertEqual(i18n.t("core_only"), "Core only")

    def test_frontend_fallbacks_exclude_active_and_put_english_last(self):
        self.write(self.core, "fr", {"active": "Actif", "shared": "Français"})
        self.write(self.core, "de", {"shared": "Deutsch", "only_de": "Deutsch"})
        self.write(self.core, "en", {"shared": "English", "only_en": "English"})
        i18n = I18n("fr")
        self.assertEqual(i18n.get_fallbacks(),
                         {"shared": "Deutsch", "only_de": "Deutsch",
                          "only_en": "English"})
        self.assertEqual(i18n.get_all()["active"], "Actif")

    def test_reload_detects_new_fallback_catalog(self):
        self.write(self.core, "fr", {"active": "Actif"})
        i18n = I18n("fr")
        before = i18n.catalog_stamp()
        self.write(self.core, "de", {"new_key": "Neu"})
        self.assertNotEqual(i18n.catalog_stamp(), before)
        i18n.reload()
        self.assertEqual(i18n.t("new_key"), "Neu")


class FormattingTest(unittest.TestCase):
    def test_named_and_positional(self):
        i18n = I18n("en")
        self.assertEqual(i18n.t("greeting", "hello {name}", name="Chiyuki"),
                         "hello Chiyuki")
        self.assertEqual(i18n.t("two", "{0} of {1}", 1, 4), "1 of 4")

    def test_malformed_placeholder_does_not_raise(self):
        i18n = I18n("en")
        self.assertEqual(i18n.t("broken", "done {oops"), "done {oops")

    def test_unknown_placeholder_kwarg_keeps_template(self):
        i18n = I18n("en")
        self.assertEqual(i18n.t("needs", "hi {name}", other=1), "hi {name}")


class CatalogIntegrityTest(unittest.TestCase):
    """Static audit: the catalogs must match the code that uses them."""

    @classmethod
    def setUpClass(cls):
        cls.calls = list(_i18n_calls())

    def test_sources_are_actually_wired(self):
        self.assertGreater(len(self.calls), 1000)

    def test_every_reference_has_a_zh_entry_matching_its_literal(self):
        bad = []
        for namespace, key, text, path, line in self.calls:
            zh = _catalog(namespace, "zh-CN") or _catalog("core", "zh-CN")
            if key not in zh:
                bad.append(f"{path.relative_to(ROOT)}:{line} missing zh key {key}")
            elif zh[key] != text:
                bad.append(f"{path.relative_to(ROOT)}:{line} stale zh for {key}: "
                           f"{zh[key]!r} != {text!r}")
        self.assertEqual(bad, [])

    def test_every_reference_has_an_en_entry(self):
        bad = []
        for namespace, key, _text, path, line in self.calls:
            en = _catalog(namespace, "en") or _catalog("core", "en")
            if key not in en:
                bad.append(f"{path.relative_to(ROOT)}:{line} missing en key {key}")
        self.assertEqual(bad, [])

    def test_catalogs_have_the_same_keys(self):
        namespaces = ["core"] + sorted(
            p.name for p in (ROOT / "plugins" / "i18n").iterdir() if p.is_dir())
        for namespace in namespaces:
            zh = set(_catalog(namespace, "zh-CN"))
            en = set(_catalog(namespace, "en"))
            self.assertEqual(zh - en, set(), f"{namespace} missing en keys")
            self.assertEqual(en - zh, set(), f"{namespace} has orphan en keys")

    def test_no_chinese_left_in_english_catalog(self):
        namespaces = ["core"] + sorted(
            p.name for p in (ROOT / "plugins" / "i18n").iterdir() if p.is_dir())
        leaks = []
        for namespace in namespaces:
            for key, value in _catalog(namespace, "en").items():
                if HAN.search(value):
                    leaks.append(f"{namespace}:{key} -> {value!r}")
        self.assertEqual(leaks, [])

    def test_no_translatable_literal_bypasses_i18n(self):
        """Every Chinese literal outside comments/docstrings goes through i18n.

        The rewriter (``scripts/i18n_extract.py``) already leaves structural
        values alone -- comparison operands, dict keys, regex patterns -- and
        those are the only places a literal may still appear raw. Rather than
        duplicating its rule set here, this test asserts that re-running the
        scan finds nothing to rewrite.
        """
        self.assertEqual(self._pending_scan(), 0)

    @staticmethod
    def _pending_scan() -> int:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "i18n_extract", ROOT / "scripts" / "i18n_extract.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        pending = 0
        for path in module.iter_files():
            result = module.collect_file(path)
            if result:
                pending += len(result[1])
        return pending


class FrontendCatalogTest(unittest.TestCase):
    """The React bundle reads ``window.CHIYUKI_I18N`` from the WebUI catalog."""

    KEY = re.compile(r"""\bt\(\s*['"]([A-Za-z0-9_]+)['"]""")

    def _frontend_keys(self):
        keys = {}
        for path in (ROOT / "web" / "src").rglob("*"):
            if path.suffix not in (".ts", ".tsx"):
                continue
            text = path.read_text(encoding="utf-8")
            for match in self.KEY.finditer(text):
                keys.setdefault(match.group(1), path)
        return keys

    def test_frontend_key_has_a_translation(self):
        keys = self._frontend_keys()
        self.assertGreater(len(keys), 500)
        en = _catalog("web_ui", "en") or _catalog("core", "en")
        missing = sorted(k for k in keys if k not in en)
        self.assertEqual(missing, [], f"WebUI bundle keys without English: {missing}")

    def test_frontend_english_has_no_chinese(self):
        leaks = [(k, v) for k, v in (_catalog("web_ui", "en")).items()
                 if HAN.search(v)]
        self.assertEqual(leaks, [])


if __name__ == "__main__":
    unittest.main()
