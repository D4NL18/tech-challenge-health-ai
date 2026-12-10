"""
==================================================================================================
MÓDULO: app/repositories/records_adapter.py — Adaptador SQL do PatientRecordsPort (Fase F4)
==================================================================================================
Objetivo:
    Implementar `SqlPatientRecords`, satisfazendo o protocolo `PatientRecordsPort` (ADR-003),
    como única ponte entre os repositórios SQLAlchemy 2.0 e o núcleo do assistente médico.

Governança (LGPD / Privacy by Design / P-043 / RIPD Seção 25):
    - Fail-closed (`data_origin == "synthetic"`): registros ausentes ou não sintéticos resultam
      em `PatientNotFound` (`AST-404`) (RIPD V2).
    - Minimização estrita (P-043 / RIPD V3): `PatientSnapshot` é montado explicitamente campo a
      campo com apenas os 8 campos permitidos; é proibido `model_validate` direto do ORM.
    - Sem SQL dinâmico/concatenado (RIPD V7) e sem vazamento de objetos ORM em logs (RIPD V6).
==================================================================================================
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date
from typing import Final, Literal, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.assistant.errors import (
    HTTP_NOT_FOUND,
    PATIENT_NOT_FOUND_CODE,
    AssistantDomainError,
    PatientNotFound,
)
from app.assistant.schemas.records import (
    DEFAULT_PAGE_LIMIT,
    ActiveDiagnosis,
    ActiveMedication,
    AlertDraft,
    AlertSeverity,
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
from app.db.models import CareSuggestion, ClinicalAlert, Diagnosis, Exam, Medication, Patient
from app.repositories import (
    AlertRepository,
    ExamRepository,
    PatientRepository,
    SuggestionRepository,
    clamp_pagination,
)

_SYNTHETIC_ORIGIN: Final[str] = "synthetic"
_NON_PENDING_STATUSES: Final[frozenset[ExamStatus]] = frozenset(
    {ExamStatus.COMPLETED, ExamStatus.CANCELLED}
)
_CRITICAL_RESULT_CATEGORIES: Final[frozenset[str]] = frozenset(
    {"CRITICAL", "CRITICO", "BIRADS_4", "BIRADS_5", "HIGH_RISK"}
)
_SexLiteral = Literal["F", "M", "O", "U"]


def _is_critical_exam(exam: Exam) -> bool:
    if exam.birads_category is not None and exam.birads_category >= 4:
        return True
    category = (exam.result_category or "").strip().upper()
    return category in _CRITICAL_RESULT_CATEGORIES


def _to_pending_exam(exam: Exam) -> PendingExam:
    return PendingExam(
        exam_id=str(exam.id),
        exam_type=exam.exam_type,
        status=ExamStatus(exam.status),
        requested_at=exam.requested_at,
        due_date=exam.due_date,
    )


def _to_recent_result(exam: Exam) -> RecentExamResult:
    if exam.completed_at is None or exam.result_summary is None:
        raise ValueError("Exame concluido sem completed_at ou result_summary.")
    return RecentExamResult(
        exam_id=str(exam.id),
        exam_type=exam.exam_type,
        performed_at=exam.completed_at,
        result_summary=exam.result_summary,
        birads_category=exam.birads_category,
        is_critical=_is_critical_exam(exam),
    )


def _to_active_diagnosis(diagnosis: Diagnosis) -> ActiveDiagnosis:
    return ActiveDiagnosis(
        diagnosis_id=str(diagnosis.id),
        icd10_code=diagnosis.icd10_code,
        description=diagnosis.description,
        diagnosed_at=diagnosis.diagnosed_at,
    )


def _to_active_medication(medication: Medication) -> ActiveMedication:
    return ActiveMedication(
        medication_id=str(medication.id),
        drug_name=medication.drug_name,
        dosage=medication.dosage,
        frequency=medication.frequency,
        started_at=medication.started_at,
    )


def _pending_exam_sort_key(exam: Exam) -> tuple[bool, date, date, str]:
    return (
        exam.due_date is None,
        exam.due_date if exam.due_date is not None else date.max,
        exam.requested_at,
        str(exam.id),
    )


def _recent_result_sort_key(exam: Exam) -> tuple[date, str]:
    return (
        exam.completed_at if exam.completed_at is not None else date.min,
        str(exam.id),
    )


class SqlPatientRecords:
    """Adaptador SQLAlchemy 2.0 que implementa `PatientRecordsPort` com minimização (P-043)."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._patients = PatientRepository(session)
        self._exams = ExamRepository(session)
        self._suggestions = SuggestionRepository(session)
        self._alerts = AlertRepository(session)

    def _require_synthetic_patient_id(self, patient_code: str) -> uuid.UUID:
        """Resolve o `patient_id` apenas se a paciente existir e for sintética (fail-closed)."""
        if not patient_code:
            raise PatientNotFound(patient_code)

        stmt = select(Patient.id, Patient.data_origin).where(Patient.patient_code == patient_code)
        row = self._session.execute(stmt).one_or_none()
        if row is None or row.data_origin != _SYNTHETIC_ORIGIN:
            raise PatientNotFound(patient_code)
        return row.id

    def get_snapshot(self, patient_code: str) -> PatientSnapshot:
        """Retorna snapshot estritamente minimizado (8 campos, P-043) ou levanta `PatientNotFound`."""
        patient = self._patients.get_with_clinical_data(patient_code)
        if patient is None or patient.data_origin != _SYNTHETIC_ORIGIN:
            raise PatientNotFound(patient_code)

        active_diagnoses = [
            _to_active_diagnosis(diagnosis)
            for diagnosis in sorted(
                (d for d in patient.diagnoses if d.is_active),
                key=lambda item: (item.diagnosed_at, str(item.id)),
                reverse=True,
            )
        ]

        active_medications = [
            _to_active_medication(medication)
            for medication in sorted(
                (m for m in patient.medications if m.is_active),
                key=lambda item: (item.started_at, str(item.id)),
                reverse=True,
            )
        ]

        pending_exams = [
            _to_pending_exam(exam)
            for exam in sorted(
                (e for e in patient.exams if ExamStatus(e.status) not in _NON_PENDING_STATUSES),
                key=_pending_exam_sort_key,
            )[:DEFAULT_PAGE_LIMIT]
        ]

        recent_results = [
            _to_recent_result(exam)
            for exam in sorted(
                (
                    e
                    for e in patient.exams
                    if ExamStatus(e.status) == ExamStatus.COMPLETED
                    and e.completed_at is not None
                    and bool(e.result_summary)
                ),
                key=_recent_result_sort_key,
                reverse=True,
            )[:DEFAULT_PAGE_LIMIT]
        ]

        return PatientSnapshot(
            patient_code=patient.patient_code,
            birth_year=patient.birth_year,
            sex=cast(_SexLiteral, patient.sex),
            active_diagnoses=active_diagnoses,
            pending_exams=pending_exams,
            recent_results=recent_results,
            active_medications=active_medications,
            risk_flags=list(patient.risk_flags or []),
        )

    def list_pending_exams(
        self,
        patient_code: str,
        limit: int = DEFAULT_PAGE_LIMIT,
        offset: int = 0,
    ) -> Page[PendingExam]:
        """Lista exames pendentes paginados da paciente ou levanta `PatientNotFound` (AST-404)."""
        self._require_synthetic_patient_id(patient_code)
        safe_limit, safe_offset = clamp_pagination(limit, offset)
        rows, total = self._exams.list_pending(
            patient_code,
            limit=safe_limit,
            offset=safe_offset,
        )
        return Page[PendingExam](
            items=[_to_pending_exam(exam) for exam in rows],
            total=total,
            limit=safe_limit,
            offset=safe_offset,
        )

    def save_suggestion(self, draft: SuggestionDraft, thread_id: str) -> str:
        """Persiste sugestão em `PENDENTE_VALIDACAO_MEDICA` (P-040) e retorna seu id."""
        patient_id = self._require_synthetic_patient_id(draft.patient_code)
        suggestion = self._suggestions.create(
            patient_id=patient_id,
            thread_id=thread_id,
            suggestion_text=draft.content,
            citations=draft.citations,
            model_used=draft.model_id,
            trace_id=draft.trace_id,
        )
        return str(suggestion.id)

    def set_suggestion_status(self, decision: SuggestionDecision) -> CareSuggestionItem:
        """Atualiza status da sugestão após decisão médica identificada (P-040, P-046)."""
        try:
            suggestion_uuid = uuid.UUID(decision.suggestion_id)
        except (ValueError, TypeError) as exc:
            raise AssistantDomainError(
                PATIENT_NOT_FOUND_CODE,
                HTTP_NOT_FOUND,
                "Sugestão clínica não encontrada.",
            ) from exc

        # Se já houver uma instância antiga em memória no Identity Map da sessão, desanexa-a
        # antes do update para preservar snapshots prévios mantidos por chamadores e garantir
        # leitura limpa do registro atual antes da transição de status.
        cached_instance = self._session.identity_map.get((CareSuggestion, (suggestion_uuid,), None))
        if cached_instance is not None:
            self._session.expunge(cached_instance)

        updated = self._suggestions.set_status(
            suggestion_uuid,
            status=decision.status,
            reviewed_by=decision.reviewed_by,
            review_comment=decision.comment,
        )
        if updated is None:
            raise AssistantDomainError(
                PATIENT_NOT_FOUND_CODE,
                HTTP_NOT_FOUND,
                "Sugestão clínica não encontrada.",
            )

        patient_code = self._session.scalar(
            select(Patient.patient_code).where(Patient.id == updated.patient_id)
        )
        if patient_code is None:
            raise PatientNotFound()

        return CareSuggestionItem(
            suggestion_id=str(updated.id),
            patient_code=patient_code,
            thread_id=updated.thread_id,
            content=updated.suggestion_text,
            status=SuggestionStatus(updated.status),
            requires_human_validation=bool(updated.requires_human_validation),
            citations=list(updated.citations or []),
            reviewed_by=updated.reviewed_by,
            review_comment=updated.review_comment,
            created_at=updated.created_at,
            reviewed_at=updated.reviewed_at,
        )

    def create_alerts(self, drafts: Sequence[AlertDraft]) -> list[str]:
        """Persiste um lote de alertas clínicos com `alert_key` determinístico (P-045)."""
        if not drafts:
            return []

        distinct_codes = list(dict.fromkeys(draft.patient_code for draft in drafts))
        stmt = select(Patient.patient_code, Patient.id, Patient.data_origin).where(
            Patient.patient_code.in_(distinct_codes)
        )
        patients_by_code = {
            row.patient_code: (row.id, row.data_origin)
            for row in self._session.execute(stmt).all()
        }

        alert_models: list[ClinicalAlert] = []
        for draft in drafts:
            patient_entry = patients_by_code.get(draft.patient_code)
            if patient_entry is None or patient_entry[1] != _SYNTHETIC_ORIGIN:
                raise PatientNotFound(draft.patient_code)

            alert_key = f"{draft.patient_code}:{draft.rule_code}:{draft.thread_id or 'global'}"
            alert_models.append(
                ClinicalAlert(
                    patient_id=patient_entry[0],
                    thread_id=draft.thread_id,
                    alert_key=alert_key,
                    rule_code=draft.rule_code,
                    title=draft.title,
                    severity=draft.severity,
                    description=draft.description,
                )
            )

        created = self._alerts.create_many(alert_models)
        return [str(alert.id) for alert in created]

    def list_alerts(
        self,
        limit: int = DEFAULT_PAGE_LIMIT,
        offset: int = 0,
        patient_code: str | None = None,
        unresolved_only: bool = False,
    ) -> Page[ClinicalAlertItem]:
        """Lista alertas clínicos paginados com filtros opcionais por paciente e pendência."""
        safe_limit, safe_offset = clamp_pagination(limit, offset)
        rows, total = self._alerts.list(
            limit=safe_limit,
            offset=safe_offset,
            patient_code=patient_code,
            unresolved_only=unresolved_only,
        )

        patient_ids = list({alert.patient_id for alert in rows})
        code_by_id: dict[uuid.UUID, str] = {}
        if patient_ids:
            stmt = select(Patient.id, Patient.patient_code).where(Patient.id.in_(patient_ids))
            code_by_id = {row.id: row.patient_code for row in self._session.execute(stmt).all()}

        items = [
            ClinicalAlertItem(
                alert_id=str(alert.id),
                patient_code=code_by_id[alert.patient_id],
                severity=AlertSeverity(alert.severity),
                rule_code=alert.rule_code,
                title=alert.title,
                description=alert.description,
                resolved=bool(alert.is_resolved),
                created_at=alert.created_at,
                resolved_at=alert.resolved_at,
                thread_id=alert.thread_id,
            )
            for alert in rows
        ]
        return Page[ClinicalAlertItem](
            items=items,
            total=total,
            limit=safe_limit,
            offset=safe_offset,
        )
