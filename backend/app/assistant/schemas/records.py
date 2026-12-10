"""
==================================================================================================
MÓDULO: app/assistant/schemas/records.py — Schemas de domínio do prontuário minimizado (F4)
==================================================================================================
Objetivo:
    Contratos imutáveis (Pydantic v2) trocados entre o núcleo do assistente e a camada de
    persistência através de `PatientRecordsPort` (ADR-003).

Regras aplicadas:
    - P-043 (Minimização): `PatientSnapshot` expõe apenas dados clínicos estritamente necessários
      e pseudonimizados (`patient_code` no formato `^PAC-\\d{3,}$`). `extra="forbid"` impede que
      campos diretos (nome, CPF, CNS, e-mail, telefone, endereço) atravessem o contrato.
    - P-040 (Validação humana): toda `SuggestionDraft` nasce com `requires_human_validation=True`
      e toda `SuggestionDecision` exige `reviewed_by` (identificador funcional `actor_id`).
    - P-044 (Auditoria): `AuditEventRecord` registra `trace_id`, `actor_id` e `actor_role`.
==================================================================================================
"""

from __future__ import annotations

import re
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Final, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

PATIENT_CODE_PATTERN: Final[re.Pattern[str]] = re.compile(r"^PAC-\d{3,}$")
DEFAULT_PAGE_LIMIT: Final[int] = 20
MAX_PAGE_LIMIT: Final[int] = 100

T = TypeVar("T")

_DOMAIN_MODEL_CONFIG: Final[ConfigDict] = ConfigDict(
    frozen=True,
    extra="forbid",
    hide_input_in_errors=True,
)


def _validate_patient_code(value: str) -> str:
    if not PATIENT_CODE_PATTERN.fullmatch(value):
        raise ValueError("patient_code fora do formato esperado (^PAC-\\d{3,}$)")
    return value


class ExamStatus(StrEnum):
    """Estados possíveis de um exame no prontuário sintético."""

    PENDING = "PENDING"
    SCHEDULED = "SCHEDULED"
    OVERDUE = "OVERDUE"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class SuggestionStatus(StrEnum):
    """Ciclo de vida de uma sugestão clínica (P-040)."""

    PENDENTE_VALIDACAO_MEDICA = "PENDENTE_VALIDACAO_MEDICA"
    APROVADA = "APROVADA"
    REJEITADA = "REJEITADA"


class AlertSeverity(StrEnum):
    """Níveis de severidade dos alertas clínicos (P-045)."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class PendingExam(BaseModel):
    """Exame pendente de realização ou resultado."""

    model_config = _DOMAIN_MODEL_CONFIG

    exam_id: str = Field(min_length=1)
    exam_type: str = Field(min_length=1)
    status: ExamStatus = ExamStatus.PENDING
    requested_at: date
    due_date: date | None = None


class RecentExamResult(BaseModel):
    """Resumo estruturado de resultado recente de exame."""

    model_config = _DOMAIN_MODEL_CONFIG

    exam_id: str = Field(min_length=1)
    exam_type: str = Field(min_length=1)
    performed_at: date
    result_summary: str = Field(min_length=1)
    birads_category: int | None = Field(default=None, ge=0, le=6)
    is_critical: bool = False


class ActiveDiagnosis(BaseModel):
    """Diagnóstico ativo vinculado à paciente."""

    model_config = _DOMAIN_MODEL_CONFIG

    diagnosis_id: str = Field(min_length=1)
    icd10_code: str = Field(min_length=1)
    description: str = Field(min_length=1)
    diagnosed_at: date


class ActiveMedication(BaseModel):
    """Medicação em uso ativo pela paciente."""

    model_config = _DOMAIN_MODEL_CONFIG

    medication_id: str = Field(min_length=1)
    drug_name: str = Field(min_length=1)
    dosage: str = Field(min_length=1)
    frequency: str = Field(min_length=1)
    started_at: date


class PatientSnapshot(BaseModel):
    """
    Visão estritamente minimizada do prontuário (P-043 / ADR-003).
    Proibido conter nome, CPF, CNS, telefone, e-mail, endereço ou data completa de nascimento.
    """

    model_config = _DOMAIN_MODEL_CONFIG

    patient_code: str
    birth_year: int = Field(ge=1900, le=2100)
    sex: Literal["F", "M", "O", "U"]
    active_diagnoses: list[ActiveDiagnosis] = Field(default_factory=list)
    pending_exams: list[PendingExam] = Field(default_factory=list)
    recent_results: list[RecentExamResult] = Field(default_factory=list)
    active_medications: list[ActiveMedication] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)

    @field_validator("patient_code")
    @classmethod
    def check_patient_code(cls, value: str) -> str:
        return _validate_patient_code(value)


class AlertDraft(BaseModel):
    """Rascunho de alerta clínico a ser persistido (P-045)."""

    model_config = _DOMAIN_MODEL_CONFIG

    patient_code: str
    severity: AlertSeverity
    rule_code: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    thread_id: str | None = None

    @field_validator("patient_code")
    @classmethod
    def check_patient_code(cls, value: str) -> str:
        return _validate_patient_code(value)


class ClinicalAlertItem(BaseModel):
    """Alerta clínico persistido e retornado em listagens paginadas."""

    model_config = _DOMAIN_MODEL_CONFIG

    alert_id: str = Field(min_length=1)
    patient_code: str
    severity: AlertSeverity
    rule_code: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    resolved: bool = False
    created_at: datetime
    resolved_at: datetime | None = None
    thread_id: str | None = None

    @field_validator("patient_code")
    @classmethod
    def check_patient_code(cls, value: str) -> str:
        return _validate_patient_code(value)


class SuggestionDraft(BaseModel):
    """Rascunho de sugestão terapêutica (nasce sempre PENDENTE_VALIDACAO_MEDICA, P-040)."""

    model_config = _DOMAIN_MODEL_CONFIG

    patient_code: str
    content: str = Field(min_length=1)
    citations: list[str] = Field(default_factory=list)
    requires_human_validation: Literal[True] = True
    model_id: str | None = None
    trace_id: str | None = None

    @field_validator("patient_code")
    @classmethod
    def check_patient_code(cls, value: str) -> str:
        return _validate_patient_code(value)


class SuggestionDecision(BaseModel):
    """Decisão médica registrada sobre uma sugestão pendente (P-040, P-046)."""

    model_config = _DOMAIN_MODEL_CONFIG

    suggestion_id: str = Field(min_length=1)
    status: Literal[SuggestionStatus.APROVADA, SuggestionStatus.REJEITADA]
    reviewed_by: str = Field(min_length=1)
    comment: str | None = None


class CareSuggestionItem(BaseModel):
    """Sugestão de conduta persistida no prontuário."""

    model_config = _DOMAIN_MODEL_CONFIG

    suggestion_id: str = Field(min_length=1)
    patient_code: str
    thread_id: str = Field(min_length=1)
    content: str = Field(min_length=1)
    status: SuggestionStatus = SuggestionStatus.PENDENTE_VALIDACAO_MEDICA
    requires_human_validation: bool = True
    citations: list[str] = Field(default_factory=list)
    reviewed_by: str | None = None
    review_comment: str | None = None
    created_at: datetime
    reviewed_at: datetime | None = None

    @field_validator("patient_code")
    @classmethod
    def check_patient_code(cls, value: str) -> str:
        return _validate_patient_code(value)


class Page(BaseModel, Generic[T]):
    """Envelope genérico de paginação retornado pelo port."""

    model_config = _DOMAIN_MODEL_CONFIG

    items: list[T]
    total: int = Field(ge=0)
    limit: int = Field(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT)
    offset: int = Field(default=0, ge=0)


class AuditEventRecord(BaseModel):
    """Registro append-only da trilha de auditoria (P-044, sem PII no payload)."""

    model_config = _DOMAIN_MODEL_CONFIG

    event_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    actor_id: str = Field(min_length=1)
    actor_role: Literal["MEDICO", "ADMIN", "SYSTEM"]
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
