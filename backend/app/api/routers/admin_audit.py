"""
==================================================================================================
MÓDULO: app/api/routers/admin_audit.py — Trilha de Auditoria Paginada para Admin (F9 9.5)
==================================================================================================
Objetivo:
    Expor `GET /api/admin/audit-events` exclusivamente para `Role.ADMIN`, com paginação e filtro
    por `trace_id`, retornando apenas metadados técnicos (zero PII / zero texto bruto).
==================================================================================================
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from app.api.envelope import paginated
from app.assistant.errors import AssistantUnavailableError
from app.core.security import AuthUser, Role, require_role

router = APIRouter(prefix="/api/admin", tags=["Admin Audit"])


def _get_audit_repository(request: Request) -> Any:
    repo = getattr(request.app.state, "audit_repository", None)
    if repo is None:
        raise AssistantUnavailableError("Repositório de auditoria ainda não inicializado.")
    return repo


def _serialize_audit_row(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        return {
            "event_id": str(row.get("event_id", row.get("id", ""))),
            "trace_id": str(row.get("trace_id", "")),
            "event_type": str(row.get("event_type", "")),
            "actor_id": str(row.get("actor_id", "")),
            "actor_role": str(row.get("actor_role", "SYSTEM")),
            "payload": dict(row.get("payload") or {}),
            "created_at": (
                row["created_at"].isoformat()
                if isinstance(row.get("created_at"), datetime)
                else str(row.get("created_at", ""))
            ),
        }

    event_id = getattr(row, "event_id", None) or getattr(row, "id", "")
    raw_type = getattr(row, "event_type", "")
    event_type = raw_type.value if hasattr(raw_type, "value") else str(raw_type)
    created_at = getattr(row, "created_at", None)
    return {
        "event_id": str(event_id),
        "trace_id": str(getattr(row, "trace_id", "")),
        "event_type": event_type,
        "actor_id": str(getattr(row, "actor_id", "")),
        "actor_role": str(getattr(row, "actor_role", "SYSTEM")),
        "payload": dict(getattr(row, "payload", None) or {}),
        "created_at": created_at.isoformat() if isinstance(created_at, datetime) else str(created_at or ""),
    }


@router.get("/audit-events")
async def list_audit_events(
    trace_id: str | None = Query(default=None, min_length=1, max_length=128),
    event_type: str | None = Query(default=None, min_length=1, max_length=64),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: AuthUser = Depends(require_role(Role.ADMIN)),
    audit_repo: Any = Depends(_get_audit_repository),
) -> dict[str, Any]:
    """Lista eventos imutáveis da trilha de auditoria (exclusivo `Role.ADMIN`)."""
    del user
    rows, total = audit_repo.list(trace_id=trace_id, limit=limit, offset=offset)
    serialized = [_serialize_audit_row(row) for row in rows]
    if event_type is not None:
        serialized = [item for item in serialized if item["event_type"] == event_type]
        total = len(serialized)
    return paginated(serialized, total=total, limit=limit, offset=offset)
