from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("fetch_url")

import asyncio
import json
import random
import re
import threading
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from src.logger import get_logger
from src.plugin import Plugin, PluginContext
from src.tools import ToolDef

try:
    from markdownify import markdownify as _md_convert
except ImportError:
    _md_convert = None

log = get_logger("fetch_url")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PLUGIN_DIR = _PROJECT_ROOT / "plugins"
_CONFIG_PATH = _PLUGIN_DIR / "config" / "fetch_url" / "config.yaml"

_DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "browser_type": "chromium",
    "headless": True,
    "browser_executable_path": "",  # 自定义浏览器可执行文件路径，空则使用 Playwright 内置浏览器（Arch 用户可设为 "/usr/bin/chromium" 等）
    "browser_data_dir": "",  # 空字符串 = 使用默认路径 plugins/browser_data/fetch_url_{browser_type}
    "page_timeout": 30000,
    "page_load_wait_ms": 1000,
    "block_images": True,
    "max_fetch_bytes": 2 * 1024 * 1024,
}

_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
]

_MAX_OUTPUT_LENGTH = 8000

# 浏览器类型别名归一化：容忍把浏览器显示名 / 常见误写
# （如 "Google Chrome"、"Gooogle Chrome"、"chrome"）填进 browser_type。
_BROWSER_TYPE_ALIASES: Dict[str, str] = {
    "chromium": "chromium",
    "chrome": "chromium",
    "googlechrome": "chromium",
    "headlesschrome": "chromium",
    "firefox": "firefox",
    "gecko": "firefox",
    "webkit": "webkit",
    "safari": "webkit",
}


def _normalize_browser_type(raw: Any) -> str:
    """把用户填写的 browser_type 归一化为 Playwright 引擎名。

    Playwright 只认 chromium / firefox / webkit，但用户很容易顺手填成
    "Google Chrome" 这类显示名（甚至拼错成 "Gooogle Chrome"）。
    这里做宽松匹配，只要包含关键字就归一到对应内核，避免直接抛错。
    """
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


# ---- HTML → Markdown 工具函数（保持不变） ----

def _extract_title(html: str) -> Optional[str]:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.DOTALL | re.IGNORECASE)
    if m:
        return _clean_text(m.group(1))
    return None


def _html_to_markdown(html: str) -> str:
    html = _strip_unwanted_tags(html)

    if _md_convert is not None:
        try:
            soup = BeautifulSoup(html, "html.parser")
            body = soup.find("body") or soup
            for tag in body.find_all(["script", "style", "nav", "footer", "header", "aside"]):
                tag.decompose()
            html = str(body)
            md = _md_convert(html, heading_style="ATX", strip=["img", "a"])
            return _clean_markdown(md)
        except Exception:
            pass

    return _basic_extract_text(html)


def _strip_unwanted_tags(html: str) -> str:
    html = re.sub(r"<script[^>]*>.*?</script>", "", html, flags=re.DOTALL | re.IGNORECASE)
    html = re.sub(r"<style[^>]*>.*?</style>", "", html, flags=re.DOTALL | re.IGNORECASE)
    html = re.sub(r"<nav[^>]*>.*?</nav>", "", html, flags=re.DOTALL | re.IGNORECASE)
    html = re.sub(r"<footer[^>]*>.*?</footer>", "", html, flags=re.DOTALL | re.IGNORECASE)
    return html


def _basic_extract_text(html: str) -> str:
    body = html.split("</head>", 1)[-1] if "</head>" in html else html
    body = re.sub(r"<br\s*/?>", "\n", body)
    body = re.sub(r"</(p|div|h[1-6]|li|tr|blockquote|pre|th|td)>", "\n", body)
    body = re.sub(r"<li[^>]*>", "  - ", body)
    body = re.sub(r"<h[1-6][^>]*>", "## ", body)
    body = re.sub(r"<[^>]+>", "", body)
    body = re.sub(r"&nbsp;", " ", body)
    body = re.sub(r"&lt;", "<", body)
    body = re.sub(r"&gt;", ">", body)
    body = re.sub(r"&amp;", "&", body)
    body = re.sub(r"&[a-zA-Z]+;", "", body)
    body = re.sub(r" +\n", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return body.strip()


def _clean_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _clean_markdown(md: str) -> str:
    md = re.sub(r"\n{3,}", "\n\n", md)
    md = re.sub(r" +\n", "\n", md)
    return md.strip()


# ---- PDF 处理（使用 httpx 保留） ----

def _handle_pdf(url: str, max_length: int, max_bytes: int = 0) -> str:
    """使用 httpx 下载 PDF 内容并解析（Playwright 不擅长处理原始 PDF 字节流）"""
    try:
        import httpx
    except ImportError:
        return json.dumps(
            {"error": _i18n_t("fetch_url_ac9a8c980c", "PDF 解析需要安装 httpx: pip install httpx")},
            ensure_ascii=False,
        )

    try:
        import PyPDF2
    except ImportError:
        return json.dumps(
            {"error": _i18n_t("fetch_url_1eb26346b3", "PDF 解析需要安装 PyPDF2: pip install PyPDF2")},
            ensure_ascii=False,
        )

    try:
        import io

        with httpx.Client(timeout=30.0, follow_redirects=True) as client:
            resp = client.get(
                url,
                headers={
                    "User-Agent": random.choice(_USER_AGENTS),
                    "Accept": "application/pdf,*/*",
                },
            )
            resp.raise_for_status()
            limit = max_bytes or _DEFAULT_CONFIG["max_fetch_bytes"]
            raw = resp.content[:limit]

        reader = PyPDF2.PdfReader(io.BytesIO(raw))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)

        if len(text) > max_length:
            text = text[:max_length] + _i18n_t("fetch_url_b777a60f06", "\n\n*[内容已截断]*")

        return json.dumps(
            {"url": url, "title": "", "content": text, "length": len(text)},
            ensure_ascii=False,
        )
    except Exception as e:
        return json.dumps({"error": _i18n_t("fetch_url_7622084f61", "PDF 解析失败: {0}", (e))}, ensure_ascii=False)


# ---- Plugin 类 ----

class FetchUrlPlugin(Plugin):
    name = "fetch_url"
    description = _i18n_t("fetch_url_6ded77b757", "使用 Playwright 获取网页内容（支持 JS 渲染）并转换为 Markdown 格式")

    def __init__(self):
        super().__init__()
        self._lock = asyncio.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_ready = threading.Event()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._loop_ready.wait()
        self._playwright = None
        self._browser_context = None

    # ---- async 事件循环管理 ----

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop_ready.set()
        self._loop.run_forever()

    def _sync(self, coro):
        """在后台事件循环中同步执行一个协程"""
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result()

    # ---- 配置 ----

    def _load_config(self) -> Dict[str, Any]:
        cfg = dict(_DEFAULT_CONFIG)
        if _CONFIG_PATH.exists():
            try:
                import yaml

                with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
                    user_cfg = yaml.safe_load(f) or {}
                cfg.update(user_cfg)
            except Exception:
                pass
        return cfg

    @property
    def _cfg(self) -> Dict[str, Any]:
        if not hasattr(self, "__config_cache"):
            self.__config_cache = self._load_config()
        return self.__config_cache

    # ---- 浏览器生命周期 ----

    async def _ensure_browser(self):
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

        bt = _normalize_browser_type(self._cfg["browser_type"])
        headless = self._cfg["headless"]
        launch_args = [
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-blink-features=AutomationControlled",
        ]

        self._playwright = await async_playwright().start()
        launcher = getattr(self._playwright, bt, None)
        if launcher is None:
            raise ValueError(_i18n_t("fetch_url_945ddce7d0", "不支持的浏览器类型: {0}", (bt)))

        # 浏览器数据目录：优先用配置指定的路径，否则使用默认路径
        data_dir = self._cfg.get("browser_data_dir", "").strip()
        if not data_dir:
            data_dir = str(_PLUGIN_DIR / "browser_data" / f"fetch_url_{bt}")

        launch_kwargs: Dict[str, Any] = {
            "headless": headless,
            "args": launch_args,
            "user_agent": random.choice(_USER_AGENTS),
            "viewport": {"width": 1280, "height": 800},
            "locale": "zh-CN",
        }

        exec_path = self._cfg.get("browser_executable_path", "").strip()
        if exec_path:
            launch_kwargs["executable_path"] = exec_path

        self._browser_context = await launcher.launch_persistent_context(
            data_dir,
            **launch_kwargs,
        )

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

    # ---- 核心抓取逻辑 ----

    @staticmethod
    async def _block_heavy_assets(route):
        try:
            if route.request.resource_type in ("image", "font", "media"):
                await route.abort()
            else:
                await route.continue_()
        except Exception:
            pass

    async def _fetch_page(self, url: str) -> str:
        """用 Playwright 抓取页面并返回 HTML 字符串"""
        timeout = self._cfg.get("page_timeout", 30000)
        page_load_wait = self._cfg.get("page_load_wait_ms", 1000)
        block_images = self._cfg.get("block_images", True)

        page = await self._browser_context.new_page()
        try:
            # 可选：拦截图片/字体/媒体以加速。
            # 注意：Playwright 的 route 通配符不支持 ``{png,jpg}`` 这种花括号展开，
            # 原来的写法实际上一条都没拦到；这里按 resource_type 判断。
            # 也不能拦 CSS：很多站点靠样式表判断「浏览器是否正常」，
            # 拦掉后会返回一段「脚本未运行」的降级文案，正文反而抓不到。
            if block_images:
                await page.route("**/*", self._block_heavy_assets)

            await page.goto(url, wait_until="domcontentloaded", timeout=timeout)

            # 额外等待确保动态内容渲染
            await page.wait_for_timeout(page_load_wait)

            return await page.content()
        finally:
            await page.close()

    async def _do_fetch(self, url: str, max_length: int) -> str:
        """异步抓取主逻辑"""
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return json.dumps(
                {"error": _i18n_t("fetch_url_045c717c04", "无效的 URL: {0}，需要包含 http:// 或 https://", (url))},
                ensure_ascii=False,
            )

        await self._ensure_browser()

        try:
            html = await self._fetch_page(url)
        except Exception as e:
            return json.dumps({"error": _i18n_t("fetch_url_d875af7577", "页面加载失败: {0}", (e))}, ensure_ascii=False)

        if not html:
            return json.dumps({"error": _i18n_t("fetch_url_b20523aaa9", "页面内容为空")}, ensure_ascii=False)

        # 检测是否为 PDF（Playwright 中 PDF 不会返回有效的 HTML）
        if html.strip().startswith("%PDF") or "<html" not in html[:500].lower():
            return _handle_pdf(url, max_length,
                               int(self._cfg.get("max_fetch_bytes", 0) or 0))

        title = _extract_title(html)
        markdown = _html_to_markdown(html)

        if len(markdown) > max_length:
            markdown = markdown[:max_length] + _i18n_t("fetch_url_b777a60f06", "\n\n*[内容已截断]*")

        return json.dumps(
            {
                "url": url,
                "title": title or "",
                "content": markdown,
                "length": len(markdown),
            },
            ensure_ascii=False,
        )

    # ---- Plugin 生命周期 ----

    def on_load(self, ctx: PluginContext):
        if not self._cfg.get("enabled", True):
            log.info(_i18n_t("fetch_url_89fe23531e", "fetch_url 已在配置中关闭"))
            return
        ctx.tool_registry.register(
            ToolDef(
                name="fetch_webpage",
                description=(
                    _i18n_t("fetch_url_c522501243", "获取指定 URL 的网页内容并转换为 Markdown 格式。"
                    "适用于阅读在线文档、技术文章、新闻等。返回转换后的 Markdown 文本。")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": _i18n_t("fetch_url_eb98268429", "要获取的网页完整 URL（需包含 http:// 或 https://）"),
                        },
                        "max_length": {
                            "type": "integer",
                            "description": _i18n_t("fetch_url_c5e3917e3e", "返回内容的最大字符数，默认 8000，最大 50000"),
                            "minimum": 500,
                            "maximum": 50000,
                        },
                    },
                    "required": ["url"],
                },
                handler=self._fetch_webpage,
            )
        )

    def on_unload(self, ctx: PluginContext):
        try:
            self._sync(self._close_browser())
        except Exception:
            pass
        if self._loop:
            self._loop.call_soon_threadsafe(self._loop.stop)

    def _fetch_webpage(self, url: str, max_length: int = _MAX_OUTPUT_LENGTH) -> str:
        """同步入口，供 ToolDef.handler 调用"""
        max_length = min(max(max_length, 500), 50000)
        try:
            return self._sync(self._do_fetch(url, max_length))
        except Exception as e:
            return json.dumps({"error": str(e)}, ensure_ascii=False)
