"""
Testes TDD (F1, R2, tester#2) dos geradores sinteticos: templates deterministicos, QA de protocolos,
FAQ medica e build_corpus. Os modulos ainda nao existem: ate a R3 os testes falham por ImportError.

Premissas de interface (alem do contrato do orquestrador; ajustar se o developer divergir):
  - cliente LLM injetavel: objeto com `generate(prompt: str) -> str` (JSON cru);
  - ProtocolQAGenerator.generate(chunks) com chunks = list[(texto, source_file, page)];
    e generate_from_pdfs(pdf_paths) para fatiar PDFs;
  - PhysicianFAQGenerator.generate(topics) com topics = list[(topico, perfil)];
  - retriever: callable(query) -> list[(texto, source, page)];
  - build_corpus(sources: list[Path], out_path, stats_path) le jsonl de CorpusRecord.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from app.core.pii_patterns import PII_PATTERNS
from finetuning.schemas import P040_MARKER, CorpusRecord, SourceRef, TaskType

DETERMINISM_SIZE = 50
P040_SAMPLE = 500
PII_SAMPLE = 1000
PII_TARGET = 0.10
PII_TOLERANCE = 0.04
QUOTA_FAILURES = 2
# Entidades de identificacao direta que nunca podem aparecer no output.
STRICT_PII_KEYS = ("CPF", "EMAIL", "TELEFONE", "CNS", "CRM", "PESSOA")
NO_INFO = "Não há informações suficientes nos protocolos disponíveis."
DISCLAIMER = "Conteúdo educacional; a decisão clínica cabe ao médico responsável."
P040_REGEX = re.compile(re.escape(P040_MARKER))
TEMPLATE_KEYS = ["mammo", "pelvic", "rx", "proc"]


def _template_classes():
    from finetuning.synthetic import document_templates_generator as mod

    return {
        "mammo": mod.MammographyReportTemplate,
        "pelvic": mod.PelvicUltrasoundReportTemplate,
        "rx": mod.PrescriptionSuggestionTemplate,
        "proc": mod.ProcedureTemplate,
    }


@pytest.fixture(params=TEMPLATE_KEYS)
def template_cls(request):
    return _template_classes()[request.param]


def _planted_pii(text: str) -> bool:
    keys = STRICT_PII_KEYS + ("ENDERECO",)
    return any(PII_PATTERNS[key].search(text) for key in keys)


class TestTemplatesDeterminism:
    def test_same_seed_same_records(self, template_cls):
        first = template_cls().generate(DETERMINISM_SIZE, seed=7)
        second = template_cls().generate(DETERMINISM_SIZE, seed=7)
        assert [r.model_dump() for r in first] == [r.model_dump() for r in second]

    def test_different_seed_different_records(self, template_cls):
        first = template_cls().generate(DETERMINISM_SIZE, seed=1)
        second = template_cls().generate(DETERMINISM_SIZE, seed=2)
        assert [r.model_dump() for r in first] != [r.model_dump() for r in second]

    def test_returns_n_valid_records_with_unique_ids(self, template_cls):
        records = template_cls().generate(DETERMINISM_SIZE, seed=3)
        assert len(records) == DETERMINISM_SIZE
        assert all(isinstance(r, CorpusRecord) for r in records)
        assert len({r.id for r in records}) == DETERMINISM_SIZE


class TestTaskTypes:
    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            ("mammo", TaskType.LAUDO),
            ("pelvic", TaskType.LAUDO),
            ("rx", TaskType.RECEITA_SUGESTAO),
            ("proc", TaskType.PROCEDIMENTO),
        ],
    )
    def test_task_type(self, key, expected):
        records = _template_classes()[key]().generate(10, seed=1)
        assert {r.task_type for r in records} == {expected}


class TestPrescriptionP040:
    def test_all_outputs_have_marker(self):
        records = _template_classes()["rx"]().generate(P040_SAMPLE, seed=11)
        violations = [r.id for r in records if not P040_REGEX.search(r.output)]
        assert violations == []

    def test_marker_survives_other_seeds(self):
        for seed in (0, 1, 99):
            records = _template_classes()["rx"]().generate(100, seed=seed)
            assert all(P040_MARKER in r.output for r in records)


class TestReports:
    def test_birads_0_to_6_all_present(self):
        records = _template_classes()["mammo"]().generate(300, seed=5)
        found = set()
        for record in records:
            found.update(re.findall(r"BI-?RADS\s*[:=]?\s*([0-6])", record.output, re.IGNORECASE))
        assert found == {"0", "1", "2", "3", "4", "5", "6"}

    def test_pelvic_has_rotterdam_correlation(self):
        records = _template_classes()["pelvic"]().generate(50, seed=5)
        assert all("rotterdam" in r.output.lower() for r in records)

    def test_pelvic_outputs_vary(self):
        records = _template_classes()["pelvic"]().generate(200, seed=5)
        assert len({r.output for r in records}) > 1


class TestPlantedPII:
    @pytest.mark.parametrize("key", TEMPLATE_KEYS)
    def test_rate_about_ten_percent_in_input(self, key):
        records = _template_classes()[key]().generate(PII_SAMPLE, seed=42)
        rate = sum(_planted_pii(r.input) for r in records) / PII_SAMPLE
        assert abs(rate - PII_TARGET) <= PII_TOLERANCE

    @pytest.mark.parametrize("key", TEMPLATE_KEYS)
    def test_never_in_output(self, key):
        records = _template_classes()[key]().generate(PII_SAMPLE, seed=42)
        leaked = [
            r.id for r in records if any(PII_PATTERNS[k].search(r.output) for k in STRICT_PII_KEYS)
        ]
        assert leaked == []


class TestExportInternalProtocols:
    def test_writes_markdown_files(self, tmp_path):
        from finetuning.synthetic.document_templates_generator import export_internal_protocols

        export_internal_protocols(tmp_path)
        files = list(tmp_path.rglob("*.md"))
        assert files
        assert all(f.read_text(encoding="utf-8").strip() for f in files)


# ------------------------------------------------------------------------------------------------
# QA de protocolos (LLM mockado)
# ------------------------------------------------------------------------------------------------
class FakeLLM:
    """Cliente LLM falso: falha `fail_first` vezes (cota) e depois responde."""

    def __init__(self, response: str | None = None, fail_first: int = 0):
        self.response = response or json.dumps(
            {"pairs": [{"question": "O que indica o trecho?", "answer": f"Indica X. {DISCLAIMER}"}]}
        )
        self.calls = 0
        self.fail_first = fail_first

    def generate(self, prompt: str) -> str:
        self.calls += 1
        if self.calls <= self.fail_first:
            raise RuntimeError("429 RESOURCE_EXHAUSTED")
        return self.response


CHUNKS = [
    ("Trecho sobre BI-RADS 4 e biópsia.", "protocolo_mama.pdf", 3),
    ("Trecho sobre critérios de Rotterdam.", "protocolo_sop.pdf", 7),
]


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda *_: None)


def _protocol_generator(llm, cache_dir):
    from finetuning.synthetic.protocol_qa_generator import ProtocolQAGenerator

    return ProtocolQAGenerator(seed=1, llm_client=llm, cache_dir=cache_dir)


def _make_pdf(path: Path) -> Path:
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


class TestProtocolQA:
    def test_references_in_every_record(self, tmp_path):
        records = _protocol_generator(FakeLLM(), tmp_path).generate(CHUNKS)
        assert records
        for record in records:
            assert record.task_type is TaskType.PROTOCOL_QA
            assert record.references
            assert all(ref.source_file and ref.page is not None for ref in record.references)
        sources = {ref.source_file for r in records for ref in r.references}
        assert sources == {"protocolo_mama.pdf", "protocolo_sop.pdf"}

    def test_cache_second_run_skips_llm(self, tmp_path):
        llm = FakeLLM()
        first = _protocol_generator(llm, tmp_path).generate(CHUNKS)
        calls_after_first = llm.calls
        assert calls_after_first >= len(CHUNKS)
        second = _protocol_generator(llm, tmp_path).generate(CHUNKS)
        assert llm.calls == calls_after_first
        assert [r.model_dump() for r in first] == [r.model_dump() for r in second]

    def test_backoff_on_quota_error(self, tmp_path, no_sleep):
        llm = FakeLLM(fail_first=QUOTA_FAILURES)
        records = _protocol_generator(llm, tmp_path).generate(CHUNKS[:1])
        assert records
        assert llm.calls > QUOTA_FAILURES

    def test_invalid_json_is_discarded(self, tmp_path):
        llm = FakeLLM(response="isto nao e json {")
        assert _protocol_generator(llm, tmp_path).generate(CHUNKS[:1]) == []

    def test_empty_pairs_yield_no_record(self, tmp_path):
        llm = FakeLLM(response=json.dumps({"pairs": []}))
        assert _protocol_generator(llm, tmp_path).generate(CHUNKS[:1]) == []

    def test_slices_small_pdf(self, tmp_path):
        pytest.importorskip("pypdf")
        pdf = _make_pdf(tmp_path / "mini.pdf")
        generator = _protocol_generator(FakeLLM(), tmp_path / "cache")
        records = generator.generate_from_pdfs([pdf])
        assert all(r.references[0].source_file.endswith("mini.pdf") for r in records)


# ------------------------------------------------------------------------------------------------
# FAQ medica
# ------------------------------------------------------------------------------------------------
TOPICS = [("BI-RADS 3", "mastologista"), ("SOP e metformina", "ginecologista")]


class FaqLLM:
    """Chamada 1 (perguntas) devolve JSON de perguntas; chamada 2 devolve a resposta configurada."""

    def __init__(self, answer: str):
        self.answer = answer
        self.calls = 0

    def generate(self, prompt: str) -> str:
        self.calls += 1
        if self.calls % 2 == 1:
            return json.dumps({"questions": ["Qual a conduta descrita?"]})
        return json.dumps({"answer": self.answer})


def _faq_generator(llm, retriever):
    from finetuning.synthetic.physician_faq_generator import PhysicianFAQGenerator

    return PhysicianFAQGenerator(seed=1, llm_client=llm, retriever=retriever)


def _retriever(query):
    return [("Texto do protocolo sobre o tema.", "protocolo_mama.pdf", 12)]


class TestPhysicianFAQ:
    def test_retriever_references_copied(self):
        llm = FaqLLM(f"O protocolo descreve X. {DISCLAIMER}")
        records = _faq_generator(llm, _retriever).generate(TOPICS)
        assert records
        for record in records:
            assert record.task_type is TaskType.FAQ_MEDICO
            assert SourceRef(source_file="protocolo_mama.pdf", page=12) in record.references

    def test_insufficient_info_answer_dropped(self):
        assert _faq_generator(FaqLLM(NO_INFO), _retriever).generate(TOPICS) == []


# ------------------------------------------------------------------------------------------------
# build_corpus
# ------------------------------------------------------------------------------------------------
def _records(source: str, task: TaskType, n: int) -> list[CorpusRecord]:
    return [
        CorpusRecord(id=f"{source}-{i}", source=source, task_type=task, instruction="i", output=f"o{i}")
        for i in range(n)
    ]


def _write_source(path: Path, records: list[CorpusRecord]) -> Path:
    path.write_text("\n".join(r.model_dump_json() for r in records) + "\n", encoding="utf-8")
    return path


class TestBuildCorpus:
    def _sources(self, tmp_path):
        return [
            _write_source(tmp_path / "a.jsonl", _records("pubmedqa", TaskType.QA_BIOMEDICAL, 3)),
            _write_source(tmp_path / "b.jsonl", _records("synthetic", TaskType.PROTOCOL_QA, 2)),
        ]

    def test_twice_same_sha256(self, tmp_path):
        from finetuning.build_corpus import build_corpus

        sources = self._sources(tmp_path)
        hashes = []
        for run in ("1", "2"):
            out = tmp_path / f"corpus{run}.jsonl"
            build_corpus(sources, out, tmp_path / f"stats{run}.json")
            hashes.append(hashlib.sha256(out.read_bytes()).hexdigest())
        assert hashes[0] == hashes[1]

    def test_stats_counts(self, tmp_path):
        from finetuning.build_corpus import build_corpus

        stats_path = tmp_path / "stats.json"
        out = tmp_path / "c.jsonl"
        build_corpus(self._sources(tmp_path), out, stats_path)
        text = stats_path.read_text(encoding="utf-8")
        for token in ("qa_biomedical", "protocol_qa", "pubmedqa", "synthetic"):
            assert token in text
        assert len(out.read_text(encoding="utf-8").splitlines()) == 5

    def test_invalid_record_fails_clearly(self, tmp_path):
        from finetuning.build_corpus import build_corpus

        bad = tmp_path / "bad.jsonl"
        payload = {"id": "x", "source": "s", "task_type": "receita_sugestao",
                   "instruction": "i", "output": "sem marca"}
        bad.write_text(json.dumps(payload) + "\n", encoding="utf-8")
        with pytest.raises(ValueError):
            build_corpus([bad], tmp_path / "c.jsonl", tmp_path / "s.json")
