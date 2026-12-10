"""
==================================================================================================
MÓDULO: app/assistant/tools/patient_tools.py — Tools Somente Leitura de Prontuário e Protocolos
==================================================================================================
Objetivo:
    Construir as 4 `StructuredTool` (LangChain) estritamente somente leitura consumidas pelos
    motores de resposta (F7 7.2):
      - `get_patient_snapshot`
      - `list_pending_exams`
      - `get_active_medications`
      - `search_protocols`

Regras aplicadas:
    - P-043 (Minimização): retorna apenas schemas minimizados (`PatientSnapshot`, `PendingExam`,
      `ActiveMedication`, `RetrievedChunk`), sem dados identificadores diretos.
    - P-044 (Auditoria): toda execução emite `AuditEventType.TOOL_CALL` com `tool_name` (e sem
      texto bruto ou PII no payload).
    - Menor privilégio: `args_schema` Pydantic v2 estrito (`extra="forbid"`, regex `^PAC-\\d{3,}$`)
      sem campos de credenciais, URLs ou SQL; nenhum método de escrita do port é exposto.
==================================================================================================
"""

from __future__ import annotations

import time
from typing import Any, Final

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.assistant.audit.logger import AuditLogger
from app.assistant.ports import PatientRecordsPort, ProtocolRetrieverPort
from app.assistant.schemas.audit import AuditEventType
from app.assistant.schemas.records import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    PATIENT_CODE_PATTERN,
)

TOOL_GET_PATIENT_SNAPSHOT: Final[str] = "get_patient_snapshot"
TOOL_LIST_PENDING_EXAMS: Final[str] = "list_pending_exams"
TOOL_GET_ACTIVE_MEDICATIONS: Final[str] = "get_active_medications"
TOOL_SEARCH_PROTOCOLS: Final[str] = "search_protocols"

_ARGS_SCHEMA_CONFIG: Final[ConfigDict] = ConfigDict(
    extra="forbid",
    hide_input_in_errors=True,
)


def _validate_patient_code(value: str) -> str:
    if not PATIENT_CODE_PATTERN.fullmatch(value):
        raise ValueError("patient_code must match ^PAC-\\d{3,}$")
    return value


class PatientCodeInput(BaseModel):
    """Input schema for read-only patient lookup tools."""

    model_config = _ARGS_SCHEMA_CONFIG

    patient_code: str = Field(
        description="Pseudonymized patient identifier matching ^PAC-\\d{3,}$.",
    )

    @field_validator("patient_code")
    @classmethod
    def check_patient_code(cls, value: str) -> str:
        return _validate_patient_code(value)


class ListPendingExamsInput(PatientCodeInput):
    """Input schema for paginated pending exams lookup."""

    limit: int = Field(
        default=DEFAULT_PAGE_LIMIT,
        ge=1,
        le=MAX_PAGE_LIMIT,
        description="Maximum number of pending exams to return.",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Zero-based pagination offset.",
    )


class SearchProtocolsInput(BaseModel):
    """Input schema for clinical protocol hybrid retrieval."""

    model_config = _ARGS_SCHEMA_CONFIG

    query: str = Field(
        min_length=1,
        max_length=500,
        description="Clinical question or topic to search in institutional protocols.",
    )
    k: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Maximum number of protocol chunks to retrieve.",
    )


def _elapsed_ms(started_at: float) -> float:
    return round((time.perf_counter() - started_at) * 1000.0, 2)


def build_patient_tools(
    records: PatientRecordsPort,
    retriever: ProtocolRetrieverPort,
    audit: AuditLogger,
) -> list[StructuredTool]:
    """Build the 4 strictly read-only StructuredTools for patient records and protocols."""

    def get_patient_snapshot(patient_code: str) -> dict[str, Any]:
        started_at = time.perf_counter()
        snapshot = records.get_snapshot(patient_code)
        audit.record(
            AuditEventType.TOOL_CALL,
            payload={"tool_name": TOOL_GET_PATIENT_SNAPSHOT},
            patient_code=patient_code,
            latency_ms=_elapsed_ms(started_at),
        )
        return snapshot.model_dump(mode="json")

    def list_pending_exams(
        patient_code: str,
        limit: int = DEFAULT_PAGE_LIMIT,
        offset: int = 0,
    ) -> dict[str, Any]:
        started_at = time.perf_counter()
        page = records.list_pending_exams(patient_code, limit=limit, offset=offset)
        audit.record(
            AuditEventType.TOOL_CALL,
            payload={"tool_name": TOOL_LIST_PENDING_EXAMS},
            patient_code=patient_code,
            latency_ms=_elapsed_ms(started_at),
        )
        return page.model_dump(mode="json")

    def get_active_medications(patient_code: str) -> list[dict[str, Any]]:
        started_at = time.perf_counter()
        snapshot = records.get_snapshot(patient_code)
        audit.record(
            AuditEventType.TOOL_CALL,
            payload={"tool_name": TOOL_GET_ACTIVE_MEDICATIONS},
            patient_code=patient_code,
            latency_ms=_elapsed_ms(started_at),
        )
        return [med.model_dump(mode="json") for med in snapshot.active_medications]

    def search_protocols(query: str, k: int = 3) -> list[dict[str, Any]]:
        started_at = time.perf_counter()
        chunks = retriever.retrieve(query, k=k)
        audit.record(
            AuditEventType.TOOL_CALL,
            payload={
                "tool_name": TOOL_SEARCH_PROTOCOLS,
                "retrieval_count": len(chunks),
            },
            latency_ms=_elapsed_ms(started_at),
        )
        return [chunk.model_dump(mode="json") for chunk in chunks]

    return [
        StructuredTool.from_function(
            func=get_patient_snapshot,
            name=TOOL_GET_PATIENT_SNAPSHOT,
            description=(
                "Fetch the minimized clinical snapshot for a patient code, including active "
                "diagnoses, pending exams, recent results, active medications, and risk flags."
            ),
            args_schema=PatientCodeInput,
        ),
        StructuredTool.from_function(
            func=list_pending_exams,
            name=TOOL_LIST_PENDING_EXAMS,
            description="List paginated pending clinical exams for a patient code.",
            args_schema=ListPendingExamsInput,
        ),
        StructuredTool.from_function(
            func=get_active_medications,
            name=TOOL_GET_ACTIVE_MEDICATIONS,
            description="Return active medications currently recorded for a patient code.",
            args_schema=PatientCodeInput,
        ),
        StructuredTool.from_function(
            func=search_protocols,
            name=TOOL_SEARCH_PROTOCOLS,
            description=(
                "Search clinical guidelines and hospital protocols and return relevant excerpts "
                "with source traceability."
            ),
            args_schema=SearchProtocolsInput,
        ),
    ]
