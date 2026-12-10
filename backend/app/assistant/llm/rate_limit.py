"""
==================================================================================================
MÓDULO: app/assistant/llm/rate_limit.py — Cotas Diárias por Usuário e Globais (Fase F7)
==================================================================================================
Objetivo:
    Aplicar limites diários (UTC) antes de disparar inferências:
      - Modelo fine-tuned local: padrão 15/dia por usuário e 40/dia global;
      - Contingência/API externa (Hydrogen): padrão 5/dia por usuário.
    Qualquer estouro levanta `QuotaExceededError` (`AST-054`, HTTP 429).
==================================================================================================
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from app.assistant.errors import QuotaExceededError
from app.assistant.schemas.llm import ModelKind


class RateLimiter:
    """Controlador de cotas diárias (UTC) em memória com bloqueio pré-chamada (`AST-054`)."""

    def __init__(
        self,
        *,
        finetuned_user_daily_limit: int = 15,
        finetuned_global_daily_limit: int = 40,
        hydrogen_user_daily_limit: int = 5,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if (
            finetuned_user_daily_limit <= 0
            or finetuned_global_daily_limit <= 0
            or hydrogen_user_daily_limit <= 0
        ):
            raise ValueError("Limites diários de cota devem ser positivos.")

        self._finetuned_user_daily_limit = int(finetuned_user_daily_limit)
        self._finetuned_global_daily_limit = int(finetuned_global_daily_limit)
        self._hydrogen_user_daily_limit = int(hydrogen_user_daily_limit)
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._finetuned_user_counts: dict[tuple[str, str], int] = {}
        self._finetuned_global_counts: dict[str, int] = {}
        self._api_user_counts: dict[tuple[str, str], int] = {}

    def _current_day_and_retry_after(self) -> tuple[str, int]:
        now = self._clock().astimezone(timezone.utc)
        next_day = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        retry_after_s = max(1, int((next_day - now).total_seconds()))
        return now.date().isoformat(), retry_after_s

    def check_and_consume(self, actor_id: str, model_kind: ModelKind) -> None:
        """
        Verifica as cotas aplicáveis ao `model_kind` e consome 1 unidade atomicamente.
        Levanta `QuotaExceededError` (`AST-054`, HTTP 429) sem consumir em caso de estouro.
        """
        if model_kind not in ("finetuned", "api"):
            raise ValueError(f"model_kind inválido: {model_kind!r}")

        with self._lock:
            day_key, retry_after_s = self._current_day_and_retry_after()

            if model_kind == "finetuned":
                user_key = (day_key, actor_id)
                user_count = self._finetuned_user_counts.get(user_key, 0)
                global_count = self._finetuned_global_counts.get(day_key, 0)
                if (
                    user_count >= self._finetuned_user_daily_limit
                    or global_count >= self._finetuned_global_daily_limit
                ):
                    raise QuotaExceededError(retry_after_s=retry_after_s)
                self._finetuned_user_counts[user_key] = user_count + 1
                self._finetuned_global_counts[day_key] = global_count + 1
                return

            api_key = (day_key, actor_id)
            api_count = self._api_user_counts.get(api_key, 0)
            if api_count >= self._hydrogen_user_daily_limit:
                raise QuotaExceededError(retry_after_s=retry_after_s)
            self._api_user_counts[api_key] = api_count + 1
