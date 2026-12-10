"""
==================================================================================================
MÓDULO: app/api/dependencies/rate_limit.py — Rate Limit e Concorrência de Rotas LLM (F9 9.5)
==================================================================================================
Objetivo:
    Proteger as rotas que acionam geração de LLM (`/api/v1/assistant/ask` e
    `/api/v1/assistant/flows/{thread_id}/advance`) contra abuso, estouro de custo e enfileiramento
    no `llama-server --parallel 1`:
      - Janela deslizante por `actor_id` (`max_per_minute=10`) -> 429 `RATE_LIMIT_EXCEEDED` + `Retry-After`;
      - Controle de 1 requisição de LLM em voo por `actor_id` -> 429 `RATE_LIMIT_EXCEEDED` + `Retry-After`;
      - Cota diária opcional por `actor_id` -> 429 `AST-054` (`QuotaExceededError`) + `Retry-After`.

Premissa de infraestrutura:
    Os contadores em memória são válidos para `max-instances = 1` no Cloud Run; ao escalar para
    múltiplas instâncias, migrar o estado para Postgres/Redis.
==================================================================================================
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Final

from app.assistant.errors import QuotaExceededError
from app.core.exception_handlers import ApiHttpError

RATE_LIMIT_EXCEEDED_CODE: Final[str] = "RATE_LIMIT_EXCEEDED"
DEFAULT_MAX_PER_MINUTE: Final[int] = 10
DEFAULT_WINDOW_SECONDS: Final[float] = 60.0
DEFAULT_IN_FLIGHT_RETRY_AFTER_S: Final[int] = 5


class LLMRateLimit:
    """Controlador de taxa por minuto, cota diária opcional e concorrência (1 em voo) por `actor_id`."""

    def __init__(
        self,
        *,
        max_per_minute: int = DEFAULT_MAX_PER_MINUTE,
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
        daily_quota: int | None = None,
        clock: Callable[[], float] | None = None,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        if max_per_minute <= 0:
            raise ValueError("max_per_minute deve ser positivo.")
        if window_seconds <= 0.0:
            raise ValueError("window_seconds deve ser positivo.")
        if daily_quota is not None and daily_quota <= 0:
            raise ValueError("daily_quota deve ser positivo quando informado.")

        self._max_per_minute = int(max_per_minute)
        self._window_seconds = float(window_seconds)
        self._daily_quota = int(daily_quota) if daily_quota is not None else None
        self._clock: Callable[[], float] = clock or time.monotonic
        self._utc_clock: Callable[[], datetime] = utc_clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._timestamps: dict[str, deque[float]] = {}
        self._in_flight: set[str] = set()
        self._daily_counts: dict[tuple[str, str], int] = {}

    def _seconds_until_utc_midnight(self) -> tuple[str, int]:
        now = self._utc_clock().astimezone(timezone.utc)
        next_day = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        retry_after_s = max(1, int((next_day - now).total_seconds()))
        return now.date().isoformat(), retry_after_s

    def acquire_slot(self, actor_id: str) -> None:
        """
        Valida concorrência (1 em voo), janela por minuto e cota diária; reserva o slot em voo.
        Deve ser pareado com `release_slot(actor_id)` em bloco `finally`.
        """
        with self._lock:
            if actor_id in self._in_flight:
                raise ApiHttpError(
                    status_code=429,
                    code=RATE_LIMIT_EXCEEDED_CODE,
                    message="Já existe uma geração em andamento para este usuário. Aguarde a conclusão.",
                    retry_after_s=DEFAULT_IN_FLIGHT_RETRY_AFTER_S,
                )

            now = self._clock()
            cutoff = now - self._window_seconds
            bucket = self._timestamps.setdefault(actor_id, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self._max_per_minute:
                oldest = bucket[0]
                retry_after = max(1, int(self._window_seconds - (now - oldest)) + 1)
                raise ApiHttpError(
                    status_code=429,
                    code=RATE_LIMIT_EXCEEDED_CODE,
                    message="Limite de requisições por minuto ao assistente excedido.",
                    retry_after_s=retry_after,
                )

            if self._daily_quota is not None:
                day_key, daily_retry_after = self._seconds_until_utc_midnight()
                daily_key = (day_key, actor_id)
                used = self._daily_counts.get(daily_key, 0)
                if used >= self._daily_quota:
                    raise QuotaExceededError(retry_after_s=daily_retry_after)
                self._daily_counts[daily_key] = used + 1

            bucket.append(now)
            self._in_flight.add(actor_id)

    def release_slot(self, actor_id: str) -> None:
        """Libera o marcador de requisição em voo do `actor_id`."""
        with self._lock:
            self._in_flight.discard(actor_id)

    @contextmanager
    def acquire(self, actor_id: str) -> Iterator[None]:
        """Context manager síncrono que reserva e libera o slot de geração."""
        self.acquire_slot(actor_id)
        try:
            yield
        finally:
            self.release_slot(actor_id)

    def reset(self) -> None:
        """Limpa contadores em memória (útil para isolamento em testes)."""
        with self._lock:
            self._timestamps.clear()
            self._in_flight.clear()
            self._daily_counts.clear()
