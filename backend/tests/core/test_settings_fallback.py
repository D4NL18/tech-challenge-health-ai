"""
Testes TDD de ``app.core.settings`` para a reabertura R5-a/b da F0 (fine-tuned padrao, Hydrogen fallback).

Objetivo:
    Fixar ANTES do codigo os campos novos de ``AssistantSettings`` e seus defaults fail-safe:
    sem ``.env`` nenhuma chamada ao Gemini e possivel e o custo do fallback e zero.

Fontes:
    - ``F00-fundacao.md`` (passo 0.1, R5) e ``STATE_REV_fallback-arquitetura.md`` (secao 4): campos e validadores.
    - ``ADR-014`` Adendo 2 (tier check <= 15 min, fallback so em ``synthetic``) e ``ADR-009`` A4.3.
    - ``00-custos-finops.md`` (finance-advisor): numeros FINAIS que prevalecem sobre os provisorios do
      architect (0,20/dia, 2,00/mes, cap 3,00, 30 por usuario): Hydrogen US$0,10/dia e US$0,50/mes,
      spend cap Gemini US$1,50 (B1) e 15 respostas por usuario/dia no fine-tuned.

Decisoes dos testes:
    - Unitarios puros: ``_env_file=None`` e ambiente limpo (sem rede, sem GPU, sem disco).
    - Mensagens de erro nao podem ecoar o valor recebido (o RIPD trata id/credencial como sensiveis).
    - As cotas "Hydrogen 5/dia por usuario" e "fine-tuned 40/dia global" NAO sao campos de settings no
      STATE_REV (so ``llm_daily_quota_per_user`` existe); por isso nao sao testadas aqui (F7/F9 decidem).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.settings import AssistantSettings, get_settings

# Todos os campos novos da R5; o fixture limpa o ambiente de cada um para o teste nao herdar valores.
R5_FIELDS = [
    "assistant_fallback_policy",
    "assistant_gemini_api_key",
    "gemini_paid_tier_confirmed",
    "gemini_not_contributor_confirmed",
    "gemini_tier_check_method",
    "gemini_tier_check_ttl_s",
    "assistant_gemini_patient_context_enabled",
    "assistant_data_mode",
    "llm_daily_quota_per_user",
    "assistant_api_budget_daily_usd",
    "assistant_api_budget_monthly_usd",
    "gemini_spend_cap_usd",
    "circuit_failures",
    "circuit_window_s",
    "circuit_open_s",
    "assistant_default_candidate",
    "gemini_fallback_model",
]

# Marcador sintetico: se aparecer numa mensagem de erro, o validador ecoou o valor recebido.
SENTINEL = "SEGREDO-SINTETICO-9137"


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch):
    for field_name in R5_FIELDS:
        monkeypatch.delenv(field_name.upper(), raising=False)
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


def _settings(**overrides: object) -> AssistantSettings:
    return AssistantSettings(_env_file=None, **overrides)


class TestFailSafeDefaults:
    def test_declares_every_r5_field(self, clean_env):
        declared = set(AssistantSettings.model_fields)
        assert [name for name in R5_FIELDS if name not in declared] == []

    def test_fallback_policy_defaults_to_refuse(self, clean_env):
        assert _settings().assistant_fallback_policy == "refuse"

    def test_tier_check_method_defaults_to_none(self, clean_env):
        # "none" = Gemini indisponivel: sem metodo de checagem de tier, nenhuma chamada paga sai.
        assert _settings().gemini_tier_check_method == "none"

    def test_tier_check_ttl_defaults_to_900_seconds(self, clean_env):
        assert _settings().gemini_tier_check_ttl_s == 900

    def test_gemini_fallback_model_is_hydrogen(self, clean_env):
        assert _settings().gemini_fallback_model == "gemini-4-hydrogen"

    def test_gemini_switches_are_all_off(self, clean_env):
        settings = _settings()
        assert settings.gemini_paid_tier_confirmed is False
        assert settings.gemini_not_contributor_confirmed is False
        assert settings.assistant_gemini_patient_context_enabled is False
        assert settings.assistant_gemini_api_key is None

    def test_data_mode_defaults_to_synthetic(self, clean_env):
        assert _settings().assistant_data_mode == "synthetic"

    def test_default_candidate_is_unset(self, clean_env):
        assert _settings().assistant_default_candidate is None

    def test_circuit_breaker_defaults(self, clean_env):
        settings = _settings()
        assert (settings.circuit_failures, settings.circuit_window_s, settings.circuit_open_s) == (3, 60, 300)


class TestFallbackPolicyAndTierCheckMethod:
    @pytest.mark.parametrize("policy", ["refuse", "gemini_on_failure", "gemini_on_failure_or_cold"])
    def test_accepts_allowed_policies(self, clean_env, policy):
        assert _settings(assistant_fallback_policy=policy).assistant_fallback_policy == policy

    @pytest.mark.parametrize("policy", ["", "REFUSE", "gemini_always", "gemini"])
    def test_rejects_other_policies(self, clean_env, policy):
        with pytest.raises(ValidationError):
            _settings(assistant_fallback_policy=policy)

    @pytest.mark.parametrize("method", ["none", "flex_probe", "billing_info"])
    def test_accepts_allowed_tier_check_methods(self, clean_env, method):
        assert _settings(gemini_tier_check_method=method).gemini_tier_check_method == method

    @pytest.mark.parametrize("method", ["", "neon_probe", "FLEX_PROBE"])
    def test_rejects_other_tier_check_methods(self, clean_env, method):
        with pytest.raises(ValidationError):
            _settings(gemini_tier_check_method=method)

    def test_reads_policy_from_env(self, clean_env):
        clean_env.setenv("ASSISTANT_FALLBACK_POLICY", "gemini_on_failure")
        assert _settings().assistant_fallback_policy == "gemini_on_failure"

    def test_data_mode_only_accepts_synthetic(self, clean_env):
        # Dado real e vetado no projeto: so "synthetic" e aceito.
        with pytest.raises(ValidationError):
            _settings(assistant_data_mode="real")


class TestTierCheckTtl:
    @pytest.mark.parametrize("ttl", [1, 60, 900])
    def test_accepts_up_to_900(self, clean_env, ttl):
        assert _settings(gemini_tier_check_ttl_s=ttl).gemini_tier_check_ttl_s == ttl

    @pytest.mark.parametrize("ttl", [901, 3600, 21600])  # 21600 = os 6 h do desenho antigo
    def test_rejects_above_900(self, clean_env, ttl):
        with pytest.raises(ValidationError):
            _settings(gemini_tier_check_ttl_s=ttl)

    @pytest.mark.parametrize("ttl", [0, -1, -900])
    def test_rejects_zero_and_negative(self, clean_env, ttl):
        with pytest.raises(ValidationError):
            _settings(gemini_tier_check_ttl_s=ttl)

    def test_env_above_limit_fails(self, clean_env):
        clean_env.setenv("GEMINI_TIER_CHECK_TTL_S", "901")
        with pytest.raises(ValidationError):
            _settings()


class TestDefaultCandidateIsNeverGemini:
    @pytest.mark.parametrize(
        "candidate",
        ["qwen25-1_5b-ft", "llama32-1b-ft", "tucano-2b4-ft"],
    )
    def test_accepts_finetuned_ids(self, clean_env, candidate):
        assert _settings(assistant_default_candidate=candidate).assistant_default_candidate == candidate

    @pytest.mark.parametrize(
        "candidate",
        [
            "gemini-4-hydrogen",
            "gemini-4-hydrogen-pgv",
            "gemini-3.8-flash",
            "gemini-x",
            "Gemini-4-Hydrogen",  # caixa nao pode burlar o bloqueio
            "GEMINI-4-HYDROGEN",
            "meu-hydrogen-ft",  # F00 0.1: tambem recusa "hydrogen"/"neon" em qualquer posicao
            "gemini-4-neon",
        ],
    )
    def test_rejects_gemini_ids(self, clean_env, candidate):
        with pytest.raises(ValidationError):
            _settings(assistant_default_candidate=candidate)

    def test_none_is_accepted(self, clean_env):
        assert _settings(assistant_default_candidate=None).assistant_default_candidate is None

    def test_env_gemini_candidate_fails(self, clean_env):
        clean_env.setenv("ASSISTANT_DEFAULT_CANDIDATE", "gemini-4-hydrogen")
        with pytest.raises(ValidationError):
            _settings()


class TestGeminiFallbackModelIsPinned:
    def test_accepts_pinned_id(self, clean_env):
        assert _settings(gemini_fallback_model="gemini-4-hydrogen").gemini_fallback_model == "gemini-4-hydrogen"

    @pytest.mark.parametrize("model", ["gemini-4-hydrogen-latest", "gemini-latest", "GEMINI-4-HYDROGEN-LATEST"])
    def test_rejects_latest_aliases(self, clean_env, model):
        # Alias -latest troca o modelo sem passar pelo scorecard congelado (D13).
        with pytest.raises(ValidationError):
            _settings(gemini_fallback_model=model)


class TestBudgetsAndQuota:
    def test_final_finance_numbers_are_the_defaults(self, clean_env):
        # Numeros finais do finance-advisor (00-custos-finops.md): NAO os provisorios 0,20 / 2,00 / 3,00.
        settings = _settings()
        assert settings.assistant_api_budget_daily_usd == pytest.approx(0.10)
        assert settings.assistant_api_budget_monthly_usd == pytest.approx(0.50)
        assert settings.gemini_spend_cap_usd == pytest.approx(1.50)

    def test_per_user_daily_quota_default_is_15(self, clean_env):
        # 30/dia (architect) foi revogado: 3 usuarios x 30 estouram o free tier do Cloud Run.
        assert _settings().llm_daily_quota_per_user == 15

    @pytest.mark.parametrize(
        "field_name",
        ["assistant_api_budget_daily_usd", "assistant_api_budget_monthly_usd", "gemini_spend_cap_usd"],
    )
    @pytest.mark.parametrize("value", [0, 0.0, -0.01, -5])
    def test_money_fields_must_be_positive(self, clean_env, field_name, value):
        with pytest.raises(ValidationError):
            _settings(**{field_name: value})

    @pytest.mark.parametrize("value", [0, -1])
    def test_quota_must_be_at_least_one(self, clean_env, value):
        with pytest.raises(ValidationError):
            _settings(llm_daily_quota_per_user=value)

    @pytest.mark.parametrize("field_name", ["circuit_failures", "circuit_window_s", "circuit_open_s"])
    @pytest.mark.parametrize("value", [0, -1])
    def test_circuit_fields_must_be_at_least_one(self, clean_env, field_name, value):
        with pytest.raises(ValidationError):
            _settings(**{field_name: value})

    def test_monthly_budget_above_spend_cap_is_rejected(self, clean_env):
        # O contador do backend (soft) tem de ficar abaixo do spend cap do Google (hard).
        with pytest.raises(ValidationError):
            _settings(assistant_api_budget_monthly_usd=2.00)  # cap padrao = 1,50

    def test_monthly_budget_equal_to_spend_cap_is_accepted(self, clean_env):
        settings = _settings(assistant_api_budget_monthly_usd=1.50, gemini_spend_cap_usd=1.50)
        assert settings.assistant_api_budget_monthly_usd == pytest.approx(1.50)

    def test_monthly_budget_can_grow_with_a_higher_cap(self, clean_env):
        settings = _settings(assistant_api_budget_monthly_usd=2.00, gemini_spend_cap_usd=3.00)
        assert settings.gemini_spend_cap_usd == pytest.approx(3.00)

    def test_lowering_cap_below_default_monthly_budget_is_rejected(self, clean_env):
        with pytest.raises(ValidationError):
            _settings(gemini_spend_cap_usd=0.40)  # mensal padrao = 0,50


class TestErrorsDoNotEchoValues:
    """Valor invalido nunca pode aparecer na mensagem de erro (id, chave e valores sao sensiveis)."""

    def test_default_candidate_error_hides_value(self, clean_env):
        with pytest.raises(ValidationError) as excinfo:
            _settings(assistant_default_candidate=f"gemini-{SENTINEL}")
        assert SENTINEL not in str(excinfo.value)

    def test_fallback_model_error_hides_value(self, clean_env):
        with pytest.raises(ValidationError) as excinfo:
            _settings(gemini_fallback_model=f"{SENTINEL}-latest")
        assert SENTINEL not in str(excinfo.value)

    def test_policy_error_hides_value(self, clean_env):
        with pytest.raises(ValidationError) as excinfo:
            _settings(assistant_fallback_policy=SENTINEL)
        assert SENTINEL not in str(excinfo.value)

    def test_ttl_error_hides_value(self, clean_env):
        with pytest.raises(ValidationError) as excinfo:
            _settings(gemini_tier_check_ttl_s=987654)
        assert "987654" not in str(excinfo.value)

    def test_budget_error_hides_values(self, clean_env):
        with pytest.raises(ValidationError) as excinfo:
            _settings(assistant_api_budget_monthly_usd=7.7777)
        assert "7.7777" not in str(excinfo.value)


class TestGeminiApiKeyIsSecret:
    def test_key_does_not_leak_in_representation(self, clean_env):
        settings = _settings(assistant_gemini_api_key=SENTINEL)
        assert SENTINEL not in repr(settings)
        assert SENTINEL not in str(settings)

    def test_key_is_readable_only_through_secret_accessor(self, clean_env):
        settings = _settings(assistant_gemini_api_key=SENTINEL)
        assert settings.assistant_gemini_api_key.get_secret_value() == SENTINEL


class TestExistingBehaviourIsPreserved:
    def test_doctor_username_validation_still_applies(self, clean_env):
        with pytest.raises(ValidationError):
            _settings(doctor_username="a12345678909")

    def test_doctor_username_valid_still_accepted(self, clean_env):
        assert _settings(doctor_username="medico_demo").doctor_username == "medico_demo"
