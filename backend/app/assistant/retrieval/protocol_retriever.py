"""
==================================================================================================
MÓDULO: app/assistant/retrieval/protocol_retriever.py — Retriever Híbrido RAG (Fase F6, 6.5)
==================================================================================================
Objetivo:
    Implementar `ProtocolRetriever` (contrato `ProtocolRetrieverPort`) e o backend SQL parametrizado
    `PostgresProtocolSearchBackend` sobre a função híbrida `match_protocol_chunks` (pgvector + FTS
    em português + RRF) com:
      - Reescrita segura de consulta (`rewrite_query` com `mask_text` pré-embedding, Audit 11).
      - Validação de limiares ordenados (`0.0 <= rag_min_score <= rag_score_medium < rag_score_high <= 1.0`).
      - Classificação determinística de confiança (`high`, `medium`, `low`) (Audit 13e).
      - Modo expandir (`expand=True`) com `expand_k`/`expand_candidates`, sem LLM e sem duplicar
        `chunk_id` (Audit 13f).
      - Defesa dupla de quarentena (`quarantined=True` descartado com `anomaly="quarantined_leak"`,
        Audit 13g).
      - Resiliência fail-safe: exceção do backend retorna `RetrievalResult` vazio + evento
        `RETRIEVAL_FAILED`, sem lançar 500 (Audit 8).
      - Auditoria sanitizada (`RETRIEVAL` / `RETRIEVAL_FAILED`) sem texto bruto da consulta nem dos
        trechos recuperados (P-044, Audit 8 e 11).
==================================================================================================
"""

from __future__ import annotations

import hashlib
import logging
import math
import time
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from typing import Iterator, Protocol

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.assistant.audit.logger import AuditLogger
from app.assistant.retrieval.query_rewriter import rewrite_query
from app.assistant.schemas.audit import AuditEventType
from app.assistant.schemas.records import PatientSnapshot
from app.assistant.schemas.retrieval import (
    ProtocolSourceType,
    RetrievalConfidence,
    RetrievalResult,
    RetrievedChunk,
)

logger = logging.getLogger(__name__)

DEFAULT_RAG_MIN_SCORE: float = 0.35
DEFAULT_RAG_SCORE_MEDIUM: float = 0.55
DEFAULT_RAG_SCORE_HIGH: float = 0.75
DEFAULT_CANDIDATES: int = 20
DEFAULT_EXPAND_K: int = 6
DEFAULT_EXPAND_CANDIDATES: int = 40
DEFAULT_RRF_K: int = 60
DEFAULT_QUERY_TIMEOUT_S: float = 5.0
DEFAULT_LATENCY_BUDGET_MS: float = 300.0

_SET_TIMEOUT_SQL = text("SELECT set_config('statement_timeout', :timeout_ms, true)")

_ACTIVE_CORPUS_VERSION_SQL = text(
    """
    SELECT corpus_version
    FROM corpus_releases
    WHERE is_active = TRUE
    ORDER BY activated_at DESC NULLS LAST, created_at DESC
    LIMIT 1
    """
)

_MATCH_PROTOCOL_CHUNKS_SQL = text(
    """
    SELECT
        chunk_id,
        doc_id,
        source_file,
        source_type,
        section_path,
        page_start,
        page_end,
        content,
        corpus_version,
        quarantined,
        score
    FROM match_protocol_chunks(
        CAST(:query_embedding AS vector),
        :query_text,
        :match_corpus_version,
        :match_count,
        :candidate_count,
        :rrf_k,
        CAST(:filter_source_types AS text[]),
        :vector_only
    )
    """
)


class ProtocolSearchFn(Protocol):
    """Contrato de função de busca injetável no `ProtocolRetriever`."""

    def __call__(
        self,
        *,
        query_embedding: list[float],
        query_text: str,
        k: int,
        candidates: int,
        source_types: Sequence[ProtocolSourceType] | None,
    ) -> Sequence[RetrievedChunk]: ...


EmbedFn = Callable[[str], list[float]]
EngineOrSessionFactory = Engine | sessionmaker[Session] | Callable[[], Session]


def _format_pgvector_literal(embedding: Sequence[float]) -> str:
    """Serializa vetor numérico como literal pgvector validando finitude de todos os componentes."""
    if not embedding:
        raise ValueError("query_embedding não pode ser vazio")
    formatted: list[str] = []
    for value in embedding:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("query_embedding contém valor não finito")
        formatted.append(f"{number:.8f}")
    return "[" + ",".join(formatted) + "]"


def _clamp_score(raw_score: float) -> float:
    score = float(raw_score)
    if not math.isfinite(score):
        return 0.0
    return max(0.0, min(1.0, score))


class PostgresProtocolSearchBackend:
    """
    Adaptador SQLAlchemy 2.0 100% parametrizado para a função SQL híbrida `match_protocol_chunks`.

    Opera estritamente em leitura e aplica timeout explícito de consulta via `statement_timeout`.
    """

    def __init__(
        self,
        engine_or_session_factory: EngineOrSessionFactory,
        *,
        corpus_version: str | None = None,
        rrf_k: int = DEFAULT_RRF_K,
        vector_only: bool = False,
        query_timeout_s: float = DEFAULT_QUERY_TIMEOUT_S,
    ) -> None:
        if rrf_k < 1:
            raise ValueError("rrf_k deve ser >= 1")
        if query_timeout_s <= 0:
            raise ValueError("query_timeout_s deve ser > 0")

        self._engine_or_session_factory = engine_or_session_factory
        self._corpus_version = corpus_version
        self._rrf_k = rrf_k
        self._vector_only = vector_only
        self._timeout_ms = str(max(int(query_timeout_s * 1000), 1))

    @contextmanager
    def _connection(self) -> Iterator[Session]:
        target = self._engine_or_session_factory
        if isinstance(target, Engine):
            with Session(target) as session:
                yield session
                return

        with target() as session:
            yield session

    def _resolve_corpus_version(self, session: Session) -> str | None:
        if self._corpus_version:
            return self._corpus_version
        row = session.execute(_ACTIVE_CORPUS_VERSION_SQL).first()
        if row is None or not row[0]:
            return None
        return str(row[0])

    def __call__(
        self,
        *,
        query_embedding: list[float],
        query_text: str,
        k: int,
        candidates: int,
        source_types: Sequence[ProtocolSourceType] | None,
    ) -> list[RetrievedChunk]:
        vector_literal = _format_pgvector_literal(query_embedding)
        filter_types = list(source_types) if source_types else None

        with self._connection() as session:
            session.execute(_SET_TIMEOUT_SQL, {"timeout_ms": self._timeout_ms})

            resolved_version = self._resolve_corpus_version(session)
            if not resolved_version:
                return []

            rows = (
                session.execute(
                    _MATCH_PROTOCOL_CHUNKS_SQL,
                    {
                        "query_embedding": vector_literal,
                        "query_text": query_text,
                        "match_corpus_version": resolved_version,
                        "match_count": max(int(k), 1),
                        "candidate_count": max(int(candidates), 1),
                        "rrf_k": self._rrf_k,
                        "filter_source_types": filter_types,
                        "vector_only": bool(self._vector_only),
                    },
                )
                .mappings()
                .all()
            )

        return [
            RetrievedChunk(
                chunk_id=str(row["chunk_id"]),
                doc_id=str(row["doc_id"]),
                source_file=str(row["source_file"]),
                source_type=row["source_type"],
                section_path=str(row["section_path"]),
                page_start=row["page_start"],
                page_end=row["page_end"],
                content=str(row["content"]),
                score=_clamp_score(row["score"]),
                quarantined=bool(row["quarantined"]),
                corpus_version=str(row["corpus_version"]) if row["corpus_version"] else None,
            )
            for row in rows
        ]


class ProtocolRetriever:
    """
    Retriever híbrido de protocolos clínicos que implementa `ProtocolRetrieverPort` (F6, ADR-013).
    """

    def __init__(
        self,
        *,
        search_fn: ProtocolSearchFn,
        embed_fn: EmbedFn,
        rag_min_score: float = DEFAULT_RAG_MIN_SCORE,
        rag_score_medium: float = DEFAULT_RAG_SCORE_MEDIUM,
        rag_score_high: float = DEFAULT_RAG_SCORE_HIGH,
        default_candidates: int = DEFAULT_CANDIDATES,
        expand_k: int = DEFAULT_EXPAND_K,
        expand_candidates: int = DEFAULT_EXPAND_CANDIDATES,
        mode: str = "hybrid",
        corpus_version: str | None = None,
        embedding_model: str | None = None,
        audit_logger: AuditLogger | None = None,
        latency_budget_ms: float = DEFAULT_LATENCY_BUDGET_MS,
    ) -> None:
        self._validate_thresholds(rag_min_score, rag_score_medium, rag_score_high)
        if default_candidates < 1 or expand_k < 1 or expand_candidates < 1:
            raise ValueError("default_candidates, expand_k e expand_candidates devem ser >= 1")

        self._search_fn = search_fn
        self._embed_fn = embed_fn
        self._rag_min_score = float(rag_min_score)
        self._rag_score_medium = float(rag_score_medium)
        self._rag_score_high = float(rag_score_high)
        self._default_candidates = int(default_candidates)
        self._expand_k = int(expand_k)
        self._expand_candidates = int(expand_candidates)
        self._mode = mode
        self._corpus_version = corpus_version
        self._embedding_model = embedding_model
        self._audit_logger = audit_logger
        self._latency_budget_ms = float(latency_budget_ms)

    @staticmethod
    def _validate_thresholds(
        rag_min_score: float,
        rag_score_medium: float,
        rag_score_high: float,
    ) -> None:
        """Valida a invariante `0.0 <= rag_min_score <= rag_score_medium < rag_score_high <= 1.0`."""
        values = (rag_min_score, rag_score_medium, rag_score_high)
        if any(not math.isfinite(val) for val in values):
            raise ValueError("Limiares RAG devem ser números finitos")
        if not (0.0 <= rag_min_score <= rag_score_medium < rag_score_high <= 1.0):
            raise ValueError(
                "Limiares RAG inválidos: esperado "
                "0.0 <= rag_min_score <= rag_score_medium < rag_score_high <= 1.0"
            )

    def _classify_confidence(
        self,
        chunks: Sequence[RetrievedChunk],
        top_score: float,
    ) -> RetrievalConfidence:
        if not chunks or top_score < self._rag_min_score:
            return "low"
        if top_score >= self._rag_score_high:
            return "high"
        if top_score >= self._rag_score_medium:
            return "medium"
        return "low"

    def _emit_retrieval_event(
        self,
        *,
        result: RetrievalResult,
        query_hash_prefix: str,
        elapsed_ms: float,
    ) -> None:
        if self._audit_logger is None:
            return
        payload: dict[str, object] = {
            "corpus_version": self._corpus_version,
            "model": self._embedding_model,
            "num_documents_retrieved": result.num_documents_retrieved,
            "retrieval_count": result.num_documents_retrieved,
            "top_score": round(result.top_score, 6),
            "retrieval_time_s": round(result.retrieval_time_s, 6),
            "chunk_ids": [chunk.chunk_id for chunk in result.chunks],
            "question_hash_prefix": query_hash_prefix,
        }
        if result.anomaly is not None:
            payload["reason"] = result.anomaly

        self._audit_logger.record(
            AuditEventType.RETRIEVAL,
            payload=payload,
            model=self._embedding_model,
            latency_ms=round(elapsed_ms, 3),
        )

    def _emit_retrieval_failed_event(
        self,
        *,
        error_type: str,
        query_hash_prefix: str,
        elapsed_s: float,
        elapsed_ms: float,
    ) -> None:
        if self._audit_logger is None:
            return
        self._audit_logger.record(
            AuditEventType.RETRIEVAL_FAILED,
            payload={
                "corpus_version": self._corpus_version,
                "model": self._embedding_model,
                "error_code": "RETRIEVAL_FAILED",
                "reason": error_type,
                "num_documents_retrieved": 0,
                "retrieval_count": 0,
                "top_score": 0.0,
                "retrieval_time_s": round(elapsed_s, 6),
                "question_hash_prefix": query_hash_prefix,
            },
            model=self._embedding_model,
            latency_ms=round(elapsed_ms, 3),
        )

    def retrieve(
        self,
        query: str,
        k: int = 3,
        source_types: Sequence[ProtocolSourceType] | None = None,
    ) -> list[RetrievedChunk]:
        """Retorna os `k` trechos mais relevantes delegando para `retrieve_with_stats`."""
        return self.retrieve_with_stats(
            query,
            k=k,
            source_types=source_types,
            expand=False,
        ).chunks

    def retrieve_with_stats(
        self,
        query: str,
        k: int = 3,
        source_types: Sequence[ProtocolSourceType] | None = None,
        expand: bool = False,
        *,
        snapshot: PatientSnapshot | None = None,
    ) -> RetrievalResult:
        """
        Executa busca híbrida com reescrita segura, defesa dupla de quarentena, deduplicação,
        piso `rag_min_score`, confiança determinística e telemetria sanitizada.
        """
        started = time.perf_counter()
        rewritten = rewrite_query(query, snapshot=snapshot)
        query_hash_prefix = hashlib.sha256(rewritten.encode("utf-8")).hexdigest()[:16]

        if not rewritten:
            elapsed_s = max(time.perf_counter() - started, 0.0)
            empty_result = RetrievalResult(
                chunks=[],
                num_documents_retrieved=0,
                retrieval_time_s=elapsed_s,
                top_score=0.0,
                confidence="low",
                mode=self._mode,
                expanded=expand,
                anomaly="empty_query",
            )
            self._emit_retrieval_event(
                result=empty_result,
                query_hash_prefix=query_hash_prefix,
                elapsed_ms=elapsed_s * 1000.0,
            )
            return empty_result

        effective_k = max(int(k), self._expand_k) if expand else max(int(k), 1)
        effective_candidates = self._expand_candidates if expand else self._default_candidates

        try:
            query_embedding = self._embed_fn(rewritten)
            raw_chunks = list(
                self._search_fn(
                    query_embedding=query_embedding,
                    query_text=rewritten,
                    k=effective_k,
                    candidates=effective_candidates,
                    source_types=source_types,
                )
            )
        except Exception as exc:  # noqa: BLE001 - falha isolada exigida pelo plano F6 (Audit 8)
            elapsed_s = max(time.perf_counter() - started, 0.0)
            error_type = type(exc).__name__
            logger.warning(
                "protocol_retrieval_failed error_type=%s mode=%s expanded=%s",
                error_type,
                self._mode,
                expand,
            )
            self._emit_retrieval_failed_event(
                error_type=error_type,
                query_hash_prefix=query_hash_prefix,
                elapsed_s=elapsed_s,
                elapsed_ms=elapsed_s * 1000.0,
            )
            return RetrievalResult(
                chunks=[],
                num_documents_retrieved=0,
                retrieval_time_s=elapsed_s,
                top_score=0.0,
                confidence="low",
                mode=self._mode,
                expanded=expand,
                anomaly="retrieval_failed",
            )

        anomaly: str | None = None
        seen_ids: set[str] = set()
        filtered_chunks: list[RetrievedChunk] = []

        for chunk in raw_chunks:
            if chunk.quarantined:
                anomaly = "quarantined_leak"
                continue
            if chunk.chunk_id in seen_ids:
                continue
            seen_ids.add(chunk.chunk_id)
            if chunk.score < self._rag_min_score:
                continue
            filtered_chunks.append(chunk)
            if len(filtered_chunks) >= effective_k:
                break

        elapsed_s = max(time.perf_counter() - started, 0.0)
        elapsed_ms = elapsed_s * 1000.0
        top_score = max((chunk.score for chunk in filtered_chunks), default=0.0)
        confidence = self._classify_confidence(filtered_chunks, top_score)

        if anomaly is None:
            if not filtered_chunks:
                anomaly = "empty_retrieval"
            elif elapsed_ms > self._latency_budget_ms:
                anomaly = "high_latency"

        result = RetrievalResult(
            chunks=filtered_chunks,
            num_documents_retrieved=len(filtered_chunks),
            retrieval_time_s=elapsed_s,
            top_score=top_score,
            confidence=confidence,
            mode=self._mode,
            expanded=expand,
            anomaly=anomaly,
        )
        self._emit_retrieval_event(
            result=result,
            query_hash_prefix=query_hash_prefix,
            elapsed_ms=elapsed_ms,
        )
        return result
