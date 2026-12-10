"""
==================================================================================================
MÓDULO: app/repositories/audit_repository.py — Repositório append-only de auditoria (Fase F4)
==================================================================================================
Objetivo:
    Registrar e consultar eventos de auditoria em `audit_events` (P-044).
    Estritamente append-only: não expõe métodos `update`, `delete` ou `remove`.
==================================================================================================
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.assistant.schemas.records import DEFAULT_PAGE_LIMIT
from app.db.models import AuditEventRow
from app.repositories import clamp_pagination


class AuditRepository:
    """Persistência estritamente append-only da trilha de auditoria (P-044)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def append(
        self,
        *,
        trace_id: str,
        event_type: str,
        actor_id: str,
        actor_role: str,
        patient_code: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> AuditEventRow:
        """Anexa um novo evento imutável de auditoria."""
        row = AuditEventRow(
            trace_id=trace_id,
            event_type=event_type,
            actor_id=actor_id,
            actor_role=actor_role,
            patient_code=patient_code,
            payload=dict(payload) if payload is not None else {},
        )
        self._session.add(row)
        self._session.flush()
        return row

    def list(
        self,
        trace_id: str | None = None,
        limit: int = DEFAULT_PAGE_LIMIT,
        offset: int = 0,
    ) -> tuple[list[AuditEventRow], int]:
        """Lista eventos de auditoria paginados, filtrando opcionalmente por `trace_id`."""
        safe_limit, safe_offset = clamp_pagination(limit, offset)

        count_stmt = select(func.count(AuditEventRow.id))
        rows_stmt = select(AuditEventRow)

        if trace_id is not None:
            count_stmt = count_stmt.where(AuditEventRow.trace_id == trace_id)
            rows_stmt = rows_stmt.where(AuditEventRow.trace_id == trace_id)

        total = int(self._session.scalar(count_stmt) or 0)
        if total == 0:
            return [], 0

        rows_stmt = (
            rows_stmt.order_by(AuditEventRow.created_at.asc(), AuditEventRow.id.asc())
            .limit(safe_limit)
            .offset(safe_offset)
        )
        rows = list(self._session.scalars(rows_stmt).all())
        return rows, total
