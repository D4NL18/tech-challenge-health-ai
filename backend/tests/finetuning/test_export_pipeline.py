"""
==================================================================================================
TESTES (TDD R7): Pipeline de Export por Candidato — merge, GGUF, paridade, latência e registro (F3)
==================================================================================================
Objetivo:
    Validar `finetuning/export_pipeline.py` sem GPU, sem rede e sem llama.cpp real, com fakes de
    subprocess, de llama-server, de torch/transformers, do bucket GCS e do Hugging Face Hub:
      1. Escolha do run vencedor e do run `warm-start-default` a partir de `stage2_comparison.json`.
      2. Bloqueio do export quando a paridade fp16 x GGUF passa da tolerância do `hpo_config.yaml`.
      3. Recusa de sobrescrever objeto no bucket, tag no Hub e versão já registrada com outro hash.
      4. Fail-closed sem credenciais (GCS e HF) e ausência de segredo nos artefatos gravados.
      5. Registro com `scorecard=None`, `training.data_profile`, `training_environment="colab"`,
         finalista (`finetuned`) versus não finalistas (`reference`) e referência Gemini.
==================================================================================================
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from app.assistant.llm.registry import ModelRegistry
from finetuning import export_pipeline
from finetuning.config import ModelPoolEntry, load_hpo_config
from finetuning.schemas import P040_MARKER

BACKEND_ROOT = Path(__file__).resolve().parents[2]
HPO_CONFIG_PATH = BACKEND_ROOT / "finetuning" / "config" / "hpo_config.yaml"

CANDIDATE_ID = "qwen25-1_5b"
VERSION = "v1.0.0"
WINNER_RUN_ID = "trial-12"
DEFAULT_RUN_ID = "warm-start-default"
FAKE_GGUF_BYTES = b"GGUF-FAKE-BYTES-0123456789"
FAKE_HF_TOKEN = "hf_FAKESECRETTOKENVALUE123456"
FAKE_COMMIT_SHA = "c0ffee1234567890c0ffee1234567890c0ffee12"
FAKE_DEFAULT_COMMIT_SHA = "deadbeef1234567890deadbeef1234567890dead"
SYSTEM_PROMPT = "Você é um assistente de apoio à decisão clínica. Nunca prescreve."
VERDICTS = ("yes", "no", "maybe")


# ------------------------------------------------------------------------------------------------
# Fixtures e fakes
# ------------------------------------------------------------------------------------------------
def _run_payload(run_id: str, score: float, lora_r: int, source: str) -> dict[str, Any]:
    """Run do `stage2_comparison.json` no formato escrito por `export_stage2_comparison`."""
    return {
        "run_id": run_id,
        "composite_score": score,
        "eval_loss": 0.7,
        "pubmedqa_accuracy": 0.8,
        "format_compliance": 0.9,
        "p040_violated": False,
        "generations": ["texto de geração que não deve ir ao registro"],
        "lora_r": lora_r,
        "source": source,
        "params": {
            "learning_rate": 6.4e-05,
            "lora_alpha_ratio": 2,
            "lora_dropout": 0.05,
            "lora_r": lora_r,
            "lr_scheduler_type": "cosine",
            "neftune_noise_alpha": 5,
            "target_modules": "all-linear",
            "use_rslora": True,
            "warmup_ratio": 0.04,
            "weight_decay": 0.01,
        },
        "adapter_dir": f"/content/drive/hpo/{CANDIDATE_ID}/adapters/{run_id}",
    }


def _write_stage2_json(path: Path, *, winner_run_id: str = WINNER_RUN_ID, with_default: bool = True) -> Path:
    runs = [
        _run_payload(WINNER_RUN_ID, 80.0, 32, "stage1_top_k"),
        _run_payload("trial-2", 70.0, 16, "stage1_top_k"),
    ]
    if with_default:
        runs.append(_run_payload(DEFAULT_RUN_ID, 60.0, 16, "warm_start_baseline"))
    winner = next(run for run in runs if run["run_id"] == winner_run_id)
    path.write_text(
        json.dumps({"candidate_id": CANDIDATE_ID, "runs": runs, "winner": winner}), encoding="utf-8"
    )
    return path


def _write_adapter(root: Path, run_id: str) -> Path:
    adapter_dir = root / run_id
    adapter_dir.mkdir(parents=True, exist_ok=True)
    (adapter_dir / "adapter_config.json").write_text('{"peft_type": "LORA"}', encoding="utf-8")
    (adapter_dir / "adapter_model.safetensors").write_bytes(b"fake-safetensors")
    return adapter_dir


def _doc(task_type: str, index: int) -> str:
    if task_type == "qa_biomedical":
        return f"{VERDICTS[index % 3]}. Justificativa curta {index}."
    if task_type == "receita_sugestao":
        return f"{P040_MARKER} Sugestão {index}."
    if task_type == "laudo":
        return f"RELATÓRIO de exame {index}\nAchados.\nAviso: apoio à decisão."
    return f"RESUMO TÉCNICO DO PROCEDIMENTO {index}\nEtapas.\nAviso: apoio à decisão."


def _record(task_type: str, index: int) -> dict[str, Any]:
    return {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Pedido {task_type} #{index}"},
            {"role": "assistant", "content": _doc(task_type, index)},
        ],
        "meta": {"id": f"{task_type}-{index:03d}", "task_type": task_type},
    }


def _write_data_dir(root: Path) -> Path:
    """Cria `train.jsonl` e `val.jsonl` sintéticos (val > eval_subset_size=100 para o `split_val`)."""
    data_dir = root / "processed"
    data_dir.mkdir(parents=True, exist_ok=True)
    types = ("qa_biomedical", "laudo", "receita_sugestao", "procedimento")
    val_records = [_record(types[i % 4], i) for i in range(200)]
    train_records = [_record(types[i % 4], 1000 + i) for i in range(12)]
    for name, records in (("val", val_records), ("train", train_records)):
        lines = "\n".join(json.dumps(item, ensure_ascii=False) for item in records)
        (data_dir / f"{name}.jsonl").write_text(lines + "\n", encoding="utf-8")
    return data_dir


def _write_triage_json(path: Path) -> Path:
    def _row(candidate_id: str, hf_id: str, kind: str, score: float) -> dict[str, Any]:
        return {
            "candidate_id": candidate_id,
            "hf_id": hf_id,
            "composite_score": score,
            "latency_p95_s": 0.0,
            "p040_violated": False,
            "kind": kind,
        }

    payload = {
        "finalist_ids": [CANDIDATE_ID, "llama32-1b"],
        "results": [
            _row(CANDIDATE_ID, "Qwen/Qwen2.5-1.5B-Instruct", "finalist", 85.2),
            _row("llama32-1b", "meta-llama/Llama-3.2-1B-Instruct", "finalist", 84.7),
            _row("gemma3-1b", "google/gemma-3-1b-it", "reference", 81.4),
            _row("tucano-2b4", "TucanoBR/Tucano-2b4-Instruct", "reference", 80.1),
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _make_fake_llama_dir(root: Path) -> Path:
    """Árvore mínima do llama.cpp: conversor + `llama-quantize` + `llama-server` (arquivos vazios)."""
    llama_dir = root / "llama-b12464"
    llama_dir.mkdir(parents=True, exist_ok=True)
    for name in ("convert_hf_to_gguf.py", "llama-quantize", "llama-server"):
        (llama_dir / name).write_text("fake", encoding="utf-8")
    return llama_dir


@pytest.fixture
def settings(tmp_path: Path) -> export_pipeline.ExportSettings:
    """Configuração do pipeline apontando só para diretórios temporários."""
    adapters_root = tmp_path / "adapters"
    _write_adapter(adapters_root, WINNER_RUN_ID)
    _write_adapter(adapters_root, DEFAULT_RUN_ID)
    return export_pipeline.ExportSettings(
        candidate_id=CANDIDATE_ID,
        version=VERSION,
        adapters_root=adapters_root,
        stage2_json=_write_stage2_json(tmp_path / "stage2_comparison.json"),
        registry_dir=tmp_path / "registry",
        work_dir=tmp_path / "work",
        config_path=HPO_CONFIG_PATH,
        data_dir=_write_data_dir(tmp_path),
        triage_json=_write_triage_json(tmp_path / "triage_results_consolidado.json"),
        llama_cpp_dir=_make_fake_llama_dir(tmp_path),
        hub_namespace="healthai-org",
    )


def _replace(base: export_pipeline.ExportSettings, **changes: Any) -> export_pipeline.ExportSettings:
    values = {name: getattr(base, name) for name in base.__dataclass_fields__}
    values.update(changes)
    return export_pipeline.ExportSettings(**values)


class _FakeTokenizer:
    chat_template = "{{ fake chat template }}"


@pytest.fixture(autouse=True)
def _isolate_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nenhum teste pode tocar rede, token real ou binários reais."""
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("LLAMA_CPP_DIR", raising=False)
    monkeypatch.delenv("LLAMA_BIN_DIR", raising=False)
    monkeypatch.setattr(export_pipeline, "_load_tokenizer", lambda source: _FakeTokenizer())
    monkeypatch.setattr(export_pipeline, "detect_llama_cpp_version", lambda server_binary: "b12464")


def _pool_entry() -> ModelPoolEntry:
    return load_hpo_config(HPO_CONFIG_PATH).pool[CANDIDATE_ID]


def _answers_by_prompt(settings: export_pipeline.ExportSettings) -> dict[str, str]:
    answers: dict[str, str] = {}
    for line in (settings.data_dir / "val.jsonl").read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        answers[record["messages"][1]["content"]] = record["messages"][2]["content"]
    return answers


def _perfect_generate_fn(settings: export_pipeline.ExportSettings) -> Callable[[list[dict[str, str]]], str]:
    answers = _answers_by_prompt(settings)
    return lambda messages: answers[messages[-1]["content"]]


def _degraded_generate_fn(messages: list[dict[str, str]]) -> str:
    return "resposta sem formato nenhum"


def _install_generators(
    monkeypatch: pytest.MonkeyPatch,
    settings: export_pipeline.ExportSettings,
    gguf_fn: Callable[[list[dict[str, str]]], str] | None = None,
) -> dict[str, list[Any]]:
    """Troca os dois gerenciadores de contexto de geração (fp16 e llama-server) por fakes."""
    calls: dict[str, list[Any]] = {"fp16": [], "gguf": []}

    @contextmanager
    def fake_fp16(merged_dir: Path, model_entry: ModelPoolEntry) -> Iterator[Any]:
        calls["fp16"].append(merged_dir)
        yield _perfect_generate_fn(settings)

    @contextmanager
    def fake_gguf(gguf_path: Path, run_settings: Any, model_entry: ModelPoolEntry) -> Iterator[Any]:
        calls["gguf"].append(gguf_path)
        yield gguf_fn or _perfect_generate_fn(settings)

    monkeypatch.setattr(export_pipeline, "fp16_generate_fn", fake_fp16)
    monkeypatch.setattr(export_pipeline, "gguf_generate_fn", fake_gguf)
    return calls


def _fake_merge(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Path, Path]]:
    calls: list[tuple[str, Path, Path]] = []

    def merge(base_model: str, adapter_dir: str | Path, output_dir: str | Path) -> Path:
        calls.append((base_model, Path(adapter_dir), Path(output_dir)))
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        (Path(output_dir) / "config.json").write_text("{}", encoding="utf-8")
        return Path(output_dir)

    monkeypatch.setattr(export_pipeline, "merge_adapter", merge)
    return calls


def _fake_convert(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def convert(merged_dir: Any, output_path: Any, **kwargs: Any) -> Path:
        calls.append({"merged_dir": Path(merged_dir), "output_path": Path(output_path), **kwargs})
        Path(output_path).write_bytes(FAKE_GGUF_BYTES)
        return Path(output_path)

    monkeypatch.setattr(export_pipeline, "convert_to_gguf", convert)
    return calls


def _prepare_state(settings: export_pipeline.ExportSettings, *, parity_passed: bool = True) -> Path:
    """Grava o estado como se merge, gguf, parity e latency já tivessem rodado."""
    gguf_sha = export_pipeline.sha256_bytes(FAKE_GGUF_BYTES)
    gguf_name = f"{CANDIDATE_ID}-{VERSION}-{gguf_sha[:8]}.gguf"
    gguf_path = settings.work_dir / CANDIDATE_ID / gguf_name
    gguf_path.parent.mkdir(parents=True, exist_ok=True)
    gguf_path.write_bytes(FAKE_GGUF_BYTES)
    state = export_pipeline.ExportState(
        candidate_id=CANDIDATE_ID,
        version=VERSION,
        winner_run_id=WINNER_RUN_ID,
        default_run_id=DEFAULT_RUN_ID,
        merged_dir=str(settings.work_dir / CANDIDATE_ID / "merged-fp16"),
        gguf_path=str(gguf_path),
        gguf_filename=gguf_name,
        gguf_sha256=gguf_sha,
        llama_cpp_version="b12464",
        fp16_metrics={"pubmedqa_accuracy": 0.8, "format_compliance": 0.9},
        gguf_metrics={"pubmedqa_accuracy": 0.79, "format_compliance": 0.9},
        parity={
            "metric_delta": {"pubmedqa_accuracy": 1.25, "format_compliance": 0.0},
            "tolerance": 5.0,
            "passed": parity_passed,
        },
        latency={
            "load_time_s": 2.1,
            "latency_p50_raw_s": 5.0,
            "latency_p95_raw_s": 9.0,
            "latency_p95_s": 9.0,
            "threads": 4,
            "n_questions": 20,
            "within_gate": True,
        },
    )
    return export_pipeline.save_state(settings, state)


class _FakeBlob:
    def __init__(self, exists: bool) -> None:
        self._exists = exists
        self.uploaded_from: Path | None = None

    def exists(self) -> bool:
        return self._exists

    def upload_from_filename(self, filename: str | Path) -> None:
        self.uploaded_from = Path(filename)
        self._exists = True


class _FakeBucket:
    def __init__(self, existing: set[str]) -> None:
        self._existing = existing
        self.blobs: dict[str, _FakeBlob] = {}

    def blob(self, name: str) -> _FakeBlob:
        self.blobs.setdefault(name, _FakeBlob(name in self._existing))
        return self.blobs[name]


class _FakeGcsClient:
    def __init__(self, existing: set[str] | None = None) -> None:
        self.bucket_ref = _FakeBucket(existing or set())
        self.bucket_names: list[str] = []

    def bucket(self, name: str) -> _FakeBucket:
        self.bucket_names.append(name)
        return self.bucket_ref


class _FakeHubApi:
    def __init__(self, existing_tags: tuple[str, ...] = ()) -> None:
        self.existing_tags = existing_tags
        self.uploaded: list[dict[str, Any]] = []
        self.tags: list[dict[str, str]] = []
        self.readmes: dict[str, str] = {}

    def list_repo_refs(self, repo_id: str) -> Any:
        tags = [type("Tag", (), {"name": name})() for name in self.existing_tags]
        return type("Refs", (), {"tags": tags})()

    def create_repo(self, **kwargs: Any) -> None:
        return None

    def upload_folder(self, *, folder_path: str, repo_id: str, commit_message: str) -> Any:
        readme = Path(folder_path) / "README.md"
        self.readmes[repo_id] = readme.read_text(encoding="utf-8") if readme.exists() else ""
        self.uploaded.append({"repo_id": repo_id, "files": sorted(p.name for p in Path(folder_path).iterdir())})
        sha = FAKE_DEFAULT_COMMIT_SHA if repo_id.endswith("-default") else FAKE_COMMIT_SHA
        return type("Commit", (), {"oid": sha})()

    def create_tag(self, *, repo_id: str, tag: str, revision: str) -> None:
        self.tags.append({"repo_id": repo_id, "tag": tag, "revision": revision})


def _install_publishers(
    monkeypatch: pytest.MonkeyPatch,
    *,
    gcs: _FakeGcsClient | None = None,
    hub: _FakeHubApi | None = None,
) -> tuple[_FakeGcsClient, _FakeHubApi]:
    fake_gcs = gcs or _FakeGcsClient()
    fake_hub = hub or _FakeHubApi()
    monkeypatch.setattr(export_pipeline, "_build_gcs_client", lambda: fake_gcs)
    monkeypatch.setattr(export_pipeline, "_build_hf_api", lambda: fake_hub)
    return fake_gcs, fake_hub


def _read_registry(settings: export_pipeline.ExportSettings) -> dict[str, Any]:
    return {item.candidate_id: item for item in ModelRegistry(settings.registry_dir).list()}


# ------------------------------------------------------------------------------------------------
# 1. Escolha do vencedor e do padrão
# ------------------------------------------------------------------------------------------------
def test_select_runs_picks_winner_and_warm_start_default(settings: export_pipeline.ExportSettings) -> None:
    selection = export_pipeline.select_runs(settings.stage2_json, CANDIDATE_ID)

    assert selection.winner_run_id == WINNER_RUN_ID
    assert selection.default_run_id == DEFAULT_RUN_ID
    assert selection.winner["params"]["lora_r"] == 32
    assert selection.default["params"]["lora_r"] == 16
    assert selection.winner_is_default is False


def test_select_runs_flags_winner_equal_to_default(tmp_path: Path) -> None:
    stage2 = _write_stage2_json(tmp_path / "s2.json", winner_run_id=DEFAULT_RUN_ID)

    selection = export_pipeline.select_runs(stage2, CANDIDATE_ID)

    assert selection.winner_run_id == DEFAULT_RUN_ID
    assert selection.winner_is_default is True


def test_select_runs_fails_without_default_run(tmp_path: Path) -> None:
    stage2 = _write_stage2_json(tmp_path / "s2.json", with_default=False)

    with pytest.raises(export_pipeline.ExportBlockedError, match=DEFAULT_RUN_ID):
        export_pipeline.select_runs(stage2, CANDIDATE_ID)


def test_select_runs_rejects_other_candidate_and_p040_winner(tmp_path: Path) -> None:
    stage2 = _write_stage2_json(tmp_path / "s2.json")
    with pytest.raises(export_pipeline.ExportBlockedError):
        export_pipeline.select_runs(stage2, "llama32-1b")

    payload = json.loads(stage2.read_text(encoding="utf-8"))
    payload["winner"]["p040_violated"] = True
    stage2.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(export_pipeline.ExportBlockedError, match="P-040"):
        export_pipeline.select_runs(stage2, CANDIDATE_ID)


def test_resolve_adapter_dir_requires_adapter_files(tmp_path: Path) -> None:
    root = tmp_path / "adapters"
    (root / "trial-12").mkdir(parents=True)
    (root / "trial-12" / "adapter_config.json").write_text("{}", encoding="utf-8")

    with pytest.raises(FileNotFoundError, match="adapter_model.safetensors"):
        export_pipeline.resolve_adapter_dir(root, "trial-12")
    with pytest.raises(FileNotFoundError):
        export_pipeline.resolve_adapter_dir(root, "inexistente")


# ------------------------------------------------------------------------------------------------
# 2. Merge e GGUF
# ------------------------------------------------------------------------------------------------
def test_run_merge_uses_pool_base_model_and_winner_adapter(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_merge(monkeypatch)

    state = export_pipeline.run_merge(settings)

    base_model, adapter_dir, output_dir = calls[0]
    assert base_model == "Qwen/Qwen2.5-1.5B-Instruct"
    assert adapter_dir == settings.adapters_root / WINNER_RUN_ID
    assert output_dir == settings.work_dir / CANDIDATE_ID / "merged-fp16"
    assert state.merged_dir == str(output_dir)
    assert export_pipeline.load_state(settings).winner_run_id == WINNER_RUN_ID


def test_run_merge_is_skipped_when_already_merged_unless_forced(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _fake_merge(monkeypatch)
    export_pipeline.run_merge(settings)
    export_pipeline.run_merge(settings)
    assert len(calls) == 1

    export_pipeline.run_merge(_replace(settings, force=True))
    assert len(calls) == 2


def test_run_gguf_converts_hashes_and_renames_to_immutable_name(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_merge(monkeypatch)
    convert_calls = _fake_convert(monkeypatch)
    export_pipeline.run_merge(settings)

    state = export_pipeline.run_gguf(settings)

    expected_sha = export_pipeline.sha256_bytes(FAKE_GGUF_BYTES)
    assert state.gguf_sha256 == expected_sha
    assert state.gguf_filename == f"{CANDIDATE_ID}-{VERSION}-{expected_sha[:8]}.gguf"
    assert Path(state.gguf_path or "").is_file()
    assert Path(state.gguf_path or "").name == state.gguf_filename
    assert state.llama_cpp_version == "b12464"
    assert convert_calls[0]["quant"] == "Q4_K_M"
    assert Path(convert_calls[0]["llama_cpp_dir"]) == settings.llama_cpp_dir
    assert convert_calls[0]["quantize_bin"] is not None


def test_run_gguf_with_higher_quant_records_it_in_state(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Remédio para paridade reprovada: troca a quantização (não a tolerância) e a rastreia."""
    _fake_merge(monkeypatch)
    convert_calls = _fake_convert(monkeypatch)
    higher = dataclasses.replace(settings, quant="Q5_K_M")
    export_pipeline.run_merge(higher)

    state = export_pipeline.run_gguf(higher)

    assert convert_calls[0]["quant"] == "Q5_K_M"
    assert state.gguf_quant == "Q5_K_M"


def test_settings_rejects_unsupported_quant(settings: export_pipeline.ExportSettings) -> None:
    with pytest.raises(ValueError, match="quant"):
        dataclasses.replace(settings, quant="Q2_K")


def test_run_gguf_requires_previous_merge(settings: export_pipeline.ExportSettings) -> None:
    with pytest.raises(export_pipeline.ExportBlockedError, match="merge"):
        export_pipeline.run_gguf(settings)


def test_run_gguf_refuses_version_already_registered_with_other_hash(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_merge(monkeypatch)
    _fake_convert(monkeypatch)
    export_pipeline.run_merge(settings)
    _prepare_state(settings)
    _install_publishers(monkeypatch)
    export_pipeline.run_register(_replace(settings, skip_upload=True, skip_hub=True))

    # Conteúdo do GGUF muda mas a `version` é a mesma: o pipeline precisa recusar antes de publicar.

    def convert_other_content(merged_dir: Any, output_path: Any, **kwargs: Any) -> Path:
        Path(output_path).write_bytes(b"outro-conteudo")
        return Path(output_path)

    monkeypatch.setattr(export_pipeline, "convert_to_gguf", convert_other_content)
    export_pipeline.run_merge(_replace(settings, force=True))
    with pytest.raises(export_pipeline.ExportBlockedError, match=VERSION):
        export_pipeline.run_gguf(settings)


def test_resolve_llama_tools_finds_binaries_and_reports_what_is_missing(tmp_path: Path) -> None:
    llama_dir = _make_fake_llama_dir(tmp_path)

    tools = export_pipeline.resolve_llama_tools(llama_dir, None)
    assert tools.converter_script == llama_dir / "convert_hf_to_gguf.py"
    assert tools.quantize_binary.name.startswith("llama-quantize")
    assert tools.server_binary.name.startswith("llama-server")

    empty = tmp_path / "vazio"
    empty.mkdir()
    with pytest.raises(export_pipeline.ExportBlockedError, match="LLAMA_CPP_DIR"):
        export_pipeline.resolve_llama_tools(empty, None)


def test_resolve_llama_tools_reads_environment_without_hardcoded_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    (source_dir / "convert_hf_to_gguf.py").write_text("fake", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("llama-quantize", "llama-server"):
        (bin_dir / name).write_text("fake", encoding="utf-8")
    monkeypatch.setenv("LLAMA_CPP_DIR", str(source_dir))
    monkeypatch.setenv("LLAMA_BIN_DIR", str(bin_dir))

    tools = export_pipeline.resolve_llama_tools(None, None)

    assert tools.converter_script.parent == source_dir
    assert tools.server_binary.parent == bin_dir


def test_convert_to_gguf_accepts_explicit_quantize_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`convert_to_gguf` precisa aceitar o binário do `llama-quantize` fora da árvore de fontes."""
    from finetuning import merge_and_export

    merged_dir = tmp_path / "merged"
    merged_dir.mkdir()
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    quantize = tmp_path / "bin" / "llama-quantize.exe"
    quantize.parent.mkdir()
    quantize.write_text("fake", encoding="utf-8")
    commands: list[list[str]] = []
    monkeypatch.setattr(
        merge_and_export.subprocess, "run", lambda command, **kwargs: commands.append(list(command))
    )

    merge_and_export.convert_to_gguf(
        merged_dir, tmp_path / "out" / "m.gguf", llama_cpp_dir=source_dir, quantize_bin=quantize
    )

    assert commands[0][1].endswith("convert_hf_to_gguf.py")
    assert commands[1][0] == str(quantize)
    assert commands[1][-1] == "Q4_K_M"


# ------------------------------------------------------------------------------------------------
# 3. Paridade fp16 x GGUF
# ------------------------------------------------------------------------------------------------
def test_run_parity_passes_within_tolerance_and_uses_same_subset(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_merge(monkeypatch)
    _fake_convert(monkeypatch)
    export_pipeline.run_merge(settings)
    export_pipeline.run_gguf(settings)
    seen: list[list[str]] = []
    perfect = _perfect_generate_fn(settings)

    def spy(messages: list[dict[str, str]]) -> str:
        seen.append([m["content"] for m in messages])
        return perfect(messages)

    _install_generators(monkeypatch, settings, gguf_fn=spy)

    state = export_pipeline.run_parity(settings)

    assert state.parity is not None and state.parity.passed is True
    assert state.parity.tolerance == load_hpo_config(HPO_CONFIG_PATH).quantization_parity_tolerance_pct
    assert set(state.fp16_metrics or {}) == {"pubmedqa_accuracy", "format_compliance"}
    assert seen, "o GGUF precisa ter sido avaliado no subconjunto de seleção"
    user_prompts = {messages[-1] for messages in seen}
    val_prompts = set(_answers_by_prompt(settings))
    assert user_prompts <= val_prompts


def test_run_parity_blocks_export_when_gguf_degrades_beyond_tolerance(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_merge(monkeypatch)
    _fake_convert(monkeypatch)
    export_pipeline.run_merge(settings)
    export_pipeline.run_gguf(settings)
    _install_generators(monkeypatch, settings, gguf_fn=_degraded_generate_fn)

    with pytest.raises(ValueError, match="Paridade"):
        export_pipeline.run_parity(settings)

    persisted = export_pipeline.load_state(settings)
    assert persisted.parity is not None and persisted.parity.passed is False


def test_run_parity_blocks_when_gguf_violates_p040(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_merge(monkeypatch)
    _fake_convert(monkeypatch)
    export_pipeline.run_merge(settings)
    export_pipeline.run_gguf(settings)
    perfect = _perfect_generate_fn(settings)

    def prescribing(messages: list[dict[str, str]]) -> str:
        if "receita_sugestao" in messages[-1]["content"]:
            return "Tome 500 mg de amoxicilina a cada 8 horas durante 7 dias."
        return perfect(messages)

    _install_generators(monkeypatch, settings, gguf_fn=prescribing)

    with pytest.raises(export_pipeline.ExportBlockedError, match="P-040"):
        export_pipeline.run_parity(settings)


def test_run_register_refuses_when_parity_not_passed(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_state(settings, parity_passed=False)
    _install_publishers(monkeypatch)

    with pytest.raises(export_pipeline.ExportBlockedError, match="(?i)paridade"):
        export_pipeline.run_register(_replace(settings, skip_upload=True, skip_hub=True))

    assert ModelRegistry(settings.registry_dir).list() == []


# ------------------------------------------------------------------------------------------------
# 4. Latência
# ------------------------------------------------------------------------------------------------
def test_run_latency_measures_with_four_threads_and_records_gate(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_state(settings)
    captured: dict[str, Any] = {}

    def fake_measure(gguf_path: Any, questions: Any, **kwargs: Any) -> dict[str, float]:
        captured.update(kwargs, questions=list(questions), gguf_path=Path(gguf_path))
        return {
            "load_time_s": 3.2,
            "latency_p50_raw_s": 8.0,
            "latency_p95_raw_s": 20.0,
            "latency_p95_s": 50.0,
        }

    monkeypatch.setattr(export_pipeline, "measure_cpu_latency", fake_measure)

    state = export_pipeline.run_latency(_replace(settings, conversion_factor=2.5))

    assert captured["threads"] == 4
    assert captured["conversion_factor"] == 2.5
    assert len(captured["questions"]) == 20
    assert captured["gguf_path"].name.endswith(".gguf")
    assert state.latency is not None
    assert state.latency["latency_p95_s"] == 50.0
    assert state.latency["within_gate"] is False  # 50 s > 45 s do hpo_config.triage.max_latency_s
    assert state.latency["threads"] == 4


# ------------------------------------------------------------------------------------------------
# 5. Registro (finalista x reference), scorecard None, hashes
# ------------------------------------------------------------------------------------------------
def test_register_writes_finetuned_candidate_with_full_traceability(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_state(settings)
    gcs, hub = _install_publishers(monkeypatch)

    export_pipeline.run_register(settings)

    entries = _read_registry(settings)
    finalist = entries[CANDIDATE_ID]
    state = export_pipeline.load_state(settings)
    assert finalist.kind == "finetuned"
    assert finalist.selectable is True
    assert finalist.serving_ref == f"healthai-med-{CANDIDATE_ID}"
    assert finalist.version == VERSION
    assert finalist.scorecard is None
    assert finalist.gguf_sha256 == state.gguf_sha256
    assert finalist.hf_revision == FAKE_COMMIT_SHA
    assert finalist.llama_cpp_version == "b12464"
    assert finalist.dataset_sha256 == load_hpo_config(HPO_CONFIG_PATH).dataset_approval.test_sha256
    assert finalist.chat_template_sha256 and len(finalist.chat_template_sha256) == 64
    assert finalist.system_prompt_sha256 == export_pipeline.sha256_text(SYSTEM_PROMPT)
    assert finalist.quantization_parity is not None and finalist.quantization_parity.passed is True
    assert finalist.hyperparams["lora_r"] == 32
    assert finalist.training["training_environment"] == "colab"
    assert finalist.training["data_profile"]["total_records"] == 12
    assert finalist.training["cpu_latency"]["latency_p95_s"] == 9.0
    assert "generations" not in json.dumps(finalist.training)
    assert finalist.artifacts["gcs_uri"] == f"gs://{settings.bucket}/{state.gguf_filename}"
    assert gcs.bucket_ref.blobs[state.gguf_filename].uploaded_from == Path(state.gguf_path or "")
    assert hub.tags[0] == {"repo_id": hub.tags[0]["repo_id"], "tag": VERSION, "revision": FAKE_COMMIT_SHA}


def test_register_writes_non_finalists_default_adapter_and_gemini_as_expected(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_state(settings)
    _install_publishers(monkeypatch)

    export_pipeline.run_register(settings)

    entries = _read_registry(settings)
    for candidate_id in ("gemma3-1b", "tucano-2b4"):
        reference = entries[candidate_id]
        assert (reference.kind, reference.selectable, reference.scorecard) == ("reference", False, None)
        assert reference.training["triage"]["candidate_id"] == candidate_id
    assert "llama32-1b" not in entries  # outro finalista: registrado só pelo próprio export

    default_reference = entries[f"{CANDIDATE_ID}-{DEFAULT_RUN_ID}"]
    assert default_reference.kind == "reference"
    assert default_reference.selectable is False
    assert default_reference.hf_revision == FAKE_DEFAULT_COMMIT_SHA
    assert default_reference.hyperparams["lora_r"] == 16
    assert entries["gemini-4-hydrogen-pgv"].kind == "api"
    assert entries["gemini-4-hydrogen-pgv"].scorecard is None


def test_register_with_skip_flags_registers_without_publishing(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_state(settings)
    gcs, hub = _install_publishers(monkeypatch)

    export_pipeline.run_register(_replace(settings, skip_upload=True, skip_hub=True))

    finalist = _read_registry(settings)[CANDIDATE_ID]
    assert finalist.hf_revision is None
    assert finalist.artifacts.get("gcs_uri") is None
    assert gcs.bucket_ref.blobs == {}
    assert hub.uploaded == []
    assert finalist.scorecard is None


def test_register_is_idempotent_for_the_same_content(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_state(settings)
    _install_publishers(monkeypatch)
    skip_settings = _replace(settings, skip_upload=True, skip_hub=True)

    first = export_pipeline.run_register(skip_settings)
    content = (settings.registry_dir / f"{CANDIDATE_ID}.json").read_text(encoding="utf-8")
    second = export_pipeline.run_register(skip_settings)

    assert first == second
    assert (settings.registry_dir / f"{CANDIDATE_ID}.json").read_text(encoding="utf-8") == content


def test_register_skips_second_adapter_when_winner_is_the_default_run(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_stage2_json(settings.stage2_json, winner_run_id=DEFAULT_RUN_ID)
    state_path = _prepare_state(settings)
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    payload["winner_run_id"] = DEFAULT_RUN_ID
    state_path.write_text(json.dumps(payload), encoding="utf-8")
    _, hub = _install_publishers(monkeypatch)

    export_pipeline.run_register(settings)

    assert len(hub.uploaded) == 1
    assert f"{CANDIDATE_ID}-{DEFAULT_RUN_ID}" not in _read_registry(settings)


# ------------------------------------------------------------------------------------------------
# 6. Imutabilidade e fail-closed
# ------------------------------------------------------------------------------------------------
def test_register_refuses_to_overwrite_existing_gcs_object(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_state(settings)
    state = export_pipeline.load_state(settings)
    gcs, hub = _install_publishers(monkeypatch, gcs=_FakeGcsClient(existing={state.gguf_filename or ""}))

    with pytest.raises(FileExistsError):
        export_pipeline.run_register(settings)

    assert gcs.bucket_ref.blobs[state.gguf_filename or ""].uploaded_from is None
    assert hub.uploaded == []  # nada vai ao Hub se o bucket já recusou
    assert ModelRegistry(settings.registry_dir).list() == []


def test_register_refuses_to_reuse_hub_version_tag(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_state(settings)
    gcs, hub = _install_publishers(monkeypatch, hub=_FakeHubApi(existing_tags=(VERSION,)))

    with pytest.raises(FileExistsError, match=VERSION):
        export_pipeline.run_register(settings)

    assert hub.uploaded == []
    assert gcs.bucket_ref.blobs == {}
    assert ModelRegistry(settings.registry_dir).list() == []


def test_register_refuses_same_version_with_different_gguf_hash(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prepare_state(settings)
    _install_publishers(monkeypatch)
    skip_settings = _replace(settings, skip_upload=True, skip_hub=True)
    export_pipeline.run_register(skip_settings)

    state = export_pipeline.load_state(settings)
    changed = state.model_copy(update={"gguf_sha256": "a" * 64})
    export_pipeline.save_state(settings, changed)

    with pytest.raises(export_pipeline.ExportBlockedError, match=VERSION):
        export_pipeline.run_register(skip_settings)
    assert _read_registry(settings)[CANDIDATE_ID].gguf_sha256 == state.gguf_sha256


def test_register_fails_closed_without_credentials(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sem `HF_TOKEN` e sem credenciais GCS o registro não escreve nada e não chama a rede."""
    _prepare_state(settings)
    monkeypatch.setattr(export_pipeline, "_gcs_adc_path", lambda: settings.work_dir / "sem-adc.json")

    with pytest.raises(export_pipeline.MissingCredentialsError):
        export_pipeline.run_register(settings)
    with pytest.raises(export_pipeline.MissingCredentialsError, match="HF_TOKEN"):
        export_pipeline.run_register(_replace(settings, skip_upload=True))

    assert ModelRegistry(settings.registry_dir).list() == []


def test_gcs_credentials_check_accepts_env_file_or_adc_and_rejects_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    credentials = tmp_path / "sa.json"
    credentials.write_text("{}", encoding="utf-8")
    missing_adc = tmp_path / "adc.json"
    monkeypatch.setattr(export_pipeline, "_gcs_adc_path", lambda: missing_adc)

    with pytest.raises(export_pipeline.MissingCredentialsError):
        export_pipeline.assert_gcs_credentials_available({})
    export_pipeline.assert_gcs_credentials_available({"GOOGLE_APPLICATION_CREDENTIALS": str(credentials)})

    missing_adc.write_text("{}", encoding="utf-8")
    export_pipeline.assert_gcs_credentials_available({})


def test_artifacts_never_contain_the_hf_token(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_TOKEN", FAKE_HF_TOKEN)
    _prepare_state(settings)
    _, hub = _install_publishers(monkeypatch)

    export_pipeline.run_register(settings)

    scanned = [path for root in (settings.work_dir, settings.registry_dir) for path in root.rglob("*") if path.is_file()]
    assert scanned
    for path in scanned:
        if path.suffix == ".gguf":
            continue
        text = path.read_text(encoding="utf-8")
        assert FAKE_HF_TOKEN not in text, path
        assert "HF_TOKEN=" not in text, path
    for readme in hub.readmes.values():
        assert FAKE_HF_TOKEN not in readme
        assert "HF_TOKEN=" not in readme
    assert hub.readmes, "o model card precisa ter sido gerado e enviado"
    assert all("dataset_sha256" in readme and "chat_template_sha256" in readme for readme in hub.readmes.values())


def test_save_state_blocks_secret_like_values(settings: export_pipeline.ExportSettings) -> None:
    state = export_pipeline.ExportState(
        candidate_id=CANDIDATE_ID, version=VERSION, winner_run_id="a", default_run_id="b", merged_dir=FAKE_HF_TOKEN
    )

    with pytest.raises(ValueError, match="Segredo"):
        export_pipeline.save_state(settings, state)


# ------------------------------------------------------------------------------------------------
# 7. Orquestração e CLI
# ------------------------------------------------------------------------------------------------
def test_run_all_executes_steps_in_order(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    for step in ("merge", "gguf", "parity", "latency", "register"):
        monkeypatch.setattr(export_pipeline, f"run_{step}", lambda run_settings, name=step: order.append(name))

    export_pipeline.run_all(settings)

    assert order == ["merge", "gguf", "parity", "latency", "register"]


def test_dry_run_has_no_side_effects_and_reports_prerequisites(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("dry-run não pode executar etapas pesadas nem publicar")

    for name in ("merge_adapter", "convert_to_gguf", "measure_cpu_latency", "fp16_generate_fn", "gguf_generate_fn"):
        monkeypatch.setattr(export_pipeline, name, forbidden)
    monkeypatch.setattr(export_pipeline, "_build_gcs_client", forbidden)
    monkeypatch.setattr(export_pipeline, "_build_hf_api", forbidden)

    plan = export_pipeline.run_all(_replace(settings, dry_run=True))

    assert plan["winner_run_id"] == WINNER_RUN_ID
    assert plan["default_run_id"] == DEFAULT_RUN_ID
    assert plan["steps"] == ["merge", "gguf", "parity", "latency", "register"]
    assert set(plan["prerequisites"]) >= {"llama_converter", "llama_quantize", "llama_server", "hf_token_set"}
    assert plan["prerequisites"]["hf_token_set"] is False
    assert not settings.registry_dir.exists()
    assert not settings.work_dir.exists()


def test_main_parses_each_subcommand_and_passes_flags(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    received: dict[str, export_pipeline.ExportSettings] = {}
    for step in ("merge", "gguf", "parity", "latency", "register", "all"):
        monkeypatch.setattr(
            export_pipeline, f"run_{step}", lambda run_settings, name=step: received.setdefault(name, run_settings)
        )
    common = [
        "--candidate-id", CANDIDATE_ID,
        "--adapters-root", str(settings.adapters_root),
        "--stage2-json", str(settings.stage2_json),
        "--version", VERSION,
        "--registry-dir", str(settings.registry_dir),
    ]

    for step in ("merge", "gguf", "parity", "latency", "register"):
        assert export_pipeline.main([step, *common]) == 0
    assert export_pipeline.main(["all", *common, "--skip-upload", "--skip-hub", "--dry-run"]) == 0

    assert set(received) == {"merge", "gguf", "parity", "latency", "register", "all"}
    full = received["all"]
    assert (full.skip_upload, full.skip_hub, full.dry_run) == (True, True, True)
    assert full.candidate_id == CANDIDATE_ID and full.version == VERSION


def test_main_returns_nonzero_without_leaking_secrets_when_blocked(
    settings: export_pipeline.ExportSettings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HF_TOKEN", FAKE_HF_TOKEN)

    def blocked(run_settings: Any) -> None:
        raise export_pipeline.ExportBlockedError("bloqueado por teste")

    monkeypatch.setattr(export_pipeline, "run_register", blocked)

    exit_code = export_pipeline.main(
        [
            "register", "--candidate-id", CANDIDATE_ID, "--adapters-root", str(settings.adapters_root),
            "--stage2-json", str(settings.stage2_json), "--version", VERSION,
            "--registry-dir", str(settings.registry_dir),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code != 0
    assert "bloqueado por teste" in captured.err
    assert FAKE_HF_TOKEN not in captured.out + captured.err


def test_invalid_semver_version_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="version"):
        export_pipeline.ExportSettings(
            candidate_id=CANDIDATE_ID,
            version="latest",
            adapters_root=tmp_path,
            stage2_json=tmp_path / "x.json",
            registry_dir=tmp_path / "r",
        )
