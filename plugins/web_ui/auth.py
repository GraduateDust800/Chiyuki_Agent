"""Authentication glue for the WebUI.

``src/web_accounts.py`` owns the data and the crypto; this module owns the HTTP
and Socket.IO side of it: reading the login cookie, deciding whether a request
is allowed, and the small JSON API the SPA talks to.

Configuration lives in ``plugins/config/web/config.json`` under ``auth``::

    "auth": {
        "enabled": true,
        "allow_registration": true,
        "registration_code": "",
        "cookie_days": 30,
        "cookie_secure": false
    }

The section is stripped before the config is injected into the page, so a
registration code never reaches the browser.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional, Tuple

from src import web_accounts
from src.web_accounts import (COOKIE_NAME, ROLE_ADMIN, ROLE_USER, AccountError,
                              AccountStore)

DEFAULT_AUTH_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "allow_registration": True,
    "registration_code": "",
    "cookie_days": 30,
    "cookie_secure": False,
}

# Pseudo account used when accounts are disabled (``--no-web-auth``). ``uid``
# is ``None`` so it maps onto the legacy single-user session store.
LOCAL_ACCOUNT: Dict[str, Any] = {
    "uid": None,
    "username": "local",
    "display_name": "local",
    "role": ROLE_ADMIN,
    "disabled": False,
    "legacy": True,
}


def is_local(account: Optional[dict]) -> bool:
    return bool(account) and account.get("uid") in (None, "") \
        and account.get("legacy")


def resolve_enabled(no_web_auth: bool, config: Optional[dict]) -> bool:
    """Decide whether the account system is on.

    ``--no-web-auth`` wins over the config file; otherwise ``auth.enabled``
    (default ``True``) decides. Both paths restore the old single-user
    behaviour, so the two switches must not disagree.
    """
    if no_web_auth:
        return False
    cfg = config if isinstance(config, dict) else {}
    return bool(cfg.get("enabled", True))


class AuthManager:
    def __init__(self, config: Optional[dict] = None,
                 store: Optional[AccountStore] = None,
                 enabled: bool = True):
        self.store = store or web_accounts.get_store()
        self.config: Dict[str, Any] = dict(DEFAULT_AUTH_CONFIG)
        self.refresh(config)
        self.enabled = bool(enabled) and bool(self.config.get("enabled", True))
        self._last_seen: Dict[str, float] = {}

    # ------------------------------------------------------------------ config

    def refresh(self, config: Optional[dict]) -> None:
        cfg = dict(DEFAULT_AUTH_CONFIG)
        if isinstance(config, dict):
            for key in DEFAULT_AUTH_CONFIG:
                if key in config:
                    cfg[key] = config[key]
        self.config = cfg

    @property
    def allow_registration(self) -> bool:
        return bool(self.config.get("allow_registration", True))

    @property
    def cookie_days(self) -> int:
        try:
            return max(1, int(self.config.get("cookie_days", 30)))
        except (TypeError, ValueError):
            return 30

    @property
    def cookie_secure(self) -> bool:
        return bool(self.config.get("cookie_secure", False))

    @property
    def registration_code(self) -> str:
        return str(self.config.get("registration_code") or "").strip()

    # ------------------------------------------------------------------ cookie

    def cookie_params(self) -> Dict[str, Any]:
        return {
            "key": COOKIE_NAME,
            "httponly": True,
            "samesite": "lax",
            "path": "/",
            "max_age": self.cookie_days * 86400,
            "secure": self.cookie_secure,
        }

    def token_from_cookie_header(self, header: str) -> Optional[str]:
        for chunk in (header or "").split(";"):
            name, _, value = chunk.strip().partition("=")
            if name == COOKIE_NAME:
                return value.strip() or None
        return None

    def account_from_token(self, token: Optional[str]) -> Optional[dict]:
        if not self.enabled:
            return dict(LOCAL_ACCOUNT)
        return self.store.verify_token(token or "", days=self.cookie_days)

    def account_from_request(self, request) -> Optional[dict]:
        if not self.enabled:
            return dict(LOCAL_ACCOUNT)
        try:
            token = request.cookies.get(COOKIE_NAME)
        except Exception:
            token = None
        if not token:
            token = self.token_from_cookie_header(
                request.headers.get("cookie", "") if hasattr(request, "headers") else ""
            )
        return self.account_from_token(token)

    def account_from_environ(self, environ: dict) -> Optional[dict]:
        if not self.enabled:
            return dict(LOCAL_ACCOUNT)
        token = self.token_from_cookie_header((environ or {}).get("HTTP_COOKIE", ""))
        return self.account_from_token(token)

    def set_login_cookie(self, response, account: dict) -> None:
        if not self.enabled:
            return
        token = self.store.issue_token(account, days=self.cookie_days)
        response.set_cookie(value=token, **self.cookie_params())

    def clear_login_cookie(self, response) -> None:
        params = self.cookie_params()
        params.pop("max_age", None)
        response.delete_cookie(**params)

    # ------------------------------------------------------------------ status

    def status(self, account: Optional[dict] = None) -> Dict[str, Any]:
        has_accounts = self.store.has_accounts()
        return {
            "enabled": self.enabled,
            "needs_setup": self.enabled and not has_accounts,
            "allow_registration": self.allow_registration,
            "registration_locked": bool(self.registration_code),
            "authenticated": bool(account),
            "account": account if account else None,
        }

    # ------------------------------------------------------------------- login

    def _rate_key(self, ip: str, username: str) -> str:
        return f"{ip or '-'}|{(username or '').strip().lower()}"

    def login(self, username: str, password: str,
              ip: str = "") -> Tuple[Optional[dict], str]:
        if not self.enabled:
            return None, "auth_disabled"
        key = self._rate_key(ip, username)
        if self.store.is_rate_limited(key):
            return None, "too_many_attempts"
        account = self.store.verify(username, password)
        if account is None:
            self.store.note_failure(key)
            return None, "invalid_credentials"
        self.store.clear_failures(key)
        return account, ""

    def register(self, username: str, password: str, code: str = "",
                 ip: str = "") -> Tuple[Optional[dict], str]:
        if not self.enabled:
            return None, "auth_disabled"
        key = self._rate_key(ip, username)
        if self.store.is_rate_limited(key):
            return None, "too_many_attempts"
        has_accounts = self.store.has_accounts()
        if has_accounts and not self.allow_registration:
            return None, "registration_closed"
        # The very first account is the local setup step and is not gated by
        # the invitation code; the code only guards later self-registration.
        required = self.registration_code
        if required and has_accounts and str(code or "").strip() != required:
            return None, "invalid_code"
        try:
            account = self.store.create(username, password)
        except AccountError as exc:
            self.store.note_failure(key)
            return None, str(exc)
        except Exception as exc:  # pragma: no cover - defensive
            self.store.note_failure(key)
            return None, f"register_failed: {exc}"
        self.store.clear_failures(key)
        return account, ""

    # --------------------------------------------------------------- accounts

    def list_accounts(self) -> list:
        return self.store.list_accounts()

    def create_account(self, username: str, password: str, role: str = ROLE_USER,
                       display_name: str = "") -> dict:
        return self.store.create(username, password, role=role,
                                 display_name=display_name)

    def is_admin(self, account: Optional[dict]) -> bool:
        return bool(account) and (not self.enabled
                                  or account.get("role") == ROLE_ADMIN)

    # ------------------------------------------------------------- throttling

    def note_seen(self, uid: Optional[str]) -> None:
        if uid:
            self._last_seen[uid] = time.time()

    def last_seen(self, uid: str) -> float:
        return self._last_seen.get(uid, 0.0)
