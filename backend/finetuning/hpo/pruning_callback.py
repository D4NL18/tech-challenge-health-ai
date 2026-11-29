"""
==================================================================================================
MÓDULO: finetuning/hpo/pruning_callback.py — Callback de Poda Optuna para SFTTrainer (F3, D12)
==================================================================================================
Objetivo:
    Reportar a métrica de validação (`eval_loss`) ao Optuna a cada passo de avaliação e encerrar
    antecipadamente tentativas com desempenho inferior quando `trial.should_prune()` retornar True.

Regras:
    - Importação tardia de `optuna` e `transformers` para permitir execução e testes em CPU/CI
      sem dependência obrigatória dessas bibliotecas no import-time.
    - Expõe `PruningTriggered` e `TrialPruned` (alias dinâmico para `optuna.TrialPruned` quando
      `optuna` está instalado, ou `PruningTriggered` caso contrário).
==================================================================================================
"""

from __future__ import annotations

from typing import Any, Final

DEFAULT_MONITORED_METRIC: Final[str] = "eval_loss"


class PruningTriggered(Exception):
    """Exceção levantada quando o pruner decide encerrar o trial antecipadamente."""


def _resolve_pruned_exception() -> type[Exception]:
    """Resolve `optuna.TrialPruned` sob demanda, com fallback para `PruningTriggered`."""
    try:
        import optuna  # noqa: PLC0415
    except ImportError:
        return PruningTriggered
    return optuna.TrialPruned


def __getattr__(name: str) -> Any:
    """Expõe `TrialPruned` de forma tardia sem forçar o import de `optuna` ao carregar o módulo."""
    if name == "TrialPruned":
        return _resolve_pruned_exception()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class OptunaPruningCallback:
    """
    Callback compatível com o protocolo `TrainerCallback` do Hugging Face Transformers.

    Reporta `eval_loss` ao trial Optuna durante `on_evaluate` e levanta a exceção de poda
    quando o pruner (ex.: `HyperbandPruner`) sinaliza interrupção antecipada.
    """

    def __init__(
        self,
        trial: Any,
        metric_name: str = DEFAULT_MONITORED_METRIC,
    ) -> None:
        self._trial = trial
        self._metric_name = metric_name
        self.best_metric: float | None = None
        self.reported_history: list[tuple[int, float]] = []

    def on_evaluate(
        self,
        args: Any,
        state: Any,
        control: Any,
        metrics: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        """Reporta a métrica avaliada ao Optuna e dispara poda se `should_prune()` for True."""
        del args, kwargs
        if not metrics or self._metric_name not in metrics:
            return control

        metric_value = float(metrics[self._metric_name])
        step = int(getattr(state, "global_step", 0))

        self.reported_history.append((step, metric_value))
        if self.best_metric is None or metric_value < self.best_metric:
            self.best_metric = metric_value

        self._trial.report(metric_value, step)

        if self._trial.should_prune():
            pruned_exc_cls = _resolve_pruned_exception()
            raise pruned_exc_cls(
                f"Trial podado no passo {step} ({self._metric_name}={metric_value:.6f})."
            )

        return control

    def as_hf_callback(self) -> Any:
        """
        Retorna uma instância herdando de `transformers.TrainerCallback` delegando a este callback.

        Usado apenas ao instanciar `SFTTrainer` real, mantendo o import de `transformers` tardio.
        """
        from transformers import TrainerCallback  # noqa: PLC0415

        outer = self

        class _HFOptunaPruningCallback(TrainerCallback):
            def on_evaluate(
                self,
                args: Any,
                state: Any,
                control: Any,
                metrics: dict[str, Any] | None = None,
                **kwargs: Any,
            ) -> Any:
                return outer.on_evaluate(args, state, control, metrics=metrics, **kwargs)

        return _HFOptunaPruningCallback()
