"""
==================================================================================================
MÓDULO: app/assistant/llm/paid_tier.py — Guarda Lazy de Tier Pago (Gemini Paid Tier / LGPD)
==================================================================================================
Objetivo:
    Garantir, de forma lazy e fail-closed, que nenhuma chamada ao provedor externo (Gemini) ocorra
    sem:
      1. Confirmação humana explícita (`paid_tier_confirmed=True` e `not_contributor_confirmed=True`);
      2. Verificação por sonda (`probe`) confirmando `TierStatus.PAGO`, cacheada por no máximo
         900s (15 min);
      3. Auditoria `LLM_TIER_CHECK` sem jamais expor chaves de API ou identificadores de projeto.
==================================================================================================
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from enum import StrEnum
from typing import Final

from app.assistant.audit.logger import AuditLogger
from app.assistant.errors import AssistantUnavailableError
from app.assistant.schemas.audit import AuditEventType

MAX_TIER_CACHE_TTL_S: Final[float] = 900.0


class TierStatus(StrEnum):
    """Estados possíveis da verificação de faturamento/tier do provedor externo."""

    PAGO = "PAGO"
    GRATUITO = "GRATUITO"
    INDETERMINADO = "INDETERMINADO"
    ERRO = "ERRO"


class PaidTierGuard:
    """Guarda lazy e fail-closed para liberação do provedor externo apenas em tier PAGO."""

    def __init__(
        self,
        *,
        probe: Callable[[], TierStatus] | None = None,
        paid_tier_confirmed: bool = False,
        not_contributor_confirmed: bool = False,
        method: str = "flex_probe",
        ttl_s: float = MAX_TIER_CACHE_TTL_S,
        clock: Callable[[], float] | None = None,
        audit: AuditLogger | None = None,
    ) -> None:
        if ttl_s <= 0.0 or ttl_s > MAX_TIER_CACHE_TTL_S:
            raise ValueError(
                f"ttl_s deve estar no intervalo (0, {MAX_TIER_CACHE_TTL_S}] segundos."
            )

        self._probe = probe
        self._paid_tier_confirmed = bool(paid_tier_confirmed)
        self._not_contributor_confirmed = bool(not_contributor_confirmed)
        self._method = method
        self._ttl_s = float(ttl_s)
        self._clock: Callable[[], float] = clock or time.monotonic
        self._audit = audit
        self._lock = threading.Lock()
        self._cached_status: TierStatus | None = None
        self._cached_at: float | None = None

    def cached_status(self) -> TierStatus | None:
        """Retorna o status em cache se ainda válido dentro do TTL, ou `None`."""
        with self._lock:
            if self._cached_status is None or self._cached_at is None:
                return None
            if (self._clock() - self._cached_at) > self._ttl_s:
                return None
            return self._cached_status

    def invalidate_cache(self) -> None:
        """Invalida manualmente o cache de verificação de tier."""
        with self._lock:
            self._cached_status = None
            self._cached_at = None

    def _emit_audit(
        self,
        *,
        actor_id: str,
        status: TierStatus,
        allowed: bool,
        reason: str | None = None,
    ) -> None:
        if self._audit is None:
            return
        payload: dict[str, str] = {
            "tier_status": status.value,
            "tier_check": "ok" if allowed else "blocked",
            "tier_check_method": self._method,
        }
        if reason is not None:
            payload["reason"] = reason
        self._audit.record(
            AuditEventType.LLM_TIER_CHECK,
            actor_id=actor_id,
            payload=payload,
        )

    def assert_paid(self, *, actor_id: str = "system") -> TierStatus:
        """
        Garante que o provedor externo está em tier `PAGO`.
        Em qualquer falha, ausência de confirmação humana ou status != `PAGO`, opera fail-closed
        levantando `AssistantUnavailableError` (`AST-021`).
        """
        if not self._paid_tier_confirmed or not self._not_contributor_confirmed:
            self._emit_audit(
                actor_id=actor_id,
                status=TierStatus.INDETERMINADO,
                allowed=False,
                reason="human_confirmation_missing",
            )
            raise AssistantUnavailableError(
                "Uso do provedor externo bloqueado: confirmação de tier pago ausente."
            )

        with self._lock:
            now = self._clock()
            if (
                self._cached_status == TierStatus.PAGO
                and self._cached_at is not None
                and (now - self._cached_at) <= self._ttl_s
            ):
                return TierStatus.PAGO

        if self._probe is None:
            status = TierStatus.ERRO
        else:
            try:
                raw_status = self._probe()
                status = (
                    raw_status
                    if isinstance(raw_status, TierStatus)
                    else TierStatus(str(raw_status))
                )
            except Exception:
                status = TierStatus.ERRO

        now_after = self._clock()
        with self._lock:
            if status == TierStatus.PAGO:
                self._cached_status = TierStatus.PAGO
                self._cached_at = now_after
            else:
                self._cached_status = None
                self._cached_at = None

        allowed = status == TierStatus.PAGO
        self._emit_audit(
            actor_id=actor_id,
            status=status,
            allowed=allowed,
            reason=None if allowed else "non_paid_tier",
        )

        if not allowed:
            raise AssistantUnavailableError(
                "Uso do provedor externo bloqueado: tier pago não confirmado."
            )

        return TierStatus.PAGO
