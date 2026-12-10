"""
==================================================================================================
MÓDULO: app/assistant/graph/patient_intake_flow.py — Grafo LangGraph `patient_intake_flow` (F8)
==================================================================================================
Objetivo:
    Construir e compilar o `StateGraph(IntakeState)` do fluxo clínico de admissão do paciente
    (ADR-004, F8 8.4), conectando os 12 nós monitorados às funções puras de roteamento e
    garantindo:
      - Pausa antes de `draft_care_suggestion` (`interrupt_before=["draft_care_suggestion"]`)
        para limitar cada requisição HTTP a no máximo uma chamada ao LLM (D16).
      - Invariante crítica HITL (P-040): nenhuma aresta alcança `persist_decision` sem passar
        obrigatoriamente por `human_approval`.
      - Tetos explícitos de iteração e custo (`MAX_RETRIEVAL_ATTEMPTS`, `MAX_REVISIONS`,
        `deps.max_flow_cost_usd`).
==================================================================================================
"""

from __future__ import annotations

from typing import Any, Literal

from langgraph.graph import END, START, StateGraph

from app.assistant.graph.nodes import make_nodes
from app.assistant.graph.routing import (
    confidence_router,
    route_after_exam_check,
    route_after_safety,
)
from app.assistant.graph.state import (
    MAX_RETRIEVAL_ATTEMPTS,
    MAX_REVISIONS,
    FlowDependencies,
    IntakeState,
)


def build_patient_intake_graph(
    deps: FlowDependencies,
    checkpointer: Any,
) -> Any:
    """
    Constrói e compila o grafo LangGraph `patient_intake_flow`.

    Arestas garantidas (Fluxo-alvo / ADR-004):
        START -> load_patient_context -> check_pending_exams
        check_pending_exams --(route_after_exam_check)--> raise_alerts | retrieve_protocols
        raise_alerts -> retrieve_protocols
        retrieve_protocols --(confidence_router)--> draft_care_suggestion | expand_search | no_basis
        expand_search --(confidence_router)--> draft_care_suggestion | expand_search | no_basis
        draft_care_suggestion -> safety_review
        safety_review --(route_after_safety)--> draft_care_suggestion | escalate | human_approval
        human_approval -> persist_decision -> notify_team -> END
        no_basis -> notify_team -> END
        escalate -> notify_team -> END
    """
    nodes = make_nodes(deps)
    builder: StateGraph[IntakeState] = StateGraph(IntakeState)

    for node_name, node_fn in nodes.items():
        builder.add_node(node_name, node_fn)

    def _route_after_retrieval(
        state: IntakeState,
    ) -> Literal["generate", "expand_search", "no_basis"]:
        return confidence_router(
            state,
            max_retrieval_attempts=MAX_RETRIEVAL_ATTEMPTS,
        )

    def _route_after_safety(
        state: IntakeState,
    ) -> Literal["revise", "escalate", "human_approval"]:
        return route_after_safety(
            state,
            max_revisions=MAX_REVISIONS,
            max_flow_cost_usd=deps.max_flow_cost_usd,
        )

    builder.add_edge(START, "load_patient_context")
    builder.add_edge("load_patient_context", "check_pending_exams")

    builder.add_conditional_edges(
        "check_pending_exams",
        route_after_exam_check,
        {
            "raise_alerts": "raise_alerts",
            "retrieve_protocols": "retrieve_protocols",
        },
    )
    builder.add_edge("raise_alerts", "retrieve_protocols")

    builder.add_conditional_edges(
        "retrieve_protocols",
        _route_after_retrieval,
        {
            "generate": "draft_care_suggestion",
            "expand_search": "expand_search",
            "no_basis": "no_basis",
        },
    )
    builder.add_conditional_edges(
        "expand_search",
        _route_after_retrieval,
        {
            "generate": "draft_care_suggestion",
            "expand_search": "expand_search",
            "no_basis": "no_basis",
        },
    )

    builder.add_edge("draft_care_suggestion", "safety_review")
    builder.add_conditional_edges(
        "safety_review",
        _route_after_safety,
        {
            "revise": "draft_care_suggestion",
            "escalate": "escalate",
            "human_approval": "human_approval",
        },
    )

    # Invariante HITL (P-040): única aresta de entrada para `persist_decision` vem de `human_approval`.
    builder.add_edge("human_approval", "persist_decision")
    builder.add_edge("persist_decision", "notify_team")
    builder.add_edge("no_basis", "notify_team")
    builder.add_edge("escalate", "notify_team")
    builder.add_edge("notify_team", END)

    return builder.compile(
        checkpointer=checkpointer,
        interrupt_before=["draft_care_suggestion"],
    )
