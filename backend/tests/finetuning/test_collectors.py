"""Testes dos coletores (F1 passos 1.2-1.4): PubMedQA e MedQuAD. Sem rede, exceto o teste `slow`.

Convenção assumida (a confirmar com o developer): `to_records(raw_path)` do PubMedQA recebe um
arquivo JSON com lista de dicts; o do MedQuAD recebe um diretório com arquivos XML.
"""

import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from finetuning.schemas import CorpusRecord, TaskType

FIXTURES = Path(__file__).parent / "fixtures"
PUBMEDQA_SAMPLE = FIXTURES / "pubmedqa_sample.json"
MEDQUAD_DIR = FIXTURES / "medquad"


class TestCollectorProtocol:
    def test_protocol_importable(self):
        from finetuning.collectors.base import CorpusCollector
        assert CorpusCollector is not None

    def test_concrete_collectors_have_name(self):
        from finetuning.collectors.medquad import MedQuADCollector
        from finetuning.collectors.pubmedqa import PubMedQACollector
        assert PubMedQACollector().name == "pubmedqa"
        assert MedQuADCollector().name == "medquad"


class TestPubMedQACollector:
    def test_download_calls_load_dataset_pqa_labeled_without_network(self, monkeypatch, tmp_path):
        rows = json.loads(PUBMEDQA_SAMPLE.read_text(encoding="utf-8"))
        fake_load = MagicMock(return_value={"train": rows})
        monkeypatch.setitem(sys.modules, "datasets", types.SimpleNamespace(load_dataset=fake_load))
        from finetuning.collectors.pubmedqa import PubMedQACollector

        path = PubMedQACollector().download(tmp_path)

        fake_load.assert_called_once()
        assert fake_load.call_args.args[:2] == ("qiaojin/PubMedQA", "pqa_labeled")
        assert Path(path).exists()

    def test_to_records_maps_fields(self):
        from finetuning.collectors.pubmedqa import PubMedQACollector
        records = PubMedQACollector().to_records(PUBMEDQA_SAMPLE)
        assert len(records) == 2 and all(isinstance(r, CorpusRecord) for r in records)
        first = next(r for r in records if r.instruction == "Does tamoxifen reduce recurrence?")
        assert "Background text one." in first.input and "Results text two." in first.input
        assert "yes" in first.output and "Tamoxifen reduced recurrence in the cohort." in first.output
        assert first.task_type is TaskType.QA_BIOMEDICAL
        assert first.language == "en" and first.license.strip() != ""
        assert first.source == "pubmedqa"

    def test_to_records_ids_deterministic_and_unique(self):
        from finetuning.collectors.pubmedqa import PubMedQACollector
        a = PubMedQACollector().to_records(PUBMEDQA_SAMPLE)
        b = PubMedQACollector().to_records(PUBMEDQA_SAMPLE)
        assert [r.id for r in a] == [r.id for r in b]
        assert len({r.id for r in a}) == len(a)


class TestMedQuADCollector:
    def test_filters_by_focus_drops_unanswered_and_sets_task_type(self):
        from finetuning.collectors.medquad import MedQuADCollector
        records = MedQuADCollector().to_records(MEDQUAD_DIR)
        instructions = {r.instruction for r in records}
        assert "What is breast cancer?" in instructions
        assert "How is mammography used?" in instructions
        assert "What are the symptoms of breast cancer?" not in instructions  # sem resposta
        assert all(r.task_type is TaskType.QA_HEALTH and r.output.strip() for r in records)
        assert all(r.language == "en" and r.license.strip() for r in records)

    def test_whole_word_match_sop_not_sopa(self):
        from finetuning.collectors.medquad import MedQuADCollector
        instructions = {r.instruction for r in MedQuADCollector().to_records(MEDQUAD_DIR)}
        assert "What is PCOS or SOP?" in instructions
        # "sopa" sozinho não pode casar "sop"
        assert "Is sopa a food? Tell me about sopa and diabetes." not in instructions

    def test_ids_deterministic(self):
        from finetuning.collectors.medquad import MedQuADCollector
        a = [r.id for r in MedQuADCollector().to_records(MEDQUAD_DIR)]
        b = [r.id for r in MedQuADCollector().to_records(MEDQUAD_DIR)]
        assert a == b and len(set(a)) == len(a)


@pytest.mark.slow
def test_real_download_pubmedqa(tmp_path):
    """Download real (Audit 4). Pulado sem rede ou sem a lib `datasets`."""
    pytest.importorskip("datasets")
    from finetuning.collectors.pubmedqa import PubMedQACollector
    try:
        path = PubMedQACollector().download(tmp_path)
    except Exception as exc:  # sem rede
        pytest.skip(f"sem rede: {exc}")
    assert len(PubMedQACollector().to_records(path)) > 0
