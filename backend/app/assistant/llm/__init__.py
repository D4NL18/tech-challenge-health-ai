"""
==================================================================================================
MÓDULO: app/assistant/llm/__init__.py — Subpacote de Registro e Integração de LLMs (F3/F7/F9/F10)
==================================================================================================
Objetivo:
    Expor os contratos de registro de modelos candidatos (`ModelCandidate`, `ModelRegistry`,
    `QuantizationParity`, `Scorecard`) consumidos pela F3 (registro pós-treino), F7 (provider
    e aquecimento), F9 (painel admin) e F10 (cálculo do scorecard congelado).
==================================================================================================
"""

from app.assistant.llm.registry import (
    ModelCandidate,
    ModelRegistry,
    QuantizationParity,
    Scorecard,
)

__all__ = [
    "ModelCandidate",
    "ModelRegistry",
    "QuantizationParity",
    "Scorecard",
]
