"""
==================================================================================================
MÓDULO: app/assistant/schemas/audit.py — Contratos de Auditoria e Telemetria (Fase F5)
==================================================================================================
Objetivo:
    Definir os tipos fechados de eventos de auditoria (`AuditEventType`), motivos de fallback
    (`FallbackReason`) e o contrato imutável `AuditEvent` (P-044, P-057, F5 passos 5.1 e 5.11).
==================================================================================================
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

_AUDIT_MODEL_CONFIG: Final[ConfigDict] = ConfigDict(
    frozen=True,
    extra="forbid",
    hide_input_in_errors=True,
)


class AuditEventType(StrEnum):
    """Catálogo fechado de eventos registrados na trilha de auditoria (P-044, P-057)."""

    QUESTION_RECEIVED = "QUESTION_RECEIVED"
    RETRIEVAL = "RETRIEVAL"
    TOOL_CALL = "TOOL_CALL"
    LLM_CALL = "LLM_CALL"
    LLM_FALLBACK = "LLM_FALLBACK"
    GUARDRAIL_BLOCK = "GUARDRAIL_BLOCK"
    GUARDRAIL_REWRITE = "GUARDRAIL_REWRITE"
    FLOW_NODE = "FLOW_NODE"
    ALERT_RAISED = "ALERT_RAISED"
    HUMAN_DECISION = "HUMAN_DECISION"
    LLM_WARMUP = "LLM_WARMUP"
    MODEL_ACTIVATED = "MODEL_ACTIVATED"
    LLM_BUDGET = "LLM_BUDGET"
    LLM_CIRCUIT = "LLM_CIRCUIT"
    LLM_TIER_CHECK = "LLM_TIER_CHECK"
    RETRIEVAL_FAILED = "RETRIEVAL_FAILED"


class FallbackReason(StrEnum):
    """Motivos padronizados para acionamento de fallback ou abertura de circuito de LLM."""

    api_error = "api_error"
    quota = "quota"
    budget = "budget"
    tier_guard = "tier_guard"
    circuit_open = "circuit_open"
    cold = "cold"
    provider_failure = "provider_failure"


class AuditEvent(BaseModel):
    """Evento imutável de auditoria emitido para os sinks configurados (payload sem PII)."""

    model_config = _AUDIT_MODEL_CONFIG

    trace_id: str
    event_type: AuditEventType
    actor_id: str
    actor_role: Literal["MEDICO", "ADMIN", "SYSTEM"] = "SYSTEM"
    patient_code: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    model: str | None = None
    latency_ms: float | None = None
    created_at: datetime
