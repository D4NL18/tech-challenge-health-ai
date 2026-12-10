"""
==================================================================================================
MÓDULO: app/core/exception_handlers.py — Handlers globais de exceção sem stack trace (Fase F5)
==================================================================================================
Objetivo:
    Padronizar respostas de erro HTTP com `trace_id` e garantir que nenhum stack trace, nome de
    exceção interna ou valor bruto enviado pelo usuário vaze no corpo da resposta (F5 item 5.7,
    RIPD seção 26 V6).
==================================================================================================
"""

from __future__ import annotations

import logging
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.assistant.errors import AssistantDomainError
from app.core.logging_config import TRACE_ID_HEADER, sanitize_trace_id
from app.core.trace import current_trace_id, generate_trace_id, trace_id_var

logger = logging.getLogger(__name__)

VALIDATION_ERROR_CODE: Final[str] = "VALIDATION_ERROR"
INTERNAL_ERROR_CODE: Final[str] = "INTERNAL_ERROR"
VALIDATION_PUBLIC_MESSAGE: Final[str] = "Dados de entrada inválidos."
INTERNAL_PUBLIC_MESSAGE: Final[str] = "Erro interno inesperado. Tente novamente mais tarde."


class ApiHttpError(Exception):
    """Erro HTTP padronizado (auth, CSRF, rate limit) renderizado no envelope `{error, code, trace_id}`."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        retry_after_s: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = code
        self.message = message
        self.retry_after_s = max(1, int(retry_after_s)) if retry_after_s is not None else None


def _resolve_trace_id(request: Request) -> str:
    """
    Obtém o `trace_id` desta requisição HTTP (priorizando `request.state` e header validado,
    pois `ServerErrorMiddleware` executa fora do escopo do `TraceIdMiddleware`).
    """
    state_trace_id = sanitize_trace_id(getattr(request.state, "trace_id", None))
    if state_trace_id is not None:
        return state_trace_id

    header_trace_id = sanitize_trace_id(request.headers.get(TRACE_ID_HEADER))
    if header_trace_id is not None:
        return header_trace_id

    trace_id = sanitize_trace_id(current_trace_id())
    if trace_id is not None:
        return trace_id

    return generate_trace_id()


def _response_with_trace(
    status_code: int,
    content: dict[str, Any],
    trace_id: str,
    extra_headers: dict[str, str] | None = None,
) -> JSONResponse:
    headers = {TRACE_ID_HEADER: trace_id}
    if extra_headers:
        headers.update(extra_headers)
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )


async def handle_api_http_error(request: Request, exc: Exception) -> JSONResponse:
    """Traduz `ApiHttpError` em `{error, code, trace_id}` com `Retry-After` quando aplicável."""
    if not isinstance(exc, ApiHttpError):
        raise exc

    trace_id = _resolve_trace_id(request)
    logger.warning(
        "api_http_error code=%s status=%s path=%s trace_id=%s",
        exc.code,
        exc.status_code,
        request.url.path,
        trace_id,
    )
    extra_headers = {"Retry-After": str(exc.retry_after_s)} if exc.retry_after_s is not None else None
    return _response_with_trace(
        exc.status_code,
        {
            "error": exc.message,
            "code": exc.code,
            "trace_id": trace_id,
        },
        trace_id,
        extra_headers=extra_headers,
    )


async def handle_assistant_domain_error(request: Request, exc: Exception) -> JSONResponse:
    """Traduz `AssistantDomainError` em `{error, code, trace_id}` com `exc.http_status`."""
    if not isinstance(exc, AssistantDomainError):
        raise exc

    trace_id = _resolve_trace_id(request)
    logger.warning(
        "assistant_domain_error code=%s status=%s path=%s trace_id=%s",
        exc.code,
        exc.http_status,
        request.url.path,
        trace_id,
    )
    payload = exc.to_payload()
    payload["trace_id"] = trace_id
    retry_after = getattr(exc, "retry_after_s", None)
    extra_headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
    return _response_with_trace(exc.http_status, payload, trace_id, extra_headers=extra_headers)


async def handle_request_validation_error(request: Request, exc: Exception) -> JSONResponse:
    """Traduz `RequestValidationError` em 400 com lista de campos inválidos, sem eco de input."""
    if not isinstance(exc, RequestValidationError):
        raise exc

    trace_id = _resolve_trace_id(request)
    fields = [
        {
            "field": ".".join(str(part) for part in item.get("loc", ())),
            "type": str(item.get("type", "validation_error")),
            "message": str(item.get("msg", "valor inválido")),
        }
        for item in exc.errors()
    ]
    logger.warning(
        "request_validation_error status=400 path=%s trace_id=%s field_count=%d",
        request.url.path,
        trace_id,
        len(fields),
    )
    return _response_with_trace(
        400,
        {
            "error": VALIDATION_PUBLIC_MESSAGE,
            "code": VALIDATION_ERROR_CODE,
            "fields": fields,
            "trace_id": trace_id,
        },
        trace_id,
    )


async def handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
    """Captura qualquer exceção não tratada e devolve 500 genérico com `trace_id`, sem stack."""
    trace_id = _resolve_trace_id(request)
    token = trace_id_var.set(trace_id)
    try:
        logger.error(
            "unhandled_exception status=500 path=%s trace_id=%s error_type=%s",
            request.url.path,
            trace_id,
            type(exc).__name__,
            exc_info=exc,
        )
    finally:
        trace_id_var.reset(token)
    return _response_with_trace(
        500,
        {
            "error": INTERNAL_PUBLIC_MESSAGE,
            "code": INTERNAL_ERROR_CODE,
            "trace_id": trace_id,
        },
        trace_id,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Registra os handlers globais padronizados na aplicação FastAPI."""
    app.add_exception_handler(ApiHttpError, handle_api_http_error)
    app.add_exception_handler(AssistantDomainError, handle_assistant_domain_error)
    app.add_exception_handler(RequestValidationError, handle_request_validation_error)
    app.add_exception_handler(Exception, handle_unexpected_exception)
