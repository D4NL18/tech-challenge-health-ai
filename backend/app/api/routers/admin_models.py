"""
==================================================================================================
MÓDULO: app/api/routers/admin_models.py — Governança de Modelos e Métricas do Assistente (F9)
==================================================================================================
Objetivo:
    Expor as rotas administrativas exclusivas de `Role.ADMIN`:
      - `GET /api/admin/assistant-models`: lista candidatos do scorecard, gates e recomendação;
      - `PUT /api/admin/assistant-models/active`: ativa candidato elegível/disponível com auditoria;
      - `GET /api/admin/assistant-metrics`: métricas operacionais e proxies de drift (zero PII).
    Nenhum recurso pesado ou leitura de disco direta ocorre neste router (tudo via `app.state`).
==================================================================================================
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.envelope import ok
from app.assistant.errors import AssistantUnavailableError
from app.core.security import AuthUser, Role, require_csrf_header, require_role

router = APIRouter(prefix="/api/admin", tags=["Admin Assistant Models"])


class ActivateModelRequest(BaseModel):
    """DTO de entrada de `PUT /api/admin/assistant-models/active`."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        hide_input_in_errors=True,
    )

    candidate_id: str = Field(min_length=1, max_length=128)


def _get_model_selection_service(request: Request) -> Any:
    service = getattr(request.app.state, "model_selection_service", None)
    if service is None:
        raise AssistantUnavailableError("Serviço de seleção de modelos ainda não inicializado.")
    return service


def _get_metrics_service(request: Request) -> Any:
    service = getattr(request.app.state, "assistant_metrics_service", None)
    if service is None:
        raise AssistantUnavailableError("Serviço de métricas do assistente ainda não inicializado.")
    return service


@router.get("/assistant-models")
async def list_assistant_models(
    user: AuthUser = Depends(require_role(Role.ADMIN)),
    service: Any = Depends(_get_model_selection_service),
) -> dict[str, Any]:
    """Retorna catálogo de candidatos, scorecard, disponibilidade e modelo ativo."""
    del user
    overview = service.overview()
    return ok(overview.model_dump(mode="json"))


@router.put(
    "/assistant-models/active",
    dependencies=[Depends(require_csrf_header)],
)
async def activate_assistant_model(
    payload: ActivateModelRequest,
    user: AuthUser = Depends(require_role(Role.ADMIN)),
    service: Any = Depends(_get_model_selection_service),
) -> dict[str, Any]:
    """Ativa o candidato escolhido após validação de gates, tier pago e disponibilidade."""
    result = service.activate(payload.candidate_id, admin_id=user.username)
    return ok(result.model_dump(mode="json"))


@router.get("/assistant-metrics")
async def get_assistant_metrics(
    window: Literal["24h", "7d", "30d"] = Query(default="24h"),
    user: AuthUser = Depends(require_role(Role.ADMIN)),
    metrics_service: Any = Depends(_get_metrics_service),
) -> dict[str, Any]:
    """Retorna métricas agregadas de operação e sinais de drift da janela (sem PII)."""
    del user
    summary = metrics_service.summary_for_window(window)
    return ok(summary)
