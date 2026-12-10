"""
==================================================================================================
MÓDULO: app/assistant/llm/pricing.py — Tabela de Preços e Estimativa de Custo USD (Fase F7)
==================================================================================================
Objetivo:
    Calcular de forma determinística o custo estimado (USD) de chamadas a modelos externos
    (ex.: Gemini 4 Hydrogen: $1.50/1M entrada, $7.50/1M saída + thinking tokens) mantendo custo
    zero para modelos locais fine-tuned.
==================================================================================================
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

_TOKENS_PER_MILLION: Final[float] = 1_000_000.0


@dataclass(frozen=True, slots=True)
class ModelPricing:
    """Tarifa por milhão de tokens (USD) para um modelo externo."""

    input_per_million_usd: float
    output_per_million_usd: float
    cached_input_per_million_usd: float = 0.0


_HYDROGEN_PRICING: Final[ModelPricing] = ModelPricing(
    input_per_million_usd=1.50,
    output_per_million_usd=7.50,
    cached_input_per_million_usd=0.375,
)

_PRICING_BY_PREFIX: Final[tuple[tuple[str, ModelPricing], ...]] = (
    ("gemini-4-hydrogen", _HYDROGEN_PRICING),
)


def _resolve_pricing(model_id: str) -> ModelPricing | None:
    lowered = model_id.strip().lower()
    for prefix, pricing in _PRICING_BY_PREFIX:
        if prefix in lowered:
            return pricing
    return None


def estimate_cost_usd(
    model_id: str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    thinking_tokens: int = 0,
    cached_input_tokens: int = 0,
) -> float:
    """
    Estima o custo em dólares americanos (USD) de uma chamada de inferência.
    Thinking tokens são tarifados na mesma alíquota de saída; modelos locais retornam `0.0`.
    """
    if (
        input_tokens < 0
        or output_tokens < 0
        or thinking_tokens < 0
        or cached_input_tokens < 0
    ):
        raise ValueError("Contagens de tokens não podem ser negativas.")

    pricing = _resolve_pricing(model_id)
    if pricing is None:
        return 0.0

    billable_input = max(0, input_tokens - cached_input_tokens)
    billable_output = output_tokens + thinking_tokens

    total_usd = (
        billable_input * pricing.input_per_million_usd
        + cached_input_tokens * pricing.cached_input_per_million_usd
        + billable_output * pricing.output_per_million_usd
    ) / _TOKENS_PER_MILLION
    return total_usd
