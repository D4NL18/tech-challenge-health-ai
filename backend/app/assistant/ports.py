"""
==================================================================================================
MÓDULO: app/assistant/ports.py — Ports (Protocol) do Assistente Médico
==================================================================================================
Objetivo:
    Definir as fronteiras de acesso entre o núcleo do assistente (`app/assistant/`) e os
    adaptadores de infraestrutura (`app/repositories/`, `app/db/`, etc.), garantindo inversão de
    dependência e testabilidade por contrato (ADR-003, ARCHITECTURE.md 4.1).
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from app.assistant.schemas.records import (
    DEFAULT_PAGE_LIMIT,
    AlertDraft,
    CareSuggestionItem,
    ClinicalAlertItem,
    Page,
    PatientSnapshot,
    PendingExam,
    SuggestionDecision,
    SuggestionDraft,
)


@runtime_checkable
class PatientRecordsPort(Protocol):
    """Única interface pela qual cadeias, tools e grafos acessam o prontuário (ADR-003)."""

    def get_snapshot(self, patient_code: str) -> PatientSnapshot:
        """Retorna o snapshot minimizado (P-043) ou levanta `PatientNotFound` (AST-404)."""
        ...

    def list_pending_exams(
        self,
        patient_code: str,
        limit: int = DEFAULT_PAGE_LIMIT,
        offset: int = 0,
    ) -> Page[PendingExam]:
        """Lista exames pendentes paginados da paciente ou levanta `PatientNotFound` (AST-404)."""
        ...

    def save_suggestion(self, draft: SuggestionDraft, thread_id: str) -> str:
        """Persiste sugestão com status `PENDENTE_VALIDACAO_MEDICA` (P-040) e retorna seu id."""
        ...

    def set_suggestion_status(self, decision: SuggestionDecision) -> CareSuggestionItem:
        """Atualiza status da sugestão após decisão de médico identificado (P-040, P-046)."""
        ...

    def create_alerts(self, drafts: Sequence[AlertDraft]) -> list[str]:
        """Persiste um lote de alertas clínicos (P-045) e retorna os ids criados."""
        ...

    def list_alerts(
        self,
        limit: int = DEFAULT_PAGE_LIMIT,
        offset: int = 0,
        patient_code: str | None = None,
        unresolved_only: bool = False,
    ) -> Page[ClinicalAlertItem]:
        """Lista alertas clínicos paginados, com filtros opcionais por paciente e pendência."""
        ...
