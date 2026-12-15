"""
==================================================================================================
MÓDULO: finetuning/hpo/run_hpo.py — CLI de Execução da HPO Optuna (Estágios 1 e 2, F3, D12)
==================================================================================================
Objetivo:
    Orquestrar os dois estágios da otimização de hiperparâmetros via linha de comando:
      `python -m finetuning.hpo.run_hpo --stage 1|2 --config <hpo_config.yaml> --candidate-id <id>`
      - Estágio 1: cria ou retoma estudo SQLite (`load_if_exists=True`), configura
        `TPESampler(multivariate=True, seed=...)`, `HyperbandPruner`, enfileira `warm_start_trials`,
        suporta callback opcional de sincronização por trial (Colab) e exporta relatórios.
      - Estágio 2: seleciona top-k do estágio 1 + configuração padrão do warm start, executa
        confirmação em fidelidade total, calcula score composto + P-040 e grava
        `stage2_comparison.json`. `build_stage2_evaluator` treina cada run, gera respostas do modelo
        treinado sobre o split de seleção e mede acurácia PubMedQA e conformidade de formato
        (`eval_generation`); o adapter de cada run permanece em disco até o fim do estágio.

Regras:
    - Importação tardia de `optuna` e módulos de treino pesados.
    - Nunca loga `HF_TOKEN` nem referencia o split de avaliação final congelado da F10.
==================================================================================================
"""

from __future__ import annotations

import argparse
import gc
import json
import logging
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final

from finetuning.config import (
    HPOConfig,
    QLoRAConfig,
    Stage2Config,
    load_hpo_config,
    load_qlora_config,
)
from finetuning.eval_generation import evaluate_generations
from finetuning.hpo.objective import build_objective
from finetuning.hpo.report import (
    STAGE2_COMPARISON_FILENAME,
    export_hpo_report,
    export_stage2_comparison,
)
from finetuning.hpo.search_space import get_warm_start_trials, suggest_config
from finetuning.hpo.selection import composite_score, pick_winner, violates_p040

logger = logging.getLogger(__name__)

SECONDS_PER_HOUR: Final[float] = 3600.0
DEFAULT_QLORA_CONFIG_PATH: Final[Path] = (
    Path(__file__).resolve().parents[1] / "config" / "qlora_config.yaml"
)
SQLITE_PREFIX: Final[str] = "sqlite:///"
DEFAULT_EVAL_SEED: Final[int] = 42


def resolve_study_name(hpo_cfg: HPOConfig, candidate_id: str) -> str:
    """Resolve o nome do estudo Optuna substituindo `{candidate_id}`."""
    return hpo_cfg.study_name.format(candidate_id=candidate_id)


def resolve_storage_url(hpo_cfg: HPOConfig, candidate_id: str) -> str:
    """Resolve a URL de storage SQLite e cria o diretório pai quando aplicável."""
    resolved_url = hpo_cfg.storage_url.format(candidate_id=candidate_id)
    if resolved_url.startswith(SQLITE_PREFIX):
        sqlite_path = Path(resolved_url[len(SQLITE_PREFIX) :])
        if sqlite_path.parent and str(sqlite_path.parent) not in {".", ""}:
            sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    return resolved_url


def create_or_resume_study(
    hpo_cfg: HPOConfig,
    candidate_id: str,
    *,
    storage_url: str | None = None,
) -> Any:
    """
    Cria ou retoma um estudo Optuna persistente em SQLite com TPE multivariado e Hyperband.

    Enfileira os `warm_start_trials` automaticamente apenas quando o estudo ainda está vazio,
    garantindo idempotência ao retomar sessões interrompidas.
    """
    import optuna  # noqa: PLC0415

    effective_storage = storage_url or resolve_storage_url(hpo_cfg, candidate_id)
    study_name = resolve_study_name(hpo_cfg, candidate_id)

    sampler = optuna.samplers.TPESampler(
        multivariate=True,
        seed=hpo_cfg.seed,
    )
    pruner = optuna.pruners.HyperbandPruner(
        min_resource=hpo_cfg.proxy.eval_steps,
        max_resource=hpo_cfg.proxy.max_steps,
    )

    study = optuna.create_study(
        study_name=study_name,
        storage=effective_storage,
        direction="minimize",
        sampler=sampler,
        pruner=pruner,
        load_if_exists=True,
    )

    if not study.trials:
        for warm_params in get_warm_start_trials(hpo_cfg):
            study.enqueue_trial(warm_params)

    return study


def _build_study_callbacks(
    on_trial_complete: Callable[[Any, Any], None] | None,
) -> list[Callable[[Any, Any], None]]:
    """Monta a lista de callbacks do Optuna (retry opcional + sincronização externa por trial)."""
    callbacks: list[Callable[[Any, Any], None]] = []
    try:
        from optuna.storages import RetryFailedTrialCallback  # noqa: PLC0415

        callbacks.append(RetryFailedTrialCallback(max_retry=1))
    except ImportError:
        logger.debug("RetryFailedTrialCallback indisponível nesta versão do Optuna.")

    if on_trial_complete is not None:
        callbacks.append(on_trial_complete)
    return callbacks


def run_stage1(
    hpo_cfg: HPOConfig,
    base_cfg: QLoRAConfig,
    candidate_id: str,
    *,
    objective_fn: Callable[[Any], float] | None = None,
    model_cache: dict[str, Any] | None = None,
    proxy_ds: Any = None,
    storage_url: str | None = None,
    output_dir: str | Path | None = None,
    n_trials: int | None = None,
    timeout_hours: float | None = None,
    on_trial_complete: Callable[[Any, Any], None] | None = None,
    generate_plots: bool = True,
) -> dict[str, Any]:
    """
    Executa ou retoma o estágio 1 (busca proxy) da HPO para `candidate_id`.

    Suporta injeção de `objective_fn` para testes determinísticos e `on_trial_complete`
    para sincronização incremental (ex.: Google Drive/HF em sessões Colab).
    """
    if candidate_id not in hpo_cfg.pool:
        raise ValueError(f"candidate_id desconhecido no pool: {candidate_id!r}")

    study = create_or_resume_study(hpo_cfg, candidate_id, storage_url=storage_url)

    effective_objective = objective_fn
    if effective_objective is None:
        if model_cache is None or proxy_ds is None:
            raise ValueError(
                "Forneça `objective_fn` ou (`model_cache` e `proxy_ds`) para executar o estágio 1."
            )
        effective_objective = build_objective(
            base_cfg=base_cfg,
            hpo_cfg=hpo_cfg,
            model_cache=model_cache,
            proxy_ds=proxy_ds,
        )

    remaining_trials = (
        int(n_trials)
        if n_trials is not None
        else max(0, hpo_cfg.n_trials - len(study.trials))
    )
    timeout_seconds = (
        float(timeout_hours if timeout_hours is not None else hpo_cfg.timeout_hours)
        * SECONDS_PER_HOUR
    )

    if remaining_trials > 0:
        callbacks = _build_study_callbacks(on_trial_complete)
        study.optimize(
            effective_objective,
            n_trials=remaining_trials,
            timeout=timeout_seconds,
            callbacks=callbacks,
        )

    report_dir = Path(output_dir) if output_dir else Path(base_cfg.paths.hpo_dir) / candidate_id
    report_artifacts = export_hpo_report(
        study,
        report_dir,
        candidate_id=candidate_id,
        generate_plots=generate_plots,
    )
    return {
        "study": study,
        "report": report_artifacts,
    }


def _params_signature(params: dict[str, Any]) -> str:
    """Gera assinatura determinística de um conjunto de hiperparâmetros para deduplicação."""
    return json.dumps(params, sort_keys=True, ensure_ascii=False)


def select_stage2_candidates(study: Any, hpo_cfg: HPOConfig) -> list[dict[str, Any]]:
    """
    Retorna os `top_k` trials completos de menor `eval_loss` + a configuração padrão de warm start.

    Deduplica configurações idênticas preservando a ordem (top-k seguido da linha de base padrão).
    """
    complete_trials = [
        trial
        for trial in getattr(study, "trials", [])
        if getattr(getattr(trial, "state", None), "name", "") == "COMPLETE"
        and getattr(trial, "value", None) is not None
    ]
    complete_trials.sort(key=lambda trial: float(trial.value))

    selected: list[dict[str, Any]] = []
    seen_signatures: set[str] = set()

    for trial in complete_trials[: hpo_cfg.stage2.top_k]:
        params = dict(getattr(trial, "params", {}))
        signature = _params_signature(params)
        if signature not in seen_signatures:
            seen_signatures.add(signature)
            selected.append(
                {
                    "run_id": f"trial-{getattr(trial, 'number', len(selected))}",
                    "source": "stage1_top_k",
                    "params": params,
                }
            )

    default_warm_params = get_warm_start_trials(hpo_cfg)[0]
    default_signature = _params_signature(default_warm_params)
    if default_signature not in seen_signatures:
        selected.append(
            {
                "run_id": "warm-start-default",
                "source": "warm_start_baseline",
                "params": default_warm_params,
            }
        )

    return selected


def _build_stage2_qlora_config(
    params: dict[str, Any],
    base_cfg: QLoRAConfig,
    hpo_cfg: HPOConfig,
) -> QLoRAConfig:
    """Converte um dicionário de hiperparâmetros em `QLoRAConfig` válido sem mutar `base_cfg`."""

    class _DictFixedTrial:
        def __init__(self, values: dict[str, Any]) -> None:
            self._values = values

        def suggest_float(
            self, name: str, low: float, high: float, *, log: bool = False
        ) -> float:
            del low, high, log
            return float(self._values[name])

        def suggest_categorical(self, name: str, choices: list[Any]) -> Any:
            del choices
            return self._values[name]

    return suggest_config(_DictFixedTrial(params), base_cfg, hpo_cfg.search_space)


def run_stage2(
    hpo_cfg: HPOConfig,
    base_cfg: QLoRAConfig,
    candidate_id: str,
    *,
    evaluate_stage2_fn: Callable[[str, QLoRAConfig, dict[str, Any]], dict[str, Any]],
    storage_url: str | None = None,
    output_dir: str | Path | None = None,
    stage2_candidates: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Executa o estágio 2 (confirmação em fidelidade total) e elege o vencedor do candidato.

    Cada item retornado por `evaluate_stage2_fn` deve conter `eval_loss`, `pubmedqa_accuracy`,
    `format_compliance` e opcionalmente `generations` / `p040_violated`.
    """
    if candidate_id not in hpo_cfg.pool:
        raise ValueError(f"candidate_id desconhecido no pool: {candidate_id!r}")

    candidates = list(stage2_candidates) if stage2_candidates is not None else []
    if not candidates:
        study = create_or_resume_study(hpo_cfg, candidate_id, storage_url=storage_url)
        candidates = select_stage2_candidates(study, hpo_cfg)

    raw_runs: list[dict[str, Any]] = []
    for candidate in candidates:
        run_id = str(candidate["run_id"])
        params = dict(candidate["params"])
        trial_cfg = _build_stage2_qlora_config(params, base_cfg, hpo_cfg)
        metrics = dict(evaluate_stage2_fn(run_id, trial_cfg, params))
        generations = list(metrics.get("generations", []))
        is_p040_violated = bool(metrics.get("p040_violated", False)) or violates_p040(generations)
        raw_runs.append(
            {
                "run_id": run_id,
                "source": candidate.get("source", "stage2"),
                "lora_r": trial_cfg.lora.r,
                "params": params,
                "eval_loss": float(metrics["eval_loss"]),
                "pubmedqa_accuracy": float(metrics["pubmedqa_accuracy"]),
                "format_compliance": float(metrics["format_compliance"]),
                "p040_violated": is_p040_violated,
                "generations": generations,
                "adapter_dir": metrics.get("adapter_dir"),
            }
        )

    losses = [run["eval_loss"] for run in raw_runs]
    loss_bounds = (min(losses), max(losses))

    for run in raw_runs:
        run["composite_score"] = composite_score(
            eval_loss=run["eval_loss"],
            pubmedqa_accuracy=run["pubmedqa_accuracy"],
            format_compliance=run["format_compliance"],
            weights=hpo_cfg.stage2.score_weights,
            loss_bounds=loss_bounds,
        )

    winner = pick_winner(raw_runs, hpo_cfg.stage2)
    report_dir = Path(output_dir) if output_dir else Path(base_cfg.paths.hpo_dir) / candidate_id
    comparison_path = export_stage2_comparison(
        raw_runs,
        winner,
        report_dir / STAGE2_COMPARISON_FILENAME,
        candidate_id=candidate_id,
    )
    return {
        "runs": raw_runs,
        "winner": winner,
        "comparison_path": comparison_path,
    }


def _release_memory() -> None:
    """Coleta lixo e libera o cache CUDA (se `torch` já foi carregado) após descartar um modelo."""
    gc.collect()
    torch_module = sys.modules.get("torch")
    cuda_module = getattr(torch_module, "cuda", None)
    if cuda_module is not None and cuda_module.is_available():
        cuda_module.empty_cache()


def build_stage2_evaluator(
    *,
    train_fn: Callable[..., Any],
    train_records: Sequence[dict[str, Any]],
    selection_records: Sequence[dict[str, Any]],
    stage2_cfg: Stage2Config,
    candidate_id: str,
    seed: int = DEFAULT_EVAL_SEED,
) -> Callable[[str, QLoRAConfig, dict[str, Any]], dict[str, Any]]:
    """
    Cria o avaliador do estágio 2: treina o run, gera respostas e mede as métricas do score composto.

    Cada chamada treina com `train_fn(cfg=..., dataset={"train", "val"}, run_id="<candidato>-<run>")`
    e usa o `generate_fn` do `RunResult` para calcular `pubmedqa_accuracy`, `format_compliance` e as
    `generations` (insumo do gate P-040) sobre `selection_records`. Sem `generate_fn` levanta
    `RuntimeError` (fail-closed: nunca devolve 0.0 silencioso). O adapter salvo pelo treino não é
    removido aqui: fica em disco (`adapter_dir`) até o fim do estágio, para exportação do vencedor.
    """

    def _evaluate(run_id: str, trial_cfg: QLoRAConfig, params: dict[str, Any]) -> dict[str, Any]:
        del params
        full_run_id = f"{candidate_id}-{run_id}"
        run_result = train_fn(
            cfg=trial_cfg,
            dataset={"train": train_records, "val": selection_records},
            run_id=full_run_id,
        )
        generate_fn = run_result.generate_fn
        if generate_fn is None:
            raise RuntimeError(
                f"train_fn não retornou generate_fn para o run {full_run_id!r}; "
                "o estágio 2 não pode medir PubMedQA/formato/P-040 sem gerações."
            )

        eval_loss = float(run_result.eval_loss)
        adapter_dir = run_result.adapter_dir
        try:
            generation_metrics = evaluate_generations(generate_fn, selection_records, stage2_cfg, seed=seed)
        finally:
            # O closure mantém o modelo vivo: solta as referências para liberar VRAM antes do próximo run.
            del generate_fn, run_result
            _release_memory()

        if adapter_dir is None:
            logger.warning("Run %s não registrou adapter_dir; o adapter não poderá ser exportado.", full_run_id)
        return {
            "eval_loss": eval_loss,
            "adapter_dir": adapter_dir,
            **generation_metrics,
        }

    return _evaluate


def build_arg_parser() -> argparse.ArgumentParser:
    """Constrói o parser CLI de `python -m finetuning.hpo.run_hpo`."""
    parser = argparse.ArgumentParser(
        description="Executa estágio 1 (busca proxy) ou estágio 2 (confirmação) da HPO Optuna."
    )
    parser.add_argument(
        "--stage",
        type=int,
        choices=(1, 2),
        required=True,
        help="Estágio da HPO: 1 (busca proxy com poda) ou 2 (confirmação em fidelidade total).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="Caminho para o arquivo `hpo_config.yaml`.",
    )
    parser.add_argument(
        "--candidate-id",
        type=str,
        required=True,
        help="Identificador do modelo candidato no pool de `hpo_config.yaml`.",
    )
    parser.add_argument(
        "--qlora-config",
        type=Path,
        default=DEFAULT_QLORA_CONFIG_PATH,
        help="Caminho para o arquivo `qlora_config.yaml` base.",
    )
    parser.add_argument(
        "--storage-url",
        type=str,
        default=None,
        help="Sobrescreve o `storage_url` do SQLite Optuna (útil para `/content` no Colab).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Diretório de saída para CSV, JSONs e gráficos da HPO.",
    )
    parser.add_argument(
        "--n-trials",
        type=int,
        default=None,
        help="Sobrescreve o número de tentativas do estágio 1.",
    )
    parser.add_argument(
        "--timeout-hours",
        type=float,
        default=None,
        help="Sobrescreve o orçamento de tempo em horas do estágio 1.",
    )
    return parser


def _prepare_base_config_for_candidate(
    base_cfg: QLoRAConfig,
    hpo_cfg: HPOConfig,
    candidate_id: str,
) -> QLoRAConfig:
    """Ajusta `base_model` na `QLoRAConfig` conforme a entrada do candidato no pool."""
    if candidate_id not in hpo_cfg.pool:
        raise ValueError(f"candidate_id desconhecido no pool: {candidate_id!r}")
    payload = base_cfg.model_dump()
    payload["base_model"] = hpo_cfg.pool[candidate_id].hf_id
    return QLoRAConfig.model_validate(payload)


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI do módulo de HPO."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_arg_parser().parse_args(argv)

    hpo_cfg = load_hpo_config(args.config)
    base_cfg = _prepare_base_config_for_candidate(
        load_qlora_config(args.qlora_config),
        hpo_cfg,
        args.candidate_id,
    )

    # Importação tardia de módulos de dados e treino apenas quando executado via CLI real.
    from finetuning import data_module, train_qlora  # noqa: PLC0415

    splits = data_module.load_splits(base_cfg.paths.data_dir)
    val_records = splits.get("val", splits.get("validation", []))
    hpo_eval_ds, selection_ds = data_module.split_val(
        val_records,
        eval_subset_size=hpo_cfg.proxy.eval_subset_size,
        seed=hpo_cfg.seed,
    )

    if args.stage == 1:
        proxy_train_ds = data_module.make_proxy_split(
            splits["train"],
            fraction=hpo_cfg.proxy.train_fraction,
            seed=hpo_cfg.seed,
        )
        model, tokenizer = train_qlora.build_model_and_tokenizer(base_cfg)
        result = run_stage1(
            hpo_cfg=hpo_cfg,
            base_cfg=base_cfg,
            candidate_id=args.candidate_id,
            model_cache={"model": model, "tokenizer": tokenizer},
            proxy_ds={"train": proxy_train_ds, "val": hpo_eval_ds},
            storage_url=args.storage_url,
            output_dir=args.output_dir,
            n_trials=args.n_trials,
            timeout_hours=args.timeout_hours,
        )
        logger.info("Estágio 1 concluído para %s. Artefatos: %s", args.candidate_id, result["report"])
        return 0

    evaluate_stage2 = build_stage2_evaluator(
        train_fn=train_qlora.train_once,
        train_records=splits["train"],
        selection_records=selection_ds,
        stage2_cfg=hpo_cfg.stage2,
        candidate_id=args.candidate_id,
        seed=hpo_cfg.seed,
    )

    stage2_result = run_stage2(
        hpo_cfg=hpo_cfg,
        base_cfg=base_cfg,
        candidate_id=args.candidate_id,
        evaluate_stage2_fn=evaluate_stage2,
        storage_url=args.storage_url,
        output_dir=args.output_dir,
    )
    logger.info(
        "Estágio 2 concluído para %s. Vencedor: %s",
        args.candidate_id,
        stage2_result["winner"]["run_id"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
