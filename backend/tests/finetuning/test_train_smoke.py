"""
==================================================================================================
TESTES (TDD R2): Config QLoRA/HPO, Data Module e Treino QLoRA Smoke (F3, ADR-001)
==================================================================================================
Objetivo:
    Validar em TDD (sem GPU e sem chamadas de rede):
    1. Contratos Pydantic v2 em `finetuning.config` e carregamento dos YAMLs congelados.
    2. Módulo de dados `finetuning.data_module` (isolamento do `test.jsonl`, proxy estratificado,
       divisão disjunta do `val`, template de chat por modelo com hash, máscara `-100` fora das
       respostas do assistente e perfil de dados p50/p95).
    3. Módulo de treino `finetuning.train_qlora` (sanitização/bloqueio de segredos em `run_*.json`,
       retomada do último `checkpoint-<step>` e execução smoke determinística com mocks).
==================================================================================================
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from finetuning.config import (
    HPOConfig,
    LoRAConfig,
    ModelPoolEntry,
    QLoRAConfig,
    QuantizationConfig,
    ScoreWeights,
    TrainingEnvironmentRecord,
    load_config,
    load_hpo_config,
    load_qlora_config,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
QLORA_YAML = BACKEND_ROOT / "finetuning" / "config" / "qlora_config.yaml"
HPO_YAML = BACKEND_ROOT / "finetuning" / "config" / "hpo_config.yaml"


def _make_sample_records(per_task: int = 10) -> list[dict[str, Any]]:
    """Gera registros sintéticos determinísticos no formato `messages` da F2."""
    task_types = ("qa_biomedical", "protocol_qa", "laudo", "receita_sugestao")
    records: list[dict[str, Any]] = []
    idx = 0
    for task in task_types:
        for step in range(per_task):
            idx += 1
            records.append(
                {
                    "id": f"rec-{idx:04d}",
                    "task_type": task,
                    "language": "pt-BR",
                    "messages": [
                        {"role": "system", "content": "Você é um assistente clínico."},
                        {"role": "user", "content": f"Pergunta clínica {idx} " + ("detalhe " * (step + 1))},
                        {"role": "assistant", "content": f"Resposta estruturada {idx}."},
                    ],
                }
            )
    return records


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    """Persiste lista de dicionários como JSONL UTF-8."""
    lines = [json.dumps(item, ensure_ascii=False) for item in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ==================================================================================================
# 1. Validação de configuração (R1 — já implementada)
# ==================================================================================================


def test_load_real_qlora_and_hpo_yaml_configs() -> None:
    """Os YAMLs congelados da F3 carregam sem erro e mantêm fp32 travado para paridade."""
    qlora_cfg = load_qlora_config(QLORA_YAML)
    hpo_cfg = load_hpo_config(HPO_YAML)

    assert isinstance(qlora_cfg, QLoRAConfig)
    assert isinstance(hpo_cfg, HPOConfig)
    assert isinstance(load_config(QLORA_YAML), QLoRAConfig)
    assert isinstance(load_config(HPO_YAML), HPOConfig)

    assert qlora_cfg.quantization.compute_dtype == "float32"
    assert qlora_cfg.training.fp16 is False
    assert qlora_cfg.training.bf16 is False
    assert qlora_cfg.training.allow_tf32 is False

    expected_pool = {"llama32-1b", "qwen25-1_5b", "qwen3-1_7b", "gemma3-1b", "tucano-2b4"}
    assert set(hpo_cfg.pool.keys()) == expected_pool
    assert hpo_cfg.pool["qwen3-1_7b"].enable_thinking is False
    assert hpo_cfg.pool["gemma3-1b"].merge_system_into_user is True


def test_lora_r_zero_raises_validation_error() -> None:
    """Audit #2: `r=0` é inválido e deve falhar imediatamente com ValidationError."""
    with pytest.raises(ValidationError):
        LoRAConfig(r=0, alpha=16, dropout=0.05, target_modules="all-linear")


def test_lora_dropout_one_raises_validation_error() -> None:
    """`dropout=1.0` viola o intervalo [0.0, 1.0) e deve falhar com ValidationError."""
    with pytest.raises(ValidationError):
        LoRAConfig(r=16, alpha=32, dropout=1.0, target_modules="all-linear")


def test_quantization_bfloat16_raises_validation_error() -> None:
    """ADR-001 Adendo 1/2: `compute_dtype='bfloat16'` é bloqueado no schema."""
    with pytest.raises(ValidationError):
        QuantizationConfig(compute_dtype="bfloat16")  # type: ignore[arg-type]


def test_score_weights_not_summing_to_one_raises_validation_error() -> None:
    """Pesos do score composto que não somam 1.0 devem levantar ValidationError."""
    with pytest.raises(ValidationError):
        ScoreWeights(eval_loss=0.5, pubmedqa_accuracy=0.4, format_compliance=0.3)


# ==================================================================================================
# 2. Data Module (`finetuning.data_module`)
# ==================================================================================================


def test_load_splits_excludes_test_by_default(tmp_path: Path) -> None:
    """`load_splits` carrega apenas `train.jsonl` e `val.jsonl` por padrão; `test.jsonl` fica isolado."""
    from finetuning import data_module

    _write_jsonl(tmp_path / "train.jsonl", _make_sample_records(per_task=2))
    _write_jsonl(tmp_path / "val.jsonl", _make_sample_records(per_task=1))
    _write_jsonl(tmp_path / "test.jsonl", _make_sample_records(per_task=1))

    splits = data_module.load_splits(tmp_path)

    assert "train" in splits
    assert "val" in splits
    assert "test" not in splits
    assert len(splits["train"]) == 8
    assert len(splits["val"]) == 4


def test_make_proxy_split_stratified_by_task_type() -> None:
    """`make_proxy_split` preserva a estratificação por `task_type` de forma determinística."""
    from finetuning import data_module

    records = _make_sample_records(per_task=10)
    proxy_a = data_module.make_proxy_split(records, fraction=0.5, seed=42)
    proxy_b = data_module.make_proxy_split(records, fraction=0.5, seed=42)

    assert len(proxy_a) == 20
    assert [item["id"] for item in proxy_a] == [item["id"] for item in proxy_b]

    counts: dict[str, int] = {}
    for item in proxy_a:
        counts[item["task_type"]] = counts.get(item["task_type"], 0) + 1
    assert counts == {
        "qa_biomedical": 5,
        "protocol_qa": 5,
        "laudo": 5,
        "receita_sugestao": 5,
    }


def test_split_val_returns_disjoint_hpo_eval_and_selection() -> None:
    """`split_val` separa `hpo_eval` e `selection` sem interseção de registros."""
    from finetuning import data_module

    records = _make_sample_records(per_task=8)[:30]
    hpo_eval, selection = data_module.split_val(records, eval_subset_size=10, seed=42)

    eval_ids = {item["id"] for item in hpo_eval}
    selection_ids = {item["id"] for item in selection}
    all_ids = {item["id"] for item in records}

    assert len(hpo_eval) == 10
    assert len(selection) == 20
    assert eval_ids.isdisjoint(selection_ids)
    assert eval_ids | selection_ids == all_ids


class _FakeTokenizer:
    """Tokenizer determinístico para testar templates de chat sem dependência de rede."""

    def __init__(self, chat_template: str) -> None:
        self.chat_template = chat_template
        self.last_messages: list[dict[str, str]] | None = None
        self.last_kwargs: dict[str, Any] = {}

    def apply_chat_template(
        self,
        messages: list[dict[str, str]],
        tokenize: bool = False,
        add_generation_prompt: bool = False,
        **kwargs: Any,
    ) -> str:
        self.last_messages = messages
        self.last_kwargs = {"tokenize": tokenize, "add_generation_prompt": add_generation_prompt, **kwargs}
        rendered = [f"<{m['role']}>{m['content']}</{m['role']}>" for m in messages]
        return "\n".join(rendered)


def test_apply_model_chat_template_and_hash_for_qwen3_and_gemma() -> None:
    """Respeita `enable_thinking=False` (Qwen3), `merge_system_into_user=True` (Gemma) e hash do template."""
    from finetuning import data_module

    messages = [
        {"role": "system", "content": "Diretriz clínica."},
        {"role": "user", "content": "Qual o rastreio para BI-RADS 3?"},
        {"role": "assistant", "content": "Controle mamográfico em 6 meses."},
    ]
    qwen3 = ModelPoolEntry(
        hf_id="Qwen/Qwen3-1.7B",
        license="apache-2.0",
        gated=False,
        enable_thinking=False,
        merge_system_into_user=False,
    )
    gemma3 = ModelPoolEntry(
        hf_id="google/gemma-3-1b-it",
        license="gemma",
        gated=True,
        enable_thinking=None,
        merge_system_into_user=True,
    )

    tok_qwen = _FakeTokenizer(chat_template="qwen3-template-v1")
    rendered_qwen = data_module.apply_model_chat_template(messages, qwen3, tok_qwen)
    assert isinstance(rendered_qwen, str) and "BI-RADS 3" in rendered_qwen
    assert tok_qwen.last_kwargs.get("enable_thinking") is False

    tok_gemma = _FakeTokenizer(chat_template="gemma3-template-v1")
    rendered_gemma = data_module.apply_model_chat_template(messages, gemma3, tok_gemma)
    assert isinstance(rendered_gemma, str) and "Diretriz clínica." in rendered_gemma
    assert tok_gemma.last_messages is not None
    assert all(msg["role"] != "system" for msg in tok_gemma.last_messages)
    assert "Diretriz clínica." in tok_gemma.last_messages[0]["content"]

    hash_v1 = data_module.compute_template_hash(qwen3, tok_qwen)
    tok_qwen.chat_template = "qwen3-template-v2"
    hash_v2 = data_module.compute_template_hash(qwen3, tok_qwen)

    assert len(hash_v1) == 64
    assert hash_v1 != hash_v2


def test_prepare_records_for_model_merges_system_into_user_without_mutating_input() -> None:
    """Templates que rejeitam `system` (Tucano) recebem o registro já fundido antes de chegar ao SFTTrainer."""
    from finetuning import data_module

    records = [
        {
            "id": "r1",
            "messages": [
                {"role": "system", "content": "Diretriz clínica."},
                {"role": "user", "content": "Pergunta?"},
                {"role": "assistant", "content": "Resposta."},
            ],
        },
        {"id": "r2", "text": "registro sem messages permanece intacto"},
    ]
    merging_entry = ModelPoolEntry(
        hf_id="TucanoBR/Tucano-2b4-Instruct",
        license="apache-2.0",
        gated=False,
        enable_thinking=None,
        merge_system_into_user=True,
    )
    plain_entry = ModelPoolEntry(
        hf_id="Qwen/Qwen2.5-1.5B-Instruct",
        license="apache-2.0",
        gated=False,
        enable_thinking=None,
        merge_system_into_user=False,
    )

    prepared = data_module.prepare_records_for_model(records, merging_entry)

    assert [m["role"] for m in prepared[0]["messages"]] == ["user", "assistant"]
    assert prepared[0]["messages"][0]["content"].startswith("Diretriz clínica.")
    assert "Pergunta?" in prepared[0]["messages"][0]["content"]
    assert prepared[1] == records[1]
    assert records[0]["messages"][0]["role"] == "system"
    assert data_module.prepare_records_for_model(records, plain_entry) == records


def test_mask_non_assistant_labels_sets_minus_100_outside_assistant_spans() -> None:
    """Audit #19: tokens fora dos spans do assistente recebem rótulo `-100` na loss."""
    from finetuning import data_module

    input_ids = [10, 11, 12, 13, 14, 15, 16, 17]
    labels = data_module.mask_non_assistant_labels(input_ids, assistant_spans=[(4, 7)])
    assert labels == [-100, -100, -100, -100, 14, 15, 16, -100]

    multi_turn = data_module.mask_non_assistant_labels(input_ids, assistant_spans=[(2, 4), (6, 8)])
    assert multi_turn == [-100, -100, 12, 13, -100, -100, 16, 17]


def test_compute_data_profile_returns_percentiles_and_task_distribution() -> None:
    """`compute_data_profile` calcula p50/p95 de comprimento e distribuição por `task_type`."""
    from finetuning import data_module

    records = _make_sample_records(per_task=5)
    profile = data_module.compute_data_profile(records)

    assert profile["length_p50"] > 0
    assert profile["length_p95"] >= profile["length_p50"]
    assert profile["task_type_distribution"] == {
        "qa_biomedical": 5,
        "protocol_qa": 5,
        "laudo": 5,
        "receita_sugestao": 5,
    }


# ==================================================================================================
# 3. Treino QLoRA (`finetuning.train_qlora`)
# ==================================================================================================


def test_save_run_artifacts_writes_environment_and_blocks_or_sanitizes_secrets(tmp_path: Path) -> None:
    """Audit #21: `run_<id>.json` grava `training_environment` e nunca vaza `hf_` ou `HF_TOKEN=`."""
    from finetuning import train_qlora

    cfg = load_qlora_config(QLORA_YAML)
    env_record = TrainingEnvironmentRecord(
        kind="local",
        gpu_name="GTX 1660 SUPER",
        cuda="12.4",
        driver="550.54",
        compute_dtype="float32",
    )

    clean_path = train_qlora.save_run_artifacts(
        run_id="run001",
        output_dir=tmp_path,
        cfg=cfg,
        metrics={"eval_loss": 1.25, "train_loss": 1.10},
        training_environment=env_record,
        metadata={"dataset_sha256": "a" * 64},
    )
    assert Path(clean_path).exists()
    content = Path(clean_path).read_text(encoding="utf-8")
    parsed = json.loads(content)
    assert parsed["training_environment"]["kind"] == "local"
    assert parsed["training_environment"]["compute_dtype"] == "float32"
    assert "hf_" not in content
    assert "HF_TOKEN=" not in content

    leaked_metadata = {
        "dataset_sha256": "a" * 64,
        "raw_note": "hf_FakeTokenValue123456 and HF_TOKEN=supersecret",
    }
    try:
        leaked_path = train_qlora.save_run_artifacts(
            run_id="run002",
            output_dir=tmp_path,
            cfg=cfg,
            metrics={"eval_loss": 1.25},
            training_environment=env_record,
            metadata=leaked_metadata,
        )
    except ValueError:
        return

    leaked_content = Path(leaked_path).read_text(encoding="utf-8")
    assert "hf_" not in leaked_content
    assert "HF_TOKEN=" not in leaked_content


def test_resolve_resume_checkpoint_picks_latest_numeric_step(tmp_path: Path) -> None:
    """Retomada de treino encontra o maior `checkpoint-<step>` numericamente e respeita flag False."""
    from finetuning import train_qlora

    (tmp_path / "checkpoint-15").mkdir()
    (tmp_path / "checkpoint-30").mkdir()
    (tmp_path / "checkpoint-105").mkdir()
    (tmp_path / "not-a-checkpoint").mkdir()

    resolved = train_qlora.resolve_resume_checkpoint(tmp_path, resume_from_checkpoint=True)
    assert resolved is not None
    assert Path(resolved).name == "checkpoint-105"

    assert train_qlora.resolve_resume_checkpoint(tmp_path, resume_from_checkpoint=False) is None

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert train_qlora.resolve_resume_checkpoint(empty_dir, resume_from_checkpoint=True) is None


def test_train_once_smoke_mode_with_mocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Smoke de `train_once` roda sem GPU e sem rede usando trainer/modelo fake."""
    from finetuning import train_qlora

    cfg = load_qlora_config(QLORA_YAML)

    class _FakeTrainer:
        def __init__(self) -> None:
            self.trained = False
            self.state = SimpleNamespace(global_step=2, log_history=[{"loss": 1.4}, {"eval_loss": 1.2}])

        def train(self, resume_from_checkpoint: Any = None) -> SimpleNamespace:
            self.trained = True
            return SimpleNamespace(global_step=2, training_loss=1.4)

        def evaluate(self) -> dict[str, float]:
            return {"eval_loss": 1.2}

        def save_model(self, output_dir: str | Path) -> None:
            out = Path(output_dir)
            out.mkdir(parents=True, exist_ok=True)
            (out / "adapter_config.json").write_text("{}", encoding="utf-8")

    fake_trainer = _FakeTrainer()
    monkeypatch.setattr(
        train_qlora,
        "build_model_and_tokenizer",
        lambda _cfg, smoke=False: (SimpleNamespace(name="tiny-mock"), _FakeTokenizer("tpl")),
    )
    monkeypatch.setattr(
        train_qlora,
        "build_trainer",
        lambda *_args, **_kwargs: fake_trainer,
    )

    dataset = {"train": _make_sample_records(per_task=1), "val": _make_sample_records(per_task=1)}
    result = train_qlora.train_once(cfg, dataset, output_dir=tmp_path, smoke=True)

    assert fake_trainer.trained is True
    assert result.eval_loss == pytest.approx(1.2)
    assert result.global_step == 2


# ==================================================================================================
# 4. Hotfix T4 — `meta.task_type` no data_module e geração do modelo treinado (`generate_fn`)
# ==================================================================================================


def _make_meta_records(per_task: int = 4) -> list[dict[str, Any]]:
    """Registros no formato REAL do corpus F2: `task_type`/`language` dentro de `meta`, não no topo."""
    return [
        {
            "messages": [
                {"role": "system", "content": "Você é um assistente clínico."},
                {"role": "user", "content": f"Pergunta {task} {index}"},
                {"role": "assistant", "content": f"Resposta {task} {index}"},
            ],
            "meta": {"id": f"{task}-{index}", "task_type": task, "language": "pt-BR", "source": "fake"},
        }
        for task in ("laudo", "qa_biomedical")
        for index in range(per_task)
    ]


def test_make_proxy_split_reads_task_type_from_meta() -> None:
    """Regressão: com `meta.task_type` o proxy estratifica por tipo (antes tudo caía em `unknown`)."""
    from finetuning import data_module

    proxy = data_module.make_proxy_split(_make_meta_records(per_task=4), fraction=0.5, seed=1)

    counts: dict[str, int] = {}
    for record in proxy:
        task_type = record["meta"]["task_type"]
        counts[task_type] = counts.get(task_type, 0) + 1
    assert counts == {"laudo": 2, "qa_biomedical": 2}


def test_compute_data_profile_reads_task_type_and_language_from_meta() -> None:
    """O perfil de dados usa `meta.task_type`/`meta.language`; sem `meta` mantém o fallback do topo."""
    from finetuning import data_module

    profile = data_module.compute_data_profile(_make_meta_records(per_task=3))

    assert profile["task_type_distribution"] == {"laudo": 3, "qa_biomedical": 3}
    assert profile["language_distribution"] == {"pt-BR": 6}
    assert data_module.compute_data_profile([{"messages": []}])["task_type_distribution"] == {"unknown": 1}


def test_train_once_smoke_returns_generate_fn_outside_serialization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`train_once` devolve `generate_fn` (preguiçoso) que não entra em `model_dump`/JSON."""
    from finetuning import train_qlora

    class _FakeTrainer:
        state = SimpleNamespace(global_step=2, log_history=[])

        def train(self, resume_from_checkpoint: Any = None) -> SimpleNamespace:
            return SimpleNamespace(global_step=2, training_loss=1.4)

        def evaluate(self) -> dict[str, float]:
            return {"eval_loss": 1.2}

        def save_model(self, output_dir: str | Path) -> None:
            Path(output_dir).mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        train_qlora, "build_model_and_tokenizer", lambda _cfg, smoke=False: (SimpleNamespace(), _FakeTokenizer("tpl"))
    )
    monkeypatch.setattr(train_qlora, "build_trainer", lambda *_args, **_kwargs: _FakeTrainer())

    cfg = load_qlora_config(QLORA_YAML)
    result = train_qlora.train_once(cfg, {"train": [], "val": []}, output_dir=tmp_path, smoke=True)

    assert callable(result.generate_fn)
    assert "generate_fn" not in result.model_dump()
    assert "generate_fn" not in result.model_dump_json()


def test_prepare_dataset_for_model_merges_system_without_mutating_input() -> None:
    """Gemma/Tucano: o `system` é fundido no `user` de todos os splits em lista; a entrada fica intacta."""
    from finetuning import train_qlora

    hpo_cfg = load_hpo_config(HPO_YAML)
    records = _make_meta_records(per_task=1)
    dataset = {"train": records, "val": records}

    prepared = train_qlora._prepare_dataset_for_model(dataset, hpo_cfg.pool["gemma3-1b"])

    assert all(m["role"] != "system" for r in prepared["train"] for m in r["messages"])
    assert prepared["val"][0]["messages"][0]["content"].startswith("Você é um assistente clínico.")
    assert records[0]["messages"][0]["role"] == "system"
    assert train_qlora._prepare_dataset_for_model(dataset, hpo_cfg.pool["qwen25-1_5b"]) == dataset
    assert train_qlora._prepare_dataset_for_model(dataset, None) is dataset


def test_resolve_model_entry_matches_pool_by_hf_id() -> None:
    """O `base_model` do cfg é mapeado para a entrada do pool; modelo fora do pool vira `None`."""
    from finetuning import train_qlora

    cfg = load_qlora_config(QLORA_YAML)
    qwen3_cfg = QLoRAConfig.model_validate({**cfg.model_dump(), "base_model": "Qwen/Qwen3-1.7B"})
    unknown_cfg = QLoRAConfig.model_validate({**cfg.model_dump(), "base_model": "org/modelo-fora-do-pool"})

    entry = train_qlora._resolve_model_entry(qwen3_cfg)
    assert entry is not None and entry.enable_thinking is False
    assert train_qlora._resolve_model_entry(unknown_cfg) is None


def test_build_generate_fn_is_greedy_uses_chat_template_and_restores_train_mode() -> None:
    """Closure de geração: greedy, template do modelo com `add_generation_prompt`, decodifica só os novos tokens."""
    torch = pytest.importorskip("torch")
    from finetuning import train_qlora

    hpo_cfg = load_hpo_config(HPO_YAML)
    qwen3 = hpo_cfg.pool["qwen3-1_7b"]

    class _Encoded(dict):
        def to(self, device: Any) -> "_Encoded":
            self["moved_to"] = device
            return self

    class _Tokenizer(_FakeTokenizer):
        pad_token_id = 0

        def __call__(self, text: str, **kwargs: Any) -> _Encoded:
            self.encoded_text, self.encode_kwargs = text, kwargs
            return _Encoded(input_ids=torch.tensor([[5, 6, 7]]))

        def decode(self, ids: Any, skip_special_tokens: bool = False) -> str:
            self.decoded_ids = ids.tolist()
            return "  yes. resposta  "

    class _Model:
        device = "cpu"
        training = True

        def eval(self) -> None:
            self.training = False

        def train(self) -> None:
            self.training = True

        def generate(self, **kwargs: Any) -> Any:
            self.generate_kwargs = kwargs
            return torch.tensor([[5, 6, 7, 11, 12]])

    tokenizer, model = _Tokenizer("qwen3-template"), _Model()
    generate_fn = train_qlora.build_generate_fn(model, tokenizer, qwen3)

    answer = generate_fn([{"role": "system", "content": "S"}, {"role": "user", "content": "U"}])

    assert answer == "yes. resposta"
    assert tokenizer.last_kwargs["add_generation_prompt"] is True
    assert tokenizer.last_kwargs["enable_thinking"] is False
    assert tokenizer.encode_kwargs["add_special_tokens"] is False
    assert model.generate_kwargs["do_sample"] is False
    assert 0 < model.generate_kwargs["max_new_tokens"] <= 1024
    assert tokenizer.decoded_ids == [11, 12]
    assert model.training is True


def test_render_generation_prompt_merges_system_for_gemma_and_has_plain_fallback() -> None:
    """Gemma mescla `system` no `user`; sem entrada no pool e sem template o prompt cai em texto simples."""
    from finetuning import train_qlora

    gemma = load_hpo_config(HPO_YAML).pool["gemma3-1b"]
    messages = [{"role": "system", "content": "SIS"}, {"role": "user", "content": "PERGUNTA"}]

    tokenizer = _FakeTokenizer("gemma-template")
    train_qlora._render_generation_prompt(messages, tokenizer, gemma)
    assert [m["role"] for m in tokenizer.last_messages or []] == ["user"]
    assert "SIS" in (tokenizer.last_messages or [{}])[0]["content"]

    plain = train_qlora._render_generation_prompt(messages, SimpleNamespace(chat_template=None), None)
    assert plain.endswith("assistant:")
    assert "PERGUNTA" in plain
