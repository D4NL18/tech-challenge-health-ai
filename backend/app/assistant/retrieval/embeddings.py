"""
==================================================================================================
MÓDULO: app/assistant/retrieval/embeddings.py — Serviço de Embeddings com Cache LRU (Fase F6 6.3)
==================================================================================================
Objetivo:
    Encapsular o modelo de embeddings (SentenceTransformer carregado sob demanda ou encoder
    injetado em testes) com:
      - Prefixos automáticos por família de modelo (`query: ` / `passage: ` para modelos E5);
      - Normalização L2 segura (protegida contra vetor nulo / NaN / Inf);
      - Cache LRU de consultas indexado por `sha256(model_name + query)` sem jamais logar texto.
==================================================================================================
"""

from __future__ import annotations

import hashlib
import math
import os
import threading
from collections import OrderedDict
from collections.abc import Sequence
from typing import Any, Final

DEFAULT_EMBEDDING_MODEL: Final[str] = "intfloat/multilingual-e5-small"
DEFAULT_CACHE_MAX_SIZE: Final[int] = 512
DEFAULT_BATCH_SIZE: Final[int] = 32


def _default_prefixes_for_model(model_name: str) -> tuple[str, str]:
    """Retorna `(query_prefix, passage_prefix)` conforme a convenção do modelo."""
    normalized = model_name.lower()
    if "e5" in normalized:
        return ("query: ", "passage: ")
    return ("", "")


def _l2_normalize(vector: Sequence[float]) -> list[float]:
    """Normaliza um vetor em norma L2 de forma segura (nunca gera NaN ou Inf)."""
    values = [float(v) for v in vector]
    if not values:
        return []
    norm_sq = sum(v * v for v in values)
    if norm_sq <= 0.0 or math.isnan(norm_sq) or math.isinf(norm_sq):
        return [0.0] * len(values)
    norm = math.sqrt(norm_sq)
    return [v / norm for v in values]


def _to_float_matrix(raw_vectors: Any) -> list[list[float]]:
    """Converte saída do encoder (ndarray, lista ou tupla) em `list[list[float]]`."""
    if hasattr(raw_vectors, "tolist"):
        raw_vectors = raw_vectors.tolist()
    return [[float(v) for v in row] for row in raw_vectors]


class EmbeddingService:
    """
    Serviço thread-safe de geração de embeddings para consultas e passagens.

    Nunca registra o texto das consultas em log; a chave do cache LRU é exclusivamente
    o SHA-256 do par `(model_name, query)`.
    """

    def __init__(
        self,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        *,
        encoder: Any | None = None,
        cache_max_size: int = DEFAULT_CACHE_MAX_SIZE,
        normalize: bool = True,
        batch_size: int = DEFAULT_BATCH_SIZE,
        query_prefix: str | None = None,
        passage_prefix: str | None = None,
        local_files_only: bool | None = None,
    ) -> None:
        self.model_name = model_name
        self._encoder = encoder
        self._cache_max_size = max(int(cache_max_size), 0)
        self._normalize = normalize
        self._batch_size = max(int(batch_size), 1)
        self._local_files_only = local_files_only

        default_q_prefix, default_p_prefix = _default_prefixes_for_model(model_name)
        self.query_prefix = default_q_prefix if query_prefix is None else query_prefix
        self.passage_prefix = default_p_prefix if passage_prefix is None else passage_prefix

        self._cache: OrderedDict[str, tuple[float, ...]] = OrderedDict()
        self._lock = threading.Lock()

    def _get_encoder(self) -> Any:
        """Carrega `SentenceTransformer` de forma lazy apenas quando nenhum encoder foi injetado."""
        if self._encoder is not None:
            return self._encoder

        with self._lock:
            if self._encoder is None:
                from sentence_transformers import SentenceTransformer

                offline_env = os.environ.get("HF_HUB_OFFLINE", "").strip().lower() in {
                    "1",
                    "true",
                    "yes",
                }
                local_only = offline_env if self._local_files_only is None else self._local_files_only
                self._encoder = SentenceTransformer(
                    self.model_name,
                    local_files_only=local_only,
                )
        return self._encoder

    def _cache_key(self, text: str) -> str:
        """Calcula chave opaca SHA-256 para o cache LRU sem expor o conteúdo da consulta."""
        return hashlib.sha256(f"{self.model_name}\x00{text}".encode("utf-8")).hexdigest()

    def _encode_batch(self, texts: list[str]) -> list[list[float]]:
        encoder = self._get_encoder()
        raw = encoder.encode(texts, normalize_embeddings=False)
        vectors = _to_float_matrix(raw)
        if self._normalize:
            return [_l2_normalize(vec) for vec in vectors]
        return vectors

    def embed_query(self, text: str) -> list[float]:
        """Gera embedding normalizado de uma consulta com cache LRU por `sha256`."""
        key = self._cache_key(text)

        if self._cache_max_size > 0:
            with self._lock:
                cached = self._cache.get(key)
                if cached is not None:
                    self._cache.move_to_end(key)
                    return list(cached)

        prefixed = f"{self.query_prefix}{text}"
        vector = self._encode_batch([prefixed])[0]

        if self._cache_max_size > 0:
            with self._lock:
                self._cache[key] = tuple(vector)
                self._cache.move_to_end(key)
                while len(self._cache) > self._cache_max_size:
                    self._cache.popitem(last=False)

        return vector

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        """Gera embeddings em lote para passagens (retorna `[]` sem chamar encoder se vazio)."""
        if not texts:
            return []

        prefixed = [f"{self.passage_prefix}{text}" for text in texts]
        results: list[list[float]] = []
        for start in range(0, len(prefixed), self._batch_size):
            batch = prefixed[start : start + self._batch_size]
            results.extend(self._encode_batch(batch))
        return results

    def clear_cache(self) -> None:
        """Limpa o cache LRU de consultas."""
        with self._lock:
            self._cache.clear()


EmbeddingModel = EmbeddingService
