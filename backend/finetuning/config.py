"""
==================================================================================================
MÓDULO: finetuning/config.py — Contratos Pydantic v2 de QLoRA, Triagem e HPO (F3, ADR-001)
==================================================================================================
Objetivo:
    Definir e validar de forma estrita (`extra="forbid"`) os contratos de configuração do treino
    QLoRA (`QLoRAConfig`), do estudo de HPO e triagem (`HPOConfig`) e do registro de ambiente
    (`TrainingEnvironmentRecord`), além dos carregadores YAML (`load_qlora_config`,
    `load_hpo_config`, `load_config`).

Regras:
    - ADR-001 Adendo 1/2: `compute_dtype` travado em `float32`, com `fp16=False`, `bf16=False` e
      `allow_tf32=False` no ranking comparativo para paridade numérica entre GPUs.
    - Pesos do score composto (`ScoreWeights`) devem somar exatamente 1.0 (tolerância 1e-6).
    - Fail-fast em parâmetros inválidos (`r <= 0`, `dropout` fora de `[0, 1)`, `low >= high`).
==================================================================================================
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCORE_WEIGHTS_TOLERANCE: Final[float] = 1e-6
VALID_TARGET_MODULE_PRESETS: Final[frozenset[str]] = frozenset({"attn", "all-linear"})


class _StrictModel(BaseModel):
    """Base Pydantic v2 que rejeita chaves desconhecidas em todos os blocos de configuração."""

    model_config = ConfigDict(extra="forbid")


class LoRAConfig(_StrictModel):
    """Hiperparâmetros do adaptador LoRA."""

    r: int = Field(..., gt=0)
    alpha: int = Field(..., gt=0)
    dropout: float = Field(..., ge=0.0, lt=1.0)
    target_modules: Literal["attn", "all-linear"] | list[str]
    use_rslora: bool = False

    @field_validator("target_modules")
    @classmethod
    def _validate_target_modules(
        cls, value: Literal["attn", "all-linear"] | list[str]
    ) -> Literal["attn", "all-linear"] | list[str]:
        """Aceita presets conhecidos ou lista não vazia de nomes de módulos."""
        if isinstance(value, str):
            if value not in VALID_TARGET_MODULE_PRESETS:
                raise ValueError(f"target_modules inválido: {value!r}")
            return value
        if not value or any(not isinstance(item, str) or not item.strip() for item in value):
            raise ValueError("target_modules em lista deve conter ao menos um módulo não vazio")
        return value


class QuantizationConfig(_StrictModel):
    """Configuração de quantização 4-bit (NF4/FP4) com compute_dtype fixo em float32."""

    load_in_4bit: bool = True
    quant_type: Literal["nf4", "fp4"] = "nf4"
    double_quant: bool = True
    compute_dtype: Literal["float32"] = "float32"


class TrainingConfig(_StrictModel):
    """Hiperparâmetros de treino SFT/QLoRA com precisão fp32 travada para paridade."""

    lr: float = Field(..., gt=0.0)
    epochs: int = Field(..., gt=0)
    batch_size: int = Field(..., gt=0)
    grad_accum: int = Field(..., gt=0)
    effective_batch_size: int = Field(..., gt=0)
    max_seq_length: int = Field(..., gt=0)
    eval_steps: int = Field(..., gt=0)
    early_stopping_patience: int = Field(..., gt=0)
    save_strategy: Literal["steps", "epoch", "no"] = "steps"
    save_steps: int = Field(..., gt=0)
    save_total_limit: int = Field(..., gt=0)
    resume_from_checkpoint: bool = True
    warmup_ratio: float = Field(..., ge=0.0, lt=1.0)
    scheduler: Literal["cosine", "linear", "constant"] = "cosine"
    weight_decay: float = Field(..., ge=0.0)
    neftune_noise_alpha: float = Field(..., ge=0.0)
    packing: bool = True
    fp16: Literal[False] = False
    bf16: Literal[False] = False
    allow_tf32: Literal[False] = False
    seed: int = 42


class BackendConfig(_StrictModel):
    """Seleção de backend de execução do treino."""

    use_unsloth: bool = False


class GPUBatchConfig(_StrictModel):
    """Micro-batch e acumulação de gradiente por perfil de GPU."""

    batch_size: int = Field(..., gt=0)
    grad_accum: int = Field(..., gt=0)


class TrainingEnvironmentConfig(_StrictModel):
    """Ambiente de treino e tabela de batch efetivo por GPU alvo."""

    kind: Literal["local", "colab", "kaggle"]
    gpu_target: str
    batch_size_by_gpu: dict[str, GPUBatchConfig]

    @field_validator("gpu_target")
    @classmethod
    def _gpu_target_not_blank(cls, value: str) -> str:
        """GPU alvo não pode ser vazia."""
        if not value.strip():
            raise ValueError("gpu_target não pode ser vazio")
        return value


class PathsConfig(_StrictModel):
    """Diretórios canônicos de dados, cache, adaptadores e pesos."""

    data_dir: str
    tokenized_cache_dir: str
    adapters_dir: str
    weights_dir: str
    hpo_dir: str
    triage_dir: str
    registry_dir: str


class QLoRAConfig(_StrictModel):
    """Configuração completa de um treino QLoRA."""

    base_model: str
    lora: LoRAConfig
    quantization: QuantizationConfig
    training: TrainingConfig
    backend: BackendConfig
    environment: TrainingEnvironmentConfig
    paths: PathsConfig

    @field_validator("base_model")
    @classmethod
    def _base_model_not_blank(cls, value: str) -> str:
        """Identificador do modelo base no HF Hub não pode ser vazio."""
        if not value.strip():
            raise ValueError("base_model não pode ser vazio")
        return value


class ModelPoolEntry(_StrictModel):
    """Metadados de um modelo candidato no pool da F3 (D1)."""

    hf_id: str
    license: str
    gated: bool
    enable_thinking: bool | None = None
    merge_system_into_user: bool = False

    @field_validator("hf_id", "license")
    @classmethod
    def _must_not_be_blank(cls, value: str) -> str:
        """ID do Hugging Face e licença são obrigatórios."""
        if not value.strip():
            raise ValueError("campo obrigatório não pode ser vazio")
        return value


class FloatRangeParam(_StrictModel):
    """Parâmetro contínuo (uniforme ou log-uniforme) do espaço de busca Optuna."""

    type: Literal["uniform", "log_uniform"]
    low: float
    high: float

    @model_validator(mode="after")
    def _validate_bounds(self) -> "FloatRangeParam":
        """Garante limite inferior estritamente menor que o superior (e positivo em log_uniform)."""
        if self.low >= self.high:
            raise ValueError(f"low ({self.low}) deve ser estritamente menor que high ({self.high})")
        if self.type == "log_uniform" and self.low <= 0.0:
            raise ValueError("log_uniform exige low > 0")
        return self


class CategoricalParam(_StrictModel):
    """Parâmetro categórico do espaço de busca Optuna."""

    type: Literal["categorical"]
    choices: list[int | float | bool | str]

    @field_validator("choices")
    @classmethod
    def _choices_not_empty(
        cls, value: list[int | float | bool | str]
    ) -> list[int | float | bool | str]:
        """Lista de escolhas categóricas não pode ser vazia."""
        if not value:
            raise ValueError("choices não pode ser vazia")
        return value


class SearchSpaceConfig(_StrictModel):
    """Espaço de busca fixo de 10 hiperparâmetros da D12."""

    learning_rate: FloatRangeParam
    lora_r: CategoricalParam
    lora_alpha_ratio: CategoricalParam
    use_rslora: CategoricalParam
    lora_dropout: CategoricalParam
    target_modules: CategoricalParam
    warmup_ratio: FloatRangeParam
    lr_scheduler_type: CategoricalParam
    weight_decay: CategoricalParam
    neftune_noise_alpha: CategoricalParam


class WarmStartTrial(_StrictModel):
    """Tentativa inicial enfileirada no Optuna antes da amostragem TPE."""

    learning_rate: float = Field(..., gt=0.0)
    lora_r: int = Field(..., gt=0)
    lora_alpha_ratio: int = Field(..., gt=0)
    use_rslora: bool
    lora_dropout: float = Field(..., ge=0.0, lt=1.0)
    target_modules: Literal["attn", "all-linear"]
    warmup_ratio: float = Field(..., ge=0.0, lt=1.0)
    lr_scheduler_type: Literal["cosine", "linear"]
    weight_decay: float = Field(..., ge=0.0)
    neftune_noise_alpha: float = Field(..., ge=0.0)


class ProxyConfig(_StrictModel):
    """Orçamento de baixa fidelidade do estágio 1 da HPO."""

    train_fraction: float = Field(..., gt=0.0, le=1.0)
    max_seq_length: int = Field(..., gt=0)
    max_steps: int = Field(..., gt=0)
    eval_steps: int = Field(..., gt=0)
    eval_subset_size: int = Field(..., gt=0)


class ScoreWeights(_StrictModel):
    """Pesos do score composto de seleção no estágio 2 (soma obrigatória = 1.0)."""

    eval_loss: float = Field(..., ge=0.0, le=1.0)
    pubmedqa_accuracy: float = Field(..., ge=0.0, le=1.0)
    format_compliance: float = Field(..., ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_sum_is_one(self) -> "ScoreWeights":
        """Os três pesos do score composto devem somar 1.0 dentro da tolerância numérica."""
        total = self.eval_loss + self.pubmedqa_accuracy + self.format_compliance
        if abs(total - 1.0) > SCORE_WEIGHTS_TOLERANCE:
            raise ValueError(f"score_weights deve somar 1.0 (recebido: {total:.6f})")
        return self


class Stage2Config(_StrictModel):
    """Regras de confirmação em fidelidade total e desempate do estágio 2."""

    top_k: int = Field(..., gt=0)
    score_weights: ScoreWeights
    tie_break_tolerance_pct: float = Field(..., ge=0.0)
    tie_breaker: Literal["min_lora_r"] = "min_lora_r"
    p040_eliminatory: bool = True
    pubmedqa_eval_max_samples: int = Field(..., gt=0)
    format_eval_max_samples: int = Field(..., gt=0)


class TriageConfig(_StrictModel):
    """Critérios pré-registrados da triagem inicial (estágio 0) do pool de 5 modelos."""

    max_latency_s: float = Field(..., gt=0.0)
    tie_margin: float = Field(..., ge=0.0)
    max_finalists: int = Field(..., gt=0)
    cpu_threads: int = Field(..., gt=0)


class DatasetApprovalConfig(_StrictModel):
    """Travas fail-closed que vinculam a F3 ao dataset aprovado na F2."""

    require_pii_gate_passed: bool = True
    require_dpo_audit_approved: bool = True
    test_sha256: str

    @field_validator("test_sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        """Exige hash SHA-256 hexadecimal completo de 64 caracteres."""
        cleaned = value.strip().lower()
        if len(cleaned) != 64 or any(ch not in "0123456789abcdef" for ch in cleaned):
            raise ValueError("test_sha256 deve ser um SHA-256 hexadecimal de 64 caracteres")
        return cleaned


class HPOConfig(_StrictModel):
    """Configuração completa do protocolo de triagem e HPO Optuna."""

    pool: dict[str, ModelPoolEntry]
    search_space: SearchSpaceConfig
    warm_start_trials: list[WarmStartTrial]
    n_trials: int = Field(..., gt=0)
    timeout_hours: float = Field(..., gt=0.0)
    proxy: ProxyConfig
    stage2: Stage2Config
    triage: TriageConfig
    parity_smoke_tolerance_pct: float = Field(..., ge=0.0)
    quantization_parity_tolerance_pct: float = Field(..., ge=0.0)
    colab_ai_features_disabled_required: bool = True
    dataset_approval: DatasetApprovalConfig
    storage_url: str
    study_name: str
    seed: int = 42

    @field_validator("pool")
    @classmethod
    def _pool_not_empty(cls, value: dict[str, ModelPoolEntry]) -> dict[str, ModelPoolEntry]:
        """Pool de candidatos deve conter ao menos um modelo."""
        if not value:
            raise ValueError("pool não pode ser vazio")
        return value


class TrainingEnvironmentRecord(_StrictModel):
    """Registro de hardware e ambiente gravado em `run_*.json` para rastreabilidade."""

    kind: Literal["local", "colab", "kaggle"]
    gpu_name: str
    cuda: str
    driver: str
    compute_dtype: Literal["float32"] = "float32"
    colab_ai_features_disabled: bool | None = None


def _read_yaml_mapping(path: str | Path) -> dict[str, Any]:
    """Lê um arquivo YAML e garante que o nó raiz seja um mapeamento."""
    config_path = Path(path)
    raw_content = config_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw_content)
    if not isinstance(parsed, dict):
        raise ValueError(f"Arquivo YAML {config_path} deve conter um objeto mapeado na raiz")
    return parsed


def load_qlora_config(path: str | Path) -> QLoRAConfig:
    """Carrega e valida `qlora_config.yaml` em `QLoRAConfig`."""
    return QLoRAConfig.model_validate(_read_yaml_mapping(path))


def load_hpo_config(path: str | Path) -> HPOConfig:
    """Carrega e valida `hpo_config.yaml` em `HPOConfig`."""
    return HPOConfig.model_validate(_read_yaml_mapping(path))


def load_config(path: str | Path) -> QLoRAConfig | HPOConfig:
    """Carrega um YAML de configuração detectando automaticamente se é QLoRA ou HPO."""
    data = _read_yaml_mapping(path)
    if "search_space" in data and "pool" in data:
        return HPOConfig.model_validate(data)
    if "base_model" in data and "lora" in data:
        return QLoRAConfig.model_validate(data)
    raise ValueError(
        f"Não foi possível inferir o tipo de configuração em {path}; "
        "esperado schema QLoRAConfig (base_model/lora) ou HPOConfig (pool/search_space)"
    )

