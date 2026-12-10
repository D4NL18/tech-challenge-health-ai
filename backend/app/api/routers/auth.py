"""
==================================================================================================
MÓDULO: app/api/routers/auth.py — Endpoints de Autenticação Cookie HttpOnly (F9 9.2)
==================================================================================================
Objetivo:
    Expor o fluxo de autenticação stateless baseado em cookie `__session` HttpOnly (ADR-008):
      - `POST /api/auth/login`: valida credenciais via `authenticate()`, emite cookie `__session`
        e retorna `{data: {username, role}, meta}` (NUNCA devolve JWT no corpo JSON);
      - `POST /api/auth/logout`: exige sessão válida e `X-Requested-With`, limpa cookie `__session`;
      - `GET /api/auth/me`: retorna identidade mínima do usuário autenticado ou 401.
==================================================================================================
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.envelope import ok
from app.core.exception_handlers import ApiHttpError
from app.core.security import (
    AUTH_INVALID_CREDENTIALS_CODE,
    AuthUser,
    authenticate,
    clear_auth_cookie,
    create_access_token,
    get_current_user,
    require_csrf_header,
    set_auth_cookie,
)
from app.core.settings import AssistantSettings, get_settings

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


class LoginRequest(BaseModel):
    """Payload de login com validação estrita (`extra='forbid'`, sem eco de input em erro)."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        hide_input_in_errors=True,
    )

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


def _resolve_settings(request: Request) -> AssistantSettings:
    return getattr(request.app.state, "settings", None) or get_settings()


@router.post("/login")
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    """Autentica usuário (ADMIN ou MEDICO), grava cookie `__session` HttpOnly e retorna envelope."""
    settings = _resolve_settings(request)
    user = authenticate(payload.username, payload.password, settings=settings)
    if user is None:
        raise ApiHttpError(
            status_code=401,
            code=AUTH_INVALID_CREDENTIALS_CODE,
            message="Usuário ou senha incorretos.",
        )

    token = create_access_token(user, settings=settings)
    set_auth_cookie(response, token, settings=settings)
    return ok({"username": user.username, "role": user.role.value})


@router.post("/logout", dependencies=[Depends(require_csrf_header)])
async def logout(
    request: Request,
    response: Response,
    user: AuthUser = Depends(get_current_user),
) -> dict[str, Any]:
    """Encerra a sessão removendo o cookie `__session` (`Max-Age=0`)."""
    del user
    settings = _resolve_settings(request)
    clear_auth_cookie(response, settings=settings)
    return ok({"logged_out": True})


@router.get("/me")
async def me(user: AuthUser = Depends(get_current_user)) -> dict[str, Any]:
    """Retorna a identidade mínima do usuário autenticado."""
    return ok({"username": user.username, "role": user.role.value})
