"""
==================================================================================================
TESTES TDD (R2 / F7): Tools Somente Leitura de Prontuário e ToolsDispatcher
==================================================================================================
Objetivo:
    Validar (TDD First — antes do código produtivo; 100% determinístico com fakes) os contratos:
      - `app/assistant/tools/patient_tools.py`: `build_patient_tools(records, retriever, audit)`
      - `app/assistant/tools/dispatcher.py`: `ToolsDispatcher.select(intent)`

Referências:
    - `.agents/docs/plans/F07-assistente-langchain.md` (item 7.2, R2 `tester#1`)
    - `backend/app/assistant/ports.py` (`PatientRecordsPort`, `ProtocolRetrieverPort`)
    - `backend/app/assistant/schemas/audit.py` (`AuditEventType.TOOL_CALL`)
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from app.assistant.audit.logger import AuditLogger
from app.assistant.schemas.answer import AnswerIntent
from app.assistant.schemas.audit import AuditEvent, AuditEventType
from app.assistant.schemas.records import (
    DEFAULT_PAGE_LIMIT,
    ActiveDiagnosis,
    ActiveMedication,
    AlertDraft,
    CareSuggestionItem,
    ClinicalAlertItem,
    ExamStatus,
    Page,
    PatientSnapshot,
    PendingExam,
    RecentExamResult,
    SuggestionDecision,
    SuggestionDraft,
)
from app.assistant.schemas.retrieval import (
    ProtocolSourceType,
    RetrievalResult,
    RetrievedChunk,
)

# ------------------------------------------------------------------------------------------------
# Fakes determinísticos de Ports e Sink de Auditoria
# ------------------------------------------------------------------------------------------------


class _SpyAuditSink:
    """Sink em memória determinístico para inspecionar eventos `TOOL_CALL`."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def emit(self, event: AuditEvent) -> None:
        self.events.append(event)


class _FakePatientRecords:
    """Implementação em memória de `PatientRecordsPort` que falha em qualquer tentativa de escrita."""

    def __init__(self, snapshot: PatientSnapshot) -> None:
        self._snapshot = snapshot
        self.calls: list[tuple[str, str]] = []

    def get_snapshot(self, patient_code: str) -> PatientSnapshot:
        self.calls.append(("get_snapshot", patient_code))
        return self._snapshot

    def list_pending_exams(
        self,
        patient_code: str,
        limit: int = DEFAULT_PAGE_LIMIT,
        offset: int = 0,
    ) -> Page[PendingExam]:
        self.calls.append(("list_pending_exams", patient_code))
        items = self._snapshot.pending_exams[offset : offset + limit]
        return Page(
            items=items,
            total=len(self._snapshot.pending_exams),
            limit=limit,
            offset=offset,
        )

    def save_suggestion(self, draft: SuggestionDraft, thread_id: str) -> str:
        raise AssertionError("Tools são estritamente somente leitura: save_suggestion proibido")

    def set_suggestion_status(self, decision: SuggestionDecision) -> CareSuggestionItem:
        raise AssertionError(
            "Tools são estritamente somente leitura: set_suggestion_status proibido"
        )

    def create_alerts(self, drafts: Sequence[AlertDraft]) -> list[str]:
        raise AssertionError("Tools são estritamente somente leitura: create_alerts proibido")

    def list_alerts(
        self,
        limit: int = DEFAULT_PAGE_LIMIT,
        offset: int = 0,
        patient_code: str | None = None,
        unresolved_only: bool = False,
    ) -> Page[ClinicalAlertItem]:
        return Page(items=[], total=0, limit=limit, offset=offset)


class _FakeProtocolRetriever:
    """Implementação em memória determinística de `ProtocolRetrieverPort`."""

    def __init__(self, chunks: list[RetrievedChunk]) -> None:
        self._chunks = chunks
        self.queries: list[tuple[str, int]] = []

    def retrieve(
        self,
        query: str,
        k: int = 3,
        source_types: Sequence[ProtocolSourceType] | None = None,
    ) -> list[RetrievedChunk]:
        del source_types
        self.queries.append((query, k))
        return self._chunks[:k]

    def retrieve_with_stats(
        self,
        query: str,
        k: int = 3,
        source_types: Sequence[ProtocolSourceType] | None = None,
        expand: bool = False,
    ) -> RetrievalResult:
        del expand
        chunks = self.retrieve(query, k=k, source_types=source_types)
        return RetrievalResult(
            chunks=chunks,
            num_documents_retrieved=len(chunks),
            retrieval_time_s=0.01,
            top_score=chunks[0].score if chunks else 0.0,
            confidence="high" if chunks else "low",
            mode="hybrid",
        )


def _make_snapshot() -> PatientSnapshot:
    return PatientSnapshot(
        patient_code="PAC-007",
        birth_year=1979,
        sex="F",
        active_diagnoses=[
            ActiveDiagnosis(
                diagnosis_id="diag-001",
                icd10_code="N63",
                description="Nódulo mamário não especificado",
                diagnosed_at=date(2025, 10, 1),
            )
        ],
        pending_exams=[
            PendingExam(
                exam_id="exam-001",
                exam_type="Mamografia bilateral diagnóstica",
                status=ExamStatus.PENDING,
                requested_at=date(2026, 1, 10),
                due_date=date(2026, 2, 10),
            )
        ],
        recent_results=[
            RecentExamResult(
                exam_id="exam-002",
                exam_type="Ultrassonografia mamária",
                performed_at=date(2025, 12, 5),
                result_summary="Nódulo circunscrito BI-RADS 3",
                birads_category=3,
                is_critical=False,
            )
        ],
        active_medications=[
            ActiveMedication(
                medication_id="med-001",
                drug_name="Tamoxifeno",
                dosage="20 mg",
                frequency="1x/dia",
                started_at=date(2025, 11, 1),
            )
        ],
        risk_flags=["high_density_breast"],
    )


def _make_chunk() -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id="chk_0001",
        doc_id="doc_inca_2024",
        source_file="diretrizes_inca_mama.pdf",
        source_type="guideline",
        section_path="Rastreamento > BI-RADS 3",
        page_start=12,
        page_end=12,
        content="Achados provavelmente benignos (BI-RADS 3) requerem controle em 6 meses.",
        score=0.89,
        quarantined=False,
        corpus_version="v1.0.0",
    )


def _invoke_tool(tool: Any, kwargs: dict[str, Any]) -> Any:
    """Invoca StructuredTool (LangChain) ou callable compatível."""
    if hasattr(tool, "invoke"):
        return tool.invoke(kwargs)
    return tool(**kwargs)


# ================================================================================================
# 1. build_patient_tools (app/assistant/tools/patient_tools.py)
# ================================================================================================


class TestBuildPatientTools:
    """Valida criação exata das 4 tools read-only, regex PAC-NNN, schema seguro e auditoria."""

    def test_creates_exact_four_read_only_tools(self) -> None:
        # Arrange
        from app.assistant.tools.patient_tools import build_patient_tools

        records = _FakePatientRecords(_make_snapshot())
        retriever = _FakeProtocolRetriever([_make_chunk()])
        audit = AuditLogger(sinks=[_SpyAuditSink()])

        # Act
        tools = build_patient_tools(records, retriever, audit)

        # Assert
        expected_names = {
            "get_patient_snapshot",
            "list_pending_exams",
            "get_active_medications",
            "search_protocols",
        }
        assert len(tools) == 4
        assert {t.name for t in tools} == expected_names

    @pytest.mark.parametrize(
        "invalid_code",
        ["", "PAC-1", "PAC-12", "pac-007", "12345678901", "PAC-007; DROP TABLE patients"],
    )
    def test_patient_tools_reject_invalid_patient_code_via_args_schema(
        self, invalid_code: str
    ) -> None:
        # Arrange
        from app.assistant.tools.patient_tools import build_patient_tools

        records = _FakePatientRecords(_make_snapshot())
        retriever = _FakeProtocolRetriever([_make_chunk()])
        audit = AuditLogger(sinks=[_SpyAuditSink()])
        tools_by_name = {t.name: t for t in build_patient_tools(records, retriever, audit)}

        # Act & Assert
        for tool_name in (
            "get_patient_snapshot",
            "list_pending_exams",
            "get_active_medications",
        ):
            tool = tools_by_name[tool_name]
            with pytest.raises((ValidationError, ValueError)):
                _invoke_tool(tool, {"patient_code": invalid_code})

        assert records.calls == []

    def test_args_schemas_forbid_secret_credential_url_and_sql_fields(self) -> None:
        # Arrange
        from app.assistant.tools.patient_tools import build_patient_tools

        forbidden_terms = (
            "secret",
            "token",
            "password",
            "api_key",
            "credential",
            "url",
            "uri",
            "sql",
            "where",
            "table",
        )
        tools = build_patient_tools(
            _FakePatientRecords(_make_snapshot()),
            _FakeProtocolRetriever([_make_chunk()]),
            AuditLogger(sinks=[_SpyAuditSink()]),
        )

        # Act & Assert
        for tool in tools:
            assert tool.args_schema is not None
            schema = tool.args_schema.model_json_schema()
            field_names = [name.lower() for name in schema.get("properties", {}).keys()]
            for field_name in field_names:
                assert not any(term in field_name for term in forbidden_terms), (
                    f"Campo proibido '{field_name}' encontrado na tool '{tool.name}'"
                )

    def test_each_tool_executes_read_only_and_emits_tool_call_audit_event(self) -> None:
        # Arrange
        from app.assistant.tools.patient_tools import build_patient_tools

        sink = _SpyAuditSink()
        records = _FakePatientRecords(_make_snapshot())
        retriever = _FakeProtocolRetriever([_make_chunk()])
        audit = AuditLogger(sinks=[sink])
        tools_by_name = {t.name: t for t in build_patient_tools(records, retriever, audit)}

        # Act
        snapshot_out = _invoke_tool(
            tools_by_name["get_patient_snapshot"], {"patient_code": "PAC-007"}
        )
        exams_out = _invoke_tool(
            tools_by_name["list_pending_exams"], {"patient_code": "PAC-007"}
        )
        meds_out = _invoke_tool(
            tools_by_name["get_active_medications"], {"patient_code": "PAC-007"}
        )
        protocols_out = _invoke_tool(
            tools_by_name["search_protocols"], {"query": "conduta BI-RADS 3"}
        )

        # Assert
        assert snapshot_out is not None
        assert exams_out is not None
        assert meds_out is not None
        assert protocols_out is not None

        tool_events = [e for e in sink.events if e.event_type == AuditEventType.TOOL_CALL]
        assert len(tool_events) == 4
        audited_names = {e.payload.get("tool_name") for e in tool_events}
        assert audited_names == {
            "get_patient_snapshot",
            "list_pending_exams",
            "get_active_medications",
            "search_protocols",
        }
        # Minimização: nenhum identificador direto no retorno do snapshot
        serialized_snapshot = str(snapshot_out).lower()
        for forbidden_pii_key in ("cpf", "cns", "email", "telefone"):
            assert forbidden_pii_key not in serialized_snapshot


# ================================================================================================
# 2. ToolsDispatcher (app/assistant/tools/dispatcher.py)
# ================================================================================================


class TestToolsDispatcher:
    """Valida seleção estrita de tools por intenção (economia de tokens e menor privilégio)."""

    def test_selects_tools_strictly_by_intent(self) -> None:
        # Arrange
        from app.assistant.tools.dispatcher import ToolsDispatcher
        from app.assistant.tools.patient_tools import build_patient_tools

        tools = build_patient_tools(
            _FakePatientRecords(_make_snapshot()),
            _FakeProtocolRetriever([_make_chunk()]),
            AuditLogger(sinks=[_SpyAuditSink()]),
        )
        dispatcher = ToolsDispatcher(tools)

        # Act
        casual_tools = dispatcher.select(AnswerIntent.casual)
        refusal_tools = dispatcher.select(AnswerIntent.refusal)
        protocol_tools = dispatcher.select(AnswerIntent.protocol_question)
        patient_tools = dispatcher.select(AnswerIntent.patient_question)

        # Assert
        assert casual_tools is None
        assert refusal_tools is None

        assert protocol_tools is not None
        assert [t.name for t in protocol_tools] == ["search_protocols"]

        assert patient_tools is not None
        assert {t.name for t in patient_tools} == {
            "get_patient_snapshot",
            "list_pending_exams",
            "get_active_medications",
        }
