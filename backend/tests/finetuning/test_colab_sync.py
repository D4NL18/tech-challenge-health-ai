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


# ==================================================================================================
# Sincronização dos adapters do estágio 2 (hotfix T4)
# ==================================================================================================


def _make_run_with_adapter(adapters_dir: Path, run_id: str, *, with_weights: bool = True) -> Path:
    """Cria `<adapters_dir>/<run_id>/` no layout de `train_once` com adapter e lixo que NÃO pode sair."""
    run_dir = adapters_dir / run_id
    adapter_dir = run_dir / "adapter"
    adapter_dir.mkdir(parents=True)
    (adapter_dir / "adapter_config.json").write_text('{"r": 16}\n', encoding="utf-8")
    if with_weights:
        (adapter_dir / "adapter_model.safetensors").write_bytes(b"WEIGHTS-" + run_id.encode())
    (adapter_dir / "tokenizer_config.json").write_text("{}\n", encoding="utf-8")
    (adapter_dir / "training_args.bin").write_bytes(b"NOT-ALLOWED")
    (adapter_dir / "optimizer.pt").write_bytes(b"NOT-ALLOWED")
    checkpoint_dir = run_dir / "checkpoint-30"
    checkpoint_dir.mkdir()
    (checkpoint_dir / "adapter_model.safetensors").write_bytes(b"CHECKPOINT-NOT-ALLOWED")
    (checkpoint_dir / "optimizer.pt").write_bytes(b"NOT-ALLOWED")
    (run_dir / "train.jsonl").write_text("{}\n", encoding="utf-8")
    (run_dir / "test.jsonl").write_text("{}\n", encoding="utf-8")
    return run_dir


def test_sync_adapter_artifacts_copies_only_adapter_files(tmp_path: Path) -> None:
    """Só `adapter_config.json`, pesos e tokenizers pequenos vão para `<backup>/adapters/<run>/`."""
    from finetuning import colab_sync

    adapters_dir = tmp_path / "adapters"
    backup_dir = tmp_path / "drive"
    _make_run_with_adapter(adapters_dir, "cand-run-a")
    _make_run_with_adapter(adapters_dir, "cand-run-b")

    synced = colab_sync.sync_adapter_artifacts(adapters_dir, backup_dir)

    copied = sorted(path.relative_to(backup_dir).as_posix() for path in backup_dir.rglob("*") if path.is_file())
    assert copied == [
        f"adapters/{run}/{name}"
        for run in ("cand-run-a", "cand-run-b")
        for name in ("adapter_config.json", "adapter_model.safetensors", "tokenizer_config.json")
    ]
    assert len(synced) == 6
    assert (backup_dir / "adapters" / "cand-run-a" / "adapter_model.safetensors").read_bytes() == b"WEIGHTS-cand-run-a"
    assert not list(backup_dir.rglob("*test.jsonl")) and not list(backup_dir.rglob("optimizer.pt"))
    assert not list(backup_dir.rglob("checkpoint-*"))


def test_sync_adapter_artifacts_is_idempotent_atomic_and_picks_up_updates(tmp_path: Path) -> None:
    """Rodar de novo não duplica nem deixa `.tmp`; um adapter atualizado sobrescreve o backup."""
    from finetuning import colab_sync

    adapters_dir = tmp_path / "adapters"
    backup_dir = tmp_path / "drive"
    run_dir = _make_run_with_adapter(adapters_dir, "cand-run-a")

    first = colab_sync.sync_adapter_artifacts(adapters_dir, backup_dir)
    snapshot = {path: path.read_bytes() for path in first}
    second = colab_sync.sync_adapter_artifacts(adapters_dir, backup_dir)

    assert sorted(first) == sorted(second)
    assert {path: path.read_bytes() for path in second} == snapshot
    assert not list(backup_dir.rglob("*.tmp"))

    (run_dir / "adapter" / "adapter_model.safetensors").write_bytes(b"WEIGHTS-V2")
    colab_sync.sync_adapter_artifacts(adapters_dir, backup_dir)
    assert (backup_dir / "adapters" / "cand-run-a" / "adapter_model.safetensors").read_bytes() == b"WEIGHTS-V2"


def test_sync_adapter_artifacts_skips_incomplete_adapter_and_accepts_flat_layout(tmp_path: Path) -> None:
    """Run sem pesos é ignorado; adapter direto em `<run>/` (sem subpasta `adapter/`) também é aceito."""
    from finetuning import colab_sync

    adapters_dir = tmp_path / "adapters"
    backup_dir = tmp_path / "drive"
    _make_run_with_adapter(adapters_dir, "incomplete", with_weights=False)
    flat_run = adapters_dir / "flat-run"
    flat_run.mkdir()
    (flat_run / "adapter_config.json").write_text("{}\n", encoding="utf-8")
    (flat_run / "adapter_model.safetensors").write_bytes(b"FLAT")

    colab_sync.sync_adapter_artifacts(adapters_dir, backup_dir)

    assert not (backup_dir / "adapters" / "incomplete").exists()
    assert (backup_dir / "adapters" / "flat-run" / "adapter_model.safetensors").read_bytes() == b"FLAT"


def test_sync_adapter_artifacts_requires_existing_source_dir(tmp_path: Path) -> None:
    """Pasta de adapters ausente é erro explícito (o estágio 2 não gerou o que deveria exportar)."""
    from finetuning import colab_sync

    with pytest.raises(FileNotFoundError):
        colab_sync.sync_adapter_artifacts(tmp_path / "ausente", tmp_path / "drive")


def test_sync_artifacts_cli_copies_study_and_adapters_but_restore_ignores_adapters(tmp_path: Path) -> None:
    """`sync-artifacts --adapters-dir` leva estudo + adapters ao Drive; `restore-study` só restaura o estudo."""
    from finetuning import colab_sync

    local_dir = tmp_path / "work" / "hpo" / "cand"
    backup_dir = tmp_path / "drive" / "hpo" / "cand"
    adapters_dir = tmp_path / "repo" / "artifacts" / "adapters"
    local_dir.mkdir(parents=True)
    (local_dir / "optuna.db").write_bytes(b"DB")
    (local_dir / "stage2_comparison.json").write_text("{}\n", encoding="utf-8")
    _make_run_with_adapter(adapters_dir, "cand-run-a")

    colab_sync.main(
        [
            "sync-artifacts",
            "--local-dir", str(local_dir),
            "--backup-dir", str(backup_dir),
            "--adapters-dir", str(adapters_dir),
        ]
    )

    assert (backup_dir / "optuna.db").read_bytes() == b"DB"
    assert (backup_dir / "adapters" / "cand-run-a" / "adapter_config.json").is_file()

    restored_dir = tmp_path / "restored"
    colab_sync.main(["restore-study", "--local-dir", str(restored_dir), "--backup-dir", str(backup_dir)])
    assert (restored_dir / "optuna.db").read_bytes() == b"DB"
    assert not (restored_dir / "adapters").exists()


def test_colab_sync_source_never_references_test_split_for_adapters() -> None:
    """A lista de permissão dos adapters não inclui nenhum arquivo de dataset/`test.jsonl`."""
    from finetuning import colab_sync

    assert not any(name.endswith(".jsonl") for name in colab_sync.ADAPTER_SYNCABLE_FILES)
    assert "optimizer.pt" not in colab_sync.ADAPTER_SYNCABLE_FILES
