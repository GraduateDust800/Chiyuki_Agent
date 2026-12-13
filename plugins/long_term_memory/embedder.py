"""嵌入模型（同步版）。

移植自另一个桌宠的 ``memory/embedder.py``，改为同步实现以契合 Chiyuki 的
同步插件运行时：

- ``OnlineEmbedder``: OpenAI 兼容的 ``/v1/embeddings`` 接口（requests）；
- ``LocalEmbedder``: 本地 sentence-transformers（按需导入）。

``create_embedder`` 读取插件配置的 ``embedding`` 段，并支持在 api_base/api_key
留空时回落到 summary 模型端点。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("long_term_memory")

import threading
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

import requests


class EmbeddingError(RuntimeError):
    pass


class BaseEmbedder(ABC):
    """嵌入模型抽象基类。"""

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
    """线上嵌入模型（OpenAI 兼容 API）。"""

    def __init__(self, config: Dict[str, Any]):
        self.base_url = str(config.get("base_url") or "").rstrip("/")
        self.api_key = config.get("api_key") or ""
        self.model = config.get("model") or "BAAI/bge-m3"
        dimensions = config.get("dimensions")
        self.dimensions = int(dimensions) if dimensions else None
        self.timeout = float(config.get("timeout", 60.0))
        self.batch_size = max(1, int(config.get("batch_size", 32)))
        self._session = requests.Session()
        # The embedder is shared by every persona store and can be called from
        # retrieval threads and consolidation workers at the same time.
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model)

    def embed(self, text: str) -> List[float]:
        vectors = self.embed_batch([text])
        return vectors[0] if vectors else []

    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        if not self.configured:
            raise EmbeddingError(_i18n_t("long_term_memory_e32a6f4057", "embedding 未配置 base_url/model"))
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
        payload: Dict[str, Any] = {
            "model": self.model,
            "input": batch,
            "encoding_format": "float",
        }
        if self.dimensions:
            payload["dimensions"] = self.dimensions
        try:
            with self._lock:
                resp = self._session.post(
                    f"{self.base_url}/embeddings",
                    headers=headers,
                    json=payload,
                    timeout=self.timeout,
                )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise EmbeddingError(_i18n_t("long_term_memory_9be0b68a3d", "embedding 请求失败: {0}", (exc))) from exc

        items = data.get("data")
        if not isinstance(items, list):
            raise EmbeddingError(_i18n_t("long_term_memory_de65e54abd", "embedding 响应缺少 data: {0}", (data)))
        try:
            items = sorted(items, key=lambda item: item.get("index", 0))
        except Exception:
            pass
        return [list(item.get("embedding") or []) for item in items]

    def close(self) -> None:
        try:
            with self._lock:
                self._session.close()
        except Exception:
            pass


class LocalEmbedder(BaseEmbedder):
    """本地嵌入模型（sentence-transformers）。"""

    def __init__(self, config: Dict[str, Any]):
        self.model_name = config.get("model") or config.get(
            "local_model", "shibing624/text2vec-base-chinese"
        )
        self.device = config.get("device", "cpu")
        self.local_files_only = bool(config.get("local_files_only", False))
        self._model = None
        self._lock = threading.RLock()

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise EmbeddingError(
                _i18n_t("long_term_memory_96ec424f9c", "未安装 sentence-transformers，请运行: "
                "uv pip install sentence-transformers")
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
        with self._lock:
            self._ensure_loaded()
            vecs = self._model.encode(texts, normalize_embeddings=True)
        return [list(map(float, v)) for v in vecs]

    def close(self) -> None:
        with self._lock:
            self._model = None


def create_embedder(config: Dict[str, Any],
                    fallback_base_url: str = "",
                    fallback_api_key: str = "") -> BaseEmbedder:
    """根据配置创建嵌入模型实例。

    配置示例::

        embedding:
          provider: online        # online / local
          online:
            base_url: ""          # 留空回落到 summary 模型端点
            api_key: ""
            model: "BAAI/bge-m3"
            dimensions: null
          local:
            model: "shibing624/text2vec-base-chinese"
            device: cpu
    """
    provider = (config.get("provider") or "online").lower()
    if provider == "online":
        online_cfg = dict(config.get("online", config) or {})
        if not online_cfg.get("base_url"):
            online_cfg["base_url"] = fallback_base_url
        if not online_cfg.get("api_key"):
            online_cfg["api_key"] = fallback_api_key
        return OnlineEmbedder(online_cfg)
    local_cfg = dict(config.get("local", config) or {})
    return LocalEmbedder(local_cfg)
