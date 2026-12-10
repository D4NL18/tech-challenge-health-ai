"""
==================================================================================================
MÓDULO: app/db/models.py — Modelos ORM SQLAlchemy 2.0 do Prontuário Sintético (Fase F4)
==================================================================================================
Objetivo:
    Declarar as 8 tabelas relacionais do prontuário clínico sintético e trilha de auditoria:
    `patients`, `encounters`, `exams`, `diagnoses`, `medications`, `care_suggestions`,
    `clinical_alerts` e `audit_events` (append-only, sem `updated_at`).

Governança (LGPD / Privacy by Design / P-043):
    - Apenas dados sintéticos (`patients.data_origin = 'synthetic'` via CHECK constraint).
    - Proibição estrita de colunas de PII direta (`name`, `full_name`, `cpf`, `cns`, `rg`,
      `email`, `phone`, `address`, `birth_date`).
    - Compatibilidade dupla: PostgreSQL (Supabase/Docker) e SQLite em memória (testes unitários).
==================================================================================================
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.assistant.schemas.records import AlertSeverity, ExamStatus, SuggestionStatus

JSONB_COMPAT = JSON().with_variant(JSONB(), "postgresql")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Base declarativa SQLAlchemy 2.0 para o módulo de prontuários."""


class Patient(Base):
    """Paciente pseudonimizada do prontuário sintético (sem PII direta — P-043)."""

    __tablename__ = "patients"
    __table_args__ = (
        CheckConstraint("data_origin = 'synthetic'", name="ck_patients_data_origin_synthetic"),
        CheckConstraint("birth_year >= 1900 AND birth_year <= 2100", name="ck_patients_birth_year_range"),
        CheckConstraint("sex IN ('F', 'M', 'O', 'U')", name="ck_patients_sex_allowed"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    birth_year: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    sex: Mapped[str] = mapped_column(String(8), nullable=False)
    data_origin: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="synthetic",
        server_default="synthetic",
    )
    risk_flags: Mapped[list[str]] = mapped_column(JSONB_COMPAT, nullable=False, default=list)
    scenario_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    encounters: Mapped[list[Encounter]] = relationship(back_populates="patient")
    exams: Mapped[list[Exam]] = relationship(back_populates="patient")
    diagnoses: Mapped[list[Diagnosis]] = relationship(back_populates="patient")
    medications: Mapped[list[Medication]] = relationship(back_populates="patient")
    care_suggestions: Mapped[list[CareSuggestion]] = relationship(back_populates="patient")
    clinical_alerts: Mapped[list[ClinicalAlert]] = relationship(back_populates="patient")


class Encounter(Base):
    """Atendimento clínico vinculado à paciente sintética."""

    __tablename__ = "encounters"
    __table_args__ = (
        Index("ix_encounters_patient_id", "patient_id"),
        Index("ix_encounters_patient_occurred_at", "patient_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="RESTRICT"),
        nullable=False,
    )
    encounter_type: Mapped[str] = mapped_column(String(64), nullable=False)
    department: Mapped[str] = mapped_column(String(80), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    chief_complaint: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    patient: Mapped[Patient] = relationship(back_populates="encounters")


class Exam(Base):
    """Exame clínico solicitado ou realizado para a paciente."""

    __tablename__ = "exams"
    __table_args__ = (
        Index("ix_exams_patient_id", "patient_id"),
        Index("ix_exams_encounter_id", "encounter_id"),
        Index("ix_exams_patient_status", "patient_id", "status"),
        Index("ix_exams_status_due_date", "status", "due_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="RESTRICT"),
        nullable=False,
    )
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("encounters.id", ondelete="SET NULL"),
        nullable=True,
    )
    exam_type: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[ExamStatus] = mapped_column(
        SAEnum(ExamStatus, name="exam_status", native_enum=False, length=24),
        nullable=False,
        default=ExamStatus.PENDING,
    )
    requested_at: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    completed_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    result_category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    birads_category: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    result_summary: Mapped[str | None] = mapped_column(String(500), nullable=True)
    has_conduct: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    patient: Mapped[Patient] = relationship(back_populates="exams")


class Diagnosis(Base):
    """Diagnóstico clínico (CID-10) associado à paciente."""

    __tablename__ = "diagnoses"
    __table_args__ = (
        Index("ix_diagnoses_patient_id", "patient_id"),
        Index("ix_diagnoses_encounter_id", "encounter_id"),
        Index("ix_diagnoses_patient_active", "patient_id", "is_active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="RESTRICT"),
        nullable=False,
    )
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("encounters.id", ondelete="SET NULL"),
        nullable=True,
    )
    icd10_code: Mapped[str] = mapped_column(String(16), nullable=False)
    description: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    diagnosed_at: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    patient: Mapped[Patient] = relationship(back_populates="diagnoses")


class Medication(Base):
    """Medicação prescrita ou em uso pela paciente."""

    __tablename__ = "medications"
    __table_args__ = (
        Index("ix_medications_patient_id", "patient_id"),
        Index("ix_medications_encounter_id", "encounter_id"),
        Index("ix_medications_patient_active", "patient_id", "is_active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="RESTRICT"),
        nullable=False,
    )
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("encounters.id", ondelete="SET NULL"),
        nullable=True,
    )
    drug_name: Mapped[str] = mapped_column(String(120), nullable=False)
    dosage: Mapped[str] = mapped_column(String(80), nullable=False)
    frequency: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
        default="1x/dia",
        server_default="1x/dia",
    )
    route: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="ORAL",
        server_default="ORAL",
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    started_at: Mapped[date] = mapped_column(Date, nullable=False)
    ended_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    patient: Mapped[Patient] = relationship(back_populates="medications")


class CareSuggestion(Base):
    """Sugestão terapêutica gerada pelo assistente sob Validação Humana obrigatória (P-040)."""

    __tablename__ = "care_suggestions"
    __table_args__ = (
        CheckConstraint(
            "requires_human_validation = TRUE",
            name="ck_care_suggestions_requires_human_validation",
        ),
        Index("ix_care_suggestions_patient_id", "patient_id"),
        Index("ix_care_suggestions_patient_status", "patient_id", "status"),
        Index("ix_care_suggestions_trace_id", "trace_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="RESTRICT"),
        nullable=False,
    )
    thread_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[SuggestionStatus] = mapped_column(
        SAEnum(SuggestionStatus, name="suggestion_status", native_enum=False, length=32),
        nullable=False,
        default=SuggestionStatus.PENDENTE_VALIDACAO_MEDICA,
    )
    suggestion_text: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[list[str]] = mapped_column(JSONB_COMPAT, nullable=False, default=list)
    model_used: Mapped[str | None] = mapped_column(String(100), nullable=True)
    requires_human_validation: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_comment: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    patient: Mapped[Patient] = relationship(back_populates="care_suggestions")


class ClinicalAlert(Base):
    """Alerta clínico persistido com idempotência por `alert_key` (P-045)."""

    __tablename__ = "clinical_alerts"
    __table_args__ = (
        Index("ix_clinical_alerts_patient_id", "patient_id"),
        Index("ix_clinical_alerts_exam_id", "exam_id"),
        Index("ix_clinical_alerts_suggestion_id", "suggestion_id"),
        Index("ix_clinical_alerts_severity_created_at", "severity", "created_at"),
        Index("ix_clinical_alerts_resolved_created_at", "is_resolved", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("patients.id", ondelete="RESTRICT"),
        nullable=False,
    )
    exam_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("exams.id", ondelete="SET NULL"),
        nullable=True,
    )
    suggestion_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("care_suggestions.id", ondelete="SET NULL"),
        nullable=True,
    )
    thread_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    alert_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    rule_code: Mapped[str] = mapped_column(String(50), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    severity: Mapped[AlertSeverity] = mapped_column(
        SAEnum(AlertSeverity, name="alert_severity", native_enum=False, length=16),
        nullable=False,
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    is_resolved: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    resolved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    patient: Mapped[Patient] = relationship(back_populates="clinical_alerts")


class AuditEventRow(Base):
    """Trilha de auditoria estritamente append-only (sem `updated_at` — P-044)."""

    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint(
            "actor_role IN ('MEDICO', 'ADMIN', 'SYSTEM')",
            name="ck_audit_events_actor_role",
        ),
        Index("ix_audit_events_trace_created_at", "trace_id", "created_at"),
        Index("ix_audit_events_type_created_at", "event_type", "created_at"),
        Index("ix_audit_events_patient_code", "patient_code"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(20), nullable=False)
    patient_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB_COMPAT, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
