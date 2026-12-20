"""Synchronous facade over ``bilibili_api``.

``bilibili_api`` is fully asynchronous while plugin tools are plain functions,
so every call is submitted to :class:`AsyncRunner`.  All coroutines share one
event loop on one long-lived thread: the library keeps a process-wide
``httpx.AsyncClient`` whose connection pool is bound to the loop that created
it, so running each call with ``asyncio.run`` on a random thread would leave the
pool attached to a closed loop and break the second call.

This module also owns the credential file (``data/plugin_data/bilibili``) and
the ``BV号 / av号 / 视频链接 / b23.tv 短链`` parsing used by every tool.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("bilibili")

import asyncio
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from bilibili_api import Credential, comment, favorite_list, hot, rank, search, session, user, video
from bilibili_api.utils.network import get_buvid as _api_get_buvid

from src.logger import get_logger

from .config import CREDENTIAL_PATH, DATA_DIR

log = get_logger("bilibili")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
REFERER = "https://www.bilibili.com/"

_BV_RE = re.compile(r"BV[0-9A-Za-z]{10}")
_AV_RE = re.compile(r"av(\d+)", re.IGNORECASE)
_PAGE_RE = re.compile(r"[?&]p=(\d+)", re.IGNORECASE)
_EM_RE = re.compile(r"</?em[^>]*>")


class BiliError(Exception):
    """A user-facing failure (bad input, not logged in, empty result, ...)."""


# --------------------------------------------------------------------- runner
class AsyncRunner:
    """Run coroutines serially on one dedicated thread with a stable loop."""

    def __init__(self, thread_name: str = "bilibili"):
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=thread_name)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._lock = threading.Lock()

    def _run(self, coro):
        with self._lock:
            loop = self._loop
            if loop is None or loop.is_closed():
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
            return loop.run_until_complete(coro)

    def run(self, coro) -> Any:
        if not asyncio.iscoroutine(coro):
            # Let a future/coroutine-like object through unchanged; a plain
            # value would otherwise be submitted and returned as-is.
            return coro
        return self._executor.submit(self._run, coro).result()

    def shutdown(self) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass
        self._executor.shutdown(wait=False, cancel_futures=True)


_runner: Optional[AsyncRunner] = None


def runner() -> AsyncRunner:
    """The process-wide runner (created lazily so reloads stay cheap)."""
    global _runner
    if _runner is None:
        _runner = AsyncRunner()
    return _runner


def run(coro) -> Any:
    return runner().run(coro)


def shutdown_runner() -> None:
    global _runner
    if _runner is not None:
        _runner.shutdown()
        _runner = None


# ---------------------------------------------------------------- credentials
def load_credential() -> Optional[Credential]:
    """Saved credential or ``None`` when the user never logged in."""
    try:
        raw = CREDENTIAL_PATH.read_text(encoding="utf-8")
        data = json.loads(raw)
    except Exception:
        return None
    if not isinstance(data, dict) or not str(data.get("sessdata") or "").strip():
        return None
    return Credential(
        sessdata=data.get("sessdata") or "",
        bili_jct=data.get("bili_jct") or "",
        buvid3=data.get("buvid3") or "",
        buvid4=data.get("buvid4") or "",
        dedeuserid=data.get("dedeuserid") or "",
        ac_time_value=data.get("ac_time_value") or "",
    )


def save_credential(cred: Credential) -> Path:
    """Persist a credential with owner-only permissions."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "sessdata": cred.sessdata or "",
        "bili_jct": cred.bili_jct or "",
        "buvid3": cred.buvid3 or "",
        "buvid4": getattr(cred, "buvid4", "") or "",
        "dedeuserid": cred.dedeuserid or "",
        "ac_time_value": getattr(cred, "ac_time_value", "") or "",
        "saved_at": int(time.time()),
    }
    CREDENTIAL_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    try:
        os.chmod(CREDENTIAL_PATH, 0o600)
    except OSError:  # pragma: no cover - non-POSIX filesystems
        pass
    return CREDENTIAL_PATH


def delete_credential() -> bool:
    try:
        CREDENTIAL_PATH.unlink()
        return True
    except FileNotFoundError:
        return False


def require_credential() -> Credential:
    cred = self_bootstrap()
    if cred is None:
        raise BiliError(
            _i18n_t("bilibili_6020fc33e6", "还没有登录B站喵~ 先调用 bili_login 生成二维码，扫码后调用 bili_login_check 完成登录。")
        )
    return cred


def self_bootstrap() -> Optional[Credential]:
    """补齐登录时拿不到的 cookie（buvid3/buvid4 等），返回可用的凭证。

    扫码登录只会给出 SESSDATA / bili_jct / DedeUserID / refresh_token，
    buvid3/buvid4 是设备指纹，需要自己申请一次再塞进 Credential，
    否则部分接口（尤其是 playurl 的 DASH）会返回风控错误。
    """
    cred = load_credential()
    if cred is None:
        return None
    if str(getattr(cred, "buvid3", "") or "").strip() and str(getattr(cred, "buvid4", "") or "").strip():
        return cred
    try:
        buvid3, buvid4 = run(_api_get_buvid())
        buvids = {"buvid3": buvid3, "buvid4": buvid4}
    except Exception as exc:  # pragma: no cover - network dependent
        log.warning("failed to fetch buvid: %s", exc)
        return cred
    changed = False
    for key in ("buvid3", "buvid4"):
        value = str(buvids.get(key) or "").strip()
        if value and not str(getattr(cred, key, "") or "").strip():
            setattr(cred, key, value)
            changed = True
    if changed:
        save_credential(cred)
        log.info("buvid3/buvid4 filled into the saved credential")
    return cred


def check_credential() -> Dict[str, Any]:
    """Validate the saved credential against the user info endpoint."""
    cred = self_bootstrap()
    if cred is None:
        return {"logged_in": False,
                "message": _i18n_t("bilibili_3b9f294cb9", "未登录，请先调用 bili_login 扫码登录。")}
    uid = int(str(cred.dedeuserid or 0) or 0)
    if not uid:
        return {"logged_in": False, "message": _i18n_t("bilibili_e9e161ae40", "凭证缺少用户 ID，请重新登录。")}
    try:
        info = run(user.User(uid=uid, credential=cred).get_user_info())
    except Exception as exc:
        return {"logged_in": False,
                "message": _i18n_t("bilibili_1c4e312810", "凭证可能已过期: {0}，请重新调用 bili_login 登录。").format(exc)}
    return {
        "logged_in": True,
        "uid": uid,
        "username": info.get("name", ""),
        "level": info.get("level"),
        "vip": bool((info.get("vip") or {}).get("status")),
        "message": _i18n_t("bilibili_a9be1f48bb", "凭证有效。"),
    }


# -------------------------------------------------------------------- targets
def _expand_short_url(url: str, timeout: float = 10.0) -> str:
    """Follow a ``b23.tv`` style short link to the real video URL."""
    try:
        with httpx.Client(follow_redirects=True, timeout=timeout,
                          headers={"User-Agent": USER_AGENT}) as client:
            resp = client.get(url)
            return str(resp.url)
    except Exception as exc:
        raise BiliError(_i18n_t("bilibili_9565e370c7", "短链接解析失败: {0}").format(exc))


def parse_target(target: str) -> Dict[str, Any]:
    """Turn user input into ``{bvid|aid, page}``.

    Accepts a BV号, an av号, a ``bilibili.com/video/...`` link (``?p=2`` is
    honoured) and a ``b23.tv`` short link.
    """
    text = str(target or "").strip()
    if not text:
        raise BiliError(_i18n_t("bilibili_49f5b3b8c8", "请提供视频 BV号、av号或链接。"))
    page = 1
    if text.lower().startswith(("http://", "https://")) or "b23.tv" in text:
        text = _expand_short_url(text if text.lower().startswith("http") else "https://" + text)
    match = _PAGE_RE.search(text)
    if match:
        try:
            page = max(1, int(match.group(1)))
        except ValueError:
            page = 1
    bv = _BV_RE.search(text)
    if bv:
        return {"bvid": bv.group(0), "page": page, "input": target}
    av = _AV_RE.search(text)
    if av:
        return {"aid": int(av.group(1)), "page": page, "input": target}
    raise BiliError(_i18n_t("bilibili_33cccd7673", "没认出视频标识，请提供 BV号（如 BV1xx411c7mD）、av号或视频链接。"))


def make_video(target: str, credential: Any = None) -> Tuple[Any, int]:
    """Build a ``Video`` object plus the 1-based requested page."""
    parsed = parse_target(target)
    kwargs: Dict[str, Any] = {"credential": credential}
    if "bvid" in parsed:
        kwargs["bvid"] = parsed["bvid"]
    else:
        kwargs["aid"] = parsed["aid"]
    return video.Video(**kwargs), int(parsed.get("page") or 1)


# ------------------------------------------------------------------ utilities
def clean_text(text: Any) -> str:
    return _EM_RE.sub("", str(text or "")).strip()


def format_duration(seconds: Any) -> str:
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return str(seconds or "")
    if total <= 0:
        return "00:00"
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return "{0:d}:{1:02d}:{2:02d}".format(hours, minutes, secs)
    return "{0:02d}:{1:02d}".format(minutes, secs)


def _video_brief(item: Dict[str, Any]) -> Dict[str, Any]:
    """Compact the several video shapes returned by different endpoints."""
    stat = item.get("stat") or {}
    owner = item.get("owner") or {}
    return {
        "bvid": item.get("bvid", ""),
        "aid": item.get("aid", 0),
        "title": clean_text(item.get("title")),
        "author": item.get("author") or owner.get("name", ""),
        "play": item.get("play", stat.get("view", 0)),
        "like": stat.get("like", item.get("like", 0)),
        "danmaku": item.get("video_review", stat.get("danmaku", 0)),
        "review": item.get("review", stat.get("reply", 0)),
        "duration": format_duration(item.get("duration") or item.get("length") or 0),
        "pubdate": item.get("pubdate") or item.get("created") or 0,
        "description": clean_text(item.get("desc") or item.get("description"))[:120],
        "cover": item.get("pic", ""),
        "url": "https://www.bilibili.com/video/{0}".format(item.get("bvid", "")),
    }


def _pick_page(info: Dict[str, Any], page: int) -> Dict[str, Any]:
    pages = info.get("pages") or []
    if not pages:
        return {"cid": info.get("cid", 0), "page": 1, "part": info.get("title", "")}
    index = min(max(int(page or 1), 1), len(pages)) - 1
    entry = pages[index]
    return {
        "cid": entry.get("cid", 0),
        "page": index + 1,
        "part": entry.get("part") or info.get("title", ""),
        "duration": entry.get("duration", 0),
    }


# ------------------------------------------------------------------- collect
def search_videos(keyword: str, num: int = 10, order: str = "totalrank") -> Dict[str, Any]:
    order_map = {
        "totalrank": search.OrderVideo.TOTALRANK,
        "click": search.OrderVideo.CLICK,
        "pubdate": search.OrderVideo.PUBDATE,
        "dm": search.OrderVideo.DM,
        "stow": search.OrderVideo.STOW,
        "scores": search.OrderVideo.SCORES,
    }
    order_enum = order_map.get(str(order or "totalrank").lower(),
                               search.OrderVideo.TOTALRANK)
    num = max(1, min(int(num or 10), 50))
    result = run(search.search_by_type(
        keyword=keyword,
        search_type=search.SearchObjectType.VIDEO,
        page=1,
        page_size=num,
        order_type=order_enum,
    ))
    items = result.get("result") or []
    videos = [_video_brief(item) for item in items[:num]]
    return {"keyword": keyword, "order": order, "count": len(videos), "videos": videos}


def video_info(target: str) -> Dict[str, Any]:
    cred = load_credential()
    v, page = make_video(target, cred)
    info = run(v.get_info())
    stat = info.get("stat") or {}
    picked = _pick_page(info, page)
    return {
        "bvid": info.get("bvid"),
        "aid": info.get("aid"),
        "title": info.get("title"),
        "description": info.get("desc"),
        "author": (info.get("owner") or {}).get("name"),
        "author_uid": (info.get("owner") or {}).get("mid"),
        "cover": info.get("pic"),
        "duration": format_duration(info.get("duration")),
        "pubdate": info.get("pubdate"),
        "pages": [
            {"page": index + 1, "cid": p.get("cid"), "part": p.get("part"),
             "duration": format_duration(p.get("duration"))}
            for index, p in enumerate(info.get("pages") or [])
        ],
        "current_page": picked,
        "tags": [t.get("tag_name") for t in (info.get("tag") or []) if t.get("tag_name")],
        "stat": {
            "view": stat.get("view", 0),
            "danmaku": stat.get("danmaku", 0),
            "reply": stat.get("reply", 0),
            "favorite": stat.get("favorite", 0),
            "coin": stat.get("coin", 0),
            "like": stat.get("like", 0),
            "share": stat.get("share", 0),
        },
    }


def video_comments(target: str, num: int = 30) -> Dict[str, Any]:
    cred = load_credential()
    v, _page = make_video(target, cred)
    info = run(v.get_info())
    aid = info.get("aid")
    num = max(1, min(int(num or 30), 100))
    comments: List[Dict[str, Any]] = []
    page_index = 1
    while len(comments) < num and page_index <= 10:
        resp = run(comment.get_comments(
            oid=aid,
            type_=comment.CommentResourceType.VIDEO,
            page_index=page_index,
            order=comment.OrderType.LIKE,
            credential=cred,
        ))
        replies = resp.get("replies") or []
        if not replies:
            break
        for item in replies:
            member = item.get("member") or {}
            content = item.get("content") or {}
            record = {
                "rpid": item.get("rpid", 0),
                "user": member.get("uname", ""),
                "content": content.get("message", ""),
                "like": item.get("like", 0),
                "reply_count": item.get("rcount", 0),
                "time": item.get("ctime", 0),
            }
            sub = [
                {"user": (s.get("member") or {}).get("uname", ""),
                 "content": (s.get("content") or {}).get("message", ""),
                 "like": s.get("like", 0)}
                for s in (item.get("replies") or [])[:2]
            ]
            if sub:
                record["top_replies"] = sub
            comments.append(record)
            if len(comments) >= num:
                break
        page_index += 1
    return {"bvid": info.get("bvid"), "title": info.get("title"),
            "count": len(comments), "comments": comments}


def video_subtitle(target: str, page: int = 0) -> Dict[str, Any]:
    cred = require_credential()
    v, wanted = make_video(target, cred)
    if page:
        wanted = int(page)
    info = run(v.get_info())
    picked = _pick_page(info, wanted)
    cid = picked.get("cid")
    if not cid:
        raise BiliError(_i18n_t("bilibili_26e3e6e0bf", "拿不到这个视频的 cid。"))
    data = run(v.get_subtitle(cid=cid))
    subtitles = data.get("subtitles") or []
    if not subtitles:
        return {"bvid": info.get("bvid"), "title": info.get("title"),
                "message": _i18n_t("bilibili_6568b74400", "该视频没有字幕。"), "text": "", "segments": 0}
    target_sub = None
    for lang in ("ai-zh", "zh-CN", "zh-Hans", "zh"):
        for item in subtitles:
            if item.get("lan") == lang:
                target_sub = item
                break
        if target_sub:
            break
    if target_sub is None:
        target_sub = subtitles[0]
    url = target_sub.get("subtitle_url", "")
    if url.startswith("//"):
        url = "https:" + url
    with httpx.Client(timeout=20.0, headers={"User-Agent": USER_AGENT,
                                             "Referer": REFERER}) as client:
        body = client.get(url).json()
    texts = [item.get("content", "") for item in (body.get("body") or [])]
    return {
        "bvid": info.get("bvid"),
        "title": info.get("title"),
        "language": target_sub.get("lan_doc", ""),
        "segments": len(texts),
        "text": "\n".join(texts),
    }


def video_danmakus(target: str, num: int = 100, page: int = 0) -> Dict[str, Any]:
    cred = load_credential()
    v, wanted = make_video(target, cred)
    if page:
        wanted = int(page)
    num = max(1, min(int(num or 100), 1000))
    info = run(v.get_info())
    picked = _pick_page(info, wanted)
    danmakus = run(v.get_danmakus(page_index=0, cid=picked.get("cid")))
    result = []
    for item in danmakus[:num]:
        result.append({
            "text": item.text,
            "time": item.dm_time,
            "time_text": format_duration(item.dm_time),
            "mode": getattr(item, "mode", None),
            "color": getattr(item, "color", None),
        })
    return {"bvid": info.get("bvid"), "title": info.get("title"),
            "count": len(result), "danmakus": result}


def hot_videos(pn: int = 1, ps: int = 20) -> Dict[str, Any]:
    data = run(hot.get_hot_videos(pn=max(1, int(pn or 1)),
                                  ps=max(1, min(int(ps or 20), 50))))
    videos = [_video_brief(item) for item in (data.get("list") or [])]
    return {"count": len(videos), "videos": videos}


def hot_buzzwords(page_num: int = 1, page_size: int = 20) -> Dict[str, Any]:
    data = run(hot.get_hot_buzzwords(page_num=max(1, int(page_num or 1)),
                                     page_size=max(1, min(int(page_size or 20), 50))))
    words = [{"name": w.get("name", ""), "id": w.get("id"),
              "picture": w.get("picture", "")}
             for w in (data.get("buzzwords") or [])]
    return {"count": len(words), "buzzwords": words}


def weekly_hot(week: int = 0) -> Dict[str, Any]:
    if int(week or 0) <= 0:
        data = run(hot.get_weekly_hot_videos_list())
        issues = [{"number": i.get("number"), "name": i.get("name", ""),
                   "subject": i.get("subject", "")}
                  for i in (data.get("list") or [])[:40]]
        return {"count": len(issues), "issues": issues,
                "hint": _i18n_t("bilibili_38483a9f24", "传入 week 参数（如 403）获取该期的视频列表。")}
    data = run(hot.get_weekly_hot_videos(week=int(week)))
    videos = [_video_brief(item) for item in (data.get("list") or [])]
    return {"week": int(week), "count": len(videos), "videos": videos}


_RANK_ALIASES: Dict[str, str] = {
    "all": "All", "全站": "All",
    "original": "Original", "原创": "Original",
    "rookie": "Rookie", "新人": "Rookie",
    "douga": "Douga", "动画": "Douga",
    "music": "Music", "音乐": "Music",
    "dance": "Dance", "舞蹈": "Dance",
    "game": "Game", "游戏": "Game",
    "knowledge": "Knowledge", "科技": "Technology", "知识": "Knowledge",
    "technology": "Technology", "数码": "Technology",
    "sports": "Sports", "运动": "Sports",
    "car": "Car", "汽车": "Car",
    "life": "Life", "生活": "Life",
    "food": "Food", "美食": "Food",
    "animal": "Animal", "动物": "Animal",
    "kichiku": "Kichiku", "鬼畜": "Kichiku",
    "fashion": "Fashion", "时尚": "Fashion",
    "ent": "Ent", "娱乐": "Ent",
    "cinephile": "Cinephile", "影视": "Cinephile",
    "bangumi": "Bangumi", "番剧": "Bangumi",
    "guochuang": "Guochuang", "国创": "Guochuang",
    "documentary": "Documentary", "纪录片": "Documentary",
    "movie": "Movie", "电影": "Movie",
    "tv": "TV", "电视剧": "TV",
    "variety": "Variety", "综艺": "Variety",
}


def rank_videos(category: str = "all", day: int = 3) -> Dict[str, Any]:
    key = _RANK_ALIASES.get(str(category or "all").strip().lower(), "All")
    rank_type = getattr(rank.RankType, key, rank.RankType.All)
    day_type = rank.RankDayType.WEEK if int(day or 3) == 7 else rank.RankDayType.THREE_DAY
    data = run(rank.get_rank(type_=rank_type, day=day_type))
    videos = [_video_brief(item) for item in (data.get("list") or [])]
    return {"category": category, "day": "week" if day_type is rank.RankDayType.WEEK else "3day",
            "count": len(videos), "videos": videos}


def user_info(uid: int) -> Dict[str, Any]:
    cred = load_credential()
    client = user.User(uid=int(uid), credential=cred)
    info = run(client.get_user_info())
    relation: Dict[str, Any] = {}
    try:
        relation = run(client.get_relation_info()) or {}
    except Exception as exc:  # relation endpoint is rate limited sometimes
        log.debug("get_relation_info failed for %s: %s", uid, exc)
    archive: Dict[str, Any] = {}
    try:
        # Play/like totals live on the UP stats endpoint, which needs a
        # logged-in credential; skip it silently when anonymous.
        stats = run(client.get_up_stat()) or {}
        archive = {
            "videos": (stats.get("archive") or {}).get("video", 0),
            "view": (stats.get("archive") or {}).get("view", 0),
            "likes": (stats.get("likes") or {}).get("total", 0),
        }
    except Exception as exc:
        log.debug("get_up_stat failed for %s: %s", uid, exc)
    return {
        "uid": info.get("mid", uid),
        "name": info.get("name", ""),
        "sign": info.get("sign", ""),
        "level": info.get("level"),
        "vip": bool((info.get("vip") or {}).get("status")),
        "fans": relation.get("follower", 0),
        "following": relation.get("following", 0),
        "archive": archive,
        "avatar": info.get("face", ""),
    }


_VIDEO_ORDER = {"pubdate": "PUBDATE", "click": "CLICK", "stow": "STOW"}


def user_videos(uid: int, pn: int = 1, ps: int = 30, order: str = "pubdate",
                keyword: str = "") -> Dict[str, Any]:
    cred = load_credential()
    order_attr = _VIDEO_ORDER.get(str(order or "pubdate").lower(), "PUBDATE")
    order_enum = getattr(user.VideoOrder, order_attr, user.VideoOrder.PUBDATE)
    data = run(user.User(uid=int(uid), credential=cred).get_videos(
        pn=max(1, int(pn or 1)), ps=max(1, min(int(ps or 30), 50)),
        keyword=keyword or "", order=order_enum,
    ))
    entries = (data.get("list") or {}).get("vlist") or []
    videos = [_video_brief(item) for item in entries]
    return {"uid": int(uid), "count": len(videos), "videos": videos}


def favorite_lists(uid: int = 0) -> Dict[str, Any]:
    cred = require_credential()
    target_uid = int(uid) if int(uid or 0) > 0 else int(str(cred.dedeuserid or 0) or 0)
    if not target_uid:
        raise BiliError(_i18n_t("bilibili_7aed94be11", "需要用户 UID（留空表示自己的收藏夹）。"))
    data = run(favorite_list.get_video_favorite_list(uid=target_uid, credential=cred))
    lists = [
        {"id": item.get("id"), "title": item.get("title", ""),
         "media_count": item.get("media_count", 0), "fav_state": item.get("fav_state")}
        for item in (data.get("list") or [])
    ]
    return {"uid": target_uid, "count": len(lists), "favorites": lists}


def favorite_content(media_id: int, page: int = 1, keyword: str = "") -> Dict[str, Any]:
    cred = require_credential()
    data = run(favorite_list.get_video_favorite_list_content(
        media_id=int(media_id), page=max(1, int(page or 1)),
        keyword=keyword or None, credential=cred,
    ))
    entries = data.get("medias") or []
    videos = []
    for entry in entries:
        # ``medias`` items wrap the actual video object under ``bv``.
        item = entry.get("bv") or entry
        brief = _video_brief(item)
        if not brief.get("bvid") and item.get("bvid") is None:
            brief["bvid"] = item.get("bvid", "")
        videos.append(brief)
    return {"media_id": int(media_id), "count": len(videos),
            "has_more": bool(data.get("has_more")), "videos": videos}


def unread_messages() -> Dict[str, Any]:
    cred = require_credential()
    data = run(session.get_unread_messages(credential=cred))
    return {"unread": data}
