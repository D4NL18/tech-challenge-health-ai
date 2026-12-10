"""
==================================================================================================
MÓDULO: app/assistant/llm/cost_ledger.py — Orçamento Diário e Mensal de Provedor Externo (F7)
==================================================================================================
Objetivo:
    Contabilizar o gasto estimado (USD) em janelas diária e mensal UTC e bloquear novas chamadas
    ao provedor externo antes de ultrapassar os tetos FinOps (`$0.10/dia`, `$0.50/mês`),
    levantando `BudgetExceededError` (`AST-055`, HTTP 503).
==================================================================================================
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Final

from app.assistant.audit.logger import AuditLogger
from app.assistant.errors import BudgetExceededError
from app.assistant.schemas.audit import AuditEventType

_FLOAT_TOLERANCE: Final[float] = 1e-12


class CostLedger:
    """Livro-razão em memória para controle FinOps diário e mensal (UTC) do provedor externo."""

    def __init__(
        self,
        *,
        daily_budget_usd: float = 0.10,
        monthly_budget_usd: float = 0.50,
        clock: Callable[[], datetime] | None = None,
        audit: AuditLogger | None = None,
    ) -> None:
        if daily_budget_usd < 0.0 or monthly_budget_usd < 0.0:
            raise ValueError("Orçamentos diário e mensal não podem ser negativos.")

        self._daily_budget_usd = float(daily_budget_usd)
        self._monthly_budget_usd = float(monthly_budget_usd)
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(timezone.utc))
        self._audit = audit
        self._lock = threading.Lock()
        self._daily_totals: dict[str, float] = {}
        self._monthly_totals: dict[str, float] = {}

    def _keys(self) -> tuple[str, str]:
        now = self._clock().astimezone(timezone.utc)
        return now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")

    def daily_total_usd(self) -> float:
        """Retorna o custo acumulado no dia UTC corrente."""
        with self._lock:
            day_key, _ = self._keys()
            return self._daily_totals.get(day_key, 0.0)

    def monthly_total_usd(self) -> float:
        """Retorna o custo acumulado no mês UTC corrente."""
        with self._lock:
            _, month_key = self._keys()
            return self._monthly_totals.get(month_key, 0.0)

    def record_cost(
        self,
        cost_usd: float,
        *,
        actor_id: str = "system",
        model: str | None = None,
    ) -> None:
        """Registra um custo real ou estimado (>= 0) nos acumuladores diário e mensal."""
        if cost_usd < 0.0:
            raise ValueError("cost_usd não pode ser negativo.")

        with self._lock:
            day_key, month_key = self._keys()
            daily = self._daily_totals.get(day_key, 0.0) + float(cost_usd)
            monthly = self._monthly_totals.get(month_key, 0.0) + float(cost_usd)
            self._daily_totals[day_key] = daily
            self._monthly_totals[month_key] = monthly

        if self._audit is not None:
            self._audit.record(
                AuditEventType.LLM_BUDGET,
                actor_id=actor_id,
                model=model,
                payload={
                    "estimated_cost_usd": float(cost_usd),
                    "daily_cost_usd": daily,
                    "monthly_cost_usd": monthly,
                    "status": "recorded",
                },
            )

    def check_budget(
        self,
        *,
        estimated_cost_usd: float = 0.0,
        actor_id: str = "system",
    ) -> None:
        """
        Valida se o custo estimado cabe nos tetos diário e mensal antes da chamada ao LLM.
        Levanta `BudgetExceededError` (`AST-055`, HTTP 503) em caso de estouro.
        """
        if estimated_cost_usd < 0.0:
            raise ValueError("estimated_cost_usd não pode ser negativo.")

        with self._lock:
            day_key, month_key = self._keys()
            daily = self._daily_totals.get(day_key, 0.0)
            monthly = self._monthly_totals.get(month_key, 0.0)

        exceeds_daily = (daily + estimated_cost_usd) > (self._daily_budget_usd + _FLOAT_TOLERANCE)
        exceeds_monthly = (monthly + estimated_cost_usd) > (
            self._monthly_budget_usd + _FLOAT_TOLERANCE
        )

        if exceeds_daily or exceeds_monthly:
            if self._audit is not None:
                self._audit.record(
                    AuditEventType.LLM_BUDGET,
                    actor_id=actor_id,
                    payload={
                        "estimated_cost_usd": float(estimated_cost_usd),
                        "daily_cost_usd": daily,
                        "monthly_cost_usd": monthly,
                        "status": "blocked",
                        "reason": "daily_budget_exceeded"
                        if exceeds_daily
                        else "monthly_budget_exceeded",
                    },
                )
            raise BudgetExceededError()
