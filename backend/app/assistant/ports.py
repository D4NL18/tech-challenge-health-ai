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

from collections.abc import Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from app.assistant.schemas.answer import AssistantAnswer, DraftAnswer
from app.assistant.schemas.audit import AuditEvent
from app.assistant.schemas.guardrails import GuardrailResult
from app.assistant.schemas.llm import (
    GenerationRequest,
    GenerationResult,
    ModelCandidate,
)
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
from app.assistant.schemas.retrieval import (
    ProtocolSourceType,
    RetrievalResult,
    RetrievedChunk,
)


@runtime_checkable
class InputGuardPort(Protocol):
    """Fronteira de validação determinística da entrada do usuário (F5, passo 5.4)."""

    def check(self, text: str) -> GuardrailResult:
        """Valida limite de tamanho, injection/jailbreak e escopo clínico."""
        ...


@runtime_checkable
class OutputGuardPort(Protocol):
    """Fronteira de validação, citação, anti-prescrição e mascaramento da saída (F5, passo 5.6)."""

    def review(
        self,
        answer: DraftAnswer,
        context: Mapping[str, Any] | None = None,
    ) -> AssistantAnswer:
        """Valida esquema, prescrição/diagnóstico, citações, vazamento e PII, retornando `AssistantAnswer`."""
        ...


@runtime_checkable
class AuditSinkPort(Protocol):
    """Destino de emissão/persistência de eventos de auditoria sanitizados (F5, passo 5.3)."""

    def emit(self, event: AuditEvent) -> None:
        """Registra um `AuditEvent` já filtrado pela allowlist (P-044)."""
        ...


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


@runtime_checkable
class ProtocolRetrieverPort(Protocol):
    """Fronteira de recuperação híbrida de protocolos clínicos e diretrizes (F6, ADR-013)."""

    def retrieve(
        self,
        query: str,
        k: int = 3,
        source_types: Sequence[ProtocolSourceType] | None = None,
    ) -> list[RetrievedChunk]:
        """Retorna os `k` trechos mais relevantes com rastreabilidade de fonte."""
        ...

    def retrieve_with_stats(
        self,
        query: str,
        k: int = 3,
        source_types: Sequence[ProtocolSourceType] | None = None,
        expand: bool = False,
    ) -> RetrievalResult:
        """Retorna trechos, telemetria, confiança determinística e suporte ao modo expandir (F8)."""
        ...


@runtime_checkable
class AnswerEnginePort(Protocol):
    """Motor de resposta uniforme para candidatos locais e API Gemini (F7, ADR-014)."""

    @property
    def candidate(self) -> ModelCandidate:
        """Candidato de modelo associado a este motor."""
        ...

    @property
    def needs_pre_retrieval(self) -> bool:
        """True quando o motor espera trechos pré-recuperados via pgvector."""
        ...

    async def generate(self, request: GenerationRequest) -> GenerationResult:
        """Executa a geração estruturada e retorna `GenerationResult` com uso e evidências."""
        ...


@runtime_checkable
class ChatModelProviderPort(Protocol):
    """Provedor responsável por resolver o candidato ativo e fornecer motores de resposta (F7 7.1)."""

    def resolve_active(self) -> ModelCandidate:
        """Resolve o `ModelCandidate` ativo conforme Store -> recomendado -> settings."""
        ...

    def get_engine(self, candidate: ModelCandidate | None = None) -> AnswerEnginePort:
        """Retorna o `AnswerEnginePort` para o candidato informado ou para o ativo."""
        ...

    def is_available(self, candidate: ModelCandidate) -> bool:
        """Verifica disponibilidade do candidato sem acordar serviço frio nem chamar API."""
        ...

    def last_model_used(self) -> str | None:
        """Retorna o identificador do último modelo efetivamente utilizado (P-048)."""
        ...


@runtime_checkable
class CareSuggestionDrafterPort(Protocol):
    """Gerador estruturado de rascunhos de sugestão de conduta (F7 7.5, consumido pela F8)."""

    async def draft(
        self,
        snapshot: PatientSnapshot,
        chunks: Sequence[RetrievedChunk],
    ) -> SuggestionDraft:
        """Elabora um `SuggestionDraft` fundamentado, sempre com validação humana obrigatória."""
        ...
