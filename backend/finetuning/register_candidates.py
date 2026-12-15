"""
==================================================================================================
MÓDULO: finetuning/register_candidates.py — Registro de Candidatos e Referência Gemini (F3, 3.9)
==================================================================================================
Objetivo:
    Construir e registrar no `ModelRegistry` (`weights/llm/registry/<candidate_id>.json`):
    - Finalistas fine-tuned (`kind="finetuned"`, `provider="llama_cpp"`, `selectable=True`);
    - Não finalistas da triagem e baselines (`kind="reference"`, `selectable=False`);
    - Referência API Gemini (`gemini-4-hydrogen-pgv`, ADR-014 A2.2 / ADR-009 Adendo 4).

Regras:
    - `scorecard` inicia sempre como `None` na F3 (calculado apenas na F10 sobre `test` congelado).
    - Referência Gemini canônica: `gemini-4-hydrogen-pgv` (`kind="api"`, `provider="gemini"`,
      `selectable=True`, `serving_ref="gemini-4-hydrogen"`, `role="fallback_and_candidate"`).
    - É proibido registrar `gemini-4-neon-*` ou `gemini-*-ft` (ADR-014 A2.2 / A2.9).
==================================================================================================
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Final

from app.assistant.llm.registry import (
    ModelCandidate,
    ModelRegistry,
    QuantizationParity,
)

GEMINI_REFERENCE_CANDIDATE_ID: Final[str] = "gemini-4-hydrogen-pgv"
GEMINI_REFERENCE_MODEL_ID: Final[str] = "gemini-4-hydrogen"
GEMINI_REFERENCE_VERSION: Final[str] = "v1.0.0"
FINETUNED_SERVING_PREFIX: Final[str] = "healthai-med-"
DEFAULT_REGISTRY_DIR: Final[Path] = Path("weights/llm/registry")


def build_gemini_reference_candidate() -> ModelCandidate:
    """
    Constrói a entrada canônica da referência Gemini (`gemini-4-hydrogen-pgv`).

    Segue ADR-014 A2.2 e ADR-009 Adendo 4:
    - `kind="api"`, `provider="gemini"`, `selectable=True`, `serving_ref="gemini-4-hydrogen"`;
    - `role="fallback_and_candidate"`, `pinned_model_id="gemini-4-hydrogen"`,
      `requires_paid_tier=True`, `scorecard=None`;
    - `gemini-4-hydrogen-fs` listado apenas em `ablation_configs` (`selectable=False`);
    - nenhum `gemini-4-neon-*` e nenhum `gemini-*-ft`.
    """
    return ModelCandidate(
        candidate_id=GEMINI_REFERENCE_CANDIDATE_ID,
        display_name="Gemini 4 Hydrogen (PGV — Fallback e Referência)",
        kind="api",
        base_model=GEMINI_REFERENCE_MODEL_ID,
        provider="gemini",
        serving_ref=GEMINI_REFERENCE_MODEL_ID,
        selectable=True,
        role="fallback_and_candidate",
        pinned_model_id=GEMINI_REFERENCE_MODEL_ID,
        requires_paid_tier=True,
        version=GEMINI_REFERENCE_VERSION,
        hyperparams={
            "thinking_level": "minimal",
            "grounding": "none",
        },
        training={
            "tuned": False,
            "note": "Modelo API de referência e fallback sem fine-tuning (ADR-014 A2.2 / A2.9).",
        },
        artifacts={
            "ablation_configs": [
                {
                    "candidate_id": "gemini-4-hydrogen-fs",
                    "selectable": False,
                    "role": "ablation_optional",
                }
            ]
        },
        scorecard=None,
    )


def build_finetuned_candidate(
    *,
    candidate_id: str,
    display_name: str,
    base_model: str,
    version: str,
    hf_revision: str | None,
    gguf_sha256: str,
    dataset_sha256: str,
    llama_cpp_version: str,
    chat_template_sha256: str,
    system_prompt_sha256: str,
    hyperparams: dict[str, Any],
    training: dict[str, Any],
    artifacts: dict[str, Any],
    quantization_parity: QuantizationParity | dict[str, Any] | None = None,
    selectable: bool = True,
) -> ModelCandidate:
    """Constrói um candidato fine-tuned finalista pronto para o `healthai-llm` e o painel."""
    parity_model = (
        QuantizationParity.model_validate(quantization_parity)
        if isinstance(quantization_parity, dict)
        else quantization_parity
    )
    return ModelCandidate(
        candidate_id=candidate_id,
        display_name=display_name,
        kind="finetuned",
        base_model=base_model,
        provider="llama_cpp",
        serving_ref=f"{FINETUNED_SERVING_PREFIX}{candidate_id}",
        selectable=selectable,
        version=version,
        hf_revision=hf_revision,
        gguf_sha256=gguf_sha256,
        dataset_sha256=dataset_sha256,
        llama_cpp_version=llama_cpp_version,
        chat_template_sha256=chat_template_sha256,
        system_prompt_sha256=system_prompt_sha256,
        quantization_parity=parity_model,
        hyperparams=hyperparams,
        training=training,
        artifacts=artifacts,
        scorecard=None,
    )


def build_non_finalist_candidate(
    *,
    candidate_id: str,
    display_name: str,
    base_model: str,
    triage_result: dict[str, Any],
    version: str = "v1.0.0",
    dataset_sha256: str | None = None,
    chat_template_sha256: str | None = None,
    system_prompt_sha256: str | None = None,
) -> ModelCandidate:
    """
    Constrói entrada de candidato não finalista da triagem (`kind="reference"`).

    Não finalistas não são servidos, não vão para o bucket e não podem ser ativados
    (`selectable=False`), mas ficam registrados para o relatório (E5).
    """
    return ModelCandidate(
        candidate_id=candidate_id,
        display_name=display_name,
        kind="reference",
        base_model=base_model,
        provider="llama_cpp",
        serving_ref=f"reference-{candidate_id}",
        selectable=False,
        role="non_finalist_triage",
        version=version,
        dataset_sha256=dataset_sha256,
        chat_template_sha256=chat_template_sha256,
        system_prompt_sha256=system_prompt_sha256,
        training={"triage": triage_result},
        scorecard=None,
    )


def build_reference_baseline_candidate(
    *,
    candidate_id: str,
    display_name: str,
    base_model: str,
    role: str,
    version: str = "v1.0.0",
    hf_revision: str | None = None,
    dataset_sha256: str | None = None,
    hyperparams: dict[str, Any] | None = None,
    training: dict[str, Any] | None = None,
    artifacts: dict[str, Any] | None = None,
) -> ModelCandidate:
    """Constrói candidato de referência (ex.: modelo base sem FT ou FT com config padrão)."""
    return ModelCandidate(
        candidate_id=candidate_id,
        display_name=display_name,
        kind="reference",
        base_model=base_model,
        provider="llama_cpp",
        serving_ref=f"reference-{candidate_id}",
        selectable=False,
        role=role,
        version=version,
        hf_revision=hf_revision,
        dataset_sha256=dataset_sha256,
        hyperparams=hyperparams or {},
        training=training or {},
        artifacts=artifacts or {},
        scorecard=None,
    )


def register_candidates(
    registry_dir: str | Path,
    candidates: Iterable[ModelCandidate] = (),
    *,
    include_gemini_reference: bool = True,
) -> list[Path]:
    """
    Registra todos os candidatos fornecidos no `ModelRegistry` de forma idempotente.

    Quando `include_gemini_reference=True`, também registra `gemini-4-hydrogen-pgv`.
    """
    registry = ModelRegistry(registry_dir)
    written_paths: list[Path] = []

    for candidate in candidates:
        written_paths.append(registry.upsert(candidate))

    if include_gemini_reference:
        written_paths.append(registry.upsert(build_gemini_reference_candidate()))

    return written_paths


def _load_candidates_from_json(json_path: Path) -> list[ModelCandidate]:
    """Carrega uma lista de payloads JSON e valida cada item como `ModelCandidate`."""
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"Arquivo {json_path} deve conter uma lista JSON de candidatos")
    return [ModelCandidate.model_validate(item) for item in raw]


def _build_arg_parser() -> argparse.ArgumentParser:
    """Cria o parser de CLI para registro offline de candidatos da F3."""
    parser = argparse.ArgumentParser(
        description="Registra finalistas fine-tuned, não finalistas e referência Gemini no ModelRegistry."
    )
    parser.add_argument(
        "--registry-dir",
        type=Path,
        default=DEFAULT_REGISTRY_DIR,
        help="Diretório de saída do registro (padrão: weights/llm/registry).",
    )
    parser.add_argument(
        "--candidates-json",
        type=Path,
        default=None,
        help="Arquivo JSON opcional contendo lista de candidatos validáveis por ModelCandidate.",
    )
    parser.add_argument(
        "--no-gemini-reference",
        action="store_true",
        help="Se informado, não registra automaticamente `gemini-4-hydrogen-pgv`.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada CLI: `python -m finetuning.register_candidates`."""
    args = _build_arg_parser().parse_args(argv)
    candidates = (
        _load_candidates_from_json(args.candidates_json)
        if args.candidates_json is not None
        else []
    )
    written = register_candidates(
        registry_dir=args.registry_dir,
        candidates=candidates,
        include_gemini_reference=not args.no_gemini_reference,
    )
    for path in written:
        print(f"[ModelRegistry] Registrado: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
