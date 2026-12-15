"""
==================================================================================================
MÓDULO: finetuning/hpo/search_space.py — Espaço de Busca e Warm Start da HPO (F3, D12)
==================================================================================================
Objetivo:
    Traduzir sugestões de um trial Optuna (ou stub compatível em CPU/CI) em uma instância válida
    de `QLoRAConfig`, aplicando `alpha = lora_r * lora_alpha_ratio` e preservando integralmente
    os campos fixos de paridade numérica (ADR-001 Adendo 1/2: float32, fp16=False, bf16=False,
    allow_tf32=False) sem mutar a configuração base.

Regras:
    - Não importa `optuna` no nível do módulo (duck typing sobre `suggest_float` e
      `suggest_categorical`), mantendo o módulo 100% testável em CPU/CI.
    - Nunca acessa nem referencia o split de avaliação final congelado da F10.
==================================================================================================
"""

from __future__ import annotations

from typing import Any, Final, Protocol

from finetuning.config import (
    FloatRangeParam,
    HPOConfig,
    QLoRAConfig,
    SearchSpaceConfig,
)

# Configurações iniciais de referência (warm start) espelhando a literatura de QLoRA (D12).
WARM_START_TRIALS: Final[tuple[dict[str, Any], ...]] = (
    {
        "learning_rate": 2.0e-4,
        "lora_r": 16,
        "lora_alpha_ratio": 2,
        "use_rslora": False,
        "lora_dropout": 0.05,
        "target_modules": "all-linear",
        "warmup_ratio": 0.05,
        "lr_scheduler_type": "cosine",
        "weight_decay": 0.01,
        "neftune_noise_alpha": 0,
    },
    {
        "learning_rate": 1.0e-4,
        "lora_r": 8,
        "lora_alpha_ratio": 2,
        "use_rslora": False,
        "lora_dropout": 0.1,
        "target_modules": "attn",
        "warmup_ratio": 0.05,
        "lr_scheduler_type": "cosine",
        "weight_decay": 0.01,
        "neftune_noise_alpha": 0,
    },
    {
        "learning_rate": 1.5e-4,
        "lora_r": 32,
        "lora_alpha_ratio": 2,
        "use_rslora": True,
        "lora_dropout": 0.05,
        "target_modules": "all-linear",
        "warmup_ratio": 0.05,
        "lr_scheduler_type": "cosine",
        "weight_decay": 0.01,
        "neftune_noise_alpha": 5,
    },
)


class _TrialSuggestProtocol(Protocol):
    """Interface mínima compatível com `optuna.trial.BaseTrial` e stubs de teste."""

    def suggest_float(
        self,
        name: str,
        low: float,
        high: float,
        *,
        log: bool = False,
    ) -> float: ...

    def suggest_categorical(self, name: str, choices: list[Any]) -> Any: ...


def _suggest_float_param(
    trial: _TrialSuggestProtocol,
    name: str,
    param: FloatRangeParam,
) -> float:
    """Sugere um parâmetro contínuo respeitando escala linear ou log-uniforme."""
    is_log_scale = param.type == "log_uniform"
    return float(trial.suggest_float(name, param.low, param.high, log=is_log_scale))


def suggest_config(
    trial: _TrialSuggestProtocol,
    base_cfg: QLoRAConfig,
    space: SearchSpaceConfig,
) -> QLoRAConfig:
    """
    Amostra os 10 hiperparâmetros do espaço D12 e devolve um novo `QLoRAConfig` validado.

    Preserva `base_cfg` intacto (sem mutação in-place) e mantém todos os invariantes fixos
    de quantização (NF4, float32) e precisão (fp16=False, bf16=False, allow_tf32=False).
    """
    learning_rate = _suggest_float_param(trial, "learning_rate", space.learning_rate)
    lora_r = int(trial.suggest_categorical("lora_r", list(space.lora_r.choices)))
    lora_alpha_ratio = int(
        trial.suggest_categorical("lora_alpha_ratio", list(space.lora_alpha_ratio.choices))
    )
    use_rslora = bool(trial.suggest_categorical("use_rslora", list(space.use_rslora.choices)))
    lora_dropout = float(
        trial.suggest_categorical("lora_dropout", list(space.lora_dropout.choices))
    )
    target_modules = trial.suggest_categorical(
        "target_modules", list(space.target_modules.choices)
    )
    warmup_ratio = _suggest_float_param(trial, "warmup_ratio", space.warmup_ratio)
    lr_scheduler_type = str(
        trial.suggest_categorical("lr_scheduler_type", list(space.lr_scheduler_type.choices))
    )
    weight_decay = float(
        trial.suggest_categorical("weight_decay", list(space.weight_decay.choices))
    )
    neftune_noise_alpha = float(
        trial.suggest_categorical("neftune_noise_alpha", list(space.neftune_noise_alpha.choices))
    )

    lora_alpha = lora_r * lora_alpha_ratio

    # Reconstrução via dicionário profundo + model_validate garante imutabilidade e validação estrita.
    updated_payload = base_cfg.model_dump()
    updated_payload["lora"].update(
        {
            "r": lora_r,
            "alpha": lora_alpha,
            "dropout": lora_dropout,
            "target_modules": target_modules,
            "use_rslora": use_rslora,
        }
    )
    updated_payload["training"].update(
        {
            "lr": learning_rate,
            "warmup_ratio": warmup_ratio,
            "scheduler": lr_scheduler_type,
            "weight_decay": weight_decay,
            "neftune_noise_alpha": neftune_noise_alpha,
        }
    )
    return QLoRAConfig.model_validate(updated_payload)


def get_warm_start_trials(hpo_cfg: HPOConfig) -> list[dict[str, Any]]:
    """
    Retorna as configurações de warm start definidas em `hpo_cfg` prontas para `enqueue_trial`.

    Caso `hpo_cfg.warm_start_trials` esteja vazia por algum motivo, recorre à constante padrão
    `WARM_START_TRIALS` (começando por r=16, ratio=2, lr=2e-4, all-linear).
    """
    if not hpo_cfg.warm_start_trials:
        return [dict(item) for item in WARM_START_TRIALS]
    return [trial.model_dump() for trial in hpo_cfg.warm_start_trials]
