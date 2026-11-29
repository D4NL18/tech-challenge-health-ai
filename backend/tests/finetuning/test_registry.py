"""
==================================================================================================
TESTES (TDD R2): Registro de Modelos Candidatos e Referência Gemini (F3, 3.9, Audit #10/#18)
==================================================================================================
Objetivo:
    Validar em TDD:
    1. `app.assistant.llm.registry` (`ModelCandidate`, `ModelRegistry`):
       - `upsert` idempotente quando o conteúdo é idêntico;
       - recusa de mutação da mesma `version` com `gguf_sha256` diferente (`ValueError`);
       - `scorecard` inicia `None` até a F10; `list()` e `get(candidate_id)` consistentes;
       - entrada inválida levanta `ValidationError`.
    2. `finetuning.register_candidates.build_gemini_reference_candidate()`:
       - cria `gemini-4-hydrogen-pgv` (`kind="api"`, `provider="gemini"`, `selectable=True`,
         `serving_ref="gemini-4-hydrogen"`) e nunca cria `gemini-4-neon-*`.
==================================================================================================
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError


def _valid_finetuned_payload(
    candidate_id: str = "llama32-1b",
    version: str = "v1.0.0",
    gguf_sha256: str = "a" * 64,
) -> dict[str, Any]:
    """Payload válido mínimo de um candidato fine-tuned para o registro."""
    return {
        "candidate_id": candidate_id,
        "display_name": "Llama 3.2 1B Fine-Tuned",
        "kind": "finetuned",
        "base_model": "meta-llama/Llama-3.2-1B-Instruct",
        "provider": "llama_cpp",
        "serving_ref": f"healthai-med-{candidate_id}",
        "selectable": True,
        "version": version,
        "hf_revision": "abcdef1234567890",
        "gguf_sha256": gguf_sha256,
        "dataset_sha256": "b" * 64,
        "llama_cpp_version": "b5000",
        "chat_template_sha256": "c" * 64,
        "system_prompt_sha256": "d" * 64,
        "hyperparams": {"r": 16, "alpha": 32, "lr": 2e-4},
        "training": {"epochs": 3, "compute_dtype": "float32"},
        "artifacts": {"gguf_uri": f"gs://healthai-llm-models/{candidate_id}-{version}-{gguf_sha256[:8]}.gguf"},
    }


def test_model_registry_upsert_is_idempotent_and_scorecard_starts_none(tmp_path: Path) -> None:
    """Audit #10: `upsert` repetido com mesmo conteúdo é idempotente e `scorecard` inicia `None`."""
    from app.assistant.llm.registry import ModelCandidate, ModelRegistry

    registry = ModelRegistry(tmp_path)
    candidate = ModelCandidate.model_validate(_valid_finetuned_payload())

    assert candidate.scorecard is None

    registry.upsert(candidate)
    candidate_file = tmp_path / f"{candidate.candidate_id}.json"
    assert candidate_file.exists()
    first_snapshot = candidate_file.read_text(encoding="utf-8")

    registry.upsert(candidate)
    second_snapshot = candidate_file.read_text(encoding="utf-8")

    assert first_snapshot == second_snapshot
    loaded = registry.get(candidate.candidate_id)
    assert loaded is not None
    assert loaded.candidate_id == candidate.candidate_id
    assert loaded.scorecard is None

    all_candidates = registry.list()
    assert len(all_candidates) == 1
    assert all_candidates[0].candidate_id == candidate.candidate_id


def test_model_registry_upsert_rejects_same_version_with_different_gguf_sha256(tmp_path: Path) -> None:
    """Audit #18: mesma `version` com `gguf_sha256` divergente deve falhar com ValueError."""
    from app.assistant.llm.registry import ModelCandidate, ModelRegistry

    registry = ModelRegistry(tmp_path)
    first = ModelCandidate.model_validate(_valid_finetuned_payload(version="v1.0.0", gguf_sha256="a" * 64))
    tampered = ModelCandidate.model_validate(_valid_finetuned_payload(version="v1.0.0", gguf_sha256="f" * 64))

    registry.upsert(first)
    with pytest.raises(ValueError):
        registry.upsert(tampered)


def test_model_registry_get_missing_and_invalid_candidate_raises_validation_error(tmp_path: Path) -> None:
    """`get` de id inexistente retorna None e schema inválido levanta ValidationError."""
    from app.assistant.llm.registry import ModelCandidate, ModelRegistry

    registry = ModelRegistry(tmp_path)
    assert registry.get("nao-existe") is None
    assert registry.list() == []

    with pytest.raises(ValidationError):
        ModelCandidate.model_validate({"candidate_id": "", "kind": "unknown", "provider": "invalid"})


def test_build_gemini_reference_candidate_creates_hydrogen_pgv_and_no_neon() -> None:
    """ADR-014 A2.2 / ADR-009 Adendo 4: cria `gemini-4-hydrogen-pgv` selecionável e nenhum `neon`."""
    from finetuning import register_candidates

    candidate = register_candidates.build_gemini_reference_candidate()

    assert candidate.candidate_id == "gemini-4-hydrogen-pgv"
    assert candidate.kind == "api"
    assert candidate.provider == "gemini"
    assert candidate.selectable is True
    assert candidate.serving_ref == "gemini-4-hydrogen"
    assert candidate.scorecard is None
    assert "neon" not in candidate.candidate_id.lower()
    assert "neon" not in candidate.serving_ref.lower()
