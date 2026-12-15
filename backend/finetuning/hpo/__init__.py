"""
==================================================================================================
PACOTE: finetuning/hpo — Otimização de Hiperparâmetros Optuna para QLoRA (F3, D12)
==================================================================================================
Objetivo:
    Centralizar a API pública do subpacote de HPO (`search_space`, `pruning_callback`,
    `objective`, `selection`, `report`) mantendo importação tardia de `optuna`, `transformers`,
    `torch` e `matplotlib` para permitir testes em CPU/CI sem GPU.
==================================================================================================
"""

from __future__ import annotations

from finetuning.hpo.objective import build_objective
from finetuning.hpo.pruning_callback import OptunaPruningCallback, PruningTriggered
from finetuning.hpo.report import (
    export_best_params,
    export_hpo_report,
    export_optuna_plots,
    export_stage2_comparison,
    export_trials_csv,
)
from finetuning.hpo.search_space import (
    WARM_START_TRIALS,
    get_warm_start_trials,
    suggest_config,
)
from finetuning.hpo.selection import composite_score, pick_winner, violates_p040

__all__ = [
    "WARM_START_TRIALS",
    "OptunaPruningCallback",
    "PruningTriggered",
    "build_objective",
    "composite_score",
    "export_best_params",
    "export_hpo_report",
    "export_optuna_plots",
    "export_stage2_comparison",
    "export_trials_csv",
    "get_warm_start_trials",
    "pick_winner",
    "suggest_config",
    "violates_p040",
]
