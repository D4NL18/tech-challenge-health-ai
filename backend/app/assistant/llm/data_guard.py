"""
==================================================================================================
MÓDULO: app/assistant/llm/data_guard.py — Guarda Fail-Closed de Contexto de Paciente Externo (F7)
==================================================================================================
Objetivo:
    Impedir que qualquer dado real de paciente, código inválido ou PII saia do backend rumo a um
    provedor externo (RIPD / P-051). Em caso de bloqueio, registra `GUARDRAIL_BLOCK` sem jamais
    vazar o valor bruto de PII na trilha de auditoria ou na exceção pública (`AST-021`).
==================================================================================================
"""

from __future__ import annotations

from app.assistant.audit.logger import AuditLogger
from app.assistant.errors import AssistantUnavailableError, PiiBlockedError
from app.assistant.schemas.audit import AuditEventType
from app.core.pii_patterns import (
    CARD_NUMBER_PATTERN,
    PATIENT_CODE_PATTERN,
    PII_PATTERNS,
    is_allowlisted_plate,
    is_valid_ip,
    is_valid_luhn,
)


def detect_pii_entities(text: str) -> list[str]:
    """
    Detecta rótulos de entidades PII presentes em `text` usando a fonte única `PII_PATTERNS`,
    aplicando as mesmas validações auxiliares de Luhn, IP e allowlist de placas do `pii_masker`.
    Nunca registra ou retorna o valor bruto encontrado.
    """
    if not text:
        return []

    found: list[str] = []
    for entity_label, pattern in PII_PATTERNS.items():
        for match in pattern.finditer(text):
            matched_text = match.group(0)
            if entity_label == "SEGREDO":
                if CARD_NUMBER_PATTERN.fullmatch(matched_text) and not is_valid_luhn(matched_text):
                    continue
            elif entity_label == "IP":
                if not is_valid_ip(matched_text):
                    continue
            elif entity_label == "PLACA":
                if is_allowlisted_plate(matched_text):
                    continue
            found.append(entity_label)
            break
    return found


def validate_external_patient_context(
    *,
    data_mode: str,
    patient_code: str | None,
    patient_context: str,
    audit: AuditLogger | None = None,
    actor_id: str = "system",
) -> None:
    """
    Valida em modo fail-closed se um contexto de paciente pode transitar para um provedor externo:
      1. `data_mode` DEVE ser exatamente `"synthetic"`;
      2. `patient_code` DEVE casar integralmente com `PATIENT_CODE_PATTERN` (`PAC-NNN[NNN]`);
      3. `patient_context` NÃO pode conter nenhuma entidade PII detectável.
    """
    if data_mode != "synthetic":
        if audit is not None:
            audit.record(
                AuditEventType.GUARDRAIL_BLOCK,
                actor_id=actor_id,
                payload={
                    "block_reason": "non_synthetic_data_mode",
                    "external_patient_context": True,
                },
            )
        raise AssistantUnavailableError(
            "Envio de contexto clínico a provedor externo bloqueado fora do modo sintético."
        )

    if not patient_code or not PATIENT_CODE_PATTERN.fullmatch(patient_code):
        if audit is not None:
            audit.record(
                AuditEventType.GUARDRAIL_BLOCK,
                actor_id=actor_id,
                payload={
                    "block_reason": "invalid_patient_code",
                    "external_patient_context": True,
                },
            )
        raise AssistantUnavailableError(
            "Código de paciente inválido para envio ao provedor externo."
        )

    entities = detect_pii_entities(patient_context)
    if entities:
        if audit is not None:
            audit.record(
                AuditEventType.GUARDRAIL_BLOCK,
                actor_id=actor_id,
                patient_code=patient_code,
                payload={
                    "block_reason": "pii_in_external_context",
                    "entity_types": entities,
                    "entity_count": len(entities),
                    "external_patient_context": True,
                },
            )
        raise PiiBlockedError()
