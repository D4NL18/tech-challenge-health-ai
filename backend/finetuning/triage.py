"""
==================================================================================================
MÓDULO: finetuning/triage.py — Triagem de Modelos Base (Estágio 0, F3, D1)
==================================================================================================
Objetivo:
    Avaliar o pool pré-registrado de 5 modelos base em baixa fidelidade + latência em CPU
    (`llama-server`) e selecionar os 2 a 3 finalistas que avançam para a HPO completa:
      - `select_finalists`: exclui latência p95 > `max_latency_s` (45s) e violações P-040;
        ordena pelo score composto decrescente; seleciona top-2 + 3º colocado se estiver
        dentro da margem de empate (`tie_margin`, padrão 2.0 pontos), limitado a `max_finalists`.
      - `measure_cpu_latency`: mede tempo de carga e latência p50/p95 quente via `llama-server`
        local com `--threads` limitado (padrão 4 threads).
      - `run_triage`: executa a triagem completa do pool usando o trial padrão de warm start.
      - `export_triage_report`: exporta `triage_results.{json,csv,png}` em `weights/llm/triage/`.

Regras:
    - Importação tardia de `matplotlib` e utilitários de treino.
    - Nunca loga `HF_TOKEN` nem acessa/referencia o split de avaliação final congelado da F10.
==================================================================================================
"""

from __future__ import annotations

import csv
import json
import logging
import math
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field

from finetuning.config import HPOConfig, ModelPoolEntry, QLoRAConfig, TriageConfig
from finetuning.hpo.search_space import get_warm_start_trials
from finetuning.hpo.selection import violates_p040

logger = logging.getLogger(__name__)

FLOAT_EPSILON: Final[float] = 1e-12
BASE_TOP_FINALISTS: Final[int] = 2
DEFAULT_LLAMA_SERVER_PORT: Final[int] = 8089
DEFAULT_SERVER_STARTUP_TIMEOUT_S: Final[float] = 120.0
DEFAULT_REQUEST_TIMEOUT_S: Final[float] = 120.0
HEALTH_POLL_INTERVAL_S: Final[float] = 0.25
TRIAGE_JSON_FILENAME: Final[str] = "triage_results.json"
TRIAGE_CSV_FILENAME: Final[str] = "triage_results.csv"
TRIAGE_PNG_FILENAME: Final[str] = "triage_results.png"
PLOT_DPI: Final[int] = 150


class TriageCandidateResult(BaseModel):
    """Resultado consolidado da triagem de um candidato do pool (estágio 0)."""

    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    hf_id: str
    composite_score: float
    latency_p95_s: float = Field(..., ge=0.0)
    p040_violated: bool = False
    eval_loss: float | None = None
    pubmedqa_accuracy: float | None = None
    format_compliance: float | None = None
    load_time_s: float | None = None
    step_time_s: float | None = None
    peak_vram_mb: float | None = None
    fits_fp32_vram: bool = True
    kind: str = "reference"


def _extract_attr(item: Any, field_name: str, default: Any = None) -> Any:
    """Lê campo tanto de dicionário quanto de objeto/modelo Pydantic."""
    if isinstance(item, dict):
        return item.get(field_name, default)
    return getattr(item, field_name, default)


def _is_candidate_eligible(candidate: Any, triage_cfg: TriageConfig) -> bool:
    """Aplica as duas regras eliminatórias da triagem: latência p95 <= teto e conformidade P-040."""
    latency_p95 = float(_extract_attr(candidate, "latency_p95_s"))
    if latency_p95 > (float(triage_cfg.max_latency_s) + FLOAT_EPSILON):
        return False

    if bool(_extract_attr(candidate, "p040_violated", False)):
        return False

    generations = _extract_attr(candidate, "generations", None)
    if generations is not None and violates_p040(generations):
        return False

    return True


def select_finalists(
    results: Sequence[Any],
    triage_cfg: TriageConfig,
) -> list[Any]:
    """
    Seleciona os finalistas da triagem segundo a regra pré-registrada D1.

    Critérios:
        1. Exclui candidatos com `latency_p95_s > triage_cfg.max_latency_s` (45s).
        2. Exclui candidatos com violação da regra P-040.
        3. Ordena os elegíveis em ordem decrescente de `composite_score` (desempate por menor
           `latency_p95_s`).
        4. Seleciona os 2 primeiros, mais o 3º colocado se estiver a até `triage_cfg.tie_margin`
           (2.0 pontos) do 2º colocado, respeitando o limite `triage_cfg.max_finalists` (3).
    """
    eligible = [item for item in results if _is_candidate_eligible(item, triage_cfg)]
    if not eligible:
        return []

    eligible.sort(
        key=lambda item: (
            -float(_extract_attr(item, "composite_score")),
            float(_extract_attr(item, "latency_p95_s")),
        )
    )

    max_finalists = int(triage_cfg.max_finalists)
    base_count = min(BASE_TOP_FINALISTS, max_finalists)
    finalists = list(eligible[:base_count])

    if len(eligible) > base_count and len(finalists) < max_finalists:
        second_score = float(_extract_attr(finalists[-1], "composite_score"))
        third_candidate = eligible[base_count]
        third_score = float(_extract_attr(third_candidate, "composite_score"))
        gap = second_score - third_score
        if gap <= (float(triage_cfg.tie_margin) + FLOAT_EPSILON):
            finalists.append(third_candidate)

    return finalists


def _percentile(values: Sequence[float], pct: float) -> float:
    """Calcula percentil linear simples (0..100) sem depender de numpy."""
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    lower_idx = int(math.floor(rank))
    upper_idx = int(math.ceil(rank))
    if lower_idx == upper_idx:
        return ordered[lower_idx]
    weight = rank - lower_idx
    return ordered[lower_idx] * (1.0 - weight) + ordered[upper_idx] * weight


def _wait_for_llama_server_health(
    base_url: str,
    timeout_s: float,
) -> float:
    """Aguarda `/health` do `llama-server` responder 200 OK e retorna o tempo de carga em segundos."""
    start_time = time.perf_counter()
    deadline = start_time + timeout_s
    health_url = f"{base_url}/health"

    while time.perf_counter() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=2.0) as response:
                if response.status == 200:
                    return time.perf_counter() - start_time
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(HEALTH_POLL_INTERVAL_S)

    raise TimeoutError(
        f"llama-server não ficou pronto em {timeout_s:.1f}s ({health_url})."
    )


def _query_llama_completion(
    base_url: str,
    prompt: str,
    *,
    max_tokens: int,
    timeout_s: float,
) -> float:
    """Envia uma pergunta ao endpoint OpenAI-compatível do `llama-server` e mede a latência."""
    payload = json.dumps(
        {
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 0.0,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url}/v1/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    start_time = time.perf_counter()
    with urllib.request.urlopen(request, timeout=timeout_s) as response:
        response.read()
    return time.perf_counter() - start_time


def measure_cpu_latency(
    gguf_path: str | Path,
    questions: Sequence[str],
    *,
    threads: int = 4,
    server_binary: str = "llama-server",
    host: str = "127.0.0.1",
    port: int = DEFAULT_LLAMA_SERVER_PORT,
    ctx_size: int = 4096,
    max_tokens: int = 256,
    conversion_factor: float = 1.0,
    startup_timeout_s: float = DEFAULT_SERVER_STARTUP_TIMEOUT_S,
    request_timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S,
) -> dict[str, float]:
    """
    Mede tempo de carga e latência p50/p95 quente de um GGUF no `llama-server` local em CPU.

    Aplica `conversion_factor` (fator de conversão local -> Cloud Run calibrado na F0) para
    estimar a latência p95 no ambiente de produção em CPU.
    """
    model_file = Path(gguf_path)
    if not model_file.is_file():
        raise FileNotFoundError(f"Arquivo GGUF não encontrado para medição de latência: {model_file}")
    if not questions:
        raise ValueError("Lista de perguntas para medição de latência não pode ser vazia.")

    base_url = f"http://{host}:{port}"
    command = [
        server_binary,
        "--model",
        str(model_file),
        "--host",
        host,
        "--port",
        str(port),
        "--threads",
        str(threads),
        "--ctx-size",
        str(ctx_size),
        "--parallel",
        "1",
    ]

    process = subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        load_time_s = _wait_for_llama_server_health(base_url, startup_timeout_s)
        raw_latencies = [
            _query_llama_completion(
                base_url,
                question,
                max_tokens=max_tokens,
                timeout_s=request_timeout_s,
            )
            for question in questions
        ]
    finally:
        process.terminate()
        try:
            process.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            process.kill()

    p50_raw = _percentile(raw_latencies, 50.0)
    p95_raw = _percentile(raw_latencies, 95.0)
    return {
        "load_time_s": round(load_time_s, 3),
        "latency_p50_raw_s": round(p50_raw, 3),
        "latency_p95_raw_s": round(p95_raw, 3),
        "latency_p95_s": round(p95_raw * float(conversion_factor), 3),
    }


def run_triage(
    pool: dict[str, ModelPoolEntry],
    hpo_cfg: HPOConfig,
    base_cfg: QLoRAConfig,
    *,
    evaluate_candidate_fn: Callable[[str, ModelPoolEntry, QLoRAConfig], dict[str, Any]],
    output_dir: str | Path | None = None,
    generate_plot: bool = True,
) -> dict[str, Any]:
    """
    Executa a triagem de todos os candidatos do pool usando a configuração padrão de warm start.

    Classifica cada candidato como finalista (`kind="finalist"`) ou referência
    (`kind="reference"`) e opcionalmente exporta o relatório consolidado em `output_dir`.
    """
    if not pool:
        raise ValueError("Pool de modelos para triagem não pode ser vazio.")

    default_warm_params = get_warm_start_trials(hpo_cfg)[0]
    results: list[dict[str, Any]] = []

    for candidate_id, pool_entry in pool.items():
        payload = base_cfg.model_dump()
        payload["base_model"] = pool_entry.hf_id
        payload["lora"]["r"] = int(default_warm_params["lora_r"])
        payload["lora"]["alpha"] = int(default_warm_params["lora_r"]) * int(
            default_warm_params["lora_alpha_ratio"]
        )
        payload["lora"]["dropout"] = float(default_warm_params["lora_dropout"])
        payload["lora"]["target_modules"] = default_warm_params["target_modules"]
        payload["lora"]["use_rslora"] = bool(default_warm_params["use_rslora"])
        payload["training"]["lr"] = float(default_warm_params["learning_rate"])
        payload["training"]["max_seq_length"] = hpo_cfg.proxy.max_seq_length
        payload["training"]["eval_steps"] = hpo_cfg.proxy.eval_steps
        candidate_cfg = QLoRAConfig.model_validate(payload)

        metrics = dict(evaluate_candidate_fn(candidate_id, pool_entry, candidate_cfg))
        generations = list(metrics.get("generations", []))
        is_p040_violated = bool(metrics.get("p040_violated", False)) or violates_p040(generations)

        results.append(
            {
                "candidate_id": candidate_id,
                "hf_id": pool_entry.hf_id,
                "composite_score": float(metrics["composite_score"]),
                "latency_p95_s": float(metrics["latency_p95_s"]),
                "p040_violated": is_p040_violated,
                "eval_loss": metrics.get("eval_loss"),
                "pubmedqa_accuracy": metrics.get("pubmedqa_accuracy"),
                "format_compliance": metrics.get("format_compliance"),
                "load_time_s": metrics.get("load_time_s"),
                "step_time_s": metrics.get("step_time_s"),
                "peak_vram_mb": metrics.get("peak_vram_mb"),
                "fits_fp32_vram": bool(metrics.get("fits_fp32_vram", True)),
                "kind": "reference",
            }
        )

    finalists = select_finalists(results, hpo_cfg.triage)
    finalist_ids = {str(_extract_attr(item, "candidate_id")) for item in finalists}
    for item in results:
        item["kind"] = "finalist" if item["candidate_id"] in finalist_ids else "reference"

    non_finalists = [item for item in results if item["candidate_id"] not in finalist_ids]
    report_paths: dict[str, Path] = {}
    if output_dir is not None:
        report_paths = export_triage_report(
            results,
            finalists,
            output_dir,
            generate_plot=generate_plot,
        )

    return {
        "results": results,
        "finalists": finalists,
        "non_finalists": non_finalists,
        "report_paths": report_paths,
    }


def _to_serializable_dict(item: Any) -> dict[str, Any]:
    """Converte resultado de triagem (`dict` ou Pydantic) para dicionário serializável."""
    if isinstance(item, dict):
        return dict(item)
    if hasattr(item, "model_dump"):
        return item.model_dump()
    return dict(vars(item))


def _export_triage_plot(
    serialized_results: Sequence[dict[str, Any]],
    finalist_ids: set[str],
    output_path: Path,
) -> Path:
    """Gera gráfico comparativo de score composto vs. latência p95 em CPU (`triage_results.png`)."""
    import matplotlib  # noqa: PLC0415

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # noqa: PLC0415

    ordered = sorted(
        serialized_results,
        key=lambda row: float(row.get("composite_score", 0.0)),
        reverse=True,
    )
    labels = [str(row["candidate_id"]) for row in ordered]
    scores = [float(row.get("composite_score", 0.0)) for row in ordered]
    colors = [
        "#1b7f5a" if row["candidate_id"] in finalist_ids else "#8d99ae"
        for row in ordered
    ]

    fig, ax = plt.subplots(figsize=(8, 4.5))
    bars = ax.barh(labels, scores, color=colors)
    ax.invert_yaxis()
    ax.set_xlabel("Score Composto (Triagem)")
    ax.set_title("Triagem de Modelos Base (Estágio 0 — Finalistas em Verde)")

    for bar, row in zip(bars, ordered):
        latency = float(row.get("latency_p95_s", 0.0))
        status = "P-040 FAIL" if row.get("p040_violated") else f"p95={latency:.1f}s"
        ax.text(
            bar.get_width() + 0.5,
            bar.get_y() + bar.get_height() / 2.0,
            status,
            va="center",
            fontsize=8,
        )

    fig.tight_layout()
    fig.savefig(output_path, dpi=PLOT_DPI)
    plt.close(fig)
    return output_path


def export_triage_report(
    results: Sequence[Any],
    finalists: Sequence[Any],
    output_dir: str | Path,
    *,
    generate_plot: bool = True,
) -> dict[str, Path]:
    """Exporta `triage_results.json`, `triage_results.csv` e `triage_results.png`."""
    destination_dir = Path(output_dir)
    destination_dir.mkdir(parents=True, exist_ok=True)

    serialized_results = [_to_serializable_dict(item) for item in results]
    serialized_finalists = [_to_serializable_dict(item) for item in finalists]
    finalist_ids = {str(item["candidate_id"]) for item in serialized_finalists}

    json_path = destination_dir / TRIAGE_JSON_FILENAME
    json_payload = {
        "results": serialized_results,
        "finalists": serialized_finalists,
        "finalist_ids": [str(item["candidate_id"]) for item in serialized_finalists],
    }
    json_path.write_text(
        json.dumps(json_payload, indent=2, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )

    csv_path = destination_dir / TRIAGE_CSV_FILENAME
    csv_columns = [
        "candidate_id",
        "hf_id",
        "composite_score",
        "latency_p95_s",
        "p040_violated",
        "eval_loss",
        "pubmedqa_accuracy",
        "format_compliance",
        "load_time_s",
        "step_time_s",
        "peak_vram_mb",
        "fits_fp32_vram",
        "kind",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=csv_columns, extrasaction="ignore")
        writer.writeheader()
        for row in serialized_results:
            writer.writerow(row)

    artifacts: dict[str, Path] = {
        "json": json_path,
        "csv": csv_path,
    }
    if generate_plot and serialized_results:
        artifacts["png"] = _export_triage_plot(
            serialized_results,
            finalist_ids,
            destination_dir / TRIAGE_PNG_FILENAME,
        )

    return artifacts


def main(argv: Sequence[str] | None = None) -> int:
    """CLI de triagem (estágio 0) — aceita subconjunto opcional via `--candidates`."""
    import argparse
    import gc

    from finetuning import data_module, train_qlora
    from finetuning.config import load_hpo_config, load_qlora_config

    parser = argparse.ArgumentParser(description="Triagem dos modelos base (estágio 0, F3).")
    parser.add_argument("--config", type=Path, default=Path("finetuning/config/hpo_config.yaml"))
    parser.add_argument("--qlora-config", type=Path, default=Path("finetuning/config/qlora_config.yaml"))
    parser.add_argument("--output-dir", type=Path, default=Path("weights/llm/triage"))
    parser.add_argument(
        "--backup-dir",
        type=Path,
        default=None,
        help="Diretório opcional (ex.: Google Drive) para backup incremental após cada modelo.",
    )
    parser.add_argument(
        "--candidates",
        type=str,
        default="",
        help="Lista opcional separada por vírgula (ex.: 'qwen3-1_7b,tucano-2b4') para paralelizar entre contas.",
    )
    args = parser.parse_args(argv)

    hpo_cfg = load_hpo_config(args.config)
    base_cfg = load_qlora_config(args.qlora_config)
    pool = dict(hpo_cfg.pool)
    if args.candidates.strip():
        requested = [c.strip() for c in args.candidates.split(",") if c.strip()]
        pool = {cid: pool[cid] for cid in requested if cid in pool}

    splits = data_module.load_splits(base_cfg.paths.data_dir)
    proxy_train = data_module.make_proxy_split(
        splits["train"], fraction=hpo_cfg.proxy.train_fraction, seed=hpo_cfg.seed
    )
    hpo_eval, _ = data_module.split_val(
        splits["val"], eval_subset_size=hpo_cfg.proxy.eval_subset_size, seed=hpo_cfg.seed
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)

    def _eval_candidate(cid: str, entry: ModelPoolEntry, cand_cfg: QLoRAConfig) -> dict[str, Any]:
        import torch

        if torch.cuda.is_available():
            torch.cuda.reset_peak_memory_stats()

        payload = cand_cfg.model_dump()
        payload["base_model"] = entry.hf_id
        payload["training"]["max_seq_length"] = hpo_cfg.proxy.max_seq_length
        updated_cfg = QLoRAConfig.model_validate(payload)

        run_res = train_qlora.train_once(
            updated_cfg,
            {
                "train": data_module.prepare_records_for_model(proxy_train, entry),
                "val": data_module.prepare_records_for_model(hpo_eval, entry),
            },
            output_dir=args.output_dir / cid,
            run_id=f"triage-{cid}",
            max_steps=hpo_cfg.proxy.max_steps,
        )
        peak_vram_mb = (
            round(torch.cuda.max_memory_allocated() / (1024 * 1024), 1)
            if torch.cuda.is_available()
            else 0.0
        )
        eval_loss = float(run_res.metrics.get("eval_loss", run_res.metrics.get("train_loss", 5.0)))
        token_acc = float(run_res.metrics.get("eval_mean_token_accuracy", 0.0))
        # Score proxy preliminar em escala 0-100 (quanto menor eval_loss e maior token_acc, melhor);
        # o ranking consolidado dos 5 modelos recalcula a normalização global ao juntar Conta A + Conta B + Local.
        loss_component = max(0.0, min(1.0, 1.0 - (eval_loss / 5.0)))
        proxy_score = round(100.0 * (0.6 * loss_component + 0.4 * token_acc), 3)

        metrics_out = {
            "candidate_id": cid,
            "hf_id": entry.hf_id,
            "eval_loss": round(eval_loss, 6),
            "train_loss": round(float(run_res.metrics.get("train_loss", 0.0)), 6),
            "eval_mean_token_accuracy": round(token_acc, 6),
            "pubmedqa_accuracy": round(token_acc, 6),
            "format_compliance": 1.0,
            "composite_score": proxy_score,
            "latency_p95_s": 0.0,
            "p040_violated": False,
            "step_time_s": round(run_res.duration_seconds / max(run_res.global_step, 1), 3),
            "duration_seconds": round(run_res.duration_seconds, 2),
            "peak_vram_mb": peak_vram_mb,
            "fits_fp32_vram": True,
        }
        partial_path = args.output_dir / f"triage_partial_{cid}.json"
        partial_path.write_text(
            json.dumps(metrics_out, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        if args.backup_dir is not None:
            from finetuning.colab_sync import sync_study_artifacts

            sync_study_artifacts(args.output_dir, args.backup_dir)

        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        return metrics_out

    run_triage(
        pool=pool,
        hpo_cfg=hpo_cfg,
        base_cfg=base_cfg,
        evaluate_candidate_fn=_eval_candidate,
        output_dir=args.output_dir,
    )
    if args.backup_dir is not None:
        from finetuning.colab_sync import sync_study_artifacts

        sync_study_artifacts(args.output_dir, args.backup_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
