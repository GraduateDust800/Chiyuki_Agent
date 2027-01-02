"""混合网页搜索插件：Exa 语义检索为主，Playwright 抓取百度兜底。

设计目标（与「抓一堆链接丢给模型」的朴素做法相比）：

* **语义索引优先**。实测消费者搜索引擎结果页在自动化/机房 IP 下经常降级为
  「只匹配首词」的页面，调 headless、超时或引擎顺序都救不回来。``exa`` 后端
  直接走 Exa 语义检索（优先复用 Exa MCP，支持 ``exa_api_key`` 独立额度），
  拿正文高亮而非 SERP 片段，无需启动浏览器。
* **逐条过滤与重排**。不再只看整屏「有没有命中一个词」，而是对每条结果计算
  加权词覆盖率、特异词命中、标题命中、首页/聚合页惩罚、语言错配惩罚与
  时效加权；不达标的结果宁可少返回几条也不拿来凑满 ``limit``。
* **给真链接**。百度的跳转地址解析成最终 URL（HEAD/GET，最多 3 跳），
  绝不把跳转地址、广告位或百度图片搜索页这类聚合页当成结果交出去。
* **百度结果清洗**。推广位（``data-tuiguang`` / ``cmatchid`` / 「广告」角标 /
  点击追踪链接）在解析阶段直接丢弃；解析出真实域名后，再按
  ``baidu_blocked_domains``（百度自家低质聚合页、短视频/笔记站、文档农场等）
  过滤——这份列表只作用于百度，不影响 Exa 的结果。
* **互补与兜底**。``auto`` 默认先用 Exa；只有 Exa 有效结果不足或限流失败时，
  才调用百度补位，全部去重后再统一重排。必应 / 搜狗实现仍保留，但不再默认
  启用（必应在机房 IP 下降级严重，搜狗几乎必弹验证码）。
* **热加载与短时缓存**。``config.yaml`` 修改后按 mtime 自动生效；同一 query
  在 ``cache_ttl`` 秒内直接复用，减少免费额度消耗。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("web_search")

import asyncio
import datetime
import functools
import json
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlparse, urlunparse

from bs4 import BeautifulSoup

from src.logger import get_logger
from src.plugin import Plugin, PluginContext
from src.tools import ToolDef

log = get_logger("web_search")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PLUGIN_DIR = _PROJECT_ROOT / "plugins"
_CONFIG_PATH = _PLUGIN_DIR / "config" / "web_search" / "config.yaml"

# 百度结果的默认屏蔽表（只作用于百度，见 DEFAULT_CONFIG["baidu_blocked_domains"]）。
# 写域名即可，子域名一并命中。
_BAIDU_BLOCKED_DOMAINS_DEFAULT: Tuple[str, ...] = (  # i18n: keep
    # ---- 百度自家：广告投放 / 点击追踪 / 统计 ----
    "ad.baidu.com", "e.baidu.com", "tuiguang.baidu.com", "hm.baidu.com",
    "pos.baidu.com", "cpro.baidu.com", "nsclick.baidu.com", "eclick.baidu.com",
    "adclick.baidu.com", "sclick.baidu.com", "b2b.baidu.com", "trust.baidu.com",
    "koubei.baidu.com",
    # ---- 百度自家：低质 UGC / 聚合卡片落地页（广告多、答案质量参差） ----
    "zhidao.baidu.com", "jingyan.baidu.com", "wenku.baidu.com", "tieba.baidu.com",
    "baijiahao.baidu.com", "mbd.baidu.com", "aiqicha.baidu.com", "health.baidu.com",
    "youjia.baidu.com", "news.baidu.com", "video.baidu.com", "haokan.baidu.com",
    "image.baidu.com", "map.baidu.com", "baiducontent.com", "comate.baidu.com",
    # ---- 短视频 / 笔记 / 视频站：网页端只有视频或图片，模型读不到正文 ----
    "douyin.com", "kuaishou.com", "xiaohongshu.com", "ixigua.com", "v.youku.com",
    "jianshu.com",
    # ---- 文档农场 / 范文站 / 付费下载页：标题党 + 付费墙 ----
    "download.csdn.net", "360doc.com", "docin.com", "doc88.com", "book118.com", "renrendoc.com",
    "taodocs.com", "docsou.com", "doc.mbalib.com", "diyifanwen.com", "oh100.com",
    "ruiwen.com", "xuexila.com", "yjbys.com", "cnfla.com", "7139.com",
)

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "browser_type": "chromium",
    "headless": True,
    # 自定义浏览器可执行文件路径，空则用 Playwright 自带浏览器
    "browser_executable_path": "",
    # 空则用 plugins/browser_data/web_search_{browser_type}
    "browser_data_dir": "",
    "default_source": "auto",
    # auto 默认先用 Exa 语义搜索；结果不足/限流时才用百度补位。
    # 必应在机房 IP 下降级为「只匹配首词」，搜狗几乎必弹验证码，均不默认启用
    # （实现仍保留，可通过 source=bing / source=sogou 手动调用）。
    "engines": ["exa", "baidu"],
    # Exa 语义搜索配置（走 Exa MCP，无需浏览器；填 exa_api_key 可提升额度）
    "exa_mcp_url": "https://mcp.exa.ai/mcp",
    "exa_api_key": "",
    "exa_timeout": 25,
    # 免费 MCP 限流时的额外重试次数（指数退避，避免长时间卡死）
    "exa_max_retries": 2,
    "exa_retry_backoff_s": 2.0,
    # 候选池：向 Exa 取 candidate_pool_size 条候选，过滤重排后返回前 limit 条
    "candidate_pool_size": 10,
    # auto 模式下首选引擎拿到至少这么多条合格结果就不再启动浏览器补位
    "min_results_to_stop": 3,
    # 单条候选的最低相关度门槛（加权词覆盖率）
    "min_item_relevance": 0.20,
    # 输出给模型的单条摘要最大字数（内部匹配会用更完整的高亮）
    "snippet_max_chars": 700,
    # 用户自定义站点加权（正数加权，负数降权），例如 {"wiki.archlinux.org": 0.2}
    "domain_boosts": {},
    "search_timeout": 15000,
    "page_load_wait_ms": 1500,
    # 把百度/搜狗/必应的跳转链接解析成真实 URL
    "resolve_redirects": True,
    "redirect_timeout": 8,
    # 同一域名最多保留几条结果
    "max_per_domain": 2,
    # 想屏蔽的站点（写域名即可，子域名一并命中），对所有引擎生效
    "blocked_domains": [],
    # 只作用于百度结果的屏蔽表：百度自家广告/点击追踪域名、低质聚合落地页、
    # 短视频/笔记站（网页端没有正文）和文档农场。子域名一并命中。
    "baidu_blocked_domains": list(_BAIDU_BLOCKED_DOMAINS_DEFAULT),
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

# 支持的引擎 id（模型侧看到的也是这些短名）。bing / sogou 仅保留给手动
# source= 调用，不在默认 auto 列表里，也不暴露给模型的 source 枚举。
_ENGINES = ("exa", "baidu", "bing", "sogou")  # i18n: keep

# 暴露给模型 source 参数的引擎：auto + 默认启用的引擎
_PUBLIC_ENGINES = ("auto", "exa", "baidu")  # i18n: keep

_ENGINE_ORDER_FALLBACK = ["exa", "baidu"]  # i18n: keep

# 不是文章正文的聚合页/话题页：即便域名不是搜索引擎首页也没有检索价值
_NON_ARTICLE_PATTERNS = (
    "image.baidu.com/search",
    "m.douyin.com/share/challenge/",
    "www.douyin.com/share/challenge/",
    "/search?keyword=",
)

# 百度推广位识别：
# * tpl 含 ad / tuiguang / ec / promotion / cmatch / adcard 等片段；
# * 节点属性名含 tuiguang / cmatch / adcard / 独立的 ad（data-tuiguang、cmatchid、adcardid）；
# * class 含 tuiguang / cmatch / adcard / ec-pl / ec_ad / b2b-ad / 独立的 ad（ec_tuiguang_pouter、
#   ec-pl-container、ad-wrapper 等），用「前后不是字母」避免误伤 read_more / upload / download；
# * 节点里有独立的「广告 / 商业推广 / 推广 / 赞助」角标文本，或标题以「广告」结尾；
# * 链接本身是百度广告点击追踪地址（baidu.php / nsclick / cpro / eclick ...）。
_BAIDU_AD_TPL_RE = re.compile(  # i18n: keep
    r"(^|_)(ad|ads|advert|tuiguang|ec|promotion|cmatch|adcard)(_|$)")
_BAIDU_AD_ATTR_RE = re.compile(r"tuiguang|cmatch|adcard|(?<![a-z])ad(?![a-z])")  # i18n: keep
_BAIDU_AD_CLASS_RE = re.compile(  # i18n: keep
    r"tuiguang|cmatch|adcard|ec[-_]pl|ec[-_]ad|b2b[-_]ad|advert|(?<![a-z])ads?(?![a-z])")
_BAIDU_AD_LABEL_RE = re.compile(  # i18n: keep
    r"^\s*(广告|商业推广|百度推广|推广|赞助商|赞助|竞价推广)\s*$")
_BAIDU_AD_TITLE_RE = re.compile(  # i18n: keep
    r"[\s\-_—|:：]*(\[广告\]|【广告】|\(广告\)|（广告）)\s*$")
_BAIDU_AD_HREF_RE = re.compile(  # i18n: keep
    r"baidu\.com/(baidu\.php|ad/|tr\?)|tuiguang|adclick|nsclick|sclick\.baidu|eclick\.baidu"
    r"|cpro\.baidu|pos\.baidu|hm\.baidu|//e\.baidu\.com|b2b\.baidu", re.I)

# 百度的聚合卡片 tpl（视频大全、精选笔记、百科卡片、爱企查……）：它们不是可点击的
# 原始网页，链接大多落在百度自家落地页上。注意 www_index / www_index_realtime
# 是自然结果，绝不能误伤，所以这里只列确定的垂直卡片名。
_BAIDU_SKIP_TPL_RE = re.compile(  # i18n: keep
    r"(^|_)(video|note|notes|baikan|recommend|ai_agent|haoke|short|wenda"
    r"|image|music|map|app|game|shop|product|zhidao|jingyan|wenku|tieba|bjh"
    r"|baijiahao|aiqicha|health|law|youjia|edu)(_|$)")

# 检索意图词（权重调低，避免「官方文档」「用法」盖过真正的主题词）
_LOW_WEIGHT_CJK = {
    "当前", "最新", "现在", "官方", "文档", "教程", "方法", "用法", "含义",
    "意思", "作用", "介绍", "示例", "攻略", "标准", "版本", "推荐", "解决",
    "设置", "配置", "命令", "说明",
}
_STOP_EN = {
    "the", "a", "an", "is", "are", "was", "were", "what", "how", "why", "to",
    "of", "in", "on", "for", "and", "or", "with", "use", "using", "can", "i",
    "you", "it", "this", "that", "do", "does", "as",
}
_SPLIT_CJK_PARTS = [
    "为什么", "是什么", "怎么办", "怎么", "怎样", "如何", "请问", "哪个",
    "哪些", "是不是", "有没有", "的", "吗", "呢", "和", "与", "及",
]
_TIME_CUES = (
    "当前", "最新", "现在", "今年", "近期", "卡池", "兑换码", "最新版本",
    "latest", "current", "today", "news",
)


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
        # /baidu.php 是广告点击追踪地址；/link?url= 跳转链接在 _merge 里按配置单独处理
        return path.startswith(("/s", "/search", "/sf", "/from", "/baidu.php"))
    if host in ("www.sogou.com", "sogou.com"):
        return path.startswith(("/web", "/sogou", "/link"))
    if host in ("www.bing.com", "bing.com", "cn.bing.com"):
        return path.startswith(("/search", "/ck"))
    if any(pat in (url or "").lower() for pat in _NON_ARTICLE_PATTERNS):
        return True
    return False


def _detect_captcha(text: str) -> bool:
    low = (text or "").lower()
    return any(signal in low for signal in _CAPTCHA_SIGNALS)


def _is_baidu_ad_node(node) -> bool:
    """判断百度结果节点是不是推广位 / 广告卡片。

    百度的推广位和自然结果用同一套 ``c-container`` 结构，区别只在属性、class、
    角标文本和点击链接上，所以要四路一起看，漏掉任何一路都会把广告当结果交出去。
    """
    tpl = str(node.get("tpl") or "").strip().lower()
    if tpl and _BAIDU_AD_TPL_RE.search(tpl):
        return True
    for key in node.attrs.keys():
        if _BAIDU_AD_ATTR_RE.search(str(key).lower()):
            return True
    classes = " ".join(node.get("class") or []).lower()
    if classes and _BAIDU_AD_CLASS_RE.search(classes):
        return True
    link = node.select_one("h3 a[href]")
    if link is not None:
        href = str(link.get("href") or "")
        if href and _BAIDU_AD_HREF_RE.search(href):
            return True
        if _BAIDU_AD_TITLE_RE.search(_safe_text(link)):
            return True
    for text in node.find_all(string=True):
        if text and _BAIDU_AD_LABEL_RE.match(str(text)):
            return True
    return False


def _domain_blocked(domain: str, blocked: List[str]) -> bool:
    """``blocked`` 里的域名（已小写、去前导点）命中 ``domain`` 或其父域即算屏蔽。"""
    if not domain:
        return False
    return any(domain == b or domain.endswith("." + b) for b in blocked)


def _normalize_domains(raw: Any) -> List[str]:
    out: List[str] = []
    for d in (raw or []):
        s = str(d).strip().lower().lstrip(".")
        if s and s not in out:
            out.append(s)
    return out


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


def _compact(text: str) -> str:
    return re.sub(r"[\s\-_]+", "", (text or "").lower())


@functools.lru_cache(maxsize=256)
def _weighted_terms(query: str) -> Tuple[Tuple[str, float, str], ...]:
    """提取用于相关度打分的加权词项：(token, weight, kind)。

    ASCII 长词/含数字的型号错误码权重更高；中文去疑问助词后取二元组 + 短语
    整体，「官方/文档/用法」这类通用意图词降权，避免盖过真正的主题词。
    """
    q = re.sub(r"site:\S+", " ", query or "")
    toks: List[Tuple[str, float, str]] = []
    for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9_.+#-]*", q):
        wl = w.lower().strip(".-")
        if not wl or wl in _STOP_EN:
            continue
        wt = 1.0 + min(len(wl), 16) / 12.0
        if re.search(r"\d", wl):
            wt *= 1.25
        if wl in ("documentation", "official", "tutorial", "guide", "docs"):
            wt *= 0.55
        toks.append((wl, wt, "en"))

    cleaned = q
    for stop in sorted(_SPLIT_CJK_PARTS, key=len, reverse=True):
        cleaned = cleaned.replace(stop, "|")
    for run in re.findall(r"[\u4e00-\u9fff]+", cleaned):
        if len(run) < 2:
            continue
        if len(run) == 2:
            toks.append((run, 1.0, "cjk"))
        elif len(run) == 3:
            toks.extend([(run[:2], 0.7, "cjk"), (run[1:], 0.7, "cjk"), (run, 1.2, "cjk")])
        else:
            for i in range(len(run) - 1):
                bg = run[i:i + 2]
                wt = 0.35 if bg in _LOW_WEIGHT_CJK else 0.65
                toks.append((bg, wt, "cjk"))
            full = run[:10]
            toks.append((full, 1.2 if full not in _LOW_WEIGHT_CJK else 0.5, "cjk"))

    best: Dict[str, Tuple[float, str]] = {}
    for t, w, kind in toks:
        if t not in best or w > best[t][0]:
            best[t] = (w, kind)
    return tuple((t, v[0], v[1]) for t, v in best.items())


def _site_operators(query: str) -> List[str]:
    return [d.lower().rstrip("，。；,;") for d in re.findall(r"site:([^\s]+)", query or "", re.I)]


def _relevance_features(query: str, item: Dict[str, Any], rank: int) -> Dict[str, float]:
    """计算单条候选的特征（值都在 [0,1] 或已归一的小惩罚量）。"""
    toks = _weighted_terms(query)
    title = (item.get("title") or "").lower()
    snip = (item.get("_full_snippet") or item.get("snippet") or "").lower()
    url_raw = unquote(item.get("url") or "")
    url = url_raw.lower()
    try:
        path = urlparse(item.get("url") or "").path or ""
    except Exception:
        path = ""

    comp_title = _compact(title)
    comp_snip = _compact(snip)
    comp_url = _compact(url)
    total_w = got_w = title_w = core_w = core_got = 0.0
    sorted_ws = sorted((w for _, w, _ in toks), reverse=True)
    core_thresh = sorted_ws[max(0, int(len(sorted_ws) * 0.45) - 1)] if sorted_ws else 0.0

    for t, w, kind in toks:
        ct = (t in title) if kind == "cjk" else (t in comp_title)
        cs = (t in snip) if kind == "cjk" else (t in comp_snip)
        cu = (t in url) if kind == "cjk" else (t in comp_url)
        credit = 1.0 if ct else (0.75 if cs else (0.45 if cu else 0.0))
        total_w += w
        got_w += w * credit
        if ct:
            title_w += w
        if w >= core_thresh - 1e-9:
            core_w += w
            core_got += w * credit

    cov = got_w / total_w if total_w else 1.0
    title_cov = title_w / total_w if total_w else 1.0
    body_cov = (got_w - 0.35 * title_w) / total_w if total_w else 1.0
    core_cov = core_got / core_w if core_w else cov
    foreign_title = (not re.search(r"[\u4e00-\u9fff]", title)) and bool(re.search(r"[\u4e00-\u9fff]", query or ""))
    cov_eff = max(cov, 0.32 * body_cov + 0.2) if foreign_title else cov

    phrase = 0.0
    for run in re.findall(r"[\u4e00-\u9fff]{4,}", query or ""):
        if run in title:
            phrase = 0.06
            break

    home_pen = 0.0
    if path.strip("/") in ("", "main", "home", "index.html", "zh-cn", "en") and len(toks) >= 3:
        home_pen = 0.14

    lang_pen = 0.0
    if re.search(r"[\u4e00-\u9fff]", query or ""):
        if re.search(r"[\u3040-\u30ff]", title):
            lang_pen = 0.25
        elif re.search(r"[\u0400-\u04ff]", title) or re.search(
                r"\((Español|Русский|Deutsch|Français|Português)\)", title, re.I):
            lang_pen = 0.28

    fresh = 0.0
    if any(c in (query or "").lower() for c in _TIME_CUES):
        m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", (item.get("published") or "")[:10])
        if m:
            try:
                d = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                age = (datetime.date.today() - d).days
                if age <= 14:
                    fresh = 0.08
                elif age <= 30:
                    fresh = 0.03
                elif age > 365:
                    fresh = -0.28
                elif age > 60:
                    fresh = -0.18
                elif age > 30:
                    fresh = -0.10
            except ValueError:
                pass

    domain = _domain(item.get("url") or "")
    site_match = 0.0
    for site in _site_operators(query):
        if domain == site or domain.endswith("." + site):
            site_match = 0.5

    return {
        "cov": cov, "cov_eff": cov_eff, "title_cov": title_cov, "core_cov": core_cov,
        "rp": 1.0 / (rank + 1.5), "phrase": phrase, "home_pen": home_pen,
        "lang_pen": lang_pen, "fresh": fresh, "ntoks": float(len(toks)),
        "site_match": site_match,
    }


def _score_from_features(f: Dict[str, float], domain: str = "", boosts: Optional[Dict[str, Any]] = None) -> float:
    score = (0.8 * f["cov_eff"] + 0.5 * f["title_cov"] + 0.8 * f["core_cov"]
             + 1.2 * f["rp"] + f["phrase"] + f["fresh"] - f["home_pen"]
             - f["lang_pen"] + f["site_match"])
    if domain and boosts:
        for key, val in boosts.items():
            k = str(key).lower().strip().lstrip(".")
            if k and (domain == k or domain.endswith("." + k)):
                try:
                    score += float(val)
                except (TypeError, ValueError):
                    pass
    return score


def _acceptable_candidate(f: Dict[str, float], min_cov: float) -> bool:
    if f["cov_eff"] < min_cov:
        return False
    if f["core_cov"] < 0.08 and f["cov_eff"] < 0.5 and f["ntoks"] >= 3:
        return False
    return True


def _best_snippet(text: str, query: str, limit: int) -> str:
    """从较长的 Exa 高亮里截取与 query 最相关的一段，避免把开头导航塞给模型。"""
    flat = re.sub(r"\s+", " ", text or "").strip()
    if limit <= 0 or len(flat) <= limit:
        return flat
    terms = [t for t, w, _ in _weighted_terms(query) if w >= 0.8][:12]
    step = max(80, limit // 3)
    best_pos, best_score = 0, -1.0
    for pos in range(0, max(1, len(flat) - limit + 1), step):
        window = flat[pos:pos + limit].lower()
        sc = sum(1 for t in terms if t in window)
        # 轻微偏好靠前的段落
        sc -= (pos / len(flat)) * 0.5
        if sc > best_score:
            best_score, best_pos = sc, pos
    out = flat[best_pos:best_pos + limit]
    return ("…" if best_pos > 0 else "") + out + ("…" if best_pos + limit < len(flat) else "")


class _ExaRateLimitError(RuntimeError):
    """Exa 免费 MCP 额度限流。"""


class WebSearchPlugin(Plugin):
    name = "web_search"
    description = _i18n_t("web_search_23f6fcb356", "网页搜索（Exa 语义检索 + 百度兜底，自动过滤广告与低质站点，返回真实链接）")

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
        self._exa_client = None
        self._exa_sid = None
        self._exa_lock: Optional[asyncio.Lock] = None
        self._config_cache: Optional[Dict[str, Any]] = None
        self._config_mtime: Optional[int] = None
        self._cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop_ready.set()
        self._loop.run_forever()

    def _sync(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result()

    def _load_config(self) -> Dict[str, Any]:
        return self._load_config_with_mtime()[0]

    def _load_config_with_mtime(self) -> Tuple[Dict[str, Any], Optional[int]]:
        cfg = dict(DEFAULT_CONFIG)
        mtime: Optional[int] = None
        try:
            if _CONFIG_PATH.exists():
                mtime = _CONFIG_PATH.stat().st_mtime_ns
                import yaml
                with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
                    user_cfg = yaml.safe_load(f) or {}
                if isinstance(user_cfg, dict):
                    cfg.update(user_cfg)
        except Exception:
            pass
        return cfg, mtime

    @property
    def _cfg(self) -> Dict[str, Any]:
        # 测试直接注入 _config_cache（未设 _config_mtime）时直接使用；
        # 正常运行时跟踪 config.yaml 的 mtime，改配置无需重启即可生效。
        if getattr(self, "_config_cache", None) is None:
            self._config_cache, self._config_mtime = self._load_config_with_mtime()
        elif getattr(self, "_config_mtime", None) is not None:
            try:
                cur = _CONFIG_PATH.stat().st_mtime_ns if _CONFIG_PATH.exists() else None
            except OSError:
                cur = None
            if cur != self._config_mtime:
                self._config_cache, self._config_mtime = self._load_config_with_mtime()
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
        exa_client = getattr(self, "_exa_client", None)
        if exa_client is not None:
            try:
                await exa_client.aclose()
            except Exception:
                pass
        self._exa_client = None
        self._exa_sid = None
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
        await self._ensure_browser()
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

    # ---- Exa 语义检索 ----

    def _exa_url(self) -> str:
        url = str(self._cfg.get("exa_mcp_url") or "https://mcp.exa.ai/mcp").strip()
        key = str(self._cfg.get("exa_api_key") or "").strip()
        if key:
            parsed = urlparse(url)
            q = dict(parse_qsl(parsed.query))
            q["exaApiKey"] = key
            url = urlunparse(parsed._replace(query=urlencode(q)))
        return url

    def _build_exa_objective(self, query: str, extra: str = "") -> str:
        today = datetime.date.today().isoformat()
        lang_rule = ("Prefer pages in the query's language (Chinese pages for Chinese queries)."
                     if re.search(r"[\u4e00-\u9fff]", query)
                     else "Prefer English pages for English queries.")
        text = (
            f"Goal: find web pages that directly and specifically answer the user's query. "
            f"Today's date is {today}. "
            "Match the exact requested topic, sub-topic, product model, error code and content type "
            "(for example, if reviews are asked for, prefer reviews over user manuals; if official docs "
            "are asked for, prefer official docs; if a specific command or API is asked for, prefer pages "
            "detailing that exact command/API over general overview pages). "
            f"{lang_rule} "
            "When the query asks for current/latest/recent info, prioritize pages published or updated "
            "most recently and avoid older versions. Rank high first. Exclude generic site homepages, "
            "download portals, app store pages, dictionary definitions of common words, search-result "
            "aggregator pages, irrelevant versions/years, and thin SEO content farms."
        )
        sites = _site_operators(query)
        if sites:
            text += " Only return pages from these domains (or their subdomains): " + ", ".join(sites) + "."
        extra = (extra or "").strip() or str(self._cfg.get("exa_objective_default", "") or "").strip()
        if extra:
            text += " Additional user requirement: " + extra[:1500]
        return text[:4000]

    async def _exa_client_get(self):
        import httpx
        if self._exa_client is None:
            timeout_s = float(self._cfg.get("exa_timeout", 25) or 25)
            self._exa_client = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=10.0, read=timeout_s, write=15.0, pool=10.0),
                follow_redirects=True,
            )
        return self._exa_client

    async def _exa_request_once(self, args: Dict[str, Any]) -> str:
        """发起一次带会话的 Exa MCP tools/call，返回文本内容。异常抛给上层重试。"""
        import httpx
        if self._exa_lock is None:
            self._exa_lock = asyncio.Lock()
        url = self._exa_url()
        base_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
        }
        async with self._exa_lock:
            client = await self._exa_client_get()

            async def _ensure_session(headers: Dict[str, str]) -> Dict[str, str]:
                if self._exa_sid:
                    headers["Mcp-Session-Id"] = self._exa_sid
                    return headers
                init = {
                    "jsonrpc": "2.0", "id": "init-" + str(time.time()),
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "chiyuki-web-search", "version": "1.0"},
                    },
                }
                r = await client.post(url, json=init, headers=headers)
                r.raise_for_status()
                self._exa_sid = r.headers.get("mcp-session-id") or r.headers.get("Mcp-Session-Id")
                if self._exa_sid:
                    headers["Mcp-Session-Id"] = self._exa_sid
                try:
                    await client.post(url, json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                                      headers=headers)
                except Exception:
                    pass
                return headers

            headers = await _ensure_session(dict(base_headers))
            req = {
                "jsonrpc": "2.0", "id": f"call-{time.time()}-{random.randint(1000, 9999)}",
                "method": "tools/call",
                "params": {"name": "web_search_exa", "arguments": args},
            }
            resp = await client.post(url, json=req, headers=headers)
            # 会话过期（404 / 部分 400）：清会话后重初始化再试一次
            if resp.status_code in (400, 404) and self._exa_sid:
                self._exa_sid = None
                headers = await _ensure_session(dict(base_headers))
                resp = await client.post(url, json=req, headers=headers)

        body = resp.text or ""
        low = body.lower()
        if resp.status_code == 429 or "ratelimited" in low or "rate limit" in low:
            raise _ExaRateLimitError("Exa 免费 MCP 触发限流")
        resp.raise_for_status()

        for line in body.splitlines():
            if not line.startswith("data:"):
                continue
            try:
                obj = json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict) or ("result" not in obj and "error" not in obj):
                continue
            if obj.get("error"):
                msg = str(obj["error"])
                if "rate limit" in msg.lower() or "ratelimited" in msg.lower():
                    raise _ExaRateLimitError(msg)
                raise RuntimeError(msg)
            result = obj.get("result") or {}
            content = result.get("content") or []
            text = content[0].get("text", "") if content and isinstance(content[0], dict) else ""
            if result.get("isError") or text.lstrip().startswith('{"error"'):
                if "rate limit" in text.lower() or "ratelimited" in text.lower():
                    raise _ExaRateLimitError(text[:200])
                raise RuntimeError(text[:300] or "Exa 返回错误")
            return text
        # 非 SSE（application/json 直接返回）兜底
        try:
            obj = json.loads(body)
            text = obj["result"]["content"][0]["text"]
            return text
        except Exception as exc:
            raise RuntimeError(_i18n_t("web_search_exa_no_text", "Exa 响应中未找到结果文本")) from exc

    def _parse_exa_items(self, text: str, query: str) -> List[Dict[str, str]]:
        items: List[Dict[str, str]] = []
        snip_chars = max(200, int(self._cfg.get("snippet_max_chars", 700) or 700))
        for block in re.split(r"\n[ \t]*-{3,}[ \t]*\n", text or ""):
            mt = re.search(r"^Title: (.*)$", block, re.M)
            mu = re.search(r"^URL: (.*)$", block, re.M)
            if not mt or not mu:
                continue
            url = mu.group(1).strip()
            if not url.startswith(("http://", "https://")):
                continue
            title = mt.group(1).strip()
            if not title or title == "N/A":
                title = _domain(url) or url
            mp = re.search(r"^Published: (.*)$", block, re.M)
            published = (mp.group(1).strip() if mp else "")
            if not re.match(r"^\d{4}-\d{2}", published):
                published = ""
            mh = re.search(r"^Highlights:\n([\s\S]*)$", block, re.M)
            raw_h = re.sub(r"\s+", " ", mh.group(1)).strip() if mh else ""
            item: Dict[str, Any] = {
                "title": title,
                "url": url,
                "snippet": _best_snippet(raw_h, query, snip_chars),
                "site": _domain(url),
                "_full_snippet": raw_h[:12000],
            }
            if published:
                item["published"] = published[:10]
            items.append(item)
        return items

    async def _engine_exa(self, query: str, limit: int, objective: str = "") -> Dict[str, Any]:
        pool_n = max(limit, min(25, int(self._cfg.get("candidate_pool_size", 10) or 10)))
        clean_q = re.sub(r"site:\S+", "", query or "").strip() or query
        args = {"query": clean_q, "numResults": pool_n,
                "objective": self._build_exa_objective(query, objective)}
        max_retries = max(0, int(self._cfg.get("exa_max_retries", 2) or 0))
        backoff = max(0.5, float(self._cfg.get("exa_retry_backoff_s", 2.0) or 2.0))
        timeout_s = max(5.0, float(self._cfg.get("exa_timeout", 25) or 25))

        attempt = 0
        while True:
            try:
                text = await asyncio.wait_for(self._exa_request_once(args), timeout=timeout_s)
                items = self._parse_exa_items(text, query)
                if not items:
                    return {"items": [], "error": _i18n_t("web_search_exa_empty", "Exa 未返回可解析的结果")}
                return {"items": items, "error": ""}
            except _ExaRateLimitError as exc:
                if attempt < max_retries:
                    await asyncio.sleep(backoff * (attempt + 1))
                    attempt += 1
                    continue
                return {"items": [], "error": _i18n_t(
                    "web_search_exa_ratelimit",
                    "Exa 触发免费额度限流（可在 web_search 配置填 exa_api_key 提升额度）")}
            except Exception as exc:
                if attempt < max(1, min(max_retries, 1)):
                    await asyncio.sleep(min(2.0, backoff))
                    attempt += 1
                    continue
                log.debug("exa search failed for %r: %s", query, exc)
                return {"items": [], "error": f"Exa 搜索失败: {exc}"}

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
        """百度：新页面的有机结果是 ``tpl=www_index`` 且带 ``/link?url=`` 跳转。

        推广位、聚合卡片和百度自家落地页在这里就先丢掉一轮（域名级屏蔽要等跳转
        解析出真实 URL 之后在 ``_merge`` 里做）；``rn`` 多要几条，保证过滤之后
        候选池仍然够大。
        """
        rn = min(20, max(10, limit * 2))
        url = "https://www.baidu.com/s?wd=" + quote(query) + f"&rn={rn}"
        html, _final = await self._fetch_page(url, "#content_left")
        if not html:
            return {"items": [], "error": _i18n_t("web_search_b198a3946c", "百度搜索无法访问")}
        # 冷启动的浏览器 profile 第一次请求常被「安全验证」拦下，隔一会儿再请求
        # 一次通常就正常了（Cookie 也顺便暖热）。
        if _detect_captcha(html):
            await asyncio.sleep(1.5)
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
            tpl = (node.get("tpl") or "").strip()
            if tpl in skip_tpl or (tpl and _BAIDU_SKIP_TPL_RE.search(tpl.lower())):
                continue
            if _is_baidu_ad_node(node):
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
            # 广告落地页有时不带任何标记，只在标题尾部带「广告」字样
            if _BAIDU_AD_TITLE_RE.search(title):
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
            items.append({"title": title, "url": href, "snippet": snippet, "site": site,
                          "_engine": "baidu"})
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

    def _merge(self, items: List[Dict[str, Any]], limit: int,
               query: str = "") -> List[Dict[str, Any]]:
        blocked = _normalize_domains(self._cfg.get("blocked_domains"))
        baidu_blocked = _normalize_domains(self._cfg.get("baidu_blocked_domains"))
        drop_unresolved = bool(self._cfg.get("resolve_redirects", True))
        sites = _site_operators(query)
        boosts = self._cfg.get("domain_boosts") or {}
        per_domain_limit = max(1, int(self._cfg.get("max_per_domain", 2) or 1))

        seen_urls: set = set()
        seen_titles: set = set()
        per_domain: Dict[str, int] = {}
        merged: List[Dict[str, Any]] = []
        for pos, item in enumerate(items, 1):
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
            # 开了跳转解析却仍是 baidu.com/link?url= 这类地址，说明解析失败：
            # 这种链接看不出真实来源，也没法做域名屏蔽，不交给模型。
            if drop_unresolved and _is_redirect_url(url):
                continue
            if _domain_blocked(domain, blocked):
                continue
            if item.get("_engine") == "baidu" and _domain_blocked(domain, baidu_blocked):
                continue
            if sites and not any(domain == st or domain.endswith("." + st) for st in sites):
                continue
            if domain and per_domain.get(domain, 0) >= per_domain_limit:
                continue
            seen_urls.add(key_url)
            seen_titles.add(key_title)
            per_domain[domain] = per_domain.get(domain, 0) + 1
            site = (item.get("site", "") or domain).strip().strip("/")
            rank_in_engine = item.get("_rank_in_engine") or pos
            feats = _relevance_features(query, item, int(rank_in_engine))
            score = _score_from_features(feats, domain, boosts)
            row: Dict[str, Any] = {
                "title": title,
                "url": url,
                "snippet": item.get("snippet", ""),
                "site": site,
            }
            if item.get("published"):
                row["published"] = item["published"]
            merged.append((score, row))
        # 综合加权相关度 + 引擎内排名先验排序（同分保持先到顺序）
        merged.sort(key=lambda pair: -pair[0])
        return [row for _, row in merged[:limit]]

    # ---- 主流程 ----

    def _engines_for(self, source: str) -> List[str]:
        configured = [str(e).strip().lower() for e in
                      (self._cfg.get("engines") or _ENGINE_ORDER_FALLBACK)]
        configured = [e for e in configured if e in _ENGINES] or list(_ENGINE_ORDER_FALLBACK)
        if not source or source == "auto":
            configured_default = str(self._cfg.get("default_source", "auto") or "auto").strip().lower()
            if configured_default in _ENGINES:
                return [configured_default]
            return configured
        return [source] if source in _ENGINES else configured

    async def _call_engine(self, engine: str, query: str, fetch_n: int,
                           objective: str = "") -> Tuple[List[Dict[str, Any]], str]:
        handler = getattr(self, f"_engine_{engine}", None)
        if handler is None:
            return [], f"未知搜索引擎: {engine}"
        if engine == "exa":
            timeout_s = max(5.0, float(self._cfg.get("exa_timeout", 25) or 25)) + 5.0
        else:
            timeout_s = max(10.0, (int(self._cfg.get("search_timeout", 15000))
                                   + int(self._cfg.get("page_load_wait_ms", 1500))) / 1000 + 5)
        try:
            if engine == "exa" and objective:
                coro = handler(query, fetch_n, objective)
            else:
                coro = handler(query, fetch_n)
            outcome = await asyncio.wait_for(coro, timeout=timeout_s)
            return outcome.get("items") or [], str(outcome.get("error") or "")
        except asyncio.TimeoutError:
            return [], _i18n_t("web_search_ff06c243d7", "超时")
        except Exception as exc:
            return [], str(exc)

    async def _search(self, query: str, max_results: int, source: str,
                      objective: str = "") -> Dict[str, Any]:
        engines = self._engines_for(source)
        limit_cap = max(1, int(self._cfg.get("max_results_limit", 10) or 10))
        limit = max(1, min(int(max_results or 5), limit_cap))
        pool_size = max(limit, min(25, int(self._cfg.get("candidate_pool_size", 10) or 10)))
        min_cov = max(0.0, float(self._cfg.get("min_item_relevance", 0.20) or 0.0))

        collected: List[Dict[str, Any]] = []
        errors: Dict[str, str] = {}
        used: List[str] = []

        def ingest(engine: str, items: List[Dict[str, Any]], err: str) -> None:
            if err:
                errors[engine] = err
            if not items:
                return
            # 抓取型引擎整屏被限流替换成无关内容时整批丢弃（Exa 按条过滤即可）
            if engine != "exa" and _relevance_ratio(items, _query_tokens(query)) < 0.34:
                errors[engine] = _i18n_t("web_search_314c59f735", "返回结果与查询无关（疑似被限流）")
                return
            good: List[Dict[str, Any]] = []
            fallback_pool: List[Dict[str, Any]] = []
            for idx, it in enumerate(items, 1):
                it["_rank_in_engine"] = idx
                it["_engine"] = engine
                feats = _relevance_features(query, it, idx)
                if _acceptable_candidate(feats, min_cov):
                    good.append(it)
                elif feats["cov_eff"] >= min_cov * 0.5:
                    fallback_pool.append(it)
            # 非 auto（用户点名某个引擎）且门槛过严时放宽一半兜底，避免空白
            chosen = good or (fallback_pool if source != "auto" else [])
            if chosen:
                if engine not in used:
                    used.append(engine)
                collected.extend(chosen)

        first = engines[0]
        items, err = await self._call_engine(first, query, pool_size, objective)
        ingest(first, items, err)

        # auto 模式下，首选引擎（默认 Exa）已给够合格结果就不再启动浏览器抓取 SERP；
        # 不足时再请求其余引擎（默认只有百度）补位，统一去重与重排。
        min_stop = min(limit, max(1, int(self._cfg.get("min_results_to_stop", 3) or 3)))
        if source == "auto" and len(engines) > 1 and len(self._merge(collected, limit, query)) < min_stop:
            rest = engines[1:]
            outs = await asyncio.gather(*(self._call_engine(e, query, pool_size, objective) for e in rest))
            for e, (it_list, e_err) in zip(rest, outs):
                ingest(e, it_list, e_err)
        elif source != "auto" and len(engines) > 1:
            for e in engines[1:]:
                it_list, e_err = await self._call_engine(e, query, pool_size, objective)
                ingest(e, it_list, e_err)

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
                if not item.get("site"):
                    item["site"] = _domain(real)

        results = self._merge(collected, limit, query)
        if not results:
            return {"error": _i18n_t("web_search_3036f25664", "搜索结果去重后为空"), "results": []}
        payload: Dict[str, Any] = {
            "query": query,
            "source": "+".join(used) if used else "unknown",
            "count": len(results),
            "results": results,
        }
        if errors and len(used) < len(engines):
            payload["engine_errors"] = errors
        return payload

    async def _search_cached(self, query: str, max_results: int, source: str,
                             objective: str = "") -> Dict[str, Any]:
        ttl = float(self._cfg.get("cache_ttl", 300) or 0)
        key = f"{source}|{max_results}|{objective}|{query}"
        now = time.time()
        if ttl > 0:
            hit = self._cache.get(key)
            if hit and now - hit[0] < ttl:
                return hit[1]
        result = await self._search(query, max_results, source, objective)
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
                "搜索互联网并返回相关结果列表（标题 + 真实 URL + 正文高亮摘要 + 发布日期）。"
                "auto 模式默认优先使用 Exa 语义检索（无需打开浏览器），经逐条相关性过滤和重排；"
                "结果不足或限流时再用百度补位并去重（百度结果已剔除推广位、百家号/知道/文库等低质站点）。"
                "支持 site: 限定域名。需要某页更完整内容时，把 url 交给 fetch_webpage 读取全文。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "搜索关键词或简短自然语言问题，可直接包含 site: 等语法；英文技术概念建议用英文原词",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": _i18n_t("web_search_5497dec7cf", "返回结果数量，默认 5，最多 10"),
                        "minimum": 1, "maximum": 10,
                    },
                    "source": {
                        "type": "string",
                        "description": "搜索引擎：auto（默认，Exa 优先、百度兜底）、exa（仅语义检索）、baidu（仅百度）",
                        "enum": list(_PUBLIC_ENGINES),
                    },
                    "objective": {
                        "type": "string",
                        "description": "可选：本次检索希望优先命中/排除哪类页面或版本（如“只要官方文档，排除旧版本”），传给语义搜索",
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

    def _web_search(self, query: str, max_results: int = 5, source: str = "auto",
                    objective: str = "") -> str:
        query = (query or "").strip()
        if not query:
            return json.dumps({"error": _i18n_t("web_search_99647f1e7e", "搜索关键词不能为空"),
                               "results": []}, ensure_ascii=False)
        try:
            result = self._sync(self._search_cached(query, max_results, source, objective or ""))
            return json.dumps(result, ensure_ascii=False)
        except Exception as exc:
            log.exception(_i18n_t("web_search_6dc18b092e", "网页搜索失败"))
            return json.dumps({"error": str(exc), "results": []}, ensure_ascii=False)
