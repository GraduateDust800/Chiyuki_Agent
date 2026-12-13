"""可选语义嵌入（与 long_term_memory 同源的精简实现）。

- ``OnlineEmbedder``: OpenAI 兼容的 ``/v1/embeddings``；
- ``LocalEmbedder``: sentence-transformers（按需导入）。
留空 base_url/api_key 时回落 summary 模型端点。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("knowledge_base")

from abc import ABC, abstractmethod
from typing import Any, Dict, List

import requests


class EmbeddingError(RuntimeError):
    pass


class BaseEmbedder(ABC):
    @property
    def configured(self) -> bool:
        return True

    @abstractmethod
    def embed(self, text: str) -> List[float]:
        ...

    @abstractmethod
    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        ...

    def close(self) -> None:
        pass


class OnlineEmbedder(BaseEmbedder):
    def __init__(self, config: Dict[str, Any]):
        self.base_url = str(config.get("base_url") or "").rstrip("/")
        self.api_key = config.get("api_key") or ""
        self.model = config.get("model") or "BAAI/bge-m3"
        dimensions = config.get("dimensions")
        self.dimensions = int(dimensions) if dimensions else None
        self.timeout = float(config.get("timeout", 60.0))
        self.batch_size = max(1, int(config.get("batch_size", 32)))
        self._session = requests.Session()

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model)

    def embed(self, text: str) -> List[float]:
        vectors = self.embed_batch([text])
        return vectors[0] if vectors else []

    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        if not self.configured:
            raise EmbeddingError(_i18n_t("knowledge_base_e32a6f4057", "embedding 未配置 base_url/model"))
        if not texts:
            return []
        results: List[List[float]] = []
        for start in range(0, len(texts), self.batch_size):
            results.extend(self._embed_batch(texts[start:start + self.batch_size]))
        return results

    def _embed_batch(self, batch: List[str]) -> List[List[float]]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload: Dict[str, Any] = {"model": self.model, "input": batch,
                                   "encoding_format": "float"}
        if self.dimensions:
            payload["dimensions"] = self.dimensions
        try:
            resp = self._session.post(f"{self.base_url}/embeddings", headers=headers,
                                      json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise EmbeddingError(_i18n_t("knowledge_base_9be0b68a3d", "embedding 请求失败: {0}", (exc))) from exc
        items = data.get("data")
        if not isinstance(items, list):
            raise EmbeddingError(_i18n_t("knowledge_base_de65e54abd", "embedding 响应缺少 data: {0}", (data)))
        try:
            items = sorted(items, key=lambda item: item.get("index", 0))
        except Exception:
            pass
        return [list(item.get("embedding") or []) for item in items]

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:
            pass


class LocalEmbedder(BaseEmbedder):
    def __init__(self, config: Dict[str, Any]):
        self.model_name = config.get("model") or "shibing624/text2vec-base-chinese"
        self.device = config.get("device", "cpu")
        self.local_files_only = bool(config.get("local_files_only", False))
        self._model = None

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise EmbeddingError(
                _i18n_t("knowledge_base_96ec424f9c", "未安装 sentence-transformers，请运行: uv pip install sentence-transformers")
            ) from exc
        kwargs: Dict[str, Any] = {"device": self.device}
        if self.local_files_only:
            kwargs["local_files_only"] = True
        self._model = SentenceTransformer(self.model_name, **kwargs)

    def embed(self, text: str) -> List[float]:
        vectors = self.embed_batch([text])
        return vectors[0] if vectors else []

    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        self._ensure_loaded()
        vecs = self._model.encode(texts, normalize_embeddings=True)
        return [list(map(float, v)) for v in vecs]

    def close(self) -> None:
        self._model = None


class NullEmbedder(BaseEmbedder):
    @property
    def configured(self) -> bool:
        return False

    def embed(self, text: str) -> List[float]:
        return []

    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        return []


def create_embedder(config: Dict[str, Any], fallback_base_url: str = "",
                    fallback_api_key: str = "") -> BaseEmbedder:
    provider = (config.get("provider") or "online").lower()
    if provider == "online":
        online_cfg = dict(config.get("online", config) or {})
        if not online_cfg.get("base_url"):
            online_cfg["base_url"] = fallback_base_url
        if not online_cfg.get("api_key"):
            online_cfg["api_key"] = fallback_api_key
        return OnlineEmbedder(online_cfg)
    if provider == "local":
        return LocalEmbedder(dict(config.get("local", config) or {}))
    return NullEmbedder()
