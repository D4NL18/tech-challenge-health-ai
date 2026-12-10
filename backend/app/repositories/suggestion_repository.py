"""
==================================================================================================
MÓDULO: app/repositories/suggestion_repository.py — Repositório de sugestões clínicas (Fase F4)
==================================================================================================
Objetivo:
    Persistir sugestões de conduta nascendo sempre em `PENDENTE_VALIDACAO_MEDICA` com
    `requires_human_validation=True` (P-040) e registrar a decisão médica identificada (P-046).
==================================================================================================
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.assistant.schemas.records import SuggestionStatus
from app.db.models import CareSuggestion


def _parse_uuid(value: uuid.UUID | str) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(value)
    except (ValueError, TypeError):
        return None


class SuggestionRepository:
    """Persistência parametrizada de sugestões terapêuticas sob Validação Humana (P-040)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create(
        self,
        *,
        patient_id: uuid.UUID,
        thread_id: str,
        suggestion_text: str,
        citations: Sequence[str] | None = None,
        model_used: str | None = None,
        trace_id: str | None = None,
    ) -> CareSuggestion:
        """Cria sugestão sempre com status `PENDENTE_VALIDACAO_MEDICA` e validação obrigatória."""
        suggestion = CareSuggestion(
            patient_id=patient_id,
            thread_id=thread_id,
            trace_id=trace_id,
            status=SuggestionStatus.PENDENTE_VALIDACAO_MEDICA,
            suggestion_text=suggestion_text,
            citations=list(citations) if citations is not None else [],
            model_used=model_used,
            requires_human_validation=True,
        )
        self._session.add(suggestion)
        self._session.flush()
        return suggestion

    def set_status(
        self,
        suggestion_id: uuid.UUID | str,
        *,
        status: SuggestionStatus,
        reviewed_by: str,
        review_comment: str | None = None,
    ) -> CareSuggestion | None:
        """Registra a decisão médica (`APROVADA` ou `REJEITADA`), revisor e carimbo UTC."""
        parsed_id = _parse_uuid(suggestion_id)
        if parsed_id is None:
            return None

        suggestion = self._session.get(CareSuggestion, parsed_id)
        if suggestion is None:
            return None

        suggestion.status = status
        suggestion.reviewed_by = reviewed_by
        suggestion.reviewed_at = datetime.now(timezone.utc)
        suggestion.review_comment = review_comment
        self._session.flush()
        return suggestion
