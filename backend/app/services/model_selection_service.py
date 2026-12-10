"""
==================================================================================================
MÓDULO: app/services/model_selection_service.py — Seleção e Status de Modelos do Assistente (F9)
==================================================================================================
Objetivo:
    Gerenciar o catálogo de modelos candidatos do assistente médico, recomendação por scorecard,
    ativação auditada com gates (P-049, P-050, P-051, ADR-014) e consulta de status (`model-status`):
      - Valida `selectable`, `is_eligible`, `is_stale` e bloqueio de entradas descartadas (Neon)
        -> 422 `AST-051`;
      - Valida `requires_paid_tier` com renovação no `PaidTierGuard` -> 409 `AST-053`;
      - Valida `is_available` -> 409 `AST-052`;
      - Persiste atomicamente em `ActiveModelStore`, invalida cache do `ActiveModelResolver`,
        registra `MODEL_ACTIVATED` na auditoria e dispara aquecimento só para `kind == "finetuned"`.
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.assistant.audit.logger import AuditLogger
from app.assistant.errors import (
    AssistantUnavailableError,
    CandidateIneligibleError,
    CandidateUnavailableError,
    PaidTierRequiredError,
)
from app.assistant.llm.active_model import ActiveModelResolver, ActiveModelStore
from app.assistant.llm.contingency import CircuitBreaker
from app.assistant.llm.cost_ledger import CostLedger
from app.assistant.llm.paid_tier import PaidTierGuard, TierStatus
from app.assistant.schemas.audit import AuditEventType

_STRICT_CONFIG: Final[ConfigDict] = ConfigDict(
    extra="forbid",
    hide_input_in_errors=True,
)

ModelStatusLiteral = Literal["COLD", "LOADING", "READY", "UNAVAILABLE"]
CircuitStateLiteral = Literal["closed", "open", "half_open"]

DEFAULT_COST_PROJECTIONS_USD: Final[dict[str, float]] = {
    "100_responses_month": 1.35,
    "300_responses_month": 4.05,
    "600_responses_month": 8.10,
}


def _is_discarded_candidate(candidate_id: str) -> bool:
    return "neon" in candidate_id.strip().lower()


def _format_model_version(candidate_id: str, artifact_revision: str, scorecard_sha256: str) -> str:
    rev = artifact_revision.strip() or "main"
    sha_prefix = (scorecard_sha256.strip() or "00000000")[:8]
    return f"{candidate_id}@{rev}#{sha_prefix}"


class GateView(BaseModel):
    """Resultado de um gate individual do scorecard do candidato."""

    model_config = _STRICT_CONFIG

    name: str
    passed: bool
    reason: str | None = None


class CandidateMetricsView(BaseModel):
    """Métricas operacionais resumidas exibidas no comparador do painel admin."""

    model_config = _STRICT_CONFIG

    latency_p95_s: float = Field(default=0.0, ge=0.0)
    cold_start_s: float = Field(default=0.0, ge=0.0)
    cost_per_1k_usd: float = Field(default=0.0, ge=0.0)
    avg_thinking_tokens: int = Field(default=0, ge=0)


class CandidateView(BaseModel):
    """Projeção pública de um candidato do registro para comparação e ativação (P-049/ADR-014)."""

    model_config = _STRICT_CONFIG

    candidate_id: str
    display_name: str
    kind: Literal["finetuned", "api"]
    provider: str = "healthai-llm"
    retrieval_backend: Literal["pgvector", "file_search"] = "pgvector"
    selectable: bool = True
    requires_paid_tier: bool = False
    is_active: bool = False
    is_recommended: bool = False
    is_eligible: bool = True
    is_available: bool = True
    is_stale: bool = False
    unavailable_reason: str | None = None
    composite_score: float = Field(default=0.0, ge=0.0, le=1.0)
    group_scores: dict[str, float] = Field(default_factory=dict)
    gates: list[GateView] = Field(default_factory=list)
    metrics: CandidateMetricsView = Field(default_factory=CandidateMetricsView)
    artifact_revision: str = "main"
    model_version: str = ""


class AssistantModelsOverview(BaseModel):
    """Payload de `GET /api/admin/assistant-models`."""

    model_config = _STRICT_CONFIG

    active_candidate_id: str | None
    default_candidate_id: str | None
    recommended_candidate_id: str | None
    fallback_policy: str
    contingency_active: bool = False
    scorecard_sha256: str
    candidates: list[CandidateView]
    cost_projections_usd: dict[str, float]


class ActivationResult(BaseModel):
    """Payload de `PUT /api/admin/assistant-models/active`."""

    model_config = _STRICT_CONFIG

    previous_candidate_id: str | None
    active_candidate_id: str
    kind: Literal["finetuned", "api"]
    warmup_triggered: bool
    model_version: str


class CircuitStatusView(BaseModel):
    """Estado do disjuntor do provedor externo."""

    model_config = _STRICT_CONFIG

    state: CircuitStateLiteral = "closed"
    failure_count: int = Field(default=0, ge=0)
    reopens_in_s: int | None = None


class PaidTierStatusView(BaseModel):
    """Estado da verificação de tier pago (sem credenciais)."""

    model_config = _STRICT_CONFIG

    confirmed: bool = False
    checked_age_s: int | None = None


class BudgetStatusView(BaseModel):
    """Consumo diário e mensal FinOps do provedor externo."""

    model_config = _STRICT_CONFIG

    daily_used_usd: float = Field(default=0.0, ge=0.0)
    daily_limit_usd: float = Field(default=0.10, gt=0.0)
    daily_used_pct: float = Field(default=0.0, ge=0.0)
    monthly_used_usd: float = Field(default=0.0, ge=0.0)
    monthly_limit_usd: float = Field(default=0.50, gt=0.0)
    monthly_used_pct: float = Field(default=0.0, ge=0.0)
    warning_80pct: bool = False


class ModelStatusView(BaseModel):
    """Payload de `GET /api/v1/assistant/model-status`."""

    model_config = _STRICT_CONFIG

    candidate_id: str
    kind: Literal["finetuned", "api"]
    status: ModelStatusLiteral
    retry_after_s: int | None = None
    unavailable_reason: str | None = None
    fallback_policy: str = "refuse"
    contingency_active: bool = False
    circuit: CircuitStatusView = Field(default_factory=CircuitStatusView)
    paid_tier: PaidTierStatusView = Field(default_factory=PaidTierStatusView)
    budget: BudgetStatusView = Field(default_factory=BudgetStatusView)


class ModelSelectionService:
    """Serviço de catálogo, recomendação, ativação auditada e status operacional de modelos."""

    def __init__(
        self,
        *,
        candidates: Sequence[CandidateView],
        store: ActiveModelStore,
        resolver: ActiveModelResolver | None = None,
        paid_tier_guard: PaidTierGuard | None = None,
        warmup_service: Any | None = None,
        audit_logger: AuditLogger | None = None,
        cost_ledger: CostLedger | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        default_candidate_id: str | None = None,
        fallback_policy: str = "refuse",
        scorecard_sha256: str = "00000000",
        availability_checker: Callable[[CandidateView], tuple[bool, str | None]] | None = None,
    ) -> None:
        self._candidates: tuple[CandidateView, ...] = tuple(
            item for item in candidates if not _is_discarded_candidate(item.candidate_id)
        )
        self._store = store
        self._resolver = resolver
        self._paid_tier_guard = paid_tier_guard
        self._warmup_service = warmup_service
        self._audit_logger = audit_logger or AuditLogger()
        self._cost_ledger = cost_ledger
        self._circuit_breaker = circuit_breaker
        self._default_candidate_id = default_candidate_id
        self._fallback_policy = fallback_policy
        self._scorecard_sha256 = scorecard_sha256
        self._availability_checker = availability_checker

    @staticmethod
    def recommend(candidates: Sequence[CandidateView]) -> CandidateView | None:
        """Seleciona o maior score entre elegíveis, selecionáveis, disponíveis e atualizados."""
        eligible = [
            item
            for item in candidates
            if item.selectable
            and item.is_eligible
            and item.is_available
            and not item.is_stale
            and not _is_discarded_candidate(item.candidate_id)
        ]
        if not eligible:
            return None
        return max(
            eligible,
            key=lambda item: (item.composite_score, -item.metrics.latency_p95_s),
        )

    def _active_candidate_id(self) -> str | None:
        stored = self._store.get()
        if stored and any(item.candidate_id == stored for item in self._candidates):
            return stored
        if self._default_candidate_id and any(
            item.candidate_id == self._default_candidate_id for item in self._candidates
        ):
            return self._default_candidate_id
        recommended = self.recommend(self._candidates)
        if recommended is not None:
            return recommended.candidate_id
        return self._candidates[0].candidate_id if self._candidates else None

    def _evaluate_candidate(
        self,
        candidate: CandidateView,
        *,
        active_id: str | None,
    ) -> CandidateView:
        is_available = candidate.is_available
        unavailable_reason = candidate.unavailable_reason
        if self._availability_checker is not None:
            is_available, unavailable_reason = self._availability_checker(candidate)

        model_version = candidate.model_version or _format_model_version(
            candidate.candidate_id,
            candidate.artifact_revision,
            self._scorecard_sha256,
        )
        return candidate.model_copy(
            update={
                "is_active": candidate.candidate_id == active_id,
                "is_available": is_available,
                "unavailable_reason": unavailable_reason,
                "model_version": model_version,
            }
        )

    def list_candidates(self) -> list[CandidateView]:
        """Retorna todos os candidatos válidos com estado de ativo, disponibilidade e recomendação."""
        active_id = self._active_candidate_id()
        evaluated = [
            self._evaluate_candidate(item, active_id=active_id) for item in self._candidates
        ]
        recommended = self.recommend(evaluated)
        recommended_id = recommended.candidate_id if recommended is not None else None
        return [
            item.model_copy(update={"is_recommended": item.candidate_id == recommended_id})
            for item in evaluated
        ]

    def overview(self) -> AssistantModelsOverview:
        """Retorna visão consolidada para `GET /api/admin/assistant-models`."""
        candidates = self.list_candidates()
        active_id = self._active_candidate_id()
        recommended = next((item.candidate_id for item in candidates if item.is_recommended), None)
        contingency_active = (
            self._circuit_breaker is not None and self._circuit_breaker.state == "open"
        )
        return AssistantModelsOverview(
            active_candidate_id=active_id,
            default_candidate_id=self._default_candidate_id,
            recommended_candidate_id=recommended,
            fallback_policy=self._fallback_policy,
            contingency_active=contingency_active,
            scorecard_sha256=self._scorecard_sha256,
            candidates=candidates,
            cost_projections_usd=dict(DEFAULT_COST_PROJECTIONS_USD),
        )

    def activate(self, candidate_id: str, admin_id: str) -> ActivationResult:
        """
        Ativa um candidato após validar elegibilidade (`AST-051`), tier pago (`AST-053`) e
        disponibilidade (`AST-052`). Persiste no store, audita `MODEL_ACTIVATED` e aquece se local.
        """
        cleaned_id = candidate_id.strip()
        if not cleaned_id or _is_discarded_candidate(cleaned_id):
            raise CandidateIneligibleError()

        candidates = self.list_candidates()
        target = next((item for item in candidates if item.candidate_id == cleaned_id), None)
        if target is None:
            raise CandidateIneligibleError()

        if not target.selectable or not target.is_eligible or target.is_stale:
            raise CandidateIneligibleError()

        if target.requires_paid_tier:
            if self._paid_tier_guard is None:
                self._audit_logger.record(
                    AuditEventType.LLM_TIER_CHECK,
                    actor_id=admin_id,
                    actor_role="ADMIN",
                    model=target.candidate_id,
                    payload={"tier_check": "blocked", "reason": "paid_tier_guard_missing"},
                )
                raise PaidTierRequiredError()
            try:
                self._paid_tier_guard.invalidate_cache()
                self._paid_tier_guard.assert_paid(actor_id=admin_id)
            except AssistantUnavailableError as exc:
                raise PaidTierRequiredError() from exc

        if not target.is_available:
            raise CandidateUnavailableError()

        previous_id = self._active_candidate_id()
        self._store.set(target.candidate_id, actor_id=admin_id)
        if self._resolver is not None:
            self._resolver.invalidate_cache()

        self._audit_logger.record(
            AuditEventType.MODEL_ACTIVATED,
            actor_id=admin_id,
            actor_role="ADMIN",
            model=target.candidate_id,
            payload={
                "previous_model": previous_id,
                "candidate_id": target.candidate_id,
                "model": target.candidate_id,
                "model_version": target.model_version,
            },
        )

        warmup_triggered = False
        if target.kind == "finetuned" and self._warmup_service is not None:
            trigger_fn = getattr(self._warmup_service, "trigger", None)
            if callable(trigger_fn):
                trigger_fn(target.candidate_id)
                warmup_triggered = True

        return ActivationResult(
            previous_candidate_id=previous_id,
            active_candidate_id=target.candidate_id,
            kind=target.kind,
            warmup_triggered=warmup_triggered,
            model_version=target.model_version,
        )

    def _build_budget_status(self) -> BudgetStatusView:
        if self._cost_ledger is None:
            return BudgetStatusView()
        daily_used = round(self._cost_ledger.daily_total_usd(), 6)
        monthly_used = round(self._cost_ledger.monthly_total_usd(), 6)
        daily_limit = getattr(self._cost_ledger, "_daily_budget_usd", 0.10) or 0.10
        monthly_limit = getattr(self._cost_ledger, "_monthly_budget_usd", 0.50) or 0.50
        daily_pct = round((daily_used / daily_limit) * 100.0, 2) if daily_limit > 0 else 0.0
        monthly_pct = round((monthly_used / monthly_limit) * 100.0, 2) if monthly_limit > 0 else 0.0
        return BudgetStatusView(
            daily_used_usd=daily_used,
            daily_limit_usd=daily_limit,
            daily_used_pct=daily_pct,
            monthly_used_usd=monthly_used,
            monthly_limit_usd=monthly_limit,
            monthly_used_pct=monthly_pct,
            warning_80pct=daily_pct >= 80.0 or monthly_pct >= 80.0,
        )

    def _build_paid_tier_status(self) -> PaidTierStatusView:
        if self._paid_tier_guard is None:
            return PaidTierStatusView(confirmed=False, checked_age_s=None)
        cached = self._paid_tier_guard.cached_status()
        confirmed = cached == TierStatus.PAGO or (
            getattr(self._paid_tier_guard, "_paid_tier_confirmed", False)
            and getattr(self._paid_tier_guard, "_not_contributor_confirmed", False)
            and cached is None
        )
        return PaidTierStatusView(confirmed=bool(confirmed), checked_age_s=None)

    def model_status(self) -> ModelStatusView:
        """Retorna estado operacional do modelo ativo, disparando warmup idempotente só se local COLD."""
        candidates = self.list_candidates()
        active_id = self._active_candidate_id()
        active = next((item for item in candidates if item.candidate_id == active_id), None)

        circuit_state: CircuitStateLiteral = (
            self._circuit_breaker.state if self._circuit_breaker is not None else "closed"
        )
        circuit_view = CircuitStatusView(state=circuit_state)
        paid_tier_view = self._build_paid_tier_status()
        budget_view = self._build_budget_status()
        contingency_active = circuit_state == "open"

        if active is None:
            return ModelStatusView(
                candidate_id="none",
                kind="finetuned",
                status="UNAVAILABLE",
                unavailable_reason="no_active_candidate",
                fallback_policy=self._fallback_policy,
                contingency_active=contingency_active,
                circuit=circuit_view,
                paid_tier=paid_tier_view,
                budget=budget_view,
            )

        if active.kind == "api":
            if not active.is_available:
                api_status: ModelStatusLiteral = "UNAVAILABLE"
                reason = active.unavailable_reason or "service_unreachable"
            elif active.requires_paid_tier and not paid_tier_view.confirmed:
                api_status = "UNAVAILABLE"
                reason = "paid_tier_unconfirmed"
            elif circuit_state == "open":
                api_status = "UNAVAILABLE"
                reason = "circuit_open"
            elif budget_view.daily_used_pct >= 100.0 or budget_view.monthly_used_pct >= 100.0:
                api_status = "UNAVAILABLE"
                reason = "budget_exceeded"
            else:
                api_status = "READY"
                reason = None
            return ModelStatusView(
                candidate_id=active.candidate_id,
                kind="api",
                status=api_status,
                retry_after_s=None,
                unavailable_reason=reason,
                fallback_policy=self._fallback_policy,
                contingency_active=contingency_active,
                circuit=circuit_view,
                paid_tier=paid_tier_view,
                budget=budget_view,
            )

        # Modelo local fine-tuned: consulta warmup e dispara trigger idempotente se COLD.
        status_val: ModelStatusLiteral = "READY" if active.is_available else "UNAVAILABLE"
        retry_after_s: int | None = None
        unavailable_reason = None if active.is_available else (active.unavailable_reason or "service_unreachable")

        if self._warmup_service is not None:
            status_fn = getattr(self._warmup_service, "status", None)
            if callable(status_fn):
                raw_status = status_fn(active.candidate_id)
                if isinstance(raw_status, dict):
                    status_val = str(raw_status.get("status", "READY")).upper()  # type: ignore[assignment]
                    retry_after_s = raw_status.get("retry_after_s")
                else:
                    status_val = str(raw_status).upper()  # type: ignore[assignment]

            if status_val == "COLD":
                trigger_fn = getattr(self._warmup_service, "trigger", None)
                if callable(trigger_fn):
                    trigger_fn(active.candidate_id)
                status_val = "LOADING"
                retry_after_s = retry_after_s or 15
            elif status_val == "LOADING":
                retry_after_s = retry_after_s or 15

        return ModelStatusView(
            candidate_id=active.candidate_id,
            kind="finetuned",
            status=status_val,
            retry_after_s=retry_after_s,
            unavailable_reason=unavailable_reason,
            fallback_policy=self._fallback_policy,
            contingency_active=contingency_active,
            circuit=circuit_view,
            paid_tier=paid_tier_view,
            budget=budget_view,
        )
