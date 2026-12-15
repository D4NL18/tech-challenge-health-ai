"""
==================================================================================================
MÓDULO: finetuning/train_qlora.py — Treino QLoRA, Reuso de Adapter e Artefatos de Run (F3, ADR-001)
==================================================================================================
Objetivo:
    Orquestrar o ciclo de treino QLoRA em conformidade com o ADR-001 (Adendos 1 e 2):
      - `build_model_and_tokenizer`: carrega o modelo base em 4-bit (NF4 + double quant) com
        `compute_dtype=float32` via `bitsandbytes` ou `unsloth`, ou o modelo minúsculo em CPU
        no modo `--smoke` (`hf-internal-testing/tiny-random-LlamaForCausalLM`, sem quantização).
      - `attach_adapter` / `detach_adapter`: anexa e remove adapters LoRA sobre o modelo base
        reutilizado entre tentativas da HPO, com limpeza de memória CUDA.
      - `build_trainer`: configura `SFTTrainer` com precisão `fp32` travada (`fp16=False`,
        `bf16=False`, `allow_tf32=False`), packing e `EarlyStoppingCallback`.
      - `train_once`: executa treino + avaliação + salvamento do adapter, retornando `RunResult`
        com `generate_fn` (geração greedy sobre o modelo treinado, para o estágio 2 da HPO; válida
        só até o `detach_adapter`).
      - `build_generate_fn`: closure de geração com o chat template de cada modelo do pool.
      - `resolve_resume_checkpoint`: seleciona numericamente o maior `checkpoint-<step>` para
        retomada automática de treinos longos.
      - `save_run_artifacts`: persiste `run_<id>.json` com `training_environment`, versões de
        dependências e verificação fail-closed contra vazamento de `HF_TOKEN` / prefixo `hf_`.

Regras:
    - Importação tardia para `torch`, `transformers`, `bitsandbytes`, `unsloth`, `peft`, `trl`
      e `datasets`, mantendo o módulo 100% importável e testável em CPU/CI sem GPU.
    - NUNCA logar ou gravar `HF_TOKEN` ou segredos em logs, artefatos ou exceções.
==================================================================================================
"""

from __future__ import annotations

import argparse
import gc
import importlib.metadata
import json
import re
import subprocess
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from finetuning import data_module
from finetuning.config import (
    LoRAConfig,
    ModelPoolEntry,
    QLoRAConfig,
    TrainingEnvironmentRecord,
    load_hpo_config,
    load_qlora_config,
)

SMOKE_MODEL_ID: Final[str] = "hf-internal-testing/tiny-random-LlamaForCausalLM"
SMOKE_MAX_STEPS: Final[int] = 2
# Limite de tokens gerados na avaliação do estágio 2. Os gabaritos mais longos de laudo/procedimento têm
# ~1.050 caracteres (~350 tokens) e a linha `Aviso:` fica no FIM do documento; com 256 tokens ela seria
# cortada e o formato reprovado por truncamento. 512 dá folga sem custo relevante (greedy para no EOS).
GENERATION_MAX_NEW_TOKENS: Final[int] = 512
DEFAULT_HPO_CONFIG_PATH: Final[Path] = Path(__file__).resolve().parent / "config" / "hpo_config.yaml"
ATTN_TARGET_MODULES: Final[list[str]] = ["q_proj", "k_proj", "v_proj", "o_proj"]
CHECKPOINT_DIR_PATTERN: Final[re.Pattern[str]] = re.compile(r"^checkpoint-(\d+)$")
SECRET_LEAK_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"hf_[A-Za-z0-9_]*"),
    re.compile(r"HF_TOKEN\s*=", re.IGNORECASE),
    re.compile(r"HUGGING_FACE_HUB_TOKEN\s*=", re.IGNORECASE),
)
TRACKED_PACKAGES: Final[tuple[str, ...]] = (
    "torch",
    "transformers",
    "peft",
    "trl",
    "bitsandbytes",
    "unsloth",
    "datasets",
    "optuna",
)


class RunResult(BaseModel):
    """Resumo estruturado e imutável do resultado de uma execução de treino (`train_once`)."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    eval_loss: float
    train_loss: float | None = None
    global_step: int = Field(..., ge=0)
    duration_seconds: float = Field(..., ge=0.0)
    adapter_dir: str | None = None
    resumed_from_checkpoint: str | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    # Gancho de geração do modelo recém-treinado (estágio 2 da HPO). Não serializável (closure sobre
    # o modelo vivo), por isso fora de `model_dump`/JSON e do `repr`. Só é válido enquanto o adapter
    # estiver anexado: após `detach_adapter` (ou ao liberar o modelo) a função fica inválida.
    generate_fn: Callable[[list[dict[str, str]]], str] | None = Field(
        default=None, exclude=True, repr=False
    )


def _enforce_fp32_parity(cfg: QLoRAConfig) -> None:
    """
    Garante paridade numérica ADR-001 (fp32 puro, sem fp16/bf16 e com TF32 explicitamente
    desligado em matmul e cuDNN).
    """
    if cfg.quantization.compute_dtype != "float32":
        raise ValueError(
            f"ADR-001 exige compute_dtype='float32'; recebido: {cfg.quantization.compute_dtype!r}"
        )
    if cfg.training.fp16 or cfg.training.bf16 or cfg.training.allow_tf32:
        raise ValueError("ADR-001 exige fp16=False, bf16=False e allow_tf32=False")

    try:
        import torch  # Importação tardia
    except ImportError:
        return

    if hasattr(torch.backends, "cuda") and hasattr(torch.backends.cuda, "matmul"):
        torch.backends.cuda.matmul.allow_tf32 = False
    if hasattr(torch.backends, "cudnn"):
        torch.backends.cudnn.allow_tf32 = False


def _ensure_pad_token(tokenizer: Any) -> Any:
    """Define `pad_token = eos_token` quando o tokenizer base não possui token de padding."""
    if getattr(tokenizer, "pad_token", None) is None and getattr(tokenizer, "eos_token", None) is not None:
        tokenizer.pad_token = tokenizer.eos_token
    return tokenizer


def _resolve_target_modules(target_modules: str | list[str]) -> str | list[str]:
    """Traduz o preset `attn` para a lista explícita de projeções ou retorna `all-linear`/lista."""
    if target_modules == "attn":
        return list(ATTN_TARGET_MODULES)
    return target_modules


def build_model_and_tokenizer(
    cfg: QLoRAConfig,
    *,
    smoke: bool = False,
) -> tuple[Any, Any]:
    """
    Carrega o modelo base e tokenizer conforme a configuração QLoRA ou modo `--smoke`.

    - `smoke=True`: carrega `hf-internal-testing/tiny-random-LlamaForCausalLM` em CPU, fp32,
      sem quantização, para validação rápida em CI.
    - `smoke=False`: carrega o modelo em 4-bit NF4/FP4 com `compute_dtype=torch.float32` via
      `bitsandbytes` + `peft` (ou `unsloth` quando `cfg.backend.use_unsloth=True`).
    """
    _enforce_fp32_parity(cfg)

    import torch  # Importação tardia
    from transformers import AutoModelForCausalLM, AutoTokenizer  # Importação tardia

    if smoke:
        tokenizer = AutoTokenizer.from_pretrained(SMOKE_MODEL_ID)
        _ensure_pad_token(tokenizer)
        model = AutoModelForCausalLM.from_pretrained(
            SMOKE_MODEL_ID,
            torch_dtype=torch.float32,
            device_map=None,
        )
        model.to("cpu")
        return model, tokenizer

    if cfg.backend.use_unsloth:
        from unsloth import FastLanguageModel  # Importação tardia

        model, tokenizer = FastLanguageModel.from_pretrained(
            model_name=cfg.base_model,
            max_seq_length=cfg.training.max_seq_length,
            dtype=torch.float32,
            load_in_4bit=cfg.quantization.load_in_4bit,
        )
        _ensure_pad_token(tokenizer)
        return model, tokenizer

    from peft import prepare_model_for_kbit_training  # Importação tardia
    from transformers import BitsAndBytesConfig  # Importação tardia

    bnb_config = BitsAndBytesConfig(
        load_in_4bit=cfg.quantization.load_in_4bit,
        bnb_4bit_quant_type=cfg.quantization.quant_type,
        bnb_4bit_use_double_quant=cfg.quantization.double_quant,
        bnb_4bit_compute_dtype=torch.float32,
    )
    tokenizer = AutoTokenizer.from_pretrained(cfg.base_model)
    _ensure_pad_token(tokenizer)
    model = AutoModelForCausalLM.from_pretrained(
        cfg.base_model,
        quantization_config=bnb_config,
        torch_dtype=torch.float32,
        device_map="auto",
    )
    model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=True)
    return model, tokenizer


def attach_adapter(
    model: Any,
    lora_cfg: LoRAConfig,
    *,
    adapter_name: str = "default",
) -> Any:
    """
    Anexa um adapter LoRA ao modelo base quantizado, permitindo reutilizar o mesmo modelo base
    em memória entre tentativas consecutivas da HPO.
    """
    from peft import LoraConfig, PeftModel, get_peft_model  # Importação tardia

    peft_config = LoraConfig(
        r=lora_cfg.r,
        lora_alpha=lora_cfg.alpha,
        lora_dropout=lora_cfg.dropout,
        target_modules=_resolve_target_modules(lora_cfg.target_modules),
        use_rslora=lora_cfg.use_rslora,
        bias="none",
        task_type="CAUSAL_LM",
    )
    if isinstance(model, PeftModel):
        model.add_adapter(adapter_name, peft_config)
        model.set_adapter(adapter_name)
        return model
    return get_peft_model(model, peft_config, adapter_name=adapter_name)


def detach_adapter(
    model: Any,
    *,
    adapter_name: str = "default",
) -> Any:
    """
    Remove o adapter ativo do modelo base e força coleta de lixo + limpeza de cache CUDA
    para reduzir fragmentação de VRAM entre tentativas da HPO.
    """
    base_model = model
    if hasattr(base_model, "delete_adapter"):
        try:
            base_model.delete_adapter(adapter_name)
        except ValueError:
            pass
    if hasattr(base_model, "unload"):
        base_model = base_model.unload()

    gc.collect()
    try:
        import torch  # Importação tardia

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except ImportError:
        pass
    return base_model


def resolve_resume_checkpoint(
    output_dir: str | Path,
    *,
    resume_from_checkpoint: bool = True,
) -> str | None:
    """
    Localiza o diretório `checkpoint-<step>` de maior passo numérico dentro de `output_dir`.

    Retorna `None` quando `resume_from_checkpoint=False`, quando o diretório não existe ou quando
    não há checkpoints válidos.
    """
    if not resume_from_checkpoint:
        return None
    root = Path(output_dir)
    if not root.exists() or not root.is_dir():
        return None

    candidates: list[tuple[int, Path]] = []
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        match = CHECKPOINT_DIR_PATTERN.match(entry.name)
        if match is not None:
            candidates.append((int(match.group(1)), entry))

    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return str(candidates[-1][1])


def _extract_dataset_splits(dataset: Any) -> tuple[Any, Any]:
    """Extrai `(train_ds, eval_ds)` de um mapeamento ou DatasetDict."""
    if isinstance(dataset, Mapping):
        train_ds = dataset.get("train")
        eval_ds = dataset.get("val", dataset.get("eval"))
        return train_ds, eval_ds
    return dataset, None


def _to_hf_dataset_if_list(split: Any) -> Any:
    """Converte lista de dicionários para `datasets.Dataset` sob demanda (importação tardia)."""
    if not isinstance(split, list):
        return split
    from datasets import Dataset  # Importação tardia

    return Dataset.from_list(split)


def build_trainer(
    cfg: QLoRAConfig,
    model: Any,
    tokenizer: Any,
    dataset: Any,
    *,
    output_dir: str | Path,
    callbacks: Sequence[Any] | None = None,
    smoke: bool = False,
    max_steps: int | None = None,
) -> Any:
    """
    Constrói um `SFTTrainer` configurado com fp32 travado (ADR-001), packing e early stopping.

    Em modo `smoke=True`, executa em CPU por `SMOKE_MAX_STEPS` (2 passos) sem salvar checkpoints
    intermediários.
    """
    _enforce_fp32_parity(cfg)

    from transformers import EarlyStoppingCallback  # Importação tardia
    from trl import SFTConfig, SFTTrainer  # Importação tardia

    train_raw, eval_raw = _extract_dataset_splits(dataset)
    train_ds = _to_hf_dataset_if_list(train_raw)
    eval_ds = _to_hf_dataset_if_list(eval_raw) if eval_raw is not None else None

    # O transformers atual chama hooks como `on_init_end` em todo callback; objetos que não herdam
    # de `TrainerCallback` (ex.: `OptunaPruningCallback`) expõem `as_hf_callback()` para adaptar.
    trainer_callbacks = [
        callback.as_hf_callback() if hasattr(callback, "as_hf_callback") else callback
        for callback in (callbacks or [])
    ]
    if not smoke and eval_ds is not None:
        trainer_callbacks.append(
            EarlyStoppingCallback(early_stopping_patience=cfg.training.early_stopping_patience)
        )

    common_kwargs: dict[str, Any] = {
        "output_dir": str(output_dir),
        "learning_rate": cfg.training.lr,
        "seed": cfg.training.seed,
        "fp16": False,
        "bf16": False,
        "tf32": False,
        "report_to": "none",
        "logging_steps": 1 if smoke else max(1, cfg.training.eval_steps // 2),
    }

    if smoke:
        sft_args = SFTConfig(
            **common_kwargs,
            max_steps=SMOKE_MAX_STEPS,
            per_device_train_batch_size=1,
            per_device_eval_batch_size=1,
            gradient_accumulation_steps=1,
            save_strategy="no",
            eval_strategy="no",
            use_cpu=True,
            packing=False,
        )
    else:
        import inspect

        sft_params = inspect.signature(SFTConfig.__init__).parameters
        extra_kwargs: dict[str, Any] = {}
        if max_steps is not None and max_steps > 0:
            extra_kwargs["max_steps"] = int(max_steps)
        if "warmup_ratio" in sft_params:
            extra_kwargs["warmup_ratio"] = cfg.training.warmup_ratio
        elif "warmup_steps" in sft_params:
            extra_kwargs["warmup_steps"] = cfg.training.warmup_ratio
        if "max_length" in sft_params:
            extra_kwargs["max_length"] = cfg.training.max_seq_length
        elif "max_seq_length" in sft_params:
            extra_kwargs["max_seq_length"] = cfg.training.max_seq_length

        sft_args = SFTConfig(
            **common_kwargs,
            **extra_kwargs,
            num_train_epochs=cfg.training.epochs,
            per_device_train_batch_size=cfg.training.batch_size,
            per_device_eval_batch_size=cfg.training.batch_size,
            gradient_accumulation_steps=cfg.training.grad_accum,
            eval_strategy="steps" if eval_ds is not None else "no",
            eval_steps=cfg.training.eval_steps if eval_ds is not None else None,
            save_strategy=cfg.training.save_strategy,
            save_steps=cfg.training.save_steps,
            save_total_limit=cfg.training.save_total_limit,
            load_best_model_at_end=eval_ds is not None and cfg.training.save_strategy != "no",
            metric_for_best_model="eval_loss" if eval_ds is not None else None,
            greater_is_better=False if eval_ds is not None else None,
            lr_scheduler_type=cfg.training.scheduler,
            weight_decay=cfg.training.weight_decay,
            neftune_noise_alpha=cfg.training.neftune_noise_alpha or None,
            packing=cfg.training.packing,
        )

    return SFTTrainer(
        model=model,
        args=sft_args,
        train_dataset=train_ds,
        eval_dataset=eval_ds,
        processing_class=tokenizer,
        callbacks=trainer_callbacks,
    )


def _extract_eval_loss(trainer: Any, eval_metrics: Mapping[str, Any] | None) -> float:
    """Extrai `eval_loss` das métricas de avaliação ou do histórico de logs do trainer."""
    if eval_metrics and "eval_loss" in eval_metrics:
        return float(eval_metrics["eval_loss"])

    state = getattr(trainer, "state", None)
    log_history = getattr(state, "log_history", None) or []
    for entry in reversed(log_history):
        if isinstance(entry, Mapping) and "eval_loss" in entry:
            return float(entry["eval_loss"])
    return float("nan")


def _resolve_gpu_batch_config(cfg: QLoRAConfig, *, smoke: bool = False) -> QLoRAConfig:
    """Ajusta `(batch_size, grad_accum)` conforme a GPU detectada mantendo o batch efetivo."""
    if smoke or not cfg.environment.batch_size_by_gpu:
        return cfg
    try:
        import torch

        if not torch.cuda.is_available():
            return cfg
        gpu_name = torch.cuda.get_device_name(0).upper().replace("-", " ")
    except Exception:
        return cfg

    for key, profile in cfg.environment.batch_size_by_gpu.items():
        tokens = key.upper().replace("_", " ").split()
        if tokens and all(tok in gpu_name for tok in tokens):
            if cfg.training.batch_size == profile.batch_size and cfg.training.grad_accum == profile.grad_accum:
                return cfg
            payload = cfg.model_dump()
            payload["training"]["batch_size"] = profile.batch_size
            payload["training"]["grad_accum"] = profile.grad_accum
            return QLoRAConfig.model_validate(payload)
    return cfg


def _resolve_model_entry(cfg: QLoRAConfig) -> ModelPoolEntry | None:
    """
    Localiza no pool de `hpo_config.yaml` a entrada do `cfg.base_model` (para o template de chat).

    Retorna `None` quando o modelo não pertence ao pool; nesse caso vale o template do tokenizer.
    """
    pool = load_hpo_config(DEFAULT_HPO_CONFIG_PATH).pool
    return next((entry for entry in pool.values() if entry.hf_id == cfg.base_model), None)


def _prepare_dataset_for_model(dataset: Any, model_entry: ModelPoolEntry | None) -> Any:
    """
    Funde `system` no `user` dos splits em lista quando o modelo exige (Gemma/Tucano).

    O `SFTTrainer` aplica o template do tokenizer sozinho; sem isso, templates que rejeitam `system`
    quebram no treino. Idempotente (registros já preparados não têm mais `system`) e sem mutar a entrada.
    """
    if model_entry is None or not isinstance(dataset, Mapping):
        return dataset
    return {
        split_name: (
            data_module.prepare_records_for_model(split, model_entry)
            if isinstance(split, list)
            else split
        )
        for split_name, split in dataset.items()
    }


def _render_generation_prompt(
    prompt_messages: list[dict[str, str]],
    tokenizer: Any,
    model_entry: ModelPoolEntry | None,
) -> str:
    """
    Renderiza o prompt de geração com o template do modelo (`add_generation_prompt=True`).

    Usa `apply_model_chat_template` (Qwen3 com `enable_thinking=False`; Gemma/Tucano com `system`
    mesclado no `user`). Sem entrada no pool e sem template no tokenizer (modelo do smoke), cai num
    formato textual simples.
    """
    if model_entry is not None:
        return str(
            data_module.apply_model_chat_template(
                prompt_messages, model_entry, tokenizer, tokenize=False, add_generation_prompt=True
            )
        )
    if getattr(tokenizer, "chat_template", None):
        return str(
            tokenizer.apply_chat_template(prompt_messages, tokenize=False, add_generation_prompt=True)
        )
    plain_lines = [f"{message['role']}: {message['content']}" for message in prompt_messages]
    return "\n".join([*plain_lines, "assistant:"])


def build_generate_fn(
    model: Any,
    tokenizer: Any,
    model_entry: ModelPoolEntry | None,
    *,
    max_new_tokens: int = GENERATION_MAX_NEW_TOKENS,
) -> Callable[[list[dict[str, str]]], str]:
    """
    Cria o closure de geração greedy (`do_sample=False`) sobre o modelo treinado, com o adapter ativo.

    O closure é preguiçoso: nada é carregado nem calculado até a primeira chamada. Ele fica inválido
    depois de `detach_adapter` (ou de liberar o modelo), então deve ser usado logo após o treino.
    Mantém fp32/TF32 desligado (nenhum autocast) e restaura o modo de treino do modelo ao terminar.
    """

    def generate_fn(prompt_messages: list[dict[str, str]]) -> str:
        import torch  # Importação tardia

        prompt_text = _render_generation_prompt(prompt_messages, tokenizer, model_entry)
        # O template já inclui BOS/tokens especiais; `add_special_tokens=False` evita duplicá-los.
        encoded = tokenizer(prompt_text, return_tensors="pt", add_special_tokens=False)
        device = getattr(model, "device", None)
        if device is not None:
            encoded = encoded.to(device)
        prompt_length = int(encoded["input_ids"].shape[-1])

        was_training = bool(getattr(model, "training", False))
        model.eval()
        try:
            with torch.inference_mode():
                output_ids = model.generate(
                    **encoded,
                    do_sample=False,
                    max_new_tokens=max_new_tokens,
                    use_cache=True,
                    pad_token_id=tokenizer.pad_token_id,
                )
        finally:
            if was_training:
                model.train()
        return str(tokenizer.decode(output_ids[0][prompt_length:], skip_special_tokens=True)).strip()

    return generate_fn


def train_once(
    cfg: QLoRAConfig,
    dataset: Any,
    *,
    output_dir: str | Path | None = None,
    callbacks: Sequence[Any] | None = None,
    smoke: bool = False,
    model: Any | None = None,
    tokenizer: Any | None = None,
    run_id: str | None = None,
    max_steps: int | None = None,
) -> RunResult:
    """
    Executa um ciclo completo de treino + avaliação e salva o adapter resultante.

    Aceita `model` e `tokenizer` pré-carregados (para reuso em HPO) ou carrega via
    `build_model_and_tokenizer(cfg, smoke=smoke)`.
    """
    cfg = _resolve_gpu_batch_config(cfg, smoke=smoke)
    _enforce_fp32_parity(cfg)

    resolved_run_id = run_id or datetime.now(timezone.utc).strftime("run_%Y%m%dT%H%M%SZ")
    resolved_output = Path(output_dir) if output_dir is not None else Path(cfg.paths.adapters_dir) / resolved_run_id
    resolved_output.mkdir(parents=True, exist_ok=True)

    model_entry = None if smoke else _resolve_model_entry(cfg)
    dataset = _prepare_dataset_for_model(dataset, model_entry)

    if model is None or tokenizer is None:
        model, tokenizer = build_model_and_tokenizer(cfg, smoke=smoke)

    if not smoke and not hasattr(model, "peft_config"):
        model = attach_adapter(model, cfg.lora)

    resume_ckpt = resolve_resume_checkpoint(
        resolved_output,
        resume_from_checkpoint=cfg.training.resume_from_checkpoint and not smoke,
    )
    trainer = build_trainer(
        cfg,
        model,
        tokenizer,
        dataset,
        output_dir=resolved_output,
        callbacks=callbacks,
        smoke=smoke,
        max_steps=max_steps,
    )

    started_at = time.perf_counter()
    train_output = trainer.train(resume_from_checkpoint=resume_ckpt)
    eval_metrics: dict[str, Any] = {}
    if hasattr(trainer, "evaluate"):
        evaluated = trainer.evaluate()
        if isinstance(evaluated, Mapping):
            eval_metrics = dict(evaluated)
    duration_seconds = max(0.0, time.perf_counter() - started_at)

    adapter_path = resolved_output / "adapter"
    if hasattr(trainer, "save_model"):
        trainer.save_model(str(adapter_path))

    eval_loss = _extract_eval_loss(trainer, eval_metrics)
    train_loss_raw = getattr(train_output, "training_loss", None)
    global_step = int(
        getattr(train_output, "global_step", None)
        or getattr(getattr(trainer, "state", None), "global_step", 0)
    )

    combined_metrics = dict(eval_metrics)
    if train_loss_raw is not None:
        combined_metrics["train_loss"] = float(train_loss_raw)

    # Gera sobre o modelo do trainer (já com o melhor checkpoint carregado, se houver) e adapter ativo.
    trained_model = getattr(trainer, "model", None)
    generate_fn = build_generate_fn(
        model if trained_model is None else trained_model, tokenizer, model_entry
    )

    return RunResult(
        run_id=resolved_run_id,
        eval_loss=eval_loss,
        train_loss=float(train_loss_raw) if train_loss_raw is not None else None,
        global_step=global_step,
        duration_seconds=duration_seconds,
        adapter_dir=str(adapter_path) if adapter_path.exists() else None,
        resumed_from_checkpoint=resume_ckpt,
        metrics=combined_metrics,
        generate_fn=generate_fn,
    )


def _assert_no_secrets_in_payload(serialized_json: str) -> None:
    """
    Bloqueio fail-closed (Audit #21): impede gravação de `run_*.json` caso qualquer padrão de
    token do Hugging Face (`hf_...` ou `HF_TOKEN=`) seja detectado no payload.
    """
    for pattern in SECRET_LEAK_PATTERNS:
        if pattern.search(serialized_json):
            raise ValueError(
                "Possível vazamento de segredo (HF_TOKEN / prefixo hf_) detectado no artefato "
                "run_*.json; gravação bloqueada por política fail-closed."
            )


def _collect_installed_versions() -> dict[str, str]:
    """Coleta versões das bibliotecas de treino via metadata sem importar módulos pesados."""
    versions: dict[str, str] = {}
    for pkg in TRACKED_PACKAGES:
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            versions[pkg] = "not_installed"
    return versions


def _get_current_git_sha() -> str:
    """Retorna o commit SHA curto do repositório atual ou `'unknown'` fora de um repo git."""
    try:
        output = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
        return output.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def save_run_artifacts(
    *,
    run_id: str,
    output_dir: str | Path,
    cfg: QLoRAConfig,
    metrics: Mapping[str, Any],
    training_environment: TrainingEnvironmentRecord | Mapping[str, Any],
    metadata: Mapping[str, Any] | None = None,
) -> Path:
    """
    Grava `run_<run_id>.json` contendo configuração, métricas, ambiente de treino, versões e
    metadados, após validação fail-closed contra vazamento de segredos (`hf_` / `HF_TOKEN=`).
    """
    env_payload = (
        training_environment.model_dump(mode="json")
        if isinstance(training_environment, BaseModel)
        else dict(training_environment)
    )
    payload: dict[str, Any] = {
        "run_id": run_id,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "git_sha": _get_current_git_sha(),
        "config": cfg.model_dump(mode="json"),
        "metrics": dict(metrics),
        "training_environment": env_payload,
        "metadata": dict(metadata or {}),
        "versions": _collect_installed_versions(),
    }

    serialized = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True)
    _assert_no_secrets_in_payload(serialized)

    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    artifact_path = target_dir / f"run_{run_id}.json"
    artifact_path.write_text(serialized + "\n", encoding="utf-8")
    return artifact_path


def _build_cli_parser() -> argparse.ArgumentParser:
    """Constrói o parser CLI para execução offline e modo `--smoke`."""
    parser = argparse.ArgumentParser(
        description="Treino QLoRA da Fase 3 (ADR-001, compute_dtype=float32).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("finetuning/config/qlora_config.yaml"),
        help="Caminho para o arquivo qlora_config.yaml.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Diretório contendo train.jsonl e val.jsonl (default: cfg.paths.data_dir).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Diretório de saída para checkpoints, adapter e run_<id>.json.",
    )
    parser.add_argument(
        "--run-id",
        type=str,
        default=None,
        help="Identificador do run (default: timestamp UTC).",
    )
    parser.add_argument(
        "--candidate",
        "--candidate-id",
        dest="candidate_id",
        type=str,
        default=None,
        help="Identificador do candidato no pool de hpo_config.yaml (sobrescreve base_model).",
    )
    parser.add_argument(
        "--hpo-config",
        type=Path,
        default=Path("finetuning/config/hpo_config.yaml"),
        help="Caminho para hpo_config.yaml (usado quando --candidate é informado).",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help="Limita o número de passos de treino (ex.: 20 para parity_smoke).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Sobrescreve a semente aleatória do treino.",
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Executa smoke em CPU com tiny-random-LlamaForCausalLM (2 passos, sem quantização).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada CLI do treino QLoRA."""
    args = _build_cli_parser().parse_args(argv)
    cfg = load_qlora_config(args.config)
    if args.candidate_id or args.seed is not None:
        payload = cfg.model_dump()
        if args.candidate_id:
            from finetuning.config import load_hpo_config

            hpo_cfg = load_hpo_config(args.hpo_config)
            if args.candidate_id not in hpo_cfg.pool:
                raise ValueError(f"candidate_id desconhecido no pool: {args.candidate_id!r}")
            payload["base_model"] = hpo_cfg.pool[args.candidate_id].hf_id
        if args.seed is not None:
            payload["training"]["seed"] = int(args.seed)
        cfg = QLoRAConfig.model_validate(payload)

    if args.smoke:
        smoke_records = [
            {"text": "Pergunta clínica de smoke. Resposta estruturada de validação."},
            {"text": "Protocolo clínico de smoke. Conduta educacional supervisionada."},
        ]
        dataset: dict[str, Any] = {"train": smoke_records, "val": smoke_records}
    else:
        from finetuning.data_module import load_splits

        data_dir = args.data_dir or Path(cfg.paths.data_dir)
        dataset = load_splits(data_dir, include_test=False)

    result = train_once(
        cfg,
        dataset,
        output_dir=args.output_dir,
        smoke=args.smoke,
        run_id=args.run_id,
        max_steps=args.max_steps,
    )
    env_record = TrainingEnvironmentRecord(
        kind="local",
        gpu_name="CPU_SMOKE" if args.smoke else cfg.environment.gpu_target,
        cuda="none" if args.smoke else "auto",
        driver="none" if args.smoke else "auto",
        compute_dtype="float32",
    )
    artifact_dir = args.output_dir or Path(cfg.paths.weights_dir)
    save_run_artifacts(
        run_id=result.run_id,
        output_dir=artifact_dir,
        cfg=cfg,
        metrics=result.metrics,
        training_environment=env_record,
        metadata={"smoke": args.smoke, "global_step": result.global_step},
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
