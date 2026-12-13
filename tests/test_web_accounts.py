"""Unit tests for the WebUI account store (stdlib ``unittest``).

Run with::

    python -m unittest tests.test_web_accounts -v
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import web_accounts  # noqa: E402
from src.web_accounts import AccountError, AccountStore  # noqa: E402


class AccountStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = AccountStore(Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    # ---------------------------------------------------------------- hashing

    def test_password_hash_roundtrip(self):
        stored = web_accounts.hash_password("s3cret-pass")
        self.assertTrue(stored.startswith("pbkdf2_sha256$"))
        self.assertTrue(web_accounts.verify_password("s3cret-pass", stored))
        self.assertFalse(web_accounts.verify_password("wrong", stored))
        self.assertFalse(web_accounts.verify_password("", stored))

    def test_hash_is_salted(self):
        self.assertNotEqual(web_accounts.hash_password("same"),
                            web_accounts.hash_password("same"))

    def test_short_password_rejected(self):
        with self.assertRaises(AccountError):
            web_accounts.validate_password("123")

    def test_bad_username_rejected(self):
        for name in ("", "a", "bad name", "../etc", "x" * 40):
            with self.assertRaises(AccountError):
                web_accounts.validate_username(name)
        self.assertEqual(web_accounts.validate_username("Richard_C-1.2"),
                         "Richard_C-1.2")

    # --------------------------------------------------------------- accounts

    def test_first_account_is_admin(self):
        first = self.store.create("alice", "password1")
        second = self.store.create("bob", "password2")
        self.assertEqual(first["role"], web_accounts.ROLE_ADMIN)
        self.assertEqual(second["role"], web_accounts.ROLE_USER)

    def test_duplicate_username_rejected(self):
        self.store.create("alice", "password1")
        with self.assertRaises(AccountError):
            self.store.create("ALICE", "password2")

    def test_verify_and_disable(self):
        self.store.create("alice", "password1")          # admin
        account = self.store.create("bob", "password2")  # regular user
        self.assertIsNotNone(self.store.verify("bob", "password2"))
        self.assertIsNone(self.store.verify("bob", "nope"))
        self.store.update(account["uid"], disabled=True)
        self.assertIsNone(self.store.verify("bob", "password2"))

    def test_last_admin_protected(self):
        admin = self.store.create("alice", "password1")
        with self.assertRaises(AccountError):
            self.store.delete(admin["uid"])
        with self.assertRaises(AccountError):
            self.store.update(admin["uid"], role=web_accounts.ROLE_USER)
        with self.assertRaises(AccountError):
            self.store.update(admin["uid"], disabled=True)

    def test_second_admin_allows_demotion(self):
        first = self.store.create("alice", "password1")
        self.store.create("bob", "password2", role=web_accounts.ROLE_ADMIN)
        self.assertIsNotNone(
            self.store.update(first["uid"], role=web_accounts.ROLE_USER))

    # ----------------------------------------------------------------- tokens

    def test_token_roundtrip(self):
        account = self.store.create("alice", "password1")
        token = self.store.issue_token(account)
        restored = self.store.verify_token(token)
        self.assertIsNotNone(restored)
        self.assertEqual(restored["uid"], account["uid"])

    def test_token_tamper_rejected(self):
        account = self.store.create("alice", "password1")
        token = self.store.issue_token(account)
        parts = token.split(".")
        parts[1] = "deadbeefdeadbeef"
        self.assertIsNone(self.store.verify_token(".".join(parts)))
        self.assertIsNone(self.store.verify_token("garbage"))
        self.assertIsNone(self.store.verify_token(""))

    def test_secret_is_stable_across_reads(self):
        # The key is persisted as hex text: a raw-bytes key could begin or end
        # with a whitespace byte, and the reader strips those, so issue and
        # verify would disagree (random logouts).
        first = self.store.secret()
        self.assertEqual(first, first.strip())
        self.assertEqual(len(first), 64)
        bytes.fromhex(first.decode("ascii"))
        again = AccountStore(Path(self._tmp.name)).secret()
        self.assertEqual(first, again)

    def test_password_change_invalidates_token(self):
        account = self.store.create("alice", "password1")
        token = self.store.issue_token(account)
        self.assertIsNotNone(self.store.verify_token(token))
        self.store.set_password(account["uid"], "password2")
        self.assertIsNone(self.store.verify_token(token))
        fresh = self.store.find(account["uid"])
        self.assertIsNotNone(self.store.verify_token(self.store.issue_token(fresh)))

    def test_token_expiry(self):
        account = self.store.create("alice", "password1")
        token = self.store.issue_token(account)
        parts = token.split(".")
        parts[2] = str(int(parts[2]) - 10 * 86400)  # backdate 10 days
        self.assertIsNone(self.store.verify_token(".".join(parts), days=1))
        self.assertIsNotNone(self.store.verify_token(token, days=30))

    # ------------------------------------------------------------ throttling

    def test_login_throttle(self):
        key = "1.2.3.4|alice"
        for _ in range(web_accounts.RATE_MAX_FAILURES):
            self.assertFalse(self.store.is_rate_limited(key))
            self.store.note_failure(key)
        self.assertTrue(self.store.is_rate_limited(key))
        self.store.clear_failures(key)
        self.assertFalse(self.store.is_rate_limited(key))


class StorageLayoutTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        from plugins.web_ui import storage
        self.storage = storage
        self._orig = (storage.DATA_DIR, storage.SESSIONS_DIR,
                      storage.INDEX_PATH, storage.USERS_DIR)
        base = Path(self._tmp.name)
        storage.DATA_DIR = base
        storage.SESSIONS_DIR = base / "sessions"
        storage.INDEX_PATH = base / "index.json"
        storage.USERS_DIR = base / "users"

    def tearDown(self):
        (self.storage.DATA_DIR, self.storage.SESSIONS_DIR,
         self.storage.INDEX_PATH, self.storage.USERS_DIR) = self._orig
        self._tmp.cleanup()

    def test_owner_directories_are_separate(self):
        self.storage.save_session("abc123", {"history": []}, "uid1")
        self.storage.save_session("abc123", {"history": []}, "uid2")
        self.assertTrue((self.storage.DATA_DIR / "users" / "uid1"
                         / "sessions" / "abc123.json").exists())
        self.assertTrue((self.storage.DATA_DIR / "users" / "uid2"
                         / "sessions" / "abc123.json").exists())
        self.assertFalse((self.storage.DATA_DIR / "sessions" / "abc123.json").exists())

    def test_index_is_per_owner(self):
        self.storage.save_index([{"id": "a"}], "uid1")
        self.storage.save_index([{"id": "b"}], "uid2")
        self.assertEqual([s["id"] for s in self.storage.load_index("uid1")], ["a"])
        self.assertEqual([s["id"] for s in self.storage.load_index("uid2")], ["b"])

    def test_path_traversal_rejected(self):
        with self.assertRaises(ValueError):
            self.storage.save_session("../../evil", {}, "uid1")
        with self.assertRaises(ValueError):
            self.storage.load_index("../uid2")


if __name__ == "__main__":
    unittest.main()
