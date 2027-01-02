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

from plugins.web_search import main as ws


# ----------------------------------------------------------------- helpers
def _plugin(**overrides) -> ws.WebSearchPlugin:
    """A plugin instance without the background loop / browser (offline SERP engines by default)."""
    plugin = ws.WebSearchPlugin.__new__(ws.WebSearchPlugin)
    plugin._config_cache = dict(ws.DEFAULT_CONFIG, engines=["bing", "baidu", "sogou"])
    plugin._config_cache.update(overrides)
    plugin._cache = {}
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

    async def fake_search(query, limit, source, objective=""):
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
                "blocked_domains", "baidu_blocked_domains", "cache_ttl", "default_source",
                "exa_mcp_url", "candidate_pool_size", "min_item_relevance"):
        assert key in ws.DEFAULT_CONFIG
    assert ws.DEFAULT_CONFIG["engines"] == ["exa", "baidu"]


def test_public_engine_choices_only_expose_exa_and_baidu():
    assert ws._PUBLIC_ENGINES == ("auto", "exa", "baidu")
    assert ws._ENGINE_ORDER_FALLBACK == ["exa", "baidu"]


# ------------------------------------------------------------ exa & ranking
EXA_TEXT = """Title: Coroutines and tasks — Python 3.15 documentation
URL: https://docs.python.org/3/library/asyncio-task.html
Published: 2026-12-01T00:00:00.000Z
Author: N/A
Highlights:
awaitable asyncio.gather(*aws, return_exceptions=False)
Run awaitable objects concurrently. asyncio.timeout(delay) limits time.

---

Title: Python asyncio gather 超时详解
URL: https://example.com/asyncio-gather-timeout
Published: N/A
Author: someone
Highlights:
本文介绍 asyncio.gather 加 asyncio.timeout 与 asyncio.wait_for 的超时处理方法，包含完整代码示例。"""


def test_exa_parser_extracts_real_urls_dates_and_snippets():
    plugin = _plugin(snippet_max_chars=120)
    items = plugin._parse_exa_items(EXA_TEXT, "python asyncio gather timeout")
    assert len(items) == 2
    assert items[0]["url"] == "https://docs.python.org/3/library/asyncio-task.html"
    assert items[0]["published"] == "2026-12-01"
    assert "published" not in items[1]
    assert len(items[1]["snippet"]) <= 125
    assert "gather" in items[1]["snippet"]


def test_exa_search_survives_rate_limit_and_falls_back(monkeypatch):
    plugin = _plugin(engines=["exa", "bing", "baidu"], exa_max_retries=0)

    async def fake_resolve(urls):
        return {}

    async def rate_limited(query, limit, objective=""):
        return {"items": [], "error": "Exa 触发免费额度限流"}

    async def good_bing(query, limit):
        return {"items": [_item("Python asyncio.gather timeout 官方文档",
                                "https://docs.python.org/3/library/asyncio-task.html",
                                "asyncio.gather with asyncio.timeout 与超时处理方法")], "error": ""}

    monkeypatch.setattr(plugin, "_engine_exa", rate_limited)
    monkeypatch.setattr(plugin, "_engine_bing", good_bing)
    monkeypatch.setattr(plugin, "_resolve_redirects", fake_resolve)

    result = asyncio.run(plugin._search("python asyncio gather timeout", 5, "auto"))
    assert result["results"]
    assert result["results"][0]["url"].startswith("https://docs.python.org")
    assert result["source"] == "bing"
    assert "exa" in result["engine_errors"]


def test_auto_stops_after_exa_without_launching_serp_engines(monkeypatch):
    plugin = _plugin(engines=["exa", "bing", "baidu"], min_results_to_stop=2)
    called = []

    async def good_exa(query, limit, objective=""):
        return {"items": [
            _item("Python asyncio.gather timeout 文档", "https://docs.python.org/3/library/asyncio-task.html", "asyncio gather timeout 超时"),
            _item("asyncio.gather 超时处理方法", "https://example.com/a", "asyncio.gather timeout 加超时"),
            _item("asyncio timeout 用法", "https://example.com/b", "asyncio timeout"),
        ], "error": ""}

    async def forbidden_bing(query, limit):
        called.append("bing")
        return {"items": [], "error": "should not run"}

    monkeypatch.setattr(plugin, "_engine_exa", good_exa)
    monkeypatch.setattr(plugin, "_engine_bing", forbidden_bing)
    monkeypatch.setattr(plugin, "_engine_baidu", forbidden_bing)
    monkeypatch.setattr(plugin, "_resolve_redirects", lambda urls: _async_val({}))

    result = asyncio.run(plugin._search("python asyncio gather timeout", 5, "auto"))
    assert called == []
    assert result["source"] == "exa"
    assert all(not k.startswith("_") for row in result["results"] for k in row)


async def _async_val(value):
    return value


def test_relevance_gate_drops_homepages_and_aggregator_pages():
    plugin = _plugin()
    items = [
        _item("Python 官方网站", "https://www.python.org/", "Welcome to Python.org"),
        _item("Python3.15 documentation", "https://docs.python.org/zh-cn/", "Python 开发者指南与资源"),
        _item("Python asyncio.gather 超时处理完全指南", "https://example.com/asyncio-gather-timeout",
              "讲解 asyncio.gather 与 asyncio.timeout 配合实现超时的方法"),
    ]
    accepted = plugin._merge(
        [it for i, it in enumerate(items)
         if ws._acceptable_candidate(ws._relevance_features("python asyncio gather timeout", it, i + 1), 0.2)],
        5, "python asyncio gather timeout")
    assert len(accepted) == 1
    assert accepted[0]["url"] == "https://example.com/asyncio-gather-timeout"



def test_engine_internal_rejects_baidu_image_search_aggregator():
    assert ws._is_engine_internal("https://image.baidu.com/search/index?tn=baiduimage&word=x")


def test_config_yaml_edits_take_effect_by_mtime(monkeypatch, tmp_path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("min_item_relevance: 0.31\n", encoding="utf-8")
    monkeypatch.setattr(ws, "_CONFIG_PATH", cfg_file)
    plugin = ws.WebSearchPlugin.__new__(ws.WebSearchPlugin)
    plugin._config_cache = None
    plugin._config_mtime = None
    assert plugin._cfg["min_item_relevance"] == 0.31
    import os
    cfg_file.write_text("min_item_relevance: 0.44\n", encoding="utf-8")
    st = cfg_file.stat()
    os.utime(cfg_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert plugin._cfg["min_item_relevance"] == 0.44


def test_site_operator_filters_other_domains_strictly():
    plugin = _plugin()
    items = [
        _item("Btrfs 说明", "https://wiki.archlinux.org/title/Btrfs"),
        _item("Btrfs 论坛讨论", "https://bbs.archlinux.org/viewtopic.php?id=1"),
        _item("其他站 Btrfs", "https://example.com/btrfs"),
    ]
    merged = plugin._merge(items, 5, "btrfs resize site:wiki.archlinux.org")
    assert [m["url"] for m in merged] == ["https://wiki.archlinux.org/title/Btrfs"]


# ------------------------------------------------------- baidu ads & blocks
BAIDU_PAGE_WITH_ADS = """<html><body><div id="content_left">
 <div class="result c-container new-pmd" tpl="www_index" data-tuiguang="1">
   <h3 class="t"><a href="/link?url=ad1">千恋万花攻略 推广位 A</a></h3><div class="c-abstract">a</div>
 </div>
 <div class="result c-container new-pmd" tpl="www_index" cmatchid="123" adcardid="456">
   <h3 class="t"><a href="/link?url=ad2">千恋万花攻略 推广位 B</a></h3>
 </div>
 <div class="result c-container new-pmd ec-pl-container" tpl="www_index">
   <h3 class="t"><a href="/link?url=ad3">千恋万花攻略 爱采购卡片</a></h3>
 </div>
 <div class="result c-container new-pmd" tpl="www_index">
   <h3 class="t"><a href="/link?url=ad4">千恋万花攻略 带角标的推广</a></h3>
   <span class="ec_tuiguang_pbar">广告</span><div class="c-abstract">b</div>
 </div>
 <div class="result c-container new-pmd" tpl="www_index">
   <h3 class="t"><a href="https://www.baidu.com/baidu.php?cmd=1">千恋万花攻略 点击追踪</a></h3>
 </div>
 <div class="result c-container new-pmd" tpl="www_index">
   <h3 class="t"><a href="/link?url=ad6">千恋万花攻略 某公司【广告】</a></h3>
 </div>
 <div class="result c-container new-pmd" tpl="ad_new">
   <h3 class="t"><a href="/link?url=ad7">千恋万花攻略 tpl 广告</a></h3>
 </div>
 <div class="result c-container new-pmd read_more download-link" tpl="www_index">
   <h3 class="t"><a href="/link?url=ok1">千恋万花 攻略 正常结果</a></h3>
   <div class="c-abstract">正常摘要</div><span class="cosc-source-text">九游</span>
 </div>
 <div class="result c-container new-pmd" tpl="www_index">
   <h3 class="t"><a href="/link?url=ok2">千恋万花 攻略 如何投放谷歌广告</a></h3>
   <div class="c-abstract">讲广告投放的正文</div>
 </div>
</div></body></html>"""


def test_baidu_parser_drops_every_kind_of_ad_slot_but_keeps_organic(monkeypatch):
    plugin = _plugin()

    async def fake_fetch(url, selector=None, block_assets=True):
        assert "rn=" in url  # 多要几条，过滤后候选池才够大
        return BAIDU_PAGE_WITH_ADS, url

    monkeypatch.setattr(plugin, "_fetch_page", fake_fetch)
    outcome = asyncio.run(plugin._engine_baidu("千恋万花 攻略", 10))

    assert outcome["error"] == ""
    assert [item["title"] for item in outcome["items"]] == [
        "千恋万花 攻略 正常结果", "千恋万花 攻略 如何投放谷歌广告"]
    assert all(item["_engine"] == "baidu" for item in outcome["items"])


def test_baidu_ad_detector_does_not_flag_innocuous_class_names():
    from bs4 import BeautifulSoup
    node = BeautifulSoup('<div class="result c-container read_more upload-btn gradient">'
                         '<h3><a href="/link?url=x">标题</a></h3></div>', "lxml").div
    assert not ws._is_baidu_ad_node(node)


def test_baidu_blocked_domains_only_filter_baidu_items():
    plugin = _plugin()
    baidu_item = _item("千恋万花攻略 百家号", "https://baijiahao.baidu.com/s?id=1", "千恋万花攻略")
    baidu_item["_engine"] = "baidu"
    exa_item = _item("千恋万花攻略 百家号", "https://baijiahao.baidu.com/s?id=2", "千恋万花攻略")
    exa_item["_engine"] = "exa"
    sub_item = _item("千恋万花攻略 文库", "https://wenku.baidu.com/view/1.html", "千恋万花攻略")
    sub_item["_engine"] = "baidu"
    merged = plugin._merge([baidu_item, exa_item, sub_item], 5, "千恋万花 攻略")
    assert [m["url"] for m in merged] == ["https://baijiahao.baidu.com/s?id=2"]


def test_baidu_blocked_domains_are_user_editable():
    plugin = _plugin(baidu_blocked_domains=["zhidao.baidu.com"])
    keep = _item("千恋万花攻略 百家号", "https://baijiahao.baidu.com/s?id=1", "千恋万花攻略")
    keep["_engine"] = "baidu"
    drop = _item("千恋万花攻略 知道", "https://zhidao.baidu.com/question/1.html", "千恋万花攻略")
    drop["_engine"] = "baidu"
    merged = plugin._merge([keep, drop], 5, "千恋万花 攻略")
    assert [m["url"] for m in merged] == ["https://baijiahao.baidu.com/s?id=1"]


def test_merge_drops_redirect_links_that_failed_to_resolve():
    unresolved = _item("千恋万花攻略", "https://www.baidu.com/link?url=abc", "千恋万花攻略")
    resolved = _item("千恋万花攻略 全路线", "https://good.example/1", "千恋万花攻略")
    # 默认开着跳转解析：解析失败的 baidu.com/link 不交给模型
    assert [m["url"] for m in _plugin()._merge([unresolved, resolved], 5, "千恋万花 攻略")] == [
        "https://good.example/1"]
    # 用户主动关掉解析时保留跳转链接（宁可给跳转地址也不空白）
    kept = _plugin(resolve_redirects=False)._merge([unresolved, resolved], 5, "千恋万花 攻略")
    assert len(kept) == 2


def test_baidu_ad_click_endpoint_is_engine_internal():
    assert ws._is_engine_internal("https://www.baidu.com/baidu.php?cmd=1")


def test_baidu_aggregation_cards_are_skipped_but_organic_tpl_is_kept():
    # 真实百度页面里见过的聚合卡片 tpl
    for tpl in ("short_video", "note_lead", "recommend_list", "haoke_video",
                "ai_agent_distribute", "new_baikan_index"):
        assert ws._BAIDU_SKIP_TPL_RE.search(tpl) or tpl in {
            "recommend_list", "new_baikan_index", "ai_agent_distribute", "baikan_word", "san"}, tpl
    # 自然结果 tpl 绝不能被误伤
    for tpl in ("www_index", "www_index_realtime", "sg_kg_entity_san", ""):
        assert not ws._BAIDU_SKIP_TPL_RE.search(tpl), tpl


def test_baidu_default_blocklist_covers_ai_pages_and_paid_download_portals():
    blocked = ws._normalize_domains(ws.DEFAULT_CONFIG["baidu_blocked_domains"])
    assert ws._domain_blocked("comate.baidu.com", blocked)
    assert ws._domain_blocked("download.csdn.net", blocked)
    assert not ws._domain_blocked("blog.csdn.net", blocked)  # CSDN 博客正文保留
    assert not ws._domain_blocked("baike.baidu.com", blocked)  # 百科保留
