"""
==================================================================================================
MÓDULO: app/assistant/graph/nodes.py — Nós Determinísticos e Monitorados do Grafo LangGraph (F8)
==================================================================================================
Objetivo:
    Implementar o decorador de telemetria/resiliência `monitor_node` e a fábrica `make_nodes(deps)`
    com os 12 nós do fluxo clínico `patient_intake_flow` (ADR-004, F8 8.3):
      1. `load_patient_context`   7. `safety_review`
      2. `check_pending_exams`    8. `no_basis`
      3. `raise_alerts`           9. `escalate`
      4. `retrieve_protocols`    10. `human_approval` (interrupt HITL)
      5. `expand_search`         11. `persist_decision`
      6. `draft_care_suggestion` 12. `notify_team`

Regras inegociáveis:
    - P-040: `human_approval` não possui efeito colateral antes de `interrupt()`; `persist_decision`
      exige `reviewed_by` válido e é idempotente por `thread_id`.
    - P-043 / P-044: `FLOW_NODE` emite apenas metadados numéricos/estruturados (ZERO estado/PII).
    - P-045: alertas e interações medicamentosas são puramente determinísticos (fora do LLM).
    - P-055: nós de gravação e notificação são idempotentes sob reexecução do LangGraph.
==================================================================================================
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import wraps
from typing import Any, Final, Literal

from langgraph.errors import GraphBubbleUp, GraphInterrupt
from langgraph.types import interrupt

from app.assistant.errors import (
    AssistantDomainError,
    InvalidFlowStageError,
    PiiBlockedError,
)
from app.assistant.graph.alert_rules import critical_result_alerts, overdue_exam_alerts
from app.assistant.graph.interaction_rules import find_interactions
from app.assistant.graph.routing import _total_flow_cost_usd
from app.assistant.graph.state import FlowDependencies, IntakeState
from app.assistant.guardrails.output_guard import (
    PROVIDER_BLOCKED_FLAG,
    SYSTEM_PROMPT_LEAK_FLAG,
)
from app.assistant.guardrails.refusals import EDUCATIONAL_NOTICE
from app.assistant.schemas.answer import AnswerIntent, Citation, DraftAnswer
from app.assistant.schemas.audit import AuditEvent, AuditEventType
from app.assistant.schemas.flow import NodeError
from app.assistant.schemas.records import (
    AlertDraft,
    PatientSnapshot,
    PendingExam,
    SuggestionDecision,
    SuggestionDraft,
    SuggestionStatus,
)
from app.assistant.schemas.retrieval import RetrievalResult, RetrievedChunk
from app.core.trace import current_trace_id, new_trace_id

logger = logging.getLogger(__name__)

NODE_ERROR_CODE: Final[str] = "NODE_ERROR"
DEFAULT_RETRIEVAL_K: Final[int] = 3
EXPANDED_RETRIEVAL_K: Final[int] = 6
RAG_SLOW_THRESHOLD_S: Final[float] = 5.0

_VALID_ACTOR_ROLES: Final[frozenset[str]] = frozenset({"MEDICO", "ADMIN", "SYSTEM"})
_BLOCKING_GUARDRAIL_FLAGS: Final[frozenset[str]] = frozenset(
    {SYSTEM_PROMPT_LEAK_FLAG, PROVIDER_BLOCKED_FLAG, "NO_SOURCE_FALLBACK"}
)


def _run_maybe_async(value: Any) -> Any:
    """Executa corrotina de forma segura em contextos síncronos ou com event loop ativo."""
    if not inspect.isawaitable(value):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(value)
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, value).result()


def _resolve_actor_role(raw: Any) -> Literal["MEDICO", "ADMIN", "SYSTEM"]:
    value = str(raw or "SYSTEM").strip().upper()
    if value in _VALID_ACTOR_ROLES:
        return value  # type: ignore[return-value]
    return "SYSTEM"


def _emit_audit(audit: Any, event: AuditEvent) -> None:
    if audit is None:
        return
    if hasattr(audit, "emit"):
        audit.emit(event)
        return
    if hasattr(audit, "record"):
        audit.record(
            event.event_type,
            actor_id=event.actor_id,
            payload=event.payload,
            actor_role=event.actor_role,
            patient_code=event.patient_code,
            model=event.model,
            latency_ms=event.latency_ms,
            trace_id=event.trace_id,
        )


def _extract_last_usage(delta: Mapping[str, Any]) -> dict[str, Any]:
    usage_items = delta.get("llm_usage")
    if isinstance(usage_items, Sequence) and not isinstance(usage_items, (str, bytes)) and usage_items:
        last = usage_items[-1]
        if isinstance(last, Mapping):
            return dict(last)
    return {}


def _build_flow_node_payload(
    *,
    node_name: str,
    duration_ms: float,
    state: Mapping[str, Any],
    delta: Mapping[str, Any],
    status: str,
    error_code: str | None = None,
) -> dict[str, Any]:
    usage = _extract_last_usage(delta)
    payload: dict[str, Any] = {
        "node": node_name,
        "status": status,
        "duration_ms": round(duration_ms, 3),
        "revision_count": int(delta.get("revision_count", state.get("revision_count", 0)) or 0),
        "retrieval_attempts": int(
            delta.get("retrieval_attempts", state.get("retrieval_attempts", 0)) or 0
        ),
        "num_documents_retrieved": int(
            delta.get("num_documents_retrieved", state.get("num_documents_retrieved", 0)) or 0
        ),
        "retrieval_time_s": float(
            delta.get("retrieval_time_s", state.get("retrieval_time_s", 0.0)) or 0.0
        ),
        "retrieval_confidence": str(
            delta.get("retrieval_confidence", state.get("retrieval_confidence", "")) or ""
        ),
        "input_tokens": int(usage.get("input_tokens", 0) or 0),
        "output_tokens": int(usage.get("output_tokens", 0) or 0),
        "thinking_tokens": int(usage.get("thinking_tokens", 0) or 0),
        "estimated_cost_usd": float(usage.get("estimated_cost_usd", 0.0) or 0.0),
    }
    if error_code is not None:
        payload["error_code"] = error_code
    return payload


def _emit_flow_node_event(
    *,
    audit: Any,
    node_name: str,
    duration_ms: float,
    state: Mapping[str, Any],
    delta: Mapping[str, Any],
    status: str,
    error_code: str | None = None,
) -> None:
    payload = _build_flow_node_payload(
        node_name=node_name,
        duration_ms=duration_ms,
        state=state,
        delta=delta,
        status=status,
        error_code=error_code,
    )
    event = AuditEvent(
        trace_id=str(state.get("trace_id") or current_trace_id() or new_trace_id()),
        event_type=AuditEventType.FLOW_NODE,
        actor_id=str(state.get("actor") or "system"),
        actor_role=_resolve_actor_role(state.get("actor_role")),
        patient_code=state.get("patient_code"),
        payload=payload,
        latency_ms=round(duration_ms, 3),
        created_at=datetime.now(timezone.utc),
    )
    _emit_audit(audit, event)


def monitor_node(
    node_name: str,
    audit: Any,
) -> Callable[[Callable[[IntakeState], dict[str, Any]]], Callable[[IntakeState], dict[str, Any]]]:
    """
    Decorador único de observabilidade e resiliência para nós do LangGraph (F8 8.3).

    - Mede duração e emite `AuditEventType.FLOW_NODE` sem conteúdo de estado ou PII.
    - Propaga `GraphInterrupt`/`GraphBubbleUp` (HITL) e `AssistantDomainError` operacionais
      (ex.: `ModelLoadingError`, `AssistantUnavailableError`, `QuotaExceededError`,
      `BudgetExceededError`) para que o `FlowService` devolva `next_action="advance"`.
    - Captura `PiiBlockedError` (`real_data_suspected`) e exceções inesperadas (`NODE_ERROR`),
      retornando delta de escalonamento sem stack trace.
    """

    def decorator(
        fn: Callable[[IntakeState], dict[str, Any]],
    ) -> Callable[[IntakeState], dict[str, Any]]:
        @wraps(fn)
        def wrapped(state: IntakeState) -> dict[str, Any]:
            started = time.perf_counter()
            try:
                delta = fn(state)
            except (GraphInterrupt, GraphBubbleUp):
                duration_ms = (time.perf_counter() - started) * 1000.0
                _emit_flow_node_event(
                    audit=audit,
                    node_name=node_name,
                    duration_ms=duration_ms,
                    state=state,
                    delta={},
                    status="interrupted",
                )
                raise
            except PiiBlockedError as exc:
                duration_ms = (time.perf_counter() - started) * 1000.0
                error_delta: dict[str, Any] = {
                    "escalated": True,
                    "escalation_reason": "real_data_suspected",
                    "node_errors": [
                        NodeError(node=node_name, error_code=exc.code).model_dump(mode="json")
                    ],
                }
                _emit_flow_node_event(
                    audit=audit,
                    node_name=node_name,
                    duration_ms=duration_ms,
                    state=state,
                    delta=error_delta,
                    status="error",
                    error_code=exc.code,
                )
                return error_delta
            except AssistantDomainError as exc:
                duration_ms = (time.perf_counter() - started) * 1000.0
                _emit_flow_node_event(
                    audit=audit,
                    node_name=node_name,
                    duration_ms=duration_ms,
                    state=state,
                    delta={},
                    status="error",
                    error_code=exc.code,
                )
                raise
            except Exception:
                duration_ms = (time.perf_counter() - started) * 1000.0
                logger.warning("flow_node_unexpected_error node=%s error_code=%s", node_name, NODE_ERROR_CODE)
                error_delta = {
                    "escalated": True,
                    "escalation_reason": "node_error",
                    "node_errors": [
                        NodeError(node=node_name, error_code=NODE_ERROR_CODE).model_dump(mode="json")
                    ],
                }
                _emit_flow_node_event(
                    audit=audit,
                    node_name=node_name,
                    duration_ms=duration_ms,
                    state=state,
                    delta=error_delta,
                    status="error",
                    error_code=NODE_ERROR_CODE,
                )
                return error_delta

            duration_ms = (time.perf_counter() - started) * 1000.0
            _emit_flow_node_event(
                audit=audit,
                node_name=node_name,
                duration_ms=duration_ms,
                state=state,
                delta=delta,
                status="ok",
            )
            return delta

        return wrapped

    return decorator


def _parse_snapshot(raw: Any) -> PatientSnapshot:
    if isinstance(raw, PatientSnapshot):
        return raw
    return PatientSnapshot.model_validate(raw)


def _parse_pending_exams(state: IntakeState, snapshot: PatientSnapshot) -> list[PendingExam]:
    raw_exams = state.get("pending_exams")
    if not raw_exams:
        return list(snapshot.pending_exams)
    return [
        exam if isinstance(exam, PendingExam) else PendingExam.model_validate(exam)
        for exam in raw_exams
    ]


def _parse_alert(raw: Any) -> AlertDraft:
    if isinstance(raw, AlertDraft):
        return raw
    return AlertDraft.model_validate(raw)


def _parse_chunk(raw: Any) -> RetrievedChunk:
    if isinstance(raw, RetrievedChunk):
        return raw
    return RetrievedChunk.model_validate(raw)


def _parse_suggestion(raw: Any) -> SuggestionDraft:
    if isinstance(raw, SuggestionDraft):
        return raw
    return SuggestionDraft.model_validate(raw)


def _build_protocol_query(snapshot: PatientSnapshot) -> str:
    """Constrói consulta clínica determinística sem PII a partir do snapshot minimizado."""
    parts: list[str] = []
    for diag in snapshot.active_diagnoses:
        parts.append(f"{diag.icd10_code} {diag.description}")
    for res in snapshot.recent_results:
        birads = f" BI-RADS {res.birads_category}" if res.birads_category is not None else ""
        parts.append(f"{res.exam_type}{birads}")
    for exam in snapshot.pending_exams:
        parts.append(exam.exam_type)
    parts.extend(snapshot.risk_flags)
    query = " ".join(p.strip() for p in parts if p and p.strip())
    return query or "protocolo clinico oncologia mamaria conduta"


def _log_rag_anomalies(node_name: str, result: RetrievalResult) -> None:
    if result.num_documents_retrieved == 0:
        logger.warning("rag_anomaly node=%s reason=zero_documents", node_name)
    if result.retrieval_time_s > RAG_SLOW_THRESHOLD_S:
        logger.warning(
            "rag_anomaly node=%s reason=slow_retrieval retrieval_time_s=%.3f",
            node_name,
            result.retrieval_time_s,
        )
    if result.confidence == "low":
        logger.warning(
            "rag_anomaly node=%s reason=low_confidence top_score=%.4f",
            node_name,
            result.top_score,
        )


def _merge_chunks_by_id(
    existing_raw: Sequence[Any],
    new_chunks: Sequence[RetrievedChunk],
) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for item in existing_raw:
        chunk_dict = (
            item.model_dump(mode="json") if isinstance(item, RetrievedChunk) else dict(item)
        )
        chunk_id = str(chunk_dict.get("chunk_id", ""))
        if chunk_id and chunk_id not in merged:
            merged[chunk_id] = chunk_dict
    for chunk in new_chunks:
        if chunk.chunk_id not in merged:
            merged[chunk.chunk_id] = chunk.model_dump(mode="json")
    return list(merged.values())


def _extract_drafter_usage(
    drafter: Any,
    draft: SuggestionDraft,
    revision: int,
) -> dict[str, Any]:
    raw_usage = getattr(drafter, "last_usage", None)
    if raw_usage is None:
        return {
            "node": "draft_care_suggestion",
            "revision": revision,
            "llm_calls": 1,
            "input_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "cached_input_tokens": 0,
            "estimated_cost_usd": 0.0,
            "model_ref": draft.model_id or "unknown",
        }
    getter = (
        (lambda k, d=0: raw_usage.get(k, d))
        if isinstance(raw_usage, Mapping)
        else (lambda k, d=0: getattr(raw_usage, k, d))
    )
    return {
        "node": "draft_care_suggestion",
        "revision": revision,
        "llm_calls": 1,
        "input_tokens": int(getter("input_tokens", 0) or 0),
        "output_tokens": int(getter("output_tokens", 0) or 0),
        "thinking_tokens": int(getter("thinking_tokens", 0) or 0),
        "cached_input_tokens": int(getter("cached_input_tokens", 0) or 0),
        "estimated_cost_usd": float(getter("estimated_cost_usd", 0.0) or 0.0),
        "model_ref": draft.model_id or str(getter("model_ref", "unknown") or "unknown"),
    }


def _build_draft_answer(
    suggestion: SuggestionDraft,
    chunks: Sequence[RetrievedChunk],
) -> DraftAnswer:
    chunks_by_id = {c.chunk_id: c for c in chunks}
    citations: list[Citation] = []
    for chunk_id in suggestion.citations:
        chunk = chunks_by_id.get(chunk_id)
        if chunk is not None:
            citations.append(
                Citation(
                    source_type="protocol",
                    document=chunk.source_file,
                    page=chunk.page_start,
                    section=chunk.section_path,
                    chunk_id=chunk.chunk_id,
                    excerpt=chunk.content[:200],
                    score=chunk.score,
                )
            )
    return DraftAnswer(
        answer=suggestion.content,
        citations=citations,
        patient_data_used=[],
        intent=AnswerIntent.care_suggestion,
        requires_human_validation=True,
    )


def _dedupe_codes(codes: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for code in codes:
        if code and code not in seen:
            seen.add(code)
            result.append(code)
    return result


def make_nodes(deps: FlowDependencies) -> dict[str, Callable[[IntakeState], dict[str, Any]]]:
    """Cria os 12 nós do fluxo clínico com injeção de `deps` por closure e `monitor_node`."""

    @monitor_node("load_patient_context", deps.audit)
    def load_patient_context(state: IntakeState) -> dict[str, Any]:
        snapshot = deps.records.get_snapshot(state["patient_code"])
        snapshot_dict = snapshot.model_dump(mode="json")
        return {
            "snapshot": snapshot_dict,
            "pending_exams": list(snapshot_dict.get("pending_exams", [])),
            "stage": "context_loaded",
        }

    @monitor_node("check_pending_exams", deps.audit)
    def check_pending_exams(state: IntakeState) -> dict[str, Any]:
        if state.get("escalated") or state.get("node_errors"):
            return {"stage": "exams_checked"}
        snapshot = _parse_snapshot(state["snapshot"])
        exams = _parse_pending_exams(state, snapshot)
        thread_id = state.get("thread_id")
        overdue = overdue_exam_alerts(
            snapshot.patient_code,
            exams,
            today=deps.today_fn(),
            sla_days=deps.sla_days,
            thread_id=thread_id,
        )
        critical = critical_result_alerts(snapshot, thread_id=thread_id)
        alerts = [a.model_dump(mode="json") for a in (*overdue, *critical)]
        return {"alerts": alerts, "stage": "exams_checked"}

    @monitor_node("raise_alerts", deps.audit)
    def raise_alerts(state: IntakeState) -> dict[str, Any]:
        if state.get("escalated") or state.get("node_errors"):
            return {"stage": "alerts_raised"}
        raw_alerts = state.get("alerts") or ()
        deduped: dict[tuple[str, str, str], AlertDraft] = {}
        for item in raw_alerts:
            alert = _parse_alert(item)
            key = (alert.patient_code, alert.rule_code, alert.thread_id or "")
            deduped[key] = alert
        if deduped:
            deps.records.create_alerts(list(deduped.values()))
        return {"stage": "alerts_raised"}

    @monitor_node("retrieve_protocols", deps.audit)
    def retrieve_protocols(state: IntakeState) -> dict[str, Any]:
        if state.get("escalated") or state.get("node_errors"):
            return {"retrieval_confidence": "low", "stage": "protocols_retrieved"}
        snapshot = _parse_snapshot(state["snapshot"])
        query = _build_protocol_query(snapshot)
        result = deps.retriever.retrieve_with_stats(query, k=DEFAULT_RETRIEVAL_K, expand=False)
        _log_rag_anomalies("retrieve_protocols", result)
        return {
            "protocol_chunks": [c.model_dump(mode="json") for c in result.chunks],
            "retrieval_confidence": result.confidence,
            "retrieval_attempts": 1,
            "retrieval_time_s": float(result.retrieval_time_s),
            "num_documents_retrieved": int(result.num_documents_retrieved),
            "stage": "protocols_retrieved",
        }

    @monitor_node("expand_search", deps.audit)
    def expand_search(state: IntakeState) -> dict[str, Any]:
        snapshot = _parse_snapshot(state["snapshot"])
        query = _build_protocol_query(snapshot)
        result = deps.retriever.retrieve_with_stats(query, k=EXPANDED_RETRIEVAL_K, expand=True)
        _log_rag_anomalies("expand_search", result)
        merged = _merge_chunks_by_id(state.get("protocol_chunks") or (), result.chunks)
        attempts = int(state.get("retrieval_attempts") or 0) + 1
        return {
            "protocol_chunks": merged,
            "retrieval_confidence": result.confidence,
            "retrieval_attempts": attempts,
            "retrieval_time_s": float(result.retrieval_time_s),
            "num_documents_retrieved": len(merged),
            "stage": "search_expanded",
        }

    @monitor_node("draft_care_suggestion", deps.audit)
    def draft_care_suggestion(state: IntakeState) -> dict[str, Any]:
        snapshot = _parse_snapshot(state["snapshot"])
        chunks = [_parse_chunk(c) for c in state.get("protocol_chunks") or ()]
        is_revision = state.get("suggestion") is not None or bool(state.get("revision_reasons"))
        current_rev = int(state.get("revision_count") or 0)
        next_rev = current_rev + 1 if is_revision else current_rev
        raw_draft = _run_maybe_async(deps.drafter.draft(snapshot, chunks))
        draft = _parse_suggestion(raw_draft)
        usage = _extract_drafter_usage(deps.drafter, draft, next_rev)
        return {
            "suggestion": draft.model_dump(mode="json"),
            "revision_count": next_rev,
            "llm_usage": [usage],
            "stage": "suggestion_drafted",
        }

    @monitor_node("safety_review", deps.audit)
    def safety_review(state: IntakeState) -> dict[str, Any]:
        if state.get("escalated") or state.get("node_errors") or state.get("suggestion") is None:
            return {
                "guardrail_result": {"allowed": False, "reasons": [NODE_ERROR_CODE], "flags": []},
                "revision_reasons": [NODE_ERROR_CODE],
                "safety_passed": False,
                "safety_reasons": [NODE_ERROR_CODE],
                "educational_notice": EDUCATIONAL_NOTICE,
                "stage": "safety_reviewed",
            }
        snapshot = _parse_snapshot(state["snapshot"])
        suggestion = _parse_suggestion(state["suggestion"])
        chunks = [_parse_chunk(c) for c in state.get("protocol_chunks") or ()]
        reviewed = deps.output_guard.review(
            _build_draft_answer(suggestion, chunks),
            context={"model": suggestion.model_id or "unknown", "retrieved_ids": {c.chunk_id for c in chunks}},
        )
        interactions = find_interactions(snapshot.active_medications, reviewed.answer)
        raw_reasons: list[str] = []
        if reviewed.refusal_reason is not None:
            raw_reasons.append(reviewed.refusal_reason.value)
        raw_reasons.extend(f for f in reviewed.guardrail_flags if f in _BLOCKING_GUARDRAIL_FLAGS)
        raw_reasons.extend(finding.rule_code for finding in interactions)
        reasons = _dedupe_codes(raw_reasons)
        passed = not reasons
        updated = suggestion.model_copy(update={"content": reviewed.answer})
        return {
            "suggestion": updated.model_dump(mode="json"),
            "educational_notice": reviewed.educational_notice or EDUCATIONAL_NOTICE,
            "guardrail_result": {
                "allowed": passed,
                "reasons": reasons,
                "flags": list(reviewed.guardrail_flags),
            },
            "revision_reasons": reasons,
            "safety_passed": passed,
            "safety_reasons": reasons,
            "stage": "safety_reviewed",
        }

    @monitor_node("no_basis", deps.audit)
    def no_basis(state: IntakeState) -> dict[str, Any]:
        del state
        return {
            "stage": "no_basis",
            "suggestion": None,
            "educational_notice": EDUCATIONAL_NOTICE,
        }

    @monitor_node("escalate", deps.audit)
    def escalate(state: IntakeState) -> dict[str, Any]:
        reason = state.get("escalation_reason")
        if not reason:
            if state.get("node_errors"):
                reason = "node_error"
            elif _total_flow_cost_usd(state) >= deps.max_flow_cost_usd:
                reason = "cost_cap"
            else:
                reason = "max_revisions"
        return {
            "stage": "escalated",
            "escalated": True,
            "escalation_reason": reason,
            "educational_notice": state.get("educational_notice") or EDUCATIONAL_NOTICE,
        }

    @monitor_node("human_approval", deps.audit)
    def human_approval(state: IntakeState) -> dict[str, Any]:
        # ZERO efeito colateral antes de `interrupt()` (P-040 / P-055).
        decision_payload = interrupt(
            {
                "suggestion": state.get("suggestion"),
                "alerts": list(state.get("alerts") or ()),
            }
        )
        approval = (
            dict(decision_payload)
            if isinstance(decision_payload, Mapping)
            else {"decision": decision_payload}
        )
        return {"approval": approval, "stage": "decided"}

    @monitor_node("persist_decision", deps.audit)
    def persist_decision(state: IntakeState) -> dict[str, Any]:
        approval = state.get("approval")
        if not isinstance(approval, Mapping):
            raise InvalidFlowStageError("Decisão humana ausente para persistência.")
        reviewed_by = str(approval.get("reviewed_by") or "").strip()
        if not reviewed_by:
            raise InvalidFlowStageError("Identificação do médico revisor (reviewed_by) é obrigatória.")
        if state.get("decision_status") is not None and state.get("suggestion_id") is not None:
            return {"stage": "decision_persisted"}
        status = SuggestionStatus(str(approval.get("decision") or "").strip().upper())
        if status not in (SuggestionStatus.APROVADA, SuggestionStatus.REJEITADA):
            raise InvalidFlowStageError("Decisão médica deve ser APROVADA ou REJEITADA.")
        thread_id = str(state.get("thread_id") or "")
        suggestion_id = state.get("suggestion_id")
        if not suggestion_id:
            draft = _parse_suggestion(state["suggestion"])
            suggestion_id = deps.records.save_suggestion(draft, thread_id)
        comment = approval.get("comment")
        deps.records.set_suggestion_status(
            SuggestionDecision(
                suggestion_id=suggestion_id,
                status=status,
                reviewed_by=reviewed_by,
                comment=str(comment) if comment is not None else None,
            )
        )
        return {
            "suggestion_id": suggestion_id,
            "decision_status": status.value,
            "stage": "decision_persisted",
        }

    @monitor_node("notify_team", deps.audit)
    def notify_team(state: IntakeState) -> dict[str, Any]:
        if state.get("stage") == "done":
            return {"stage": "done"}
        trace_id = str(state.get("trace_id") or current_trace_id() or new_trace_id())
        actor_id = str(state.get("actor") or "system")
        actor_role = _resolve_actor_role(state.get("actor_role"))
        now = datetime.now(timezone.utc)
        if state.get("decision_status"):
            approval_data = state.get("approval") if isinstance(state.get("approval"), dict) else {}
            decision_actor = str(approval_data.get("reviewed_by") or actor_id)
            decision_role = _resolve_actor_role(approval_data.get("actor_role") or actor_role)
            _emit_audit(
                deps.audit,
                AuditEvent(
                    trace_id=trace_id,
                    event_type=AuditEventType.HUMAN_DECISION,
                    actor_id=decision_actor,
                    actor_role=decision_role,
                    patient_code=state.get("patient_code"),
                    payload={
                        "thread_id": state.get("thread_id"),
                        "suggestion_id": state.get("suggestion_id"),
                        "decision": state.get("decision_status"),
                    },
                    created_at=now,
                ),
            )
        alerts = state.get("alerts") or ()
        if alerts:
            _emit_audit(
                deps.audit,
                AuditEvent(
                    trace_id=trace_id,
                    event_type=AuditEventType.ALERT_RAISED,
                    actor_id=actor_id,
                    actor_role=actor_role,
                    patient_code=state.get("patient_code"),
                    payload={
                        "thread_id": state.get("thread_id"),
                        "entity_count": len(alerts),
                    },
                    created_at=now,
                ),
            )
        return {"stage": "done"}

    return {
        "load_patient_context": load_patient_context,
        "check_pending_exams": check_pending_exams,
        "raise_alerts": raise_alerts,
        "retrieve_protocols": retrieve_protocols,
        "expand_search": expand_search,
        "draft_care_suggestion": draft_care_suggestion,
        "safety_review": safety_review,
        "no_basis": no_basis,
        "escalate": escalate,
        "human_approval": human_approval,
        "persist_decision": persist_decision,
        "notify_team": notify_team,
    }
