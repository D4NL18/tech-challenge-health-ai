"""
==================================================================================================
MÓDULO: app/assistant/schemas/retrieval.py — Contratos de Recuperação RAG (Fase F6)
==================================================================================================
Objetivo:
    Definir os contratos imutáveis de trechos recuperados (`RetrievedChunk`) e resultado
    estruturado da busca com telemetria e confiança determinística (`RetrievalResult`),
    consumidos pelo `ProtocolRetrieverPort`, pelo assistente (F7) e pelo grafo clínico (F8).
==================================================================================================
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

ProtocolSourceType = Literal["guideline", "internal_protocol"]
RetrievalConfidence = Literal["high", "medium", "low"]

_FROZEN_MODEL_CONFIG: Final[ConfigDict] = ConfigDict(
    frozen=True,
    extra="forbid",
    hide_input_in_errors=True,
)


class RetrievedChunk(BaseModel):
    """Trecho recuperado da base de protocolos com rastreabilidade completa de fonte (F6)."""

    model_config = _FROZEN_MODEL_CONFIG

    chunk_id: str
    doc_id: str
    source_file: str
    source_type: ProtocolSourceType
    section_path: str
    page_start: int | None = None
    page_end: int | None = None
    content: str
    score: float = Field(ge=0.0, le=1.0)
    quarantined: bool = False
    corpus_version: str | None = None


class RetrievalResult(BaseModel):
    """Resultado consolidado de uma busca no `ProtocolRetriever` com métricas e confiança (F6/F8)."""

    model_config = _FROZEN_MODEL_CONFIG

    chunks: list[RetrievedChunk] = Field(default_factory=list)
    num_documents_retrieved: int = Field(ge=0)
    retrieval_time_s: float = Field(ge=0.0)
    top_score: float = Field(ge=0.0, le=1.0)
    confidence: RetrievalConfidence
    mode: str
    expanded: bool = False
    anomaly: str | None = None
