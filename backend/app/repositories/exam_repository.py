"""
==================================================================================================
MÓDULO: app/repositories/exam_repository.py — Repositório paginado de exames (Fase F4)
==================================================================================================
Objetivo:
    Listar exames pendentes por paciente e exames em atraso (SLA clínico) com paginação
    obrigatória (`1 <= limit <= 100`) e consultas 100% parametrizadas.
==================================================================================================
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.assistant.schemas.records import DEFAULT_PAGE_LIMIT, ExamStatus
from app.db.models import Exam, Patient
from app.repositories import clamp_pagination

ACTIVE_PENDING_STATUSES: tuple[ExamStatus, ...] = (
    ExamStatus.PENDING,
    ExamStatus.SCHEDULED,
    ExamStatus.OVERDUE,
)


class ExamRepository:
    """Consultas paginadas e parametrizadas sobre exames do prontuário."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def list_pending(
        self,
        patient_code: str,
        limit: int = DEFAULT_PAGE_LIMIT,
        offset: int = 0,
    ) -> tuple[list[Exam], int]:
        """Lista exames ainda não concluídos/cancelados de uma paciente com total paginado."""
        if not patient_code:
            return [], 0

        safe_limit, safe_offset = clamp_pagination(limit, offset)
        filters = (
            Patient.patient_code == patient_code,
            Exam.status.in_(ACTIVE_PENDING_STATUSES),
        )

        count_stmt = (
            select(func.count(Exam.id))
            .select_from(Exam)
            .join(Patient, Exam.patient_id == Patient.id)
            .where(*filters)
        )
        total = int(self._session.scalar(count_stmt) or 0)
        if total == 0:
            return [], 0

        rows_stmt = (
            select(Exam)
            .join(Patient, Exam.patient_id == Patient.id)
            .where(*filters)
            .order_by(Exam.due_date.asc().nulls_last(), Exam.requested_at.asc(), Exam.id.asc())
            .limit(safe_limit)
            .offset(safe_offset)
        )
        rows = list(self._session.scalars(rows_stmt).all())
        return rows, total

    def list_overdue(
        self,
        reference_date: date,
        sla_days: int = 30,
        limit: int = DEFAULT_PAGE_LIMIT,
        offset: int = 0,
    ) -> tuple[list[Exam], int]:
        """Lista exames pendentes que ultrapassaram `due_date` ou o `sla_days` na `reference_date`."""
        safe_limit, safe_offset = clamp_pagination(limit, offset)
        sla_cutoff = reference_date - timedelta(days=max(sla_days, 0))

        overdue_filter = and_(
            Exam.status.in_(ACTIVE_PENDING_STATUSES),
            or_(
                Exam.status == ExamStatus.OVERDUE,
                and_(Exam.due_date.is_not(None), Exam.due_date < reference_date),
                and_(Exam.due_date.is_(None), Exam.requested_at <= sla_cutoff),
            ),
        )

        count_stmt = select(func.count(Exam.id)).where(overdue_filter)
        total = int(self._session.scalar(count_stmt) or 0)
        if total == 0:
            return [], 0

        rows_stmt = (
            select(Exam)
            .where(overdue_filter)
            .order_by(Exam.due_date.asc().nulls_last(), Exam.requested_at.asc(), Exam.id.asc())
            .limit(safe_limit)
            .offset(safe_offset)
        )
        rows = list(self._session.scalars(rows_stmt).all())
        return rows, total
