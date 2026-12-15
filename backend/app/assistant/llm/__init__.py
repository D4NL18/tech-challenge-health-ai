"""
==================================================================================================
PACOTE: app/assistant/llm — Motores de LLM, Políticas de Contingência, Cotas, Cache e Guards (F7)
==================================================================================================
"""

from app.assistant.llm.active_model import ActiveModelResolver, ActiveModelStore
from app.assistant.llm.contingency import (
    CircuitBreaker,
    ContingencyCoordinator,
    FallbackPolicy,
)
from app.assistant.llm.cost_ledger import CostLedger
from app.assistant.llm.data_guard import detect_pii_entities, validate_external_patient_context
from app.assistant.llm.deadline import RequestDeadline
from app.assistant.llm.paid_tier import MAX_TIER_CACHE_TTL_S, PaidTierGuard, TierStatus
from app.assistant.llm.pricing import ModelPricing, estimate_cost_usd
from app.assistant.llm.provider import (
    AnswerEngineProvider,
    GeminiPgvectorEngine,
    LocalLlamaEngine,
)
from app.assistant.llm.rate_limit import RateLimiter
from app.assistant.llm.registry import ModelRegistry, QuantizationParity, Scorecard
from app.assistant.llm.registry import ModelCandidate as RegistryModelCandidate
from app.assistant.llm.response_cache import ExactResponseCache
from app.assistant.llm.skew_check import SkewCheckResult, check_candidate_skew

__all__ = [
    "ActiveModelResolver",
    "ActiveModelStore",
    "AnswerEngineProvider",
    "CircuitBreaker",
    "ContingencyCoordinator",
    "CostLedger",
    "ExactResponseCache",
    "FallbackPolicy",
    "GeminiPgvectorEngine",
    "LocalLlamaEngine",
    "MAX_TIER_CACHE_TTL_S",
    "ModelPricing",
    "ModelRegistry",
    "QuantizationParity",
    "RegistryModelCandidate",
    "Scorecard",
    "PaidTierGuard",
    "RateLimiter",
    "RequestDeadline",
    "SkewCheckResult",
    "TierStatus",
    "check_candidate_skew",
    "detect_pii_entities",
    "estimate_cost_usd",
    "validate_external_patient_context",
]
