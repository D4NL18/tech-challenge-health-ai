"""
==================================================================================================
MÓDULO: app/assistant/llm/deadline.py — Orçamento Único de Tempo por Requisição (Fase F7)
==================================================================================================
Objetivo:
    Controlar o orçamento único de latência (padrão 55s) do pedido ao assistente, calculando o
    timeout seguro de geração com reserva para pós-processamento e garantindo uma janela mínima
    antes de disparar qualquer chamada ao motor de LLM (`AST-023`).
==================================================================================================
"""

from __future__ import annotations

import time
from collections.abc import Callable

from app.assistant.errors import GenerationTimeoutError


class RequestDeadline:
    """Rastreia o tempo restante de uma requisição usando relógio monotônico injetável."""

    def __init__(
        self,
        *,
        total_budget_s: float = 55.0,
        reserve_s: float = 5.0,
        min_generation_window_s: float = 10.0,
        max_generation_timeout_s: float = 45.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if total_budget_s <= 0.0:
            raise ValueError("total_budget_s deve ser positivo.")
        if reserve_s < 0.0:
            raise ValueError("reserve_s não pode ser negativo.")
        if min_generation_window_s <= 0.0:
            raise ValueError("min_generation_window_s deve ser positivo.")
        if max_generation_timeout_s <= 0.0:
            raise ValueError("max_generation_timeout_s deve ser positivo.")

        self._total_budget_s = float(total_budget_s)
        self._reserve_s = float(reserve_s)
        self._min_generation_window_s = float(min_generation_window_s)
        self._max_generation_timeout_s = float(max_generation_timeout_s)
        self._clock: Callable[[], float] = clock or time.monotonic
        self._started_at: float = self._clock()

    def remaining(self) -> float:
        """Retorna os segundos restantes no orçamento (nunca negativo)."""
        elapsed = self._clock() - self._started_at
        return max(0.0, self._total_budget_s - elapsed)

    def has_budget(self) -> bool:
        """True se ainda há pelo menos `min_generation_window_s` disponíveis."""
        return self.remaining() >= self._min_generation_window_s

    def generation_timeout_s(self) -> float:
        """
        Retorna o timeout máximo permitido para a chamada de geração, respeitando a reserva e o
        teto configurado. Levanta `GenerationTimeoutError` (`AST-023`) se não houver janela mínima.
        """
        rem = self.remaining()
        if rem < self._min_generation_window_s:
            raise GenerationTimeoutError()

        available = rem - self._reserve_s
        if available <= 0.0:
            raise GenerationTimeoutError()

        return min(self._max_generation_timeout_s, available)
