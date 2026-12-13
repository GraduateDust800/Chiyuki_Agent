"""``bilibili`` plugin — talk to Bilibili from inside a chat turn.

A port of the standalone ``bilibili-mcp`` server (login, search, comments,
subtitles, danmaku, hot lists, rankings, user data, favourites, inbox) with the
one thing an MCP server cannot do tacked on: **downloading the actual media**.
``bili_download`` resolves the DASH streams, downloads the picture and the sound
separately (that is how bilibili serves anything above 360P), and muxes them
with ffmpeg — the same pipeline ``Bili23-Downloader`` uses, minus the GUI.

Registered tools: ``bili_*`` (see ``_TOOLS`` below). Credentials live in
``data/plugin_data/bilibili/credential.json`` with ``0600`` permissions.
Config: ``plugins/config/bilibili/config.yaml``.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("bilibili")

import json
import os
from typing import Any, Dict, List, Optional

from src.commands import Command
from src.logger import get_logger
from src.plugin import Plugin, PluginContext
from src.tools import ToolDef

from .config import load_config

log = get_logger("bilibili")

try:  # ``bilibili_api`` is installed from requirements.txt on first load
    from . import api as bapi
    from .download import download_media
    from .login import LoginSession
    _IMPORT_ERROR = ""
except Exception as _exc:  # pragma: no cover - depends on the environment
    bapi = None  # type: ignore[assignment]
    download_media = None  # type: ignore[assignment]
    LoginSession = None  # type: ignore[assignment]
    _IMPORT_ERROR = str(_exc)


class BilibiliPlugin(Plugin):
    name = "bilibili"
    description = (_i18n_t("bilibili_59f8dd83d0", "B站工具箱：扫码登录、搜索/评论/字幕/弹幕、热门排行榜、用户与收藏夹，"
                   "以及视频/音频下载（DASH + ffmpeg 合并）"))
    help_icon = "📺"
    help_title = _i18n_t("bilibili_6283a08425", "B站")

    def __init__(self) -> None:
        self._ctx: Optional[PluginContext] = None
        self._cfg: Dict[str, Any] = {}
        self._login: Any = None

    # -------------------------------------------------------------- lifecycle
    def on_load(self, ctx: PluginContext) -> None:
        self._ctx = ctx
        self._cfg = load_config()
        if _IMPORT_ERROR:
            log.error("bilibili plugin loaded without its dependency: %s", _IMPORT_ERROR)
        else:
            self._login = LoginSession()
        if self._cfg.get("tools", True):
            self._register_tools(ctx)
        log.info("bilibili plugin loaded")

    def on_unload(self, ctx: PluginContext) -> None:
        try:
            if self._login is not None:
                self._login.cancel()
            if bapi is not None:
                bapi.shutdown_runner()
        except Exception:
            log.exception("bilibili plugin shutdown failed")

    def on_config_reload(self, ctx: PluginContext) -> None:
        self._ctx = ctx
        self._cfg = load_config()
        log.info("bilibili config reloaded")

    # ------------------------------------------------------------------ setup
    def _register_tools(self, ctx: PluginContext) -> None:
        def tool(name: str, description: str, properties: Optional[Dict[str, Any]] = None,
                 required: Optional[List[str]] = None):
            ctx.tool_registry.register(ToolDef(
                name=name,
                description=description,
                parameters={"type": "object",
                            "properties": properties or {},
                            "required": required or []},
                handler=getattr(self, "_tool_" + name[len("bili_"):]),
            ), owner=self)

        target_schema = {
            "type": "string",
            "description": _i18n_t("bilibili_c8711d9c3c", "视频标识：BV号（如 BV1xx411c7mD）、av号、视频链接，或 b23.tv 短链"),
        }

        tool("bili_login",
             _i18n_t("bilibili_dffe12487a", "生成B站扫码登录二维码。返回二维码图片路径，已自动尝试发送给用户；"
             "用户扫码后调用 bili_login_check 确认登录。"),
             {"force": {"type": "boolean", "description": _i18n_t("bilibili_8f3cfc44dc", "已登录时也强制重新生成二维码")}})
        tool("bili_login_check",
             _i18n_t("bilibili_8f4dcf0cb8", "检查扫码登录状态：scanning/confirming 表示继续等待，done 表示登录成功，"
             "timeout 表示二维码过期需要重新调用 bili_login。"))
        tool("bili_check_credential",
             _i18n_t("bilibili_8ce7424358", "检查当前B站登录凭证是否有效，返回用户名与 UID。"))
        tool("bili_logout",
             _i18n_t("bilibili_5413d61a6e", "删除本地保存的B站登录凭证（退出登录）。"))
        tool("bili_search",
             _i18n_t("bilibili_42e308c4d9", "搜索B站视频，返回标题、BV号、UP主、播放量、时长等。"),
             {"keyword": {"type": "string", "description": _i18n_t("bilibili_ba53d79c46", "搜索关键词")},
              "num": {"type": "integer", "description": _i18n_t("bilibili_09231d487f", "返回数量，默认10，最大50")},
              "order": {"type": "string",
                        "description": _i18n_t("bilibili_f6b91f7f15", "排序：totalrank=综合，click=播放量，pubdate=最新，dm=弹幕")}},
             ["keyword"])
        tool("bili_video_info",
             _i18n_t("bilibili_9185794635", "获取B站视频详情（简介、UP主、分P、标签、播放/点赞/收藏等数据）。"),
             {"target": target_schema}, ["target"])
        tool("bili_comments",
             _i18n_t("bilibili_ccb4c39598", "获取B站视频的热门评论（按点赞排序，含楼中楼的前两条回复）。"),
             {"target": target_schema,
              "num": {"type": "integer", "description": _i18n_t("bilibili_ecd4faf168", "评论数量，默认30，最大100")}},
             ["target"])
        tool("bili_subtitle",
             _i18n_t("bilibili_305978852f", "获取B站视频的字幕文本（优先 AI 中文），需要先登录。"),
             {"target": target_schema,
              "page": {"type": "integer", "description": _i18n_t("bilibili_1dff77dd6b", "分P序号，从1开始；默认当前页")}},
             ["target"])
        tool("bili_danmaku",
             _i18n_t("bilibili_4342ba4e76", "获取B站视频的弹幕列表（文本 + 出现时间）。"),
             {"target": target_schema,
              "num": {"type": "integer", "description": _i18n_t("bilibili_93a5fee212", "弹幕数量，默认100，最大1000")},
              "page": {"type": "integer", "description": _i18n_t("bilibili_19dc443da3", "分P序号，从1开始")}},
             ["target"])
        tool("bili_download",
             _i18n_t("bilibili_30bc05e563", "下载B站视频或音频到本地。视频会分别下载画面与声音再用 ffmpeg 合并成 mp4；"
             "音频模式直接保存为 m4a。下载完成后会自动尝试通过 send_file 发给用户。"
             "高清（1080P 及以上）需要先登录。"),
             {"target": target_schema,
              "kind": {"type": "string", "enum": ["video", "audio"],
                       "description": _i18n_t("bilibili_26425b3a03", "video=下载视频，audio=只下载音频")},
              "page": {"type": "integer", "description": _i18n_t("bilibili_0558519f09", "分P序号，从1开始，默认1")},
              "all_pages": {"type": "boolean", "description": _i18n_t("bilibili_b8dca3a73e", "是否下载全部分P")},
              "quality": {"type": "string",
                          "description": _i18n_t("bilibili_59012379e3", "清晰度：360p/480p/720p/1080p/1080p+/1080p60/4k/hdr/dolby/8k/best")},
              "codec": {"type": "string", "enum": ["auto", "avc", "hevc", "av1"],
                        "description": _i18n_t("bilibili_7cb2e5da88", "视频编码，默认 avc（兼容性最好）")},
              "audio_quality": {"type": "string",
                                "description": _i18n_t("bilibili_ee5c6f307c", "音频质量：64k/132k/192k/hires/dolby，默认192k")},
              "live_output": {"type": "boolean",
                              "description": _i18n_t("bilibili_47e370b89e", "是否实时显示下载进度")}},
             ["target"])
        tool("bili_hot_videos",
             _i18n_t("bilibili_977fd547ef", "获取B站当前热门视频列表。"),
             {"pn": {"type": "integer", "description": _i18n_t("bilibili_e5788a542a", "页码，默认1")},
              "ps": {"type": "integer", "description": _i18n_t("bilibili_f8baf29c2b", "每页数量，默认20，最大50")}})
        tool("bili_hot_buzzwords",
             _i18n_t("bilibili_5b87bdfbf0", "获取B站热搜词/热门话题。"),
             {"page_num": {"type": "integer", "description": _i18n_t("bilibili_e5788a542a", "页码，默认1")},
              "page_size": {"type": "integer", "description": _i18n_t("bilibili_86363b3e6c", "每页数量，默认20")}})
        tool("bili_weekly_hot",
             _i18n_t("bilibili_22025ac8d2", "获取B站每周必看：week=0 返回期数列表，week>0 返回该期视频。"),
             {"week": {"type": "integer", "description": _i18n_t("bilibili_07d6b7457d", "期数，如 403；0 表示列出所有期数")}})
        tool("bili_rank",
             _i18n_t("bilibili_82998eeeb4", "获取B站排行榜（全站或分区）。"),
             {"category": {"type": "string",
                           "description": _i18n_t("bilibili_7e004094d5", "分区：all/original/rookie/douga/music/dance/game/"
                                          "knowledge/technology/sports/car/life/food/animal/"
                                          "kichiku/fashion/ent/cinephile/bangumi/movie/tv/variety")},
              "day": {"type": "integer", "description": _i18n_t("bilibili_6f509050a2", "3=三日榜，7=周榜")}})
        tool("bili_user_info",
             _i18n_t("bilibili_ea9e13b2fe", "获取B站用户（UP主）信息：粉丝数、关注数、投稿数、总播放量等。"),
             {"uid": {"type": "integer", "description": _i18n_t("bilibili_3a30a94888", "用户 UID")}}, ["uid"])
        tool("bili_user_videos",
             _i18n_t("bilibili_cbda553fc8", "获取UP主的投稿视频列表。"),
             {"uid": {"type": "integer", "description": _i18n_t("bilibili_3a30a94888", "用户 UID")},
              "pn": {"type": "integer", "description": _i18n_t("bilibili_e5788a542a", "页码，默认1")},
              "ps": {"type": "integer", "description": _i18n_t("bilibili_0556707f9f", "每页数量，默认30")},
              "order": {"type": "string", "description": _i18n_t("bilibili_c4c0e6e800", "排序：pubdate=最新，click=播放量，stow=收藏")},
              "keyword": {"type": "string", "description": _i18n_t("bilibili_7d9067799f", "在该UP主投稿内搜索的关键词")}},
             ["uid"])
        tool("bili_favorites",
             _i18n_t("bilibili_64f7275e68", "获取收藏夹列表（uid 留空表示自己的收藏夹，需要登录）。"),
             {"uid": {"type": "integer", "description": _i18n_t("bilibili_aef31a8cd0", "用户 UID，0 表示自己")}})
        tool("bili_favorite_content",
             _i18n_t("bilibili_96f1cfff18", "获取某个收藏夹里的视频列表。"),
             {"media_id": {"type": "integer", "description": _i18n_t("bilibili_6bd9cfa559", "收藏夹 ID")},
              "page": {"type": "integer", "description": _i18n_t("bilibili_e5788a542a", "页码，默认1")},
              "keyword": {"type": "string", "description": _i18n_t("bilibili_97be00c236", "在收藏夹内搜索的关键词")}},
             ["media_id"])
        tool("bili_unread_messages",
             _i18n_t("bilibili_ca3c708b5d", "获取B站未读消息数（私信、@、回复、点赞等），需要登录。"))
        tool("bili_crawl",
             _i18n_t("bilibili_b3b75998f4", "批量采集：搜索关键词后逐个视频抓取评论和字幕，适合做选题/舆情分析。"),
             {"keyword": {"type": "string", "description": _i18n_t("bilibili_ba53d79c46", "搜索关键词")},
              "max_videos": {"type": "integer", "description": _i18n_t("bilibili_2be9bf11b6", "最多采集几个视频，默认5")},
              "comments_per_video": {"type": "integer", "description": _i18n_t("bilibili_bbdc6ffeef", "每个视频的评论数，默认20")},
              "get_subtitles": {"type": "boolean", "description": _i18n_t("bilibili_71f59d3574", "是否顺便抓取字幕（需要登录）")}},
             ["keyword"])

        ctx.command_registry.register(Command(
            name="bili",
            description=_i18n_t("bilibili_87a77d9a5c", "查看B站登录状态（/bili status）或退出登录（/bili logout）"),
            handler=self._command_bili,
            usage="[status|logout]",
        ), owner=self)

    # --------------------------------------------------------------- plumbing
    def _guard(self) -> Optional[str]:
        if _IMPORT_ERROR:
            message = (_i18n_t("bilibili_ff673d1563", "bilibili 插件依赖不可用（{0}），请先安装 bilibili-api-python，"
                       "或重启程序让插件自动安装依赖。"))
            return self._fail(message.format(_IMPORT_ERROR))
        return None

    @staticmethod
    def _ok(payload: Dict[str, Any]) -> str:
        data = {"success": True}
        data.update(payload)
        return json.dumps(data, ensure_ascii=False, default=str)

    @staticmethod
    def _fail(message: Any, **extra: Any) -> str:
        data = {"success": False, "error": str(message)}
        data.update(extra)
        return json.dumps(data, ensure_ascii=False, default=str)

    def _call(self, func, *args, **kwargs) -> str:
        """Run one API helper and normalise the success/error envelope."""
        guard = self._guard()
        if guard:
            return guard
        try:
            return self._ok(func(*args, **kwargs))
        except bapi.BiliError as exc:
            return self._fail(exc)
        except Exception as exc:
            log.exception("bilibili tool failed")
            return self._fail("{0}: {1}".format(type(exc).__name__, exc))

    def _deliver(self, paths: List[str], as_image: bool = False,
                 max_mb: float = 0.0) -> List[Dict[str, Any]]:
        """Push freshly created files to the user through ``send_file``."""
        ctx = self._ctx
        if ctx is None or not paths:
            return []
        tool = ctx.tool_registry.get("send_file")
        if tool is None:
            return []
        outcomes: List[Dict[str, Any]] = []
        for path in paths:
            try:
                size_mb = os.path.getsize(path) / (1024.0 * 1024.0)
            except OSError:
                size_mb = 0.0
            if max_mb and size_mb > max_mb:
                outcomes.append({"path": path, "delivered": False,
                                 "reason": _i18n_t("bilibili_1cc974cd98", "文件 {0:.1f} MB 超过自动发送上限 {1:.0f} MB").format(
                                     size_mb, max_mb)})
                continue
            try:
                text = ctx.tool_registry.execute(
                    "send_file", {"file": path, "as_image": bool(as_image)})
                outcomes.append({"path": path, "delivered": True, "result": text})
            except Exception as exc:
                log.warning("send_file failed for %s: %s", path, exc)
                outcomes.append({"path": path, "delivered": False, "reason": str(exc)})
        return outcomes

    # ------------------------------------------------------------------ tools
    def _tool_login(self, force: bool = False) -> str:
        guard = self._guard()
        if guard:
            return guard
        try:
            if force and self._login is not None:
                self._login.cancel()
            result = self._login.start(self._cfg, force=bool(force))
            if result.get("qrcode_file"):
                result["delivery"] = self._deliver([result["qrcode_file"]],
                                                   as_image=True)
            return self._ok(result)
        except Exception as exc:
            log.exception("bili_login failed")
            return self._fail("{0}: {1}".format(type(exc).__name__, exc))

    def _tool_login_check(self) -> str:
        guard = self._guard()
        if guard:
            return guard
        try:
            return self._ok(self._login.check())
        except Exception as exc:
            log.exception("bili_login_check failed")
            return self._fail("{0}: {1}".format(type(exc).__name__, exc))

    def _tool_check_credential(self) -> str:
        guard = self._guard()
        if guard:
            return guard
        return self._call(bapi.check_credential)

    def _tool_logout(self) -> str:
        guard = self._guard()
        if guard:
            return guard
        try:
            if self._login is not None:
                self._login.cancel()
            removed = bapi.delete_credential()
            return self._ok({"removed": removed,
                             "message": _i18n_t("bilibili_656c47b669", "已退出登录，本地凭证已删除。") if removed
                                        else _i18n_t("bilibili_5b7e3dbaa1", "本地没有保存的凭证。")})
        except Exception as exc:
            return self._fail(exc)

    def _tool_search(self, keyword: str, num: int = 10,
                     order: str = "totalrank") -> str:
        return self._call(bapi.search_videos, keyword, num, order)

    def _tool_video_info(self, target: str) -> str:
        return self._call(bapi.video_info, target)

    def _tool_comments(self, target: str, num: int = 30) -> str:
        return self._call(bapi.video_comments, target, num)

    def _tool_subtitle(self, target: str, page: int = 0) -> str:
        return self._call(bapi.video_subtitle, target, page)

    def _tool_danmaku(self, target: str, num: int = 100, page: int = 0) -> str:
        return self._call(bapi.video_danmakus, target, num, page)

    def _tool_download(self, target: str, kind: str = "video", page: int = 1,
                       all_pages: bool = False, quality: str = "",
                       codec: str = "", audio_quality: str = "",
                       live_output: bool = False) -> str:
        guard = self._guard()
        if guard:
            return guard
        settings = dict((self._cfg.get("download") or {}))
        # ``live_output: true`` makes the tool registry mirror our stdout to the
        # tool card, so a plain flushed print is the whole contract.
        progress = (lambda message: print(message, flush=True)) if live_output else None
        try:
            result = download_media(
                target, kind=kind, page=page, all_pages=all_pages,
                quality=quality, codec=codec, audio_quality=audio_quality,
                settings=settings, config=self._cfg, progress=progress)
        except bapi.BiliError as exc:
            return self._fail(exc, target=target)
        except Exception as exc:
            log.exception("bili_download failed")
            return self._fail("{0}: {1}".format(type(exc).__name__, exc), target=target)
        if result.get("files") and settings.get("auto_send", True):
            media = [item["path"] for item in result["files"]
                     if item.get("kind") in ("video", "audio")]
            result["delivery"] = self._deliver(
                media, max_mb=float(settings.get("auto_send_max_mb", 0) or 0))
        if not result.get("success"):
            reason = "; ".join(item.get("reason", "") for item in result.get("skipped") or [])
            result["error"] = reason or _i18n_t("bilibili_b17bda67e8", "没有下载到任何文件。")
        return self._ok(result)

    def _tool_hot_videos(self, pn: int = 1, ps: int = 20) -> str:
        return self._call(bapi.hot_videos, pn, ps)

    def _tool_hot_buzzwords(self, page_num: int = 1, page_size: int = 20) -> str:
        return self._call(bapi.hot_buzzwords, page_num, page_size)

    def _tool_weekly_hot(self, week: int = 0) -> str:
        return self._call(bapi.weekly_hot, week)

    def _tool_rank(self, category: str = "all", day: int = 3) -> str:
        return self._call(bapi.rank_videos, category, day)

    def _tool_user_info(self, uid: int) -> str:
        return self._call(bapi.user_info, uid)

    def _tool_user_videos(self, uid: int, pn: int = 1, ps: int = 30,
                          order: str = "pubdate", keyword: str = "") -> str:
        return self._call(bapi.user_videos, uid, pn, ps, order, keyword)

    def _tool_favorites(self, uid: int = 0) -> str:
        return self._call(bapi.favorite_lists, uid)

    def _tool_favorite_content(self, media_id: int, page: int = 1,
                               keyword: str = "") -> str:
        return self._call(bapi.favorite_content, media_id, page, keyword)

    def _tool_unread_messages(self) -> str:
        return self._call(bapi.unread_messages)

    def _tool_crawl(self, keyword: str, max_videos: int = 5,
                    comments_per_video: int = 20,
                    get_subtitles: bool = True) -> str:
        guard = self._guard()
        if guard:
            return guard
        try:
            found = bapi.search_videos(keyword, max_videos, "totalrank")
            collected: List[Dict[str, Any]] = []
            logged_in = bapi.load_credential() is not None
            for video in found.get("videos") or []:
                item: Dict[str, Any] = {"video": video}
                bvid = video.get("bvid")
                try:
                    item["comments"] = bapi.video_comments(bvid, comments_per_video)
                except Exception as exc:
                    item["comments_error"] = str(exc)
                if get_subtitles:
                    if not logged_in:
                        item["subtitle_error"] = _i18n_t("bilibili_a3c46c1b12", "未登录，跳过字幕（AI 字幕需要登录）。")
                    else:
                        try:
                            item["subtitle"] = bapi.video_subtitle(bvid)
                        except Exception as exc:
                            item["subtitle_error"] = str(exc)
                collected.append(item)
            return self._ok({"keyword": keyword, "videos": len(collected),
                             "data": collected})
        except bapi.BiliError as exc:
            return self._fail(exc, keyword=keyword)
        except Exception as exc:
            log.exception("bili_crawl failed")
            return self._fail("{0}: {1}".format(type(exc).__name__, exc), keyword=keyword)

    # -------------------------------------------------------------- command
    def _command_bili(self, args: List[str]) -> str:
        from src.command_help import is_help_request

        if not args or is_help_request(args):
            return _i18n_t("bilibili_c2c6ceeecf", "用法：/bili status 查看登录状态，/bili logout 退出登录。")
        action = str(args[0]).lower()
        if action in {"status", "状态"}:
            result = json.loads(self._tool_check_credential())
            if result.get("logged_in"):
                return _i18n_t("bilibili_994db60ed7", "已登录B站：{0} (UID {1})").format(
                    result.get("username", "?"), result.get("uid", "?"))
            return str(result.get("message") or _i18n_t("bilibili_c05545d2ea", "未登录B站。"))
        if action in {"logout", "退出"}:
            removed = bapi.delete_credential() if bapi else False
            return _i18n_t("bilibili_f2e67493d6", "已退出登录。") if removed else _i18n_t("bilibili_5b7e3dbaa1", "本地没有保存的凭证。")
        return _i18n_t("bilibili_a12c2692d2", "未知子命令：{0}\n用法：/bili status | /bili logout").format(action)
