"""Long-term-memory scope isolation.

A memory belongs to one scope: ``<conversation>@<platform>:<workspace>``. These
tests pin the boundaries that stop one workspace / frontend from inheriting
another's memories, and the switches that restore the old behaviour.

Run with::

    python -m unittest tests.test_ltm_scope_isolation -v
"""

import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plugins.long_term_memory.archive import LayeredArchive  # noqa: E402
from plugins.long_term_memory.atom_store import AtomStore  # noqa: E402
from plugins.long_term_memory.long_term import LongTermMemory  # noqa: E402
from plugins.long_term_memory.scopes import (  # noqa: E402
    compose_scope,
    parse_scope,
    workspace_tag,
)
from src.workspace import bind_workspace  # noqa: E402

WEB_MESSAGE = "<web_user>Admin</web_user>\n\n我们刚才说的那个插件叫什么？"
QQ_MESSAGE = (
    "你正在 QQ 群「测试群」(1129910544) 中聊天。\n"
    "群成员 Alice(10001): 早上好\n"
)


class _Embedder:
    """Only ``configured``/``embed`` are touched outside real retrieval."""

    configured = False

    def embed(self, text):  # pragma: no cover - not configured
        return [0.0]


def _build(tmp: Path, **overrides) -> LongTermMemory:
    store = AtomStore(str(tmp / "atoms.db"), str(tmp / "vectors.npy"))
    kwargs = dict(
        store=store,
        embedder=_Embedder(),
        summary_client=None,
        isolation_platform=True,
        isolation_workspace=True,
        legacy_scopes=True,
        share_global=True,
    )
    kwargs.update(overrides)
    return LongTermMemory(**kwargs)


class ScopeStringTests(unittest.TestCase):
    def test_compose_and_parse_round_trip(self):
        scope = compose_scope("person:web:Admin", "web", "proj-1a2b3c4d")
        self.assertEqual(scope, "person:web:Admin@web:proj-1a2b3c4d")
        self.assertEqual(
            parse_scope(scope), ("person:web:Admin", "web", "proj-1a2b3c4d"))

    def test_workspace_only_and_platform_only(self):
        self.assertEqual(
            compose_scope("group:1", "", "proj-1a2b3c4d"), "group:1@ws=proj-1a2b3c4d")
        self.assertEqual(compose_scope("group:1", "qq", ""), "group:1@qq")
        self.assertEqual(compose_scope("group:1"), "group:1")

    def test_parse_handles_legacy_scopes(self):
        self.assertEqual(parse_scope("group:1129910544"), ("group:1129910544", "", ""))
        self.assertEqual(parse_scope("global"), ("global", "", ""))

    def test_workspace_tag_is_stable_and_path_specific(self):
        a = workspace_tag("/tmp/projA")
        self.assertEqual(a, workspace_tag("/tmp/./projA"))
        self.assertNotEqual(a, workspace_tag("/tmp/projB"))
        self.assertTrue(a.startswith("projA-"))
        # The sanitised form must stay usable as an archive directory name.
        self.assertNotRegex(a, r"[^0-9A-Za-z._-]")
        self.assertLessEqual(len(a), 41)


class ResolveScopeTests(unittest.TestCase):
    def test_platform_and_workspace_are_encoded(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = _build(Path(tmp))
            web, web_person = memory.resolve_scope(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")
            qq, _ = memory.resolve_scope(
                QQ_MESSAGE, platform="qq", workspace="/tmp/projA")
            self.assertNotEqual(web, qq)
            self.assertIn("@web:", web)
            self.assertIn("@qq:", qq)
            self.assertTrue(web.startswith("person:web:Admin@web:"))
            self.assertTrue(qq.startswith("group:1129910544@qq:"))
            self.assertEqual(web_person, "Admin")

    def test_different_workspaces_get_different_scopes(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = _build(Path(tmp))
            a, _ = memory.resolve_scope(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")
            b, _ = memory.resolve_scope(
                WEB_MESSAGE, platform="web", workspace="/tmp/projB")
            same, _ = memory.resolve_scope(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")
            self.assertNotEqual(a, b)
            self.assertEqual(a, same)

    def test_same_platform_and_workspace_reuses_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = _build(Path(tmp))
            scope, _ = memory.resolve_scope(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")
            # The base conversation identity is unchanged; the suffix carries
            # the two isolation dimensions.
            self.assertEqual(memory.base_scope(WEB_MESSAGE), "person:web:Admin")
            self.assertEqual(parse_scope(scope)[0], "person:web:Admin")

    def test_bound_workspace_is_used_when_none_is_passed(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = _build(Path(tmp))
            with bind_workspace("/tmp/projA"):
                a, _ = memory.resolve_scope(WEB_MESSAGE, platform="web")
            with bind_workspace("/tmp/projB"):
                b, _ = memory.resolve_scope(WEB_MESSAGE, platform="web")
            self.assertNotEqual(a, b)
            self.assertEqual(a, memory.resolve_scope(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")[0])

    def test_disabled_dimensions_restore_legacy_strings(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = _build(
                Path(tmp), isolation_platform=False, isolation_workspace=False)
            scope, _ = memory.resolve_scope(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")
            self.assertEqual(scope, "person:web:Admin")
            qq, _ = memory.resolve_scope(QQ_MESSAGE, platform="qq")
            self.assertEqual(qq, "group:1129910544")

    def test_platform_detected_from_message_when_not_given(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = _build(Path(tmp))
            web, _ = memory.resolve_scope(WEB_MESSAGE, workspace="/tmp/projA")
            self.assertIn("@web:", web)


class AllowedScopesTests(unittest.TestCase):
    def test_legacy_base_scope_is_allowed_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = _build(Path(tmp))
            allowed = memory.allowed_scopes(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")
            self.assertIn("person:web:Admin@web:" + workspace_tag("/tmp/projA"),
                          {s for s in allowed})
            self.assertIn("person:web:Admin", allowed)

    def test_legacy_can_be_turned_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = _build(Path(tmp), legacy_scopes=False)
            allowed = memory.allowed_scopes(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")
            self.assertNotIn("person:web:Admin", allowed)
            # The shared global bucket is a separate switch and stays enabled.
            self.assertIn("global", allowed)

    def test_share_global_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            shared = _build(Path(tmp))
            allowed = shared.allowed_scopes(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")
            self.assertIn("global", allowed)

            iso_dir = Path(tmp) / "iso"
            isolated = _build(iso_dir, share_global=False)
            allowed = isolated.allowed_scopes(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")
            self.assertNotIn("global", allowed)

    def test_include_global_still_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = _build(Path(tmp), include_global=False, share_global=True)
            allowed = memory.allowed_scopes(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")
            self.assertNotIn("global", allowed)

    def test_cli_global_base_respects_share_global(self):
        """CLI 的 base scope 就是 global；关掉公共桶时它也不能被 legacy 放行。"""
        with tempfile.TemporaryDirectory() as tmp:
            memory = _build(Path(tmp), share_global=False)
            allowed = memory.allowed_scopes(
                "你好", platform="cli", workspace="/tmp/projA")
            self.assertNotIn("global", allowed)
            self.assertTrue(any(s.startswith("global@cli:") for s in allowed))

    def test_current_scope_reflects_last_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory = _build(Path(tmp))
            scope, _ = memory.resolve_scope(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")
            memory.allowed_scopes(
                WEB_MESSAGE, platform="web", workspace="/tmp/projA")
            self.assertEqual(memory.current_scope(), scope)
            self.assertEqual(memory.current_base_scope(), "person:web:Admin")
            self.assertIn(scope, memory.current_allowed_scopes())

    def test_concurrent_sessions_do_not_overwrite_each_other(self):
        """Two turns of the same persona must keep their own scope for tools."""
        with tempfile.TemporaryDirectory() as tmp:
            memory = _build(Path(tmp))
            results = {}

            def worker(name, workspace):
                memory.allowed_scopes(
                    WEB_MESSAGE, platform="web", workspace=workspace)
                time.sleep(0.05)  # let the other thread resolve in between
                results[name] = memory.current_scope()

            threads = [
                threading.Thread(target=worker, args=("a", "/tmp/projA")),
                threading.Thread(target=worker, args=("b", "/tmp/projB")),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertIn("@web:projA-", results["a"])
            self.assertIn("@web:projB-", results["b"])
            self.assertNotEqual(results["a"], results["b"])


class ArchiveFallbackTests(unittest.TestCase):
    def _memory_with_archive(self, tmp: Path, **overrides):
        memory = _build(tmp, **overrides)
        archive = LayeredArchive(tmp / "archive")
        memory.attach_archive(archive)
        return memory, archive

    def test_legacy_archive_is_still_recalled(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory, archive = self._memory_with_archive(
                Path(tmp) / "p", legacy_scopes=True)
            archive.append(
                "person:web:Admin", role="user", name="Admin",
                content="我答应明天把猫粮买回来",
                ts=datetime.now(),
            )
            memory.allowed_scopes(
                WEB_MESSAGE, platform="web", workspace=str(Path(tmp) / "projA"))
            text = memory.archive_context(
                WEB_MESSAGE + "\n还记得刚才我说过要买什么吗")
            self.assertIn("猫粮", text)

    def test_strict_mode_ignores_legacy_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory, archive = self._memory_with_archive(
                Path(tmp) / "p", legacy_scopes=False)
            archive.append(
                "person:web:Admin", role="user", name="Admin",
                content="我答应明天把猫粮买回来",
                ts=datetime.now(),
            )
            memory.allowed_scopes(
                WEB_MESSAGE, platform="web", workspace=str(Path(tmp) / "projA"))
            text = memory.archive_context(
                WEB_MESSAGE + "\n还记得刚才我说过要买什么吗")
            self.assertEqual(text, "")

    def test_record_turn_writes_isolated_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory, archive = self._memory_with_archive(Path(tmp) / "p")
            with bind_workspace(str(Path(tmp) / "projA")):
                memory.record_turn(WEB_MESSAGE, "记得呀")
            scopes = set((archive.stats().get("scopes") or {}).keys())
            self.assertEqual(len(scopes), 1)
            scope = scopes.pop()
            # Archive directories are sanitised: dots/colons become underscores.
            self.assertTrue(scope.startswith("person_web_Admin_web_"))
            # The isolated archive is reachable from the same workspace...
            with bind_workspace(str(Path(tmp) / "projA")):
                self.assertIn("记得呀", memory.archive_context(
                    WEB_MESSAGE + "\n刚才说了什么"))
            # ...but not from a different one.
            other = _build(Path(tmp) / "other")
            other.attach_archive(archive)
            with bind_workspace(str(Path(tmp) / "projB")):
                self.assertEqual(
                    other.archive_context(WEB_MESSAGE + "\n刚才说了什么"), "")

    def test_web_and_qq_archives_do_not_mix(self):
        with tempfile.TemporaryDirectory() as tmp:
            memory, archive = self._memory_with_archive(Path(tmp) / "p")
            with bind_workspace("/tmp/projA"):
                memory.record_turn(QQ_MESSAGE, "早上好呀")
            with bind_workspace("/tmp/projA"):
                memory.record_turn(WEB_MESSAGE, "说的是插件那件事")
            scopes = set((archive.stats().get("scopes") or {}).keys())
            self.assertEqual(len(scopes), 2)
            self.assertTrue(any(s.startswith("group_1129910544_qq_") for s in scopes))
            self.assertTrue(any(s.startswith("person_web_Admin_web_") for s in scopes))


if __name__ == "__main__":
    unittest.main(verbosity=2)
