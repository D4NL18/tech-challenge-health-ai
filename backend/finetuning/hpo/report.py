"""
==================================================================================================
MÓDULO: finetuning/hpo/report.py — Exportação de Relatórios e Gráficos da HPO (F3, E5)
==================================================================================================
Objetivo:
    Exportar os artefatos reprodutíveis do estudo Optuna e da comparação do estágio 2:
      - `trials.csv`: histórico tabular de todas as tentativas (parâmetros, estado, valores).
      - `best_params.json`: resumo da melhor tentativa encontrada no estágio 1.
      - `stage2_comparison.json`: comparação completa das execuções do estágio 2 e vencedor.
      - Gráficos PNG (backend matplotlib `Agg`): histórico de otimização, importância dos
        hiperparâmetros (fANOVA), coordenadas paralelas e valores intermediários (podas).

Regras:
    - Importação tardia de `matplotlib` e `optuna.visualization.matplotlib`.
    - Nunca serializa segredos ou variáveis de ambiente (como `HF_TOKEN`).
    - Nunca acessa nem referencia o split de avaliação final congelado da F10.
==================================================================================================
"""

from __future__ import annotations

import csv
import json
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

logger = logging.getLogger(__name__)

TRIALS_CSV_FILENAME: Final[str] = "trials.csv"
BEST_PARAMS_JSON_FILENAME: Final[str] = "best_params.json"
STAGE2_COMPARISON_FILENAME: Final[str] = "stage2_comparison.json"
PLOT_DPI: Final[int] = 150
MIN_TRIALS_FOR_IMPORTANCE: Final[int] = 2

_SECRET_KEY_MARKERS: Final[tuple[str, ...]] = ("token", "secret", "password", "api_key")


def _sanitize_payload(data: Any) -> Any:
    """Remove recursivamente chaves sensíveis antes de gravar JSONs de relatório."""
    if isinstance(data, dict):
        sanitized: dict[str, Any] = {}
        for key, value in data.items():
            lowered = str(key).lower()
            if any(marker in lowered for marker in _SECRET_KEY_MARKERS):
                continue
            sanitized[str(key)] = _sanitize_payload(value)
        return sanitized
    if isinstance(data, list):
        return [_sanitize_payload(item) for item in data]
    if hasattr(data, "model_dump"):
        return _sanitize_payload(data.model_dump())
    return data


def _trial_duration_seconds(trial: Any) -> float | None:
    """Calcula a duração em segundos de um trial Optuna quando os timestamps existem."""
    start = getattr(trial, "datetime_start", None)
    complete = getattr(trial, "datetime_complete", None)
    if start is None or complete is None:
        return None
    return round((complete - start).total_seconds(), 3)


def export_trials_csv(study: Any, output_path: str | Path) -> Path:
    """Exporta todas as tentativas do estudo Optuna para `trials.csv`."""
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)

    trials = list(getattr(study, "trials", []))
    param_keys = sorted(
        {key for trial in trials for key in getattr(trial, "params", {}).keys()}
    )
    fieldnames = [
        "number",
        "state",
        "value",
        "duration_s",
        *[f"param_{key}" for key in param_keys],
        "intermediate_values",
    ]

    with destination.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for trial in trials:
            state_obj = getattr(trial, "state", "")
            state_name = getattr(state_obj, "name", str(state_obj))
            row: dict[str, Any] = {
                "number": getattr(trial, "number", ""),
                "state": state_name,
                "value": getattr(trial, "value", None),
                "duration_s": _trial_duration_seconds(trial),
                "intermediate_values": json.dumps(
                    getattr(trial, "intermediate_values", {}),
                    ensure_ascii=False,
                    sort_keys=True,
                ),
            }
            trial_params = getattr(trial, "params", {})
            for key in param_keys:
                row[f"param_{key}"] = trial_params.get(key)
            writer.writerow(row)

    return destination


def export_best_params(
    study: Any,
    output_path: str | Path,
    *,
    candidate_id: str | None = None,
) -> Path:
    """Exporta `best_params.json` com o melhor trial completo e estatísticas do estudo."""
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)

    trials = list(getattr(study, "trials", []))
    complete_trials = [
        trial
        for trial in trials
        if getattr(getattr(trial, "state", None), "name", str(getattr(trial, "state", "")))
        == "COMPLETE"
    ]
    pruned_trials = [
        trial
        for trial in trials
        if getattr(getattr(trial, "state", None), "name", str(getattr(trial, "state", "")))
        == "PRUNED"
    ]

    best_trial_number: int | None = None
    best_value: float | None = None
    best_params: dict[str, Any] = {}

    if complete_trials:
        best_trial = getattr(study, "best_trial", None)
        if best_trial is not None:
            best_trial_number = int(getattr(best_trial, "number", 0))
            best_value = float(getattr(best_trial, "value"))
            best_params = dict(getattr(best_trial, "params", {}))

    payload = _sanitize_payload(
        {
            "candidate_id": candidate_id,
            "study_name": getattr(study, "study_name", None),
            "n_trials_total": len(trials),
            "n_trials_complete": len(complete_trials),
            "n_trials_pruned": len(pruned_trials),
            "best_trial_number": best_trial_number,
            "best_value": best_value,
            "best_params": best_params,
        }
    )
    destination.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    return destination


def export_stage2_comparison(
    stage2_runs: Sequence[Any],
    winner: Any,
    output_path: str | Path,
    *,
    candidate_id: str | None = None,
) -> Path:
    """Exporta `stage2_comparison.json` com todas as execuções do estágio 2 e o vencedor."""
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)

    payload = _sanitize_payload(
        {
            "candidate_id": candidate_id,
            "runs": list(stage2_runs),
            "winner": winner,
        }
    )
    destination.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    return destination


def export_optuna_plots(study: Any, output_dir: str | Path) -> list[Path]:
    """
    Gera os 4 gráficos matplotlib do Optuna em `output_dir` usando backend headless `Agg`.

    Ignora com aviso apenas os gráficos cujos pré-requisitos estatísticos ainda não existam
    (ex.: importância de hiperparâmetros com menos de 2 trials completos).
    """
    destination_dir = Path(output_dir)
    destination_dir.mkdir(parents=True, exist_ok=True)

    import matplotlib  # noqa: PLC0415

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # noqa: PLC0415
    from optuna.visualization import matplotlib as optuna_mpl  # noqa: PLC0415

    plot_specs = (
        ("optimization_history.png", optuna_mpl.plot_optimization_history),
        ("param_importances.png", optuna_mpl.plot_param_importances),
        ("parallel_coordinate.png", optuna_mpl.plot_parallel_coordinate),
        ("intermediate_values.png", optuna_mpl.plot_intermediate_values),
    )

    generated_paths: list[Path] = []
    complete_count = sum(
        1
        for trial in getattr(study, "trials", [])
        if getattr(getattr(trial, "state", None), "name", "") == "COMPLETE"
    )

    for filename, plot_fn in plot_specs:
        if filename == "param_importances.png" and complete_count < MIN_TRIALS_FOR_IMPORTANCE:
            logger.info(
                "Ignorando %s: necessários ao menos %d trials completos (encontrados: %d).",
                filename,
                MIN_TRIALS_FOR_IMPORTANCE,
                complete_count,
            )
            continue

        try:
            axes_or_fig = plot_fn(study)
            figure = axes_or_fig.figure if hasattr(axes_or_fig, "figure") else plt.gcf()
            out_file = destination_dir / filename
            figure.tight_layout()
            figure.savefig(out_file, dpi=PLOT_DPI)
            plt.close(figure)
            generated_paths.append(out_file)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Não foi possível gerar gráfico %s: %s", filename, exc)
            plt.close("all")

    return generated_paths


def export_hpo_report(
    study: Any,
    output_dir: str | Path,
    *,
    candidate_id: str | None = None,
    generate_plots: bool = True,
) -> dict[str, Any]:
    """Exporta `trials.csv`, `best_params.json` e opcionalmente os gráficos PNG do estudo."""
    destination_dir = Path(output_dir)
    destination_dir.mkdir(parents=True, exist_ok=True)

    trials_csv = export_trials_csv(study, destination_dir / TRIALS_CSV_FILENAME)
    best_json = export_best_params(
        study,
        destination_dir / BEST_PARAMS_JSON_FILENAME,
        candidate_id=candidate_id,
    )
    plots = export_optuna_plots(study, destination_dir) if generate_plots else []

    return {
        "trials_csv": trials_csv,
        "best_params_json": best_json,
        "plots": plots,
    }
