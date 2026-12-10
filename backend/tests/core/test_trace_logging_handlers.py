"""
==================================================================================================
TESTES TDD (R2 / F5): Trace Context, Logging JSON, Middleware e Exception Handlers
==================================================================================================
Objetivo:
    Validar (TDD First — antes do código produtivo) os módulos transversais em `app/core/`:
      - `app/core/trace.py`: `trace_id_var`, `new_trace_id`, `current_trace_id`
      - `app/core/logging_config.py`: `JsonFormatter`, `TraceIdMiddleware`, `configure_logging`
      - `app/core/exception_handlers.py`: `register_exception_handlers`

Referências:
    - `.agents/docs/plans/F05-seguranca-auditoria.md` (itens 5.2, 5.7, Audit 3, 5)
    - `.agents/docs/privacy/RIPD_assistente_medico.md` (Seção 26 — V6, V8)
==================================================================================================
"""

from __future__ import annotations

import contextvars
import json
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.assistant.errors import (
    OUT_OF_SCOPE_CODE,
    PII_BLOCKED_CODE,
    PROMPT_INJECTION_CODE,
    OutOfScopeError,
    PiiBlockedError,
    PromptInjectionBlocked,
)
from app.core.exception_handlers import register_exception_handlers
from app.core.logging_config import JsonFormatter, TraceIdMiddleware, configure_logging
from app.core.trace import current_trace_id, new_trace_id, trace_id_var


class _ValidationPayload(BaseModel):
    question: str
    age: int


def _build_test_app() -> FastAPI:
    """Cria uma aplicação FastAPI mínima com TraceIdMiddleware e exception handlers."""
    app = FastAPI()
    app.add_middleware(TraceIdMiddleware)
    register_exception_handlers(app)

    @app.get("/ping")
    def ping() -> dict[str, str | None]:
        return {"trace_id": current_trace_id()}

    @app.get("/raise-injection")
    def raise_injection() -> None:
        raise PromptInjectionBlocked()

    @app.get("/raise-out-of-scope")
    def raise_out_of_scope() -> None:
        raise OutOfScopeError()

    @app.get("/raise-pii-blocked")
    def raise_pii_blocked() -> None:
        raise PiiBlockedError()

    @app.post("/validate")
    def validate_body(payload: _ValidationPayload) -> dict[str, object]:
        return payload.model_dump()

    @app.get("/raise-runtime")
    def raise_runtime() -> None:
        raise RuntimeError("detalhe interno sensivel")

    return app


# ================================================================================================
# 1. app/core/trace.py
# ================================================================================================
class TestTraceContext:
    def test_trace_id_var_is_contextvar(self) -> None:
        # Arrange / Act / Assert
        assert isinstance(trace_id_var, contextvars.ContextVar)

    def test_new_trace_id_generates_unique_ids_and_sets_current(self) -> None:
        # Arrange / Act
        first = new_trace_id()
        current_after_first = current_trace_id()
        second = new_trace_id()
        current_after_second = current_trace_id()

        # Assert
        assert isinstance(first, str) and len(first) >= 8
        assert isinstance(second, str) and len(second) >= 8
        assert first != second
        assert current_after_first == first
        assert current_after_second == second
        assert trace_id_var.get() == second

    def test_trace_id_is_isolated_between_contexts(self) -> None:
        # Arrange
        parent_id = new_trace_id()
        child_ctx = contextvars.copy_context()

        # Act
        child_id = child_ctx.run(new_trace_id)

        # Assert
        assert child_id != parent_id
        assert current_trace_id() == parent_id

    def test_current_trace_id_returns_explicitly_bound_value(self) -> None:
        # Arrange
        token = trace_id_var.set("trace-explicit-42")

        # Act
        try:
            resolved = current_trace_id()
        finally:
            trace_id_var.reset(token)

        # Assert
        assert resolved == "trace-explicit-42"


# ================================================================================================
# 2. app/core/logging_config.py (JsonFormatter, TraceIdMiddleware, configure_logging)
# ================================================================================================
class TestJsonFormatter:
    def test_formats_valid_json_with_required_observability_fields(self) -> None:
        # Arrange
        formatter = JsonFormatter()
        token = trace_id_var.set("trace-log-001")
        record = logging.LogRecord(
            name="app.test.audit",
            level=logging.WARNING,
            pathname=__file__,
            lineno=10,
            msg="Evento operacional %s",
            args=("ok",),
            exc_info=None,
        )

        # Act
        try:
            formatted = formatter.format(record)
        finally:
            trace_id_var.reset(token)

        parsed = json.loads(formatted)

        # Assert
        assert parsed["trace_id"] == "trace-log-001"
        assert parsed["level"] == "WARNING"
        assert parsed["logger"] == "app.test.audit"
        assert parsed["message"] == "Evento operacional ok"
        assert "timestamp" in parsed and isinstance(parsed["timestamp"], str) and parsed["timestamp"]

    def test_masks_pii_in_formatted_log_message_and_preserves_pac_code(self) -> None:
        # Arrange
        formatter = JsonFormatter()
        token = trace_id_var.set("trace-log-pii")
        record = logging.LogRecord(
            name="app.test.pii",
            level=logging.INFO,
            pathname=__file__,
            lineno=20,
            msg="Paciente PAC-001 Maria, CPF 123.456.789-09, email a@b.com",
            args=(),
            exc_info=None,
        )

        # Act
        try:
            formatted = formatter.format(record)
        finally:
            trace_id_var.reset(token)

        parsed = json.loads(formatted)

        # Assert
        assert "PAC-001" in parsed["message"]
        assert "123.456.789-09" not in formatted
        assert "a@b.com" not in formatted

    def test_configure_logging_accepts_level_without_error(self) -> None:
        # Arrange / Act / Assert
        configure_logging("INFO")


class TestTraceIdMiddleware:
    def test_generates_trace_id_when_header_absent_and_returns_in_response(self) -> None:
        # Arrange
        client = TestClient(_build_test_app())

        # Act
        response = client.get("/ping")

        # Assert
        assert response.status_code == 200
        header_trace_id = response.headers.get("X-Trace-Id")
        assert header_trace_id is not None and len(header_trace_id) >= 8
        assert response.json()["trace_id"] == header_trace_id

    def test_propagates_incoming_x_trace_id_header(self) -> None:
        # Arrange
        client = TestClient(_build_test_app())
        incoming_id = "trace-incoming-999"

        # Act
        response = client.get("/ping", headers={"X-Trace-Id": incoming_id})

        # Assert
        assert response.status_code == 200
        assert response.headers.get("X-Trace-Id") == incoming_id
        assert response.json()["trace_id"] == incoming_id

    def test_does_not_leak_trace_id_between_independent_requests(self) -> None:
        # Arrange
        client = TestClient(_build_test_app())

        # Act
        first = client.get("/ping")
        second = client.get("/ping")

        # Assert
        assert first.headers["X-Trace-Id"] != second.headers["X-Trace-Id"]


# ================================================================================================
# 3. app/core/exception_handlers.py (Audit 5, RIPD V6)
# ================================================================================================
class TestExceptionHandlers:
    def test_assistant_domain_error_prompt_injection_returns_400_with_code_and_trace_id(
        self,
    ) -> None:
        # Arrange
        client = TestClient(_build_test_app(), raise_server_exceptions=False)

        # Act
        response = client.get("/raise-injection", headers={"X-Trace-Id": "trace-err-002"})
        body = response.json()

        # Assert
        assert response.status_code == 400
        assert body["code"] == PROMPT_INJECTION_CODE == "AST-002"
        assert body["trace_id"] == "trace-err-002"
        assert isinstance(body["error"], str) and len(body["error"]) > 0
        assert "Traceback" not in response.text

    @pytest.mark.parametrize(
        ("path", "expected_status", "expected_code"),
        [
            ("/raise-out-of-scope", 422, OUT_OF_SCOPE_CODE),
            ("/raise-pii-blocked", 422, PII_BLOCKED_CODE),
        ],
    )
    def test_other_assistant_domain_errors_respect_http_status_and_envelope(
        self, path: str, expected_status: int, expected_code: str
    ) -> None:
        # Arrange
        client = TestClient(_build_test_app(), raise_server_exceptions=False)

        # Act
        response = client.get(path)
        body = response.json()

        # Assert
        assert response.status_code == expected_status
        assert body["code"] == expected_code
        assert body["trace_id"] == response.headers["X-Trace-Id"]
        assert "error" in body

    def test_request_validation_error_returns_400_with_invalid_fields_and_no_stack_trace(
        self,
    ) -> None:
        # Arrange
        client = TestClient(_build_test_app(), raise_server_exceptions=False)

        # Act
        response = client.post(
            "/validate",
            json={"age": "nao-inteiro"},
            headers={"X-Trace-Id": "trace-val-400"},
        )
        body = response.json()
        serialized = json.dumps(body, ensure_ascii=False)

        # Assert
        assert response.status_code == 400
        assert body["trace_id"] == "trace-val-400"
        assert isinstance(body.get("fields"), list) and len(body["fields"]) >= 2
        assert "question" in serialized
        assert "age" in serialized
        assert "Traceback" not in response.text

    def test_unhandled_runtime_error_returns_generic_500_without_stack_or_internal_details(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # Arrange
        client = TestClient(_build_test_app(), raise_server_exceptions=False)

        # Act
        with caplog.at_level(logging.ERROR):
            response = client.get("/raise-runtime", headers={"X-Trace-Id": "trace-500-safe"})

        body = response.json()

        # Assert
        assert response.status_code == 500
        assert body["trace_id"] == "trace-500-safe"
        assert isinstance(body.get("error"), str) and len(body["error"]) > 0
        assert "detalhe interno sensivel" not in response.text
        assert "RuntimeError" not in response.text
        assert "Traceback" not in response.text
        assert 'File "' not in response.text
        assert any(record.levelno >= logging.ERROR for record in caplog.records)
