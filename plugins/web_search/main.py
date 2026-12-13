"""Playwright 驱动的网页搜索插件。

设计目标（与「抓一堆链接丢给模型」的朴素做法相比）：

* **给真链接**。百度/搜狗的结果页里，`href` 全是自家跳转地址
  （``www.baidu.com/link?url=...``），模型拿不到真实来源，也判断不了可信度。
  这里会把跳转链解析成最终 URL（只发 HEAD，最多 3 跳），失败时至少保留
  页面上显示的站点名，绝不把跳转地址当成结果 URL 交出去。
* **多引擎互补**。``auto`` 按 ``engines`` 顺序依次尝试，前一个引擎给不够
  ``max_results`` 条就用下一个补；单个引擎触发验证码不会拖垮整次搜索。
* **一处去重**。同一 URL、同一标题、同一域名超过 ``max_per_domain`` 条的
  结果会被压掉，避免「5 条全是同一个下载站」。
* **短时缓存**。同一 query 在 ``cache_ttl`` 秒内直接复用，模型复述问题时
  不必再开一次浏览器。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("web_search")

import asyncio
import json
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse

from bs4 import BeautifulSoup

from src.logger import get_logger
from src.plugin import Plugin, PluginContext
from src.tools import ToolDef

log = get_logger("web_search")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PLUGIN_DIR = _PROJECT_ROOT / "plugins"
_CONFIG_PATH = _PLUGIN_DIR / "config" / "web_search" / "config.yaml"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "browser_type": "chromium",
    "headless": True,
    # 自定义浏览器可执行文件路径，空则用 Playwright 自带浏览器
    "browser_executable_path": "",
    # 空则用 plugins/browser_data/web_search_{browser_type}
    "browser_data_dir": "",
    "default_source": "auto",
    # auto 模式的引擎顺序：先必应（结果质量最稳），再百度（中文覆盖好），
    # 最后搜狗（最容易弹验证码，只当兜底）。
    "engines": ["bing", "baidu", "sogou"],
    "search_timeout": 15000,
    "page_load_wait_ms": 1500,
    # 把百度/搜狗/必应的跳转链接解析成真实 URL
    "resolve_redirects": True,
    "redirect_timeout": 8,
    # 同一域名最多保留几条结果
    "max_per_domain": 2,
    # 想屏蔽的站点（写域名即可，子域名一并命中）
    "blocked_domains": [],
    # 同一 query 的缓存秒数，0 表示不缓存
    "cache_ttl": 300,
    "max_results_limit": 10,
}

_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
]

# 浏览器类型别名归一化：容忍把浏览器显示名 / 常见误写填进 browser_type。
_BROWSER_TYPE_ALIASES: Dict[str, str] = {  # i18n: keep
    "chromium": "chromium",
    "chrome": "chromium",
    "googlechrome": "chromium",
    "headlesschrome": "chromium",
    "firefox": "firefox",
    "gecko": "firefox",
    "webkit": "webkit",
    "safari": "webkit",
}

# 验证码 / 反爬页面的特征串。命中即认为该引擎这次不可用，交给下一个引擎。
_CAPTCHA_SIGNALS = (  # i18n: keep
    "验证码", "安全验证", "请输入验证码", "滑动验证", "点击验证", "反爬",
    "antispider", "captcha", "unusual traffic", "verify you are human",
)

# 结果页里的「自家跳转」URL：这些需要解析成真实地址。
_REDIRECT_MARKERS = ("/link?", "/ck/a?", "/redirect?")  # i18n: keep

# 跟踪参数，去重前统一去掉，否则同一篇文章会有好几条。
_TRACKING_PARAMS = {  # i18n: keep
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "spm", "from", "share_token", "ref", "referrer", "wd", "eqid",
}

# 支持的引擎 id（模型侧看到的也是这些短名）
_ENGINES = ("bing", "baidu", "sogou")  # i18n: keep

_ENGINE_ORDER_FALLBACK = ["bing", "baidu", "sogou"]  # i18n: keep


def _normalize_browser_type(raw: Any) -> str:
    """把用户填写的 browser_type 归一化为 Playwright 引擎名。"""
    key = str(raw or "").strip().lower().replace(" ", "").replace("_", "").replace("-", "")
    if key in _BROWSER_TYPE_ALIASES:
        return _BROWSER_TYPE_ALIASES[key]
    if "chrom" in key:
        return "chromium"
    if "firefox" in key or "gecko" in key:
        return "firefox"
    if "webkit" in key or "safari" in key:
        return "webkit"
    return str(raw or "").strip()


def _safe_text(el, limit: int = 0) -> str:
    """取元素文本。

    不能用 ``get_text(" ")``：搜索引擎把命中的关键词包在 ``<strong>`` 里，
    用空格拼接会把「千恋万花」切成「千恋 万花」。这里按片段拼接，只在两侧
    都是 ASCII 字母数字时补一个空格（英文单词不会粘连，中文不会被拆开）。
    """
    if not el:
        return ""
    pieces: List[str] = []
    out = ""
    for piece in el.stripped_strings:
        pieces.append(piece)
    for piece in pieces:
        if out and re.match(r"[A-Za-z0-9]$", out) and re.match(r"[A-Za-z0-9]", piece):
            out += " "
        out += piece
    text = re.sub(r"\s+", " ", out).strip()
    return text[:limit] if limit else text


def _query_in_page(html: str, query: str, input_ids: Tuple[str, ...]) -> bool:
    """检查结果页里的搜索框是否还是本次 query。

    必应对自动化请求并不总是返回「你搜的东西」：冷启动/被限流时会给一个中间
    跳转页（URL 带 ``rdr=1``），内容却是别的热门搜索。不对 query 做校验的话，
    模型会拿到一屏完全无关的结果——这正是「搜索效果不好」最隐蔽的来源。
    """
    soup = BeautifulSoup(html, "lxml")
    for input_id in input_ids:
        box = soup.select_one(f"#{input_id}")
        if box is None or box.get("value") is None:
            continue
        shown = re.sub(r"\s+", "", str(box.get("value"))).lower()
        wanted = re.sub(r"\s+", "", query).lower()
        if not wanted:
            return True
        if shown == wanted or wanted.startswith(shown) or shown.startswith(wanted):
            return True
        tokens = [t for t in re.split(r"\s+", query.strip()) if t]
        if tokens and sum(1 for t in tokens if t.lower() in shown) / len(tokens) >= 0.6:
            return True
        return False
    # 页面上没有搜索框（比如验证页），交给验证码检测处理
    return True


def _query_tokens(query: str) -> List[str]:
    """把 query 拆成可比对的 token：ASCII 词 + 中文二元组。

    中文不用分词器（jieba 首次加载要几百毫秒，且对短 query 收益不大），
    二元组足够判别「这一屏结果到底是不是在说同一个话题」。
    """
    tokens: List[str] = []
    for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9_.+-]{1,}", query or ""):
        tokens.append(word.lower())
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", query or ""):
        tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    seen: List[str] = []
    for token in tokens:
        if token not in seen:
            seen.append(token)
    return seen


def _match_count(item: Dict[str, str], tokens: List[str]) -> int:
    haystack = (item.get("title", "") + " " + item.get("snippet", "")).lower()
    return sum(1 for token in tokens if token in haystack)


def _relevance_ratio(items: List[Dict[str, str]], tokens: List[str]) -> float:
    if not items or not tokens:
        return 1.0
    hit = sum(1 for item in items if _match_count(item, tokens) > 0)
    return hit / len(items)


def _strong_relevance_ratio(items: List[Dict[str, str]], tokens: List[str]) -> float:
    """命中「够多个」query 词的结果占比。

    只命中一个词的结果不一定对：查「python asyncio gather 用法」时，
    python.org 首页只命中 python 也算命中，但那不是答案。要求至少命中
    2 个词（单 token 查询则命中 1 个即可），才能算「这个引擎给够了」。
    """
    if not items or not tokens:
        return 1.0
    need = 2 if len(tokens) > 1 else 1
    hit = sum(1 for item in items if _match_count(item, tokens) >= need)
    return hit / len(items)


def _is_engine_internal(url: str) -> bool:
    """判断是不是搜索引擎自己的页面（不是搜索结果指向的网页）。

    百度会在结果里塞「精选笔记」「相关推荐」这类站内链接，交给模型等于噪音。
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "/").lower()
    if host in ("www.baidu.com", "baidu.com", "m.baidu.com"):
        return path.startswith(("/s", "/search", "/sf", "/from"))
    if host in ("www.sogou.com", "sogou.com"):
        return path.startswith(("/web", "/sogou", "/link"))
    if host in ("www.bing.com", "bing.com", "cn.bing.com"):
        return path.startswith(("/search", "/ck"))
    return False


def _detect_captcha(text: str) -> bool:
    low = (text or "").lower()
    return any(signal in low for signal in _CAPTCHA_SIGNALS)


def _domain(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return ""
    return host[4:] if host.startswith("www.") else host


def _is_redirect_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if not any(marker in (parsed.path or "") + "?" for marker in _REDIRECT_MARKERS):
        return False
    return True


def _absolute_url(url: str, base: str = "") -> str:
    """把相对地址补成绝对地址；百度的 http 跳转统一升级为 https。"""
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        if base:
            parsed = urlparse(base)
            return f"{parsed.scheme}://{parsed.netloc}{url}"
        return url
    if not re.match(r"^https?://", url, re.I):
        return "https://" + url
    return url


def _clean_url(url: str) -> str:
    """去掉 fragment 与跟踪参数，供去重使用。"""
    url = _absolute_url(url)
    if not url:
        return ""
    try:
        parsed = urlparse(url)
    except Exception:
        return url
    if not parsed.netloc:
        return url
    query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
             if k.lower() not in _TRACKING_PARAMS]
    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    return urlunparse((parsed.scheme or "https", parsed.netloc.lower(), path,
                       "", urlencode(query), ""))


def _title_key(title: str) -> str:
    return re.sub(r"[\s\W_]+", "", (title or "").lower())[:40]


class WebSearchPlugin(Plugin):
    name = "web_search"
    description = _i18n_t("web_search_23f6fcb356", "基于 Playwright 的网页搜索（必应/百度/搜狗，返回真实链接）")

    def __init__(self):
        super().__init__()
        self._lock = asyncio.Lock()
        self._loop = None
        self._loop_ready = threading.Event()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._loop_ready.wait()
        self._playwright = None
        self._browser_context = None
        self._cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop_ready.set()
        self._loop.run_forever()

    def _sync(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result()

    def _load_config(self) -> Dict[str, Any]:
        cfg = dict(DEFAULT_CONFIG)
        if _CONFIG_PATH.exists():
            try:
                import yaml
                with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
                    user_cfg = yaml.safe_load(f) or {}
                if isinstance(user_cfg, dict):
                    cfg.update(user_cfg)
            except Exception:
                pass
        return cfg

    @property
    def _cfg(self) -> Dict[str, Any]:
        if not hasattr(self, "_config_cache"):
            self._config_cache = self._load_config()
        return self._config_cache

    # ---- 浏览器生命周期 ----

    async def _ensure_browser(self):
        # 浏览器上下文可能因崩溃/被系统关闭而失效：这时必须重启，
        # 不能只看它是否为 None（否则会拿失效上下文去 new_page 报错）。
        if self._browser_context:
            try:
                if not self._browser_context.is_closed:
                    return
            except Exception:
                pass
        async with self._lock:
            if self._browser_context:
                try:
                    if not self._browser_context.is_closed:
                        return
                except Exception:
                    pass
                await self._close_browser()
            await self._launch_browser()

    async def _launch_browser(self):
        from playwright.async_api import async_playwright

        bt = _normalize_browser_type(self._cfg.get("browser_type", "chromium"))
        launch_args = ["--no-sandbox", "--disable-setuid-sandbox",
                       "--disable-dev-shm-usage",
                       "--disable-blink-features=AutomationControlled"]

        data_dir = str(self._cfg.get("browser_data_dir", "") or "").strip()
        if not data_dir:
            data_dir = str(_PLUGIN_DIR / "browser_data" / f"web_search_{bt}")

        self._playwright = await async_playwright().start()
        launcher = getattr(self._playwright, bt, None)
        if launcher is None:
            raise ValueError(_i18n_t("web_search_945ddce7d0", "不支持的浏览器类型: {0}", (bt)))

        kwargs: Dict[str, Any] = {
            "headless": bool(self._cfg.get("headless", True)),
            "args": launch_args,
            "user_agent": random.choice(_USER_AGENTS),
            "viewport": {"width": 1280, "height": 800},
            "locale": "zh-CN",
        }
        exec_path = str(self._cfg.get("browser_executable_path", "") or "").strip()
        if exec_path:
            kwargs["executable_path"] = exec_path

        self._browser_context = await launcher.launch_persistent_context(data_dir, **kwargs)

        await self._browser_context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            Object.defineProperty(navigator, 'plugins', {
                get: () => [1, 2, 3, 4, 5],
            });
            Object.defineProperty(navigator, 'languages', {
                get: () => ['zh-CN', 'zh', 'en'],
            });
        """)

    async def _close_browser(self):
        try:
            if self._browser_context:
                await self._browser_context.close()
            if self._playwright:
                await self._playwright.stop()
        except Exception:
            pass
        finally:
            self._browser_context = None
            self._playwright = None

    async def _fetch_page(self, url: str, wait_selector: Optional[str] = None,
                          block_assets: bool = True) -> Tuple[Optional[str], str]:
        timeout = int(self._cfg.get("search_timeout", 15000) or 15000)
        page_load_wait = int(self._cfg.get("page_load_wait_ms", 1500) or 0)
        page = await self._browser_context.new_page()
        try:
            if block_assets:
                # 结果页只需要 DOM，图片/字体/媒体没必要下载
                await page.route("**/*", self._route_assets)
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            # 被反爬拦下时页面里根本不会有结果节点，别把 15s 全耗在选择器上
            if _detect_captcha(page.url or ""):
                return await page.content(), page.url
            if wait_selector:
                try:
                    await page.wait_for_selector(wait_selector,
                                                 timeout=min(timeout, 6000),
                                                 state="attached")
                except Exception:
                    pass
            if page_load_wait:
                await page.wait_for_timeout(page_load_wait)
            return await page.content(), page.url
        except Exception as exc:
            log.debug(_i18n_t("web_search_f10454d7d0", "页面抓取失败 {0}: {1}", (url), (exc)))
            return None, url
        finally:
            try:
                await page.close()
            except Exception:
                pass

    @staticmethod
    async def _route_assets(route):
        try:
            if route.request.resource_type in ("image", "font", "media"):
                await route.abort()
            else:
                await route.continue_()
        except Exception:
            pass

    # ---- 跳转链接解析 ----

    async def _resolve_redirects(self, urls: List[str]) -> Dict[str, str]:
        """把 ``baidu.com/link`` 之类的跳转地址解析成最终 URL。

        只发 HEAD（部分站点不支持 HEAD 时退回 GET），最多跟 3 跳；失败就原样
        保留，宁可少给一条信息也不抛错。
        """
        targets = [u for u in urls if _is_redirect_url(u)]
        if not targets or not self._cfg.get("resolve_redirects", True):
            return {}
        try:
            import httpx
        except ImportError:
            return {}

        timeout = float(self._cfg.get("redirect_timeout", 8) or 8)
        headers = {
            "User-Agent": random.choice(_USER_AGENTS),
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }

        async def _one(url: str) -> Tuple[str, str]:
            current = url
            try:
                async with httpx.AsyncClient(timeout=timeout, follow_redirects=False,
                                            headers=headers) as client:
                    for _ in range(3):
                        if not _is_redirect_url(current):
                            break
                        location = ""
                        try:
                            resp = await client.head(current)
                            location = resp.headers.get("location", "")
                        except Exception:
                            location = ""
                        if not location:
                            try:
                                resp = await client.get(current)
                                location = resp.headers.get("location", "")
                            except Exception:
                                location = ""
                        if not location:
                            break
                        current = _absolute_url(location, current)
            except Exception:
                return url, url
            return url, current

        pairs = await asyncio.gather(*(_one(u) for u in targets), return_exceptions=True)
        mapping: Dict[str, str] = {}
        for pair in pairs:
            if isinstance(pair, Exception):
                continue
            original, final = pair
            if final and final != original:
                mapping[original] = final
        return mapping

    # ---- 各引擎解析 ----

    async def _engine_bing(self, query: str, limit: int) -> Dict[str, Any]:
        """必应：直接请求结果页，比「进首页再输入」更快也更稳。"""
        url = ("https://www.bing.com/search?q=" + quote(query)
               + "&setlang=zh-Hans&count=20")
        html, _final = await self._fetch_page(url, "li.b_algo")
        if not html:
            return {"items": [], "error": _i18n_t("web_search_9ca409c351", "必应搜索无法访问")}
        if _detect_captcha(html):
            return {"items": [], "error": _i18n_t("web_search_37f95ac03e", "必应搜索触发验证")}
        # 冷启动时必应可能返回一个「中间跳转页」，页面内容和 query 无关；
        # 再请求一次通常就正常了（顺便把 Cookie 暖热）。
        if not _query_in_page(html, query, ("sb_form_q",)):
            log.debug(_i18n_t("web_search_9b44c389b6", "必应首屏与查询不符，重试一次: {0}"), query)
            html, _final = await self._fetch_page(url, "li.b_algo")
            if not html:
                return {"items": [], "error": _i18n_t("web_search_9ca409c351", "必应搜索无法访问")}
            if _detect_captcha(html):
                return {"items": [], "error": _i18n_t("web_search_37f95ac03e", "必应搜索触发验证")}
            if not _query_in_page(html, query, ("sb_form_q",)):
                return {"items": [], "error": _i18n_t("web_search_4249553d66", "必应返回了与查询无关的页面")}

        items: List[Dict[str, str]] = []
        soup = BeautifulSoup(html, "lxml")
        for node in soup.select("#b_results > li.b_algo, #b_results li.b_algo"):
            if len(items) >= limit:
                break
            link = node.select_one("h2 a[href]")
            if not link:
                continue
            title = _safe_text(link)
            href = link.get("href", "")
            if not title or not href.startswith("http"):
                continue
            snippet = _safe_text(
                node.select_one(".b_caption p")
                or node.select_one(".b_algoSlug")
                or node.select_one(".b_lineclamp2")
                or node.select_one("p")
            )
            # 必应偶尔把摘要塞在同一个 p 里带「阅读更多」后缀
            snippet = re.sub(r"\s*(阅读更多|Read more)$", "", snippet).strip()
            items.append({"title": title, "url": href, "snippet": snippet})
        if not items:
            return {"items": [], "error": _i18n_t("web_search_458c324c0f", "必应搜索未返回有效结果")}
        return {"items": items, "error": ""}

    async def _engine_baidu(self, query: str, limit: int) -> Dict[str, Any]:
        """百度：新页面的有机结果是 ``tpl=www_index`` 且带 ``/link?url=`` 跳转。"""
        url = "https://www.baidu.com/s?wd=" + quote(query)
        html, _final = await self._fetch_page(url, "#content_left")
        if not html:
            return {"items": [], "error": _i18n_t("web_search_b198a3946c", "百度搜索无法访问")}
        if _detect_captcha(html):
            return {"items": [], "error": _i18n_t("web_search_b190163207", "百度搜索触发安全验证")}
        if not _query_in_page(html, query, ("kw",)):
            return {"items": [], "error": _i18n_t("web_search_78f9a3d0d1", "百度返回了与查询无关的页面")}

        # 这些 tpl 是推荐位 / 聚合卡片，不是可点击的原始网页
        skip_tpl = {"recommend_list", "new_baikan_index", "ai_agent_distribute",
                    "baikan_word", "san"}  # i18n: keep

        items: List[Dict[str, str]] = []
        soup = BeautifulSoup(html, "lxml")
        root = soup.select_one("#content_left") or soup
        for node in root.select("div.c-container"):
            if len(items) >= limit:
                break
            classes = " ".join(node.get("class") or [])
            tpl = (node.get("tpl") or "").strip()
            if tpl in skip_tpl:
                continue
            if node.get("data-tuiguang") or "tuiguang" in classes:
                continue
            link = node.select_one("h3 a[href]")
            if not link:
                continue
            title = _safe_text(link)
            href = _absolute_url(link.get("href", ""), "https://www.baidu.com")
            if href.startswith("http://") and "baidu.com" in href:
                href = "https://" + href[len("http://"):]
            if not title or not href.startswith("http"):
                continue
            snippet = _safe_text(
                node.select_one('[class*="abstract"]')
                or node.select_one('[class*="summary"]')
                or node.select_one(".c-span-last")
                or node.select_one('[class*="content-right"]')
            )
            site = _safe_text(
                node.select_one(".cosc-source-text")
                or node.select_one('[class*="source-text"]')
                or node.select_one(".c-showurl")
                or node.select_one('[class*="siteLink"]')
            )
            items.append({"title": title, "url": href, "snippet": snippet, "site": site})
        if not items:
            return {"items": [], "error": _i18n_t("web_search_5df8be3643", "百度搜索未返回有效结果")}
        return {"items": items, "error": ""}

    async def _engine_sogou(self, query: str, limit: int) -> Dict[str, Any]:
        url = "https://www.sogou.com/web?query=" + quote(query)
        html, _final = await self._fetch_page(url, ".rb, .vrwrap")
        if not html:
            return {"items": [], "error": _i18n_t("web_search_88fc59bf1f", "搜狗搜索无法访问")}
        if _detect_captcha(html):
            return {"items": [], "error": _i18n_t("web_search_b357562b2d", "搜狗搜索触发验证码")}
        if not _query_in_page(html, query, ("query", "upquery")):
            return {"items": [], "error": _i18n_t("web_search_c7efe3bd77", "搜狗返回了与查询无关的页面")}

        items: List[Dict[str, str]] = []
        soup = BeautifulSoup(html, "lxml")
        for node in soup.select(".rb, .vrwrap"):
            if len(items) >= limit:
                break
            classes = node.get("class") or []
            if "middle-better-hintBox" in classes:
                continue
            heading = node.select_one("h3.pt") or node.select_one("h3.vr-title") or node.select_one("h3")
            link = heading.select_one("a[href]") if heading else None
            if not link:
                continue
            title = _safe_text(link)
            if not title:
                continue
            cite = node.select_one("a.citeLinkClass")
            href = (cite.get("href", "") if cite else "") or link.get("href", "")
            href = _absolute_url(href, "https://www.sogou.com")
            if not href.startswith("http"):
                continue
            snippet = _safe_text(
                node.select_one(".str-text")
                or node.select_one(".str-info")
                or node.select_one(".space-txt")
                or node.select_one(".text-l")
                or node.select_one("div.ft")
            )
            items.append({"title": title, "url": href, "snippet": snippet})
        if not items:
            return {"items": [], "error": _i18n_t("web_search_90f4f07324", "搜狗搜索未返回有效结果")}
        return {"items": items, "error": ""}

    # ---- 去重 / 排序 ----

    def _merge(self, items: List[Dict[str, str]], limit: int,
               query: str = "") -> List[Dict[str, str]]:
        blocked = [str(d).strip().lower().lstrip(".") for d in
                   (self._cfg.get("blocked_domains") or []) if str(d).strip()]
        per_domain_limit = max(1, int(self._cfg.get("max_per_domain", 2) or 1))

        seen_urls: set = set()
        seen_titles: set = set()
        per_domain: Dict[str, int] = {}
        merged: List[Dict[str, str]] = []
        for item in items:
            url = item.get("url", "")
            title = item.get("title", "")
            if not url or not title:
                continue
            key_url = _clean_url(url)
            key_title = _title_key(title)
            if key_url in seen_urls or key_title in seen_titles:
                continue
            domain = _domain(url)
            if _is_engine_internal(url):
                continue
            if domain and any(domain == b or domain.endswith("." + b) for b in blocked):
                continue
            if domain and per_domain.get(domain, 0) >= per_domain_limit:
                continue
            seen_urls.add(key_url)
            seen_titles.add(key_title)
            per_domain[domain] = per_domain.get(domain, 0) + 1
            site = (item.get("site", "") or domain).strip().strip("/")
            merged.append({"title": title, "url": url,
                           "snippet": item.get("snippet", ""),
                           "site": site})
        # 排序：与 query 命中词多的先，其次有摘要的（稳定排序，同分保留引擎顺序）
        tokens = _query_tokens(query)
        merged.sort(key=lambda it: (-_match_count(it, tokens), 0 if it.get("snippet") else 1))
        return merged[:limit]

    # ---- 主流程 ----

    def _engines_for(self, source: str) -> List[str]:
        configured = [str(e).strip().lower() for e in
                      (self._cfg.get("engines") or _ENGINE_ORDER_FALLBACK)]
        configured = [e for e in configured if e in _ENGINES] or list(_ENGINE_ORDER_FALLBACK)
        if not source or source == "auto":
            # 配置里的 default_source 只在调用方没指定时生效
            configured_default = str(self._cfg.get("default_source", "auto") or "auto").strip().lower()
            if configured_default in _ENGINES:
                return [configured_default]
            return configured
        return [source] if source in _ENGINES else configured

    async def _search(self, query: str, max_results: int, source: str) -> Dict[str, Any]:
        engines = self._engines_for(source)
        limit_cap = max(1, int(self._cfg.get("max_results_limit", 10) or 10))
        limit = max(1, min(int(max_results or 5), limit_cap))

        collected: List[Dict[str, str]] = []
        errors: Dict[str, str] = {}
        used: List[str] = []
        tokens = _query_tokens(query)
        enough = False
        for engine in engines:
            # 只有「结果够多」且「相关度够强」时才提前收工；弱结果继续问下一个引擎
            if enough and len(self._merge(collected, limit, query)) >= limit:
                break
            handler = {"bing": self._engine_bing,
                       "baidu": self._engine_baidu,
                       "sogou": self._engine_sogou}[engine]
            engine_timeout = max(10.0, (int(self._cfg.get("search_timeout", 15000))
                                        + int(self._cfg.get("page_load_wait_ms", 1500))) / 1000 + 5)
            try:
                outcome = await asyncio.wait_for(handler(query, limit), timeout=engine_timeout)
            except asyncio.TimeoutError:
                errors[engine] = _i18n_t("web_search_ff06c243d7", "超时")
                continue
            except Exception as exc:
                errors[engine] = str(exc)
                continue
            if outcome.get("error"):
                errors[engine] = outcome["error"]
            items = outcome.get("items") or []
            if items:
                # 必应/百度被限流时会「正常返回」一屏和 query 完全无关的结果，
                # 这类结果比没有结果更糟：它会直接污染模型对事实的判断。
                if _relevance_ratio(items, tokens) < 0.34:
                    errors[engine] = _i18n_t("web_search_314c59f735", "返回结果与查询无关（疑似被限流）")
                    continue
                used.append(engine)
                collected.extend(items)
                enough = _strong_relevance_ratio(items, tokens) >= 0.5

        if not collected:
            detail = "；".join(f"{k}: {v}" for k, v in errors.items())
            return {"error": _i18n_t("web_search_b0ef2bac15", "所有搜索引擎均不可用（{0}）",
                                     (detail or "?",)), "results": []}

        # 解析跳转链接后再去重：同一个站点经不同跳转出现两次的情况很常见
        redirect_map = await self._resolve_redirects([it["url"] for it in collected])
        for item in collected:
            real = redirect_map.get(item["url"])
            if real:
                item["url"] = real
                item["site"] = item.get("site") or _domain(real)

        results = self._merge(collected, limit, query)
        if not results:
            return {"error": _i18n_t("web_search_3036f25664", "搜索结果去重后为空"), "results": []}
        payload: Dict[str, Any] = {
            "query": query,
            "source": used[0] if len(used) == 1 else "+".join(used),
            "count": len(results),
            "results": results,
        }
        if errors and len(used) < len(engines):
            payload["engine_errors"] = errors
        return payload

    async def _search_cached(self, query: str, max_results: int, source: str) -> Dict[str, Any]:
        ttl = float(self._cfg.get("cache_ttl", 300) or 0)
        key = f"{source}|{max_results}|{query}"
        now = time.time()
        if ttl > 0:
            hit = self._cache.get(key)
            if hit and now - hit[0] < ttl:
                return hit[1]
        await self._ensure_browser()
        result = await self._search(query, max_results, source)
        if ttl > 0 and "error" not in result:
            self._cache[key] = (now, result)
            if len(self._cache) > 64:
                oldest = min(self._cache, key=lambda k: self._cache[k][0])
                self._cache.pop(oldest, None)
        return result

    # ---- 生命周期 ----

    def on_load(self, ctx: PluginContext):
        if not self._cfg.get("enabled", True):
            log.info(_i18n_t("web_search_b6255e13d2", "web_search 已在配置中关闭"))
            return
        ctx.tool_registry.register(ToolDef(
            name="web_search",
            description=(
                _i18n_t("web_search_51e92cfe47", "搜索互联网并返回结果列表（标题 + 真实 URL + 摘要）。"
                "auto 模式会按必应 → 百度 → 搜狗的顺序取够所需条数，单个引擎被验证码"
                "拦截时会自动换下一个，结果已跨引擎去重、并已把跳转链接换成真实地址。"
                "需要详细内容时，把返回的 url 交给 fetch_webpage 读取全文。")
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": _i18n_t("web_search_51c25edb91", "搜索关键词，可直接包含 site: 等搜索语法")},
                    "max_results": {"type": "integer", "description": _i18n_t("web_search_5497dec7cf", "返回结果数量，默认 5，最多 10"),
                                    "minimum": 1, "maximum": 10},
                    "source": {
                        "type": "string",
                        "description": _i18n_t("web_search_8b71998f84", "搜索引擎：auto（默认，多引擎互补）、bing（必应）、baidu（百度）、sogou（搜狗）"),
                        "enum": ["auto", "bing", "baidu", "sogou"],
                    },
                },
                "required": ["query"],
            },
            handler=self._web_search,
        ))

    def on_unload(self, ctx: Optional[PluginContext]):
        try:
            self._sync(self._close_browser())
        except Exception:
            pass
        if self._loop:
            self._loop.call_soon_threadsafe(self._loop.stop)

    def _web_search(self, query: str, max_results: int = 5, source: str = "auto") -> str:
        query = (query or "").strip()
        if not query:
            return json.dumps({"error": _i18n_t("web_search_99647f1e7e", "搜索关键词不能为空"),
                               "results": []}, ensure_ascii=False)
        try:
            result = self._sync(self._search_cached(query, max_results, source))
            return json.dumps(result, ensure_ascii=False)
        except Exception as exc:
            log.exception(_i18n_t("web_search_6dc18b092e", "网页搜索失败"))
            return json.dumps({"error": str(exc), "results": []}, ensure_ascii=False)

