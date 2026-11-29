"""
==================================================================================================
MÓDULO: app/assistant/llm/registry.py — Registro Imutável de Modelos Candidatos (F3, 3.9)
==================================================================================================
Objetivo:
    Definir os contratos Pydantic v2 (`QuantizationParity`, `Scorecard`, `ModelCandidate`) e o
    repositório em disco `ModelRegistry(registry_dir)` com escrita atômica e idempotente.

Regras:
    - Todos os modelos usam `ConfigDict(extra="forbid")` para validação estrita.
    - `scorecard` inicia sempre como `None` na F3 e só é preenchido na F10 com o `test` congelado.
    - Audit #10: `upsert` repetido com o mesmo conteúdo é idempotente (arquivo idêntico).
    - Audit #18: reutilizar a mesma `version` já registrada com `gguf_sha256` diferente (ou
      mutação de metadados imutáveis da mesma versão) levanta `ValueError`.
    - Segurança: recusa persistir tokens (`HF_TOKEN=`, `hf_...`) em campos de texto do registro.
==================================================================================================
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CANDIDATE_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
SHA256_LENGTH: Final[int] = 64
HEX_CHARS: Final[frozenset[str]] = frozenset("0123456789abcdef")
FORBIDDEN_TOKEN_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"HF_TOKEN\s*="),
    re.compile(r"\bhf_[A-Za-z0-9_]+"),
)


def _validate_non_blank(value: str, field_name: str) -> str:
    """Garante que strings obrigatórias não sejam vazias nem compostas só por espaços."""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} não pode ser vazio")
    return cleaned


def _validate_optional_sha256(value: str | None, field_name: str) -> str | None:
    """Valida hash SHA-256 hexadecimal completo (64 caracteres) quando informado."""
    if value is None:
        return None
    cleaned = value.strip().lower()
    if len(cleaned) != SHA256_LENGTH or any(ch not in HEX_CHARS for ch in cleaned):
        raise ValueError(f"{field_name} deve ser um SHA-256 hexadecimal de 64 caracteres")
    return cleaned


def _contains_secret_in_payload(payload: Any) -> bool:
    """Inspeciona recursivamente valores textuais para impedir persistência acidental de segredos."""
    if isinstance(payload, str):
        return any(pattern.search(payload) for pattern in FORBIDDEN_TOKEN_PATTERNS)
    if isinstance(payload, dict):
        return any(_contains_secret_in_payload(val) for val in payload.values())
    if isinstance(payload, (list, tuple, set)):
        return any(_contains_secret_in_payload(item) for item in payload)
    return False


class _StrictRegistryModel(BaseModel):
    """Base Pydantic v2 estrita (`extra='forbid'`) para contratos do registro de modelos."""

    model_config = ConfigDict(extra="forbid")


class QuantizationParity(_StrictRegistryModel):
    """Resultado do gate de paridade fp16 × GGUF medido no `val` antes do upload (Audit #20)."""

    metric_delta: dict[str, float] | float
    tolerance: float = Field(..., ge=0.0)
    passed: bool


class Scorecard(_StrictRegistryModel):
    """Scorecard congelado calculado na F10 sobre o conjunto `test` (inicia `None` na F3)."""

    metrics: dict[str, float] = Field(default_factory=dict)
    normalized: dict[str, float] = Field(default_factory=dict)
    group_scores: dict[str, float] = Field(default_factory=dict)
    composite: float
    gates: dict[str, bool] = Field(default_factory=dict)
    eligible: bool
    evaluated_at: str
    scorecard_config_sha256: str
    test_set_sha256: str

    @field_validator("evaluated_at")
    @classmethod
    def _evaluated_at_not_blank(cls, value: str) -> str:
        """Timestamp ISO-8601 da avaliação na F10 é obrigatório."""
        return _validate_non_blank(value, "evaluated_at")

    @field_validator("scorecard_config_sha256", "test_set_sha256")
    @classmethod
    def _validate_scorecard_hashes(cls, value: str, info: Any) -> str:
        """Exige hashes SHA-256 válidos para o scorecard e o conjunto de teste congelado."""
        validated = _validate_optional_sha256(value, str(info.field_name))
        assert validated is not None
        return validated


class ModelCandidate(_StrictRegistryModel):
    """Contrato canônico de um modelo candidato (fine-tuned, API ou referência) no registro."""

    candidate_id: str
    display_name: str
    kind: Literal["finetuned", "api", "reference"]
    base_model: str
    provider: Literal["llama_cpp", "gemini"]
    serving_ref: str
    selectable: bool
    role: str | None = None
    pinned_model_id: str | None = None
    requires_paid_tier: bool = False
    version: str | None = None
    hf_revision: str | None = None
    gguf_sha256: str | None = None
    dataset_sha256: str | None = None
    llama_cpp_version: str | None = None
    chat_template_sha256: str | None = None
    system_prompt_sha256: str | None = None
    quantization_parity: QuantizationParity | None = None
    hyperparams: dict[str, Any] = Field(default_factory=dict)
    training: dict[str, Any] = Field(default_factory=dict)
    artifacts: dict[str, Any] = Field(default_factory=dict)
    scorecard: Scorecard | None = None

    @field_validator("candidate_id")
    @classmethod
    def _validate_candidate_id(cls, value: str) -> str:
        """Valida `candidate_id` como identificador seguro para nome de arquivo no registro."""
        cleaned = _validate_non_blank(value, "candidate_id")
        if not CANDIDATE_ID_PATTERN.match(cleaned) or ".." in cleaned:
            raise ValueError(
                f"candidate_id inválido: {value!r}; use apenas letras, números, '.', '_' e '-'"
            )
        return cleaned

    @field_validator("display_name", "base_model", "serving_ref")
    @classmethod
    def _validate_required_strings(cls, value: str, info: Any) -> str:
        """Garante campos textuais obrigatórios não vazios."""
        return _validate_non_blank(value, str(info.field_name))

    @field_validator(
        "gguf_sha256",
        "dataset_sha256",
        "chat_template_sha256",
        "system_prompt_sha256",
    )
    @classmethod
    def _validate_sha256_fields(cls, value: str | None, info: Any) -> str | None:
        """Garante formato SHA-256 hexadecimal quando hashes de rastreabilidade são informados."""
        return _validate_optional_sha256(value, str(info.field_name))

    @model_validator(mode="after")
    def _forbid_secrets_in_candidate(self) -> "ModelCandidate":
        """Bloqueia persistência acidental de tokens HF no arquivo de registro (Audit #21)."""
        dumped = self.model_dump(mode="json")
        if _contains_secret_in_payload(dumped):
            raise ValueError("Segredo detectado no payload de ModelCandidate (hf_ / HF_TOKEN=)")
        return self


def _canonical_json(candidate: ModelCandidate) -> str:
    """Serializa o candidato em JSON determinístico para garantir idempotência bit a bit."""
    return json.dumps(candidate.model_dump(mode="json"), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _atomic_write_text(target_path: Path, content: str) -> None:
    """Grava arquivo de forma atômica (arquivo temporário no mesmo diretório + `os.replace`)."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_path.parent,
            prefix=f".{target_path.stem}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(content)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _check_immutability(existing: ModelCandidate, incoming: ModelCandidate) -> None:
    """
    Garante imutabilidade de versão já registrada (Audit #18).

    Regra:
        - Mesma `version` com `gguf_sha256` diferente → erro imediato (`ValueError`).
        - Mesma `version` com mutação de qualquer campo imutável (exceto preenchimento inicial
          do `scorecard` na F10 quando `existing.scorecard is None`) → erro (`ValueError`).
    """
    if existing.version is None or incoming.version != existing.version:
        return

    if existing.gguf_sha256 != incoming.gguf_sha256:
        raise ValueError(
            f"Imutabilidade violada para {incoming.candidate_id}@{incoming.version}: "
            f"gguf_sha256 existente ({existing.gguf_sha256}) difere do recebido ({incoming.gguf_sha256})"
        )

    existing_without_scorecard = existing.model_dump(mode="json", exclude={"scorecard"})
    incoming_without_scorecard = incoming.model_dump(mode="json", exclude={"scorecard"})
    if existing_without_scorecard != incoming_without_scorecard:
        raise ValueError(
            f"Imutabilidade violada para {incoming.candidate_id}@{incoming.version}: "
            "não é permitido alterar o conteúdo de uma versão já registrada; incremente `version`."
        )

    if existing.scorecard is not None and existing.scorecard != incoming.scorecard:
        raise ValueError(
            f"Imutabilidade violada para {incoming.candidate_id}@{incoming.version}: "
            "scorecard já congelado não pode ser sobrescrito na mesma versão."
        )


class ModelRegistry:
    """Repositório em disco de candidatos (`<registry_dir>/<candidate_id>.json`)."""

    def __init__(self, registry_dir: str | Path) -> None:
        self.registry_dir = Path(registry_dir)

    def _candidate_path(self, candidate_id: str) -> Path:
        """Resolve o caminho do JSON do candidato após validar o identificador."""
        cleaned = _validate_non_blank(candidate_id, "candidate_id")
        if not CANDIDATE_ID_PATTERN.match(cleaned) or ".." in cleaned:
            raise ValueError(f"candidate_id inválido: {candidate_id!r}")
        return self.registry_dir / f"{cleaned}.json"

    def get(self, candidate_id: str) -> ModelCandidate | None:
        """Carrega um candidato pelo `candidate_id` ou retorna `None` se não existir."""
        path = self._candidate_path(candidate_id)
        if not path.exists():
            return None
        return ModelCandidate.model_validate_json(path.read_text(encoding="utf-8"))

    def list(self) -> list[ModelCandidate]:
        """Lista todos os candidatos registrados ordenados por nome de arquivo."""
        if not self.registry_dir.exists():
            return []
        candidates: list[ModelCandidate] = []
        for json_path in sorted(self.registry_dir.glob("*.json")):
            candidates.append(ModelCandidate.model_validate_json(json_path.read_text(encoding="utf-8")))
        return candidates

    def upsert(self, candidate: ModelCandidate) -> Path:
        """
        Persiste o candidato de forma atômica e idempotente.

        - Se o candidato já existe com conteúdo idêntico, não altera o arquivo (idempotência).
        - Se a mesma `version` já está registrada com conteúdo/hash divergente, levanta `ValueError`.
        """
        validated = (
            candidate
            if isinstance(candidate, ModelCandidate)
            else ModelCandidate.model_validate(candidate)
        )
        target_path = self._candidate_path(validated.candidate_id)
        serialized = _canonical_json(validated)

        if target_path.exists():
            existing = ModelCandidate.model_validate_json(target_path.read_text(encoding="utf-8"))
            if existing.model_dump(mode="json") == validated.model_dump(mode="json"):
                return target_path
            _check_immutability(existing, validated)

        _atomic_write_text(target_path, serialized)
        return target_path
