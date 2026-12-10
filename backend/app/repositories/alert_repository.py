"""
==================================================================================================
MÓDULO: app/repositories/alert_repository.py — Repositório de alertas clínicos (Fase F4)
==================================================================================================
Objetivo:
    Persistir alertas clínicos com idempotência por `alert_key` (incluindo duplicatas no mesmo
    lote) e listá-los de forma paginada com filtros por `patient_code` e `unresolved_only`.
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.assistant.schemas.records import DEFAULT_PAGE_LIMIT
from app.db.models import ClinicalAlert, Patient
from app.repositories import clamp_pagination


class AlertRepository:
    """Persistência idempotente e listagem paginada de alertas clínicos (P-045)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def create_many(self, alerts: Sequence[ClinicalAlert]) -> list[ClinicalAlert]:
        """Insere alertas ignorando chaves (`alert_key`) duplicadas no lote ou já persistidas."""
        if not alerts:
            return []

        deduped_by_key: dict[str, ClinicalAlert] = {}
        for alert in alerts:
            if alert.alert_key not in deduped_by_key:
                deduped_by_key[alert.alert_key] = alert

        existing_keys = set(
            self._session.scalars(
                select(ClinicalAlert.alert_key).where(
                    ClinicalAlert.alert_key.in_(list(deduped_by_key.keys()))
                )
            ).all()
        )

        to_insert = [
            alert for key, alert in deduped_by_key.items() if key not in existing_keys
        ]
        if to_insert:
            self._session.add_all(to_insert)
            self._session.flush()
        return to_insert

    def list(
        self,
        limit: int = DEFAULT_PAGE_LIMIT,
        offset: int = 0,
        patient_code: str | None = None,
        unresolved_only: bool = False,
    ) -> tuple[list[ClinicalAlert], int]:
        """Lista alertas clínicos paginados com filtros opcionais por paciente e pendência."""
        safe_limit, safe_offset = clamp_pagination(limit, offset)

        count_stmt = select(func.count(ClinicalAlert.id)).select_from(ClinicalAlert)
        rows_stmt = select(ClinicalAlert)

        if patient_code is not None:
            count_stmt = count_stmt.join(Patient, ClinicalAlert.patient_id == Patient.id).where(
                Patient.patient_code == patient_code
            )
            rows_stmt = rows_stmt.join(Patient, ClinicalAlert.patient_id == Patient.id).where(
                Patient.patient_code == patient_code
            )

        if unresolved_only:
            count_stmt = count_stmt.where(ClinicalAlert.is_resolved.is_(False))
            rows_stmt = rows_stmt.where(ClinicalAlert.is_resolved.is_(False))

        total = int(self._session.scalar(count_stmt) or 0)
        if total == 0:
            return [], 0

        rows_stmt = (
            rows_stmt.order_by(ClinicalAlert.created_at.desc(), ClinicalAlert.id.asc())
            .limit(safe_limit)
            .offset(safe_offset)
        )
        rows = list(self._session.scalars(rows_stmt).all())
        return rows, total
