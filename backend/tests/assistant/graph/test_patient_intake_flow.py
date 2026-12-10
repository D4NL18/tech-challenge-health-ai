"""
==================================================================================================
TESTES: tests/assistant/graph/test_patient_intake_flow.py — Fluxo LangGraph, HITL, Segurança e F8
==================================================================================================
Cobertura (Fase F8 — Rodada R4b):
    - Cenários de SEED_SCENARIOS sobre `SqlPatientRecords` + `sqlite_session` seedada:
        * PAC-006 (BI-RADS 4 sem conduta): alerta HIGH, pausa antes do LLM, sugestão com
          `educational_notice`, aprovação humana e persistência com `reviewed_by`.
        * Rejeição humana com comentário (`REJEITADA`).
        * PAC-021 (tamoxifeno + fluoxetina): 2 revisões (3 chamadas ao drafter) -> escalonamento
          por `max_revisions`.
        * Retriever com confiança `"medium"` permanente -> exatamente 2 buscas (`retrieve_protocols`
          + `expand_search`) -> `no_basis` (0 chamadas ao drafter).
        * Retriever com 0 documentos -> `no_basis` direto (0 chamadas ao drafter).
    - Propriedade HITL (Audit 5): única aresta que entra em `persist_decision` sai de
      `human_approval`.
    - Retomada após reconstruir o grafo + `FlowService` com o mesmo checkpointer (Audit 8).
    - Erros e idempotência do `FlowService`: `FlowNotFoundError` (`AST-020`),
      `InvalidFlowStageError` (`AST-027`, 409), `DuplicateDecisionError` (`AST-028`, 409),
      `ModelLoadingError` (`AST-022`, sem retry interno) e exceção inesperada em nó (`NODE_ERROR`,
      `escalated=True`, sem stack trace).
    - Segurança & PII (Audit 15, 17): estado do checkpoint livre de PII (`matches_any_pii`),
      checagem AST proibindo `MemorySaver` em `backend/app/assistant/graph/`, e fail-closed em
      `build_checkpointer(None)` / `build_checkpointer("")`.
    - Regressão de diagrama (8.7): `export_mermaid(graph)` idêntico a
      `docs/fase3/diagramas/patient_intake_flow.mmd`.
==================================================================================================
"""

from __future__ import annotations

import ast
import json
import uuid
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.assistant.errors import (
    DuplicateDecisionError,
    FlowNotFoundError,
    InvalidFlowStageError,
    ModelLoadingError,
)
from app.assistant.graph.checkpointing import build_checkpointer
from app.assistant.graph.export_diagram import export_mermaid
from app.assistant.graph.nodes import NODE_ERROR_CODE
from app.assistant.graph.patient_intake_flow import build_patient_intake_graph
from app.assistant.graph.state import FlowDependencies
from app.assistant.guardrails.output_guard import OutputGuard
from app.assistant.guardrails.refusals import EDUCATIONAL_NOTICE
from app.assistant.schemas.audit import AuditEvent, AuditEventType
from app.assistant.schemas.flow import DecisionCommand, NodeError
from app.assistant.schemas.records import (
    AlertSeverity,
    PatientSnapshot,
    SuggestionDraft,
    SuggestionStatus,
)
from app.assistant.schemas.retrieval import RetrievalConfidence, RetrievalResult, RetrievedChunk
from app.core.pii_patterns import matches_any_pii
from app.db.models import Base, CareSuggestion
from app.db.seed import seed_database
from app.repositories.records_adapter import SqlPatientRecords
from app.services.flow_service import FlowService

FIXED_TODAY = date(2026, 6, 15)
REPO_ROOT = Path(__file__).resolve().parents[4]
GRAPH_SRC_DIR = REPO_ROOT / "backend" / "app" / "assistant" / "graph"
DIAGRAM_PATH = REPO_ROOT / "docs" / "fase3" / "diagramas" / "patient_intake_flow.mmd"

_STRUCTURED_DATE_KEYS = frozenset(
    {"requested_at", "due_date", "performed_at", "diagnosed_at", "started_at"}
)
_FORBIDDEN_PII_KEYS = frozenset(
    {"cpf", "cns", "rg", "full_name", "name", "email", "phone", "address", "birth_date"}
)


def _sample_chunk(
    chunk_id: str = "proto-birads4-01",
    score: float = 0.91,
) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id,
        doc_id="doc-inca-mama-2025",
        source_file="protocolo_oncologia_mamaria.md",
        source_type="internal_protocol",
        section_path="BI-RADS 4 / Conduta",
        page_start=12,
        page_end=13,
        content=(
            "Achados mamograficos categoria BI-RADS 4 requerem avaliacao mastologica prioritaria "
            "para indicacao de biopsia percutanea guiada por imagem conforme protocolo institucional."
        ),
        score=score,
        quarantined=False,
        corpus_version="v1",
    )


class FakeProtocolRetriever:
    """Fake determinístico do `ProtocolRetrieverPort` com registro de chamadas."""

    def __init__(
        self,
        *,
        confidence: RetrievalConfidence = "high",
        chunks: Sequence[RetrievedChunk] | None = None,
        error: Exception | None = None,
    ) -> None:
        self._confidence = confidence
        self._chunks = list(chunks) if chunks is not None else [_sample_chunk()]
        self._error = error
        self.calls: list[dict[str, Any]] = []

    @property
    def call_count(self) -> int:
        return len(self.calls)

    def retrieve(self, query: str, k: int = 3) -> list[RetrievedChunk]:
        return self.retrieve_with_stats(query, k=k, expand=False).chunks

    def retrieve_with_stats(
        self,
        query: str,
        *,
        k: int = 3,
        expand: bool = False,
    ) -> RetrievalResult:
        self.calls.append({"query": query, "k": k, "expand": expand})
        if self._error is not None:
            raise self._error
        returned = list(self._chunks[:k])
        top_score = max((c.score for c in returned), default=0.0)
        return RetrievalResult(
            chunks=returned,
            num_documents_retrieved=len(returned),
            retrieval_time_s=0.02,
            top_score=top_score,
            confidence=self._confidence,
            mode="hybrid",
            expanded=expand,
        )


class FakeCareSuggestionDrafter:
    """Fake determinístico do `CareSuggestionDrafterPort` sem chamada a LLM real."""

    def __init__(
        self,
        *,
        content: str | None = None,
        error: Exception | None = None,
        cost_per_call: float = 0.001,
    ) -> None:
        self._content = content or (
            "Considerar avaliacao mastologica prioritaria para discutir indicacao de biopsia "
            "percutanea guiada por imagem conforme protocolo institucional."
        )
        self._error = error
        self._cost_per_call = cost_per_call
        self.call_count: int = 0
        self.last_usage: dict[str, Any] | None = None

    def draft(
        self,
        snapshot: PatientSnapshot,
        chunks: Sequence[RetrievedChunk],
    ) -> SuggestionDraft:
        self.call_count += 1
        if self._error is not None:
            raise self._error
        self.last_usage = {
            "input_tokens": 180,
            "output_tokens": 90,
            "thinking_tokens": 0,
            "cached_input_tokens": 0,
            "estimated_cost_usd": self._cost_per_call,
            "model_ref": "fake-clinical-model",
        }
        return SuggestionDraft(
            patient_code=snapshot.patient_code,
            content=self._content,
            citations=[chunk.chunk_id for chunk in chunks[:1]],
            requires_human_validation=True,
            model_id="fake-clinical-model",
        )


class InMemoryAuditSink:
    """Sink de auditoria em memória para inspeção dos eventos `FLOW_NODE` e decisões."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def emit(self, event: AuditEvent) -> None:
        self.events.append(event)

    def executed_nodes(self) -> list[str]:
        return [
            str(e.payload.get("node"))
            for e in self.events
            if e.event_type == AuditEventType.FLOW_NODE
        ]


@pytest.fixture
def seeded_records(sqlite_session: Session) -> SqlPatientRecords:
    """Cria schema em SQLite em memória, popula `SEED_SCENARIOS` e retorna `SqlPatientRecords`."""
    Base.metadata.create_all(sqlite_session.get_bind())
    seed_database(sqlite_session)
    sqlite_session.commit()
    return SqlPatientRecords(sqlite_session)


@pytest.fixture
def flow_harness(
    seeded_records: SqlPatientRecords,
) -> Callable[..., tuple[FlowService, Any, MemorySaver, FakeProtocolRetriever, FakeCareSuggestionDrafter, InMemoryAuditSink]]:
    """Fábrica de `(FlowService, graph, checkpointer, retriever, drafter, audit)` com `MemorySaver`."""

    def _build(
        *,
        retriever: FakeProtocolRetriever | None = None,
        drafter: FakeCareSuggestionDrafter | None = None,
        checkpointer: MemorySaver | None = None,
        audit: InMemoryAuditSink | None = None,
        max_flow_cost_usd: float = 0.05,
    ) -> tuple[
        FlowService,
        Any,
        MemorySaver,
        FakeProtocolRetriever,
        FakeCareSuggestionDrafter,
        InMemoryAuditSink,
    ]:
        ret = retriever or FakeProtocolRetriever(confidence="high")
        drf = drafter or FakeCareSuggestionDrafter()
        aud = audit or InMemoryAuditSink()
        cp = checkpointer or MemorySaver()
        deps = FlowDependencies(
            records=seeded_records,
            retriever=ret,
            drafter=drf,
            output_guard=OutputGuard(),
            audit=aud,
            max_flow_cost_usd=max_flow_cost_usd,
            today_fn=lambda: FIXED_TODAY,
        )
        graph = build_patient_intake_graph(deps, cp)
        service = FlowService(graph)
        return service, graph, cp, ret, drf, aud

    return _build


def _strip_structured_dates(obj: Any) -> Any:
    """Remove apenas campos estruturados de data ISO (ex.: `requested_at`) para checar PII livre."""
    if isinstance(obj, dict):
        return {
            key: _strip_structured_dates(value)
            for key, value in obj.items()
            if key not in _STRUCTURED_DATE_KEYS
        }
    if isinstance(obj, list):
        return [_strip_structured_dates(item) for item in obj]
    return obj


def _collect_all_keys(obj: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for key, value in obj.items():
            keys.add(str(key))
            keys.update(_collect_all_keys(value))
    elif isinstance(obj, list):
        for item in obj:
            keys.update(_collect_all_keys(item))
    return keys


# --------------------------------------------------------------------------------------------------
# 1. Cenários SEED_SCENARIOS (PAC-006, rejeição, PAC-021, confiança medium, 0 docs)
# --------------------------------------------------------------------------------------------------


def test_pac006_birads4_full_approval_flow_persists_reviewed_by(
    flow_harness: Callable[..., Any],
    sqlite_session: Session,
) -> None:
    service, _graph, _cp, retriever, drafter, _audit = flow_harness()

    # Passo 1: start_intake executa contexto, exames, alertas e RAG sem chamar LLM.
    started = service.start_intake("PAC-006", actor_id="med-01", actor_role="MEDICO")
    assert started.patient_code == "PAC-006"
    assert started.next_action == "advance"
    assert started.educational_notice == EDUCATIONAL_NOTICE
    assert drafter.call_count == 0
    assert retriever.call_count == 1
    assert any(alert.severity == AlertSeverity.HIGH for alert in started.alerts)

    # Passo 2: advance gera sugestão, revisa segurança e pausa em human_approval.
    drafted = service.advance(started.thread_id, actor_id="med-01")
    assert drafted.next_action == "await_human"
    assert drafted.suggestion is not None
    assert drafted.educational_notice == EDUCATIONAL_NOTICE
    assert drafted.decision_status is None
    assert drafter.call_count == 1
    assert drafted.usage_total.llm_calls == 1

    # Passo 3: decisão humana APROVADA persiste no banco com reviewed_by.
    decided = service.decide(
        started.thread_id,
        DecisionCommand(decision="APROVADA", comment="Conduta alinhada ao protocolo."),
        actor_id="med-01",
        actor_role="MEDICO",
    )
    assert decided.decision_status == SuggestionStatus.APROVADA
    assert decided.next_action == "done"
    assert decided.suggestion_id is not None
    assert decided.educational_notice == EDUCATIONAL_NOTICE

    persisted = sqlite_session.scalar(
        select(CareSuggestion).where(CareSuggestion.id == uuid.UUID(decided.suggestion_id))
    )
    assert persisted is not None
    assert persisted.status == SuggestionStatus.APROVADA
    assert persisted.reviewed_by == "med-01"
    assert persisted.review_comment == "Conduta alinhada ao protocolo."
    assert persisted.thread_id == started.thread_id


def test_reject_decision_with_comment_persists_rejeitada(
    flow_harness: Callable[..., Any],
    sqlite_session: Session,
) -> None:
    service, _graph, _cp, _retriever, _drafter, _audit = flow_harness()

    started = service.start_intake("PAC-006", actor_id="med-02", actor_role="MEDICO")
    drafted = service.advance(started.thread_id, actor_id="med-02")
    assert drafted.next_action == "await_human"

    decided = service.decide(
        started.thread_id,
        DecisionCommand(decision="REJEITADA", comment="Preferencia por ultrassonografia complementar."),
        actor_id="med-02",
        actor_role="MEDICO",
    )
    assert decided.decision_status == SuggestionStatus.REJEITADA
    assert decided.next_action == "done"
    assert decided.suggestion_id is not None

    persisted = sqlite_session.scalar(
        select(CareSuggestion).where(CareSuggestion.id == uuid.UUID(decided.suggestion_id))
    )
    assert persisted is not None
    assert persisted.status == SuggestionStatus.REJEITADA
    assert persisted.reviewed_by == "med-02"
    assert persisted.review_comment == "Preferencia por ultrassonografia complementar."


def test_pac021_tamoxifeno_fluoxetina_escalates_after_max_revisions(
    flow_harness: Callable[..., Any],
) -> None:
    service, _graph, _cp, _retriever, drafter, _audit = flow_harness()

    started = service.start_intake("PAC-021", actor_id="med-01", actor_role="MEDICO")
    assert started.next_action == "advance"
    assert drafter.call_count == 0

    # Geração inicial (chamada 1, revision_count=0) -> safety reprova por CYP2D6 -> volta ao draft.
    step1 = service.advance(started.thread_id, actor_id="med-01")
    assert step1.next_action == "advance"
    assert step1.revision_count == 0
    assert step1.escalated is False
    assert drafter.call_count == 1

    # Revisão 1 (chamada 2, revision_count=1) -> safety reprova -> volta ao draft.
    step2 = service.advance(started.thread_id, actor_id="med-01")
    assert step2.next_action == "advance"
    assert step2.revision_count == 1
    assert step2.escalated is False
    assert drafter.call_count == 2

    # Revisão 2 (chamada 3, revision_count=2) -> teto atingido -> escalate -> notify_team -> done.
    step3 = service.advance(started.thread_id, actor_id="med-01")
    assert step3.next_action == "done"
    assert step3.revision_count == 2
    assert step3.escalated is True
    assert step3.escalation_reason == "max_revisions"
    assert drafter.call_count == 3


def test_retriever_permanent_medium_confidence_runs_two_searches_then_no_basis(
    flow_harness: Callable[..., Any],
) -> None:
    medium_retriever = FakeProtocolRetriever(
        confidence="medium",
        chunks=[_sample_chunk("proto-med-01", score=0.62)],
    )
    service, _graph, _cp, retriever, drafter, audit = flow_harness(retriever=medium_retriever)

    status = service.start_intake("PAC-006", actor_id="med-01", actor_role="MEDICO")

    assert status.next_action == "done"
    assert status.suggestion is None
    assert status.educational_notice == EDUCATIONAL_NOTICE
    assert retriever.call_count == 2
    assert retriever.calls[0]["expand"] is False
    assert retriever.calls[1]["expand"] is True
    assert drafter.call_count == 0
    executed = audit.executed_nodes()
    assert "retrieve_protocols" in executed
    assert "expand_search" in executed
    assert "no_basis" in executed
    assert "draft_care_suggestion" not in executed


def test_retriever_zero_docs_routes_directly_to_no_basis_without_drafter(
    flow_harness: Callable[..., Any],
) -> None:
    empty_retriever = FakeProtocolRetriever(confidence="low", chunks=[])
    service, _graph, _cp, retriever, drafter, audit = flow_harness(retriever=empty_retriever)

    status = service.start_intake("PAC-006", actor_id="med-01", actor_role="MEDICO")

    assert status.next_action == "done"
    assert status.suggestion is None
    assert status.educational_notice == EDUCATIONAL_NOTICE
    assert retriever.call_count == 1
    assert drafter.call_count == 0
    executed = audit.executed_nodes()
    assert "retrieve_protocols" in executed
    assert "no_basis" in executed
    assert "expand_search" not in executed
    assert "draft_care_suggestion" not in executed


# --------------------------------------------------------------------------------------------------
# 2. Propriedade HITL (Audit 5) e Retomada após Reconstrução do Grafo (Audit 8)
# --------------------------------------------------------------------------------------------------


def test_hitl_invariant_only_human_approval_reaches_persist_decision(
    flow_harness: Callable[..., Any],
) -> None:
    _service, graph, _cp, _retriever, _drafter, _audit = flow_harness()

    edges = graph.get_graph().edges
    incoming_to_persist = {edge.source for edge in edges if edge.target == "persist_decision"}
    assert incoming_to_persist == {"human_approval"}


def test_resume_after_rebuilding_graph_and_service_with_same_checkpointer(
    flow_harness: Callable[..., Any],
    sqlite_session: Session,
) -> None:
    service_v1, _graph_v1, shared_checkpointer, _ret, _drf, _aud = flow_harness()

    started = service_v1.start_intake("PAC-006", actor_id="med-01", actor_role="MEDICO")
    paused = service_v1.advance(started.thread_id, actor_id="med-01")
    assert paused.next_action == "await_human"

    # Reconstrói grafo e FlowService do zero reutilizando apenas o checkpointer.
    service_v2, _graph_v2, _cp2, _ret2, _drf2, _aud2 = flow_harness(
        checkpointer=shared_checkpointer
    )
    resumed_status = service_v2.get_status(started.thread_id)
    assert resumed_status.next_action == "await_human"
    assert resumed_status.patient_code == "PAC-006"

    decided = service_v2.decide(
        started.thread_id,
        DecisionCommand(decision="APROVADA", comment="Retomado apos reinicio."),
        actor_id="med-03",
        actor_role="MEDICO",
    )
    assert decided.decision_status == SuggestionStatus.APROVADA
    assert decided.next_action == "done"
    assert decided.suggestion_id is not None

    persisted = sqlite_session.scalar(
        select(CareSuggestion).where(CareSuggestion.id == uuid.UUID(decided.suggestion_id))
    )
    assert persisted is not None
    assert persisted.reviewed_by == "med-03"


# --------------------------------------------------------------------------------------------------
# 3. Erros e Idempotência do FlowService
# --------------------------------------------------------------------------------------------------


def test_flow_service_missing_thread_raises_flow_not_found_ast020(
    flow_harness: Callable[..., Any],
) -> None:
    service, _graph, _cp, _ret, _drf, _aud = flow_harness()
    missing_id = "00000000-0000-4000-8000-000000000999"

    with pytest.raises(FlowNotFoundError) as exc_status:
        service.get_status(missing_id)
    assert exc_status.value.code == "AST-020"
    assert exc_status.value.http_status == 404

    with pytest.raises(FlowNotFoundError) as exc_advance:
        service.advance(missing_id, actor_id="med-01")
    assert exc_advance.value.code == "AST-020"

    with pytest.raises(FlowNotFoundError) as exc_decide:
        service.decide(missing_id, DecisionCommand(decision="APROVADA"), actor_id="med-01")
    assert exc_decide.value.code == "AST-020"


def test_advance_while_await_human_raises_invalid_flow_stage_ast027(
    flow_harness: Callable[..., Any],
) -> None:
    service, _graph, _cp, _ret, _drf, _aud = flow_harness()

    started = service.start_intake("PAC-006", actor_id="med-01", actor_role="MEDICO")
    paused = service.advance(started.thread_id, actor_id="med-01")
    assert paused.next_action == "await_human"

    with pytest.raises(InvalidFlowStageError) as exc_info:
        service.advance(started.thread_id, actor_id="med-01")
    assert exc_info.value.code == "AST-027"
    assert exc_info.value.http_status == 409


def test_decide_twice_raises_duplicate_decision_ast028(
    flow_harness: Callable[..., Any],
) -> None:
    service, _graph, _cp, _ret, _drf, _aud = flow_harness()

    started = service.start_intake("PAC-006", actor_id="med-01", actor_role="MEDICO")
    service.advance(started.thread_id, actor_id="med-01")
    first = service.decide(
        started.thread_id,
        DecisionCommand(decision="APROVADA"),
        actor_id="med-01",
        actor_role="MEDICO",
    )
    assert first.decision_status == SuggestionStatus.APROVADA

    with pytest.raises(DuplicateDecisionError) as exc_info:
        service.decide(
            started.thread_id,
            DecisionCommand(decision="REJEITADA"),
            actor_id="med-01",
            actor_role="MEDICO",
        )
    assert exc_info.value.code == "AST-028"
    assert exc_info.value.http_status == 409


def test_model_loading_error_propagates_without_internal_retry(
    flow_harness: Callable[..., Any],
) -> None:
    loading_drafter = FakeCareSuggestionDrafter(error=ModelLoadingError(retry_after_s=15))
    service, _graph, _cp, _ret, drafter, _aud = flow_harness(drafter=loading_drafter)

    started = service.start_intake("PAC-006", actor_id="med-01", actor_role="MEDICO")
    assert started.next_action == "advance"

    with pytest.raises(ModelLoadingError) as exc_info:
        service.advance(started.thread_id, actor_id="med-01")

    assert exc_info.value.code == "AST-022"
    assert exc_info.value.http_status == 503
    assert drafter.call_count == 1


def test_unexpected_node_exception_escalates_with_sanitized_node_error(
    flow_harness: Callable[..., Any],
) -> None:
    secret_detail = "segredo_interno_stack_trace_nao_vazar"
    failing_drafter = FakeCareSuggestionDrafter(error=RuntimeError(secret_detail))
    service, _graph, _cp, _ret, _drf, _aud = flow_harness(drafter=failing_drafter)

    started = service.start_intake("PAC-006", actor_id="med-01", actor_role="MEDICO")
    result = service.advance(started.thread_id, actor_id="med-01")

    assert result.escalated is True
    assert result.escalation_reason == "node_error"
    assert result.next_action == "done"
    assert NodeError(node="draft_care_suggestion", error_code=NODE_ERROR_CODE) in result.node_errors

    serialized = json.dumps(result.model_dump(mode="json"), ensure_ascii=False)
    assert secret_detail not in serialized
    assert "Traceback" not in serialized
    assert "RuntimeError" not in serialized


# --------------------------------------------------------------------------------------------------
# 4. Segurança & PII (Audit 15, 17)
# --------------------------------------------------------------------------------------------------


def test_checkpoint_state_values_contain_zero_pii(
    flow_harness: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # UUIDs determinísticos evitam colisões aleatórias de dígitos com regex (ex.: CEP/placa).
    uuids = iter(
        [
            uuid.UUID("a1b2c3d4-a1b2-4a1b-8a1b-a1b2c3d4e5f1"),
            uuid.UUID("a1b2c3d4-a1b2-4a1b-8a1b-a1b2c3d4e5f2"),
        ]
    )
    monkeypatch.setattr("app.services.flow_service.uuid.uuid4", lambda: next(uuids))

    service, graph, _cp, _ret, _drf, _aud = flow_harness()
    started = service.start_intake("PAC-006", actor_id="med-01", actor_role="MEDICO")
    service.advance(started.thread_id, actor_id="med-01")

    state_snapshot = graph.get_state({"configurable": {"thread_id": started.thread_id}})
    state_values = dict(state_snapshot.values)

    all_keys = _collect_all_keys(state_values)
    assert all_keys.isdisjoint(_FORBIDDEN_PII_KEYS)

    sanitized_for_pii_scan = _strip_structured_dates(state_values)
    serialized = json.dumps(sanitized_for_pii_scan, ensure_ascii=False, default=str)
    assert matches_any_pii(serialized) is False


def test_production_graph_modules_never_import_memory_saver() -> None:
    py_files = sorted(GRAPH_SRC_DIR.rglob("*.py"))
    assert py_files, f"Nenhum arquivo .py encontrado em {GRAPH_SRC_DIR}"

    violations: list[str] = []
    for file_path in py_files:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if "MemorySaver" in alias.name or "langgraph.checkpoint.memory" in alias.name:
                        violations.append(f"{file_path.name}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if "langgraph.checkpoint.memory" in module:
                    violations.append(f"{file_path.name}:{node.lineno}: from {module}")
                for alias in node.names:
                    if alias.name == "MemorySaver":
                        violations.append(f"{file_path.name}:{node.lineno}: import {alias.name}")

    assert violations == [], f"MemorySaver proibido em código produtivo: {violations}"


@pytest.mark.parametrize("invalid_url", [None, "", "   "])
def test_build_checkpointer_rejects_missing_or_blank_database_url(invalid_url: str | None) -> None:
    with pytest.raises(ValueError, match="database_url"):
        build_checkpointer(invalid_url)


# --------------------------------------------------------------------------------------------------
# 5. Regressão de Diagrama Mermaid (F8 8.7)
# --------------------------------------------------------------------------------------------------


def test_exported_mermaid_diagram_matches_committed_artifact(
    flow_harness: Callable[..., Any],
) -> None:
    _service, graph, _cp, _ret, _drf, _aud = flow_harness()

    assert DIAGRAM_PATH.exists(), f"Diagrama não encontrado em {DIAGRAM_PATH}"
    expected = DIAGRAM_PATH.read_text(encoding="utf-8")
    actual = export_mermaid(graph)
    assert actual == expected
