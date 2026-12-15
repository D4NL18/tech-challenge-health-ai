"""
==================================================================================================
MÓDULO: finetuning/merge_and_export.py — Merge fp16, Export GGUF, GCS e HF Hub (F3, 3.7)
==================================================================================================
Objetivo:
    Consolidar o pipeline de empacotamento e publicação imutável de modelos fine-tuned:
    1. `merge_adapter`: mescla adapter LoRA sobre o modelo base em `float16` (nunca em 4-bit).
    2. `convert_to_gguf`: converte o modelo mesclado para GGUF (`Q4_K_M`) usando `llama.cpp`.
    3. `verify_gguf_parity`: gate de paridade fp16 × GGUF no `val` antes do upload (Audit #20).
    4. `build_immutable_gguf_name` e `upload_to_gcs`: nome `<candidate_id>-<version>-<sha8>.gguf`
       com recusa explícita de sobrescrita no bucket (Audit #18).
    5. `render_model_card` e `push_to_hub`: model card completo (licença, hiperparâmetros,
       métricas do `val`, hashes de rastreabilidade) com bloqueio fail-closed contra segredos
       (`hf_`, `HF_TOKEN=`, Audit #21), tag de versão imutável e retorno do commit sha.

Regras:
    - Lazy imports para `torch`, `transformers`, `peft`, `huggingface_hub` e `google.cloud.storage`
      para permitir testes unitários em CPU/CI sem GPU e sem chamadas de rede.
    - `HF_TOKEN` é lido exclusivamente do ambiente (`os.environ["HF_TOKEN"]`) e nunca logado.
==================================================================================================
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Final

from app.assistant.llm.registry import QuantizationParity

SHA256_LENGTH: Final[int] = 64
SHA256_SHORT_LENGTH: Final[int] = 8
HEX_CHARS: Final[frozenset[str]] = frozenset("0123456789abcdef")
SAFE_TOKEN_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
DEFAULT_GGUF_QUANT: Final[str] = "Q4_K_M"
DEFAULT_PARITY_TOLERANCE_PCT: Final[float] = 5.0
HASH_CHUNK_BYTES: Final[int] = 65_536
FORBIDDEN_SECRET_LITERALS: Final[tuple[str, ...]] = ("hf_", "HF_TOKEN=")


def _validate_sha256(value: str, field_name: str = "sha256") -> str:
    """Valida hash SHA-256 hexadecimal completo de 64 caracteres."""
    cleaned = value.strip().lower()
    if len(cleaned) != SHA256_LENGTH or any(ch not in HEX_CHARS for ch in cleaned):
        raise ValueError(f"{field_name} inválido: esperado SHA-256 hexadecimal de 64 caracteres")
    return cleaned


def _validate_identifier(value: str, field_name: str) -> str:
    """Valida identificadores usados em nomes imutáveis de artefatos."""
    cleaned = value.strip()
    if not cleaned or not SAFE_TOKEN_PATTERN.match(cleaned) or ".." in cleaned:
        raise ValueError(f"{field_name} inválido para nome imutável de artefato: {value!r}")
    return cleaned


def _assert_no_secrets(text: str, context: str) -> None:
    """Fail-closed: recusa qualquer texto que contenha vestígios de `hf_` ou `HF_TOKEN=` (Audit #21)."""
    for forbidden in FORBIDDEN_SECRET_LITERALS:
        if forbidden in text:
            raise ValueError(
                f"Segredo detectado em {context}: padrão proibido ({forbidden!r}) não é permitido."
            )


def _format_license_notice(license_name: str) -> str:
    """Retorna aviso contratual exigido pela licença do modelo base (ex.: Llama, Gemma)."""
    lowered = license_name.strip().lower()
    if "llama" in lowered:
        return "Built with Llama — sujeito à Llama Community License."
    if "gemma" in lowered:
        return "Gemma Terms of Use — sujeito aos termos e política de uso proibido da Gemma."
    return f"Licença do modelo base: {license_name}."


def compute_file_sha256(file_path: str | Path) -> str:
    """Calcula o SHA-256 hexadecimal de um arquivo em streaming (chunks de 64 KiB)."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Arquivo não encontrado para cálculo de SHA-256: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def build_immutable_gguf_name(candidate_id: str, version: str, gguf_sha256: str) -> str:
    """Gera nome imutável `<candidate_id>-<version>-<sha8>.gguf` para o Cloud Storage (Audit #18)."""
    safe_candidate = _validate_identifier(candidate_id, "candidate_id")
    safe_version = _validate_identifier(version, "version")
    normalized_sha = _validate_sha256(gguf_sha256, "gguf_sha256")
    return f"{safe_candidate}-{safe_version}-{normalized_sha[:SHA256_SHORT_LENGTH]}.gguf"


def verify_gguf_parity(
    fp16_metrics: dict[str, float],
    gguf_metrics: dict[str, float],
    tolerance_pct: float = DEFAULT_PARITY_TOLERANCE_PCT,
    *,
    raise_on_failure: bool = False,
) -> QuantizationParity:
    """
    Avalia a paridade entre o modelo mesclado em fp16 e o GGUF quantizado no `val` (Audit #20).

    Para métricas de qualidade (maior é melhor, ex.: `pubmedqa_accuracy`, `format_compliance`),
    mede a queda relativa percentual `(fp16 - gguf) / |fp16| * 100`. Para métricas de perda
    (`*loss*`, menor é melhor), mede o aumento relativo percentual `(gguf - fp16) / |fp16| * 100`.
    """
    if tolerance_pct < 0.0:
        raise ValueError(f"tolerance_pct deve ser >= 0 (recebido: {tolerance_pct})")
    if not fp16_metrics:
        raise ValueError("fp16_metrics não pode estar vazio na verificação de paridade")

    metric_delta: dict[str, float] = {}
    for metric_name, fp16_val in fp16_metrics.items():
        if metric_name not in gguf_metrics:
            raise ValueError(f"Métrica {metric_name!r} ausente em gguf_metrics")
        gguf_val = gguf_metrics[metric_name]
        is_loss_metric = "loss" in metric_name.lower()
        raw_degradation = (gguf_val - fp16_val) if is_loss_metric else (fp16_val - gguf_val)
        if fp16_val == 0.0:
            degradation_pct = 0.0 if raw_degradation <= 0.0 else 100.0
        else:
            degradation_pct = (raw_degradation / abs(fp16_val)) * 100.0
        metric_delta[metric_name] = round(degradation_pct, 4)

    passed = all(delta <= tolerance_pct for delta in metric_delta.values())
    parity = QuantizationParity(
        metric_delta=metric_delta,
        tolerance=tolerance_pct,
        passed=passed,
    )
    if raise_on_failure and not passed:
        raise ValueError(
            f"Paridade fp16 × GGUF reprovada (tolerância={tolerance_pct}%): {metric_delta}"
        )
    return parity


def upload_to_gcs(
    gguf_path: str | Path,
    bucket: str,
    *,
    object_name: str | None = None,
    client: Any | None = None,
) -> str:
    """
    Envia o arquivo GGUF ao Cloud Storage garantindo imutabilidade (Audit #18).

    Recusa sobrescrever qualquer objeto já existente no bucket (`FileExistsError`).
    """
    local_path = Path(gguf_path)
    if not local_path.is_file():
        raise FileNotFoundError(f"Arquivo GGUF não encontrado para upload: {local_path}")
    bucket_name = bucket.strip()
    if not bucket_name:
        raise ValueError("Nome do bucket GCS não pode ser vazio")

    target_name = object_name.strip() if object_name else local_path.name
    if not target_name:
        raise ValueError("Nome do objeto no GCS não pode ser vazio")

    if client is None:
        from google.cloud import storage  # lazy import para CI sem SDK GCS

        client = storage.Client()

    bucket_ref = client.bucket(bucket_name)
    blob = bucket_ref.blob(target_name)
    if blob.exists():
        raise FileExistsError(
            f"Objeto imutável já existe em gs://{bucket_name}/{target_name}; sobrescrita recusada."
        )

    blob.upload_from_filename(local_path)
    return f"gs://{bucket_name}/{target_name}"


def _format_markdown_table(title_key: str, title_val: str, mapping: dict[str, Any]) -> str:
    """Renderiza um dicionário ordenado em tabela Markdown legível para o model card."""
    lines = [f"| {title_key} | {title_val} |", "| :--- | :--- |"]
    for key in sorted(mapping):
        lines.append(f"| `{key}` | `{mapping[key]}` |")
    return "\n".join(lines)


def render_model_card(
    *,
    candidate_id: str,
    base_model: str,
    license_name: str,
    hyperparams: dict[str, Any],
    val_metrics: dict[str, Any],
    dataset_sha256: str,
    chat_template_sha256: str,
    system_prompt_sha256: str,
    version: str | None = None,
    hf_revision: str | None = None,
    extra_notices: list[str] | None = None,
) -> str:
    """
    Renderiza o `README.md` (Model Card) do Hugging Face Hub com rastreabilidade completa.

    Inclui licença, avisos contratuais, hiperparâmetros, métricas do `val` (nunca `test`) e
    hashes de dataset/template/system prompt. Bloqueia em modo fail-closed caso detecte
    qualquer ocorrência de `hf_` ou `HF_TOKEN=` (Audit #21).
    """
    safe_candidate = _validate_identifier(candidate_id, "candidate_id")
    clean_base_model = base_model.strip()
    clean_license = license_name.strip()
    if not clean_base_model or not clean_license:
        raise ValueError("base_model e license_name são obrigatórios no model card")

    clean_dataset_sha = _validate_sha256(dataset_sha256, "dataset_sha256")
    clean_template_sha = _validate_sha256(chat_template_sha256, "chat_template_sha256")
    clean_prompt_sha = _validate_sha256(system_prompt_sha256, "system_prompt_sha256")

    license_notice = _format_license_notice(clean_license)
    notices = [
        license_notice,
        "Uso exclusivamente educacional e de apoio clínico; toda sugestão exige validação médica (P-040).",
    ]
    if extra_notices:
        notices.extend(extra_notices)

    metadata_lines = [
        "---",
        f"license: {clean_license}",
        f"base_model: {clean_base_model}",
        "language:",
        "  - pt",
        "  - en",
        "tags:",
        "  - medical",
        "  - qlora",
        "  - healthai",
        "---",
    ]

    version_line = f"- **Versão:** `{version}`" if version else "- **Versão:** `unversioned`"
    revision_line = f"- **Revisão HF:** `{hf_revision}`" if hf_revision else ""
    notices_md = "\n".join(f"- {notice}" for notice in notices)

    sections = [
        "\n".join(metadata_lines),
        f"# HealthAI — `{safe_candidate}`",
        "## Identidade e Licença",
        f"- **Modelo base:** `{clean_base_model}`",
        f"- **Licença:** `{clean_license}`",
        version_line,
        revision_line,
        notices_md,
        "## Hiperparâmetros QLoRA",
        _format_markdown_table("Hiperparâmetro", "Valor", hyperparams),
        "## Métricas de Validação (`val`, nunca `test`)",
        _format_markdown_table("Métrica", "Valor", val_metrics),
        "## Rastreabilidade e Paridade (Training–Serving Skew)",
        f"- `dataset_sha256`: `{clean_dataset_sha}`",
        f"- `chat_template_sha256`: `{clean_template_sha}`",
        f"- `system_prompt_sha256`: `{clean_prompt_sha}`",
    ]

    rendered = "\n\n".join(part for part in sections if part) + "\n"
    _assert_no_secrets(rendered, "render_model_card")
    return rendered


def merge_adapter(
    base_model: str,
    adapter_dir: str | Path,
    output_dir: str | Path,
) -> Path:
    """
    Mescla o adapter LoRA sobre o modelo base carregado em `float16` (nunca 4-bit).

    Usa lazy imports de `torch`, `transformers` e `peft` para manter o módulo importável em CI.
    """
    adapter_path = Path(adapter_dir)
    if not adapter_path.exists():
        raise FileNotFoundError(f"Diretório do adapter não encontrado: {adapter_path}")

    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    tokenizer = AutoTokenizer.from_pretrained(base_model)
    base = AutoModelForCausalLM.from_pretrained(
        base_model,
        torch_dtype=torch.float16,
        device_map="auto",
    )
    peft_model = PeftModel.from_pretrained(base, str(adapter_path))
    merged = peft_model.merge_and_unload()
    merged.save_pretrained(str(out_path), safe_serialization=True)
    tokenizer.save_pretrained(str(out_path))
    return out_path


def _find_quantize_binary(llama_root: Path) -> Path:
    """Localiza o `llama-quantize` (com ou sem `.exe`) na raiz do llama.cpp ou em `build/bin`."""
    candidates = [
        llama_root / "build" / "bin" / "llama-quantize",
        llama_root / "build" / "bin" / "llama-quantize.exe",
        llama_root / "llama-quantize",
        llama_root / "llama-quantize.exe",
    ]
    return next((path for path in candidates if path.exists()), candidates[2])


def convert_to_gguf(
    merged_dir: str | Path,
    output_path: str | Path,
    *,
    quant: str = DEFAULT_GGUF_QUANT,
    llama_cpp_dir: str | Path | None = None,
    quantize_bin: str | Path | None = None,
) -> Path:
    """
    Converte um diretório Hugging Face mesclado em fp16 para GGUF quantizado via `llama.cpp`.

    Usa a mesma versão do `llama.cpp` do servidor (`LLAMA_CPP_DIR` ou `llama_cpp_dir`, que contém o
    `convert_hf_to_gguf.py`). O release binário do llama.cpp não traz o conversor: nesse caso o
    `llama-quantize` pode ficar em outro diretório, informado em `quantize_bin`.
    """
    merged_path = Path(merged_dir)
    if not merged_path.is_dir():
        raise FileNotFoundError(f"Diretório mesclado não encontrado: {merged_path}")

    llama_root = Path(llama_cpp_dir or os.environ.get("LLAMA_CPP_DIR", ""))
    if not str(llama_root):
        raise ValueError("Informe `llama_cpp_dir` ou defina a variável de ambiente LLAMA_CPP_DIR")

    converter_script = llama_root / "convert_hf_to_gguf.py"
    quantize_executable = Path(quantize_bin) if quantize_bin else _find_quantize_binary(llama_root)

    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    f16_intermediate = out_file.with_suffix(".f16.gguf")

    try:
        subprocess.run(
            [
                sys.executable,
                str(converter_script),
                str(merged_path),
                "--outfile",
                str(f16_intermediate),
                "--outtype",
                "f16",
            ],
            check=True,
        )
        subprocess.run(
            [str(quantize_executable), str(f16_intermediate), str(out_file), quant],
            check=True,
        )
    finally:
        f16_intermediate.unlink(missing_ok=True)

    return out_file


def push_to_hub(
    adapter_dir: str | Path,
    repo_id: str,
    *,
    version: str,
    model_card_content: str | None = None,
    private: bool = True,
    api: Any | None = None,
) -> str:
    """
    Publica o diretório do adapter no Hugging Face Hub com tag de versão imutável.

    Lê `HF_TOKEN` exclusivamente da variável de ambiente (nunca loga nem serializa o valor)
    e retorna o commit SHA (`hf_revision`) para gravação no `ModelRegistry`.
    """
    adapter_path = Path(adapter_dir)
    if not adapter_path.is_dir():
        raise FileNotFoundError(f"Diretório do adapter não encontrado: {adapter_path}")

    safe_version = _validate_identifier(version, "version")
    clean_repo_id = repo_id.strip()
    if not clean_repo_id:
        raise ValueError("repo_id não pode ser vazio")

    if model_card_content is not None:
        _assert_no_secrets(model_card_content, "push_to_hub(model_card_content)")
        (adapter_path / "README.md").write_text(model_card_content, encoding="utf-8")

    if api is None:
        token = os.environ.get("HF_TOKEN", "").strip()
        if not token:
            raise RuntimeError(
                "Variável de ambiente HF_TOKEN não definida; defina HF_TOKEN antes de publicar no Hub."
            )
        from huggingface_hub import HfApi  # lazy import

        api = HfApi(token=token)

    api.create_repo(repo_id=clean_repo_id, private=private, exist_ok=True)
    commit_info = api.upload_folder(
        folder_path=str(adapter_path),
        repo_id=clean_repo_id,
        commit_message=f"feat(finetuning): publica adapter {safe_version}",
    )
    commit_sha = (
        getattr(commit_info, "oid", None)
        or getattr(commit_info, "commit_oid", None)
        or str(commit_info)
    )
    api.create_tag(repo_id=clean_repo_id, tag=safe_version, revision=commit_sha)
    return str(commit_sha)
