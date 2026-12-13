"""Tests for the ``web_search`` plugin's ranking / parsing helpers.

The plugin talks to live search engines, so nothing here touches the network:
each test feeds a small HTML fixture (or a fake engine coroutine) into the
parsing and de-duplication paths. What is pinned:

* query tokenisation (ASCII words + CJK bigrams) and the relevance guards that
  stop a rate-limited engine's ``200 OK`` garbage from reaching the model;
* redirect-vs-real URL handling (``baidu.com/link?url=…`` must not be handed to
  the model as the result URL);
* cross-engine de-duplication, per-domain caps and blocked domains;
* query verification (the search box must still show this query);
* the ``auto`` flow: a poisoned engine is skipped, the next one is used.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from plugins.web_search import main as ws


# ----------------------------------------------------------------- helpers
def _plugin(**overrides) -> ws.WebSearchPlugin:
    """A plugin instance without the background loop / browser."""
    plugin = ws.WebSearchPlugin.__new__(ws.WebSearchPlugin)
    plugin._config_cache = dict(ws.DEFAULT_CONFIG)
    plugin._config_cache.update(overrides)
    return plugin


def _item(title: str, url: str, snippet: str = "") -> dict:
    return {"title": title, "url": url, "snippet": snippet}


# ------------------------------------------------------------------ tokens
def test_query_tokens_split_ascii_words_and_cjk_bigrams():
    tokens = ws._query_tokens("原神 4.3 版本更新 content-type")
    assert "原神" in tokens
    assert "更新" in tokens
    assert "4.3" in tokens
    assert "content-type" in tokens
    # 二元组：版本 → 版本? 由「版本更新」切出 版本 / 本更 / 更新
    assert "本更" in tokens


def test_relevance_ratio_flags_an_engine_that_returned_the_wrong_topic():
    items = [_item("甲状腺全切术后复查", "https://a.example/1"),
             _item("甲癌全切 tg 控制范围", "https://a.example/2")]
    assert ws._relevance_ratio(items, ws._query_tokens("原神 4.3 版本更新内容")) == 0.0


def test_relevance_ratio_accepts_matching_results():
    items = [_item("《千恋万花》全线攻略", "https://a.example/1")]
    assert ws._relevance_ratio(items, ws._query_tokens("千恋万花 攻略")) == 1.0


def test_strong_relevance_rejects_results_that_only_share_one_generic_word():
    # python.org 首页只命中 python，不算回答了 asyncio.gather 的用法
    items = [_item("Welcome to Python.org", "https://www.python.org/"),
             _item("Download Python", "https://www.python.org/downloads/")]
    tokens = ws._query_tokens("python asyncio gather 用法")
    assert ws._relevance_ratio(items, tokens) == 1.0
    assert ws._strong_relevance_ratio(items, tokens) == 0.0


def test_strong_relevance_is_satisfied_by_specific_results():
    items = [_item("Python asyncio.gather 并发处理详解", "https://a.example/1")]
    tokens = ws._query_tokens("python asyncio gather 用法")
    assert ws._strong_relevance_ratio(items, tokens) == 1.0


# -------------------------------------------------------------------- URLs
def test_absolute_url_handles_relative_and_protocol_relative():
    assert ws._absolute_url("//example.com/x") == "https://example.com/x"
    assert ws._absolute_url("/link?url=abc", "https://www.baidu.com") == \
        "https://www.baidu.com/link?url=abc"
    assert ws._absolute_url("https://example.com") == "https://example.com"


def test_clean_url_drops_tracking_params_and_trailing_slash():
    left = ws._clean_url("https://example.com/a/?utm_source=x&id=1#frag")
    right = ws._clean_url("https://example.com/a?id=1")
    assert left == right == "https://example.com/a?id=1"


def test_redirect_urls_are_detected():
    assert ws._is_redirect_url("https://www.baidu.com/link?url=abc")
    assert ws._is_redirect_url("https://www.bing.com/ck/a?!&&p=1")
    assert not ws._is_redirect_url("https://example.com/article")


def test_engine_internal_pages_are_rejected_but_site_content_is_kept():
    assert ws._is_engine_internal("https://www.baidu.com/s?pd=note&word=x")
    assert ws._is_engine_internal("https://www.bing.com/search?q=x")
    # 百度自家的内容站是真结果，不能一起删掉
    assert not ws._is_engine_internal("https://baike.baidu.com/item/x")
    assert not ws._is_engine_internal("https://zhidao.baidu.com/question/1")


# --------------------------------------------------------------- query gate
BING_PAGE = """<html><body>
<input id="sb_form_q" value="{box}">
<ul id="b_results"><li class="b_algo">
<h2><a href="https://example.com/a">千恋万花 全线 攻略</a></h2>
<div class="b_caption"><p>全线攻略摘要</p></div>
</li></ul></body></html>"""


def test_query_in_page_accepts_the_same_query_and_rejects_another_one():
    html = BING_PAGE.format(box="千恋万花 攻略")
    assert ws._query_in_page(html, "千恋万花 攻略", ("sb_form_q",))
    assert not ws._query_in_page(html, "原神 4.3 版本更新内容", ("sb_form_q",))


def test_query_in_page_tolerates_a_page_without_a_search_box():
    # 验证页 / 错误页没有搜索框，交给验证码检测处理
    assert ws._query_in_page("<html><body>blocked</body></html>", "x", ("sb_form_q",))


def test_captcha_page_is_detected():
    html = '<html><head><title>搜狗搜索</title><base href="/captcha/"></head></html>'
    assert ws._detect_captcha(html)


# ------------------------------------------------------------------- merge
def test_merge_dedupes_urls_titles_and_caps_domains():
    plugin = _plugin(max_per_domain=2)
    items = [
        _item("千恋万花攻略 A", "https://a.example/1"),
        _item("千恋万花攻略 A", "https://a.example/2"),          # 同标题
        _item("千恋万花攻略 B", "https://a.example/1?utm_source=x"),  # 同 URL
        _item("千恋万花攻略 C", "https://a.example/3"),
        _item("千恋万花攻略 D", "https://a.example/4"),
        _item("千恋万花攻略 E", "https://b.example/1"),
    ]
    merged = plugin._merge(items, 10, "千恋万花 攻略")
    urls = [item["url"] for item in merged]
    assert urls.count("https://a.example/1") == 1
    assert sum(1 for url in urls if "a.example" in url) == 2  # max_per_domain
    assert "https://b.example/1" in urls


def test_merge_honours_blocked_domains_including_subdomains():
    plugin = _plugin(blocked_domains=["csdn.net"])
    merged = plugin._merge([_item("博客 - CSDN", "https://blog.csdn.net/x"),
                            _item("正常结果", "https://example.com/a")], 5, "x")
    assert [item["url"] for item in merged] == ["https://example.com/a"]


def test_merge_drops_engine_internal_links_and_sorts_by_relevance():
    plugin = _plugin()
    items = [_item("千恋万花攻略", "https://www.baidu.com/s?pd=note"),
             _item("无关内容", "https://noise.example/1"),
             _item("千恋万花 攻略 全路线", "https://good.example/1", "千恋万花攻略摘要")]
    merged = plugin._merge(items, 5, "千恋万花 攻略")
    assert [item["url"] for item in merged][0] == "https://good.example/1"
    assert all("baidu.com/s?" not in item["url"] for item in merged)


def test_merge_fills_site_from_domain_and_strips_slashes():
    plugin = _plugin()
    merged = plugin._merge([_item("标题", "https://www.example.com/a/")], 5, "标题")
    assert merged[0]["site"] == "example.com"


# --------------------------------------------------------------- the search
def test_auto_skips_an_engine_whose_results_are_unrelated(monkeypatch):
    plugin = _plugin()

    async def fake_ensure():
        return None

    async def fake_resolve(urls):
        return {}

    async def poisoned(query, limit):
        return {"items": [_item("甲状腺全切术后复查", "https://health.example/1"),
                          _item("甲癌全切 tg 控制范围", "https://health.example/2")],
                "error": ""}

    async def good(query, limit):
        return {"items": [_item("原神 4.3 版本更新内容汇总", "https://a.example/1", "4.3 版本"),
                          _item("原神 4.3 版本前瞻", "https://b.example/1", "版本更新")],
                "error": ""}

    monkeypatch.setattr(plugin, "_ensure_browser", fake_ensure)
    monkeypatch.setattr(plugin, "_resolve_redirects", fake_resolve)
    monkeypatch.setattr(plugin, "_engine_bing", poisoned)
    monkeypatch.setattr(plugin, "_engine_baidu", good)
    monkeypatch.setattr(plugin, "_engine_sogou", poisoned)

    result = asyncio.run(plugin._search("原神 4.3 版本更新内容", 5, "auto"))
    assert result["source"] == "baidu"
    assert "baidu" in result["source"]
    assert all("health.example" not in item["url"] for item in result["results"])
    assert "bing" in result["engine_errors"]


def test_auto_returns_an_error_when_every_engine_is_unusable(monkeypatch):
    plugin = _plugin()

    async def fake_ensure():
        return None

    async def broken(query, limit):
        return {"items": [], "error": "blocked"}

    monkeypatch.setattr(plugin, "_ensure_browser", fake_ensure)
    for engine in ("_engine_bing", "_engine_baidu", "_engine_sogou"):
        monkeypatch.setattr(plugin, engine, broken)

    result = asyncio.run(plugin._search("千恋万花 攻略", 5, "auto"))
    assert "error" in result
    assert "bing" in result["error"]


def test_explicit_source_only_asks_that_engine(monkeypatch):
    plugin = _plugin()
    called = []

    async def fake_ensure():
        return None

    async def fake_resolve(urls):
        return {}

    async def engine(name):
        async def run(query, limit):
            called.append(name)
            return {"items": [_item(f"千恋万花 攻略 {name}",
                                    f"https://{name}.example/1", "千恋万花攻略")],
                    "error": ""}
        return run

    monkeypatch.setattr(plugin, "_ensure_browser", fake_ensure)
    monkeypatch.setattr(plugin, "_resolve_redirects", fake_resolve)
    for name in ("bing", "baidu", "sogou"):
        monkeypatch.setattr(plugin, f"_engine_{name}", asyncio.run(engine(name)))

    result = asyncio.run(plugin._search("千恋万花 攻略", 5, "baidu"))
    assert called == ["baidu"]
    assert result["source"] == "baidu"


# ------------------------------------------------------------- baidu parsing
BAIDU_PAGE = """<html><body><div id="content_left">
<div class="result c-container new-pmd" tpl="www_index">
  <h3 class="t"><a href="/link?url=abc">《千恋万花》全线攻略</a></h3>
  <div class="c-abstract">全线攻略摘要</div>
  <span class="cosc-source-text">九游</span>
</div>
<div class="result-op c-container new-pmd" tpl="recommend_list">
  <h3 class="t"><a href="/link?url=rec">推荐位</a></h3>
</div>
<div class="result c-container new-pmd" tpl="www_index" data-tuiguang="1">
  <h3 class="t"><a href="/link?url=ad">广告</a></h3>
</div>
</div></body></html>"""


def test_baidu_parser_keeps_organic_results_and_absolutises_links(monkeypatch):
    plugin = _plugin()

    async def fake_fetch(url, selector=None, block_assets=True):
        return BAIDU_PAGE, url

    monkeypatch.setattr(plugin, "_fetch_page", fake_fetch)
    outcome = asyncio.run(plugin._engine_baidu("千恋万花 攻略", 5))

    assert outcome["error"] == ""
    assert [item["title"] for item in outcome["items"]] == ["《千恋万花》全线攻略"]
    assert outcome["items"][0]["url"] == "https://www.baidu.com/link?url=abc"
    assert outcome["items"][0]["site"] == "九游"


def test_baidu_parser_reports_a_captcha(monkeypatch):
    plugin = _plugin()

    async def fake_fetch(url, selector=None, block_assets=True):
        return "<html><body>请输入验证码</body></html>", url

    monkeypatch.setattr(plugin, "_fetch_page", fake_fetch)
    outcome = asyncio.run(plugin._engine_baidu("x", 5))
    assert outcome["items"] == []
    assert "验证" in outcome["error"]


# ------------------------------------------------------------------ caching
def test_cache_serves_repeated_queries_without_touching_the_browser(monkeypatch):
    plugin = _plugin(cache_ttl=60)
    plugin._cache = {}
    calls = []

    async def fake_ensure():
        calls.append("ensure")

    async def fake_search(query, limit, source):
        calls.append("search")
        return {"query": query, "source": "bing", "count": 1,
                "results": [_item("千恋万花攻略", "https://a.example/1", "攻略")]}

    monkeypatch.setattr(plugin, "_ensure_browser", fake_ensure)
    monkeypatch.setattr(plugin, "_search", fake_search)

    first = asyncio.run(plugin._search_cached("千恋万花 攻略", 5, "auto"))
    second = asyncio.run(plugin._search_cached("千恋万花 攻略", 5, "auto"))
    assert first == second
    assert calls.count("search") == 1


def test_tool_handler_serialises_json_and_rejects_empty_queries():
    plugin = _plugin()
    payload = json.loads(plugin._web_search("   "))
    assert "error" in payload and payload["results"] == []


# --------------------------------------------------------------- config file
def test_config_defaults_cover_the_documented_keys():
    for key in ("enabled", "engines", "resolve_redirects", "max_per_domain",
                "blocked_domains", "cache_ttl", "default_source"):
        assert key in ws.DEFAULT_CONFIG
    assert ws.DEFAULT_CONFIG["engines"][0] == "bing"
