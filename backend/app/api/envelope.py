"""
==================================================================================================
MÓDULO: app/api/envelope.py — Envelope REST (`data`/`meta`) e Controle de Cache (F9 9.3)
==================================================================================================
Objetivo:
    Padronizar todas as respostas 2xx sob `{data, meta}` com `timestamp` (ISO-8601 UTC) e
    `trace_id`, e injetar `Cache-Control: private, no-store` em todas as rotas `/api/**` para
    impedir cache compartilhado no Firebase Hosting (D16, ADR-008).
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Final

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.trace import current_trace_id, generate_trace_id

CACHE_CONTROL_VALUE: Final[str] = "private, no-store"
PRAGMA_VALUE: Final[str] = "no-cache"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def ok(data: Any, meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Constrói o envelope padrão de sucesso `{"data": ..., "meta": {"timestamp", "trace_id", ...}}`."""
    resolved_meta: dict[str, Any] = {
        "timestamp": _utc_now_iso(),
        "trace_id": current_trace_id() or generate_trace_id(),
    }
    if meta:
        for key, value in meta.items():
            if value is not None:
                resolved_meta[key] = value
    return {"data": data, "meta": resolved_meta}


def paginated(
    items: Sequence[Any],
    total: int,
    limit: int,
    offset: int,
    meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Constrói o envelope paginado padrão com `total`, `limit` e `offset` em `meta`."""
    merged_meta: dict[str, Any] = dict(meta) if meta else {}
    merged_meta.update(
        {
            "total": max(0, int(total)),
            "limit": max(1, int(limit)),
            "offset": max(0, int(offset)),
        }
    )
    return ok(list(items), meta=merged_meta)


class ApiCacheControlMiddleware(BaseHTTPMiddleware):
    """Garante `Cache-Control: private, no-store` em toda resposta sob `/api/**` (D16/ADR-008)."""

    async def dispatch(self, request: Request, call_next: Any) -> Any:
        response = await call_next(request)
        path = request.url.path
        if path == "/api" or path.startswith("/api/"):
            response.headers["Cache-Control"] = CACHE_CONTROL_VALUE
            response.headers["Pragma"] = PRAGMA_VALUE
        return response
