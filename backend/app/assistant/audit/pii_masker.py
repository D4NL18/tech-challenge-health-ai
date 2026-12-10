"""
==================================================================================================
MÓDULO: app/assistant/audit/pii_masker.py — Allowlist fechada e mascaramento de PII (P-044, P-057)
==================================================================================================
Objetivo:
    Aplicar a política fail-closed de minimização em payloads de auditoria e mascaramento de texto
    usando exclusivamente a fonte única `app/core/pii_patterns.py` (RIPD seção 26).

Regras inegociáveis (RIPD 26.1–26.3):
    - `AUDIT_PAYLOAD_ALLOWLIST` é fechada e exclui qualquer campo de texto bruto ou segredo.
    - `mask_payload` é recursivo em dicts/listas/tuplas, descarta chaves fora da allowlist e
      descarta objetos arbitrários (ORM, Pydantic, exceções) sem nunca chamar `repr()`/`str()`.
    - `stage_latencies_ms` aceita somente números (`int`/`float`, excluindo `bool`).
    - `mask_text` usa `PII_PATTERNS` na ordem oficial, aplica `is_valid_luhn`, `is_valid_ip` e
      `is_allowlisted_plate`, preserva `PAC-NNN` e é idempotente.
==================================================================================================
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import Enum
from typing import Any, Final

from app.assistant.schemas.audit import FallbackReason
from app.assistant.schemas.guardrails import RefusalReason
from app.core.pii_patterns import (
    CARD_NUMBER_PATTERN,
    PII_PATTERNS,
    is_allowlisted_plate,
    is_valid_ip,
    is_valid_luhn,
)

# ------------------------------------------------------------------------------------------------
# Allowlist fechada de chaves permitidas em payloads de auditoria (RIPD Seção 26.1 — A, B e C)
# ------------------------------------------------------------------------------------------------
AUDIT_PAYLOAD_ALLOWLIST: Final[frozenset[str]] = frozenset(
    {
        # A) Telemetria de operação 5.11 (P-057)
        "model",
        "model_version",
        "latency_ms",
        "stage_latencies_ms",
        "input_tokens",
        "output_tokens",
        "thinking_tokens",
        "cached_input_tokens",
        "estimated_cost_usd",
        "finish_reason",
        "retrieval_time_s",
        "num_documents_retrieved",
        "retrieval_confidence",
        "guardrail_flags",
        "fallback_used",
        "fallback_reason",
        "refusal_reason",
        # B) Guardrails, fluxo LangGraph, orçamento, circuit breaker, tier e ciclo de modelo
        "flag",
        "rule_id",
        "length",
        "entity_types",
        "entity_count",
        "block_reason",
        "node",
        "duration_ms",
        "decision",
        "tier_status",
        "circuit_state",
        "daily_cost_usd",
        "monthly_cost_usd",
        "candidate_id",
        "previous_model",
        "step",
        "seq",
        # C) Metadados operacionais consolidados (RIPD 17.6 e Rev. 1.1)
        "trace_id",
        "event_type",
        "actor_id",
        "actor_role",
        "patient_code",
        "thread_id",
        "suggestion_id",
        "alert_id",
        "alert_type",
        "severity",
        "status",
        "previous_status",
        "tool_name",
        "fields_used",
        "chunk_ids",
        "document",
        "page",
        "section",
        "retrieval_count",
        "top_score",
        "error_code",
        "http_status",
        "question_length",
        "answer_length",
        "question_hash_prefix",
        "scorecard_hash",
        "score",
        "corpus_version",
        "provider",
        "tier_check",
        "tier_check_method",
        "external_patient_context",
        "file_search_store",
        "prompt_version",
        "intent",
        "requires_human_validation",
        "reason",
    }
)

_DROP: Final[object] = object()

_INT_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "input_tokens",
        "output_tokens",
        "thinking_tokens",
        "cached_input_tokens",
        "num_documents_retrieved",
        "length",
        "entity_count",
        "retrieval_count",
        "question_length",
        "answer_length",
        "seq",
        "http_status",
    }
)

_NUMERIC_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "latency_ms",
        "estimated_cost_usd",
        "retrieval_time_s",
        "retrieval_confidence",
        "duration_ms",
        "daily_cost_usd",
        "monthly_cost_usd",
        "top_score",
        "score",
    }
)

_BOOL_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "fallback_used",
        "external_patient_context",
        "requires_human_validation",
    }
)

_ENUM_FIELDS: Final[dict[str, frozenset[str]]] = {
    "finish_reason": frozenset({"STOP", "MAX_TOKENS", "SAFETY", "RECITATION", "OTHER"}),
    "fallback_reason": frozenset(reason.value for reason in FallbackReason),
    "refusal_reason": frozenset(reason.value for reason in RefusalReason),
}


def _is_int(value: Any) -> bool:
    """True para `int` (excluindo `bool`, que herda de `int` em Python)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_numeric(value: Any) -> bool:
    """True para `int` ou `float` (excluindo `bool`, que herda de `int` em Python)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _replace_entity(entity_label: str, match: re.Match[str]) -> str:
    """Aplica validações auxiliares de `pii_patterns.py` antes de substituir um achado."""
    matched_text = match.group(0)
    placeholder = f"[{entity_label}]"

    if entity_label == "SEGREDO":
        if CARD_NUMBER_PATTERN.fullmatch(matched_text) and not is_valid_luhn(matched_text):
            return matched_text
        return placeholder

    if entity_label == "IP":
        return placeholder if is_valid_ip(matched_text) else matched_text

    if entity_label == "PLACA":
        return matched_text if is_allowlisted_plate(matched_text) else placeholder

    if entity_label == "PESSOA" and match.lastindex and match.lastindex >= 1:
        prefix_len = match.start(1) - match.start(0)
        return matched_text[:prefix_len] + placeholder

    return placeholder


def mask_text(text: str) -> str:
    """
    Mascara entidades PII e segredos usando `PII_PATTERNS` na ordem oficial (RIPD 26.2).
    Preserva `PAC-NNN` e siglas de `PLATE_ALLOWLIST`. Operação idempotente.
    """
    if not text:
        return text

    masked = text
    for entity_label, pattern in PII_PATTERNS.items():
        masked = pattern.sub(
            lambda match, label=entity_label: _replace_entity(label, match),
            masked,
        )
    return masked


def _sanitize_stage_latencies(value: Any) -> dict[str, int | float] | object:
    """Filtra `stage_latencies_ms` mantendo apenas chaves técnicas e valores numéricos."""
    if not isinstance(value, Mapping):
        return _DROP

    sanitized: dict[str, int | float] = {}
    for stage_key, stage_value in value.items():
        if isinstance(stage_key, str) and _is_numeric(stage_value):
            sanitized[mask_text(stage_key)] = stage_value
    return sanitized


def _sanitize_value(value: Any) -> Any:
    """Sanitiza valores permitidos de forma fail-closed; descarta objetos arbitrários."""
    if value is None or isinstance(value, bool) or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return mask_text(str(value))
    if isinstance(value, Mapping):
        return mask_payload(value)
    if isinstance(value, (list, tuple)):
        sanitized_items: list[Any] = []
        for item in value:
            sanitized_item = _sanitize_value(item)
            if sanitized_item is not _DROP:
                sanitized_items.append(sanitized_item)
        return sanitized_items
    return _DROP


def _sanitize_typed_field(key: str, value: Any) -> Any:
    """Valida campos tipados e enums fechados em modo fail-closed (RIPD 26.1 / V5)."""
    if value is None:
        return None
    if key in _INT_FIELDS:
        return value if _is_int(value) else _DROP
    if key in _NUMERIC_FIELDS:
        return value if _is_numeric(value) else _DROP
    if key in _BOOL_FIELDS:
        return value if isinstance(value, bool) else _DROP
    if key in _ENUM_FIELDS:
        allowed_values = _ENUM_FIELDS[key]
        raw_value = value.value if isinstance(value, Enum) else value
        if isinstance(raw_value, str) and raw_value in allowed_values:
            return raw_value
        return _DROP
    return _sanitize_value(value)


def mask_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """
    Filtra recursivamente um payload de auditoria contra `AUDIT_PAYLOAD_ALLOWLIST` (fail-closed).
    Descarta chaves fora da allowlist, valores fora do tipo/enum esperado e objetos
    arbitrários/ORM/exceções sem logar o descarte.
    """
    if not isinstance(payload, Mapping):
        return {}

    sanitized: dict[str, Any] = {}
    for key, value in payload.items():
        if not isinstance(key, str) or key not in AUDIT_PAYLOAD_ALLOWLIST:
            continue

        if key == "stage_latencies_ms":
            stage_value = _sanitize_stage_latencies(value)
            if stage_value is not _DROP:
                sanitized[key] = stage_value
            continue

        sanitized_value = _sanitize_typed_field(key, value)
        if sanitized_value is not _DROP:
            sanitized[key] = sanitized_value

    return sanitized
