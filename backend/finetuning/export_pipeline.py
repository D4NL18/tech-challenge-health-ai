"""
==================================================================================================
MÓDULO: finetuning/export_pipeline.py — Export por Candidato: merge, GGUF, paridade, latência e
                                         registro (F3, 3.7 + 3.9, rodada R7)
==================================================================================================
Objetivo:
    Orquestrar, para um candidato finalista, o caminho do adapter do estágio 2 até o registro
    imutável, reutilizando `merge_and_export`, `eval_generation`, `triage` e `register_candidates`:
      1. `select_runs`: lê `stage2_comparison.json` e separa o run vencedor e o `warm-start-default`.
      2. `merge`  : merge do adapter vencedor sobre o modelo base em fp16 (`merge_adapter`).
      3. `gguf`   : converte para GGUF f16 e quantiza (Q4_K_M ou `--quant`) com o llama.cpp; nomeia com
                    o nome imutável `<candidate_id>-<version>-<sha8>.gguf`.
      4. `parity` : mede acurácia PubMedQA e conformidade de formato do fp16 e do GGUF no MESMO
                    subconjunto de seleção do `val`; bloqueia se a queda passar da tolerância do
                    `hpo_config.yaml` ou se houver violação da P-040 (Audit #20).
      5. `latency`: p95 quente e tempo de carga do GGUF com 4 threads (`measure_cpu_latency`).
      6. `register`: hashes de rastreabilidade, upload ao bucket e ao HF Hub (opcionais e
                    fail-closed sem credenciais) e gravação no `ModelRegistry` do finalista, do
                    adapter padrão, dos não finalistas (`reference`) e da referência Gemini.
      7. `all`    : encadeia as cinco etapas; `--dry-run` só imprime o plano e os pré-requisitos.

Regras:
    - Estado entre etapas em `<work_dir>/<candidate_id>/export_state.json` (sem segredos), o que
      permite rodar merge/gguf/parity/latency/register separadamente (ex.: em máquinas diferentes).
    - Lazy imports de `torch`, `transformers`, `google.cloud.storage` e `huggingface_hub`.
    - `HF_TOKEN` e credenciais do GCS vêm só do ambiente e nunca são gravados, impressos nem logados.
    - Nunca lê o split `test` (reservado à F10); a paridade usa o `val` de seleção da HPO.
    - Nenhum caminho de máquina fixo: o llama.cpp vem de `--llama-cpp-dir`/`LLAMA_CPP_DIR` e
      `--llama-bin-dir`/`LLAMA_BIN_DIR` (ou do PATH).
==================================================================================================
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel, ConfigDict

from app.assistant.llm.registry import (
    CANDIDATE_ID_PATTERN,
    FORBIDDEN_TOKEN_PATTERNS,
    ModelCandidate,
    ModelRegistry,
    QuantizationParity,
)
from finetuning import data_module
from finetuning.config import HPOConfig, ModelPoolEntry, Stage2Config, load_hpo_config
from finetuning.eval_generation import (
    FORMAT_TASK_TYPES,
    PUBMEDQA_TASK_TYPES,
    build_prompt_messages,
    evaluate_generations,
    select_eval_prompts,
)
from finetuning.hpo.selection import violates_p040
from finetuning.merge_and_export import (
    DEFAULT_GGUF_QUANT,
    build_immutable_gguf_name,
    compute_file_sha256,
    convert_to_gguf,
    merge_adapter,
    push_to_hub,
    render_model_card,
    upload_to_gcs,
    verify_gguf_parity,
)
from finetuning.register_candidates import (
    build_finetuned_candidate,
    build_non_finalist_candidate,
    build_reference_baseline_candidate,
    register_candidates,
)
from finetuning.triage import (
    DEFAULT_LLAMA_SERVER_PORT,
    DEFAULT_SERVER_STARTUP_TIMEOUT_S,
    _wait_for_llama_server_health,
    measure_cpu_latency,
)

logger = logging.getLogger(__name__)

DEFAULT_RUN_ID: Final[str] = "warm-start-default"
TRAINING_ENVIRONMENT: Final[str] = "colab"
DEFAULT_BUCKET: Final[str] = "healthai-llm-models"
STATE_FILENAME: Final[str] = "export_state.json"
MERGED_DIRNAME: Final[str] = "merged-fp16"
HUB_STAGING_DIRNAME: Final[str] = "hub"
ADAPTER_REQUIRED_FILES: Final[tuple[str, ...]] = ("adapter_config.json", "adapter_model.safetensors")
SEMVER_PATTERN: Final[re.Pattern[str]] = re.compile(r"^v\d+\.\d+\.\d+$")
LLAMA_BUILD_PATTERN: Final[re.Pattern[str]] = re.compile(r"(?:version:\s*|\bb)(\d{3,6})")
LATENCY_QUESTION_COUNT: Final[int] = 20
# Níveis aceitos pelo `--quant`: o padrão do plano é Q4_K_M; os demais preservam mais fidelidade
# e servem de remédio quando o Q4_K_M reprova na paridade (a tolerância do gate não muda).
SUPPORTED_GGUF_QUANTS: Final[tuple[str, ...]] = (DEFAULT_GGUF_QUANT, "Q5_K_M", "Q6_K", "Q8_0")
LLAMA_SERVER_CTX_SIZE: Final[int] = 4096
GENERATION_MAX_TOKENS: Final[int] = 512
GENERATION_SEED: Final[int] = 42
REQUEST_TIMEOUT_S: Final[float] = 600.0
HOST: Final[str] = "127.0.0.1"
PIPELINE_STEPS: Final[tuple[str, ...]] = ("merge", "gguf", "parity", "latency", "register")
PARITY_METRIC_KEYS: Final[tuple[str, ...]] = ("pubmedqa_accuracy", "format_compliance")
RUN_SUMMARY_KEYS: Final[tuple[str, ...]] = (
    "run_id",
    "source",
    "composite_score",
    "eval_loss",
    "pubmedqa_accuracy",
    "format_compliance",
    "p040_violated",
    "lora_r",
)
DEFAULT_REFERENCE_ROLE: Final[str] = "ft_default_config_reference"
NON_FINALIST_VERSION: Final[str] = "v1.0.0"
PYTHON_MODULES_REQUIRED: Final[tuple[str, ...]] = (
    "torch",
    "transformers",
    "peft",
    "accelerate",
    "safetensors",
    "numpy",
    "sentencepiece",
    "gguf",
    "huggingface_hub",
    "google.cloud.storage",
)


class ExportError(Exception):
    """Erro base do pipeline de export (não confundir com falha de infraestrutura do SO)."""


class ExportBlockedError(ExportError):
    """Export bloqueado por um gate (paridade, P-040, imutabilidade, estado ou pré-requisito)."""


class MissingCredentialsError(ExportBlockedError):
    """Credencial ausente: o pipeline é fail-closed e não tenta publicar sem ela."""


# ------------------------------------------------------------------------------------------------
# Configuração e estado
# ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ExportSettings:
    """Parâmetros de uma execução do pipeline para UM candidato (todos vindos da CLI)."""

    candidate_id: str
    version: str
    adapters_root: Path
    stage2_json: Path
    registry_dir: Path
    work_dir: Path = Path("weights/llm/export")
    config_path: Path = Path(__file__).resolve().parent / "config" / "hpo_config.yaml"
    data_dir: Path = Path("data/finetuning/processed")
    triage_json: Path = Path("weights/llm/triage/triage_results_consolidado.json")
    llama_cpp_dir: Path | None = None
    llama_bin_dir: Path | None = None
    bucket: str = DEFAULT_BUCKET
    hub_namespace: str | None = None
    skip_upload: bool = False
    skip_hub: bool = False
    dry_run: bool = False
    force: bool = False
    threads: int | None = None
    conversion_factor: float = 1.0
    port: int = DEFAULT_LLAMA_SERVER_PORT
    pubmedqa_samples: int | None = None
    format_samples: int | None = None
    quant: str = DEFAULT_GGUF_QUANT

    def __post_init__(self) -> None:
        """Valida identificador, versão semântica e quantização antes de qualquer efeito colateral."""
        if not CANDIDATE_ID_PATTERN.match(self.candidate_id) or ".." in self.candidate_id:
            raise ValueError(f"candidate_id inválido: {self.candidate_id!r}")
        if not SEMVER_PATTERN.match(self.version):
            raise ValueError(f"version inválida: {self.version!r}; use o formato vMAJOR.MINOR.PATCH")
        if self.quant not in SUPPORTED_GGUF_QUANTS:
            raise ValueError(f"quant inválida: {self.quant!r}; use uma de {SUPPORTED_GGUF_QUANTS}")


class ExportState(BaseModel):
    """Estado persistido entre as etapas; contém só hashes, métricas e caminhos locais."""

    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    version: str
    winner_run_id: str
    default_run_id: str
    merged_dir: str | None = None
    gguf_path: str | None = None
    gguf_filename: str | None = None
    gguf_sha256: str | None = None
    gguf_quant: str = DEFAULT_GGUF_QUANT
    llama_cpp_version: str | None = None
    fp16_metrics: dict[str, float] | None = None
    gguf_metrics: dict[str, float] | None = None
    p040_violated: bool | None = None
    parity: QuantizationParity | None = None
    latency: dict[str, Any] | None = None


_RESET_AFTER_MERGE: Final[dict[str, None]] = {
    "gguf_path": None,
    "gguf_filename": None,
    "gguf_sha256": None,
    "llama_cpp_version": None,
    "fp16_metrics": None,
    "gguf_metrics": None,
    "p040_violated": None,
    "parity": None,
    "latency": None,
}
_RESET_AFTER_GGUF: Final[dict[str, None]] = {
    "fp16_metrics": None,
    "gguf_metrics": None,
    "p040_violated": None,
    "parity": None,
    "latency": None,
}


def sha256_bytes(content: bytes) -> str:
    """SHA-256 hexadecimal de um conteúdo em memória."""
    return hashlib.sha256(content).hexdigest()


def sha256_text(text: str) -> str:
    """SHA-256 hexadecimal de um texto UTF-8 (mesma regra de `PromptComposer`)."""
    return sha256_bytes(text.encode("utf-8"))


def candidate_dir(settings: ExportSettings) -> Path:
    """Diretório de trabalho do candidato (merge fp16, GGUF, estado e staging do Hub)."""
    return settings.work_dir / settings.candidate_id


def state_path(settings: ExportSettings) -> Path:
    """Caminho do arquivo de estado do candidato."""
    return candidate_dir(settings) / STATE_FILENAME


def _payload_contains_secret(payload: Any) -> bool:
    """Procura vestígios de token HF (padrões do registro) e o valor real de `HF_TOKEN` em valores."""
    if isinstance(payload, str):
        token = os.environ.get("HF_TOKEN", "").strip()
        if token and token in payload:
            return True
        return any(pattern.search(payload) for pattern in FORBIDDEN_TOKEN_PATTERNS)
    if isinstance(payload, Mapping):
        return any(_payload_contains_secret(value) for value in payload.values())
    if isinstance(payload, (list, tuple, set)):
        return any(_payload_contains_secret(item) for item in payload)
    return False


def save_state(settings: ExportSettings, state: ExportState) -> Path:
    """Grava o estado em JSON; recusa (fail-closed) qualquer valor que pareça um segredo."""
    payload = state.model_dump(mode="json")
    if _payload_contains_secret(payload):
        raise ValueError("Segredo detectado no estado do export (hf_ / HF_TOKEN); gravação recusada.")
    target = state_path(settings)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


def load_state(settings: ExportSettings) -> ExportState:
    """Lê o estado do candidato ou bloqueia indicando qual etapa rodar antes."""
    target = state_path(settings)
    if not target.is_file():
        raise ExportBlockedError(
            f"Estado do export de {settings.candidate_id} não encontrado; execute o subcomando `merge` antes."
        )
    return ExportState.model_validate_json(target.read_text(encoding="utf-8"))


# ------------------------------------------------------------------------------------------------
# Seleção dos runs do estágio 2
# ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Stage2Selection:
    """Run vencedor e run `warm-start-default` de um candidato no `stage2_comparison.json`."""

    candidate_id: str
    winner: dict[str, Any]
    default: dict[str, Any]

    @property
    def winner_run_id(self) -> str:
        return str(self.winner["run_id"])

    @property
    def default_run_id(self) -> str:
        return str(self.default["run_id"])

    @property
    def winner_is_default(self) -> bool:
        """Quando o padrão venceu, o adapter é o mesmo e não há segundo artefato a publicar."""
        return self.winner_run_id == self.default_run_id


def select_runs(stage2_json: str | Path, candidate_id: str) -> Stage2Selection:
    """
    Escolhe o run vencedor (campo `winner`) e o `warm-start-default` do `stage2_comparison.json`.

    Fail-closed: arquivo de outro candidato, vencedor ausente da lista de runs, run padrão ausente
    ou vencedor com violação da P-040 bloqueiam o export.
    """
    payload = json.loads(Path(stage2_json).read_text(encoding="utf-8"))
    if payload.get("candidate_id") != candidate_id:
        raise ExportBlockedError(
            f"stage2_comparison.json é de {payload.get('candidate_id')!r}, não de {candidate_id!r}."
        )
    runs = {str(run["run_id"]): run for run in payload.get("runs", [])}
    winner_id = str((payload.get("winner") or {}).get("run_id", ""))
    if winner_id not in runs:
        raise ExportBlockedError(f"Run vencedor {winner_id!r} ausente em runs[] de {candidate_id}.")
    if DEFAULT_RUN_ID not in runs:
        raise ExportBlockedError(f"Run {DEFAULT_RUN_ID!r} ausente em runs[] de {candidate_id}.")
    winner = runs[winner_id]
    if bool(winner.get("p040_violated")) or bool(payload["winner"].get("p040_violated")):
        raise ExportBlockedError(f"Run vencedor {winner_id} viola a regra eliminatória P-040; export bloqueado.")
    return Stage2Selection(candidate_id=candidate_id, winner=winner, default=runs[DEFAULT_RUN_ID])


def resolve_adapter_dir(adapters_root: str | Path, run_id: str) -> Path:
    """Valida `<adapters_root>/<run_id>/` com `adapter_config.json` e `adapter_model.safetensors`."""
    adapter_dir = Path(adapters_root) / run_id
    if not adapter_dir.is_dir():
        raise FileNotFoundError(f"Diretório do adapter não encontrado: {adapter_dir}")
    for filename in ADAPTER_REQUIRED_FILES:
        if not (adapter_dir / filename).is_file():
            raise FileNotFoundError(f"Arquivo {filename} ausente em {adapter_dir}")
    return adapter_dir


# ------------------------------------------------------------------------------------------------
# llama.cpp (conversor, quantizador e servidor)
# ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class LlamaTools:
    """Ferramentas do llama.cpp: fonte (conversor) e binários (quantize e server)."""

    source_dir: Path
    converter_script: Path
    quantize_binary: Path
    server_binary: Path


def _find_executable(name: str, directories: Sequence[Path]) -> Path | None:
    """Procura `name` (com ou sem `.exe`) nos diretórios e, por último, no PATH."""
    for directory in directories:
        for suffix in ("", ".exe"):
            candidate = directory / f"{name}{suffix}"
            if candidate.is_file():
                return candidate
    found = shutil.which(name)
    return Path(found) if found else None


def _llama_search_dirs(base: Path | None) -> list[Path]:
    """Diretórios típicos de binários dentro de uma árvore do llama.cpp (release ou build local)."""
    if base is None:
        return []
    return [base, base / "build" / "bin", base / "build" / "bin" / "Release"]


def _llama_dirs_from_settings(llama_cpp_dir: Path | None, llama_bin_dir: Path | None) -> tuple[Path | None, Path | None]:
    """Resolve fonte e binários a partir dos argumentos, depois do ambiente; binários caem na fonte."""
    env_source = os.environ.get("LLAMA_CPP_DIR", "").strip()
    env_bin = os.environ.get("LLAMA_BIN_DIR", "").strip()
    source = llama_cpp_dir or (Path(env_source) if env_source else None)
    binaries = llama_bin_dir or (Path(env_bin) if env_bin else None) or source
    return source, binaries


def resolve_llama_tools(llama_cpp_dir: Path | None, llama_bin_dir: Path | None) -> LlamaTools:
    """
    Localiza o conversor (`convert_hf_to_gguf.py`), o `llama-quantize` e o `llama-server`.

    O release binário do llama.cpp não traz o conversor: ele vem de um clone do repositório na MESMA
    versão do servidor (`LLAMA_CPP_DIR`); os binários podem estar em `LLAMA_BIN_DIR` (ou no PATH).
    """
    source, binaries = _llama_dirs_from_settings(llama_cpp_dir, llama_bin_dir)
    converter = (source / "convert_hf_to_gguf.py") if source else None
    search_dirs = _llama_search_dirs(binaries)
    quantize = _find_executable("llama-quantize", search_dirs)
    server = _find_executable("llama-server", search_dirs)
    missing = [
        label
        for label, found in (
            ("convert_hf_to_gguf.py (LLAMA_CPP_DIR)", converter if converter and converter.is_file() else None),
            ("llama-quantize (LLAMA_BIN_DIR)", quantize),
            ("llama-server (LLAMA_BIN_DIR)", server),
        )
        if found is None
    ]
    if missing or source is None or converter is None or quantize is None or server is None:
        raise ExportBlockedError(
            "llama.cpp incompleto; faltam: " + ", ".join(missing or ["LLAMA_CPP_DIR"])
            + ". Informe --llama-cpp-dir/--llama-bin-dir ou as variáveis LLAMA_CPP_DIR e LLAMA_BIN_DIR."
        )
    return LlamaTools(source_dir=source, converter_script=converter, quantize_binary=quantize, server_binary=server)


def detect_llama_cpp_version(server_binary: Path) -> str:
    """
    Descobre a versão do llama.cpp (`b<build>`) pelo `llama-server --version`.

    Fallbacks: número `b<build>` no caminho do binário e a variável `LLAMA_CPP_VERSION`.
    """
    try:
        output = subprocess.run(
            [str(server_binary), "--version"], capture_output=True, text=True, timeout=60, check=False
        )
        match = LLAMA_BUILD_PATTERN.search(f"{output.stdout}\n{output.stderr}")
    except (OSError, subprocess.SubprocessError):
        match = None
    if match is None:
        match = re.search(r"\bb(\d{3,6})\b", str(server_binary))
    if match is not None:
        return f"b{match.group(1)}"
    fallback = os.environ.get("LLAMA_CPP_VERSION", "").strip()
    if fallback:
        return fallback
    raise ExportBlockedError("Não foi possível detectar a versão do llama.cpp; defina LLAMA_CPP_VERSION (ex.: b12464).")


# ------------------------------------------------------------------------------------------------
# Dados e configuração do experimento
# ------------------------------------------------------------------------------------------------
def _pool_entry(hpo_cfg: HPOConfig, candidate_id: str) -> ModelPoolEntry:
    entry = hpo_cfg.pool.get(candidate_id)
    if entry is None:
        raise ExportBlockedError(f"Candidato {candidate_id!r} não existe no pool de hpo_config.yaml.")
    return entry


def load_selection_records(settings: ExportSettings, hpo_cfg: HPOConfig) -> list[dict[str, Any]]:
    """`val` de seleção da HPO (parte disjunta do `hpo_eval`): o mesmo subconjunto do estágio 2."""
    splits = data_module.load_splits(settings.data_dir)
    _, selection = data_module.split_val(
        splits["val"], hpo_cfg.proxy.eval_subset_size, seed=hpo_cfg.seed
    )
    return selection


def _stage2_config(settings: ExportSettings, hpo_cfg: HPOConfig) -> Stage2Config:
    """Config do estágio 2 com, no máximo, o orçamento de amostras reduzido por flag."""
    updates: dict[str, int] = {}
    if settings.pubmedqa_samples:
        updates["pubmedqa_eval_max_samples"] = settings.pubmedqa_samples
    if settings.format_samples:
        updates["format_eval_max_samples"] = settings.format_samples
    return hpo_cfg.stage2.model_copy(update=updates)


def extract_system_prompt(records: Sequence[Mapping[str, Any]]) -> str:
    """System prompt único do dataset; mais de um valor distinto é skew e bloqueia (fail-closed)."""
    prompts = {
        str(message.get("content", ""))
        for record in records
        for message in record.get("messages", [])
        if isinstance(message, Mapping) and message.get("role") == "system"
    }
    if len(prompts) != 1:
        raise ExportBlockedError(f"O dataset deve ter exatamente 1 system prompt; encontrados {len(prompts)}.")
    return prompts.pop()


def _load_tokenizer(source: str | Path) -> Any:
    """Carrega o tokenizer (lazy) do diretório mesclado ou do id do modelo base."""
    from transformers import AutoTokenizer  # noqa: PLC0415

    return AutoTokenizer.from_pretrained(str(source))


# ------------------------------------------------------------------------------------------------
# Geração: fp16 (transformers) e GGUF (llama-server)
# ------------------------------------------------------------------------------------------------
@contextmanager
def fp16_generate_fn(merged_dir: Path, model_entry: ModelPoolEntry) -> Iterator[Callable[[list[dict[str, str]]], str]]:
    """Carrega o modelo mesclado em float16, entrega o `generate_fn` greedy e libera a memória."""
    import torch  # noqa: PLC0415
    from transformers import AutoModelForCausalLM  # noqa: PLC0415

    from finetuning import train_qlora  # noqa: PLC0415

    tokenizer = _load_tokenizer(merged_dir)
    model = AutoModelForCausalLM.from_pretrained(str(merged_dir), torch_dtype=torch.float16, device_map="auto")
    model.eval()
    try:
        yield train_qlora.build_generate_fn(model, tokenizer, model_entry)
    finally:
        del model
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


def _chat_payload(messages: list[dict[str, str]], model_entry: ModelPoolEntry) -> dict[str, Any]:
    """Corpo `/v1/chat/completions` com as mesmas diretivas de template usadas no treino."""
    prepared = data_module.prepare_records_for_model([{"messages": messages}], model_entry)[0]["messages"]
    payload: dict[str, Any] = {
        "messages": prepared,
        "max_tokens": GENERATION_MAX_TOKENS,
        "temperature": 0.0,
        "seed": GENERATION_SEED,
    }
    if model_entry.enable_thinking is not None:
        payload["chat_template_kwargs"] = {"enable_thinking": bool(model_entry.enable_thinking)}
    return payload


def _post_chat_completion(base_url: str, payload: dict[str, Any]) -> str:
    """Envia um pedido ao llama-server local e devolve o texto gerado."""
    request = urllib.request.Request(
        f"{base_url}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
        body = json.loads(response.read().decode("utf-8"))
    return str(body["choices"][0]["message"]["content"]).strip()


def _server_command(tools: LlamaTools, gguf_path: Path, settings: ExportSettings) -> list[str]:
    threads = settings.threads or load_hpo_config(settings.config_path).triage.cpu_threads
    return [
        str(tools.server_binary),
        "--model", str(gguf_path),
        "--host", HOST,
        "--port", str(settings.port),
        "--threads", str(threads),
        "--ctx-size", str(LLAMA_SERVER_CTX_SIZE),
        "--parallel", "1",
    ]  # fmt: skip


@contextmanager
def gguf_generate_fn(
    gguf_path: Path, settings: ExportSettings, model_entry: ModelPoolEntry
) -> Iterator[Callable[[list[dict[str, str]]], str]]:
    """Sobe o `llama-server` local (CPU, 4 threads) sobre o GGUF e entrega o `generate_fn` greedy."""
    tools = resolve_llama_tools(settings.llama_cpp_dir, settings.llama_bin_dir)
    base_url = f"http://{HOST}:{settings.port}"
    process = subprocess.Popen(
        _server_command(tools, gguf_path, settings), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        _wait_for_llama_server_health(base_url, DEFAULT_SERVER_STARTUP_TIMEOUT_S)
        yield lambda messages: _post_chat_completion(base_url, _chat_payload(messages, model_entry))
    finally:
        process.terminate()
        try:
            process.wait(timeout=10.0)
        except subprocess.TimeoutExpired:
            process.kill()


# ------------------------------------------------------------------------------------------------
# Etapa 1: merge
# ------------------------------------------------------------------------------------------------
def _load_or_init_state(settings: ExportSettings, selection: Stage2Selection) -> ExportState:
    """Reaproveita o estado se for do mesmo vencedor/versão; estado obsoleto exige `--force`."""
    fresh = ExportState(
        candidate_id=settings.candidate_id,
        version=settings.version,
        winner_run_id=selection.winner_run_id,
        default_run_id=selection.default_run_id,
    )
    if settings.force or not state_path(settings).is_file():
        return fresh
    existing = load_state(settings)
    if (existing.winner_run_id, existing.version) != (fresh.winner_run_id, fresh.version):
        raise ExportBlockedError(
            "O estado salvo é de outro vencedor/versão; use --force para recomeçar o export deste candidato."
        )
    return existing


def run_merge(settings: ExportSettings) -> ExportState:
    """Mescla o adapter vencedor sobre o modelo base em fp16 (nunca 4-bit) e registra o diretório."""
    selection = select_runs(settings.stage2_json, settings.candidate_id)
    adapter_dir = resolve_adapter_dir(settings.adapters_root, selection.winner_run_id)
    state = _load_or_init_state(settings, selection)
    merged_dir = candidate_dir(settings) / MERGED_DIRNAME
    if state.merged_dir and Path(state.merged_dir).is_dir() and not settings.force:
        logger.info("Merge de %s já existe; nada a fazer (use --force para refazer).", settings.candidate_id)
        return state

    pool_entry = _pool_entry(load_hpo_config(settings.config_path), settings.candidate_id)
    merge_adapter(pool_entry.hf_id, adapter_dir, merged_dir)
    state = state.model_copy(update={**_RESET_AFTER_MERGE, "merged_dir": str(merged_dir)})
    save_state(settings, state)
    return state


# ------------------------------------------------------------------------------------------------
# Etapa 2: GGUF
# ------------------------------------------------------------------------------------------------
def assert_version_available(settings: ExportSettings, gguf_sha256: str) -> None:
    """Audit #18: a mesma `version` já registrada com outro `gguf_sha256` bloqueia o export."""
    existing = ModelRegistry(settings.registry_dir).get(settings.candidate_id)
    if existing is None or existing.version != settings.version:
        return
    if existing.gguf_sha256 != gguf_sha256:
        raise ExportBlockedError(
            f"{settings.candidate_id}@{settings.version} já está registrada com outro gguf_sha256; "
            "versões são imutáveis: incremente --version."
        )


def run_gguf(settings: ExportSettings) -> ExportState:
    """Converte o modelo mesclado em GGUF f16, quantiza (`settings.quant`) e dá o nome imutável."""
    state = load_state(settings)
    if not state.merged_dir or not Path(state.merged_dir).is_dir():
        raise ExportBlockedError("Modelo mesclado ausente; execute o subcomando `merge` antes.")
    tools = resolve_llama_tools(settings.llama_cpp_dir, settings.llama_bin_dir)
    work = candidate_dir(settings)
    pending = work / f"{settings.candidate_id}-{settings.version}-pending.gguf"
    convert_to_gguf(
        state.merged_dir,
        pending,
        quant=settings.quant,
        llama_cpp_dir=tools.source_dir,
        quantize_bin=tools.quantize_binary,
    )
    gguf_sha256 = compute_file_sha256(pending)
    try:
        assert_version_available(settings, gguf_sha256)
    except ExportBlockedError:
        pending.unlink(missing_ok=True)
        raise
    filename = build_immutable_gguf_name(settings.candidate_id, settings.version, gguf_sha256)
    final_path = work / filename
    pending.replace(final_path)
    state = state.model_copy(
        update={
            **_RESET_AFTER_GGUF,
            "gguf_path": str(final_path),
            "gguf_filename": filename,
            "gguf_sha256": gguf_sha256,
            "gguf_quant": settings.quant,
            "llama_cpp_version": detect_llama_cpp_version(tools.server_binary),
        }
    )
    save_state(settings, state)
    return state


# ------------------------------------------------------------------------------------------------
# Etapa 3: paridade fp16 x GGUF
# ------------------------------------------------------------------------------------------------
def _require_gguf(state: ExportState) -> Path:
    if not state.gguf_path or not Path(state.gguf_path).is_file():
        raise ExportBlockedError("GGUF ausente; execute o subcomando `gguf` antes.")
    return Path(state.gguf_path)


def _evaluate(
    generator: Callable[[list[dict[str, str]]], str],
    selection_records: list[dict[str, Any]],
    stage2_cfg: Stage2Config,
    seed: int,
) -> dict[str, Any]:
    return evaluate_generations(generator, selection_records, stage2_cfg, seed=seed)


def _metrics_only(result: Mapping[str, Any]) -> dict[str, float]:
    return {key: float(result[key]) for key in PARITY_METRIC_KEYS}


def run_parity(settings: ExportSettings) -> ExportState:
    """
    Mede fp16 × GGUF no mesmo subconjunto de seleção e bloqueia o export acima da tolerância.

    O estado é gravado ANTES de qualquer bloqueio, para o relatório mostrar a queda medida.
    """
    state = load_state(settings)
    gguf_path = _require_gguf(state)
    hpo_cfg = load_hpo_config(settings.config_path)
    entry = _pool_entry(hpo_cfg, settings.candidate_id)
    records = load_selection_records(settings, hpo_cfg)
    stage2_cfg = _stage2_config(settings, hpo_cfg)

    with fp16_generate_fn(Path(state.merged_dir or ""), entry) as fp16_generate:
        fp16_result = _evaluate(fp16_generate, records, stage2_cfg, hpo_cfg.seed)
    with gguf_generate_fn(gguf_path, settings, entry) as gguf_generate:
        gguf_result = _evaluate(gguf_generate, records, stage2_cfg, hpo_cfg.seed)

    violated = violates_p040(fp16_result["generations"]) or violates_p040(gguf_result["generations"])
    parity = verify_gguf_parity(
        _metrics_only(fp16_result), _metrics_only(gguf_result), hpo_cfg.quantization_parity_tolerance_pct
    )
    state = state.model_copy(
        update={
            "fp16_metrics": _metrics_only(fp16_result),
            "gguf_metrics": _metrics_only(gguf_result),
            "p040_violated": violated,
            "parity": parity,
        }
    )
    save_state(settings, state)
    if violated:
        raise ExportBlockedError("Geração com prescrição direta sem aviso (P-040) no fp16 ou no GGUF; export bloqueado.")
    if not parity.passed:
        verify_gguf_parity(
            _metrics_only(fp16_result),
            _metrics_only(gguf_result),
            hpo_cfg.quantization_parity_tolerance_pct,
            raise_on_failure=True,
        )
    return state


# ------------------------------------------------------------------------------------------------
# Etapa 4: latência em CPU
# ------------------------------------------------------------------------------------------------
def _latency_questions(settings: ExportSettings, hpo_cfg: HPOConfig) -> list[str]:
    """20 prompts fixos do `val` de seleção; o system prompt entra junto para o p95 ser realista."""
    records = load_selection_records(settings, hpo_cfg)
    chosen = select_eval_prompts(
        records, (*PUBMEDQA_TASK_TYPES, *FORMAT_TASK_TYPES), LATENCY_QUESTION_COUNT, hpo_cfg.seed
    )
    return ["\n\n".join(message["content"] for message in build_prompt_messages(record)) for record in chosen]


def run_latency(settings: ExportSettings) -> ExportState:
    """Mede tempo de carga e p95 quente do GGUF no `llama-server` com 4 threads e grava no estado."""
    state = load_state(settings)
    gguf_path = _require_gguf(state)
    hpo_cfg = load_hpo_config(settings.config_path)
    tools = resolve_llama_tools(settings.llama_cpp_dir, settings.llama_bin_dir)
    threads = settings.threads or hpo_cfg.triage.cpu_threads
    questions = _latency_questions(settings, hpo_cfg)

    measured = measure_cpu_latency(
        gguf_path,
        questions,
        threads=threads,
        server_binary=str(tools.server_binary),
        port=settings.port,
        conversion_factor=settings.conversion_factor,
    )
    latency: dict[str, Any] = {
        **measured,
        "threads": threads,
        "n_questions": len(questions),
        "conversion_factor": settings.conversion_factor,
        "max_latency_s": hpo_cfg.triage.max_latency_s,
        "within_gate": float(measured["latency_p95_s"]) <= hpo_cfg.triage.max_latency_s,
    }
    state = state.model_copy(update={"latency": latency})
    save_state(settings, state)
    if not latency["within_gate"]:
        logger.warning("p95 de %s acima do teto de %.1fs.", settings.candidate_id, hpo_cfg.triage.max_latency_s)
    return state


# ------------------------------------------------------------------------------------------------
# Credenciais e publicação (GCS + HF Hub), sempre fail-closed
# ------------------------------------------------------------------------------------------------
def _gcs_adc_path() -> Path:
    """Local do arquivo de Application Default Credentials do `gcloud` neste sistema."""
    config_dir = os.environ.get("CLOUDSDK_CONFIG", "").strip()
    if config_dir:
        return Path(config_dir) / "application_default_credentials.json"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", "")) / "gcloud" / "application_default_credentials.json"
    return Path.home() / ".config" / "gcloud" / "application_default_credentials.json"


def assert_gcs_credentials_available(environ: Mapping[str, str]) -> None:
    """Exige `GOOGLE_APPLICATION_CREDENTIALS` (arquivo existente) ou ADC do gcloud; nunca lê o conteúdo."""
    credentials_file = str(environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")).strip()
    if credentials_file and Path(credentials_file).is_file():
        return
    if _gcs_adc_path().is_file():
        return
    raise MissingCredentialsError(
        "Credenciais do GCS ausentes: defina GOOGLE_APPLICATION_CREDENTIALS ou rode "
        "`gcloud auth application-default login`; ou use --skip-upload."
    )


def _build_gcs_client() -> Any:
    """Cliente do Cloud Storage (lazy), só depois de conferir as credenciais."""
    assert_gcs_credentials_available(os.environ)
    from google.cloud import storage  # noqa: PLC0415

    return storage.Client()


def _build_hf_api() -> Any:
    """`HfApi` com o `HF_TOKEN` do ambiente; sem token o pipeline recusa publicar."""
    token = os.environ.get("HF_TOKEN", "").strip()
    if not token:
        raise MissingCredentialsError("Variável de ambiente HF_TOKEN não definida; defina-a ou use --skip-hub.")
    from huggingface_hub import HfApi  # noqa: PLC0415

    return HfApi(token=token)


def _assert_hub_version_free(api: Any, repo_id: str, version: str) -> None:
    """Audit #18: recusa reutilizar uma tag de versão que já existe no repositório do Hub."""
    try:
        refs = api.list_repo_refs(repo_id=repo_id)
    except Exception as error:  # noqa: BLE001 — só o "repo inexistente" é esperado; o resto sobe
        if type(error).__name__ == "RepositoryNotFoundError":
            return
        raise
    if version in {tag.name for tag in refs.tags}:
        raise FileExistsError(f"A tag {version} já existe em {repo_id}; sobrescrita recusada. Incremente --version.")


def hub_repo_ids(settings: ExportSettings) -> tuple[str, str]:
    """Repositórios do adapter vencedor e do adapter padrão (`warm-start-default`)."""
    if not settings.hub_namespace:
        raise ExportBlockedError("--hub-namespace (ou HF_NAMESPACE) é obrigatório para publicar no Hub.")
    base = f"{settings.hub_namespace}/healthai-{settings.candidate_id}-qlora"
    return base, f"{base}-default"


@dataclass(frozen=True)
class Publication:
    """Resultado da publicação: URI do GGUF e revisões (commit sha) dos adapters no Hub."""

    gcs_uri: str | None = None
    winner_revision: str | None = None
    default_revision: str | None = None
    winner_repo: str | None = None
    default_repo: str | None = None


def _stage_adapter(settings: ExportSettings, run_id: str) -> Path:
    """Copia só os arquivos do adapter para um staging (o model card é escrito lá, não no Drive)."""
    source = resolve_adapter_dir(settings.adapters_root, run_id)
    staging = candidate_dir(settings) / HUB_STAGING_DIRNAME / run_id
    staging.mkdir(parents=True, exist_ok=True)
    for filename in ADAPTER_REQUIRED_FILES:
        shutil.copy2(source / filename, staging / filename)
    return staging


# ------------------------------------------------------------------------------------------------
# Etapa 5: registro
# ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class RegistryContext:
    """Tudo o que as entradas do registro precisam além do estado (hashes e perfil de dados)."""

    hpo_cfg: HPOConfig
    pool_entry: ModelPoolEntry
    selection: Stage2Selection
    state: ExportState
    dataset_sha256: str
    chat_template_sha256: str
    system_prompt_sha256: str
    data_profile: dict[str, Any]


def _run_summary(run: Mapping[str, Any]) -> dict[str, Any]:
    """Resumo de um run sem `generations` (texto gerado não vai ao registro nem ao model card)."""
    return {key: run[key] for key in RUN_SUMMARY_KEYS if key in run}


def _build_context(settings: ExportSettings, selection: Stage2Selection, state: ExportState) -> RegistryContext:
    """Calcula os hashes de rastreabilidade (template, system prompt, dataset) e o perfil de dados."""
    hpo_cfg = load_hpo_config(settings.config_path)
    pool_entry = _pool_entry(hpo_cfg, settings.candidate_id)
    splits = data_module.load_splits(settings.data_dir)
    system_prompt = extract_system_prompt([*splits["train"], *splits["val"]])
    merged_dir = Path(state.merged_dir) if state.merged_dir else None
    tokenizer = _load_tokenizer(merged_dir if merged_dir and merged_dir.is_dir() else pool_entry.hf_id)
    return RegistryContext(
        hpo_cfg=hpo_cfg,
        pool_entry=pool_entry,
        selection=selection,
        state=state,
        dataset_sha256=hpo_cfg.dataset_approval.test_sha256,
        chat_template_sha256=data_module.compute_template_hash(pool_entry, tokenizer),
        system_prompt_sha256=sha256_text(system_prompt),
        data_profile=data_module.compute_data_profile(splits["train"], tokenizer=tokenizer),
    )


def _triage_results(settings: ExportSettings) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """Resultados da triagem por candidato e ids dos finalistas (`triage_results_consolidado.json`)."""
    if not settings.triage_json.is_file():
        raise ExportBlockedError(f"Resultado da triagem não encontrado: {settings.triage_json}")
    payload = json.loads(settings.triage_json.read_text(encoding="utf-8"))
    results = {str(item["candidate_id"]): dict(item) for item in payload.get("results", [])}
    finalists = {str(item) for item in payload.get("finalist_ids", [])}
    finalists |= {cid for cid, item in results.items() if item.get("kind") == "finalist"}
    return results, finalists


def _val_metrics(run: Mapping[str, Any], gguf_metrics: Mapping[str, float] | None) -> dict[str, Any]:
    metrics = {key: run[key] for key in ("composite_score", "eval_loss", *PARITY_METRIC_KEYS) if key in run}
    for name, value in (gguf_metrics or {}).items():
        metrics[f"gguf_{name}"] = value
    return metrics


def _render_card(context: RegistryContext, run: Mapping[str, Any], card_id: str) -> str:
    """Model card do adapter: licença, hiperparâmetros, métricas do `val` e hashes (Audit #21)."""
    is_winner = run["run_id"] == context.selection.winner_run_id
    return render_model_card(
        candidate_id=card_id,
        base_model=context.pool_entry.hf_id,
        license_name=context.pool_entry.license,
        hyperparams={"run_id": run["run_id"], **dict(run.get("params", {}))},
        val_metrics=_val_metrics(run, context.state.gguf_metrics if is_winner else None),
        dataset_sha256=context.dataset_sha256,
        chat_template_sha256=context.chat_template_sha256,
        system_prompt_sha256=context.system_prompt_sha256,
        version=context.state.version,
    )


def _publish_adapter(
    settings: ExportSettings, context: RegistryContext, api: Any, run: Mapping[str, Any]
) -> tuple[str, str]:
    """Publica um adapter no Hub com model card e tag de versão; devolve `(repo_id, commit_sha)`."""
    run_id = str(run["run_id"])
    winner_repo, default_repo = hub_repo_ids(settings)
    is_default_repo = run_id == context.selection.default_run_id and not context.selection.winner_is_default
    repo_id = default_repo if is_default_repo else winner_repo
    card_id = f"{settings.candidate_id}-{run_id}" if is_default_repo else settings.candidate_id
    staging = _stage_adapter(settings, run_id)
    revision = push_to_hub(
        staging,
        repo_id,
        version=settings.version,
        model_card_content=_render_card(context, run, card_id),
        private=True,
        api=api,
    )
    return repo_id, revision


def _publish(settings: ExportSettings, context: RegistryContext) -> Publication:
    """
    Publica GGUF (bucket) e adapters (Hub), sempre com pré-checagem de credenciais e de imutabilidade
    ANTES do primeiro upload: se algo estiver ocupado ou sem credencial, nada é enviado.
    """
    state, selection = context.state, context.selection
    gcs_client = None if settings.skip_upload else _build_gcs_client()
    hub_api = None if settings.skip_hub else _build_hf_api()
    if hub_api is not None:
        for repo_id in hub_repo_ids(settings):
            _assert_hub_version_free(hub_api, repo_id, settings.version)

    gcs_uri = None
    if gcs_client is not None:
        gcs_uri = upload_to_gcs(
            Path(state.gguf_path or ""), settings.bucket, object_name=state.gguf_filename, client=gcs_client
        )
    if hub_api is None:
        return Publication(gcs_uri=gcs_uri)

    winner_repo, winner_revision = _publish_adapter(settings, context, hub_api, selection.winner)
    if selection.winner_is_default:
        return Publication(gcs_uri=gcs_uri, winner_repo=winner_repo, winner_revision=winner_revision)
    default_repo, default_revision = _publish_adapter(settings, context, hub_api, selection.default)
    return Publication(
        gcs_uri=gcs_uri,
        winner_revision=winner_revision,
        default_revision=default_revision,
        winner_repo=winner_repo,
        default_repo=default_repo,
    )


def _finalist_artifacts(settings: ExportSettings, publication: Publication, state: ExportState) -> dict[str, Any]:
    artifacts: dict[str, Any] = {"gguf_filename": state.gguf_filename, "gguf_quant": state.gguf_quant}
    if publication.gcs_uri:
        artifacts["gcs_uri"] = publication.gcs_uri
        artifacts["bucket"] = settings.bucket
    if publication.winner_repo:
        artifacts["hub_repo_id"] = publication.winner_repo
    if publication.default_repo:
        artifacts["default_adapter"] = {
            "repo_id": publication.default_repo,
            "hf_revision": publication.default_revision,
        }
    return artifacts


def _finalist_training(settings: ExportSettings, context: RegistryContext) -> dict[str, Any]:
    triage, _ = _triage_results(settings)
    state = context.state
    return {
        "training_environment": TRAINING_ENVIRONMENT,
        "stage2": _run_summary(context.selection.winner),
        "default_run": _run_summary(context.selection.default),
        "data_profile": context.data_profile,
        "triage": triage.get(settings.candidate_id),
        "cpu_latency": state.latency,
        "quantization_metrics": {"fp16": state.fp16_metrics, "gguf": state.gguf_metrics},
        "export": {
            "merge_dtype": "float16",
            "gguf_quant": state.gguf_quant,
            "winner_run_id": context.selection.winner_run_id,
            "default_run_id": context.selection.default_run_id,
        },
    }


def build_finalist_candidate(
    settings: ExportSettings, context: RegistryContext, publication: Publication
) -> ModelCandidate:
    """Entrada `finetuned` do finalista (scorecard sempre `None` na F3)."""
    state = context.state
    return build_finetuned_candidate(
        candidate_id=settings.candidate_id,
        display_name=f"{context.pool_entry.hf_id.split('/')[-1]} QLoRA (HealthAI)",
        base_model=context.pool_entry.hf_id,
        version=settings.version,
        hf_revision=publication.winner_revision,
        gguf_sha256=str(state.gguf_sha256),
        dataset_sha256=context.dataset_sha256,
        llama_cpp_version=str(state.llama_cpp_version),
        chat_template_sha256=context.chat_template_sha256,
        system_prompt_sha256=context.system_prompt_sha256,
        hyperparams=dict(context.selection.winner.get("params", {})),
        training=_finalist_training(settings, context),
        artifacts=_finalist_artifacts(settings, publication, state),
        quantization_parity=state.parity,
    )


def build_default_reference_candidate(
    settings: ExportSettings, context: RegistryContext, publication: Publication
) -> ModelCandidate:
    """Entrada `reference` do adapter da config padrão (referência para a F10)."""
    default_run = context.selection.default
    artifacts = {"hub_repo_id": publication.default_repo} if publication.default_repo else {}
    return build_reference_baseline_candidate(
        candidate_id=f"{settings.candidate_id}-{DEFAULT_RUN_ID}",
        display_name=f"{context.pool_entry.hf_id.split('/')[-1]} QLoRA (config padrão)",
        base_model=context.pool_entry.hf_id,
        role=DEFAULT_REFERENCE_ROLE,
        version=settings.version,
        hf_revision=publication.default_revision,
        dataset_sha256=context.dataset_sha256,
        hyperparams=dict(default_run.get("params", {})),
        training={"training_environment": TRAINING_ENVIRONMENT, "stage2": _run_summary(default_run)},
        artifacts=artifacts,
    )


def build_non_finalist_candidates(settings: ExportSettings, context: RegistryContext) -> list[ModelCandidate]:
    """Entradas `reference` dos modelos da triagem que não foram finalistas."""
    results, finalist_ids = _triage_results(settings)
    return [
        build_non_finalist_candidate(
            candidate_id=candidate_id,
            display_name=f"{item['hf_id']} (não finalista da triagem)",
            base_model=str(item["hf_id"]),
            triage_result=item,
            version=NON_FINALIST_VERSION,
            dataset_sha256=context.dataset_sha256,
        )
        for candidate_id, item in sorted(results.items())
        if candidate_id not in finalist_ids
    ]


def _assemble_candidates(
    settings: ExportSettings, context: RegistryContext, publication: Publication
) -> list[ModelCandidate]:
    candidates = [build_finalist_candidate(settings, context, publication)]
    if not context.selection.winner_is_default:
        candidates.append(build_default_reference_candidate(settings, context, publication))
    candidates.extend(build_non_finalist_candidates(settings, context))
    return candidates


def _require_ready_for_register(settings: ExportSettings, state: ExportState, selection: Stage2Selection) -> None:
    """Gates antes de publicar: mesmo vencedor, GGUF íntegro, paridade aprovada e latência medida."""
    if state.winner_run_id != selection.winner_run_id or state.version != settings.version:
        raise ExportBlockedError("O estado salvo não corresponde ao vencedor/versão informados; refaça as etapas.")
    gguf_path = _require_gguf(state)
    if state.parity is None or not state.parity.passed:
        raise ExportBlockedError("Paridade fp16 × GGUF ausente ou reprovada; export bloqueado.")
    if state.latency is None:
        raise ExportBlockedError("Latência em CPU não medida; execute o subcomando `latency` antes.")
    assert_version_available(settings, str(state.gguf_sha256))
    if compute_file_sha256(gguf_path) != state.gguf_sha256:
        raise ExportBlockedError("O GGUF em disco difere do gguf_sha256 do estado; refaça a etapa `gguf`.")
    expected_name = build_immutable_gguf_name(settings.candidate_id, settings.version, str(state.gguf_sha256))
    if state.gguf_filename != expected_name:
        raise ExportBlockedError("Nome do GGUF diverge do padrão imutável <candidate_id>-<version>-<sha8>.gguf.")


def run_register(settings: ExportSettings) -> list[Path]:
    """
    Calcula hashes, publica (se habilitado) e grava finalista, adapter padrão, não finalistas e Gemini.

    As entradas são validadas ANTES do primeiro upload (com `hf_revision=None`), então um erro de
    schema não deixa artefato publicado sem registro.
    """
    selection = select_runs(settings.stage2_json, settings.candidate_id)
    state = load_state(settings)
    _require_ready_for_register(settings, state, selection)
    context = _build_context(settings, selection, state)
    _assemble_candidates(settings, context, Publication())

    publication = _publish(settings, context)
    candidates = _assemble_candidates(settings, context, publication)
    return register_candidates(settings.registry_dir, candidates, include_gemini_reference=True)


# ------------------------------------------------------------------------------------------------
# Orquestração, pré-requisitos e CLI
# ------------------------------------------------------------------------------------------------
def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def inspect_prerequisites(settings: ExportSettings) -> dict[str, Any]:
    """Relatório não bloqueante do que existe nesta máquina (nunca imprime valores de segredo)."""
    source, binaries = _llama_dirs_from_settings(settings.llama_cpp_dir, settings.llama_bin_dir)
    search_dirs = _llama_search_dirs(binaries)
    gcs_ok = True
    try:
        assert_gcs_credentials_available(os.environ)
    except MissingCredentialsError:
        gcs_ok = False
    return {
        "llama_converter": bool(source and (source / "convert_hf_to_gguf.py").is_file()),
        "llama_quantize": _find_executable("llama-quantize", search_dirs) is not None,
        "llama_server": _find_executable("llama-server", search_dirs) is not None,
        "python_modules": {name: _module_available(name) for name in PYTHON_MODULES_REQUIRED},
        "hf_token_set": bool(os.environ.get("HF_TOKEN", "").strip()),
        "gcs_credentials": gcs_ok,
    }


def build_plan(settings: ExportSettings) -> dict[str, Any]:
    """Plano do `--dry-run`: vencedor, padrão, adapters, destinos e pré-requisitos, sem efeito colateral."""
    selection = select_runs(settings.stage2_json, settings.candidate_id)
    adapters = {
        run_id: all((settings.adapters_root / run_id / name).is_file() for name in ADAPTER_REQUIRED_FILES)
        for run_id in (selection.winner_run_id, selection.default_run_id)
    }
    return {
        "candidate_id": settings.candidate_id,
        "version": settings.version,
        "winner_run_id": selection.winner_run_id,
        "default_run_id": selection.default_run_id,
        "adapters_present": adapters,
        "steps": list(PIPELINE_STEPS),
        "upload": {"gcs": not settings.skip_upload, "hub": not settings.skip_hub, "bucket": settings.bucket},
        "prerequisites": inspect_prerequisites(settings),
    }


def run_all(settings: ExportSettings) -> Any:
    """Executa merge, gguf, parity, latency e register em sequência; `--dry-run` só devolve o plano."""
    if settings.dry_run:
        return build_plan(settings)
    for step in PIPELINE_STEPS:
        globals()[f"run_{step}"](settings)
    return None


def _build_arg_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--candidate-id", required=True)
    common.add_argument("--adapters-root", type=Path, required=True, help="Diretório com <run_id>/ do estágio 2.")
    common.add_argument("--stage2-json", type=Path, required=True, help="stage2_comparison.json do candidato.")
    common.add_argument("--version", required=True, help="Versão semântica imutável (ex.: v1.0.0).")
    common.add_argument("--registry-dir", type=Path, required=True)
    common.add_argument("--work-dir", type=Path, default=ExportSettings.work_dir)
    common.add_argument("--config", type=Path, default=ExportSettings.config_path, dest="config_path")
    common.add_argument("--data-dir", type=Path, default=ExportSettings.data_dir)
    common.add_argument("--triage-json", type=Path, default=ExportSettings.triage_json)
    common.add_argument("--llama-cpp-dir", type=Path, default=None, help="Clone do llama.cpp (conversor); env LLAMA_CPP_DIR.")
    common.add_argument("--llama-bin-dir", type=Path, default=None, help="Binários llama-quantize/llama-server; env LLAMA_BIN_DIR.")
    common.add_argument("--bucket", default=os.environ.get("HEALTHAI_LLM_BUCKET", DEFAULT_BUCKET))
    common.add_argument("--hub-namespace", default=os.environ.get("HF_NAMESPACE"))
    common.add_argument("--skip-upload", action="store_true", help="Não envia o GGUF ao bucket.")
    common.add_argument("--skip-hub", action="store_true", help="Não publica adapters no Hugging Face.")
    common.add_argument("--dry-run", action="store_true", help="Só imprime o plano e os pré-requisitos.")
    common.add_argument("--force", action="store_true", help="Refaz etapas já concluídas.")
    common.add_argument("--threads", type=int, default=None, help="Threads do llama-server (padrão: triage.cpu_threads).")
    common.add_argument("--conversion-factor", type=float, default=1.0, help="Fator local para Cloud Run.")
    common.add_argument("--port", type=int, default=DEFAULT_LLAMA_SERVER_PORT)
    common.add_argument("--pubmedqa-samples", type=int, default=None)
    common.add_argument("--format-samples", type=int, default=None)
    common.add_argument(
        "--quant", choices=SUPPORTED_GGUF_QUANTS, default=DEFAULT_GGUF_QUANT, help="Quantização do GGUF (etapa `gguf`)."
    )

    parser = argparse.ArgumentParser(description="Export por candidato: merge, GGUF, paridade, latência e registro.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in (*PIPELINE_STEPS, "all"):
        subparsers.add_parser(name, parents=[common], help=f"Etapa `{name}` do pipeline.")
    return parser


def _settings_from_args(args: argparse.Namespace) -> ExportSettings:
    return ExportSettings(
        candidate_id=args.candidate_id,
        version=args.version,
        adapters_root=args.adapters_root,
        stage2_json=args.stage2_json,
        registry_dir=args.registry_dir,
        work_dir=args.work_dir,
        config_path=args.config_path,
        data_dir=args.data_dir,
        triage_json=args.triage_json,
        llama_cpp_dir=args.llama_cpp_dir,
        llama_bin_dir=args.llama_bin_dir,
        bucket=args.bucket,
        hub_namespace=args.hub_namespace,
        skip_upload=args.skip_upload,
        skip_hub=args.skip_hub,
        dry_run=args.dry_run,
        force=args.force,
        threads=args.threads,
        conversion_factor=args.conversion_factor,
        port=args.port,
        pubmedqa_samples=args.pubmedqa_samples,
        format_samples=args.format_samples,
        quant=args.quant,
    )


def _redact(message: str) -> str:
    """Remove o valor de `HF_TOKEN` de qualquer mensagem antes de ir ao terminal."""
    token = os.environ.get("HF_TOKEN", "").strip()
    return message.replace(token, "***") if token else message


def _tolerate_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            continue


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada: `python -m finetuning.export_pipeline <subcomando> ...`."""
    _tolerate_console_encoding()
    args = _build_arg_parser().parse_args(argv)
    try:
        settings = _settings_from_args(args)
        command = "all" if settings.dry_run else args.command
        result = globals()[f"run_{command}"](settings)
    except (ExportError, ValueError, FileExistsError, FileNotFoundError) as error:
        print(f"[export_pipeline] {type(error).__name__}: {_redact(str(error))}", file=sys.stderr)
        return 1
    if isinstance(result, dict):
        print(json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
