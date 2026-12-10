"""
==================================================================================================
MÓDULO: app/assistant/schemas/llm.py — Contratos de Motores de LLM, Uso e Comando (Fase F7)
==================================================================================================
Objetivo:
    Definir os contratos imutáveis que desacoplam os motores de resposta (`LocalRagEngine`,
    `GeminiPgvectorEngine`, `GeminiFileSearchEngine`) da cadeia LCEL e do `AssistantService`:
      - `ModelCandidate`: descritor de candidato do registro/scorecard (`finetuned` ou `api`).
      - `UsageRecord`: telemetria de tokens e custo estimado por chamada (sem conteúdo de texto).
      - `GenerationRequest` / `GenerationResult`: entrada e saída uniformes do `AnswerEnginePort`.
      - `AskCommand`: comando validado de entrada para o `AssistantService.ask`.
==================================================================================================
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.assistant.schemas.answer import AnswerIntent, DraftAnswer
from app.assistant.schemas.retrieval import RetrievedChunk

ModelKind = Literal["finetuned", "api"]
RetrievalBackend = Literal["pgvector", "file_search"]
ActorRole = Literal["MEDICO", "ADMIN", "SYSTEM"]

_FROZEN_MODEL_CONFIG: Final[ConfigDict] = ConfigDict(
    frozen=True,
    extra="forbid",
    hide_input_in_errors=True,
)


class ModelCandidate(BaseModel):
    """Candidato elegível ou registrado no catálogo de modelos do assistente (F3/F7/ADR-014)."""

    model_config = _FROZEN_MODEL_CONFIG

    candidate_id: str
    serving_ref: str
    kind: ModelKind
    retrieval_backend: RetrievalBackend = "pgvector"
    is_eligible: bool = True
    is_recommended: bool = False
    composite_score: float = 0.0
    requires_paid_tier: bool = False
    system_prompt_sha256: str | None = None
    chat_template_sha256: str | None = None
    max_output_tokens: int = Field(default=1024, gt=0)
    ctx_size: int = Field(default=4096, gt=0)


class UsageRecord(BaseModel):
    """Registro de consumo de tokens e custo estimado de uma geração (FinOps / `LLM_CALL`)."""

    model_config = _FROZEN_MODEL_CONFIG

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    thinking_tokens: int = Field(default=0, ge=0)
    cached_input_tokens: int = Field(default=0, ge=0)
    tool_use_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)
    finish_reason: str = "STOP"
    is_approx: bool = False


class GenerationRequest(BaseModel):
    """Requisição padronizada enviada a qualquer implementação de `AnswerEnginePort`."""

    model_config = _FROZEN_MODEL_CONFIG

    question: str
    system_prompt: str
    protocol_context: str = ""
    patient_context: str = ""
    history: list[dict[str, str]] = Field(default_factory=list)
    intent: AnswerIntent = AnswerIntent.protocol_question
    patient_code: str | None = None
    has_patient_context: bool = False
    max_output_tokens: int = Field(default=1024, gt=0)
    timeout_s: float = Field(default=45.0, gt=0.0)
    retrieved_chunks: list[RetrievedChunk] = Field(default_factory=list)


class GenerationResult(BaseModel):
    """Resultado padronizado devolvido por qualquer implementação de `AnswerEnginePort`."""

    model_config = _FROZEN_MODEL_CONFIG

    draft: DraftAnswer
    model_id: str
    model_version: str
    usage: UsageRecord
    evidence: list[RetrievedChunk] = Field(default_factory=list)
    fallback_used: bool = False
    fallback_reason: str | None = None
    latency_ms: float = Field(default=0.0, ge=0.0)
    provider_blocked: bool = False


class AskCommand(BaseModel):
    """Comando de entrada validado para `AssistantService.ask` (F7 7.6)."""

    model_config = _FROZEN_MODEL_CONFIG

    question: str = Field(min_length=1, max_length=2000)
    patient_code: str | None = None
    session_id: str = "default"
    actor_id: str = "system"
    actor_role: ActorRole = "MEDICO"
