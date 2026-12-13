"""Interactive QR-code login.

We drive the web login flow ourselves instead of relying on ``bilibili_api``'s
``QrCodeLogin``: that helper only parses ``data.url`` out of the poll response,
and when Bilibili stops putting every cookie in that URL (it now also hands them
over as ``Set-Cookie`` headers) the library silently produces an *empty*
``Credential`` while still reporting "done". That is exactly why a scan could
"complete" but leave us logged out.

So: poll ``passport.bilibili.com/x/passport-login/web/qrcode/poll`` directly,
collect cookies from **both** ``data.url`` and ``Set-Cookie``, then prove the
credential really works with ``/x/web-interface/nav`` before saving it.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("bilibili")

import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qsl, urlparse

import httpx
from bilibili_api import Credential

from src.logger import get_logger

from .api import USER_AGENT, load_credential, save_credential
from .config import qrcode_path

#: Poll codes returned by the QR login endpoint.
_POLL_SCAN = 86101      # scanned, not confirmed yet
_POLL_CONF = 86090      # scanned and confirmed, waiting for cookie hand-off
_POLL_TIMEOUT = 86038   # QR code expired
_POLL_DONE = 0

_GENERATE_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
_POLL_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
_NAV_URL = "https://api.bilibili.com/x/web-interface/nav"

_COOKIE_KEYS = ("sessdata", "bili_jct", "dedeuserid", "buvid3", "buvid4", "ac_time_value")

log = get_logger("bilibili")

#: A QR code is valid for 180 seconds; expire ours a little earlier.
QRCODE_TTL = 170


class LoginSession:
    """One in-flight login attempt (at most one per process)."""

    def __init__(self) -> None:
        self._key: Optional[str] = None
        self._created_at: float = 0.0
        self._qrcode_file = None  # Path | None
        self._qr_url: str = ""
        self._client: Optional[httpx.Client] = None
        #: Cookies collected from Set-Cookie headers across polls.
        self._jar: Dict[str, str] = {}

    @property
    def active(self) -> bool:
        return self._key is not None and (time.time() - self._created_at) < QRCODE_TTL

    # ------------------------------------------------------------ plumbing
    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                timeout=15.0,
                follow_redirects=False,
                headers={"User-Agent": USER_AGENT, "Referer": "https://www.bilibili.com/"},
            )
        return self._client

    def _absorb(self, response: httpx.Response, data: Dict[str, Any]) -> None:
        """Harvest cookies from both the JSON ``url`` and the ``Set-Cookie`` headers."""
        # 1) Set-Cookie headers (the modern, authoritative source).
        for raw in response.headers.get_list("set-cookie"):
            name, _, rest = raw.partition("=")
            value = rest.split(";", 1)[0].strip()
            if name and value:
                self._jar[name.strip().lower()] = value
        # 2) data.url query string (legacy shape: crossDomain?SESSDATA=...&bili_jct=...).
        link = str(data.get("url") or "").strip()
        if link:
            try:
                for name, value in parse_qsl(urlparse(link).query, keep_blank_values=False):
                    self._jar[name.strip().lower()] = value
            except Exception:  # pragma: no cover - malformed URL from server
                log.warning("could not parse login redirect url")
        token = str(data.get("refresh_token") or "").strip()
        if token:
            self._jar["ac_time_value"] = token

    def _build_credential(self) -> Optional[Credential]:
        sessdata = self._jar.get("sessdata", "")
        if not sessdata:
            return None
        return Credential(
            sessdata=sessdata,
            bili_jct=self._jar.get("bili_jct", ""),
            buvid3=self._jar.get("buvid3", ""),
            buvid4=self._jar.get("buvid4", ""),
            dedeuserid=self._jar.get("dedeuserid", ""),
            ac_time_value=self._jar.get("ac_time_value", ""),
        )

    def _verify(self, cred: Credential) -> Tuple[bool, str, int]:
        """Confirm the credential with the nav endpoint: (ok, username, uid)."""
        try:
            resp = self._http().get(_NAV_URL, headers={
                "Cookie": f"SESSDATA={cred.sessdata}",
            })
            payload = resp.json()
        except Exception as exc:
            log.warning("nav verification failed: %s", exc)
            return False, "", 0
        data = payload.get("data") or {}
        if not payload.get("data") or not data.get("isLogin"):
            return False, "", 0
        return True, str(data.get("uname") or ""), int(data.get("mid") or 0)

    # --------------------------------------------------------------- public
    def start(self, config: Dict[str, Any], force: bool = False) -> Dict[str, Any]:
        """Generate a fresh QR code and return its file path / status."""
        existing = load_credential()
        if existing is not None and not force:
            return {"status": "already_logged_in",
                    "message": _i18n_t("bilibili_7db7192524", "已经登录B站啦，不需要重复扫码喵~")}

        self._reset(remove_qrcode=True)
        try:
            payload = self._http().get(_GENERATE_URL, params={"source": "main-fe-header"}).json()
        except Exception as exc:
            return {"status": "error",
                    "message": _i18n_t("bilibili_4f7c1d6c02", "生成二维码失败：{0}").format(exc)}
        data = payload.get("data") or {}
        key, link = data.get("qrcode_key"), data.get("url")
        if payload.get("code") != 0 or not key or not link:
            return {"status": "error",
                    "message": _i18n_t("bilibili_4f7c1d6c02", "生成二维码失败：{0}").format(
                        payload.get("message") or "no qrcode_key")}

        self._key = str(key)
        self._qr_url = str(link)
        self._created_at = time.time()
        self._jar = {}

        path = qrcode_path(config)
        try:
            import qrcode as _qrcode
            img = _qrcode.QRCode(box_size=8, border=2)
            img.add_data(self._qr_url)
            img.make_image().save(path)
        except Exception as exc:  # pragma: no cover - pillow/qrcode missing
            log.error("could not render QR code: %s", exc)
            return {"status": "error",
                    "message": _i18n_t("bilibili_2a1e77b3d0", "二维码绘制失败：{0}").format(exc)}
        self._qrcode_file = path
        log.info("Bilibili login QR code written to %s", path)
        return {
            "status": "qrcode_ready",
            "message": _i18n_t("bilibili_9b38adbafa", "二维码已生成，请用B站手机客户端扫码（约 3 分钟内有效）。"),
            "qrcode_file": str(path),
            "qrcode_url": self._qr_url,
            "expires_in": QRCODE_TTL,
            "next_step": (_i18n_t("bilibili_4603849150", "先把 qrcode_file 通过 send_file 发给用户；"
                          "用户扫码后调用 bili_login_check 检查状态。")),
        }

    def check(self) -> Dict[str, Any]:
        """Poll the pending session; saves the credential only once verified."""
        if self._key is None:
            if load_credential() is not None:
                return {"status": "already_logged_in", "message": _i18n_t("bilibili_eb5b864617", "已经登录B站了喵~")}
            return {"status": "no_session",
                    "message": _i18n_t("bilibili_d712c4b0a0", "没有进行中的登录，请先调用 bili_login 生成二维码。")}

        if (time.time() - self._created_at) > QRCODE_TTL:
            self._reset(remove_qrcode=True)
            return {"status": "timeout",
                    "message": _i18n_t("bilibili_f5cfd34f5d", "二维码已过期，请重新调用 bili_login。")}

        try:
            resp = self._http().get(_POLL_URL, params={"qrcode_key": self._key,
                                                      "source": "main-fe-header"})
            payload = resp.json()
        except Exception as exc:
            return {"status": "error",
                    "message": _i18n_t("bilibili_8ce17e4c11", "查询登录状态失败：{0}").format(exc)}

        data = payload.get("data") or {}
        code = data.get("code")
        self._absorb(resp, data)

        if code == _POLL_SCAN:
            return {"status": "scanning",
                    "message": _i18n_t("bilibili_c085c13985", "已扫码，等待在手机上确认…"),
                    "next_step": _i18n_t("bilibili_07e5106269", "等 3 秒后再次调用 bili_login_check。")}
        if code == _POLL_CONF:
            return {"status": "confirming",
                    "message": _i18n_t("bilibili_bd69b6a8b9", "已确认，正在完成登录…"),
                    "next_step": _i18n_t("bilibili_af9a1d4301", "等 2 秒后再次调用 bili_login_check。")}
        if code == _POLL_TIMEOUT:
            self._reset(remove_qrcode=True)
            return {"status": "timeout",
                    "message": _i18n_t("bilibili_f5cfd34f5d", "二维码已过期，请重新调用 bili_login。")}
        if code != _POLL_DONE:
            return {"status": "unknown",
                    "message": _i18n_t("bilibili_3bece3fbd5", "登录状态异常，请重新扫码。")}

        cred = self._build_credential()
        if cred is None:
            # Hand-off completed but no SESSDATA in either channel.
            log.warning("login confirmed but no SESSDATA harvested: jar=%s",
                        sorted(self._jar))
            self._reset(remove_qrcode=True)
            return {"status": "failed",
                    "message": _i18n_t("bilibili_5b6a0f7a21", "确认了登录但没拿到 SESSDATA 凭证，请重新调用 bili_login 再扫一次。")}

        ok, username, uid = self._verify(cred)
        if not ok:
            self._reset(remove_qrcode=True)
            return {"status": "failed",
                    "message": _i18n_t("bilibili_97a0c5de3e", "拿到凭证但验证未通过（可能已过期），请重新登录。")}
        if uid and not str(getattr(cred, "dedeuserid", "") or "").strip():
            cred.dedeuserid = str(uid)

        save_credential(cred)
        self._reset(remove_qrcode=True)
        return {"status": "done",
                "message": _i18n_t("bilibili_003e0d180b", "登录成功！凭证已保存，现在可以下载高清视频和使用字幕了喵~"),
                "uid": str(cred.dedeuserid or uid or ""),
                "username": username}

    def cancel(self) -> None:
        self._reset(remove_qrcode=True)

    def _reset(self, remove_qrcode: bool = False) -> None:
        self._key = None
        self._created_at = 0.0
        self._qr_url = ""
        self._jar = {}
        if self._client is not None:
            try:
                self._client.close()
            except Exception:  # pragma: no cover
                pass
            self._client = None
        if remove_qrcode and self._qrcode_file is not None:
            try:
                Path(self._qrcode_file).unlink(missing_ok=True)
            except OSError:
                pass
        self._qrcode_file = None
