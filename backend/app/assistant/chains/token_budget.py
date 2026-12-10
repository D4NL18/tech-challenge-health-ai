"""
==================================================================================================
MÓDULO: app/assistant/chains/token_budget.py — Orçamento Determinístico de Tokens (F7 7.3c)
==================================================================================================
Objetivo:
    Enforçar tetos explícitos de tokens para histórico de sessão e contexto RAG antes do envio ao
    motor de LLM, preservando sempre `system_prompt` e `question`.

Ordem fixa de corte (FinOps & Segurança):
    1. Histórico: remove os turnos mais antigos primeiro até caber em `max_history_tokens`.
    2. Contexto RAG: remove os trechos (`RetrievedChunk`) de menor `score` primeiro até caber em
       `max_context_tokens`.
    3. Teto global (`max_total_tokens`, quando configurado): corta primeiro o histórico restante
       (mais antigo -> mais recente) e depois os chunks de menor `score`.
    4. Invariante: `system_prompt` e `question` NUNCA são removidos nem truncados.
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from app.assistant.guardrails.input_guard import estimate_tokens
from app.assistant.schemas.retrieval import RetrievedChunk

MAX_HISTORY_TOKENS: Final[int] = 1024
MAX_CONTEXT_TOKENS: Final[int] = 2048

TokenCounter = Callable[[str], int]


@dataclass(frozen=True)
class TokenBudgetResult:
    """Resultado imutável após aplicação dos cortes de orçamento de tokens."""

    system_prompt: str
    question: str
    history: list[dict[str, str]]
    chunks: list[RetrievedChunk]
    history_tokens: int
    context_tokens: int
    total_tokens: int
    trimmed_history_turns: int = 0
    trimmed_chunks: int = 0


class TokenBudget:
    """Gerenciador determinístico de orçamento de tokens para chamadas ao motor de LLM."""

    def __init__(
        self,
        *,
        max_history_tokens: int = MAX_HISTORY_TOKENS,
        max_context_tokens: int = MAX_CONTEXT_TOKENS,
        max_total_tokens: int | None = None,
        token_counter: TokenCounter | None = None,
    ) -> None:
        if max_history_tokens <= 0:
            raise ValueError("max_history_tokens deve ser positivo.")
        if max_context_tokens <= 0:
            raise ValueError("max_context_tokens deve ser positivo.")
        if max_total_tokens is not None and max_total_tokens <= 0:
            raise ValueError("max_total_tokens deve ser positivo quando informado.")

        self._max_history_tokens = max_history_tokens
        self._max_context_tokens = max_context_tokens
        self._max_total_tokens = max_total_tokens
        self._count = token_counter or estimate_tokens

    def _turn_tokens(self, turn: Mapping[str, str]) -> int:
        return self._count(str(turn.get("content", "")))

    def _chunk_tokens(self, chunk: RetrievedChunk) -> int:
        return self._count(chunk.content)

    @staticmethod
    def _pop_lowest_score_chunk(chunks: list[RetrievedChunk]) -> None:
        """Remove o chunk de menor score (em empate, o mais ao final da lista)."""
        min_idx = 0
        min_score = chunks[0].score
        for idx in range(1, len(chunks)):
            if chunks[idx].score <= min_score:
                min_score = chunks[idx].score
                min_idx = idx
        chunks.pop(min_idx)

    def apply(
        self,
        *,
        system_prompt: str,
        question: str,
        history: Sequence[Mapping[str, str]] = (),
        chunks: Sequence[RetrievedChunk] = (),
    ) -> TokenBudgetResult:
        """
        Aplica os tetos de histórico, contexto e orçamento global na ordem fixa:
        histórico mais antigo -> chunks de menor score -> nunca remove `system_prompt`/`question`.
        """
        kept_history: list[dict[str, str]] = [
            {"role": str(turn.get("role", "")), "content": str(turn.get("content", ""))}
            for turn in history
            if str(turn.get("content", "")).strip()
        ]
        kept_chunks: list[RetrievedChunk] = list(chunks)

        trimmed_history = 0
        trimmed_chunks = 0

        # 1. Corte de histórico: remove os turnos mais antigos primeiro.
        history_tokens = sum(self._turn_tokens(turn) for turn in kept_history)
        while kept_history and history_tokens > self._max_history_tokens:
            removed = kept_history.pop(0)
            history_tokens -= self._turn_tokens(removed)
            trimmed_history += 1

        # 2. Corte de chunks: remove os trechos de menor score primeiro.
        context_tokens = sum(self._chunk_tokens(chunk) for chunk in kept_chunks)
        while kept_chunks and context_tokens > self._max_context_tokens:
            self._pop_lowest_score_chunk(kept_chunks)
            context_tokens = sum(self._chunk_tokens(chunk) for chunk in kept_chunks)
            trimmed_chunks += 1

        # 3. Corte global opcional: histórico primeiro, depois chunks; system/question intactos.
        fixed_tokens = self._count(system_prompt) + self._count(question)
        if self._max_total_tokens is not None:
            while kept_history and (fixed_tokens + history_tokens + context_tokens) > self._max_total_tokens:
                removed = kept_history.pop(0)
                history_tokens -= self._turn_tokens(removed)
                trimmed_history += 1

            while kept_chunks and (fixed_tokens + history_tokens + context_tokens) > self._max_total_tokens:
                self._pop_lowest_score_chunk(kept_chunks)
                context_tokens = sum(self._chunk_tokens(chunk) for chunk in kept_chunks)
                trimmed_chunks += 1

        total_tokens = fixed_tokens + history_tokens + context_tokens
        return TokenBudgetResult(
            system_prompt=system_prompt,
            question=question,
            history=kept_history,
            chunks=kept_chunks,
            history_tokens=history_tokens,
            context_tokens=context_tokens,
            total_tokens=total_tokens,
            trimmed_history_turns=trimmed_history,
            trimmed_chunks=trimmed_chunks,
        )
