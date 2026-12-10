"""
==================================================================================================
MÓDULO: app/assistant/tools/dispatcher.py — Roteamento Estrito de Tools por Intenção (F7 7.2)
==================================================================================================
Objetivo:
    Selecionar apenas o subconjunto mínimo de tools autorizadas para cada `AnswerIntent`,
    aplicando o princípio do menor privilégio e reduzindo o custo de tokens de tool schemas:
      - `casual` / `refusal` -> `None` (nenhuma tool enviada ao modelo)
      - `protocol_question` -> `[search_protocols]`
      - `patient_question` -> `[get_patient_snapshot, list_pending_exams, get_active_medications]`
      - `care_suggestion` -> todas as 4 tools
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from app.assistant.schemas.answer import AnswerIntent
from app.assistant.tools.patient_tools import (
    TOOL_GET_ACTIVE_MEDICATIONS,
    TOOL_GET_PATIENT_SNAPSHOT,
    TOOL_LIST_PENDING_EXAMS,
    TOOL_SEARCH_PROTOCOLS,
)

_PATIENT_TOOL_NAMES: Final[tuple[str, ...]] = (
    TOOL_GET_PATIENT_SNAPSHOT,
    TOOL_LIST_PENDING_EXAMS,
    TOOL_GET_ACTIVE_MEDICATIONS,
)

_INTENT_TOOL_ALLOWLIST: Final[dict[AnswerIntent, tuple[str, ...] | None]] = {
    AnswerIntent.casual: None,
    AnswerIntent.refusal: None,
    AnswerIntent.protocol_question: (TOOL_SEARCH_PROTOCOLS,),
    AnswerIntent.patient_question: _PATIENT_TOOL_NAMES,
    AnswerIntent.care_suggestion: (*_PATIENT_TOOL_NAMES, TOOL_SEARCH_PROTOCOLS),
}


class ToolsDispatcher:
    """Seleciona de forma determinística as tools permitidas para uma `AnswerIntent`."""

    def __init__(self, tools: Sequence[Any]) -> None:
        self._tools_by_name: dict[str, Any] = {tool.name: tool for tool in tools}

    def select(self, intent: AnswerIntent) -> list[Any] | None:
        """Retorna a lista de tools permitidas para `intent`, ou `None` quando bloqueado."""
        allowed_names = _INTENT_TOOL_ALLOWLIST.get(intent)
        if allowed_names is None:
            return None

        return [
            self._tools_by_name[name]
            for name in allowed_names
            if name in self._tools_by_name
        ]
