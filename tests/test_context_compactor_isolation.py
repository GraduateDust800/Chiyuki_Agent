"""Scope isolation of the ``context_compactor`` workspace digests.

A digest belongs to a **scope** (platform + account + workspace). These tests
pin the three boundaries that keep summaries from leaking:

* platform: a WebUI conversation never sees QQ chats, even in the same folder;
* account:  two WebUI accounts never see each other, even in the same folder;
* workspace: different folders are always separate.

Plus the per-session switch (``ChatSession.workspace_digest``) and the v3 cache
round-trip.

Run with::

    python -m unittest tests.test_context_compactor_isolation -v
"""

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import plugins.context_compactor as compactor  # noqa: E402
from plugins.qq_adapter import workspace as qq_ws  # noqa: E402
from src.chat_workspace import ChatWorkspaceStore  # noqa: E402


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _digest_cfg(**overrides) -> dict:
    cfg = {
        "enabled": True,
        "platforms": ["web", "qq", "cli"],
        "isolation": {"platform": True, "account": True},
        "max_sessions": 12,
        "max_summary_chars": 100,
        "max_message_chars": 100,
        "max_transcript_chars": 1000,
        "temperature": 0.2,
        "max_tokens": 64,
        "max_cached_workspaces": 8,
    }
    cfg.update(overrides)
    return cfg


class _Session:
    """The few attributes the injection hook reads off a live session."""

    def __init__(self, umo: str, workspace: str, digest: bool = True):
        self.umo = umo
        self.workspace = workspace
        self.workspace_digest = digest


class ContextCompactorIsolationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)

        self.web = self.base / "Web"
        self.qq_data = self.base / "data" / "plugin_data" / "qq_adapter"
        self.project = self.base / "projects" / "chiyuki"
        self.other = self.base / "projects" / "other"
        self.project.mkdir(parents=True)
        self.other.mkdir(parents=True)

        # Two WebUI accounts, same project folder.
        self._write_web_account("u1", "s1", self.project)
        self._add_web_session("u1", "s4", self.project)
        self._write_web_account("u2", "s2", self.project)
        self._add_web_session("u2", "s3", self.project)
        # One legacy (pre-account) session in the same folder.
        _write(self.web / "index.json", {"sessions": [{
            "id": "legacy", "name": "legacy", "updated_at": "2026-11-16T09:00:00",
            "message_count": 1, "workspace_id": "w0",
        }]})
        _write(self.web / "workspaces.json", {"workspaces": [{
            "id": "w0", "name": "chiyuki", "path": str(self.project),
            "is_default": True,
        }]})
        _write(self.web / "sessions" / "legacy.json",
               {"history": [{"role": "user", "content": "old"}]})

        # QQ chats, neither of them in the project folder yet.
        self.qq_root = self.base / "qq-workspaces"
        self.qq_store = ChatWorkspaceStore(
            str(self.qq_root),
            store_path=str(self.base / "qq-workspaces.json"),
            create=False,
        )
        self._write_qq_session("group:111", 1)
        self._write_qq_session("group:222", 2)

        self._patches = [
            mock.patch.object(compactor, "_PROJECT_ROOT", self.base),
            mock.patch.object(compactor, "_WEB_DATA_DIR", self.web),
            mock.patch.object(qq_ws, "_STORE", self.qq_store),
        ]
        for patcher in self._patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.plugin = compactor.ContextCompactorPlugin()
        self.plugin._config = {
            "workspace_digest": _digest_cfg(),
            "cooldown_seconds": 0,
        }
        self.plugin._summary_client = mock.Mock()
        self.plugin._workspace_cache = {}
        self.plugin._digest_fail = {}
        self.plugin._digest_pending = set()
        self.plugin._digest_lock = threading.Lock()

    # ------------------------------------------------------------- fixtures

    def _write_web_account(self, uid: str, sid: str, workspace: Path) -> None:
        root = self.web / "users" / uid
        _write(root / "index.json", {"sessions": [{
            "id": sid,
            "name": f"session-{sid}",
            "updated_at": "2026-11-16T10:00:00",
            "message_count": 2,
            "workspace_id": "w1",
        }]})
        _write(root / "workspaces.json", {"workspaces": [{
            "id": "w1",
            "name": workspace.name,
            "path": str(workspace),
            "is_default": True,
        }]})
        _write(root / "sessions" / f"{sid}.json",
               {"history": [{"role": "user", "content": f"hello from {sid}"}]})

    def _add_web_session(self, uid: str, sid: str, workspace: Path) -> None:
        root = self.web / "users" / uid
        index = json.loads((root / "index.json").read_text(encoding="utf-8"))
        index["sessions"].append({
            "id": sid,
            "name": f"session-{sid}",
            "updated_at": "2026-11-16T11:00:00",
            "message_count": 1,
            "workspace_id": "w1",
        })
        _write(root / "index.json", index)
        _write(root / "sessions" / f"{sid}.json",
               {"history": [{"role": "user", "content": f"hello from {sid}"}]})

    def _write_qq_session(self, key: str, index: int) -> None:
        _write(self.qq_data / "sessions" / f"{key.replace(':', '_')}.json", {
            "key": key,
            "updated_at": f"2026-11-16T0{index}:00:00",
            "history": [{"role": "user", "content": f"message in {key}"}],
        })

    def _ids(self, workspace: str, current: str, cfg=None,
             platform=None, owner=compactor._ANY_OWNER) -> list:
        entries = self.plugin._workspace_sessions(
            workspace, current, cfg or _digest_cfg(),
            platform=platform, owner=owner)
        return [entry["id"] for entry in entries]

    # ----------------------------------------------------------- platforms

    def test_web_session_does_not_see_a_qq_chat_in_the_same_folder(self):
        self.qq_store.set("group:111", str(self.project))
        ids = self._ids(str(self.project), "s9", platform="web", owner="u1")
        self.assertEqual(sorted(ids), ["s1", "s4"])
        self.assertTrue(all(not str(i).startswith("group:") for i in ids))

    def test_qq_session_does_not_see_web_sessions_in_the_same_folder(self):
        self.qq_store.set("group:111", str(self.project))
        ids = self._ids(str(self.project), "group:111", platform="qq")
        self.assertEqual(ids, [])

    def test_platform_isolation_can_be_disabled(self):
        self.qq_store.set("group:111", str(self.project))
        cfg = _digest_cfg(isolation={"platform": False, "account": True})
        ids = self._ids(str(self.project), "s9", cfg=cfg,
                        platform="web", owner="u1")
        self.assertEqual(sorted(ids), ["group:111", "s1", "s4"])

    # ------------------------------------------------------------ accounts

    def test_web_accounts_do_not_see_each_other(self):
        self.assertEqual(
            sorted(self._ids(str(self.project), "s9", platform="web", owner="u1")),
            ["s1", "s4"])
        self.assertEqual(
            sorted(self._ids(str(self.project), "s9", platform="web", owner="u2")),
            ["s2", "s3"])

    def test_legacy_owner_none_still_filters(self):
        # ``None`` is a real owner (the legacy store), not "no filter".
        ids = self._ids(str(self.project), "zzz", platform="web", owner=None)
        self.assertEqual(ids, ["legacy"])

    def test_account_isolation_can_be_disabled(self):
        cfg = _digest_cfg(isolation={"platform": True, "account": False})
        ids = self._ids(str(self.project), "s9", cfg=cfg, platform="web")
        self.assertEqual(sorted(ids), ["legacy", "s1", "s2", "s3", "s4"])

    def test_unknown_owner_fails_closed(self):
        # No session file for "nope" in any account dir → no injection at all.
        session = _Session("web:session:nope", str(self.project))
        self.assertEqual(self.plugin._workspace_digest(_digest_cfg(), session=session), "")

    def test_account_owner_is_resolved_from_session_file(self):
        self.assertEqual(self.plugin._web_owner_of("s1"), "u1")
        self.assertEqual(self.plugin._web_owner_of("s2"), "u2")
        self.assertIsNone(self.plugin._web_owner_of("legacy"))
        self.assertIs(self.plugin._web_owner_of("missing"), compactor._UNKNOWN_OWNER)

    # ----------------------------------------------------------- workspaces

    def test_different_workspaces_never_share(self):
        self.assertEqual(self._ids(str(self.other), "s1",
                                   platform="web", owner="u1"), [])

    def test_scope_key_separates_every_dimension(self):
        web_u1 = compactor._scope_key("web", "u1", "/p", True, True)
        web_u2 = compactor._scope_key("web", "u2", "/p", True, True)
        qq_u1 = compactor._scope_key("qq", "u1", "/p", True, True)
        other_ws = compactor._scope_key("web", "u1", "/q", True, True)
        self.assertEqual(len({web_u1, web_u2, qq_u1, other_ws}), 4)
        # Both isolation switches off → one scope per workspace.
        self.assertEqual(
            compactor._scope_key("web", "u1", "/p", False, False),
            compactor._scope_key("qq", "u2", "/p", False, False),
        )

    # -------------------------------------------------------- session switch

    def test_session_switch_suppresses_injection(self):
        session = _Session("web:session:s1", str(self.project), digest=False)
        with mock.patch.object(compactor, "get_active_session", return_value=session):
            self.assertIsNone(self.plugin._on_system_injections())

    def test_session_switch_on_uses_the_normal_path(self):
        session = _Session("web:session:s1", str(self.project), digest=True)
        self.plugin._workspace_digest = mock.Mock(return_value="<workspace_sessions/>")
        with mock.patch.object(compactor, "get_active_session", return_value=session):
            self.assertEqual(self.plugin._on_system_injections(),
                             "<workspace_sessions/>")
        self.plugin._workspace_digest.assert_called_once()

    # --------------------------------------------------------------- cache

    def test_cache_roundtrip_keeps_scope_and_iso(self):
        cache_path = self.base / "digests.json"
        scope = compactor._scope_key("web", "u1", str(self.project), True, True)
        self.plugin._workspace_cache[scope] = {
            "fingerprint": "abc",
            "generated_at": "2026-11-18T10:00:00",
            "text": "<workspace_sessions/>",
            "sessions": {},
            "platform": "web",
            "owner": "u1",
            "workspace": str(self.project),
        }
        with mock.patch.object(compactor, "_DIGEST_CACHE_PATH", cache_path):
            self.plugin._save_digest_cache()
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["version"], 3)

            fresh = compactor.ContextCompactorPlugin()
            fresh._file_cache = {}
            fresh._load_digest_cache()
            self.assertIn(scope, fresh._workspace_cache)
            self.assertEqual(
                fresh._workspace_cache[scope]["text"], "<workspace_sessions/>")

    def test_legacy_v2_cache_is_readable(self):
        cache_path = self.base / "digests-v2.json"
        cache_path.write_text(json.dumps({
            "version": 2,
            "workspaces": {str(self.project): {"text": "legacy text"}},
        }), encoding="utf-8")
        with mock.patch.object(compactor, "_DIGEST_CACHE_PATH", cache_path):
            plugin = compactor.ContextCompactorPlugin()
            plugin._file_cache = {}
            plugin._load_digest_cache()
        legacy_scope = compactor._scope_key("", None, str(self.project), False, False)
        self.assertIn(legacy_scope, plugin._workspace_cache)
        self.assertEqual(plugin._workspace_cache[legacy_scope]["text"], "legacy text")

    # ------------------------------------------------------------ digest text

    def test_digest_entries_are_stamped_per_scope(self):
        self.qq_store.set("group:111", str(self.project))
        entries = self.plugin._workspace_sessions(
            str(self.project), "s9", _digest_cfg(), platform="web", owner="u1")
        self.assertEqual(sorted(e["id"] for e in entries), ["s1", "s4"])
        fp_web = self.plugin._workspace_fingerprint(
            compactor._scope_key("web", "u1", str(self.project), True, True),
            entries, _digest_cfg())
        fp_qq = self.plugin._workspace_fingerprint(
            compactor._scope_key("qq", "", str(self.project), True, True),
            entries, _digest_cfg())
        self.assertNotEqual(fp_web, fp_qq)

    def test_cached_text_is_returned_for_the_right_scope_only(self):
        cfg = _digest_cfg()
        session = _Session("web:session:s1", str(self.project))
        entries = self.plugin._workspace_sessions(
            str(self.project), "s1", cfg, platform="web", owner="u1")
        scope = compactor._scope_key("web", "u1", str(self.project), True, True)
        self.plugin._workspace_cache[scope] = {
            "fingerprint": self.plugin._workspace_fingerprint(scope, entries, cfg),
            "text": "<workspace_sessions>cached</workspace_sessions>",
            "generated_at": "2026-11-18T10:00:00",
        }
        self.assertEqual(
            self.plugin._workspace_digest(cfg, session=session),
            "<workspace_sessions>cached</workspace_sessions>")

        # Same folder, another account: different scope → no cached text.
        other = _Session("web:session:s2", str(self.project))
        with mock.patch.object(self.plugin, "_schedule_digest_build") as schedule:
            self.assertEqual(self.plugin._workspace_digest(cfg, session=other), "")
        schedule.assert_called_once()


if __name__ == "__main__":
    unittest.main()
