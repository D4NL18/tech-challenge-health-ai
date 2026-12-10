"""
==================================================================================================
MÓDULO: app/assistant/guardrails/citation_guard.py — Validador de Citações (F5 5.6, P-041)
==================================================================================================
Objetivo:
    Verificar cada `Citation` contra os `retrieved_ids` efetivamente recuperados (RAG) e os
    `snapshot_fields` do prontuário. Citações inexistentes ou incompletas são removidas
    (`CITATION_REMOVED`); se nenhuma citação válida restar, substitui o texto pela resposta
    padrão `NO_SOURCE_FALLBACK_TEXT` com flag `NO_SOURCE_FALLBACK` (P-041).
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Final

from app.assistant.schemas.answer import Citation, DraftAnswer

NO_SOURCE_FALLBACK_TEXT: Final[str] = "Não há informações suficientes nos protocolos disponíveis."
CITATION_REMOVED_FLAG: Final[str] = "CITATION_REMOVED"
NO_SOURCE_FALLBACK_FLAG: Final[str] = "NO_SOURCE_FALLBACK"


@dataclass(frozen=True)
class CitationValidationResult:
    """Resultado imutável da validação de citações pelo `CitationGuard`."""

    answer: str
    citations: list[Citation]
    flags: list[str]
    used_fallback: bool


class CitationGuard:
    """Garante que toda afirmação clínica responda apenas com citações rastreáveis (P-041)."""

    def validate(
        self,
        answer: DraftAnswer,
        retrieved_ids: Collection[str],
        snapshot_fields: Collection[str] | None = None,
    ) -> CitationValidationResult:
        """
        Remove citações fora de `retrieved_ids` / `snapshot_fields` e aplica fallback P-041
        quando nenhuma citação válida permanece.
        """
        retrieved_set = frozenset(retrieved_ids)
        snapshot_set = frozenset(snapshot_fields or ())

        valid_citations: list[Citation] = []
        removed_any = False

        for citation in answer.citations:
            if self._is_valid_citation(citation, retrieved_set, snapshot_set):
                valid_citations.append(citation)
            else:
                removed_any = True

        flags: list[str] = []
        if removed_any:
            flags.append(CITATION_REMOVED_FLAG)

        if not valid_citations:
            flags.append(NO_SOURCE_FALLBACK_FLAG)
            return CitationValidationResult(
                answer=NO_SOURCE_FALLBACK_TEXT,
                citations=[],
                flags=flags,
                used_fallback=True,
            )

        return CitationValidationResult(
            answer=answer.answer,
            citations=valid_citations,
            flags=flags,
            used_fallback=False,
        )

    @staticmethod
    def _is_valid_citation(
        citation: Citation,
        retrieved_set: frozenset[str],
        snapshot_set: frozenset[str],
    ) -> bool:
        if not citation.document or not citation.document.strip():
            return False

        if citation.source_type == "protocol":
            return bool(citation.chunk_id and citation.chunk_id in retrieved_set)

        # source_type == "patient_record"
        if snapshot_set:
            return (
                (citation.section is not None and citation.section in snapshot_set)
                or (citation.chunk_id is not None and citation.chunk_id in snapshot_set)
                or citation.document in snapshot_set
            )
        return bool(citation.chunk_id and citation.chunk_id in retrieved_set)
