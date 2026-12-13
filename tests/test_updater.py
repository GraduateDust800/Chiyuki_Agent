"""Update checking against GitHub, without touching the network."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from src import updater

LOCAL_SHA = "b" * 40
REMOTE_SHA = "a" * 40


def fake_get(session, url, allow_404=False):
    if "releases/latest" in url:
        return {
            "tag_name": "v1.2.0",
            "name": "Chiyuki 1.2.0",
            "body": "## 新增\n- 更新检查",
            "html_url": "https://github.com/x/y/releases/v1.2.0",
            "published_at": "2026-12-01T00:00:00Z",
        }
    if "/commits/" in url:
        return {"sha": REMOTE_SHA}
    if "/commits?" in url:
        return [{"sha": REMOTE_SHA, "commit": {"message": "feat: new", "author": {}}}]
    if "/compare/" in url:
        return {
            "status": "behind",
            "behind_by": 2,
            "ahead_by": 0,
            "commits": [
                {"sha": REMOTE_SHA, "commit": {
                    "message": "feat: update checker\n\nbody",
                    "author": {"name": "Alice", "date": "2026-12-01T00:00:00Z"}}},
            ],
        }
    return None


class CheckUpdateTest(unittest.TestCase):
    def setUp(self):
        updater._CHECK_CACHE["at"] = 0.0
        updater._CHECK_CACHE["payload"] = None
        self.local = {
            "version": "1.0.0", "commit": LOCAL_SHA, "short_commit": LOCAL_SHA[:7],
            "branch": "main", "date": "", "subject": "", "dirty": False,
            "is_git": True, "repo": updater.REPO,
        }

    def _check(self):
        with patch.object(updater, "_session", return_value=object()), \
                patch.object(updater, "_get", side_effect=fake_get), \
                patch.object(updater, "current_info", return_value=self.local):
            return updater.check_update(force=True)

    def test_new_release_is_reported_with_changelog(self):
        result = self._check()
        self.assertTrue(result["success"], result)
        self.assertTrue(result["update_available"])
        self.assertIn("更新检查", result["changelog"])
        self.assertEqual(result["latest"]["tag"], "v1.2.0")

    def test_version_and_commit_are_returned_for_the_about_page(self):
        result = self._check()
        self.assertEqual(result["current"]["commit"], LOCAL_SHA)
        self.assertIn("checked_at", result)

    def test_remote_errors_are_returned_as_failure(self):
        with patch.object(updater, "_session", return_value=object()), \
                patch.object(updater, "_get", side_effect=RuntimeError("rate limit")), \
                patch.object(updater, "current_info", return_value=self.local):
            result = updater.check_update(force=True)
        self.assertFalse(result["success"])
        self.assertIn("rate limit", result["error"])

    def test_same_commit_means_up_to_date(self):
        self.local["commit"] = REMOTE_SHA
        with patch.object(updater, "_session", return_value=object()), \
                patch.object(updater, "_get", side_effect=fake_get), \
                patch.object(updater, "current_info", return_value=self.local):
            result = updater.check_update(force=True)
        self.assertFalse(result["update_available"])

    def test_second_check_uses_the_short_cache(self):
        first = self._check()
        with patch.object(updater, "_session", side_effect=AssertionError("no network")), \
                patch.object(updater, "current_info", return_value=self.local):
            second = updater.check_update(force=False)
        self.assertTrue(second["cached"])
        self.assertEqual(second["checked_at"], first["checked_at"])

    def test_start_update_is_rejected_while_running(self):
        updater._STATE.update({"status": "running"})
        try:
            self.assertFalse(updater.start_update()["ok"])
        finally:
            updater._STATE.update({"status": "idle"})


if __name__ == "__main__":
    unittest.main()
