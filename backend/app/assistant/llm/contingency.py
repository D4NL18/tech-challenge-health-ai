"""
==================================================================================================
MÓDULO: app/assistant/llm/contingency.py — Circuit Breaker e Coordenador de Contingência (F7)
==================================================================================================
Objetivo:
    Implementar a proteção contra cascata de falhas (`CircuitBreaker`) e a decisão auditada de
    fallback de contingência (`ContingencyCoordinator`) sob as três políticas oficiais:
      - `refuse`: nunca aciona contingência externa;
      - `gemini_on_failure`: permite contingência apenas em falha (não em cold start `AST-022`);
      - `gemini_on_failure_or_cold`: permite contingência em falha ou cold start.
    Respeita todas as travas de privacidade, elegibilidade, deadline, circuito, orçamento, tier
    pago e cota antes de liberar o provedor externo (P-051).
==================================================================================================
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from enum import StrEnum
from typing import Literal

from app.assistant.audit.logger import AuditLogger
from app.assistant.errors import (
    AssistantUnavailableError,
    GenerationTimeoutError,
    ModelLoadingError,
    PiiBlockedError,
    ProviderError,
)
from app.assistant.llm.cost_ledger import CostLedger
from app.assistant.llm.data_guard import detect_pii_entities
from app.assistant.llm.deadline import RequestDeadline
from app.assistant.llm.paid_tier import PaidTierGuard
from app.assistant.llm.rate_limit import RateLimiter
from app.assistant.schemas.audit import AuditEventType, FallbackReason
from app.assistant.schemas.llm import ModelCandidate
from app.core.pii_patterns import PATIENT_CODE_PATTERN


class FallbackPolicy(StrEnum):
    """Políticas oficiais de contingência quando o modelo local falha ou está em cold start."""

    refuse = "refuse"
    gemini_on_failure = "gemini_on_failure"
    gemini_on_failure_or_cold = "gemini_on_failure_or_cold"


class CircuitBreaker:
    """
    Disjuntor de chamadas a provedor de LLM:
      - Abre após `failure_threshold` falhas transitórias dentro da janela deslizante `window_s`;
      - Abre imediatamente após 1 falha persistente;
      - Cold start (`AST-022`) nunca conta como falha;
      - Após `open_s` segundos aberto, permite sonda em estado `half_open`.
    """

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        window_s: float = 60.0,
        open_s: float = 300.0,
        clock: Callable[[], float] | None = None,
        audit: AuditLogger | None = None,
        name: str = "llm",
    ) -> None:
        if failure_threshold <= 0:
            raise ValueError("failure_threshold deve ser positivo.")
        if window_s <= 0.0 or open_s <= 0.0:
            raise ValueError("window_s e open_s devem ser positivos.")

        self._failure_threshold = int(failure_threshold)
        self._window_s = float(window_s)
        self._open_s = float(open_s)
        self._clock: Callable[[], float] = clock or time.monotonic
        self._audit = audit
        self._name = name
        self._lock = threading.Lock()
        self._state: Literal["closed", "open", "half_open"] = "closed"
        self._opened_at: float | None = None
        self._transient_timestamps: deque[float] = deque()

    def _emit_state(self, state: str, reason: str) -> None:
        if self._audit is None:
            return
        self._audit.record(
            AuditEventType.LLM_CIRCUIT,
            actor_id="system",
            payload={
                "circuit_state": state,
                "provider": self._name,
                "reason": reason,
            },
        )

    @property
    def state(self) -> Literal["closed", "open", "half_open"]:
        """Estado atual do circuito (transiciona `open` -> `half_open` ao vencer `open_s`)."""
        with self._lock:
            if (
                self._state == "open"
                and self._opened_at is not None
                and (self._clock() - self._opened_at) >= self._open_s
            ):
                self._state = "half_open"
            return self._state

    def allow_request(self) -> bool:
        """Retorna `True` se o circuito permite nova chamada ou sonda `half_open`."""
        transitioned_to_half_open = False
        with self._lock:
            if self._state == "closed":
                return True
            if self._state == "open":
                if self._opened_at is not None and (self._clock() - self._opened_at) >= self._open_s:
                    self._state = "half_open"
                    transitioned_to_half_open = True
                else:
                    return False
            allowed = True

        if transitioned_to_half_open:
            self._emit_state("half_open", "open_window_elapsed")
        return allowed

    def record_transient_failure(self) -> None:
        """Registra falha transitória; abre o circuito ao atingir o limite na janela."""
        opened = False
        with self._lock:
            now = self._clock()
            cutoff = now - self._window_s
            while self._transient_timestamps and self._transient_timestamps[0] < cutoff:
                self._transient_timestamps.popleft()

            self._transient_timestamps.append(now)
            if (
                self._state == "half_open"
                or len(self._transient_timestamps) >= self._failure_threshold
            ):
                self._state = "open"
                self._opened_at = now
                self._transient_timestamps.clear()
                opened = True

        if opened:
            self._emit_state("open", "transient_threshold_exceeded")

    def record_persistent_failure(self) -> None:
        """Registra falha persistente e abre o circuito imediatamente."""
        with self._lock:
            self._state = "open"
            self._opened_at = self._clock()
            self._transient_timestamps.clear()
        self._emit_state("open", "persistent_failure")

    def record_cold_start(self) -> None:
        """No-op intencional: cold start (`AST-022`) nunca conta como falha no circuito."""
        return None

    def record_success(self) -> None:
        """Fecha o circuito e limpa o histórico de falhas transitórias."""
        reclosed = False
        with self._lock:
            if self._state != "closed":
                reclosed = True
            self._state = "closed"
            self._opened_at = None
            self._transient_timestamps.clear()
        if reclosed:
            self._emit_state("closed", "probe_succeeded")


class ContingencyCoordinator:
    """Orquestra a liberação fail-closed do candidato de contingência externa (Hydrogen)."""

    def __init__(
        self,
        *,
        policy: FallbackPolicy | str = FallbackPolicy.refuse,
        fallback_candidate: ModelCandidate | None = None,
        paid_tier_guard: PaidTierGuard | None = None,
        rate_limiter: RateLimiter | None = None,
        cost_ledger: CostLedger | None = None,
        fallback_circuit: CircuitBreaker | None = None,
        audit: AuditLogger | None = None,
    ) -> None:
        self._policy = policy if isinstance(policy, FallbackPolicy) else FallbackPolicy(policy)
        self._fallback_candidate = fallback_candidate
        self._paid_tier_guard = paid_tier_guard
        self._rate_limiter = rate_limiter
        self._cost_ledger = cost_ledger
        self._fallback_circuit = fallback_circuit
        self._audit = audit

    @property
    def policy(self) -> FallbackPolicy:
        """Política de contingência ativa."""
        return self._policy

    def resolve_fallback(
        self,
        *,
        failure_kind: Literal["failure", "cold"],
        question: str,
        actor_id: str,
        deadline: RequestDeadline,
        patient_code: str | None = None,
        estimated_cost_usd: float = 0.005,
    ) -> ModelCandidate:
        """
        Avalia todas as travas de política, privacidade, deadline, circuito, orçamento, tier pago
        e cota antes de liberar `fallback_candidate`.
        """
        # (a) Política de contingência
        if self._policy == FallbackPolicy.refuse:
            if failure_kind == "cold":
                raise ModelLoadingError()
            raise AssistantUnavailableError()

        if self._policy == FallbackPolicy.gemini_on_failure and failure_kind == "cold":
            raise ModelLoadingError()

        # (b) Candidato de contingência elegível
        if self._fallback_candidate is None or not self._fallback_candidate.is_eligible:
            raise AssistantUnavailableError()

        # (c) Trava de privacidade: contexto de paciente ou PII na pergunta bloqueiam fallback
        if patient_code or PATIENT_CODE_PATTERN.search(question):
            raise AssistantUnavailableError(
                "Contingência externa indisponível para perguntas vinculadas a paciente."
            )

        pii_entities = detect_pii_entities(question)
        if pii_entities:
            if self._audit is not None:
                self._audit.record(
                    AuditEventType.GUARDRAIL_BLOCK,
                    actor_id=actor_id,
                    payload={
                        "block_reason": "pii_in_fallback_question",
                        "entity_types": pii_entities,
                        "entity_count": len(pii_entities),
                    },
                )
            raise PiiBlockedError()

        # (d) Orçamento de tempo restante
        if not deadline.has_budget():
            raise GenerationTimeoutError()

        # (e) Circuit breaker do provedor de contingência
        if self._fallback_circuit is not None and not self._fallback_circuit.allow_request():
            raise ProviderError()

        # (f) Orçamento FinOps diário e mensal
        if self._cost_ledger is not None:
            self._cost_ledger.check_budget(
                estimated_cost_usd=estimated_cost_usd,
                actor_id=actor_id,
            )

        # (g) Verificação lazy de tier pago (fail-closed)
        if self._fallback_candidate.requires_paid_tier:
            if self._paid_tier_guard is None:
                raise AssistantUnavailableError("Verificação de tier pago não configurada.")
            self._paid_tier_guard.assert_paid(actor_id=actor_id)

        # (h) Cota diária do usuário para o provedor de contingência
        if self._rate_limiter is not None:
            self._rate_limiter.check_and_consume(actor_id, self._fallback_candidate.kind)

        # (i) Auditoria da liberação da contingência
        if self._audit is not None:
            reason = (
                FallbackReason.cold if failure_kind == "cold" else FallbackReason.provider_failure
            )
            self._audit.record(
                AuditEventType.LLM_FALLBACK,
                actor_id=actor_id,
                model=self._fallback_candidate.candidate_id,
                payload={
                    "fallback_used": True,
                    "fallback_reason": reason.value,
                    "candidate_id": self._fallback_candidate.candidate_id,
                },
            )

        return self._fallback_candidate
