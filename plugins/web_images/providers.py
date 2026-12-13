"""Image search providers (SearXNG / DuckDuckGo / Bing CN / Baidu / 360).

Ported from Miyu's ``web_images/providers.rs``. Search engines throttle, change
their markup and throw captchas, so a failure marks the provider on cooldown and
the caller falls through to the next source instead of retrying the same one.

All requests go through a shared ``httpx.Client``; parsing is plain JSON or
HTML scraping, with no headless browser involved.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("web_images")

import html as html_module
import json
import re
import threading
import time
from typing import List, Optional, Tuple

import httpx

from .models import ImageCandidate
from .ranking import is_cjk

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)

MAX_SEARCH_RESPONSE_BYTES = 8 * 1024 * 1024

_COOLDOWN_LOCK = threading.Lock()
_COOLDOWNS: dict = {}


# --------------------------------------------------------------------- cooldown


def provider_ready(provider: str) -> bool:
    now = time.monotonic()
    with _COOLDOWN_LOCK:
        until = _COOLDOWNS.get(provider)
        if until is None:
            return True
        if until > now:
            return False
        _COOLDOWNS.pop(provider, None)
        return True


def provider_probe_candidate(providers: List[str]) -> Optional[str]:
    if not providers:
        return None
    now = time.monotonic()
    with _COOLDOWN_LOCK:
        return min(providers, key=lambda name: _COOLDOWNS.get(name, now))


def mark_provider_success(provider: str) -> None:
    with _COOLDOWN_LOCK:
        _COOLDOWNS.pop(provider, None)


def mark_provider_failure(provider: str, error: str) -> None:
    lower = error.lower()
    if any(
        token in lower
        for token in ("403", "429", "forbid", "anti-bot", "captcha", "challenge")
    ):
        duration = 600.0
    elif any(
        token in lower
        for token in ("timeout", "timed out", "connection", "dns", "http 5", "500", "502", "503", "504")
    ):
        duration = 120.0
    else:
        duration = 0.0
    if duration > 0:
        with _COOLDOWN_LOCK:
            _COOLDOWNS[provider] = time.monotonic() + duration


# --------------------------------------------------------------- source selection


def image_search_providers(cfg: dict, query: str, safe_search: bool) -> List[str]:
    mode = str(cfg.get("source_mode") or "").strip()
    # Baidu and 360 expose no safe-search parameter, so only use them when the
    # caller has opted out of safe search.
    allow_domestic = not safe_search
    providers: List[str] = []
    if str(cfg.get("searxng_base_url") or "").strip():
        providers.append("searxng")
    if mode == "mainland":
        providers.append("bing_cn")
        if allow_domestic:
            providers += ["baidu", "so360"]
    elif mode == "global":
        providers += ["duckduckgo", "bing_cn"]
    elif any(is_cjk(ch) for ch in query):
        providers += ["duckduckgo", "bing_cn"]
        if allow_domestic:
            providers += ["baidu", "so360"]
    else:
        providers += ["duckduckgo", "bing_cn"]
    return providers


def search_with_provider(
    client: httpx.Client,
    provider: str,
    searxng_base_url: str,
    query: str,
    limit: int,
    safe_search: bool,
    deadline: Optional[float] = None,
) -> List[ImageCandidate]:
    if provider == "searxng":
        return search_searxng_images(client, searxng_base_url, query, limit, safe_search, deadline)
    if provider == "duckduckgo":
        return search_ddg_images(client, query, limit, safe_search, deadline)
    if provider == "bing_cn":
        return search_bing_images(client, query, limit, safe_search, deadline)
    if provider == "baidu":
        return search_baidu_images(client, query, limit, deadline)
    if provider == "so360":
        return search_so360_images(client, query, limit, deadline)
    raise ValueError(f"unknown image search provider: {provider}")


# ------------------------------------------------------------------ HTTP helpers


def image_headers(referer: str) -> dict:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": (
            "text/html,application/json,text/javascript,image/avif,image/webp,"
            "image/apng,image/*,*/*;q=0.8"
        ),
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if referer:
        headers["Referer"] = referer
    return headers


def _remaining(deadline: Optional[float]) -> Optional[float]:
    if deadline is None:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("provider timed out")
    return remaining


def _fetch(
    client: httpx.Client,
    url: str,
    params=None,
    headers=None,
    max_bytes: int = MAX_SEARCH_RESPONSE_BYTES,
    deadline: Optional[float] = None,
) -> Tuple[int, str, bytes]:
    """GET with a hard byte cap; returns ``(status, final_url, body)``."""
    remaining = _remaining(deadline)
    if remaining is None:
        remaining = httpx.USE_CLIENT_DEFAULT
    with client.stream(
        "GET", url, params=params, headers=headers, timeout=remaining
    ) as response:
        status = response.status_code
        final_url = str(response.url)
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > max_bytes:
                raise ValueError("image search response exceeds the 8 MiB limit")
        return status, final_url, bytes(body)


def _text(body: bytes) -> str:
    return body.decode("utf-8", "replace")


# ------------------------------------------------------------------- providers


def search_searxng_images(
    client: httpx.Client,
    base_url: str,
    query: str,
    limit: int,
    safe_search: bool,
    deadline: Optional[float] = None,
) -> List[ImageCandidate]:
    base = base_url.strip().rstrip("/")
    if not base:
        raise ValueError("missing SearXNG base URL")
    status, _, body = _fetch(
        client,
        f"{base}/search",
        params=[
            ("q", query),
            ("categories", "images"),
            ("format", "json"),
            ("language", "auto"),
            ("safesearch", "2" if safe_search else "0"),
        ],
        headers=image_headers(base),
        deadline=deadline,
    )
    if status >= 400:
        raise ValueError(f"SearXNG HTTP {status}")
    data = json.loads(_text(body))
    candidates: List[ImageCandidate] = []
    for item in (data.get("results") or [])[:limit]:
        width, height = parse_resolution(str(item.get("resolution") or ""))
        candidate = build_candidate(
            str(item.get("title") or ""),
            str(item.get("url") or ""),
            str(item.get("img_src") or ""),
            str(item.get("thumbnail_src") or item.get("thumbnail") or ""),
            "SearXNG Images",
            width,
            height,
            str(item.get("content") or ""),
        )
        if candidate is not None:
            candidates.append(candidate)
    if not candidates:
        raise ValueError("SearXNG returned no image results")
    return candidates


def search_ddg_images(
    client: httpx.Client,
    query: str,
    limit: int,
    safe_search: bool,
    deadline: Optional[float] = None,
) -> List[ImageCandidate]:
    from urllib.parse import quote

    page_url = f"https://duckduckgo.com/?q={quote(query)}&iax=images&ia=images"
    page_status, _, page_body = _fetch(
        client,
        "https://duckduckgo.com/",
        params={"q": query, "iax": "images", "ia": "images"},
        headers=image_headers(""),
        deadline=deadline,
    )
    page_text = _text(page_body)
    if page_status != 200 or looks_like_search_challenge(page_text):
        raise ValueError(f"DuckDuckGo image challenge or HTTP {page_status}")
    vqd = extract_ddg_vqd(page_text)
    if not vqd:
        raise ValueError("DuckDuckGo image page did not return vqd")

    api_status, _, api_body = _fetch(
        client,
        "https://duckduckgo.com/i.js",
        params=[
            ("q", query),
            ("o", "json"),
            ("p", "1" if safe_search else "-1"),
            ("s", "0"),
            ("u", "bing"),
            ("f", ",,,"),
            ("l", "cn-zh" if any(is_cjk(ch) for ch in query) else "wt-wt"),
            ("vqd", vqd),
        ],
        headers=image_headers(page_url),
        deadline=deadline,
    )
    response_text = _text(api_body)
    if api_status != 200 or looks_like_search_challenge(response_text):
        raise ValueError(f"DuckDuckGo image API challenge or HTTP {api_status}")
    return parse_ddg_results(response_text, limit)


def extract_ddg_vqd(html: str) -> Optional[str]:
    for marker in ('vqd="', "vqd='", 'vqd:"', "vqd: '"):
        index = html.find(marker)
        if index == -1:
            continue
        rest = html[index + len(marker):]
        value = _take_while_vqd(rest)
        if value:
            return value
    marker = '"vqd":"'
    index = html.find(marker)
    if index != -1:
        value = _take_while_vqd(html[index + len(marker):])
        if value:
            return value
    return None


def _take_while_vqd(value: str) -> str:
    collected = []
    for ch in value:
        if ch.isdigit() or ch == "-":
            collected.append(ch)
        else:
            break
    return "".join(collected)


def parse_ddg_results(text: str, limit: int) -> List[ImageCandidate]:
    data = json.loads(text)
    candidates: List[ImageCandidate] = []
    for item in (data.get("results") or [])[:limit]:
        candidate = build_candidate(
            str(item.get("title") or ""),
            str(item.get("url") or ""),
            str(item.get("image") or ""),
            str(item.get("thumbnail") or ""),
            "DuckDuckGo Images",
            int(item.get("width") or 0),
            int(item.get("height") or 0),
            "",
        )
        if candidate is not None:
            candidates.append(candidate)
    return candidates


def search_bing_images(
    client: httpx.Client,
    query: str,
    limit: int,
    safe_search: bool,
    deadline: Optional[float] = None,
) -> List[ImageCandidate]:
    params = [("q", query), ("first", "1"), ("mkt", "zh-CN")]
    if safe_search:
        params.append(("safeSearch", "Strict"))
    status, _, body = _fetch(
        client,
        "https://cn.bing.com/images/search",
        params=params,
        headers=image_headers(""),
        deadline=deadline,
    )
    if status >= 400:
        raise ValueError(f"Bing CN Images HTTP {status}")
    candidates = parse_bing_results(_text(body), limit)
    if not candidates:
        raise ValueError("Bing CN Images returned no parseable results")
    return candidates


_BING_META_RE = re.compile(r'm="([^"]*)"')


def parse_bing_results(html: str, limit: int) -> List[ImageCandidate]:
    candidates: List[ImageCandidate] = []
    for raw in _BING_META_RE.findall(html):
        try:
            data = json.loads(html_module.unescape(raw))
        except (ValueError, TypeError):
            continue
        if not isinstance(data, dict) or "murl" not in data:
            continue
        candidate = build_candidate(
            str(data.get("t") or data.get("desc") or ""),
            str(data.get("purl") or ""),
            str(data.get("murl") or ""),
            str(data.get("turl") or ""),
            "Bing CN Images",
            int(data.get("w") or data.get("expw") or 0),
            int(data.get("h") or data.get("exph") or 0),
            str(data.get("desc") or ""),
        )
        if candidate is not None:
            candidates.append(candidate)
        if len(candidates) >= limit:
            break
    return candidates


def search_baidu_images(
    client: httpx.Client,
    query: str,
    limit: int,
    deadline: Optional[float] = None,
) -> List[ImageCandidate]:
    status, _, body = _fetch(
        client,
        "https://image.baidu.com/search/acjson",
        params=[
            ("tn", "resultjson_com"),
            ("ipn", "rj"),
            ("ct", "201326592"),
            ("fp", "result"),
            ("word", query),
            ("queryWord", query),
            ("cl", "2"),
            ("lm", "-1"),
            ("ie", "utf-8"),
            ("oe", "utf-8"),
            ("st", "-1"),
            ("face", "0"),
            ("istype", "2"),
            ("nc", "1"),
            ("pn", "0"),
            ("rn", str(min(limit, 60))),
        ],
        headers=image_headers("https://image.baidu.com/"),
        deadline=deadline,
    )
    if status >= 400:
        raise ValueError(f"Baidu Images HTTP {status}")
    data = json.loads(_text(body))
    if data.get("antiFlag") is not None:
        raise ValueError("Baidu Images anti-bot response")
    candidates: List[ImageCandidate] = []
    for item in (data.get("data") or [])[:limit]:
        replacement = (item.get("replaceUrl") or [None])[0]
        image_url = ""
        if isinstance(replacement, dict):
            image_url = (
                replacement.get("ObjURL")
                or replacement.get("ObjUrl")
                or ""
            )
        if not image_url:
            image_url = str(item.get("middleURL") or "")
        page_url = ""
        if isinstance(replacement, dict):
            page_url = (
                replacement.get("FromURL")
                or replacement.get("FromUrl")
                or ""
            )
        if not page_url:
            page_url = str(item.get("fromJumpUrl") or "")
        candidate = build_candidate(
            str(item.get("fromPageTitleEnc") or ""),
            page_url,
            image_url,
            str(item.get("thumbURL") or ""),
            "Baidu Images",
            int(item.get("width") or 0),
            int(item.get("height") or 0),
            "",
        )
        if candidate is not None:
            candidates.append(candidate)
    if not candidates:
        raise ValueError("Baidu Images returned no results")
    return candidates


def search_so360_images(
    client: httpx.Client,
    query: str,
    limit: int,
    deadline: Optional[float] = None,
) -> List[ImageCandidate]:
    status, _, body = _fetch(
        client,
        "https://image.so.com/j",
        params=[
            ("q", query),
            ("src", "srp"),
            ("sn", "0"),
            ("pn", str(min(limit, 60))),
        ],
        headers=image_headers("https://image.so.com/"),
        deadline=deadline,
    )
    if status >= 400:
        raise ValueError(f"360 Images HTTP {status}")
    data = json.loads(_text(body))
    candidates: List[ImageCandidate] = []
    for item in (data.get("list") or [])[:limit]:
        candidate = build_candidate(
            str(item.get("title") or ""),
            str(item.get("link") or ""),
            str(item.get("img") or ""),
            str(item.get("thumb") or ""),
            "360 Images",
            parse_u64ish(item.get("width")),
            parse_u64ish(item.get("height")),
            str(item.get("dspurl") or ""),
        )
        if candidate is not None:
            candidates.append(candidate)
    if not candidates:
        raise ValueError("360 Images returned no results")
    return candidates


# ------------------------------------------------------------------- parsing


def build_candidate(
    title: str,
    page_url: str,
    image_url: str,
    thumbnail_url: str,
    source: str,
    width: int,
    height: int,
    extra_description: str,
) -> Optional[ImageCandidate]:
    image_url = clean_url(image_url)
    if not image_url.startswith(("http://", "https://")):
        return None
    title = clean_text(title, 180)
    page_url = clean_url(page_url)
    thumbnail_url = clean_url(thumbnail_url)
    description_parts = [title, clean_text(extra_description, 180)]
    host = host_from_url(page_url)
    if host:
        description_parts.append(_i18n_t("web_images_11819eed6d", "来源页面: {0}", (host)))
    search_description = clean_text(
        "；".join(part for part in description_parts if part),
        420,
    )
    return ImageCandidate(
        title=title,
        page_url=page_url,
        image_url=image_url,
        thumbnail_url=thumbnail_url,
        source=source,
        width=min(max(width, 0), 0xFFFFFFFF),
        height=min(max(height, 0), 0xFFFFFFFF),
        search_description=search_description,
        provider_rank=0,
    )


def parse_u64ish(value) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def parse_resolution(value: str) -> Tuple[int, int]:
    numbers = re.findall(r"\d+", value)
    if len(numbers) >= 2:
        try:
            return int(numbers[0]), int(numbers[1])
        except ValueError:
            return 0, 0
    return 0, 0


def looks_like_search_challenge(text: str) -> bool:
    lower = text.lower()
    return (
        "anomaly-modal" in lower
        or "captcha" in lower
        or "challenge-form" in lower
        or "robot check" in lower
    )


def clean_url(value: str) -> str:
    return html_module.unescape(value.strip())


def clean_text(value: str, max_chars: int) -> str:
    text = " ".join(html_module.unescape(value).split())
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "..."


def host_from_url(url: str) -> Optional[str]:
    if "://" not in url:
        return None
    rest = url.split("://", 1)[1]
    host = rest.split("/", 1)[0]
    return host.lower() if host else None
