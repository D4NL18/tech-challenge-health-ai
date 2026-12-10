"""
==================================================================================================
MÓDULO: app/assistant/graph/alert_rules.py — Regras Determinísticas de Alerta Clínico (F8 / P-045)
==================================================================================================
Objetivo:
    Implementar funções puras e determinísticas para geração de alertas clínicos fora do LLM:
      - `make_alert_key`: chave natural determinística (SHA-256) para idempotência/UPSERT.
      - `overdue_exam_alerts`: alertas para exames pendentes/atrasados acima do prazo ou SLA.
      - `critical_result_alerts`: alertas para resultados recentes críticos (BI-RADS >= 4 ou
        flag `is_critical=True`) sem conduta registrada.

Regras aplicadas:
    - P-045: regras de alerta determinísticas fora do LLM.
    - P-043: sem PII em títulos, descrições ou chaves (usa apenas `patient_code` pseudonimizado).
    - P-055: chave natural determinística para deduplicação na reexecução de nós do LangGraph.
==================================================================================================
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import date
from typing import Final

from app.assistant.schemas.records import (
    AlertDraft,
    AlertSeverity,
    ExamStatus,
    PatientSnapshot,
    PendingExam,
)

DEFAULT_SLA_DAYS: Final[int] = 30
HIGH_OVERDUE_DAYS_THRESHOLD: Final[int] = 15

RULE_OVERDUE_EXAM: Final[str] = "OVERDUE_EXAM"
RULE_CRITICAL_RESULT_NO_CONDUCT: Final[str] = "CRITICAL_RESULT_NO_CONDUCT"

_TERMINAL_EXAM_STATUSES: Final[frozenset[ExamStatus]] = frozenset(
    {ExamStatus.COMPLETED, ExamStatus.CANCELLED}
)


def make_alert_key(patient_code: str, rule_code: str, ref: str = "global") -> str:
    """
    Gera chave natural determinística para deduplicação e UPSERT de alertas (P-055).

    Nunca usa `hash()` nativo do Python (dependente de `PYTHONHASHSEED`); usa SHA-256
    sobre os identificadores normalizados para estabilidade entre processos e instâncias.
    """
    normalized = f"{patient_code.strip()}|{rule_code.strip()}|{ref.strip()}"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]
    return f"{patient_code.strip()}:{rule_code.strip()}:{digest}"


def _compute_overdue_days(exam: PendingExam, *, today: date, sla_days: int) -> int:
    overdue_by_due = (
        (today - exam.due_date).days
        if (exam.due_date is not None and exam.due_date < today)
        else 0
    )
    overdue_by_sla = max(0, (today - exam.requested_at).days - sla_days)
    return max(overdue_by_due, overdue_by_sla)


def overdue_exam_alerts(
    patient_code: str,
    exams: Sequence[PendingExam],
    *,
    today: date,
    sla_days: int = DEFAULT_SLA_DAYS,
    thread_id: str | None = None,
) -> list[AlertDraft]:
    """
    Gera alertas determinísticos (`rule_code="OVERDUE_EXAM"`) para exames pendentes/atrasados.

    Critérios:
        - Ignora exames já concluídos (`COMPLETED`) ou cancelados (`CANCELLED`).
        - Dispara quando `due_date < today` ou `(today - requested_at).days > sla_days`.
        - Severidade `HIGH` quando o atraso supera 15 dias; `MEDIUM` caso contrário.
    """
    if sla_days < 0:
        raise ValueError("sla_days deve ser maior ou igual a zero.")

    alerts: list[AlertDraft] = []
    for exam in exams:
        if exam.status in _TERMINAL_EXAM_STATUSES:
            continue

        days_overdue = _compute_overdue_days(exam, today=today, sla_days=sla_days)
        if days_overdue <= 0:
            continue

        severity = (
            AlertSeverity.HIGH
            if days_overdue > HIGH_OVERDUE_DAYS_THRESHOLD
            else AlertSeverity.MEDIUM
        )
        alerts.append(
            AlertDraft(
                patient_code=patient_code,
                severity=severity,
                rule_code=RULE_OVERDUE_EXAM,
                title=f"Exame atrasado: {exam.exam_type}",
                description=(
                    f"Exame {exam.exam_type} (id={exam.exam_id}) pendente com "
                    f"{days_overdue} dia(s) de atraso em relacao ao prazo/SLA de {sla_days} dias."
                ),
                thread_id=thread_id,
            )
        )
    return alerts


def critical_result_alerts(
    snapshot: PatientSnapshot,
    *,
    thread_id: str | None = None,
) -> list[AlertDraft]:
    """
    Gera alertas determinísticos (`rule_code="CRITICAL_RESULT_NO_CONDUCT"`) para resultados
    recentes críticos (`birads_category >= 4` ou `is_critical=True`).

    Severidade:
        - `CRITICAL` para BI-RADS 5 ou 6.
        - `HIGH` para BI-RADS 4 ou demais achados marcados como `is_critical=True`.
    """
    alerts: list[AlertDraft] = []
    for result in snapshot.recent_results:
        birads = result.birads_category
        is_birads_critical = birads is not None and birads >= 4
        if not (is_birads_critical or result.is_critical):
            continue

        if birads is not None and birads >= 5:
            severity = AlertSeverity.CRITICAL
            qualifier = f"BI-RADS {birads}"
        elif birads == 4:
            severity = AlertSeverity.HIGH
            qualifier = "BI-RADS 4"
        else:
            severity = AlertSeverity.HIGH
            qualifier = "achado critico"

        alerts.append(
            AlertDraft(
                patient_code=snapshot.patient_code,
                severity=severity,
                rule_code=RULE_CRITICAL_RESULT_NO_CONDUCT,
                title=f"Resultado critico ({qualifier}): {result.exam_type}",
                description=(
                    f"Exame {result.exam_type} (id={result.exam_id}) com {qualifier} "
                    "requer avaliacao prioritaria e registro de conduta medica."
                ),
                thread_id=thread_id,
            )
        )
    return alerts
