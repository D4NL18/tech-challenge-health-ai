"""
==================================================================================================
MÓDULO: app/assistant/schemas/flow.py — Contratos do Fluxo LangGraph e Aprovação Humana (F8)
==================================================================================================
Objetivo:
    Definir os contratos imutáveis (Pydantic v2, `frozen=True`, `extra="forbid"`) trocados entre
    o grafo clínico (`app/assistant/graph/`), o `FlowService` e a API (F9):
      - `NextAction`: próximo passo esperado pelo cliente (`advance`, `await_human`, `done`).
      - `NodeError`: erro sanitizado de nó (apenas nome do nó e código de erro, nunca stack/texto livre).
      - `FlowUsageTotal`: total agregado de chamadas, tokens e custo estimado do fluxo.
      - `DecisionCommand`: comando de decisão médica (`APROVADA`/`REJEITADA`, sem `reviewed_by`).
      - `FlowStatus`: projeção pública segura do estado do fluxo (sem PII e com `educational_notice`).
==================================================================================================
"""

from __future__ import annotations

from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.assistant.schemas.answer import EDUCATIONAL_NOTICE_DEFAULT
from app.assistant.schemas.records import AlertDraft, SuggestionDraft, SuggestionStatus

NextAction = Literal["advance", "await_human", "done"]

_FLOW_MODEL_CONFIG: Final[ConfigDict] = ConfigDict(
    frozen=True,
    extra="forbid",
    hide_input_in_errors=True,
)


class NodeError(BaseModel):
    """Registro sanitizado de falha em nó do grafo (nunca mensagem livre ou stack trace)."""

    model_config = _FLOW_MODEL_CONFIG

    node: str = Field(min_length=1)
    error_code: str = Field(min_length=1)


class FlowUsageTotal(BaseModel):
    """Consumo acumulado de chamadas ao LLM, tokens e custo estimado ao longo do fluxo."""

    model_config = _FLOW_MODEL_CONFIG

    llm_calls: int = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    thinking_tokens: int = Field(default=0, ge=0)
    cached_input_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)


class DecisionCommand(BaseModel):
    """
    Comando de decisão humana para retomada do `interrupt()` em `human_approval` (P-040, P-046).

    `reviewed_by` NÃO faz parte do comando: é sempre extraído do usuário `MEDICO` autenticado.
    """

    model_config = _FLOW_MODEL_CONFIG

    decision: Literal["APROVADA", "REJEITADA"]
    comment: str | None = Field(default=None, max_length=500)


class FlowStatus(BaseModel):
    """Projeção pública do estado de um fluxo de admissão clínica (ADR-004, F8 8.1/8.6)."""

    model_config = _FLOW_MODEL_CONFIG

    thread_id: str
    patient_code: str
    stage: str
    next_action: NextAction
    alerts: list[AlertDraft] = Field(default_factory=list)
    suggestion: SuggestionDraft | None = None
    suggestion_id: str | None = None
    decision_status: SuggestionStatus | None = None
    educational_notice: str = EDUCATIONAL_NOTICE_DEFAULT
    retrieval_confidence: str = "low"
    revision_count: int = Field(default=0, ge=0)
    usage_total: FlowUsageTotal = Field(default_factory=FlowUsageTotal)
    node_errors: list[NodeError] = Field(default_factory=list)
    escalated: bool = False
    escalation_reason: str | None = None
