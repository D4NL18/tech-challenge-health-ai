"""
==================================================================================================
MÓDULO: app/services/flow_service.py — Serviço de Orquestração dos Fluxos LangGraph (F8 8.6)
==================================================================================================
Objetivo:
    Expor as operações de ciclo de vida do fluxo clínico de admissão com execução em passos
    (ADR-004 Adendo 3, D16, P-040, P-055):
      - `start_intake`: cria `thread_id` no servidor (`uuid4`), executa contexto/exames/alertas/RAG
        sem chamar o LLM e pausa em `interrupt_before=["draft_care_suggestion"]` (ou conclui em
        `no_basis`/`escalate`).
      - `get_status`: projeta o estado do checkpointer em `FlowStatus` seguro (sem PII e sempre
        com `educational_notice`).
      - `advance`: executa exatamente um passo de geração + `safety_review`, propagando erros
        de LLM (`AST-021`, `AST-022`, `AST-024`, `AST-054`, `AST-055`) sem retentativa interna.
      - `decide`: retoma `interrupt()` em `human_approval` com `Command(resume=...)` sob lock
        por `thread_id`, impedindo dupla decisão concorrente (`AST-028`) e chamadas fora de
        estágio (`AST-027`).
==================================================================================================
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Final

from langgraph.types import Command

from app.assistant.errors import (
    AssistantUnavailableError,
    BudgetExceededError,
    DuplicateDecisionError,
    FlowNotFoundError,
    InvalidFlowStageError,
    ModelLoadingError,
    ProviderError,
    QuotaExceededError,
)
from app.assistant.graph.state import FLOW_RECURSION_LIMIT, IntakeState
from app.assistant.schemas.answer import EDUCATIONAL_NOTICE_DEFAULT
from app.assistant.schemas.flow import (
    DecisionCommand,
    FlowStatus,
    FlowUsageTotal,
    NextAction,
    NodeError,
)
from app.assistant.schemas.records import AlertDraft, SuggestionDraft, SuggestionStatus

EDUCATIONAL_NOTICE: Final[str] = EDUCATIONAL_NOTICE_DEFAULT

_DRAFT_NODE: Final[str] = "draft_care_suggestion"
_HUMAN_APPROVAL_NODE: Final[str] = "human_approval"

_NON_RETRYABLE_LLM_ERRORS: Final[tuple[type[Exception], ...]] = (
    ModelLoadingError,
    AssistantUnavailableError,
    ProviderError,
    QuotaExceededError,
    BudgetExceededError,
)


def _coerce_alerts(raw_alerts: Any) -> list[AlertDraft]:
    if not isinstance(raw_alerts, Sequence) or isinstance(raw_alerts, (str, bytes)):
        return []
    result: list[AlertDraft] = []
    for item in raw_alerts:
        if isinstance(item, AlertDraft):
            result.append(item)
        elif isinstance(item, Mapping):
            result.append(AlertDraft.model_validate(item))
    return result


def _coerce_suggestion(raw_suggestion: Any) -> SuggestionDraft | None:
    if raw_suggestion is None:
        return None
    if isinstance(raw_suggestion, SuggestionDraft):
        return raw_suggestion
    if isinstance(raw_suggestion, Mapping):
        return SuggestionDraft.model_validate(raw_suggestion)
    return None


def _coerce_decision_status(raw_status: Any) -> SuggestionStatus | None:
    if raw_status is None:
        return None
    if isinstance(raw_status, SuggestionStatus):
        return raw_status
    return SuggestionStatus(str(raw_status))


def _coerce_node_errors(raw_errors: Any) -> list[NodeError]:
    if not isinstance(raw_errors, Sequence) or isinstance(raw_errors, (str, bytes)):
        return []
    result: list[NodeError] = []
    for item in raw_errors:
        if isinstance(item, NodeError):
            result.append(item)
        elif isinstance(item, Mapping):
            result.append(NodeError.model_validate(item))
    return result


def _aggregate_usage(raw_usage: Any) -> FlowUsageTotal:
    if not isinstance(raw_usage, Sequence) or isinstance(raw_usage, (str, bytes)):
        return FlowUsageTotal()

    llm_calls = 0
    input_tokens = 0
    output_tokens = 0
    thinking_tokens = 0
    cached_input_tokens = 0
    estimated_cost_usd = 0.0

    for item in raw_usage:
        if not isinstance(item, Mapping):
            continue
        llm_calls += max(0, int(item.get("llm_calls", 1) or 0))
        input_tokens += max(0, int(item.get("input_tokens", 0) or 0))
        output_tokens += max(0, int(item.get("output_tokens", 0) or 0))
        thinking_tokens += max(0, int(item.get("thinking_tokens", 0) or 0))
        cached_val = item.get("cached_input_tokens", item.get("cached_tokens", 0))
        cached_input_tokens += max(0, int(cached_val or 0))
        estimated_cost_usd += max(0.0, float(item.get("estimated_cost_usd", 0.0) or 0.0))

    return FlowUsageTotal(
        llm_calls=llm_calls,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        thinking_tokens=thinking_tokens,
        cached_input_tokens=cached_input_tokens,
        estimated_cost_usd=round(estimated_cost_usd, 8),
    )


def _has_active_interrupts(snapshot: Any) -> bool:
    tasks = getattr(snapshot, "tasks", None) or ()
    for task in tasks:
        interrupts = getattr(task, "interrupts", None)
        if interrupts:
            return True
    return False


def _compute_next_action(snapshot: Any, values: Mapping[str, Any]) -> NextAction:
    next_nodes = tuple(getattr(snapshot, "next", None) or ())
    if _HUMAN_APPROVAL_NODE in next_nodes or _has_active_interrupts(snapshot):
        return "await_human"
    if _DRAFT_NODE in next_nodes:
        return "advance"
    if next_nodes:
        return "advance"
    if str(values.get("stage") or "") == "await_human" and values.get("decision_status") is None:
        return "await_human"
    return "done"


class FlowService:
    """
    Serviço de aplicação para execução em passos e validação humana do fluxo LangGraph (F8 8.6).
    """

    def __init__(
        self,
        graph: Any,
        *,
        recursion_limit: int = FLOW_RECURSION_LIMIT,
    ) -> None:
        self._graph = graph
        self._recursion_limit = int(recursion_limit)
        self._locks_guard = threading.Lock()
        self._thread_locks: dict[str, threading.Lock] = {}

    def _config(self, thread_id: str) -> dict[str, Any]:
        return {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": self._recursion_limit,
        }

    def _lock_for(self, thread_id: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._thread_locks.get(thread_id)
            if lock is None:
                lock = threading.Lock()
                self._thread_locks[thread_id] = lock
            return lock

    def _snapshot_to_status(self, thread_id: str, snapshot: Any) -> FlowStatus:
        if snapshot is None:
            raise FlowNotFoundError(thread_id)

        raw_values = getattr(snapshot, "values", None)
        next_nodes = tuple(getattr(snapshot, "next", None) or ())
        created_at = getattr(snapshot, "created_at", None)

        if not isinstance(raw_values, Mapping) or (
            len(raw_values) == 0 and not next_nodes and created_at is None
        ):
            raise FlowNotFoundError(thread_id)

        if len(raw_values) == 0:
            raise FlowNotFoundError(thread_id)

        next_action = _compute_next_action(snapshot, raw_values)
        raw_stage = raw_values.get("stage")
        stage = str(raw_stage) if raw_stage else next_action

        return FlowStatus(
            thread_id=str(raw_values.get("thread_id") or thread_id),
            patient_code=str(raw_values.get("patient_code") or ""),
            stage=stage,
            next_action=next_action,
            alerts=_coerce_alerts(raw_values.get("alerts")),
            suggestion=_coerce_suggestion(raw_values.get("suggestion")),
            suggestion_id=(
                str(raw_values["suggestion_id"])
                if raw_values.get("suggestion_id") is not None
                else None
            ),
            decision_status=_coerce_decision_status(raw_values.get("decision_status")),
            educational_notice=EDUCATIONAL_NOTICE,
            retrieval_confidence=str(raw_values.get("retrieval_confidence") or "low"),
            revision_count=max(0, int(raw_values.get("revision_count") or 0)),
            usage_total=_aggregate_usage(raw_values.get("llm_usage")),
            node_errors=_coerce_node_errors(raw_values.get("node_errors")),
            escalated=bool(raw_values.get("escalated", False)),
            escalation_reason=(
                str(raw_values["escalation_reason"])
                if raw_values.get("escalation_reason") is not None
                else None
            ),
        )

    def start_intake(
        self,
        patient_code: str,
        *,
        actor_id: str,
        actor_role: str = "MEDICO",
    ) -> FlowStatus:
        """
        Inicia um novo fluxo de admissão gerando `thread_id` (`uuid4`) no servidor.
        Executa até `interrupt_before=["draft_care_suggestion"]` (0 chamadas ao LLM) ou até
        `no_basis`/`escalate`.
        """
        thread_id = str(uuid.uuid4())
        trace_id = str(uuid.uuid4())
        initial_state: IntakeState = {
            "trace_id": trace_id,
            "thread_id": thread_id,
            "patient_code": patient_code,
            "actor": actor_id,
            "actor_role": actor_role,
            "revision_count": 0,
            "retrieval_attempts": 0,
            "escalated": False,
            "educational_notice": EDUCATIONAL_NOTICE,
        }
        self._graph.invoke(initial_state, config=self._config(thread_id))
        return self.get_status(thread_id)

    def get_status(self, thread_id: str) -> FlowStatus:
        """Lê o estado persistido do fluxo no checkpointer e retorna `FlowStatus` seguro."""
        snapshot = self._graph.get_state(self._config(thread_id))
        return self._snapshot_to_status(thread_id, snapshot)

    def advance(self, thread_id: str, *, actor_id: str) -> FlowStatus:
        """
        Avança o fluxo em um passo (`draft_care_suggestion` + `safety_review`).

        - Levanta `FlowNotFoundError` (404 `AST-020`) se `thread_id` não existir.
        - Levanta `InvalidFlowStageError` (409 `AST-027`) se `next_action` for `"await_human"`
          ou `"done"`.
        - Propaga erros de LLM (`AST-021`, `AST-022`, `AST-024`, `AST-054`, `AST-055`)
          imediatamente, sem retentativa interna.
        """
        del actor_id
        with self._lock_for(thread_id):
            status = self.get_status(thread_id)
            if status.next_action in ("await_human", "done"):
                raise InvalidFlowStageError()

            try:
                self._graph.invoke(None, config=self._config(thread_id))
            except _NON_RETRYABLE_LLM_ERRORS:
                raise

            return self.get_status(thread_id)

    def decide(
        self,
        thread_id: str,
        cmd: DecisionCommand,
        *,
        actor_id: str,
        actor_role: str = "MEDICO",
    ) -> FlowStatus:
        """
        Registra a decisão médica retomando o `interrupt()` em `human_approval` (P-040, P-046).

        - Serializado por lock de `thread_id` contra dupla decisão concorrente (P-055).
        - Levanta `DuplicateDecisionError` (409 `AST-028`) se já decidido.
        - Levanta `InvalidFlowStageError` (409 `AST-027`) se `next_action != "await_human"`.
        """
        with self._lock_for(thread_id):
            status = self.get_status(thread_id)
            if (status.stage == "done" or status.next_action == "done") and (
                status.decision_status is not None
            ):
                raise DuplicateDecisionError()
            if status.next_action != "await_human":
                raise InvalidFlowStageError()

            self._graph.invoke(
                Command(
                    resume={
                        "decision": cmd.decision,
                        "comment": cmd.comment,
                        "reviewed_by": actor_id,
                        "actor_role": actor_role,
                    }
                ),
                config=self._config(thread_id),
            )
            return self.get_status(thread_id)
