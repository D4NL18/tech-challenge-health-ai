"""
==================================================================================================
MÓDULO: app/core/logging_config.py — Logging JSON estruturado e TraceIdMiddleware (Fase F5)
==================================================================================================
Objetivo:
    Configurar logs estruturados em JSON com `trace_id` automático e mascaramento de PII em todas
    as mensagens (`JsonFormatter`), além do middleware ASGI `TraceIdMiddleware` que lê/gera o
    cabeçalho `X-Trace-Id` e o devolve em toda resposta HTTP (F5 item 5.2, RIPD seção 26 V8).
==================================================================================================
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Final

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.assistant.audit.pii_masker import mask_text
from app.core.trace import current_trace_id, generate_trace_id, trace_id_var

TRACE_ID_HEADER: Final[str] = "X-Trace-Id"
TRACE_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_TRACE_ID_HEADER_LOWER: Final[bytes] = b"x-trace-id"
_JSON_HANDLER_ATTR: Final[str] = "_healthai_json_handler"


class JsonFormatter(logging.Formatter):
    """Formata registros de log em JSON com `trace_id` e mascaramento de PII (P-044)."""

    def format(self, record: logging.LogRecord) -> str:
        log_entry: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "trace_id": current_trace_id(),
            "message": mask_text(record.getMessage()),
        }
        if record.exc_info:
            log_entry["exception"] = mask_text(self.formatException(record.exc_info))
        return json.dumps(log_entry, ensure_ascii=False)


def sanitize_trace_id(candidate: str | None) -> str | None:
    """
    Valida `X-Trace-Id` contra regex estrito `^[A-Za-z0-9._-]{1,64}$` (SecOps R2 / RIPD V8).
    Retorna `None` se contiver espaços, quebras de linha, caracteres inválidos ou > 64 chars.
    """
    if not isinstance(candidate, str) or not candidate:
        return None
    if TRACE_ID_PATTERN.fullmatch(candidate):
        return candidate
    return None


def _extract_incoming_trace_id(raw_headers: list[tuple[bytes, bytes]]) -> str | None:
    """Lê e valida o cabeçalho `X-Trace-Id` da requisição; ignora valores fora do padrão."""
    for header_name, header_value in raw_headers:
        if header_name.lower() == _TRACE_ID_HEADER_LOWER:
            candidate = sanitize_trace_id(header_value.decode("latin-1"))
            if candidate is not None:
                return candidate
    return None


class TraceIdMiddleware:
    """Middleware ASGI que propaga ou gera `X-Trace-Id` no contexto e no cabeçalho de resposta."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = _extract_incoming_trace_id(scope.get("headers", []))
        trace_id = incoming if incoming is not None else generate_trace_id()
        token = trace_id_var.set(trace_id)

        state = scope.setdefault("state", {})
        state["trace_id"] = trace_id

        async def send_with_trace_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers[TRACE_ID_HEADER] = trace_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_trace_id)
        finally:
            trace_id_var.reset(token)


def _resolve_log_level(level: int | str) -> int:
    if isinstance(level, int):
        return level
    resolved = logging.getLevelName(level.upper())
    if isinstance(resolved, int):
        return resolved
    return logging.INFO


def configure_logging(level: int | str = logging.INFO) -> None:
    """
    Configura o logger raiz com `JsonFormatter` de forma idempotente, sem remover handlers de
    captura externos (como `pytest.caplog`).
    """
    resolved_level = _resolve_log_level(level)
    root_logger = logging.getLogger()
    root_logger.setLevel(resolved_level)

    for handler in root_logger.handlers:
        if getattr(handler, _JSON_HANDLER_ATTR, False):
            handler.setLevel(resolved_level)
            return

    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(resolved_level)
    stream_handler.setFormatter(JsonFormatter())
    setattr(stream_handler, _JSON_HANDLER_ATTR, True)
    root_logger.addHandler(stream_handler)
