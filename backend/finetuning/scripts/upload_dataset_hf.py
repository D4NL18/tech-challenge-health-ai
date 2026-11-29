"""
==================================================================================================
SCRIPT CLI: finetuning/scripts/upload_dataset_hf.py — Upload Fail-Closed do Dataset F2 ao HF
==================================================================================================
Objetivo:
    Validar fail-closed a aprovação do dataset anonimizado/sintético da F2, gerar
    `approval_manifest.json` com `dataset_sha256` e enviar APENAS `train.jsonl`, `val.jsonl`,
    `data_quality_report.json` e `approval_manifest.json` para o repositório privado
    `<user>/healthai-f3-dataset` no Hugging Face Hub.

Regras:
    - PROIBIDO incluir `test.jsonl` (split congelado, reservado exclusivamente à F10).
    - Fail-closed via `colab_sync.validate_dataset_approval`: exige `pii_gate_passed=True`,
      `dpo_audit_status="approved"` e `dataset_sha256` idêntico ao congelado em `hpo_config.yaml`.
    - `HF_TOKEN` lido exclusivamente de variável de ambiente; nunca logado nem gravado em disco.
==================================================================================================
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final

from finetuning.colab_sync import (
    FORBIDDEN_DATASET_FILES,
    compute_file_sha256,
    validate_dataset_approval,
)
from finetuning.config import load_hpo_config

ALLOWED_SPLITS: Final[tuple[str, ...]] = ("train.jsonl", "val.jsonl")


def _build_approval_manifest(
    processed_dir: Path,
    report_path: Path,
    *,
    pii_gate_passed: bool,
    dpo_audit_status: str,
) -> dict[str, Any]:
    """Monta `approval_manifest.json` conferindo splits permitidos e `test_sha256` do relatório."""
    if not report_path.is_file():
        raise FileNotFoundError(f"Relatório de qualidade da F2 ausente: {report_path}")

    report = json.loads(report_path.read_text(encoding="utf-8"))
    dataset_sha256 = str(report.get("test_sha256", "")).strip().lower()
    if not dataset_sha256:
        raise ValueError("data_quality_report.json não contém test_sha256 válido")

    split_hashes: dict[str, str] = {}
    for split_name in ALLOWED_SPLITS:
        split_file = processed_dir / split_name
        if not split_file.is_file():
            raise FileNotFoundError(f"Split obrigatório ausente: {split_file}")
        split_hashes[split_name] = compute_file_sha256(split_file)

    split_counts = report.get("split_counts", {})
    return {
        "pii_gate_passed": pii_gate_passed,
        "dpo_audit_status": dpo_audit_status.strip().lower(),
        "dataset_sha256": dataset_sha256,
        "included_files": [
            "train.jsonl",
            "val.jsonl",
            "data_quality_report.json",
            "approval_manifest.json",
        ],
        "excluded_files": sorted(FORBIDDEN_DATASET_FILES),
        "split_sha256": split_hashes,
        "split_counts": {
            "train": split_counts.get("train"),
            "val": split_counts.get("val"),
        },
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def _stage_upload_directory(
    staging_dir: Path,
    processed_dir: Path,
    report_path: Path,
    manifest: dict[str, Any],
) -> list[Path]:
    """Prepara diretório isolado apenas com arquivos permitidos, recusando `test.jsonl`."""
    staged: list[Path] = []
    for split_name in ALLOWED_SPLITS:
        if split_name in FORBIDDEN_DATASET_FILES:
            raise ValueError(f"Arquivo proibido no upload: {split_name}")
        src = processed_dir / split_name
        dst = staging_dir / split_name
        shutil.copy2(src, dst)
        staged.append(dst)

    dst_report = staging_dir / "data_quality_report.json"
    shutil.copy2(report_path, dst_report)
    staged.append(dst_report)

    dst_manifest = staging_dir / "approval_manifest.json"
    dst_manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    staged.append(dst_manifest)

    for forbidden in FORBIDDEN_DATASET_FILES:
        if (staging_dir / forbidden).exists():
            raise ValueError(f"Bloqueio de segurança: {forbidden} nunca pode ser enviado ao HF")

    return staged


def upload_dataset(
    *,
    repo_id: str,
    processed_dir: Path,
    report_path: Path,
    hpo_config_path: Path,
    pii_gate_passed: bool,
    dpo_audit_status: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Valida fail-closed e faz upload do dataset F2 (sem `test.jsonl`) ao HF privado."""
    hpo_cfg = load_hpo_config(hpo_config_path)
    manifest = _build_approval_manifest(
        processed_dir=processed_dir,
        report_path=report_path,
        pii_gate_passed=pii_gate_passed,
        dpo_audit_status=dpo_audit_status,
    )
    validate_dataset_approval(manifest, hpo_cfg)

    with tempfile.TemporaryDirectory(prefix="healthai_f3_ds_") as tmp_dir:
        staging_dir = Path(tmp_dir)
        staged_files = _stage_upload_directory(staging_dir, processed_dir, report_path, manifest)

        if dry_run:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "repo_id": repo_id,
                        "staged_files": [p.name for p in staged_files],
                        "manifest": manifest,
                    },
                    indent=2,
                )
            )
            return manifest

        token = os.environ.get("HF_TOKEN", "").strip()
        if not token:
            raise ValueError("Variável de ambiente HF_TOKEN ausente para upload ao Hugging Face.")

        from huggingface_hub import HfApi

        api = HfApi(token=token)
        api.create_repo(repo_id=repo_id, repo_type="dataset", private=True, exist_ok=True)
        api.upload_folder(
            repo_id=repo_id,
            repo_type="dataset",
            folder_path=str(staging_dir),
            commit_message="chore(f3): upload approved F2 train/val dataset (no test.jsonl)",
            ignore_patterns=["*test.jsonl", "*.tmp"],
        )
        print(f"Dataset F2 aprovado enviado com sucesso para HF privado: {repo_id}")

    return manifest


def _build_parser() -> argparse.ArgumentParser:
    """Constrói parser de argumentos do CLI de upload fail-closed."""
    parser = argparse.ArgumentParser(
        prog="python -m finetuning.scripts.upload_dataset_hf",
        description="Upload fail-closed do dataset F2 (train/val, sem test.jsonl) ao HF privado.",
    )
    parser.add_argument("--repo-id", required=True, help="Ex.: <user>/healthai-f3-dataset")
    parser.add_argument(
        "--processed-dir",
        type=Path,
        default=Path("data/finetuning/processed"),
    )
    parser.add_argument(
        "--report-path",
        type=Path,
        default=Path("data/finetuning/reports/data_quality_report.json"),
    )
    parser.add_argument(
        "--hpo-config",
        type=Path,
        default=Path("finetuning/config/hpo_config.yaml"),
    )
    parser.add_argument(
        "--pii-gate-passed",
        action="store_true",
        help="Confirmação explícita de aprovação no gate de PII da F2.",
    )
    parser.add_argument(
        "--dpo-audit-status",
        required=True,
        help="Status da auditoria DPO (deve ser 'approved' para liberar upload).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Valida fail-closed e gera manifesto sem fazer upload ao HF Hub.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada CLI."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    upload_dataset(
        repo_id=args.repo_id,
        processed_dir=args.processed_dir,
        report_path=args.report_path,
        hpo_config_path=args.hpo_config,
        pii_gate_passed=args.pii_gate_passed,
        dpo_audit_status=args.dpo_audit_status,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
