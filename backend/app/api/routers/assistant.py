"""
==================================================================================================
MÓDULO: app/api/routers/assistant.py — Router Fino do Assistente Médico e Fluxos (F9 9.4)
==================================================================================================
Objetivo:
    Expor as rotas `/api/v1/assistant/*` como controllers estritamente finos (recebe DTO validado
    com `extra='forbid'` -> delega ao serviço injetado via `Depends` a partir de `app.state` ->
    devolve envelope `{data, meta}`). Nenhum recurso pesado é instanciado aqui.
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.dependencies.rate_limit import LLMRateLimit
from app.api.envelope import ok, paginated
from app.assistant.errors import AssistantUnavailableError
from app.assistant.schemas.flow import DecisionCommand
from app.assistant.schemas.llm import AskCommand
from app.core.security import AuthUser, Role, require_csrf_header, require_role
from app.core.settings import get_settings

router = APIRouter(prefix="/api/v1/assistant", tags=["Assistente Médico"])

_STRICT_DTO_CONFIG = ConfigDict(
    extra="forbid",
    str_strip_whitespace=True,
    hide_input_in_errors=True,
)


class AskRequest(BaseModel):
    """DTO de entrada de `POST /api/v1/assistant/ask`."""

    model_config = _STRICT_DTO_CONFIG

    question: str = Field(min_length=1, max_length=1000)
    patient_code: str | None = Field(default=None, pattern=r"^PAC-\d{3,}$")
    session_id: str = Field(
        default="default",
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9_-]+$",
    )


class StartIntakeRequest(BaseModel):
    """DTO de entrada de `POST /api/v1/assistant/flows/patient-intake`."""

    model_config = _STRICT_DTO_CONFIG

    patient_code: str = Field(pattern=r"^PAC-\d{3,}$")


class AdvanceFlowRequest(BaseModel):
    """DTO vazio de `POST /api/v1/assistant/flows/{thread_id}/advance` (rejeita campos extras)."""

    model_config = _STRICT_DTO_CONFIG


class DecisionRequest(BaseModel):
    """DTO de entrada de `POST /api/v1/assistant/flows/{thread_id}/decision`."""

    model_config = _STRICT_DTO_CONFIG

    decision: Literal["APROVADA", "REJEITADA"]
    comment: str | None = Field(default=None, max_length=500)


def _get_assistant_service(request: Request) -> Any:
    service = getattr(request.app.state, "assistant_service", None)
    if service is None:
        raise AssistantUnavailableError("Serviço do assistente ainda não inicializado.")
    return service


def _get_flow_service(request: Request) -> Any:
    service = getattr(request.app.state, "flow_service", None)
    if service is None:
        raise AssistantUnavailableError("Serviço de fluxos clínicos ainda não inicializado.")
    return service


def _get_records_port(request: Request) -> Any:
    port = getattr(request.app.state, "records_port", None)
    if port is None:
        raise AssistantUnavailableError("Serviço de prontuários ainda não inicializado.")
    return port


def _get_model_selection_service(request: Request) -> Any:
    service = getattr(request.app.state, "model_selection_service", None)
    if service is None:
        raise AssistantUnavailableError("Serviço de status de modelos ainda não inicializado.")
    return service


def _get_llm_rate_limiter(request: Request) -> LLMRateLimit:
    limiter = getattr(request.app.state, "llm_rate_limiter", None)
    if limiter is None:
        settings = getattr(request.app.state, "settings", None) or get_settings()
        limiter = LLMRateLimit(
            max_per_minute=settings.llm_rate_limit_per_minute,
            daily_quota=settings.llm_daily_quota_per_user,
        )
        request.app.state.llm_rate_limiter = limiter
    return limiter


def _enforce_llm_rate_limit(
    request: Request,
    user: AuthUser = Depends(require_role(Role.MEDICO)),
) -> Iterator[None]:
    limiter = _get_llm_rate_limiter(request)
    limiter.acquire_slot(user.username)
    try:
        yield
    finally:
        limiter.release_slot(user.username)


def _extract_model_version(service: Any, model_id: str) -> str:
    qa_chain = getattr(service, "_qa_chain", None)
    gen_result = getattr(qa_chain, "last_generation_result", None) if qa_chain is not None else None
    version = getattr(gen_result, "model_version", None) if gen_result is not None else None
    if isinstance(version, str) and version.strip():
        return version.strip()
    return f"{model_id}@main#00000000"


@router.post(
    "/ask",
    dependencies=[Depends(require_csrf_header), Depends(_enforce_llm_rate_limit)],
)
async def ask_assistant(
    payload: AskRequest,
    user: AuthUser = Depends(require_role(Role.MEDICO)),
    service: Any = Depends(_get_assistant_service),
) -> dict[str, Any]:
    """Responde a uma pergunta clínica com citações, guardrails e aviso educacional fixo."""
    cmd = AskCommand(
        question=payload.question,
        patient_code=payload.patient_code,
        session_id=payload.session_id,
        actor_id=user.username,
        actor_role=user.role.value,
    )
    answer = await service.ask(cmd)
    model_version = _extract_model_version(service, answer.model)
    return ok(
        answer.model_dump(mode="json"),
        meta={
            "model": answer.model,
            "model_version": model_version,
        },
    )


@router.post(
    "/flows/patient-intake",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf_header)],
)
async def start_patient_intake(
    payload: StartIntakeRequest,
    user: AuthUser = Depends(require_role(Role.MEDICO)),
    flow_service: Any = Depends(_get_flow_service),
) -> dict[str, Any]:
    """Inicia fluxo clínico de admissão sem chamar o LLM (pausa antes do draft)."""
    flow_status = flow_service.start_intake(
        payload.patient_code,
        actor_id=user.username,
        actor_role=user.role.value,
    )
    return ok(flow_status.model_dump(mode="json"))


@router.get("/flows/{thread_id}")
async def get_flow_status(
    thread_id: str,
    user: AuthUser = Depends(require_role(Role.MEDICO)),
    flow_service: Any = Depends(_get_flow_service),
) -> dict[str, Any]:
    """Consulta o estado atual de um fluxo clínico pelo `thread_id`."""
    del user
    flow_status = flow_service.get_status(thread_id)
    return ok(flow_status.model_dump(mode="json"))


@router.post(
    "/flows/{thread_id}/advance",
    dependencies=[Depends(require_csrf_header), Depends(_enforce_llm_rate_limit)],
)
async def advance_flow(
    thread_id: str,
    payload: AdvanceFlowRequest | None = None,
    user: AuthUser = Depends(require_role(Role.MEDICO)),
    flow_service: Any = Depends(_get_flow_service),
) -> dict[str, Any]:
    """Avança o fluxo em no máximo uma chamada ao LLM até `human_approval`."""
    del payload
    flow_status = flow_service.advance(thread_id, actor_id=user.username)
    return ok(flow_status.model_dump(mode="json"))


@router.post(
    "/flows/{thread_id}/decision",
    dependencies=[Depends(require_csrf_header)],
)
async def decide_flow(
    thread_id: str,
    payload: DecisionRequest,
    user: AuthUser = Depends(require_role(Role.MEDICO)),
    flow_service: Any = Depends(_get_flow_service),
) -> dict[str, Any]:
    """Registra aprovação ou rejeição médica exclusiva de `Role.MEDICO` (P-040, P-046)."""
    cmd = DecisionCommand(decision=payload.decision, comment=payload.comment)
    flow_status = flow_service.decide(
        thread_id,
        cmd,
        actor_id=user.username,
        actor_role=user.role.value,
    )
    return ok(flow_status.model_dump(mode="json"))


@router.get("/alerts")
async def list_alerts(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    patient_code: str | None = Query(default=None, pattern=r"^PAC-\d{3,}$"),
    resolved: bool | None = Query(default=None),
    user: AuthUser = Depends(require_role(Role.MEDICO)),
    records_port: Any = Depends(_get_records_port),
) -> dict[str, Any]:
    """Lista alertas clínicos paginados com filtros opcionais."""
    del user
    page = records_port.list_alerts(
        limit=limit,
        offset=offset,
        patient_code=patient_code,
        unresolved_only=(resolved is False),
    )
    items = [item.model_dump(mode="json") for item in page.items]
    total = page.total
    if resolved is True:
        items = [item for item in items if item.get("resolved") is True]
        total = len(items)
    return paginated(items, total=total, limit=page.limit, offset=page.offset)


@router.get("/model-status")
async def get_model_status(
    user: AuthUser = Depends(require_role(Role.MEDICO, Role.ADMIN)),
    model_service: Any = Depends(_get_model_selection_service),
) -> dict[str, Any]:
    """Retorna o status operacional do modelo ativo (isento do rate limiter global)."""
    del user
    status_view = model_service.model_status()
    return ok(status_view.model_dump(mode="json"))
