"""
==================================================================================================
MÓDULO: app/assistant/graph/routing.py — Roteamento Determinístico do Grafo LangGraph (F8)
==================================================================================================
Objetivo:
    Concentrar as funções puras de roteamento condicional do fluxo de admissão clínica:
      - `route_after_exam_check`: decide entre emitir alertas (`raise_alerts`) ou seguir direto
        para recuperação de protocolos (`retrieve_protocols`).
      - `confidence_router`: RAG adaptativo por confiança (`high` -> `generate`; `medium` dentro
        do limite de tentativas -> `expand_search`; demais casos -> `no_basis`).
      - `route_after_safety`: decide entre aprovação humana (`human_approval`), revisão (`revise`)
        ou escalonamento (`escalate`) com tetos rígidos de iterações e custo.

Regras aplicadas:
    - P-054: todo ciclo possui teto explícito (`max_retrieval_attempts`, `max_revisions`) e teto
      de custo (`max_flow_cost_usd`).
    - Fail-closed: ausência de confirmação de segurança nunca roteia para `human_approval`.
    - Sem dependência de texto livre do LLM para decisão de rota (ADR-004 / rule-ai-rag).
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final, Literal

DEFAULT_MAX_RETRIEVAL_ATTEMPTS: Final[int] = 2
DEFAULT_MAX_REVISIONS: Final[int] = 2
DEFAULT_MAX_FLOW_COST_USD: Final[float] = 0.05


def _extract_usage_cost(item: Any) -> float:
    if isinstance(item, Mapping):
        value = item.get("estimated_cost_usd", 0.0)
    else:
        value = getattr(item, "estimated_cost_usd", 0.0)
    try:
        return max(0.0, float(value or 0.0))
    except (TypeError, ValueError):
        return 0.0


def _total_flow_cost_usd(state: Mapping[str, Any]) -> float:
    usage_total = 0.0
    llm_usage = state.get("llm_usage")
    if isinstance(llm_usage, Sequence) and not isinstance(llm_usage, (str, bytes)):
        usage_total = sum(_extract_usage_cost(item) for item in llm_usage)

    explicit_cost = 0.0
    for key in ("total_cost_usd", "flow_cost_usd", "estimated_cost_usd"):
        raw = state.get(key)
        if raw is not None:
            try:
                explicit_cost = max(explicit_cost, float(raw))
            except (TypeError, ValueError):
                continue

    return max(usage_total, explicit_cost)


def _is_safety_passed(state: Mapping[str, Any]) -> bool:
    if "safety_passed" in state and state["safety_passed"] is not None:
        return bool(state["safety_passed"])

    guardrail_result = state.get("guardrail_result")
    if guardrail_result is None:
        return False
    if isinstance(guardrail_result, Mapping):
        return bool(guardrail_result.get("allowed", False))
    return bool(getattr(guardrail_result, "allowed", False))


def route_after_exam_check(
    state: Mapping[str, Any],
) -> Literal["raise_alerts", "retrieve_protocols"]:
    """
    Roteia após `check_pending_exams`:
      - Se houver alertas pendentes/detectados -> `"raise_alerts"`.
      - Caso contrário -> `"retrieve_protocols"`.
    """
    alerts = state.get("alerts")
    if isinstance(alerts, Sequence) and not isinstance(alerts, (str, bytes)) and len(alerts) > 0:
        return "raise_alerts"

    pending_alerts = state.get("pending_alerts")
    if (
        isinstance(pending_alerts, Sequence)
        and not isinstance(pending_alerts, (str, bytes))
        and len(pending_alerts) > 0
    ):
        return "raise_alerts"

    if bool(state.get("has_alerts")):
        return "raise_alerts"

    return "retrieve_protocols"


def confidence_router(
    state: Mapping[str, Any],
    *,
    max_retrieval_attempts: int = DEFAULT_MAX_RETRIEVAL_ATTEMPTS,
) -> Literal["generate", "expand_search", "no_basis"]:
    """
    Roteamento adaptativo por confiança da recuperação RAG (ADR-004 Adendo 1):
      - `"high"` -> `"generate"`
      - `"medium"` e `retrieval_attempts < max_retrieval_attempts` -> `"expand_search"`
      - Demais casos (`"low"`, tentativas esgotadas ou valor ausente/desconhecido) -> `"no_basis"`
    """
    confidence = str(state.get("retrieval_confidence") or "low").strip().lower()
    raw_attempts = state.get("retrieval_attempts", 0)
    try:
        attempts = int(raw_attempts) if raw_attempts is not None else 0
    except (TypeError, ValueError):
        attempts = max_retrieval_attempts

    if confidence == "high":
        return "generate"
    if confidence == "medium" and attempts < max_retrieval_attempts:
        return "expand_search"
    return "no_basis"


def route_after_safety(
    state: Mapping[str, Any],
    *,
    max_revisions: int = DEFAULT_MAX_REVISIONS,
    max_flow_cost_usd: float = DEFAULT_MAX_FLOW_COST_USD,
) -> Literal["revise", "escalate", "human_approval"]:
    """
    Roteia após `safety_review` com tetos explícitos de revisão e custo (P-054):
      1. Se `escalated`, `node_errors` não vazio ou custo >= `max_flow_cost_usd` -> `"escalate"`.
      2. Se `safety_passed` (ou `guardrail_result.allowed`) -> `"human_approval"`.
      3. Se `revision_count < max_revisions` -> `"revise"`.
      4. Caso contrário -> `"escalate"`.
    """
    if bool(state.get("escalated")):
        return "escalate"

    node_errors = state.get("node_errors")
    if isinstance(node_errors, Sequence) and not isinstance(node_errors, (str, bytes)):
        if len(node_errors) > 0:
            return "escalate"
    elif node_errors:
        return "escalate"

    if _total_flow_cost_usd(state) >= max_flow_cost_usd:
        return "escalate"

    if _is_safety_passed(state):
        return "human_approval"

    raw_revisions = state.get("revision_count", 0)
    try:
        revision_count = int(raw_revisions) if raw_revisions is not None else 0
    except (TypeError, ValueError):
        revision_count = max_revisions

    if revision_count < max_revisions:
        return "revise"

    return "escalate"
