"""
==================================================================================================
MÓDULO: app/core/settings.py — Configuração do Assistente Médico (Fase 3)
==================================================================================================
Objetivo:
    `AssistantSettings` é a ÚNICA fonte de configuração do assistente (ARCHITECTURE.md, seção 6):
    nenhum módulo do assistente lê `os.environ` diretamente. Os valores vêm de variáveis de
    ambiente (nome do campo em maiúsculas, ex.: `ASSISTANT_ENABLED`) ou do `.env` local.

Decisões:
    - Sem valor padrão inseguro para segredos: `doctor_password` e as URLs de banco (que carregam
      credencial) são `SecretStr` opcionais; sem segredo configurado, o recurso não sobe.
    - Fail-safe (R5, ADR-009 Adendo 4 e ADR-014 Adendo 2): o fine-tuned é o padrão e o Gemini só é
      contingência. Sem `.env`, a política é `refuse`, o método de checagem de tier é `none`, o modo
      de dados é `synthetic` e nenhuma chave existe; logo nenhuma chamada paga sai. O modelo de
      contingência é o `gemini-4-hydrogen` fixado no scorecard v3 (alias `-latest` e o Neon são
      recusados), e o candidato padrão nunca pode ser um Gemini.
    - Dinheiro (`plans/00-custos-finops.md`): o contador do backend (US$0,10/dia, US$0,50/mês) é
      soft e fica abaixo do spend cap do Google (US$1,50, hard). O teto de avaliação da F10 vive
      só no scorecard.
    - Mensagens de erro dos validadores não ecoam o valor recebido (id e credencial são sensíveis).
    - Parâmetros ainda não decididos (candidato padrão, modelo de embeddings, versão do corpus,
      limiar do RAG, SLA de exames) ficam `None` até a fase dona fixá-los (F3, F6, F8); nada de
      número mágico inventado aqui.
    - `doctor_username` vira `actor_id` na trilha de auditoria (RIPD 5.4, decisão PA-07): só é
      aceito no formato funcional `^[a-z][a-z0-9_-]{2,31}$`, sem sequência de 5+ dígitos e sem
      casar com nenhum padrão de `PII_PATTERNS`. Fora disso, a configuração é REJEITADA (não
      mascarada no log).
==================================================================================================
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Final, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.pii_patterns import matches_any_pii

# Formato funcional do identificador de conta (RIPD 5.4).
USERNAME_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_-]{2,31}$")
# Sequência longa de dígitos sugere documento embutido no username (RIPD 5.4).
LONG_DIGIT_RUN_PATTERN: Final[re.Pattern[str]] = re.compile(r"\d{5,}")

# Modelo de contingência fixado no scorecard v3 (D13: `pinned_model_id`).
DEFAULT_GEMINI_FALLBACK_MODEL: Final[str] = "gemini-4-hydrogen"
# Alias móvel troca o modelo sem passar pelo scorecard congelado.
LATEST_ALIAS_SUFFIX: Final[str] = "-latest"
# Termos que identificam o Gemini no id do candidato padrão (que deve ser sempre fine-tuned).
FORBIDDEN_DEFAULT_CANDIDATE_TERMS: Final[tuple[str, ...]] = ("gemini", "hydrogen", "neon")

# Validade máxima da checagem de tier pago (ADR-014 Adendo 2: <= 15 min).
TIER_CHECK_TTL_MAX_S: Final[int] = 900
# Orçamento do Hydrogen em contingência e spend cap de produção (00-custos-finops.md, B1).
DEFAULT_API_BUDGET_DAILY_USD: Final[float] = 0.10
DEFAULT_API_BUDGET_MONTHLY_USD: Final[float] = 0.50
DEFAULT_GEMINI_SPEND_CAP_USD: Final[float] = 1.50
# 15 respostas por usuário/dia mantêm 3 usuários dentro do free tier do Cloud Run.
DEFAULT_DAILY_QUOTA_PER_USER: Final[int] = 15
# Circuito: 3 falhas em 60 s abrem o circuito por 300 s.
DEFAULT_CIRCUIT_FAILURES: Final[int] = 3
DEFAULT_CIRCUIT_WINDOW_S: Final[int] = 60
DEFAULT_CIRCUIT_OPEN_S: Final[int] = 300

LlmAuthMode = Literal["none", "cloud_run_id_token"]
FallbackPolicy = Literal["refuse", "gemini_on_failure", "gemini_on_failure_or_cold"]
TierCheckMethod = Literal["none", "flex_probe", "billing_info"]
# Dado real é vetado no projeto: só o modo sintético existe.
DataMode = Literal["synthetic"]


class AssistantSettings(BaseSettings):
    """Configuração tipada do assistente, lida de variáveis de ambiente e do `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        # O erro de validação não ecoa o valor recebido (username rejeitado pode conter PII e as
        # URLs de banco contêm senha).
        hide_input_in_errors=True,
    )

    # Flag principal (ASSISTANT_ENABLED). Desligada: rotas do assistente respondem 501 e nenhum
    # recurso do assistente é inicializado.
    assistant_enabled: bool = False

    # Fine-tuned usado antes de existir escolha no painel (ADR-002 2.3); definido na F3.
    assistant_default_candidate: str | None = None
    # Onde fica a escolha do modelo ativo: objeto no Cloud Storage (prod) ou arquivo local (dev).
    active_model_store_uri: str | None = None

    # Endereço do servidor de LLM: `healthai-llm` (prod) ou `llama-server` local em modo router (dev).
    llm_service_url: str | None = None
    # Autenticação no `healthai-llm`: ID token do Cloud Run em produção, nenhuma em dev.
    llm_auth_mode: LlmAuthMode = "none"
    # Modelo da contingência sem dados de paciente (P-048, P-051); id fixo, sem alias `-latest`.
    gemini_fallback_model: str = DEFAULT_GEMINI_FALLBACK_MODEL
    # Quando o Gemini pode atender: `refuse` (nunca) é o padrão fail-safe.
    assistant_fallback_policy: FallbackPolicy = "refuse"
    # Chave do projeto Gemini com faturamento; opcional e secreta.
    assistant_gemini_api_key: SecretStr | None = None
    # Confirmações humanas exigidas antes de qualquer chamada paga (P-051, RIPD 20.5).
    gemini_paid_tier_confirmed: bool = False
    gemini_not_contributor_confirmed: bool = False
    # Como e por quanto tempo vale a checagem de tier; `none` = Gemini indisponível.
    gemini_tier_check_method: TierCheckMethod = "none"
    gemini_tier_check_ttl_s: int = Field(default=TIER_CHECK_TTL_MAX_S, ge=1, le=TIER_CHECK_TTL_MAX_S)
    # Contexto de paciente no Gemini: desligado (só perguntas sem dados de paciente).
    assistant_gemini_patient_context_enabled: bool = False
    assistant_data_mode: DataMode = "synthetic"

    # Cota por usuário/dia no fine-tuned e orçamento/circuito da contingência.
    llm_daily_quota_per_user: int = Field(default=DEFAULT_DAILY_QUOTA_PER_USER, ge=1)
    assistant_api_budget_daily_usd: float = Field(default=DEFAULT_API_BUDGET_DAILY_USD, gt=0)
    assistant_api_budget_monthly_usd: float = Field(default=DEFAULT_API_BUDGET_MONTHLY_USD, gt=0)
    gemini_spend_cap_usd: float = Field(default=DEFAULT_GEMINI_SPEND_CAP_USD, gt=0)
    circuit_failures: int = Field(default=DEFAULT_CIRCUIT_FAILURES, ge=1)
    circuit_window_s: int = Field(default=DEFAULT_CIRCUIT_WINDOW_S, ge=1)
    circuit_open_s: int = Field(default=DEFAULT_CIRCUIT_OPEN_S, ge=1)

    # Pooler do Supabase em modo transação (app) e conexão direta (migrações/seed). Contêm senha.
    database_url: SecretStr | None = None
    database_direct_url: SecretStr | None = None

    # RAG (F6): modelo de embeddings da ablação, versão ativa do corpus e corte de relevância.
    embedding_model: str | None = None
    corpus_version: str | None = None
    rag_min_score: float | None = Field(default=None, ge=0.0, le=1.0)

    # Prazo, em dias, para alerta de exame pendente (P-045; valor fechado na F8, PA-06).
    exam_sla_days: int | None = Field(default=None, ge=1)

    # Usuário médico de demonstração (cenário A). O username vira `actor_id` na auditoria.
    doctor_username: str | None = None
    doctor_password: SecretStr | None = None

    # Autenticação HTTPOnly Cookie (`__session`) e RBAC (F9, ADR-008) — sem defaults inseguros.
    jwt_secret: SecretStr | None = None
    jwt_expire_minutes: int = Field(default=120, ge=1)
    admin_username: str | None = None
    admin_password: SecretStr | None = None
    cookie_secure: bool = True
    allow_bearer_transition: bool = False
    llm_rate_limit_per_minute: int = Field(default=10, ge=1)

    # Limiares de observabilidade e drift para AssistantMetricsService (F9 9.13).
    metrics_low_confidence_threshold: float = Field(default=0.3, ge=0.0, le=1.0)
    metrics_low_confidence_rate_alert: float = Field(default=0.25, ge=0.0, le=1.0)
    metrics_slow_retrieval_s_threshold: float = Field(default=5.0, gt=0.0)
    metrics_zero_docs_rate_alert: float = Field(default=0.20, ge=0.0, le=1.0)
    metrics_latency_p95_alert_ms: float = Field(default=40000.0, gt=0.0)

    @field_validator("assistant_default_candidate")
    @classmethod
    def validate_default_candidate(cls, candidate: str | None) -> str | None:
        """O padrão é sempre fine-tuned: recusa Gemini/Hydrogen/Neon, sem ecoar o valor."""
        if candidate is None:
            return None
        lowered = candidate.lower()
        if any(term in lowered for term in FORBIDDEN_DEFAULT_CANDIDATE_TERMS):
            raise ValueError("assistant_default_candidate não pode ser um modelo Gemini")
        return candidate

    @field_validator("gemini_fallback_model")
    @classmethod
    def validate_fallback_model_is_pinned(cls, model_id: str) -> str:
        """Exige id fixo do scorecard: alias `-latest` é recusado (D13), sem ecoar o valor."""
        if model_id.lower().endswith(LATEST_ALIAS_SUFFIX):
            raise ValueError("gemini_fallback_model deve ser um id fixo, sem alias -latest")
        return model_id

    @model_validator(mode="after")
    def validate_monthly_budget_within_spend_cap(self) -> AssistantSettings:
        """O contador do backend (soft) deve ficar dentro do spend cap do Google (hard)."""
        if self.assistant_api_budget_monthly_usd > self.gemini_spend_cap_usd:
            raise ValueError("orçamento mensal da API não pode exceder o spend cap do Gemini")
        return self

    @field_validator("doctor_username")
    @classmethod
    def validate_doctor_username(cls, username: str | None) -> str | None:
        """Aceita só identificador funcional, sem PII (RIPD 5.4 / PA-07). Não ecoa o valor no erro."""
        if username is None:
            return None
        if not USERNAME_PATTERN.fullmatch(username):
            raise ValueError("doctor_username fora do formato ^[a-z][a-z0-9_-]{2,31}$")
        if LONG_DIGIT_RUN_PATTERN.search(username):
            raise ValueError("doctor_username não pode conter sequência de 5 ou mais dígitos")
        if matches_any_pii(username):
            raise ValueError("doctor_username não pode conter dado pessoal (PII_PATTERNS)")
        return username


@lru_cache(maxsize=1)
def get_settings() -> AssistantSettings:
    """Instância única (em cache) das configurações. Testes usam `get_settings.cache_clear()`."""
    return AssistantSettings()
