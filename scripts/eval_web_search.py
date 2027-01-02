#!/usr/bin/env python3
"""Live benchmark + LLM-as-judge evaluation for the ``web_search`` plugin.

Usage:
    .venv/bin/python scripts/eval_web_search.py --label baseline --legacy --workers 4
    .venv/bin/python scripts/eval_web_search.py --label improved --workers 4

Metrics reported (over the queries in scripts/web_search_benchmark.json):
  * Precision@K      - fraction of all K slots filled by relevant results
  * Direct-Hit@K     - fraction of queries with >=1 directly answering result
  * Success@K        - fraction of queries with >=1 relevant result
  * MRR              - mean reciprocal rank of the first relevant result
  * Answerable rate  - mean share of top-K results that can answer the query

Note: live search results change over time; for reproducible comparisons, run
baseline and candidate back-to-back with the same judge model.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402


def load_plugin_class(legacy: bool, from_path: str | None = None):
    if from_path:
        spec = importlib.util.spec_from_file_location("ws_eval_custom", from_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.WebSearchPlugin
    if legacy:
        src = subprocess.run(
            ["git", "show", "HEAD:plugins/web_search/main.py"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        ).stdout
        tmp = Path(tempfile.mkdtemp(prefix="ws_legacy_")) / "legacy_main.py"
        tmp.write_text(src, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("ws_eval_legacy", tmp)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    from plugins.web_search import main as mod
    return mod


def run_search(mod, query: str, overrides: dict) -> dict:
    cls = mod.WebSearchPlugin
    t0 = time.time()
    plugin = cls()
    try:
        plugin._config_cache = {**mod.DEFAULT_CONFIG, **overrides}
        plugin._config_cache["cache_ttl"] = 0
        plugin._config_cache["headless"] = True
        plugin._config_cache["browser_data_dir"] = tempfile.mkdtemp(prefix="ws_prof_")
        raw = plugin._web_search(query, max_results=5, source=overrides.get("source", "auto"))
        data = json.loads(raw)
    finally:
        try:
            plugin.on_unload(None)
        except Exception:
            pass
    data["_elapsed_s"] = round(time.time() - t0, 2)
    return data


def judge_one(client: httpx.Client, base_url: str, api_key: str, model: str,
              query: str, note: str, items: list[dict]) -> list[dict]:
    if not items:
        return []
    brief = []
    for idx, it in enumerate(items, 1):
        brief.append({
            "rank": idx,
            "title": it.get("title", "")[:120],
            "url": it.get("url", "")[:180],
            "snippet": (it.get("snippet", "") or "")[:450],
        })
    prompt = (
        "你是严格的搜索结果相关性评审。请判断下面每一条搜索结果，对输入 query 的真实用户来说"
        "是否值得点开（relevant），以及是否能直接回答核心问题（direct）。\n"
        "判定标准：\n"
        "- 网站首页、下载页、词典里单个汉字的释义、搜索结果聚合页（如百度图片搜索页），当 query 问的是具体问题时，一律 relevant=false。\n"
        "- 主题明显不对、年份/版本严重不符（用户问当前/最新时给两三年前的旧闻）、纯标题党或内容农场凑词，一律 relevant=false。\n"
        "- 同一具体产品的正确评测/参数页、正确技术主题的文档/教程/问答、正确游戏攻略页算 relevant=true。\n"
        "- direct=true 表示该条很可能直接给出用户想要的核心答案，且权威性/具体性较好。\n"
        "只输出 JSON：{\"labels\":[{\"rank\":1,\"relevant\":true,\"direct\":true,\"reason\":\"简短理由\"}]}，"
        "必须覆盖全部给定 rank。\n\n"
        f"query: {query}\n补充口径: {note}\n结果列表:\n"
        + json.dumps(brief, ensure_ascii=False)
    )
    for attempt in range(4):
        try:
            resp = client.post(
                base_url.rstrip("/") + "/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0,
                    "max_tokens": 1800,
                    "thinking": {"type": "disabled"},
                },
                timeout=90,
            )
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"] or ""
            m = re.search(r"\{[\s\S]*\}", text)
            if m:
                obj = json.loads(m.group(0))
                labels = {int(x["rank"]): x for x in obj.get("labels", [])}
                out = []
                for i in range(1, len(items) + 1):
                    lab = labels.get(i, {})
                    out.append({
                        "rank": i,
                        "relevant": bool(lab.get("relevant", False)),
                        "direct": bool(lab.get("direct", False)),
                        "reason": str(lab.get("reason", ""))[:120],
                    })
                return out
        except Exception as exc:
            if attempt == 3:
                print(f"[judge warning] {query}: {exc}", file=sys.stderr)
    return [{"rank": i, "relevant": False, "direct": False, "reason": "judge_failed"}
            for i in range(1, len(items) + 1)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="run")
    ap.add_argument("--legacy", action="store_true", help="evaluate git HEAD version of plugin")
    ap.add_argument("--from-file", default=None, help="load plugin module from a specific .py file")
    ap.add_argument("--config-json", default="{}", help="JSON overrides for plugin config")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", default=None)
    ap.add_argument("--dataset", default="scripts/web_search_benchmark.json",
                    help="JSON file with a list of {id, query, note} items")
    args = ap.parse_args()

    ds_path = Path(args.dataset)
    if not ds_path.is_absolute():
        ds_path = ROOT / ds_path
    queries = json.loads(ds_path.read_text(encoding="utf-8"))
    overrides = json.loads(args.config_json)
    mod = load_plugin_class(args.legacy, args.from_file)

    results: list[dict] = [None] * len(queries)  # type: ignore[list-item]
    with cf.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(run_search, mod, q["query"], overrides): (i, q)
                for i, q in enumerate(queries)}
        for fut in cf.as_completed(futs):
            i, q = futs[fut]
            try:
                data = fut.result()
            except Exception as exc:
                data = {"error": str(exc), "results": []}
            data["_query_meta"] = q
            results[i] = data
            print(f"[done] {q['id']} {q['query']} -> {len(data.get('results', []))} results "
                  f"({data.get('_elapsed_s')}s, err={data.get('error', '')[:60]})", flush=True)

    cfg_all = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    sm = cfg_all["summary_model"]
    with httpx.Client() as client, cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = []
        for data in results:
            q = data["_query_meta"]
            items = data.get("results", [])[:5]
            futs.append(ex.submit(judge_one, client, sm["base_url"], sm["api_key"],
                                  sm["model"], q["query"], q["note"], items))
        for data, fut in zip(results, futs):
            data["_labels"] = fut.result()

    k = 5
    total_slots = len(results) * k
    rel_hits = 0
    n_with_rel = 0
    n_with_direct = 0
    rr_sum = 0.0
    per_query = []
    for data in results:
        labels = data["_labels"][:k]
        rel = sum(1 for x in labels if x["relevant"])
        direct = sum(1 for x in labels if x["direct"])
        rel_hits += rel
        if rel > 0:
            n_with_rel += 1
            first = next(x["rank"] for x in labels if x["relevant"])
            rr_sum += 1.0 / first
        if direct > 0:
            n_with_direct += 1
        per_query.append({
            "id": data["_query_meta"]["id"],
            "query": data["_query_meta"]["query"],
            "relevant": rel,
            "direct": direct,
            "source": data.get("source", ""),
            "elapsed_s": data.get("_elapsed_s"),
            "error": data.get("error", ""),
            "items": [
                {
                    "title": it.get("title"),
                    "url": it.get("url"),
                    **lab,
                }
                for it, lab in zip(data.get("results", [])[:k], labels)
            ],
        })

    summary = {
        "label": args.label,
        "queries": len(results),
        "k": k,
        "precision_at_5": round(rel_hits / total_slots, 4),
        "mean_relevant_per_query": round(rel_hits / len(results), 3),
        "success_at_5": round(n_with_rel / len(results), 4),
        "direct_hit_at_5": round(n_with_direct / len(results), 4),
        "mrr": round(rr_sum / len(results), 4),
        "mean_latency_s": round(sum(d.get("_elapsed_s", 0) for d in results) / len(results), 2),
    }
    out_path = Path(args.out or (ROOT / f"data/web_search_eval_{args.label}.json"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"summary": summary, "per_query": per_query}, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("saved:", out_path)


if __name__ == "__main__":
    main()
