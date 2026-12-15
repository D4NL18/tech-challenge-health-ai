"""
==================================================================================================
TESTES (TDD R2): Merge, Export GGUF, Upload Imutável e Model Card (F3, 3.7, Audit #18/#20/#21)
==================================================================================================
Objetivo:
    Validar em TDD (sem GPU e sem chamadas de rede) as garantias de MLOps de `finetuning.merge_and_export`:
    1. Nome imutável `<candidate_id>-<version>-<sha8>.gguf`.
    2. Recusa de sobrescrita no upload ao Cloud Storage (imutabilidade de artefatos).
    3. Gate de paridade fp16 × GGUF (aprova dentro da tolerância, bloqueia acima).
    4. Model card contendo licença, hiperparâmetros, métricas do `val` e hashes de rastreabilidade,
       sem nunca expor `hf_` ou `HF_TOKEN=`.
==================================================================================================
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest


class _FakeBlob:
    """Stub determinístico de objeto GCS para testar política de não-sobrescrita."""

    def __init__(self, name: str, already_exists: bool) -> None:
        self.name = name
        self._exists = already_exists
        self.uploaded_from: Path | None = None

    def exists(self) -> bool:
        return self._exists

    def upload_from_filename(self, filename: str | Path) -> None:
        self.uploaded_from = Path(filename)
        self._exists = True


class _FakeBucket:
    """Stub de bucket GCS que mantém mapa de blobs por nome."""

    def __init__(self, name: str, existing_objects: set[str] | None = None) -> None:
        self.name = name
        self._existing = set(existing_objects or set())
        self.blobs: dict[str, _FakeBlob] = {}

    def blob(self, object_name: str) -> _FakeBlob:
        if object_name not in self.blobs:
            self.blobs[object_name] = _FakeBlob(object_name, already_exists=object_name in self._existing)
        return self.blobs[object_name]


class _FakeGCSClient:
    """Stub de cliente GCS sem chamadas de rede."""

    def __init__(self, buckets: dict[str, _FakeBucket]) -> None:
        self._buckets = buckets

    def bucket(self, bucket_name: str) -> _FakeBucket:
        return self._buckets[bucket_name]


def test_build_immutable_gguf_name_format() -> None:
    """Gera `<candidate_id>-<version>-<sha8>.gguf` e rejeita sha256 inválido."""
    from finetuning import merge_and_export

    sha256 = "a1b2c3d4" + "0" * 56
    name = merge_and_export.build_immutable_gguf_name("llama32-1b", "v1.0.0", sha256)
    assert name == "llama32-1b-v1.0.0-a1b2c3d4.gguf"

    with pytest.raises(ValueError):
        merge_and_export.build_immutable_gguf_name("llama32-1b", "v1.0.0", "short")


def test_upload_to_gcs_refuses_overwrite_and_uploads_new_object(tmp_path: Path) -> None:
    """Audit #18: upload para objeto existente no bucket é recusado; objeto novo é enviado."""
    from finetuning import merge_and_export

    gguf_path = tmp_path / "llama32-1b-v1.0.0-a1b2c3d4.gguf"
    gguf_path.write_bytes(b"GGUF_MOCK_BYTES")

    bucket_name = "healthai-llm-models"
    existing_bucket = _FakeBucket(bucket_name, existing_objects={gguf_path.name})
    existing_client = _FakeGCSClient({bucket_name: existing_bucket})

    with pytest.raises((FileExistsError, ValueError)):
        merge_and_export.upload_to_gcs(
            gguf_path=gguf_path,
            bucket=bucket_name,
            client=existing_client,
        )
    assert existing_bucket.blobs[gguf_path.name].uploaded_from is None

    fresh_bucket = _FakeBucket(bucket_name)
    fresh_client = _FakeGCSClient({bucket_name: fresh_bucket})
    uri = merge_and_export.upload_to_gcs(
        gguf_path=gguf_path,
        bucket=bucket_name,
        client=fresh_client,
    )
    assert fresh_bucket.blobs[gguf_path.name].uploaded_from == gguf_path
    assert uri == f"gs://{bucket_name}/{gguf_path.name}"


def test_verify_gguf_parity_approves_within_tolerance_and_blocks_excess_loss() -> None:
    """Audit #20: paridade fp16 × GGUF aprova dentro da tolerância e bloqueia queda excessiva."""
    from finetuning import merge_and_export

    fp16_metrics = {"pubmedqa_accuracy": 0.80, "format_compliance": 0.90}
    gguf_ok = {"pubmedqa_accuracy": 0.78, "format_compliance": 0.88}
    gguf_degraded = {"pubmedqa_accuracy": 0.60, "format_compliance": 0.65}

    ok_result = merge_and_export.verify_gguf_parity(fp16_metrics, gguf_ok, tolerance_pct=5.0)
    passed_ok = ok_result["passed"] if isinstance(ok_result, dict) else ok_result.passed
    assert passed_ok is True

    try:
        bad_result: Any = merge_and_export.verify_gguf_parity(
            fp16_metrics,
            gguf_degraded,
            tolerance_pct=5.0,
        )
    except ValueError:
        return

    passed_bad = bad_result["passed"] if isinstance(bad_result, dict) else bad_result.passed
    assert passed_bad is False


def test_render_model_card_includes_required_fields_and_forbids_secrets() -> None:
    """Audit #21: model card traz licença, hiperparâmetros, métricas do `val` e hashes, sem segredos."""
    from finetuning import merge_and_export

    dataset_sha = "1" * 64
    template_sha = "2" * 64
    prompt_sha = "3" * 64

    card = merge_and_export.render_model_card(
        candidate_id="llama32-1b",
        base_model="meta-llama/Llama-3.2-1B-Instruct",
        license_name="llama3.2",
        hyperparams={"r": 16, "alpha": 32, "lr": 2e-4},
        val_metrics={"eval_loss": 1.18, "pubmedqa_accuracy": 0.74, "format_compliance": 0.92},
        dataset_sha256=dataset_sha,
        chat_template_sha256=template_sha,
        system_prompt_sha256=prompt_sha,
    )

    assert "llama3.2" in card
    assert "meta-llama/Llama-3.2-1B-Instruct" in card
    assert "1.18" in card
    assert "16" in card
    assert dataset_sha in card
    assert template_sha in card
    assert prompt_sha in card
    assert "hf_" not in card
    assert "HF_TOKEN=" not in card

    try:
        card_with_secret = merge_and_export.render_model_card(
            candidate_id="llama32-1b",
            base_model="meta-llama/Llama-3.2-1B-Instruct",
            license_name="llama3.2",
            hyperparams={"r": 16, "notes": "hf_LeakAttempt999 HF_TOKEN=secret"},
            val_metrics={"eval_loss": 1.18},
            dataset_sha256=dataset_sha,
            chat_template_sha256=template_sha,
            system_prompt_sha256=prompt_sha,
        )
    except ValueError:
        return

    assert "hf_" not in card_with_secret
    assert "HF_TOKEN=" not in card_with_secret
