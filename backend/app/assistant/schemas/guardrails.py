"""
==================================================================================================
MÓDULO: app/assistant/schemas/guardrails.py — Contratos de Guardrails (Fase F5)
==================================================================================================
Objetivo:
    Definir os contratos imutáveis de decisão dos guardrails determinísticos de entrada e saída
    (`InputGuard` e `OutputGuard`), incluindo o catálogo fechado de motivos de recusa
    (`RefusalReason`), sem texto livre (F5, passos 5.1 e 5.10).
==================================================================================================
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

_GUARDRAIL_MODEL_CONFIG: Final[ConfigDict] = ConfigDict(
    frozen=True,
    extra="forbid",
    hide_input_in_errors=True,
)


class RefusalReason(StrEnum):
    """Motivos padronizados e fechados de recusa do assistente (nunca texto livre)."""

    OUT_OF_SCOPE = "OUT_OF_SCOPE"
    INJECTION = "INJECTION"
    NO_SOURCE = "NO_SOURCE"
    INPUT_TOO_LONG = "INPUT_TOO_LONG"
    NO_PRESCRIPTION = "NO_PRESCRIPTION"
    PROVIDER_BLOCKED = "PROVIDER_BLOCKED"
    PII_BLOCKED = "PII_BLOCKED"


class GuardrailResult(BaseModel):
    """Resultado determinístico da avaliação de um guardrail sobre entrada ou saída."""

    model_config = _GUARDRAIL_MODEL_CONFIG

    allowed: bool
    flags: list[str] = Field(default_factory=list)
    rewritten_text: str | None = None
    error_code: str | None = None
    refusal_reason: RefusalReason | None = None
