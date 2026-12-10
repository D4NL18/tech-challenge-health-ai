"""Camada de persistência relacional do prontuário clínico sintético (Fase F4)."""

from app.db.models import (
    AlertSeverity,
    AuditEventRow,
    Base,
    CareSuggestion,
    ClinicalAlert,
    Diagnosis,
    Encounter,
    Exam,
    ExamStatus,
    Medication,
    Patient,
    SuggestionStatus,
)
from app.db.session import (
    SessionFactory,
    build_engine,
    create_session_factory,
    init_records_db,
    session_scope,
)

__all__ = [
    "AlertSeverity",
    "AuditEventRow",
    "Base",
    "CareSuggestion",
    "ClinicalAlert",
    "Diagnosis",
    "Encounter",
    "Exam",
    "ExamStatus",
    "Medication",
    "Patient",
    "SessionFactory",
    "SuggestionStatus",
    "build_engine",
    "create_session_factory",
    "init_records_db",
    "session_scope",
]
