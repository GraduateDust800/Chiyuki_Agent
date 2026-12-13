"""混合检索：BM25(FTS5) + 向量，RRF 融合。

移植自另一个桌宠的 ``memory/hybrid_retriever.py``，改为同步实现。
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional, Sequence, Tuple

from .atom_store import AtomStore
from .embedder import BaseEmbedder
from .models import MemoryAtom


RRF_K = 60


def rrf_fusion(
    bm25_results: List[Tuple[MemoryAtom, float]],
    vector_results: List[Tuple[MemoryAtom, float]],
    k: int = RRF_K,
    top_k: int = 10,
) -> List[Tuple[MemoryAtom, float]]:
    scores: Dict[str, float] = {}
    atom_map: Dict[str, MemoryAtom] = {}

    for rank, (atom, _score) in enumerate(bm25_results):
        scores[atom.atom_id] = scores.get(atom.atom_id, 0.0) + 1.0 / (k + rank)
        atom_map[atom.atom_id] = atom

    for rank, (atom, _score) in enumerate(vector_results):
        scores[atom.atom_id] = scores.get(atom.atom_id, 0.0) + 1.0 / (k + rank)
        atom_map[atom.atom_id] = atom

    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    return [(atom_map[aid], score) for aid, score in ranked[:top_k]]


class HybridRetriever:
    def __init__(self, store: AtomStore):
        self._store = store

    def retrieve(
        self,
        query: str,
        embedder: Optional[BaseEmbedder] = None,
        top_k: int = 10,
        min_score: float = 0.0,
        allowed_scopes: Optional[Sequence[str]] = None,
    ) -> List[MemoryAtom]:
        bm25_results = self._store.search_bm25(
            query, top_k=top_k * 2, allowed_scopes=allowed_scopes
        )

        vector_results: List[Tuple[MemoryAtom, float]] = []
        if embedder is not None and embedder.configured:
            try:
                query_vec = embedder.embed(query)
                vector_results = self._store.search_vector(
                    query_vec, top_k=top_k * 2, allowed_scopes=allowed_scopes
                )
            except Exception:
                vector_results = []

        fused = rrf_fusion(bm25_results, vector_results, top_k=top_k)
        if min_score > 0:
            fused = [(a, s) for a, s in fused if s >= min_score]

        atoms = [a for a, _ in fused]
        now = time.time()
        for atom in atoms:
            try:
                self._store.touch(atom.atom_id, now)
            except Exception:
                pass
        return atoms

    def retrieve_keyword_only(
        self, query: str, top_k: int = 10,
        allowed_scopes: Optional[Sequence[str]] = None,
    ) -> List[MemoryAtom]:
        results = self._store.search_keyword(
            query, top_k=top_k, allowed_scopes=allowed_scopes
        )
        return [a for a, _ in results]

    def retrieve_vector_only(
        self, query: str, embedder: BaseEmbedder, top_k: int = 10,
        allowed_scopes: Optional[Sequence[str]] = None,
    ) -> List[MemoryAtom]:
        if embedder is None or not embedder.configured:
            return []
        try:
            query_vec = embedder.embed(query)
        except Exception:
            return []
        results = self._store.search_vector(
            query_vec, top_k=top_k, allowed_scopes=allowed_scopes
        )
        return [a for a, _ in results]
