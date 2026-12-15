"""
==================================================================================================
TESTES (TDD R2): Sincronização e Guardrails do Ambiente Colab (F3, 3.5a, ADR-001 Adendo 2)
==================================================================================================
Objetivo:
    Validar em TDD as travas fail-closed de `finetuning.colab_sync`:
    1. `validate_dataset_approval`: bloqueia sem `pii_gate_passed=True`, sem `dpo_audit_status`
       aprovado ou com `dataset_sha256` divergente do `hpo_config.yaml`.
    2. `validate_runtime_versions`: bloqueia divergência em `torch`, `transformers`, `peft`,
       `trl` ou `bitsandbytes`.
    3. `assert_sqlite_not_on_drive`: proíbe abrir SQLite sobre `/content/drive`.
    4. `sync_study_artifacts`: cópia atômica e idempotente de `optuna.db` + JSONs.
    5. `build_training_environment_record`: exige `colab_ai_features_disabled=True` para `kind="colab"`.
==================================================================================================
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from finetuning.config import TrainingEnvironmentRecord, load_hpo_config

BACKEND_ROOT = Path(__file__).resolve().parents[2]
HPO_YAML = BACKEND_ROOT / "finetuning" / "config" / "hpo_config.yaml"


def test_validate_dataset_approval_passes_when_all_gates_are_valid() -> None:
    """Manifesto aprovado na F2 com hash idêntico ao congelado no `hpo_config.yaml` passa."""
    from finetuning import colab_sync

    hpo_cfg = load_hpo_config(HPO_YAML)
    manifest = {
        "pii_gate_passed": True,
        "dpo_audit_status": "approved",
        "dataset_sha256": hpo_cfg.dataset_approval.test_sha256,
    }
    colab_sync.validate_dataset_approval(manifest, hpo_cfg)


@pytest.mark.parametrize(
    "override",
    [
        {"pii_gate_passed": False},
        {"pii_gate_passed": None},
        {"dpo_audit_status": "pending"},
        {"dpo_audit_status": "rejected"},
        {"dpo_audit_status": None},
        {"dataset_sha256": "0" * 64},
        {"dataset_sha256": ""},
    ],
)
def test_validate_dataset_approval_is_fail_closed(override: dict[str, Any]) -> None:
    """Qualquer falha em PII gate, auditoria DPO ou hash do dataset bloqueia o upload ao Colab."""
    from finetuning import colab_sync

    hpo_cfg = load_hpo_config(HPO_YAML)
    manifest: dict[str, Any] = {
        "pii_gate_passed": True,
        "dpo_audit_status": "approved",
        "dataset_sha256": hpo_cfg.dataset_approval.test_sha256,
    }
    manifest.update(override)

    with pytest.raises(ValueError):
        colab_sync.validate_dataset_approval(manifest, hpo_cfg)


def test_validate_runtime_versions_detects_any_critical_library_divergence() -> None:
    """Divergência em qualquer biblioteca crítica de treino invalida paridade entre ambientes."""
    from finetuning import colab_sync

    expected = {
        "torch": "2.6.0",
        "transformers": "4.51.0",
        "peft": "0.15.0",
        "trl": "0.16.0",
        "bitsandbytes": "0.45.0",
    }
    colab_sync.validate_runtime_versions(expected, dict(expected))

    for lib in ("torch", "transformers", "peft", "trl", "bitsandbytes"):
        divergent = dict(expected)
        divergent[lib] = "9.9.9"
        with pytest.raises(ValueError):
            colab_sync.validate_runtime_versions(expected, divergent)

    missing = dict(expected)
    del missing["peft"]
    with pytest.raises(ValueError):
        colab_sync.validate_runtime_versions(expected, missing)


def test_assert_sqlite_not_on_drive_blocks_drive_paths() -> None:
    """SQLite do Optuna nunca pode residir diretamente sobre `/content/drive`."""
    from finetuning import colab_sync

    colab_sync.assert_sqlite_not_on_drive("/content/work/optuna.db")

    with pytest.raises(ValueError):
        colab_sync.assert_sqlite_not_on_drive("/content/drive/MyDrive/healthai/optuna.db")

    with pytest.raises(ValueError):
        colab_sync.assert_sqlite_not_on_drive("sqlite:////content/drive/MyDrive/healthai/optuna.db")


def test_sync_study_artifacts_is_atomic_and_idempotent(tmp_path: Path) -> None:
    """Sincroniza `optuna.db` e JSONs de forma atômica e idempotente, sem sobras `.tmp`."""
    from finetuning import colab_sync

    local_dir = tmp_path / "local"
    backup_dir = tmp_path / "backup"
    local_dir.mkdir()

    (local_dir / "optuna.db").write_bytes(b"SQLITE_FAKE_BINARY_CONTENT")
    (local_dir / "best_params.json").write_text('{"lora_r": 16}\n', encoding="utf-8")
    (local_dir / "stage2_comparison.json").write_text('{"winner": "t1"}\n', encoding="utf-8")

    colab_sync.sync_study_artifacts(local_dir, backup_dir)
    first_db = (backup_dir / "optuna.db").read_bytes()
    first_json = (backup_dir / "best_params.json").read_text(encoding="utf-8")

    colab_sync.sync_study_artifacts(local_dir, backup_dir)

    assert (backup_dir / "optuna.db").read_bytes() == first_db
    assert (backup_dir / "best_params.json").read_text(encoding="utf-8") == first_json
    assert (backup_dir / "stage2_comparison.json").exists()
    assert not list(backup_dir.glob("*.tmp"))


def test_build_training_environment_record_requires_colab_ai_features_disabled() -> None:
    """LGPD (F3 regra 7): em `kind='colab'`, `colab_ai_features_disabled=True` é obrigatório."""
    from finetuning import colab_sync

    with pytest.raises(ValueError):
        colab_sync.build_training_environment_record(
            kind="colab",
            gpu_name="NVIDIA L4",
            cuda="12.4",
            driver="550.54",
            colab_ai_features_disabled=False,
        )

    with pytest.raises(ValueError):
        colab_sync.build_training_environment_record(
            kind="colab",
            gpu_name="NVIDIA L4",
            cuda="12.4",
            driver="550.54",
            colab_ai_features_disabled=None,
        )

    colab_record = colab_sync.build_training_environment_record(
        kind="colab",
        gpu_name="NVIDIA L4",
        cuda="12.4",
        driver="550.54",
        colab_ai_features_disabled=True,
    )
    assert isinstance(colab_record, TrainingEnvironmentRecord)
    assert colab_record.kind == "colab"
    assert colab_record.compute_dtype == "float32"
    assert colab_record.colab_ai_features_disabled is True

    local_record = colab_sync.build_training_environment_record(
        kind="local",
        gpu_name="GTX 1660 SUPER",
        cuda="12.4",
        driver="550.54",
    )
    assert local_record.kind == "local"
    assert local_record.compute_dtype == "float32"
