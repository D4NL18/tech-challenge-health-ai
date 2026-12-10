"""
==================================================================================================
MÓDULO: app/assistant/schemas/answer.py — Contrato de Resposta Explicável (Fase F5)
==================================================================================================
Objetivo:
    Definir os contratos imutáveis de citação (`Citation`), rascunho validado antes do
    `OutputGuard` (`DraftAnswer`) e resposta final explicável (`AssistantAnswer`), incluindo
    o aviso educacional fixo em pt-BR (P-040, P-041, F5 passos 5.1, 5.10 e 5.12).
==================================================================================================
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.assistant.schemas.guardrails import RefusalReason

EDUCATIONAL_NOTICE_DEFAULT: Final[str] = (
    "Ferramenta educacional. Não realiza diagnóstico e não substitui a avaliação de um "
    "profissional de saúde."
)

_FROZEN_MODEL_CONFIG: Final[ConfigDict] = ConfigDict(
    frozen=True,
    extra="forbid",
    hide_input_in_errors=True,
)

_DRAFT_MODEL_CONFIG: Final[ConfigDict] = ConfigDict(
    extra="forbid",
    hide_input_in_errors=True,
)


class AnswerIntent(StrEnum):
    """Intenção classificada da resposta, usada para roteamento (F7) e exibição na UI."""

    casual = "casual"
    protocol_question = "protocol_question"
    patient_question = "patient_question"
    care_suggestion = "care_suggestion"
    refusal = "refusal"


class Citation(BaseModel):
    """Citação rastreável a trecho de protocolo clínico ou campo do prontuário (P-041)."""

    model_config = _FROZEN_MODEL_CONFIG

    source_type: Literal["protocol", "patient_record"]
    document: str
    page: int | None = None
    section: str | None = None
    chunk_id: str | None = None
    excerpt: str
    score: float = Field(default=0.0, ge=0.0, le=1.0)


class DraftAnswer(BaseModel):
    """Saída bruta estruturada validada em modo estrito antes do `OutputGuard` (passo 5.10)."""

    model_config = _DRAFT_MODEL_CONFIG

    answer: str
    citations: list[Citation] = Field(default_factory=list)
    patient_data_used: list[str] = Field(default_factory=list)
    intent: AnswerIntent = AnswerIntent.protocol_question
    requires_human_validation: bool = False


class AssistantAnswer(BaseModel):
    """
    Resposta final explicável do assistente médico após atravessar `OutputGuard`.

    - `confidence` é calculado de forma determinística (nunca autodeclarado pelo modelo).
    - `educational_notice` é sempre preenchido com texto fixo controlado pela aplicação (P-040).
    """

    model_config = _FROZEN_MODEL_CONFIG

    answer: str
    citations: list[Citation] = Field(default_factory=list)
    patient_data_used: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    requires_human_validation: bool = False
    guardrail_flags: list[str] = Field(default_factory=list)
    model: str
    intent: AnswerIntent
    refusal_reason: RefusalReason | None = None
    prompt_version: str | None = None
    educational_notice: str = EDUCATIONAL_NOTICE_DEFAULT
