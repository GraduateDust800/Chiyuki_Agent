"""Account store for the WebUI (and any panel that wants to reuse it).

The WebUI used to be single-user: anyone who could reach the port saw every
session. This module provides the minimum needed for real accounts without
pulling in a dependency:

* JSON persistence under ``data/plugin_data/Web/accounts.json`` (atomic write,
  process-wide lock, same style as the rest of the project's storage).
* PBKDF2-SHA256 password hashing with a per-account random salt.
* Stateless signed cookies (``v1.<uid>.<iat>.<pwd_ver>.<hmac>``) so a login
  survives a restart and a password change invalidates old cookies.
* Roles (``admin`` / ``user``), a first-account-is-admin rule and a tiny
  login throttle.

Nothing here knows about FastAPI, Socket.IO or the WebUI config file: it is
plain data plus crypto so it can be unit-tested and reused by other plugins.
"""

from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data" / "plugin_data" / "Web"
ACCOUNTS_PATH = DATA_DIR / "accounts.json"
SECRET_PATH = DATA_DIR / "auth_secret"

COOKIE_NAME = "chiyuki_auth"
TOKEN_VERSION = "v1"

# Profile pictures are small by design: they are served to the SPA on every
# page load, so keep them well below the attachment limit.
MAX_AVATAR_BYTES = 2 * 1024 * 1024
AVATAR_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp")

PBKDF2_ITERATIONS = 210_000
_MIN_PASSWORD = 6
_MAX_PASSWORD = 256
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{2,32}$")
UID_RE = re.compile(r"^[A-Za-z0-9]{4,64}$")

ROLE_ADMIN = "admin"
ROLE_USER = "user"
_ROLES = (ROLE_ADMIN, ROLE_USER)

# 5 failures within 5 minutes locks the (ip, username) pair for 5 minutes.
RATE_WINDOW = 300
RATE_MAX_FAILURES = 5


class AccountError(ValueError):
    """Raised when an account operation is rejected (bad name, weak pw, ...)."""


# --------------------------------------------------------------- password hash

def hash_password(password: str, *, iterations: int = PBKDF2_ITERATIONS) -> str:
    """Return ``pbkdf2_sha256$<iterations>$<salt>$<hash>``."""
    if not isinstance(password, str) or not password:
        raise AccountError("password is required")
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("ascii"), int(iterations)
    )
    return f"pbkdf2_sha256${int(iterations)}${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time check of ``password`` against a stored hash."""
    if not password or not stored:
        return False
    try:
        algo, iterations, salt, expected = str(stored).split("$", 3)
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    try:
        rounds = int(iterations)
    except (TypeError, ValueError):
        return False
    if rounds <= 0:
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("ascii"), rounds
    ).hex()
    return hmac.compare_digest(digest, expected)


# ------------------------------------------------------------------- utilities

def validate_username(username: str) -> str:
    name = (username or "").strip()
    if not USERNAME_RE.match(name):
        raise AccountError(
            _i18n_t("web_accounts_595d48e9ad", "用户名需为 2-32 位字母、数字、下划线、点或连字符 "
            "(username must be 2-32 chars: letters, digits, _ . -)")
        )
    return name


def validate_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < _MIN_PASSWORD:
        raise AccountError(_i18n_t("web_accounts_1eec596947", "密码至少需要 {0} 个字符 (password must be at least {1} chars)", (_MIN_PASSWORD), (_MIN_PASSWORD)))
    if len(password) > _MAX_PASSWORD:
        raise AccountError(_i18n_t("web_accounts_dbfc5596a8", "密码太长 (password too long)"))
    return password


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


class AccountStore:
    """Thread-safe account store backed by one JSON file."""

    def __init__(self, data_dir: Optional[Path] = None):
        base = Path(data_dir) if data_dir else DATA_DIR
        self._base = base
        self._accounts_path = base / "accounts.json"
        self._secret_path = base / "auth_secret"
        self._lock = threading.RLock()
        self._failures: Dict[str, List[float]] = {}

    # ------------------------------------------------------------- persistence

    def _read(self) -> List[dict]:
        path = self._accounts_path
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
        records = data.get("accounts") if isinstance(data, dict) else None
        if not isinstance(records, list):
            return []
        return [r for r in records if isinstance(r, dict) and r.get("uid")]

    def _write(self, records: List[dict]) -> None:
        self._accounts_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._accounts_path.with_suffix(".tmp")
        payload = {"version": 1, "accounts": records}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self._accounts_path)

    # ------------------------------------------------------------------ secret

    def secret(self) -> bytes:
        """HMAC key for login cookies, generated once and kept at 0600."""
        path = self._secret_path
        try:
            if path.exists():
                raw = path.read_bytes().strip()
                if len(raw) >= 32:
                    return raw
        except OSError:
            pass
        with self._lock:
            try:
                if path.exists():
                    raw = path.read_bytes().strip()
                    if len(raw) >= 32:
                        return raw
            except OSError:
                pass
            path.parent.mkdir(parents=True, exist_ok=True)
            # Hex text, not raw bytes: the reader strips surrounding
            # whitespace, and a random raw key can legitimately *start or end*
            # with a whitespace byte (\x09 \x0a \x0d \x20). That used to make
            # the freshly generated key differ from the one read back, so a
            # just-issued cookie failed verification (and tests flaked at
            # random). Hex is whitespace-free and still 256 bits.
            raw = secrets.token_hex(32).encode("ascii")
            path.write_bytes(raw)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            return raw

    # ----------------------------------------------------------------- queries

    def has_accounts(self) -> bool:
        with self._lock:
            return bool(self._read())

    def count(self) -> int:
        with self._lock:
            return len(self._read())

    def admin_count(self) -> int:
        with self._lock:
            return sum(1 for r in self._read()
                       if r.get("role") == ROLE_ADMIN and not r.get("disabled"))

    def find(self, uid: str) -> Optional[dict]:
        if not uid:
            return None
        with self._lock:
            for record in self._read():
                if record.get("uid") == uid:
                    return dict(record)
        return None

    def find_by_name(self, username: str) -> Optional[dict]:
        name = (username or "").strip().lower()
        if not name:
            return None
        with self._lock:
            for record in self._read():
                if str(record.get("username", "")).lower() == name:
                    return dict(record)
        return None

    def list_accounts(self) -> List[dict]:
        with self._lock:
            records = self._read()
        return [public_account(r) for r in records]

    # ----------------------------------------------------------------- writing

    def create(self, username: str, password: str,
               role: Optional[str] = None,
               display_name: str = "",
               uid: Optional[str] = None) -> dict:
        name = validate_username(username)
        validate_password(password)
        with self._lock:
            records = self._read()
            if any(str(r.get("username", "")).lower() == name.lower()
                   for r in records):
                raise AccountError(_i18n_t("web_accounts_830ea07f18", "用户名已被占用 (username already exists)"))
            if role is None:
                role = ROLE_ADMIN if not records else ROLE_USER
            if role not in _ROLES:
                raise AccountError(f"unknown role: {role}")
            record = {
                "uid": uid or secrets.token_hex(8),
                "username": name,
                "display_name": (display_name or "").strip() or name,
                "role": role,
                "password": hash_password(password),
                "pwd_ver": 1,
                "created_at": _now(),
                "updated_at": _now(),
                "last_login": "",
                "disabled": False,
            }
            records.append(record)
            self._write(records)
            return public_account(record)

    def update(self, uid: str, **fields) -> Optional[dict]:
        allowed = {"display_name", "role", "disabled"}
        with self._lock:
            records = self._read()
            for record in records:
                if record.get("uid") != uid:
                    continue
                if "role" in fields:
                    role = fields["role"]
                    if role not in _ROLES:
                        raise AccountError(f"unknown role: {role}")
                    if role != ROLE_ADMIN and record.get("role") == ROLE_ADMIN:
                        if self._admin_total(records) <= 1:
                            raise AccountError(_i18n_t("web_accounts_114c9c480a", "不能降级最后一个管理员 "
                                               "(cannot demote the last admin)"))
                    record["role"] = role
                if "disabled" in fields:
                    disabled = bool(fields["disabled"])
                    if disabled and record.get("role") == ROLE_ADMIN:
                        if self._admin_total(records) <= 1:
                            raise AccountError(_i18n_t("web_accounts_a9abe1fc08", "不能禁用最后一个管理员 "
                                               "(cannot disable the last admin)"))
                    record["disabled"] = disabled
                if "display_name" in fields:
                    value = str(fields["display_name"] or "").strip()
                    record["display_name"] = value or record.get("username", "")
                record["updated_at"] = _now()
                self._write(records)
                return public_account(record)
        return None

    def delete(self, uid: str) -> bool:
        with self._lock:
            records = self._read()
            target = next((r for r in records if r.get("uid") == uid), None)
            if target is None:
                return False
            if target.get("role") == ROLE_ADMIN and self._admin_total(records) <= 1:
                raise AccountError(_i18n_t("web_accounts_a6e01c14cb", "不能删除最后一个管理员 "
                                   "(cannot delete the last admin)"))
            records = [r for r in records if r.get("uid") != uid]
            self._write(records)
        self.remove_avatar_files(uid)
        return True

    # ------------------------------------------------------------------ avatar

    @property
    def avatars_dir(self) -> Path:
        """Where per-account profile pictures live (``<base>/avatars``)."""
        return self._base / "avatars"

    def avatar_path(self, uid: str) -> Optional[Path]:
        """Absolute path of the account's avatar, or ``None`` when it has none.

        The stored field is a bare file name; anything that looks like a path
        is rejected so a tampered ``accounts.json`` cannot escape the folder.
        """
        record = self.find(uid)
        if record is None:
            return None
        name = str(record.get("avatar") or "")
        if not name or name.startswith(".") or "/" in name or "\\" in name:
            return None
        path = self.avatars_dir / name
        try:
            return path if path.is_file() else None
        except OSError:
            return None

    def set_avatar(self, uid: str, data: bytes, ext: str) -> Optional[dict]:
        """Store an avatar blob for ``uid`` and return the public account."""
        if not uid or not UID_RE.match(str(uid)):
            return None
        suffix = str(ext or "").strip().lower()
        if not suffix.startswith("."):
            suffix = "." + suffix
        if suffix not in AVATAR_EXTENSIONS:
            raise AccountError(_i18n_t("web_accounts_d809924372", "不支持的图片格式 (unsupported avatar format: {0})", (suffix)))
        if not data:
            raise AccountError(_i18n_t("web_accounts_bb2e242bed", "头像文件为空 (avatar is empty)"))
        if len(data) > MAX_AVATAR_BYTES:
            raise AccountError(_i18n_t("web_accounts_72a742601b", "头像不能超过 2 MB (avatar must be <= 2 MB)"))
        filename = f"{uid}{suffix}"
        with self._lock:
            records = self._read()
            for record in records:
                if record.get("uid") != uid:
                    continue
                directory = self.avatars_dir
                directory.mkdir(parents=True, exist_ok=True)
                target = directory / filename
                tmp = target.with_name(target.name + ".tmp")
                tmp.write_bytes(data)
                try:
                    os.chmod(tmp, 0o644)
                except OSError:
                    pass
                tmp.replace(target)
                self.remove_avatar_files(uid, keep=filename)
                record["avatar"] = filename
                # Sub-second stamp: it doubles as the browser cache buster, so
                # two uploads within the same second still refresh the <img>.
                record["avatar_updated_at"] = f"{time.time():.6f}"
                record["updated_at"] = _now()
                self._write(records)
                return public_account(record)
        return None

    def clear_avatar(self, uid: str) -> Optional[dict]:
        """Remove the account's avatar (file + record fields)."""
        if not uid:
            return None
        with self._lock:
            records = self._read()
            for record in records:
                if record.get("uid") != uid:
                    continue
                record.pop("avatar", None)
                record.pop("avatar_updated_at", None)
                record["updated_at"] = _now()
                self._write(records)
                self.remove_avatar_files(uid)
                return public_account(record)
        return None

    def remove_avatar_files(self, uid: str, keep: str = "") -> None:
        """Delete ``<uid>.<ext>`` files, optionally keeping one of them."""
        if not uid or not UID_RE.match(str(uid)):
            return
        directory = self.avatars_dir
        try:
            if not directory.is_dir():
                return
            for path in directory.glob(f"{uid}.*"):
                if keep and path.name == keep:
                    continue
                try:
                    path.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    @staticmethod
    def _admin_total(records: List[dict]) -> int:
        return sum(1 for r in records
                   if r.get("role") == ROLE_ADMIN and not r.get("disabled"))

    def set_password(self, uid: str, password: str) -> bool:
        """Set a new password (admin reset / self-service after old check)."""
        validate_password(password)
        with self._lock:
            records = self._read()
            for record in records:
                if record.get("uid") != uid:
                    continue
                record["password"] = hash_password(password)
                record["pwd_ver"] = int(record.get("pwd_ver") or 1) + 1
                record["updated_at"] = _now()
                self._write(records)
                return True
        return False

    def rename(self, uid: str, username: str) -> bool:
        name = validate_username(username)
        with self._lock:
            records = self._read()
            if any(r.get("uid") != uid
                   and str(r.get("username", "")).lower() == name.lower()
                   for r in records):
                raise AccountError(_i18n_t("web_accounts_830ea07f18", "用户名已被占用 (username already exists)"))
            for record in records:
                if record.get("uid") != uid:
                    continue
                record["username"] = name
                record["updated_at"] = _now()
                self._write(records)
                return True
        return False

    # -------------------------------------------------------------- auth flow

    def verify(self, username: str, password: str) -> Optional[dict]:
        record = self.find_by_name(username)
        if record is None:
            # Hash anyway so a missing user and a wrong password take the same
            # amount of time.
            verify_password(password or "", hash_password("timing-guard"))
            return None
        if record.get("disabled"):
            return None
        if not verify_password(password or "", record.get("password", "")):
            return None
        self.touch_login(record["uid"])
        return public_account(record)

    def touch_login(self, uid: str) -> None:
        with self._lock:
            records = self._read()
            for record in records:
                if record.get("uid") == uid:
                    record["last_login"] = _now()
                    self._write(records)
                    return

    # ------------------------------------------------------------ cookie token

    def issue_token(self, account: dict, *, days: int = 30) -> str:
        """Signed, stateless login cookie value."""
        uid = account.get("uid") or ""
        if not uid:
            raise AccountError("account has no uid")
        pwd_ver = int(account.get("pwd_ver") or 1)
        issued = int(time.time())
        body = f"{uid}.{issued}.{pwd_ver}"
        sig = hmac.new(self.secret(), body.encode("ascii"), hashlib.sha256).digest()
        return f"{TOKEN_VERSION}.{body}.{_b64(sig)}"

    def verify_token(self, token: str, *, days: int = 30) -> Optional[dict]:
        """Return the account for a valid cookie value, else ``None``."""
        if not token:
            return None
        parts = str(token).split(".")
        if len(parts) != 5 or parts[0] != TOKEN_VERSION:
            return None
        _, uid, issued, pwd_ver, sig = parts
        if not UID_RE.match(uid or ""):
            return None
        try:
            issued_at = int(issued)
            version = int(pwd_ver)
        except (TypeError, ValueError):
            return None
        max_age = max(60, int(days) * 86400)
        if issued_at > time.time() + 300 or time.time() - issued_at > max_age:
            return None
        body = f"{uid}.{issued}.{pwd_ver}"
        expected = hmac.new(self.secret(), body.encode("ascii"),
                            hashlib.sha256).digest()
        try:
            given = _unb64(sig)
        except Exception:
            return None
        if not hmac.compare_digest(expected, given):
            return None
        record = self.find(uid)
        if record is None or record.get("disabled"):
            return None
        if int(record.get("pwd_ver") or 1) != version:
            return None
        return public_account(record)

    # ------------------------------------------------------------ login throttle

    def is_rate_limited(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            hits = [t for t in self._failures.get(key, []) if now - t < RATE_WINDOW]
            self._failures[key] = hits
            return len(hits) >= RATE_MAX_FAILURES

    def note_failure(self, key: str) -> None:
        now = time.time()
        with self._lock:
            hits = [t for t in self._failures.get(key, []) if now - t < RATE_WINDOW]
            hits.append(now)
            self._failures[key] = hits

    def clear_failures(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


def public_account(record: dict) -> dict:
    """Strip secrets before an account leaves the process (API responses)."""
    if not isinstance(record, dict):
        return {}
    return {
        "uid": record.get("uid", ""),
        "username": record.get("username", ""),
        "display_name": record.get("display_name") or record.get("username", ""),
        "role": record.get("role") or ROLE_USER,
        "avatar": record.get("avatar") or "",
        "avatar_updated_at": record.get("avatar_updated_at") or "",
        "created_at": record.get("created_at", ""),
        "updated_at": record.get("updated_at", ""),
        "last_login": record.get("last_login", ""),
        "disabled": bool(record.get("disabled")),
    }


_default_store: Optional[AccountStore] = None
_store_lock = threading.Lock()


def get_store() -> AccountStore:
    """Process-wide store (the WebUI and panels share one accounts file)."""
    global _default_store
    with _store_lock:
        if _default_store is None:
            _default_store = AccountStore()
        return _default_store
