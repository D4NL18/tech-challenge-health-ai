"""
==================================================================================================
MÓDULO: finetuning/hpo/objective.py — Função Objetivo da HPO Optuna (Estágio 1 Proxy, F3, D12)
==================================================================================================
Objetivo:
    Construir o callable `objective(trial) -> float` que:
      1. Sugere uma `QLoRAConfig` via `suggest_config` sem mutar a config base.
      2. Aplica os limites de baixa fidelidade (`hpo_cfg.proxy`) preservando fp32/NF4 (ADR-001).
      3. Anexa um novo adapter LoRA no modelo base em cache (`model_cache`).
      4. Treina com `OptunaPruningCallback` e devolve o melhor `eval_loss`.
      5. Remove o adapter e libera memória (CPU/CUDA) no bloco `finally`.

Regras:
    - Importação tardia de `torch` e de funções de treino (`train_qlora`) para permitir testes
      em CPU/CI sem GPU.
    - Nunca acessa nem referencia o split de avaliação final congelado da F10.
==================================================================================================
"""

from __future__ import annotations

import gc
import sys
from collections.abc import Callable
from typing import Any

from finetuning.config import HPOConfig, QLoRAConfig
from finetuning.hpo.pruning_callback import OptunaPruningCallback
from finetuning.hpo.search_space import suggest_config


def _apply_proxy_overrides(trial_cfg: QLoRAConfig, hpo_cfg: HPOConfig) -> QLoRAConfig:
    """Ajusta `max_seq_length` e `eval_steps` para o orçamento proxy preservando fixos fp32."""
    payload = trial_cfg.model_dump()
    payload["training"]["max_seq_length"] = hpo_cfg.proxy.max_seq_length
    payload["training"]["eval_steps"] = hpo_cfg.proxy.eval_steps
    return QLoRAConfig.model_validate(payload)


def _cleanup_memory() -> None:
    """Executa coleta de lixo e libera cache CUDA caso `torch` já esteja carregado."""
    gc.collect()
    torch_module = sys.modules.get("torch")
    if torch_module is None:
        return
    cuda_mod = getattr(torch_module, "cuda", None)
    if cuda_mod is not None and callable(getattr(cuda_mod, "is_available", None)):
        if cuda_mod.is_available():
            cuda_mod.empty_cache()


def _extract_best_eval_loss(train_result: Any, callback: OptunaPruningCallback) -> float:
    """Obtém o menor `eval_loss` observado no callback ou no retorno do treino."""
    if callback.best_metric is not None:
        return float(callback.best_metric)
    if isinstance(train_result, dict) and "eval_loss" in train_result:
        return float(train_result["eval_loss"])
    eval_loss_attr = getattr(train_result, "eval_loss", None)
    if eval_loss_attr is not None:
        return float(eval_loss_attr)
    metrics_attr = getattr(train_result, "metrics", None)
    if isinstance(metrics_attr, dict) and "eval_loss" in metrics_attr:
        return float(metrics_attr["eval_loss"])
    raise ValueError(
        "Não foi possível extrair `eval_loss` do callback de poda nem do resultado do treino."
    )


def _resolve_training_hooks(
    attach_adapter_fn: Callable[..., Any] | None,
    detach_adapter_fn: Callable[..., Any] | None,
    train_fn: Callable[..., Any] | None,
) -> tuple[Callable[..., Any], Callable[..., Any], Callable[..., Any]]:
    """Resolve dinamicamente as funções de `train_qlora` apenas quando não injetadas."""
    if attach_adapter_fn is not None and detach_adapter_fn is not None and train_fn is not None:
        return attach_adapter_fn, detach_adapter_fn, train_fn

    from finetuning import train_qlora  # noqa: PLC0415

    return (
        attach_adapter_fn or train_qlora.attach_adapter,
        detach_adapter_fn or train_qlora.detach_adapter,
        train_fn or train_qlora.train_once,
    )


def build_objective(
    base_cfg: QLoRAConfig,
    hpo_cfg: HPOConfig,
    model_cache: dict[str, Any],
    proxy_ds: Any,
    *,
    attach_adapter_fn: Callable[..., Any] | None = None,
    detach_adapter_fn: Callable[..., Any] | None = None,
    train_fn: Callable[..., Any] | None = None,
) -> Callable[[Any], float]:
    """
    Cria a função objetivo do Optuna para o estágio 1 (baixa fidelidade / proxy).

    Reutiliza o modelo base quantizado presente em `model_cache["model"]`, anexa um adapter
    novo por tentativa e garante remoção do adapter e limpeza de memória no bloco `finally`.
    """

    def _objective(trial: Any) -> float:
        attach_fn, detach_fn, run_train_fn = _resolve_training_hooks(
            attach_adapter_fn, detach_adapter_fn, train_fn
        )

        suggested_cfg = suggest_config(trial, base_cfg, hpo_cfg.search_space)
        proxy_cfg = _apply_proxy_overrides(suggested_cfg, hpo_cfg)
        pruning_callback = OptunaPruningCallback(trial)

        base_model = model_cache.get("model")
        tokenizer = model_cache.get("tokenizer")
        adapted_model: Any = None

        try:
            adapted_model = attach_fn(base_model, proxy_cfg.lora)
            train_result = run_train_fn(
                cfg=proxy_cfg,
                dataset=proxy_ds,
                model=adapted_model,
                tokenizer=tokenizer,
                callbacks=[pruning_callback],
                max_steps=hpo_cfg.proxy.max_steps,
            )
            return _extract_best_eval_loss(train_result, pruning_callback)
        finally:
            if adapted_model is not None:
                detach_fn(adapted_model)
            _cleanup_memory()

    return _objective
