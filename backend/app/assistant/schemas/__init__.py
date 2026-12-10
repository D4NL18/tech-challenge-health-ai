"""Contratos de domínio do Assistente Médico (Fase 3)."""

from app.assistant.schemas.answer import (
    EDUCATIONAL_NOTICE_DEFAULT,
    AnswerIntent,
    AssistantAnswer,
    Citation,
    DraftAnswer,
)
from app.assistant.schemas.audit import (
    AuditEvent,
    AuditEventType,
    FallbackReason,
)
from app.assistant.schemas.guardrails import (
    GuardrailResult,
    RefusalReason,
)
from app.assistant.schemas.records import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    PATIENT_CODE_PATTERN,
    ActiveDiagnosis,
    ActiveMedication,
    AlertDraft,
    AlertSeverity,
    AuditEventRecord,
    CareSuggestionItem,
    ClinicalAlertItem,
    ExamStatus,
    Page,
    PatientSnapshot,
    PendingExam,
    RecentExamResult,
    SuggestionDecision,
    SuggestionDraft,
    SuggestionStatus,
)
from app.assistant.schemas.retrieval import (
    ProtocolSourceType,
    RetrievalConfidence,
    RetrievalResult,
    RetrievedChunk,
)

__all__ = [
    "DEFAULT_PAGE_LIMIT",
    "EDUCATIONAL_NOTICE_DEFAULT",
    "MAX_PAGE_LIMIT",
    "PATIENT_CODE_PATTERN",
    "ActiveDiagnosis",
    "ActiveMedication",
    "AlertDraft",
    "AlertSeverity",
    "AnswerIntent",
    "AssistantAnswer",
    "AuditEvent",
    "AuditEventRecord",
    "AuditEventType",
    "CareSuggestionItem",
    "Citation",
    "ClinicalAlertItem",
    "DraftAnswer",
    "ExamStatus",
    "FallbackReason",
    "GuardrailResult",
    "Page",
    "PatientSnapshot",
    "PendingExam",
    "ProtocolSourceType",
    "RecentExamResult",
    "RefusalReason",
    "RetrievalConfidence",
    "RetrievalResult",
    "RetrievedChunk",
    "SuggestionDecision",
    "SuggestionDraft",
    "SuggestionStatus",
]
