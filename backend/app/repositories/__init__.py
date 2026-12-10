"""Repositórios SQLAlchemy 2.0 parametrizados do prontuário clínico sintético (Fase F4)."""

from __future__ import annotations

from app.assistant.schemas.records import DEFAULT_PAGE_LIMIT, MAX_PAGE_LIMIT

MIN_PAGE_LIMIT = 1


def clamp_pagination(limit: int | None, offset: int | None) -> tuple[int, int]:
    """Garante `1 <= limit <= MAX_PAGE_LIMIT` e `offset >= 0` em todas as listagens."""
    resolved_limit = DEFAULT_PAGE_LIMIT if limit is None else limit
    safe_limit = max(MIN_PAGE_LIMIT, min(resolved_limit, MAX_PAGE_LIMIT))
    safe_offset = max(0, 0 if offset is None else offset)
    return safe_limit, safe_offset


from app.repositories.alert_repository import AlertRepository  # noqa: E402
from app.repositories.audit_repository import AuditRepository  # noqa: E402
from app.repositories.exam_repository import ExamRepository  # noqa: E402
from app.repositories.patient_repository import PatientRepository  # noqa: E402
from app.repositories.suggestion_repository import SuggestionRepository  # noqa: E402
from app.repositories.records_adapter import SqlPatientRecords  # noqa: E402

__all__ = [
    "AlertRepository",
    "AuditRepository",
    "ExamRepository",
    "PatientRepository",
    "SqlPatientRecords",
    "SuggestionRepository",
    "clamp_pagination",
]
