"""
==================================================================================================
MÓDULO: finetuning/colab_sync.py — Guardrails e Sincronização do Ambiente Colab (F3, 3.5a)
==================================================================================================
Objetivo:
    Centralizar as travas fail-closed de governança (LGPD/RIPD), paridade numérica/runtime e
    sincronização atômica de artefatos entre a VM efêmera do Google Colab (`/content/`), o backup
    no Google Drive da conta e o repositório privado no Hugging Face Hub.

Regras:
    - ADR-001 Adendo 2: `compute_dtype="float32"`, `allow_tf32=False` e versões idênticas das
      bibliotecas críticas (`torch`, `transformers`, `peft`, `trl`, `bitsandbytes`).
    - Fail-closed sem aprovação do dataset F2 (`pii_gate_passed=True`, `dpo_audit_status="approved"`,
      `dataset_sha256` idêntico ao `test_sha256` congelado em `hpo_config.yaml`).
    - SQLite do Optuna sempre em `/content/` (nunca aberto diretamente sobre `/content/drive`).
    - LGPD/RIPD: `colab_ai_features_disabled=True` obrigatório quando `kind="colab"`.
    - Segurança: `HF_TOKEN` lido exclusivamente de variável de ambiente e nunca exposto em logs,
      exceções ou arquivos JSON.
    - Adapters do estágio 2: `sync-artifacts --adapters-dir` copia para `<backup>/adapters/` apenas
      os arquivos do adapter (lista de permissão); `restore-study` não os restaura.
==================================================================================================
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import logging
import os
import posixpath
import shutil
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Final, Literal

from finetuning.config import HPOConfig, TrainingEnvironmentRecord, load_hpo_config

logger = logging.getLogger(__name__)

APPROVED_DPO_STATUSES: Final[frozenset[str]] = frozenset({"approved"})
CRITICAL_TRAINING_LIBS: Final[tuple[str, ...]] = (
    "torch",
    "transformers",
    "peft",
    "trl",
    "bitsandbytes",
)
SYNCABLE_EXTENSIONS: Final[frozenset[str]] = frozenset({".db", ".json", ".csv"})
DRIVE_MOUNT_PREFIX: Final[str] = "/content/drive"
FORBIDDEN_DATASET_FILES: Final[frozenset[str]] = frozenset({"test.jsonl"})

# Backup dos adapters do estágio 2 (para exportar o vencedor): lista de PERMISSÃO por nome de arquivo,
# então checkpoints intermediários, `optimizer.pt`, `scheduler.pt`, `trainer_state.json`, datasets e
# qualquer outro arquivo nunca são copiados. Os tokenizers são pequenos e cabem no Drive.
ADAPTER_BACKUP_SUBDIR: Final[str] = "adapters"
ADAPTER_REQUIRED_FILES: Final[frozenset[str]] = frozenset({"adapter_config.json", "adapter_model.safetensors"})
ADAPTER_TOKENIZER_FILES: Final[frozenset[str]] = frozenset(
    {
        "tokenizer.json",
        "tokenizer_config.json",
        "special_tokens_map.json",
        "tokenizer.model",
        "vocab.json",
        "merges.txt",
        "added_tokens.json",
        "chat_template.jinja",
        "chat_template.json",
    }
)
ADAPTER_SYNCABLE_FILES: Final[frozenset[str]] = ADAPTER_REQUIRED_FILES | ADAPTER_TOKENIZER_FILES
MAX_TOKENIZER_FILE_BYTES: Final[int] = 64 * 1024 * 1024
ADAPTER_SUBDIR_IN_RUN: Final[str] = "adapter"


def validate_dataset_approval(
    approval_manifest: Mapping[str, Any],
    hpo_cfg: HPOConfig,
) -> None:
    """Valida fail-closed a aprovação do dataset F2 antes de qualquer upload ou treino no Colab."""
    if not isinstance(approval_manifest, Mapping):
        raise ValueError("approval_manifest deve ser um mapeamento válido")

    approval_cfg = hpo_cfg.dataset_approval

    if approval_cfg.require_pii_gate_passed and approval_manifest.get("pii_gate_passed") is not True:
        raise ValueError("Bloqueio fail-closed: pii_gate_passed deve ser True")

    raw_dpo_status = approval_manifest.get("dpo_audit_status")
    normalized_dpo_status = (
        raw_dpo_status.strip().lower() if isinstance(raw_dpo_status, str) else ""
    )
    if approval_cfg.require_dpo_audit_approved and normalized_dpo_status not in APPROVED_DPO_STATUSES:
        raise ValueError(
            "Bloqueio fail-closed: dpo_audit_status deve estar aprovado ('approved')"
        )

    raw_sha = approval_manifest.get("dataset_sha256")
    normalized_sha = raw_sha.strip().lower() if isinstance(raw_sha, str) else ""
    expected_sha = approval_cfg.test_sha256.strip().lower()
    if not normalized_sha or normalized_sha != expected_sha:
        raise ValueError(
            "Bloqueio fail-closed: dataset_sha256 divergente do hash congelado em hpo_config.yaml"
        )


def validate_runtime_versions(
    expected: Mapping[str, str],
    current: Mapping[str, str],
) -> None:
    """Garante paridade exata das versões de bibliotecas críticas entre ambientes de treino."""
    mismatches: list[str] = []

    for lib_name, expected_version in expected.items():
        current_version = current.get(lib_name)
        if current_version is None:
            mismatches.append(f"{lib_name}: ausente (esperado {expected_version})")
            continue
        if str(current_version).strip() != str(expected_version).strip():
            mismatches.append(
                f"{lib_name}: atual={current_version} != esperado={expected_version}"
            )

    if mismatches:
        details = "; ".join(mismatches)
        raise ValueError(f"Divergência nas versões de bibliotecas de treino: {details}")


def collect_runtime_versions(
    libs: tuple[str, ...] = CRITICAL_TRAINING_LIBS,
) -> dict[str, str]:
    """Coleta as versões instaladas das bibliotecas críticas no ambiente Python atual."""
    versions: dict[str, str] = {}
    for lib_name in libs:
        try:
            versions[lib_name] = importlib.metadata.version(lib_name)
        except importlib.metadata.PackageNotFoundError:
            continue
    return versions


def compute_file_sha256(file_path: str | Path) -> str:
    """Calcula o SHA-256 hexadecimal de um arquivo em streaming."""
    target = Path(file_path)
    if not target.is_file():
        raise FileNotFoundError(f"Arquivo não encontrado para cálculo de SHA-256: {target}")

    digest = hashlib.sha256()
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_requirements_hash(
    requirements_path: str | Path,
    expected_sha256: str,
) -> str:
    """Valida o hash SHA-256 de `requirements-training.txt` contra o esperado."""
    actual_sha256 = compute_file_sha256(requirements_path)
    if actual_sha256.lower() != expected_sha256.strip().lower():
        raise ValueError(
            "Hash de requirements-training.txt divergente: "
            f"atual={actual_sha256} != esperado={expected_sha256}"
        )
    return actual_sha256


def _extract_sqlite_fs_path(db_path: str | Path) -> str:
    """Normaliza um caminho de arquivo ou URL `sqlite:///` para comparação POSIX."""
    raw = str(db_path).strip()
    if raw.lower().startswith("sqlite:///"):
        raw = raw[len("sqlite:///") :]
    elif raw.lower().startswith("sqlite://"):
        raw = raw[len("sqlite://") :]

    posix_raw = raw.replace("\\", "/")
    return posixpath.normpath(posix_raw)


def assert_sqlite_not_on_drive(db_path: str | Path) -> None:
    """Proíbe abrir o banco SQLite do Optuna diretamente sobre `/content/drive`."""
    normalized = _extract_sqlite_fs_path(db_path).lower()
    if normalized == DRIVE_MOUNT_PREFIX or normalized.startswith(f"{DRIVE_MOUNT_PREFIX}/"):
        raise ValueError(
            "SQLite do Optuna não pode residir diretamente sobre /content/drive; "
            "mantenha o arquivo em /content/ e sincronize ao fim de cada trial."
        )


def _atomic_copy_file(src_path: Path, dst_path: Path) -> None:
    """Copia um arquivo de forma atômica usando arquivo temporário no destino + `os.replace`."""
    tmp_path = dst_path.parent / f".{dst_path.name}.{os.getpid()}.tmp"
    try:
        with src_path.open("rb") as src_handle, tmp_path.open("wb") as dst_handle:
            shutil.copyfileobj(src_handle, dst_handle)
            dst_handle.flush()
            os.fsync(dst_handle.fileno())
        os.replace(tmp_path, dst_path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def sync_study_artifacts(
    local_dir: str | Path,
    backup_dir: str | Path,
) -> list[Path]:
    """Sincroniza de forma atômica e idempotente `optuna.db`, JSONs e CSVs para `backup_dir`."""
    source_root = Path(local_dir)
    target_root = Path(backup_dir)

    if not source_root.is_dir():
        raise FileNotFoundError(f"Diretório local de artefatos não encontrado: {source_root}")

    target_root.mkdir(parents=True, exist_ok=True)
    synced_files: list[Path] = []

    for candidate in sorted(source_root.iterdir()):
        if not candidate.is_file():
            continue
        if candidate.name.endswith(".tmp"):
            continue
        if candidate.suffix.lower() not in SYNCABLE_EXTENSIONS:
            continue

        destination = target_root / candidate.name
        _atomic_copy_file(candidate, destination)
        synced_files.append(destination)

    return synced_files


def _is_adapter_file_syncable(file_path: Path) -> bool:
    """Aceita só arquivos regulares da lista de permissão (tokenizers com limite de tamanho)."""
    if file_path.is_symlink() or not file_path.is_file():
        return False
    if file_path.name in ADAPTER_REQUIRED_FILES:
        return True
    return file_path.name in ADAPTER_TOKENIZER_FILES and file_path.stat().st_size <= MAX_TOKENIZER_FILE_BYTES


def _copy_file_if_changed(src_path: Path, dst_path: Path) -> None:
    """Copia atomicamente, pulando o arquivo quando o destino já tem o mesmo conteúdo (idempotência)."""
    if dst_path.is_file() and compute_file_sha256(src_path) == compute_file_sha256(dst_path):
        return
    _atomic_copy_file(src_path, dst_path)


def sync_adapter_artifacts(
    adapters_dir: str | Path,
    backup_dir: str | Path,
) -> list[Path]:
    """
    Copia os adapters do estágio 2 para `<backup_dir>/adapters/<run_id>/` de forma atômica e idempotente.

    Cada subpasta de `adapters_dir` é um run; o adapter fica em `<run>/adapter/` (layout de
    `train_once`) ou direto em `<run>/`. Só os arquivos da lista de permissão são copiados
    (`adapter_config.json`, `adapter_model.safetensors` e tokenizers pequenos): checkpoints
    intermediários, `optimizer.pt` e dados de treino nunca saem da VM. Runs sem os dois arquivos
    obrigatórios (adapter incompleto) são ignorados com aviso, para não exportar lixo.
    """
    source_root = Path(adapters_dir)
    if not source_root.is_dir():
        raise FileNotFoundError(f"Diretório local de adapters não encontrado: {source_root}")

    target_root = Path(backup_dir) / ADAPTER_BACKUP_SUBDIR
    synced_files: list[Path] = []

    for run_dir in sorted(source_root.iterdir()):
        if run_dir.is_symlink() or not run_dir.is_dir():
            continue
        adapter_dir = run_dir / ADAPTER_SUBDIR_IN_RUN
        if not adapter_dir.is_dir():
            adapter_dir = run_dir

        files = [candidate for candidate in sorted(adapter_dir.iterdir()) if _is_adapter_file_syncable(candidate)]
        if not ADAPTER_REQUIRED_FILES <= {candidate.name for candidate in files}:
            logger.warning("Adapter incompleto ignorado na sincronização: %s", run_dir.name)
            continue

        destination_dir = target_root / run_dir.name
        destination_dir.mkdir(parents=True, exist_ok=True)
        for source_file in files:
            destination = destination_dir / source_file.name
            _copy_file_if_changed(source_file, destination)
            synced_files.append(destination)

    return synced_files


def build_training_environment_record(
    kind: Literal["local", "colab", "kaggle"],
    gpu_name: str,
    cuda: str,
    driver: str,
    compute_dtype: Literal["float32"] = "float32",
    colab_ai_features_disabled: bool | None = None,
) -> TrainingEnvironmentRecord:
    """Constrói `TrainingEnvironmentRecord` exigindo recursos de IA desligados no Colab (LGPD)."""
    if kind == "colab" and colab_ai_features_disabled is not True:
        raise ValueError(
            "LGPD/RIPD: em kind='colab', colab_ai_features_disabled=True é obrigatório"
        )

    return TrainingEnvironmentRecord(
        kind=kind,
        gpu_name=gpu_name,
        cuda=cuda,
        driver=driver,
        compute_dtype=compute_dtype,
        colab_ai_features_disabled=colab_ai_features_disabled,
    )


def _require_hf_token() -> str:
    """Obtém `HF_TOKEN` exclusivamente da variável de ambiente, sem nunca logá-lo."""
    token = os.environ.get("HF_TOKEN", "").strip()
    if not token:
        raise ValueError(
            "Variável de ambiente HF_TOKEN ausente. Configure via Colab Secrets ou ambiente local."
        )
    return token


def _assert_no_forbidden_dataset_files(dataset_dir: Path) -> None:
    """Garante que o split congelado `test.jsonl` nunca exista no diretório baixado no Colab."""
    for forbidden_name in FORBIDDEN_DATASET_FILES:
        matches = list(dataset_dir.rglob(forbidden_name))
        if matches:
            raise ValueError(
                f"Violação de governança: arquivo proibido encontrado no dataset ({forbidden_name})"
            )


def pull_dataset_from_hf(
    repo_id: str,
    local_dir: str | Path,
    hpo_cfg: HPOConfig,
    revision: str | None = None,
) -> Path:
    """Baixa o dataset privado da F2 do HF Hub e valida fail-closed o `approval_manifest.json`."""
    from huggingface_hub import snapshot_download

    token = _require_hf_token()
    target_dir = Path(local_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    snapshot_download(
        repo_id=repo_id,
        repo_type="dataset",
        local_dir=str(target_dir),
        revision=revision,
        token=token,
        ignore_patterns=["*test.jsonl"],
    )

    _assert_no_forbidden_dataset_files(target_dir)

    manifest_path = target_dir / "approval_manifest.json"
    if not manifest_path.is_file():
        raise ValueError(
            f"Bloqueio fail-closed: approval_manifest.json ausente em {target_dir}"
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    validate_dataset_approval(manifest, hpo_cfg)
    return target_dir


def push_artifacts_to_hf(
    repo_id: str,
    local_dir: str | Path,
    path_in_repo: str,
    commit_message: str = "chore(f3): sync training artifacts",
) -> str:
    """Envia artefatos de estudo/adapters para o repositório privado de artefatos no HF Hub."""
    from huggingface_hub import HfApi

    token = _require_hf_token()
    source_dir = Path(local_dir)
    if not source_dir.is_dir():
        raise FileNotFoundError(f"Diretório de artefatos não encontrado: {source_dir}")

    api = HfApi(token=token)
    commit_info = api.upload_folder(
        repo_id=repo_id,
        repo_type="model",
        folder_path=str(source_dir),
        path_in_repo=path_in_repo,
        commit_message=commit_message,
        ignore_patterns=["*.tmp", "__pycache__/*", "*.pyc"],
    )
    return str(getattr(commit_info, "oid", "uploaded"))


def restore_study_from_backup(
    local_dir: str | Path,
    backup_dir: str | Path | None = None,
    hf_repo_id: str | None = None,
    path_in_repo: str | None = None,
) -> Path:
    """Restaura `optuna.db` e JSONs para `/content/` a partir do Drive local ou HF privado."""
    target_dir = Path(local_dir)
    assert_sqlite_not_on_drive(target_dir / "optuna.db")
    target_dir.mkdir(parents=True, exist_ok=True)

    if backup_dir is not None and Path(backup_dir).is_dir():
        sync_study_artifacts(backup_dir, target_dir)
        return target_dir

    if hf_repo_id and path_in_repo:
        from huggingface_hub import snapshot_download

        token = _require_hf_token()
        staging_dir = target_dir / "_hf_restore"
        staging_dir.mkdir(parents=True, exist_ok=True)
        try:
            snapshot_download(
                repo_id=hf_repo_id,
                repo_type="model",
                local_dir=str(staging_dir),
                allow_patterns=[f"{path_in_repo.rstrip('/')}/*"],
                token=token,
            )
            restored_sub = staging_dir / path_in_repo
            if restored_sub.is_dir():
                sync_study_artifacts(restored_sub, target_dir)
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)

    return target_dir


def make_trial_sync_callback(
    local_dir: str | Path,
    backup_dir: str | Path,
    hf_repo_id: str | None = None,
    path_in_repo: str | None = None,
) -> Callable[[Any, Any], None]:
    """Cria callback Optuna para sincronizar `optuna.db` e JSONs ao final de cada trial."""
    local_path = Path(local_dir)
    backup_path = Path(backup_dir)
    assert_sqlite_not_on_drive(local_path / "optuna.db")

    def _on_trial_complete(study: Any, trial: Any) -> None:
        sync_study_artifacts(local_path, backup_path)
        if hf_repo_id and path_in_repo:
            trial_number = getattr(trial, "number", "unknown")
            study_name = getattr(study, "study_name", "study")
            push_artifacts_to_hf(
                repo_id=hf_repo_id,
                local_dir=local_path,
                path_in_repo=path_in_repo,
                commit_message=f"chore(f3): sync {study_name} trial {trial_number}",
            )

    return _on_trial_complete


def _configure_fp32_cuda_guard() -> tuple[str, str, str]:
    """Desliga TF32 no PyTorch e retorna `(gpu_name, cuda_version, driver_version)`."""
    import torch

    if not torch.cuda.is_available():
        return ("CPU", "none", "none")

    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    gpu_name = torch.cuda.get_device_name(0)
    cuda_version = str(torch.version.cuda or "unknown")
    driver_version = "unknown"
    try:
        import subprocess

        output = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            text=True,
            timeout=10,
        ).strip()
        if output:
            driver_version = output.splitlines()[0].strip()
    except Exception:
        driver_version = "unknown"

    return (gpu_name, cuda_version, driver_version)


def _cli_verify_env(args: argparse.Namespace) -> None:
    """Subcomando CLI: valida GPU, desliga TF32, checa versões/hash e grava ambiente JSON."""
    gpu_name, cuda_ver, driver_ver = _configure_fp32_cuda_guard()
    if args.require_gpu_substring and args.require_gpu_substring.lower() not in gpu_name.lower():
        raise ValueError(
            f"GPU incompatível: detectada '{gpu_name}', esperado conter '{args.require_gpu_substring}'"
        )

    current_versions = collect_runtime_versions()
    if args.expected_versions_json:
        expected_versions = json.loads(Path(args.expected_versions_json).read_text(encoding="utf-8"))
        validate_runtime_versions(expected_versions, current_versions)

    req_sha = None
    if args.requirements_path:
        req_sha = compute_file_sha256(args.requirements_path)
        if args.expected_requirements_sha256:
            validate_requirements_hash(args.requirements_path, args.expected_requirements_sha256)

    record = build_training_environment_record(
        kind=args.kind,
        gpu_name=gpu_name,
        cuda=cuda_ver,
        driver=driver_ver,
        compute_dtype="float32",
        colab_ai_features_disabled=args.colab_ai_features_disabled,
    )

    payload = {
        "training_environment": record.model_dump(),
        "runtime_versions": current_versions,
        "requirements_training_sha256": req_sha,
    }
    if args.output_json:
        out_path = Path(args.output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(payload, indent=2))


def pull_dataset_from_drive(
    drive_dir: str | Path,
    local_dir: str | Path,
    hpo_cfg: HPOConfig,
) -> Path:
    """Copia o dataset F2 aprovado de uma pasta do Google Drive para o disco local (fail-closed)."""
    source = Path(drive_dir)
    if not source.is_dir():
        raise FileNotFoundError(
            f"Pasta do dataset não encontrada no Google Drive: {source}. "
            "Faça upload de colab_drive_bundle/ para essa pasta no Drive."
        )
    if (source / "test.jsonl").exists():
        raise ValueError(
            "Bloqueio fail-closed: test.jsonl nunca pode estar na pasta do Google Drive do Colab."
        )

    manifest_path = source / "approval_manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"approval_manifest.json ausente em {source}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    validate_dataset_approval(manifest, hpo_cfg)

    target = Path(local_dir)
    target.mkdir(parents=True, exist_ok=True)
    for filename in ("train.jsonl", "val.jsonl", "data_quality_report.json", "approval_manifest.json"):
        src_file = source / filename
        if not src_file.is_file():
            raise FileNotFoundError(f"Arquivo obrigatório ausente no Drive: {src_file}")
        shutil.copy2(src_file, target / filename)

    return target


def _cli_pull_dataset(args: argparse.Namespace) -> None:
    """Subcomando CLI: baixa dataset privado do HF Hub e valida aprovação fail-closed."""
    hpo_cfg = load_hpo_config(args.hpo_config)
    target = pull_dataset_from_hf(
        repo_id=args.repo_id,
        local_dir=args.local_dir,
        hpo_cfg=hpo_cfg,
        revision=args.revision,
    )
    print(f"Dataset F2 validado e baixado em: {target}")


def _cli_pull_dataset_drive(args: argparse.Namespace) -> None:
    """Subcomando CLI: copia dataset F2 do Google Drive e valida aprovação fail-closed."""
    hpo_cfg = load_hpo_config(args.hpo_config)
    target = pull_dataset_from_drive(
        drive_dir=args.drive_dir,
        local_dir=args.local_dir,
        hpo_cfg=hpo_cfg,
    )
    print(f"Dataset F2 validado e copiado do Drive para: {target}")


def _cli_restore_study(args: argparse.Namespace) -> None:
    """Subcomando CLI: restaura estudo Optuna para `/content/` (nunca sobre Drive)."""
    target = restore_study_from_backup(
        local_dir=args.local_dir,
        backup_dir=args.backup_dir,
        hf_repo_id=args.hf_repo_id,
        path_in_repo=args.path_in_repo,
    )
    print(f"Estudo restaurado em: {target}")


def _cli_sync_artifacts(args: argparse.Namespace) -> None:
    """Subcomando CLI: sincroniza artefatos locais para Drive local e HF privado."""
    assert_sqlite_not_on_drive(Path(args.local_dir) / "optuna.db")
    synced = sync_study_artifacts(args.local_dir, args.backup_dir)
    print(f"Arquivos sincronizados no Drive ({len(synced)}): {[p.name for p in synced]}")

    if args.adapters_dir:
        adapter_files = sync_adapter_artifacts(args.adapters_dir, args.backup_dir)
        adapter_runs = sorted({path.parent.name for path in adapter_files})
        print(f"Adapters sincronizados no Drive ({len(adapter_runs)} runs): {adapter_runs}")

    if args.hf_repo_id and args.path_in_repo:
        oid = push_artifacts_to_hf(
            repo_id=args.hf_repo_id,
            local_dir=args.local_dir,
            path_in_repo=args.path_in_repo,
            commit_message=args.commit_message,
        )
        print(f"Artefatos sincronizados no HF Hub ({args.hf_repo_id}/{args.path_in_repo}): {oid}")


def _build_parser() -> argparse.ArgumentParser:
    """Constrói o parser CLI para orquestração pelo notebook fino do Colab."""
    parser = argparse.ArgumentParser(
        prog="python -m finetuning.colab_sync",
        description="Guardrails e sincronização do ambiente de treino Colab (F3).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_verify = sub.add_parser("verify-env", help="Valida GPU, TF32=False, versões e LGPD")
    p_verify.add_argument("--kind", choices=("local", "colab", "kaggle"), default="colab")
    p_verify.add_argument("--colab-ai-features-disabled", action="store_true")
    p_verify.add_argument("--require-gpu-substring", default=None)
    p_verify.add_argument("--expected-versions-json", default=None)
    p_verify.add_argument("--requirements-path", default="requirements-training.txt")
    p_verify.add_argument("--expected-requirements-sha256", default=None)
    p_verify.add_argument("--output-json", default=None)
    p_verify.set_defaults(func=_cli_verify_env)

    p_pull = sub.add_parser("pull-dataset", help="Baixa e valida dataset F2 privado no HF")
    p_pull.add_argument("--repo-id", required=True)
    p_pull.add_argument("--local-dir", required=True)
    p_pull.add_argument("--hpo-config", default="finetuning/config/hpo_config.yaml")
    p_pull.add_argument("--revision", default=None)
    p_pull.set_defaults(func=_cli_pull_dataset)

    p_pull_drive = sub.add_parser(
        "pull-dataset-drive", help="Copia e valida dataset F2 a partir do Google Drive"
    )
    p_pull_drive.add_argument("--drive-dir", required=True)
    p_pull_drive.add_argument("--local-dir", required=True)
    p_pull_drive.add_argument("--hpo-config", default="finetuning/config/hpo_config.yaml")
    p_pull_drive.set_defaults(func=_cli_pull_dataset_drive)

    p_restore = sub.add_parser("restore-study", help="Restaura estudo Optuna para disco local")
    p_restore.add_argument("--local-dir", required=True)
    p_restore.add_argument("--backup-dir", default=None)
    p_restore.add_argument("--hf-repo-id", default=None)
    p_restore.add_argument("--path-in-repo", default=None)
    p_restore.set_defaults(func=_cli_restore_study)

    p_sync = sub.add_parser("sync-artifacts", help="Sincroniza artefatos para Drive e HF")
    p_sync.add_argument("--local-dir", required=True)
    p_sync.add_argument("--backup-dir", required=True)
    p_sync.add_argument("--hf-repo-id", default=None)
    p_sync.add_argument("--path-in-repo", default=None)
    p_sync.add_argument(
        "--adapters-dir",
        default=None,
        help="Pasta com os adapters do estágio 2 (<run>/adapter/); copia só os arquivos do adapter "
        "para <backup-dir>/adapters/.",
    )
    p_sync.add_argument("--commit-message", default="chore(f3): sync colab training artifacts")
    p_sync.set_defaults(func=_cli_sync_artifacts)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada CLI de `finetuning.colab_sync`."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
