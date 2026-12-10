"""
==================================================================================================
MÓDULO: app/assistant/audit/logger.py — AuditLogger e Sinks de Auditoria (Fase F5, P-044, P-057)
==================================================================================================
Objetivo:
    Centralizar o registro de eventos imutáveis de auditoria (`AuditEvent`) sempre filtrados pela
    allowlist fail-closed (`mask_payload`) e correlacionados ao `trace_id` corrente.

Componentes:
    - `JsonLogAuditSink`: emite o evento sanitizado em JSON estruturado via `logging`.
    - `DbAuditSink`: persiste o evento em `audit_events` via `AuditRepository` (append-only).
    - `AuditLogger`: sanitiza o payload, monta `AuditEvent` e despacha aos sinks configurados.
==================================================================================================
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy.orm import Session, sessionmaker

from app.assistant.audit.pii_masker import mask_payload
from app.assistant.ports import AuditSinkPort
from app.assistant.schemas.audit import AuditEvent, AuditEventType
from app.core.trace import current_trace_id, new_trace_id
from app.repositories.audit_repository import AuditRepository

SessionOrFactory = Session | sessionmaker[Session] | Callable[[], Session]


class JsonLogAuditSink:
    """Sink de auditoria que emite eventos sanitizados via logger JSON estruturado."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self._logger = logger or logging.getLogger("app.assistant.audit")

    def emit(self, event: AuditEvent) -> None:
        """Registra o `AuditEvent` em JSON após reforço fail-closed do payload."""
        safe_event = event.model_copy(update={"payload": mask_payload(event.payload)})
        self._logger.info(safe_event.model_dump_json())


class DbAuditSink:
    """Sink append-only que persiste `AuditEvent` em `audit_events` via `AuditRepository`."""

    def __init__(self, session_or_factory: SessionOrFactory) -> None:
        self._session_or_factory = session_or_factory

    def emit(self, event: AuditEvent) -> None:
        """Persiste o evento sanitizado usando sessão fornecida ou factory de sessões."""
        safe_payload = mask_payload(event.payload)
        if isinstance(self._session_or_factory, Session):
            self._append(self._session_or_factory, event, safe_payload)
            return

        with self._session_or_factory() as session:
            self._append(session, event, safe_payload)
            session.commit()

    @staticmethod
    def _append(session: Session, event: AuditEvent, safe_payload: dict[str, Any]) -> None:
        AuditRepository(session).append(
            trace_id=event.trace_id,
            event_type=event.event_type.value,
            actor_id=event.actor_id,
            actor_role=event.actor_role,
            patient_code=event.patient_code,
            payload=safe_payload,
        )


class AuditLogger:
    """Orquestrador de emissão de eventos de auditoria com sanitização obrigatória (P-044)."""

    def __init__(self, sinks: Sequence[AuditSinkPort] = ()) -> None:
        self._sinks: tuple[AuditSinkPort, ...] = tuple(sinks)

    def record(
        self,
        event_type: AuditEventType | str,
        actor_id: str = "system",
        payload: Mapping[str, Any] | None = None,
        *,
        actor_role: Literal["MEDICO", "ADMIN", "SYSTEM"] = "SYSTEM",
        patient_code: str | None = None,
        model: str | None = None,
        latency_ms: float | None = None,
        trace_id: str | None = None,
    ) -> AuditEvent:
        """Monta um `AuditEvent` sanitizado com o `trace_id` atual e despacha para todos os sinks."""
        resolved_trace_id = trace_id or current_trace_id() or new_trace_id()
        resolved_event_type = (
            event_type if isinstance(event_type, AuditEventType) else AuditEventType(event_type)
        )
        sanitized_payload = mask_payload(payload) if payload is not None else {}

        event = AuditEvent(
            trace_id=resolved_trace_id,
            event_type=resolved_event_type,
            actor_id=actor_id,
            actor_role=actor_role,
            patient_code=patient_code,
            payload=sanitized_payload,
            model=model,
            latency_ms=latency_ms,
            created_at=datetime.now(timezone.utc),
        )

        for sink in self._sinks:
            sink.emit(event)

        return event
