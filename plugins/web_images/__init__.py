"""``web_images`` plugin — multi-source web image search.

Ported from Miyu's ``search_web_images`` tool. It fans a query out across
several image search engines in parallel (Bing CN / Baidu / 360 / DuckDuckGo,
plus an optional self-hosted SearXNG), ranks and deduplicates the candidates by
cheap metadata heuristics, downloads the best ones, and delivers them through
the host: QQ conversations get the images directly, the WebUI gets Markdown
links via ``file_share``.

Registered tool: ``search_web_images``.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("web_images")

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from src.plugin import Plugin, PluginContext
from src.tools import ToolDef

from .config import IMAGES_DIR, load_config
from .delivery import deliver
from .providers import USER_AGENT
from .ranking import candidate_json, stored_json
from .search import search_images
from .store import configured_max_download_bytes, download_and_store_images

from src.logger import get_logger

log = get_logger("web_images")

_TOOL_DESCRIPTION = _i18n_t(
    "web_images_1cd14d88ee",
    "跨多个图源搜索网络图片（必应/百度/360/DuckDuckGo，可选 SearXNG），自动排序去重并下载。"
    "搜到的图会直接交付：QQ 会话中直接发给用户；WebUI 中返回 Markdown 图片链接"
    "（需把链接原样放进回复）。当用户想要某个东西、场景或人物的图片时使用。"
)


class WebImagesPlugin(Plugin):
    name = "web_images"
    description = (_i18n_t("web_images_c0ec717e3b", "多源网络图片搜索（必应/百度/360/DuckDuckGo，可选 SearXNG）")
                   if True else "")

    def __init__(self):
        self._ctx: Optional[PluginContext] = None
        self._cfg: Dict[str, Any] = {}

    # -------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        self._cfg = load_config()
        if self._cfg.get("tools", True):
            ctx.tool_registry.register(ToolDef(
                name="search_web_images",
                description=_TOOL_DESCRIPTION,
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": _i18n_t("web_images_b7f98af1c1", "图片搜索关键词"),
                        },
                        "count": {
                            "type": "integer",
                            "description": (
                                _i18n_t("web_images_7396eb5bcf", "要返回的图片数量。必须按用户要求的数量填写："
                                "一张/一幅=1，几张=3，多张=5；未指定时默认 5。")
                            ),
                        },
                        "safe_search": {
                            "type": "boolean",
                            "description": _i18n_t("web_images_ff41f2bf63", "是否开启安全搜索，默认跟随插件配置"),
                        },
                    },
                    "required": ["query"],
                },
                handler=self._tool_search_web_images,
            ))
        log.info(_i18n_t("web_images_1b3361481c", "web_images plugin loaded (网络图片搜索)"))

    def on_config_reload(self, ctx: PluginContext):
        self._ctx = ctx
        self._cfg = load_config()
        log.info(_i18n_t("web_images_26e3becfda", "配置已重载"))

    # ----------------------------------------------------------------- tool

    def _tool_search_web_images(
        self,
        query: str,
        count: Optional[int] = None,
        safe_search: Optional[bool] = None,
    ) -> str:
        cfg = self._cfg or load_config()
        if not cfg.get("enabled", True):
            return self._error(_i18n_t("web_images_a5eb3e1fb3", "图片搜索插件已在配置中禁用"))
        query = str(query or "").strip()
        if not query:
            return self._error(_i18n_t("web_images_19e39c872d", "query 不能为空"))
        cap = min(max(int(cfg.get("max_results", 10) or 10), 1), 10)
        if count is None:
            count = int(cfg.get("default_count", 5) or 5)
        try:
            count = min(max(int(count), 1), cap)
        except (TypeError, ValueError):
            return self._error(_i18n_t("web_images_c01ce7a6ad", "count 必须是整数"))
        config_safe = bool(cfg.get("safe_search", True))
        if safe_search is None:
            safe = config_safe
        else:
            safe = bool(safe_search) or config_safe

        timeout = max(float(cfg.get("timeout_seconds", 15) or 15), 5.0)

        try:
            with httpx.Client(
                timeout=timeout,
                follow_redirects=True,
                headers={"User-Agent": USER_AGENT},
            ) as client:
                candidates, diagnostics = search_images(
                    client, cfg, query, count, safe
                )

                delivery_cfg = cfg.get("delivery", {}) or {}
                if not delivery_cfg.get("download", True):
                    return json.dumps({
                        "success": True,
                        "query": query,
                        "count": len(candidates),
                        "mode": "metadata_only",
                        "providers": diagnostics,
                        "images": [
                            candidate_json(item) for item in candidates
                        ],
                    }, ensure_ascii=False)

                cache_dir = self._images_dir(cfg)
                max_bytes = configured_max_download_bytes(
                    cfg.get("max_download_mb", 10.0)
                )
                stored = download_and_store_images(
                    client, cache_dir, query, candidates, count, max_bytes, timeout
                )

                images: List[dict] = []
                for item in stored:
                    outcome = deliver(
                        self._ctx, cfg, item.local_path, item.candidate.image_url
                    )
                    record = stored_json(item)
                    record["delivery"] = outcome["kind"]
                    record["delivery_text"] = outcome["text"]
                    images.append(record)

                return json.dumps({
                    "success": True,
                    "query": query,
                    "count": len(images),
                    "description_policy": (
                        _i18n_t("web_images_111120f58f", "search_description 是搜索引擎的元数据，不代表看过这张图；"
                        "在断言它符合需求之前请自行确认。")
                    ),
                    "providers": diagnostics,
                    "cache_dir": str(cache_dir),
                    "images": images,
                    "assistant_instruction": self._instruction(images),
                }, ensure_ascii=False)
        except Exception as exc:
            return self._error(str(exc), query=query)

    # -------------------------------------------------------------- helpers

    @staticmethod
    def _images_dir(cfg: dict) -> Path:
        override = str(cfg.get("images_dir") or "").strip()
        if not override:
            return IMAGES_DIR
        return Path(os.path.expanduser(override))

    @staticmethod
    def _instruction(images: List[dict]) -> str:
        sent = [
            item for item in images
            if item.get("delivery") == "qq" and item.get("delivery_text") == "已发送"
        ]
        markdown = [
            item["delivery_text"]
            for item in images
            if item.get("delivery") in ("markdown", "url")
        ]
        paths = [
            item["local_path"]
            for item in images
            if item.get("delivery") == "path"
        ]
        parts: List[str] = []
        if sent:
            parts.append(_i18n_t("web_images_f377744281", "{0} 张图已通过 QQ 发送给用户，无需在回复里重复。", (len(sent))))
        if markdown:
            parts.append(_i18n_t("web_images_2c63cbe1ca", "请把以下 Markdown 原样放进你的回复发送给用户：\n") + "\n".join(markdown))
        if paths:
            parts.append(_i18n_t("web_images_d90274ff8d", "其余图片保存在本地：") + "\n".join(paths))
        if not parts:
            parts.append(_i18n_t("web_images_d425632c22", "图片已下载到本地。"))
        return "\n".join(parts)

    @staticmethod
    def _error(message: str, query: str = "") -> str:
        return json.dumps({
            "success": False,
            "query": query,
            "error": message,
            "images": [],
        }, ensure_ascii=False)
