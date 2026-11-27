"""Testes de finetuning/io.py (F1 passo 1.2): leitura/escrita JSONL idempotente, sha256 e manifest."""

import hashlib
import json
import re
from pathlib import Path

import pytest

from finetuning.schemas import CorpusRecord, P040_MARKER, TaskType

FIXTURE = Path(__file__).parent / "fixtures" / "corpus_sample.jsonl"
EXPECTED_SAMPLE_SIZE = 20
SHA256_HEX_LENGTH = 64


@pytest.fixture
def io_module():
    """Importa o módulo sob teste; ausência = ImportError (TDD vermelho)."""
    from finetuning import io
    return io


@pytest.fixture
def sample_records(io_module):
    return io_module.read_jsonl(FIXTURE)


class TestFixtureContract:
    def test_fixture_has_20_valid_records_covering_all_task_types(self, sample_records):
        assert len(sample_records) == EXPECTED_SAMPLE_SIZE
        assert all(isinstance(r, CorpusRecord) for r in sample_records)
        assert {r.task_type for r in sample_records} == set(TaskType)

    def test_every_prescription_has_p040_marker(self, sample_records):
        receitas = [r for r in sample_records if r.task_type is TaskType.RECEITA_SUGESTAO]
        assert receitas
        assert all(P040_MARKER in r.output for r in receitas)

    def test_fixture_has_planted_fictional_pii(self, sample_records):
        cpf = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}")
        assert sum(1 for r in sample_records if cpf.search(r.input)) >= 1


class TestReadJsonl:
    def test_returns_corpus_records_with_unicode_preserved(self, io_module, tmp_path):
        path = tmp_path / "a.jsonl"
        line = json.dumps({"id": "x1", "source": "s", "task_type": "qa_health",
                           "instruction": "q", "output": "ação — ok"}, ensure_ascii=False)
        path.write_text(line + "\n", encoding="utf-8")
        [record] = io_module.read_jsonl(path)
        assert record.output == "ação — ok"

    def test_invalid_record_raises(self, io_module, tmp_path):
        path = tmp_path / "bad.jsonl"
        path.write_text('{"id": "", "source": "s", "task_type": "qa_health", "instruction": "q", "output": "o"}\n',
                        encoding="utf-8")
        with pytest.raises(Exception):
            io_module.read_jsonl(path)

    def test_receita_without_marker_raises(self, io_module, tmp_path):
        path = tmp_path / "bad2.jsonl"
        path.write_text('{"id": "r1", "source": "s", "task_type": "receita_sugestao", "instruction": "q", "output": "sem marca"}\n',
                        encoding="utf-8")
        with pytest.raises(Exception):
            io_module.read_jsonl(path)


class TestWriteJsonl:
    def test_sorted_by_id_with_trailing_newline_and_no_ascii_escape(self, io_module, sample_records, tmp_path):
        out = tmp_path / "out.jsonl"
        io_module.write_jsonl(sample_records, out)
        raw = out.read_bytes()
        assert raw.endswith(b"\n") and not raw.endswith(b"\n\n")
        text = raw.decode("utf-8")
        assert "\\u" not in text and "SUGESTÃO" in text
        ids = [json.loads(line)["id"] for line in text.splitlines()]
        assert ids == sorted(ids) and len(ids) == EXPECTED_SAMPLE_SIZE

    def test_idempotent_same_bytes_twice_and_regardless_of_input_order(self, io_module, sample_records, tmp_path):
        first, second, shuffled = tmp_path / "1.jsonl", tmp_path / "2.jsonl", tmp_path / "3.jsonl"
        io_module.write_jsonl(sample_records, first)
        io_module.write_jsonl(sample_records, second)
        io_module.write_jsonl(list(reversed(sample_records)), shuffled)
        digest = io_module.sha256_file
        assert digest(first) == digest(second) == digest(shuffled)

    def test_roundtrip_preserves_records(self, io_module, sample_records, tmp_path):
        out = tmp_path / "rt.jsonl"
        io_module.write_jsonl(sample_records, out)
        assert sorted(sample_records, key=lambda r: r.id) == io_module.read_jsonl(out)

    def test_empty_list_writes_empty_file(self, io_module, tmp_path):
        out = tmp_path / "empty.jsonl"
        io_module.write_jsonl([], out)
        assert io_module.read_jsonl(out) == []


class TestSha256File:
    def test_matches_hashlib(self, io_module, tmp_path):
        path = tmp_path / "f.bin"
        path.write_bytes(b"conteudo\n")
        assert io_module.sha256_file(path) == hashlib.sha256(b"conteudo\n").hexdigest()
        assert len(io_module.sha256_file(path)) == SHA256_HEX_LENGTH


class TestWriteManifest:
    def test_records_license_version_and_hash(self, io_module, tmp_path):
        path = tmp_path / "manifest.json"
        io_module.write_manifest(path, name="pubmedqa", version="1.0", license="MIT",
                                 sha256="ab" * 32, count=1000)
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["name"] == "pubmedqa" and data["version"] == "1.0"
        assert data["license"] == "MIT" and data["sha256"] == "ab" * 32 and data["count"] == 1000

    def test_manifest_is_deterministic(self, io_module, tmp_path):
        a, b = tmp_path / "a.json", tmp_path / "b.json"
        for p in (a, b):
            io_module.write_manifest(p, name="n", version="1", license="L", sha256="0" * 64, count=1)
        assert a.read_bytes() == b.read_bytes()
