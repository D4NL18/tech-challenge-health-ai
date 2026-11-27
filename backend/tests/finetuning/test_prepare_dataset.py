"""Teste enxuto de integracao do prepare_dataset (F2 2.5) com NER stub (sem spaCy)."""
from __future__ import annotations

import json
from types import SimpleNamespace

from finetuning.io import sha256_file, write_jsonl
from finetuning.prepare_dataset import run
from finetuning.schemas import CorpusRecord, TaskType


def _stub_nlp(_text):
    return SimpleNamespace(ents=[])


def _record(i: int, task: TaskType, extra: str = "") -> CorpusRecord:
    return CorpusRecord(
        id=f"r{i:03d}", source="synthetic_x" if task is TaskType.LAUDO else "pubmedqa", task_type=task,
        instruction=f"Qual a conduta clinica numero {i} para esse quadro estudado{extra}?",
        output=f"A conduta {i} envolve acompanhamento clinico periodico e avaliacao de exames de imagem.",
        language="pt-BR" if task is TaskType.LAUDO else "en",
    )


def test_pipeline_end_to_end(tmp_path):
    letters = "abcdefghijklmnopqrstuvwxyz"
    records = [_record(i, TaskType.LAUDO if i % 2 else TaskType.QA_BIOMEDICAL, f" {letters[i % 26]}{letters[i // 26]}x")
               for i in range(40)]
    records.append(_record(99, TaskType.LAUDO, " CPF 123.456.789-09"))
    write_jsonl(records, tmp_path / "corpus_raw.jsonl")

    report = run(tmp_path, {"pt": _stub_nlp, "en": _stub_nlp})

    assert report["input_total"] == 41
    assert report["pii_substituida"]["synthetic_x"]["CPF"] == 1
    processed = {n: (tmp_path / "processed" / f"{n}.jsonl").read_text(encoding="utf-8") for n in ("train", "val", "test")}
    assert "123.456.789-09" not in "".join(processed.values())
    ids = {n: {json.loads(line)["meta"]["source_doc"] for line in t.splitlines()} for n, t in processed.items()}
    assert not (ids["train"] & ids["val"]) and not (ids["train"] & ids["test"]) and not (ids["val"] & ids["test"])
    stored = json.loads((tmp_path / "reports" / "test_sha256.json").read_text(encoding="utf-8"))
    assert stored["sha256"] == sha256_file(tmp_path / "processed" / "test.jsonl")
    assert (tmp_path / "dataset_card.md").exists() and (tmp_path / "reports" / "audit_sample.jsonl").exists()


def test_missing_ner_discards_fail_closed(tmp_path):
    write_jsonl([_record(1, TaskType.QA_BIOMEDICAL)], tmp_path / "corpus_raw.jsonl")
    report = run(tmp_path, {"pt": _stub_nlp, "en": None})
    assert report["output_total"] == 0
    assert report["discards_by_reason"] == {"ner_indisponivel": 1}
