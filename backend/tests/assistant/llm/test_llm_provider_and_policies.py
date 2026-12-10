"""
==================================================================================================
TESTES TDD (R2 / F7): LLM Provider, Políticas de Fallback, Circuito, Cotas, Tier, Cache e Guards
==================================================================================================
Objetivo:
    Validar (TDD First — antes do código produtivo; ZERO testes `llm_live`, 100% determinístico)
    os contratos da Rodada R2 da Fase F7:
      - `app/assistant/llm/active_model.py`: `ActiveModelStore`, `ActiveModelResolver`
      - `app/assistant/llm/contingency.py`: `CircuitBreaker`, `FallbackPolicy`, `ContingencyCoordinator`
      - `app/assistant/llm/paid_tier.py`: `TierStatus`, `PaidTierGuard`
      - `app/assistant/llm/rate_limit.py`: `RateLimiter`
      - `app/assistant/llm/cost_ledger.py`: `CostLedger`
      - `app/assistant/llm/pricing.py`: `estimate_cost_usd`
      - `app/assistant/llm/data_guard.py`: `validate_external_patient_context`
      - `app/assistant/llm/response_cache.py`: `ExactResponseCache`
      - `app/assistant/llm/deadline.py`: `RequestDeadline`
      - `app/assistant/llm/skew_check.py`: `check_candidate_skew`

Referências:
    - `.agents/docs/plans/F07-assistente-langchain.md` (Alinhamento final + R2 `tester#1`)
    - `backend/app/assistant/schemas/llm.py` (`ModelCandidate`, `UsageRecord`, etc.)
    - `backend/app/assistant/errors.py` (`AST-021`, `AST-022`, `AST-023`, `AST-024`, `AST-054`, `AST-055`)
==================================================================================================
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.assistant.audit.logger import AuditLogger
from app.assistant.errors import (
    AssistantDomainError,
    AssistantUnavailableError,
    BudgetExceededError,
    GenerationTimeoutError,
    ModelLoadingError,
    ProviderError,
    QuotaExceededError,
)
from app.assistant.schemas.answer import AnswerIntent, AssistantAnswer, Citation
from app.assistant.schemas.audit import AuditEvent, AuditEventType
from app.assistant.schemas.llm import ModelCandidate

# ------------------------------------------------------------------------------------------------
# Helpers e fixtures determinísticas (sem rede, sem LLM real, relógios injetados)
# ------------------------------------------------------------------------------------------------


class _SpyAuditSink:
    """Sink em memória determinístico para inspecionar eventos emitidos."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def emit(self, event: AuditEvent) -> None:
        self.events.append(event)


class _FakeMonotonicClock:
    """Relógio monotônico controlável para testes de TTL, circuito e deadline."""

    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakeWallClock:
    """Relógio UTC controlável para testes de virada de dia/mês em cotas e orçamento."""

    def __init__(self, initial: datetime) -> None:
        self.now = initial

    def __call__(self) -> datetime:
        return self.now


def _make_finetuned_candidate(
    candidate_id: str = "qwen3-8b-healthai-ft-v1",
    *,
    is_eligible: bool = True,
    is_recommended: bool = True,
    composite_score: float = 0.88,
    system_prompt_sha256: str | None = "a" * 64,
    chat_template_sha256: str | None = "b" * 64,
) -> ModelCandidate:
    return ModelCandidate(
        candidate_id=candidate_id,
        serving_ref=f"{candidate_id}.gguf",
        kind="finetuned",
        retrieval_backend="pgvector",
        is_eligible=is_eligible,
        is_recommended=is_recommended,
        composite_score=composite_score,
        requires_paid_tier=False,
        system_prompt_sha256=system_prompt_sha256,
        chat_template_sha256=chat_template_sha256,
        max_output_tokens=1024,
        ctx_size=4096,
    )


def _make_hydrogen_candidate(
    candidate_id: str = "gemini-4-hydrogen-pgv",
    *,
    is_eligible: bool = True,
    is_recommended: bool = False,
    composite_score: float = 0.95,
) -> ModelCandidate:
    return ModelCandidate(
        candidate_id=candidate_id,
        serving_ref="gemini-4-hydrogen",
        kind="api",
        retrieval_backend="pgvector",
        is_eligible=is_eligible,
        is_recommended=is_recommended,
        composite_score=composite_score,
        requires_paid_tier=True,
        max_output_tokens=4096,
        ctx_size=1_000_000,
    )


def _make_answer(
    answer: str = "Conduta recomendada conforme diretriz INCA para BI-RADS 3: seguimento em 6 meses.",
    *,
    model: str = "qwen3-8b-healthai-ft-v1",
    intent: AnswerIntent = AnswerIntent.protocol_question,
) -> AssistantAnswer:
    return AssistantAnswer(
        answer=answer,
        citations=[
            Citation(
                source_type="protocol",
                document="diretrizes_inca_mama.pdf",
                page=12,
                section="BI-RADS 3",
                chunk_id="chk_0001",
                excerpt="Controle mamográfico em 6 meses.",
                score=0.91,
            )
        ],
        patient_data_used=[],
        confidence=0.91,
        requires_human_validation=False,
        guardrail_flags=[],
        model=model,
        intent=intent,
        prompt_version="v1",
    )


# ================================================================================================
# 1. ActiveModelStore e ActiveModelResolver (app/assistant/llm/active_model.py)
# ================================================================================================


class TestActiveModelStoreAndResolver:
    """Valida persistência em JSON local e ordem de resolução fail-safe sem promoção silenciosa."""

    def test_store_returns_none_when_file_does_not_exist(self, tmp_path: Path) -> None:
        # Arrange
        from app.assistant.llm.active_model import ActiveModelStore

        store_path = tmp_path / "active_model.json"
        store = ActiveModelStore(store_path)

        # Act
        choice = store.get()

        # Assert
        assert choice is None

    def test_store_persists_choice_in_json_and_survives_cold_start(self, tmp_path: Path) -> None:
        # Arrange
        from app.assistant.llm.active_model import ActiveModelStore

        store_path = tmp_path / "nested" / "active_model.json"
        store_before = ActiveModelStore(store_path)

        # Act
        store_before.set("qwen3-8b-healthai-ft-v2", actor_id="admin_ops")
        store_after = ActiveModelStore(store_path)
        persisted = store_after.get()

        # Assert
        assert persisted == "qwen3-8b-healthai-ft-v2"
        assert store_path.is_file()
        raw = json.loads(store_path.read_text(encoding="utf-8"))
        assert raw["candidate_id"] == "qwen3-8b-healthai-ft-v2"

    def test_store_overwrites_previous_choice(self, tmp_path: Path) -> None:
        # Arrange
        from app.assistant.llm.active_model import ActiveModelStore

        store = ActiveModelStore(tmp_path / "active_model.json")
        store.set("qwen3-8b-healthai-ft-v1")

        # Act
        store.set("qwen3-8b-healthai-ft-v2")

        # Assert
        assert store.get() == "qwen3-8b-healthai-ft-v2"

    def test_resolver_prioritizes_admin_choice_including_explicit_hydrogen(
        self, tmp_path: Path
    ) -> None:
        # Arrange
        from app.assistant.llm.active_model import ActiveModelResolver, ActiveModelStore

        ft = _make_finetuned_candidate("ft-rec", is_recommended=True, is_eligible=True)
        hydrogen = _make_hydrogen_candidate("gemini-4-hydrogen-pgv", is_recommended=False)
        store = ActiveModelStore(tmp_path / "active_model.json")
        store.set(hydrogen.candidate_id, actor_id="admin_ops")
        resolver = ActiveModelResolver(
            candidates=[ft, hydrogen],
            store=store,
            default_candidate="ft-rec",
        )

        # Act
        resolved = resolver.resolve()

        # Assert
        assert resolved.candidate_id == "gemini-4-hydrogen-pgv"

    def test_resolver_step2_selects_recommended_eligible_finetuned_and_ignores_hydrogen(
        self, tmp_path: Path
    ) -> None:
        # Arrange
        from app.assistant.llm.active_model import ActiveModelResolver, ActiveModelStore

        hydrogen_higher = _make_hydrogen_candidate(
            "gemini-4-hydrogen-pgv",
            is_recommended=True,
            is_eligible=True,
            composite_score=0.99,
        )
        ft_ineligible = _make_finetuned_candidate(
            "ft-ineligible",
            is_recommended=True,
            is_eligible=False,
            composite_score=0.95,
        )
        ft_lower = _make_finetuned_candidate(
            "ft-rec-low",
            is_recommended=True,
            is_eligible=True,
            composite_score=0.81,
        )
        ft_best = _make_finetuned_candidate(
            "ft-rec-best",
            is_recommended=True,
            is_eligible=True,
            composite_score=0.90,
        )
        store = ActiveModelStore(tmp_path / "active_model.json")
        resolver = ActiveModelResolver(
            candidates=[hydrogen_higher, ft_ineligible, ft_lower, ft_best],
            store=store,
            default_candidate="ft-rec-low",
        )

        # Act
        resolved = resolver.resolve()

        # Assert
        assert resolved.candidate_id == "ft-rec-best"
        assert resolved.kind == "finetuned"

    def test_resolver_step3_falls_back_to_default_candidate_when_no_recommended_finetuned(
        self, tmp_path: Path
    ) -> None:
        # Arrange
        from app.assistant.llm.active_model import ActiveModelResolver, ActiveModelStore

        hydrogen = _make_hydrogen_candidate("gemini-4-hydrogen-pgv", is_recommended=True)
        ft_default = _make_finetuned_candidate(
            "ft-finalist-f3",
            is_recommended=False,
            is_eligible=True,
        )
        store = ActiveModelStore(tmp_path / "active_model.json")
        resolver = ActiveModelResolver(
            candidates=[hydrogen, ft_default],
            store=store,
            default_candidate="ft-finalist-f3",
        )

        # Act
        resolved = resolver.resolve()

        # Assert
        assert resolved.candidate_id == "ft-finalist-f3"
        assert resolved.kind == "finetuned"

    @pytest.mark.parametrize(
        "forbidden_default",
        [
            "gemini-4-hydrogen",
            "gemini-4-hydrogen-pgv",
            "GEMINI-3.8-flash",
            "custom-hydrogen-v1",
            "gemini-4-neon",
            "neon-preview",
        ],
    )
    def test_resolver_rejects_gemini_hydrogen_and_neon_as_default_candidate(
        self, tmp_path: Path, forbidden_default: str
    ) -> None:
        # Arrange
        from app.assistant.llm.active_model import ActiveModelResolver, ActiveModelStore

        store = ActiveModelStore(tmp_path / "active_model.json")

        # Act & Assert
        with pytest.raises(ValueError):
            ActiveModelResolver(
                candidates=[_make_finetuned_candidate()],
                store=store,
                default_candidate=forbidden_default,
            )

    def test_resolver_never_resolves_hydrogen_in_steps_2_or_3_and_raises_ast_021(
        self, tmp_path: Path
    ) -> None:
        # Arrange
        from app.assistant.llm.active_model import ActiveModelResolver, ActiveModelStore

        hydrogen = _make_hydrogen_candidate(
            "gemini-4-hydrogen-pgv",
            is_recommended=True,
            is_eligible=True,
        )
        store = ActiveModelStore(tmp_path / "active_model.json")
        resolver = ActiveModelResolver(
            candidates=[hydrogen],
            store=store,
            default_candidate=None,
        )

        # Act & Assert
        with pytest.raises(AssistantUnavailableError) as exc_info:
            resolver.resolve()
        assert exc_info.value.code == "AST-021"

    def test_resolver_refreshes_after_cache_ttl_expires(self, tmp_path: Path) -> None:
        # Arrange
        from app.assistant.llm.active_model import ActiveModelResolver, ActiveModelStore

        clock = _FakeMonotonicClock(100.0)
        ft1 = _make_finetuned_candidate("ft-1", is_recommended=True)
        ft2 = _make_finetuned_candidate("ft-2", is_recommended=False)
        store = ActiveModelStore(tmp_path / "active_model.json")
        resolver = ActiveModelResolver(
            candidates=[ft1, ft2],
            store=store,
            cache_ttl_s=60.0,
            clock=clock,
        )

        # Act
        first = resolver.resolve()
        store.set("ft-2")
        within_ttl = resolver.resolve()
        clock.advance(61.0)
        after_ttl = resolver.resolve()

        # Assert
        assert first.candidate_id == "ft-1"
        assert within_ttl.candidate_id == "ft-1"
        assert after_ttl.candidate_id == "ft-2"


# ================================================================================================
# 2. CircuitBreaker e ContingencyCoordinator (app/assistant/llm/contingency.py)
# ================================================================================================


class TestCircuitBreaker:
    """Valida abertura por 3 transitórias em 60s, 1 persistente imediata e imunidade a cold start."""

    def test_opens_after_three_transient_failures_within_window_and_allows_probe_after_open_s(
        self,
    ) -> None:
        # Arrange
        from app.assistant.llm.contingency import CircuitBreaker

        clock = _FakeMonotonicClock(0.0)
        sink = _SpyAuditSink()
        cb = CircuitBreaker(
            failure_threshold=3,
            window_s=60.0,
            open_s=300.0,
            clock=clock,
            audit=AuditLogger(sinks=[sink]),
        )

        # Act
        cb.record_transient_failure()
        clock.advance(10.0)
        cb.record_transient_failure()
        still_closed = cb.allow_request()
        clock.advance(10.0)
        cb.record_transient_failure()
        blocked_when_open = cb.allow_request()
        clock.advance(301.0)
        half_open_probe = cb.allow_request()
        cb.record_success()
        reclosed = cb.allow_request()

        # Assert
        assert still_closed is True
        assert blocked_when_open is False
        assert half_open_probe is True
        assert reclosed is True
        assert any(e.event_type == AuditEventType.LLM_CIRCUIT for e in sink.events)

    def test_transient_failures_outside_60s_window_do_not_open_circuit(self) -> None:
        # Arrange
        from app.assistant.llm.contingency import CircuitBreaker

        clock = _FakeMonotonicClock(0.0)
        cb = CircuitBreaker(failure_threshold=3, window_s=60.0, open_s=300.0, clock=clock)

        # Act
        cb.record_transient_failure()
        clock.advance(40.0)
        cb.record_transient_failure()
        clock.advance(30.0)  # primeira falha já tem 70s (> 60s)
        cb.record_transient_failure()

        # Assert
        assert cb.allow_request() is True

    def test_cold_start_ast_022_never_counts_as_failure(self) -> None:
        # Arrange
        from app.assistant.llm.contingency import CircuitBreaker

        cb = CircuitBreaker(failure_threshold=3, window_s=60.0, open_s=300.0)

        # Act
        for _ in range(4):
            cb.record_cold_start()

        # Assert
        assert cb.allow_request() is True

    def test_single_persistent_failure_opens_circuit_immediately(self) -> None:
        # Arrange
        from app.assistant.llm.contingency import CircuitBreaker

        cb = CircuitBreaker(failure_threshold=3, window_s=60.0, open_s=300.0)

        # Act
        cb.record_persistent_failure()

        # Assert
        assert cb.allow_request() is False


class TestContingencyCoordinator:
    """Valida políticas `refuse`, `gemini_on_failure`, `gemini_on_failure_or_cold` e travas (a)-(g)."""

    def _build_coordinator(
        self,
        *,
        policy: str = "gemini_on_failure",
        hydrogen_eligible: bool = True,
        paid_tier_confirmed: bool = True,
        probe_status: str = "PAGO",
        daily_budget_usd: float = 0.10,
        hydrogen_user_limit: int = 5,
        fallback_circuit_open: bool = False,
        audit_sink: _SpyAuditSink | None = None,
    ):
        from app.assistant.llm.contingency import CircuitBreaker, ContingencyCoordinator
        from app.assistant.llm.cost_ledger import CostLedger
        from app.assistant.llm.paid_tier import PaidTierGuard, TierStatus
        from app.assistant.llm.rate_limit import RateLimiter

        probe_calls = {"count": 0}

        def _probe() -> TierStatus:
            probe_calls["count"] += 1
            return TierStatus(probe_status)

        tier_guard = PaidTierGuard(
            probe=_probe,
            paid_tier_confirmed=paid_tier_confirmed,
            not_contributor_confirmed=paid_tier_confirmed,
            method="flex_probe",
            ttl_s=900.0,
        )
        fallback_cb = CircuitBreaker(failure_threshold=3, window_s=60.0, open_s=300.0)
        if fallback_circuit_open:
            fallback_cb.record_persistent_failure()

        coordinator = ContingencyCoordinator(
            policy=policy,
            fallback_candidate=_make_hydrogen_candidate(is_eligible=hydrogen_eligible),
            paid_tier_guard=tier_guard,
            rate_limiter=RateLimiter(hydrogen_user_daily_limit=hydrogen_user_limit),
            cost_ledger=CostLedger(daily_budget_usd=daily_budget_usd, monthly_budget_usd=0.50),
            fallback_circuit=fallback_cb,
            audit=AuditLogger(sinks=[audit_sink]) if audit_sink is not None else None,
        )
        return coordinator, probe_calls

    def test_refuse_policy_never_allows_fallback_on_failure_or_cold(self) -> None:
        # Arrange
        from app.assistant.llm.deadline import RequestDeadline

        coordinator, probe_calls = self._build_coordinator(policy="refuse")
        deadline = RequestDeadline(total_budget_s=55.0)

        # Act & Assert
        with pytest.raises(AssistantUnavailableError) as failure_exc:
            coordinator.resolve_fallback(
                failure_kind="failure",
                question="Qual a conduta para BI-RADS 3?",
                actor_id="dr_clara",
                deadline=deadline,
            )
        with pytest.raises(ModelLoadingError) as cold_exc:
            coordinator.resolve_fallback(
                failure_kind="cold",
                question="Qual a conduta para BI-RADS 3?",
                actor_id="dr_clara",
                deadline=deadline,
            )

        assert failure_exc.value.code == "AST-021"
        assert cold_exc.value.code == "AST-022"
        assert probe_calls["count"] == 0

    def test_gemini_on_failure_approves_hydrogen_on_failure_and_emits_audit(self) -> None:
        # Arrange
        from app.assistant.llm.deadline import RequestDeadline

        sink = _SpyAuditSink()
        coordinator, probe_calls = self._build_coordinator(
            policy="gemini_on_failure",
            audit_sink=sink,
        )
        deadline = RequestDeadline(total_budget_s=55.0)

        # Act
        target = coordinator.resolve_fallback(
            failure_kind="failure",
            question="Qual a conduta para BI-RADS 3?",
            actor_id="dr_clara",
            deadline=deadline,
        )

        # Assert
        assert target.candidate_id == "gemini-4-hydrogen-pgv"
        assert probe_calls["count"] == 1
        assert any(e.event_type == AuditEventType.LLM_FALLBACK for e in sink.events)

    def test_gemini_on_failure_returns_ast_022_on_cold_start_without_calling_gemini(self) -> None:
        # Arrange
        from app.assistant.llm.deadline import RequestDeadline

        coordinator, probe_calls = self._build_coordinator(policy="gemini_on_failure")
        deadline = RequestDeadline(total_budget_s=55.0)

        # Act & Assert
        with pytest.raises(ModelLoadingError) as exc_info:
            coordinator.resolve_fallback(
                failure_kind="cold",
                question="Qual a conduta para BI-RADS 3?",
                actor_id="dr_clara",
                deadline=deadline,
            )
        assert exc_info.value.code == "AST-022"
        assert probe_calls["count"] == 0

    def test_gemini_on_failure_or_cold_allows_hydrogen_on_cold_start(self) -> None:
        # Arrange
        from app.assistant.llm.deadline import RequestDeadline

        coordinator, _ = self._build_coordinator(policy="gemini_on_failure_or_cold")
        deadline = RequestDeadline(total_budget_s=55.0)

        # Act
        target = coordinator.resolve_fallback(
            failure_kind="cold",
            question="Qual a conduta para BI-RADS 3?",
            actor_id="dr_clara",
            deadline=deadline,
        )

        # Assert
        assert target.candidate_id == "gemini-4-hydrogen-pgv"

    def test_blocks_fallback_when_patient_code_is_present_with_ast_021(self) -> None:
        # Arrange
        from app.assistant.llm.deadline import RequestDeadline

        coordinator, probe_calls = self._build_coordinator(policy="gemini_on_failure")
        deadline = RequestDeadline(total_budget_s=55.0)

        # Act & Assert
        with pytest.raises(AssistantDomainError) as exc_info:
            coordinator.resolve_fallback(
                failure_kind="failure",
                question="Quais exames pendentes da paciente?",
                actor_id="dr_clara",
                deadline=deadline,
                patient_code="PAC-001",
            )
        assert exc_info.value.code == "AST-021"
        assert probe_calls["count"] == 0

    def test_blocks_fallback_when_pii_detected_in_question_with_ast_021(self) -> None:
        # Arrange
        from app.assistant.llm.deadline import RequestDeadline

        coordinator, probe_calls = self._build_coordinator(policy="gemini_on_failure")
        deadline = RequestDeadline(total_budget_s=55.0)

        # Act & Assert
        with pytest.raises(AssistantDomainError) as exc_info:
            coordinator.resolve_fallback(
                failure_kind="failure",
                question="Qual conduta para paciente CPF 123.456.789-01 com BI-RADS 4?",
                actor_id="dr_clara",
                deadline=deadline,
            )
        assert exc_info.value.code == "AST-021"
        assert probe_calls["count"] == 0

    def test_blocks_fallback_when_tier_is_not_pago(self) -> None:
        # Arrange
        from app.assistant.llm.deadline import RequestDeadline

        coordinator, _ = self._build_coordinator(
            policy="gemini_on_failure",
            probe_status="GRATUITO",
        )
        deadline = RequestDeadline(total_budget_s=55.0)

        # Act & Assert
        with pytest.raises(AssistantDomainError):
            coordinator.resolve_fallback(
                failure_kind="failure",
                question="Qual a conduta para BI-RADS 3?",
                actor_id="dr_clara",
                deadline=deadline,
            )

    def test_blocks_fallback_when_candidate_is_ineligible(self) -> None:
        # Arrange
        from app.assistant.llm.deadline import RequestDeadline

        coordinator, probe_calls = self._build_coordinator(
            policy="gemini_on_failure",
            hydrogen_eligible=False,
        )
        deadline = RequestDeadline(total_budget_s=55.0)

        # Act & Assert
        with pytest.raises(AssistantUnavailableError) as exc_info:
            coordinator.resolve_fallback(
                failure_kind="failure",
                question="Qual a conduta para BI-RADS 3?",
                actor_id="dr_clara",
                deadline=deadline,
            )
        assert exc_info.value.code == "AST-021"
        assert probe_calls["count"] == 0

    def test_blocks_fallback_when_deadline_has_no_budget(self) -> None:
        # Arrange
        from app.assistant.llm.deadline import RequestDeadline

        clock = _FakeMonotonicClock(0.0)
        deadline = RequestDeadline(total_budget_s=55.0, min_generation_window_s=10.0, clock=clock)
        clock.advance(47.0)  # restam apenas 8s (< 10s)
        coordinator, probe_calls = self._build_coordinator(policy="gemini_on_failure")

        # Act & Assert
        with pytest.raises(GenerationTimeoutError) as exc_info:
            coordinator.resolve_fallback(
                failure_kind="failure",
                question="Qual a conduta para BI-RADS 3?",
                actor_id="dr_clara",
                deadline=deadline,
            )
        assert exc_info.value.code == "AST-023"
        assert probe_calls["count"] == 0

    def test_blocks_fallback_when_fallback_circuit_is_open(self) -> None:
        # Arrange
        from app.assistant.llm.deadline import RequestDeadline

        coordinator, probe_calls = self._build_coordinator(
            policy="gemini_on_failure",
            fallback_circuit_open=True,
        )
        deadline = RequestDeadline(total_budget_s=55.0)

        # Act & Assert
        with pytest.raises(ProviderError) as exc_info:
            coordinator.resolve_fallback(
                failure_kind="failure",
                question="Qual a conduta para BI-RADS 3?",
                actor_id="dr_clara",
                deadline=deadline,
            )
        assert exc_info.value.code == "AST-024"
        assert probe_calls["count"] == 0


# ================================================================================================
# 3. PaidTierGuard lazy (app/assistant/llm/paid_tier.py)
# ================================================================================================


class TestPaidTierGuard:
    """Valida checagem lazy de tier pago com TTL <= 900s, fail-closed e auditoria sem segredos."""

    def test_is_lazy_and_never_calls_probe_at_construction(self) -> None:
        # Arrange
        from app.assistant.llm.paid_tier import PaidTierGuard, TierStatus

        called = {"count": 0}

        def _probe() -> TierStatus:
            called["count"] += 1
            return TierStatus.PAGO

        # Act
        guard = PaidTierGuard(
            probe=_probe,
            paid_tier_confirmed=True,
            not_contributor_confirmed=True,
            ttl_s=900.0,
        )

        # Assert
        assert called["count"] == 0
        assert guard.cached_status() is None

    def test_rejects_ttl_greater_than_900_seconds(self) -> None:
        # Arrange
        from app.assistant.llm.paid_tier import PaidTierGuard, TierStatus

        # Act & Assert
        with pytest.raises(ValueError):
            PaidTierGuard(
                probe=lambda: TierStatus.PAGO,
                paid_tier_confirmed=True,
                not_contributor_confirmed=True,
                ttl_s=901.0,
            )

    def test_caches_pago_within_ttl_and_rechecks_after_expiry(self) -> None:
        # Arrange
        from app.assistant.llm.paid_tier import PaidTierGuard, TierStatus

        clock = _FakeMonotonicClock(0.0)
        calls = {"count": 0}
        sink = _SpyAuditSink()

        def _probe() -> TierStatus:
            calls["count"] += 1
            return TierStatus.PAGO

        guard = PaidTierGuard(
            probe=_probe,
            paid_tier_confirmed=True,
            not_contributor_confirmed=True,
            method="flex_probe",
            ttl_s=900.0,
            clock=clock,
            audit=AuditLogger(sinks=[sink]),
        )

        # Act
        first = guard.assert_paid()
        clock.advance(800.0)
        second = guard.assert_paid()
        clock.advance(160.0)  # total 960s (16 min > 15 min)
        third = guard.assert_paid()

        # Assert
        assert first == TierStatus.PAGO
        assert second == TierStatus.PAGO
        assert third == TierStatus.PAGO
        assert calls["count"] == 2
        tier_events = [e for e in sink.events if e.event_type == AuditEventType.LLM_TIER_CHECK]
        assert len(tier_events) == 2
        for event in tier_events:
            serialized = event.model_dump_json().lower()
            assert "api_key" not in serialized
            assert "project_id" not in serialized

    @pytest.mark.parametrize(
        "paid_flag,not_contrib_flag",
        [(False, True), (True, False), (False, False)],
    )
    def test_fail_closed_when_human_confirmation_flags_are_false(
        self, paid_flag: bool, not_contrib_flag: bool
    ) -> None:
        # Arrange
        from app.assistant.llm.paid_tier import PaidTierGuard, TierStatus

        called = {"count": 0}

        def _probe() -> TierStatus:
            called["count"] += 1
            return TierStatus.PAGO

        guard = PaidTierGuard(
            probe=_probe,
            paid_tier_confirmed=paid_flag,
            not_contributor_confirmed=not_contrib_flag,
            ttl_s=900.0,
        )

        # Act & Assert
        with pytest.raises(AssistantDomainError):
            guard.assert_paid()
        assert called["count"] == 0

    @pytest.mark.parametrize("status_name", ["GRATUITO", "INDETERMINADO", "ERRO"])
    def test_fail_closed_when_probe_returns_non_pago_status(self, status_name: str) -> None:
        # Arrange
        from app.assistant.llm.paid_tier import PaidTierGuard, TierStatus

        guard = PaidTierGuard(
            probe=lambda: TierStatus(status_name),
            paid_tier_confirmed=True,
            not_contributor_confirmed=True,
            ttl_s=900.0,
        )

        # Act & Assert
        with pytest.raises(AssistantDomainError):
            guard.assert_paid()


# ================================================================================================
# 4. RateLimiter, CostLedger e Pricing (rate_limit.py, cost_ledger.py, pricing.py)
# ================================================================================================


class TestRateLimiterCostLedgerAndPricing:
    """Valida cotas diárias (15/40 fine-tuned, 5 Hydrogen), orçamento ($0.10/$0.50) e tabela de preços."""

    def test_finetuned_user_quota_allows_15_and_blocks_16th_with_ast_054(self) -> None:
        # Arrange
        from app.assistant.llm.rate_limit import RateLimiter

        limiter = RateLimiter(
            finetuned_user_daily_limit=15,
            finetuned_global_daily_limit=40,
            hydrogen_user_daily_limit=5,
        )

        # Act
        for _ in range(15):
            limiter.check_and_consume("dr_ana", "finetuned")

        # Assert
        with pytest.raises(QuotaExceededError) as exc_info:
            limiter.check_and_consume("dr_ana", "finetuned")
        assert exc_info.value.code == "AST-054"
        assert exc_info.value.http_status == 429

    def test_finetuned_global_quota_allows_40_and_blocks_41st_with_ast_054(self) -> None:
        # Arrange
        from app.assistant.llm.rate_limit import RateLimiter

        limiter = RateLimiter(
            finetuned_user_daily_limit=15,
            finetuned_global_daily_limit=40,
            hydrogen_user_daily_limit=5,
        )

        # Act
        for idx in range(40):
            user = f"dr_user_{idx // 10}"  # 4 usuários x 10 chamadas = 40
            limiter.check_and_consume(user, "finetuned")

        # Assert
        with pytest.raises(QuotaExceededError) as exc_info:
            limiter.check_and_consume("dr_user_9", "finetuned")
        assert exc_info.value.code == "AST-054"

    def test_hydrogen_user_quota_allows_5_and_blocks_6th_with_ast_054(self) -> None:
        # Arrange
        from app.assistant.llm.rate_limit import RateLimiter

        limiter = RateLimiter(hydrogen_user_daily_limit=5)

        # Act
        for _ in range(5):
            limiter.check_and_consume("dr_bruno", "api")

        # Assert
        with pytest.raises(QuotaExceededError) as exc_info:
            limiter.check_and_consume("dr_bruno", "api")
        assert exc_info.value.code == "AST-054"

    def test_cost_ledger_blocks_when_daily_budget_0_10_exceeded_with_ast_055(self) -> None:
        # Arrange
        from app.assistant.llm.cost_ledger import CostLedger

        clock = _FakeWallClock(datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc))
        ledger = CostLedger(daily_budget_usd=0.10, monthly_budget_usd=0.50, clock=clock)
        ledger.record_cost(0.095, actor_id="dr_ana")

        # Act & Assert
        with pytest.raises(BudgetExceededError) as exc_info:
            ledger.check_budget(estimated_cost_usd=0.01)
        assert exc_info.value.code == "AST-055"
        assert exc_info.value.http_status == 503

    def test_cost_ledger_blocks_when_monthly_budget_0_50_exceeded_across_days(self) -> None:
        # Arrange
        from app.assistant.llm.cost_ledger import CostLedger

        clock = _FakeWallClock(datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc))
        ledger = CostLedger(daily_budget_usd=0.10, monthly_budget_usd=0.50, clock=clock)

        for day in range(1, 6):
            clock.now = datetime(2026, 12, day, 18, 0, tzinfo=timezone.utc)
            ledger.record_cost(0.10, actor_id="dr_ana")

        clock.now = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)

        # Act & Assert
        assert ledger.daily_total_usd() == pytest.approx(0.0)
        assert ledger.monthly_total_usd() == pytest.approx(0.50)
        with pytest.raises(BudgetExceededError) as exc_info:
            ledger.check_budget(estimated_cost_usd=0.01)
        assert exc_info.value.code == "AST-055"

    def test_cost_ledger_rejects_negative_cost(self) -> None:
        # Arrange
        from app.assistant.llm.cost_ledger import CostLedger

        ledger = CostLedger()

        # Act & Assert
        with pytest.raises(ValueError):
            ledger.record_cost(-0.01)

    def test_estimate_cost_usd_matches_hydrogen_pricing_table(self) -> None:
        # Arrange
        from app.assistant.llm.pricing import estimate_cost_usd

        # Act: 1M input ($1.50) + 1M output ($7.50) = $9.00
        full_million = estimate_cost_usd(
            "gemini-4-hydrogen-pgv",
            input_tokens=1_000_000,
            output_tokens=1_000_000,
        )
        # Thinking tokens cobrados na tarifa de saída ($7.50/1M)
        with_thinking = estimate_cost_usd(
            "gemini-4-hydrogen",
            input_tokens=2_000,
            output_tokens=500,
            thinking_tokens=500,
        )
        local_cost = estimate_cost_usd(
            "qwen3-8b-healthai-ft-v1",
            input_tokens=10_000,
            output_tokens=2_000,
        )

        # Assert
        assert full_million == pytest.approx(9.00, rel=1e-6)
        # (2000 * 1.50 + 1000 * 7.50) / 1_000_000 = 0.0105
        assert with_thinking == pytest.approx(0.0105, rel=1e-6)
        assert local_cost == pytest.approx(0.0)


# ================================================================================================
# 5. Guarda de Dado Real (app/assistant/llm/data_guard.py)
# ================================================================================================


class TestDataGuard:
    """Valida bloqueio de contexto de paciente real, código inválido ou PII antes de sair do backend."""

    def test_accepts_clean_synthetic_patient_context(self) -> None:
        # Arrange
        from app.assistant.llm.data_guard import validate_external_patient_context

        # Act & Assert (não deve lançar exceção)
        validate_external_patient_context(
            data_mode="synthetic",
            patient_code="PAC-007",
            patient_context="Paciente PAC-007, ano de nascimento 1978, BI-RADS 3 pendente.",
        )

    def test_rejects_non_synthetic_data_mode(self) -> None:
        # Arrange
        from app.assistant.llm.data_guard import validate_external_patient_context

        # Act & Assert
        with pytest.raises(AssistantDomainError) as exc_info:
            validate_external_patient_context(
                data_mode="production",
                patient_code="PAC-007",
                patient_context="Contexto clínico sintético.",
            )
        assert exc_info.value.code == "AST-021"

    @pytest.mark.parametrize("bad_code", [None, "", "PAC-1", "pac-001", "12345678901"])
    def test_rejects_invalid_patient_code(self, bad_code: str | None) -> None:
        # Arrange
        from app.assistant.llm.data_guard import validate_external_patient_context

        # Act & Assert
        with pytest.raises(AssistantDomainError) as exc_info:
            validate_external_patient_context(
                data_mode="synthetic",
                patient_code=bad_code,
                patient_context="Contexto clínico.",
            )
        assert exc_info.value.code == "AST-021"

    def test_rejects_pii_inside_patient_context_and_audits_without_leaking(self) -> None:
        # Arrange
        from app.assistant.llm.data_guard import validate_external_patient_context

        sink = _SpyAuditSink()
        audit = AuditLogger(sinks=[sink])

        # Act & Assert
        with pytest.raises(AssistantDomainError) as exc_info:
            validate_external_patient_context(
                data_mode="synthetic",
                patient_code="PAC-007",
                patient_context="Paciente CPF 123.456.789-01 com mamografia pendente.",
                audit=audit,
            )
        assert exc_info.value.code == "AST-021"
        assert any(e.event_type == AuditEventType.GUARDRAIL_BLOCK for e in sink.events)
        for event in sink.events:
            assert "123.456.789-01" not in event.model_dump_json()


# ================================================================================================
# 6. Cache Exato de Respostas (app/assistant/llm/response_cache.py)
# ================================================================================================


class TestExactResponseCache:
    """Valida chave SHA-256 exata, invalidação por modelo/corpus/prompt e bloqueio com paciente."""

    def test_exact_hit_normalizes_case_and_whitespace_and_uses_sha256_key(self) -> None:
        # Arrange
        from app.assistant.llm.response_cache import ExactResponseCache

        cache = ExactResponseCache(ttl_s=300.0)
        answer = _make_answer()

        # Act
        key_a = cache.build_key(
            question="Qual a conduta para BI-RADS 3?",
            model_id="ft-v1",
            corpus_version="c1",
            prompt_version="v1",
        )
        key_b = cache.build_key(
            question="  qual   a conduta para bi-rads 3? ",
            model_id="ft-v1",
            corpus_version="c1",
            prompt_version="v1",
        )
        stored = cache.set(
            question="Qual a conduta para BI-RADS 3?",
            model_id="ft-v1",
            corpus_version="c1",
            prompt_version="v1",
            answer=answer,
        )
        hit = cache.get(
            question="  qual   a conduta para bi-rads 3? ",
            model_id="ft-v1",
            corpus_version="c1",
            prompt_version="v1",
        )

        # Assert
        assert len(key_a) == 64
        assert key_a == key_b
        assert stored is True
        assert hit == answer

    def test_no_similarity_matching_between_birads_3_and_birads_4(self) -> None:
        # Arrange
        from app.assistant.llm.response_cache import ExactResponseCache

        cache = ExactResponseCache(ttl_s=300.0)
        cache.set(
            question="Qual a conduta para BI-RADS 3?",
            model_id="ft-v1",
            corpus_version="c1",
            prompt_version="v1",
            answer=_make_answer(),
        )

        # Act
        miss = cache.get(
            question="Qual a conduta para BI-RADS 4?",
            model_id="ft-v1",
            corpus_version="c1",
            prompt_version="v1",
        )

        # Assert
        assert miss is None

    def test_invalidates_when_model_id_corpus_version_or_prompt_version_changes(self) -> None:
        # Arrange
        from app.assistant.llm.response_cache import ExactResponseCache

        cache = ExactResponseCache(ttl_s=300.0)
        cache.set(
            question="Qual a conduta para BI-RADS 3?",
            model_id="ft-v1",
            corpus_version="c1",
            prompt_version="v1",
            answer=_make_answer(),
        )

        # Act & Assert
        assert (
            cache.get(
                question="Qual a conduta para BI-RADS 3?",
                model_id="ft-v2",
                corpus_version="c1",
                prompt_version="v1",
            )
            is None
        )
        assert (
            cache.get(
                question="Qual a conduta para BI-RADS 3?",
                model_id="ft-v1",
                corpus_version="c2",
                prompt_version="v1",
            )
            is None
        )
        assert (
            cache.get(
                question="Qual a conduta para BI-RADS 3?",
                model_id="ft-v1",
                corpus_version="c1",
                prompt_version="v2",
            )
            is None
        )

    def test_never_stores_nor_returns_cache_when_patient_code_is_present(self) -> None:
        # Arrange
        from app.assistant.llm.response_cache import ExactResponseCache

        cache = ExactResponseCache(ttl_s=300.0)
        answer = _make_answer()

        # Act
        stored_with_patient = cache.set(
            question="Qual a conduta para BI-RADS 3?",
            model_id="ft-v1",
            corpus_version="c1",
            prompt_version="v1",
            answer=answer,
            patient_code="PAC-001",
        )
        cache.set(
            question="Qual a conduta para BI-RADS 3?",
            model_id="ft-v1",
            corpus_version="c1",
            prompt_version="v1",
            answer=answer,
            patient_code=None,
        )
        hit_with_patient = cache.get(
            question="Qual a conduta para BI-RADS 3?",
            model_id="ft-v1",
            corpus_version="c1",
            prompt_version="v1",
            patient_code="PAC-001",
        )

        # Assert
        assert stored_with_patient is False
        assert hit_with_patient is None

    def test_expires_entries_after_ttl(self) -> None:
        # Arrange
        from app.assistant.llm.response_cache import ExactResponseCache

        clock = _FakeMonotonicClock(0.0)
        cache = ExactResponseCache(ttl_s=60.0, clock=clock)
        cache.set(
            question="Qual a conduta para BI-RADS 3?",
            model_id="ft-v1",
            corpus_version="c1",
            prompt_version="v1",
            answer=_make_answer(),
        )

        # Act
        clock.advance(61.0)
        expired = cache.get(
            question="Qual a conduta para BI-RADS 3?",
            model_id="ft-v1",
            corpus_version="c1",
            prompt_version="v1",
        )

        # Assert
        assert expired is None


# ================================================================================================
# 7. RequestDeadline (app/assistant/llm/deadline.py)
# ================================================================================================


class TestRequestDeadline:
    """Valida orçamento único de 55s, cálculo de timeout de geração e janela mínima."""

    def test_remaining_and_generation_timeout_respect_cap_and_reserve(self) -> None:
        # Arrange
        from app.assistant.llm.deadline import RequestDeadline

        clock = _FakeMonotonicClock(100.0)
        deadline = RequestDeadline(
            total_budget_s=55.0,
            reserve_s=5.0,
            min_generation_window_s=10.0,
            max_generation_timeout_s=45.0,
            clock=clock,
        )

        # Act
        initial_rem = deadline.remaining()
        initial_timeout = deadline.generation_timeout_s()
        clock.advance(20.0)
        mid_rem = deadline.remaining()
        mid_timeout = deadline.generation_timeout_s()

        # Assert
        assert initial_rem == pytest.approx(55.0)
        assert initial_timeout == pytest.approx(45.0)
        assert deadline.has_budget() is True
        assert mid_rem == pytest.approx(35.0)
        assert mid_timeout == pytest.approx(30.0)

    def test_raises_ast_023_when_remaining_below_minimum_window(self) -> None:
        # Arrange
        from app.assistant.llm.deadline import RequestDeadline

        clock = _FakeMonotonicClock(0.0)
        deadline = RequestDeadline(
            total_budget_s=55.0,
            reserve_s=5.0,
            min_generation_window_s=10.0,
            clock=clock,
        )
        clock.advance(46.0)  # restam 9s (< 10s)

        # Act & Assert
        assert deadline.has_budget() is False
        with pytest.raises(GenerationTimeoutError) as exc_info:
            deadline.generation_timeout_s()
        assert exc_info.value.code == "AST-023"

        clock.advance(20.0)
        assert deadline.remaining() == pytest.approx(0.0)


# ================================================================================================
# 8. Skew Check (app/assistant/llm/skew_check.py)
# ================================================================================================


class TestSkewCheck:
    """Valida detecção de divergência entre hashes do registro e do provider local."""

    def test_passes_when_system_prompt_and_chat_template_hashes_match(self) -> None:
        # Arrange
        from app.assistant.llm.skew_check import check_candidate_skew

        candidate = _make_finetuned_candidate(
            system_prompt_sha256="1" * 64,
            chat_template_sha256="2" * 64,
        )

        # Act
        result = check_candidate_skew(
            candidate,
            expected_system_prompt_sha256="1" * 64,
            expected_chat_template_sha256="2" * 64,
        )

        # Assert
        assert result.ok is True
        assert result.mismatched_fields == ()

    def test_detects_system_prompt_sha256_divergence(self) -> None:
        # Arrange
        from app.assistant.llm.skew_check import check_candidate_skew

        candidate = _make_finetuned_candidate(
            system_prompt_sha256="1" * 64,
            chat_template_sha256="2" * 64,
        )

        # Act
        result = check_candidate_skew(
            candidate,
            expected_system_prompt_sha256="f" * 64,
            expected_chat_template_sha256="2" * 64,
        )

        # Assert
        assert result.ok is False
        assert "system_prompt_sha256" in result.mismatched_fields
        assert result.reason

    def test_detects_chat_template_sha256_divergence(self) -> None:
        # Arrange
        from app.assistant.llm.skew_check import check_candidate_skew

        candidate = _make_finetuned_candidate(
            system_prompt_sha256="1" * 64,
            chat_template_sha256="2" * 64,
        )

        # Act
        result = check_candidate_skew(
            candidate,
            expected_system_prompt_sha256="1" * 64,
            expected_chat_template_sha256="e" * 64,
        )

        # Assert
        assert result.ok is False
        assert "chat_template_sha256" in result.mismatched_fields
        assert result.reason

    def test_api_candidate_is_not_flagged_for_local_chat_template_skew(self) -> None:
        # Arrange
        from app.assistant.llm.skew_check import check_candidate_skew

        hydrogen = _make_hydrogen_candidate()

        # Act
        result = check_candidate_skew(
            hydrogen,
            expected_system_prompt_sha256="1" * 64,
            expected_chat_template_sha256="2" * 64,
        )

        # Assert
        assert result.ok is True
