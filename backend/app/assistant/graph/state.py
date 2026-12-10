"""
==================================================================================================
MÓDULO: app/assistant/graph/state.py — Estado tipado, reducers idempotentes e dependências (F8)
==================================================================================================
Objetivo:
    Definir o estado serializável `IntakeState`, as constantes de segurança/teto de iteração do
    grafo LangGraph, os reducers puros idempotentes (P-055) e o contêiner `FlowDependencies`
    injetado por closure nos nós (ADR-004, F8 8.1).

Regras inegociáveis:
    - P-043 (Minimização): `IntakeState` armazena apenas o snapshot minimizado (`patient_code`),
      nunca PII direta, e é 100% serializável pelo checkpointer Postgres.
    - P-054 (Tetos explícitos): `MAX_REVISIONS`, `MAX_RETRIEVAL_ATTEMPTS`, `MAX_LLM_CALLS_PER_FLOW`,
      `FLOW_RECURSION_LIMIT` e `MAX_FLOW_COST_USD` impedem ciclos infinitos e estouro de custo.
    - P-055 (Idempotência): todos os reducers são funções puras sem mutação in-place e deduplicam
      por chave natural para suportar reexecução de nós na retomada do LangGraph.
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, Final, TypedDict

from app.assistant.ports import (
    AuditSinkPort,
    CareSuggestionDrafterPort,
    OutputGuardPort,
    PatientRecordsPort,
    ProtocolRetrieverPort,
)
from app.assistant.schemas.flow import NodeError
from app.assistant.schemas.records import AlertDraft

MAX_REVISIONS: Final[int] = 2
MAX_RETRIEVAL_ATTEMPTS: Final[int] = 2
MAX_LLM_CALLS_PER_FLOW: Final[int] = 3
FLOW_RECURSION_LIMIT: Final[int] = 25
MAX_FLOW_COST_USD: Final[float] = 0.05
DEFAULT_SLA_DAYS: Final[int] = 30

AlertEntry = AlertDraft | dict[str, Any]
UsageEntry = dict[str, Any]
NodeErrorEntry = NodeError | dict[str, Any]


def _extract_field(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _alert_natural_key(item: AlertEntry) -> tuple[str, str, str]:
    patient_code = str(_extract_field(item, "patient_code", ""))
    rule_code = str(_extract_field(item, "rule_code", ""))
    thread_id = str(_extract_field(item, "thread_id", "") or "")
    return (patient_code, rule_code, thread_id)


def _usage_natural_key(item: UsageEntry) -> tuple[str, int]:
    node = str(_extract_field(item, "node", ""))
    revision = int(_extract_field(item, "revision", 0))
    return (node, revision)


def _node_error_natural_key(item: NodeErrorEntry) -> tuple[str, str]:
    node = str(_extract_field(item, "node", ""))
    error_code = str(_extract_field(item, "error_code", ""))
    return (node, error_code)


def merge_alerts_by_key(
    existing: list[AlertEntry] | None,
    new: list[AlertEntry] | None,
) -> list[AlertEntry]:
    """
    Reducer puro e idempotente para alertas clínicos (P-055).

    Deduplica por chave natural `(patient_code, rule_code, thread_id)` preservando a ordem de
    inserção e atualizando o registro caso a mesma chave chegue novamente na reexecução do nó.
    """
    merged: dict[tuple[str, str, str], AlertEntry] = {}
    for item in existing or ():
        merged[_alert_natural_key(item)] = item
    for item in new or ():
        merged[_alert_natural_key(item)] = item
    return list(merged.values())


def merge_usage_by_key(
    existing: list[UsageEntry] | None,
    new: list[UsageEntry] | None,
) -> list[UsageEntry]:
    """
    Reducer puro e idempotente para telemetria de uso de LLM por nó (P-055 / FinOps).

    Deduplica por `(node, revision)` para que reexecuções de nós não dupliquem tokens nem custo.
    """
    merged: dict[tuple[str, int], UsageEntry] = {}
    for item in existing or ():
        merged[_usage_natural_key(item)] = item
    for item in new or ():
        merged[_usage_natural_key(item)] = item
    return list(merged.values())


def merge_node_errors(
    existing: list[NodeErrorEntry] | None,
    new: list[NodeErrorEntry] | None,
) -> list[NodeErrorEntry]:
    """
    Reducer puro e idempotente para erros sanitizados de nós.

    Deduplica por `(node, error_code)` preservando a ordem cronológica da primeira ocorrência.
    """
    merged: dict[tuple[str, str], NodeErrorEntry] = {}
    for item in existing or ():
        merged[_node_error_natural_key(item)] = item
    for item in new or ():
        merged[_node_error_natural_key(item)] = item
    return list(merged.values())


class IntakeState(TypedDict, total=False):
    """
    Estado tipado e 100% serializável do fluxo de admissão clínica (ADR-004, F8 8.1).

    Armazena exclusivamente o snapshot minimizado do prontuário (P-043) e metadados numéricos ou
    estruturados, sem PII direta e sem objetos não serializáveis.
    """

    trace_id: str
    thread_id: str
    patient_code: str
    actor: str
    actor_role: str
    snapshot: dict[str, Any]
    pending_exams: list[dict[str, Any]]
    alerts: Annotated[list[AlertEntry], merge_alerts_by_key]
    protocol_chunks: list[dict[str, Any]]
    retrieval_confidence: str
    retrieval_attempts: int
    retrieval_time_s: float
    num_documents_retrieved: int
    llm_usage: Annotated[list[UsageEntry], merge_usage_by_key]
    suggestion: dict[str, Any] | None
    suggestion_id: str | None
    educational_notice: str
    guardrail_result: dict[str, Any] | None
    revision_count: int
    revision_reasons: list[str]
    approval: dict[str, Any] | None
    decision_status: str | None
    escalated: bool
    escalation_reason: str | None
    stage: str
    node_errors: Annotated[list[NodeErrorEntry], merge_node_errors]


@dataclass(frozen=True)
class FlowDependencies:
    """Dependências injetadas por closure nos nós do grafo LangGraph (ADR-004, F8 8.1)."""

    records: PatientRecordsPort
    retriever: ProtocolRetrieverPort
    drafter: CareSuggestionDrafterPort
    output_guard: OutputGuardPort
    audit: AuditSinkPort
    max_flow_cost_usd: float = MAX_FLOW_COST_USD
    sla_days: int = DEFAULT_SLA_DAYS
    today_fn: Callable[[], date] = date.today
