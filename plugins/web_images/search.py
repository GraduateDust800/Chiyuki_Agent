"""Fan out one query across every ready provider, then rank and dedupe.

Ported from the orchestration part of Miyu's ``web_images/mod.rs``.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import List, Tuple

import httpx

from .models import ImageCandidate
from .providers import (
    clean_text,
    image_search_providers,
    mark_provider_failure,
    mark_provider_success,
    provider_probe_candidate,
    provider_ready,
    search_with_provider,
)
from .ranking import dedupe_candidates, image_candidate_pool_limit, rank_candidates


def _run_provider(
    client: httpx.Client,
    provider: str,
    base_url: str,
    query: str,
    limit: int,
    safe_search: bool,
    timeout: float,
) -> Tuple[str, float, list, str]:
    started = time.monotonic()
    deadline = started + timeout
    try:
        items = search_with_provider(
            client, provider, base_url, query, limit, safe_search, deadline
        )
    except Exception as exc:
        return provider, time.monotonic() - started, [], str(exc) or exc.__class__.__name__
    return provider, time.monotonic() - started, items, ""


def search_images(
    client: httpx.Client,
    cfg: dict,
    query: str,
    count: int,
    safe_search: bool,
) -> Tuple[List[ImageCandidate], list]:
    limit = image_candidate_pool_limit(count)
    all_providers = image_search_providers(cfg, query, safe_search)
    diagnostics: list = []

    providers = [name for name in all_providers if provider_ready(name)]
    if not providers:
        probe = provider_probe_candidate(all_providers)
        if probe:
            providers = [probe]
    else:
        for name in all_providers:
            if name not in providers:
                diagnostics.append(
                    {"provider": name, "success": False, "skipped": "cooldown"}
                )

    candidates: List[ImageCandidate] = []
    if providers:
        base_url = str(cfg.get("searxng_base_url") or "")
        timeout = max(float(cfg.get("timeout_seconds", 15) or 15), 5.0)
        workers = min(len(providers), 5)
        executor = ThreadPoolExecutor(max_workers=max(1, workers))
        futures = {
            executor.submit(
                _run_provider, client, name, base_url, query, limit, safe_search, timeout
            ): name
            for name in providers
        }
        # Hard wall-clock deadline for the whole fan-out; a provider stuck past
        # it is recorded as a timeout and abandoned (its thread is cancelled
        # when still queued, otherwise it finishes in the background).
        done, not_done = wait(futures, timeout=timeout)
        for future in done:
            provider, elapsed, items, error = future.result()
            elapsed_ms = int(elapsed * 1000)
            if error:
                mark_provider_failure(provider, error)
                diagnostics.append(
                    {
                        "provider": provider,
                        "success": False,
                        "elapsed_ms": elapsed_ms,
                        "error": clean_text(error, 240),
                    }
                )
                continue
            for index, item in enumerate(items):
                item.provider_rank = index + 1
            mark_provider_success(provider)
            diagnostics.append(
                {
                    "provider": provider,
                    "success": True,
                    "elapsed_ms": elapsed_ms,
                    "candidates": len(items),
                }
            )
            candidates.extend(items)
        for future in not_done:
            provider = futures[future]
            mark_provider_failure(provider, "timeout")
            diagnostics.append(
                {
                    "provider": provider,
                    "success": False,
                    "elapsed_ms": int(timeout * 1000),
                    "error": "provider timeout",
                }
            )
        executor.shutdown(wait=False, cancel_futures=True)

    rank_candidates(query, candidates)
    candidates = dedupe_candidates(candidates)
    if not candidates:
        raise ValueError("image search returned no results")
    return candidates[:limit], diagnostics
