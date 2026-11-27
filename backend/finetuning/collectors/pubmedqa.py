"""collectors/pubmedqa.py — coletor PubMedQA (pqa_labeled, 1.000 itens) -> QA_BIOMEDICAL (F1 passo 1.3)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Final

from finetuning.schemas import CorpusRecord, TaskType, make_record_id

logger = logging.getLogger(__name__)

SOURCE_NAME: Final[str] = "pubmedqa"
DATASET_ID: Final[str] = "qiaojin/PubMedQA"
DATASET_CONFIG: Final[str] = "pqa_labeled"
DATASET_SPLIT: Final[str] = "train"
RAW_FILENAME: Final[str] = "pubmedqa_pqa_labeled.json"
# Licença do PubMedQA (repositório pubmedqa/pubmedqa): MIT.
PUBMEDQA_LICENSE: Final[str] = "MIT"
PUBMEDQA_VERSION: Final[str] = "pqa_labeled"
SOURCE_LANGUAGE: Final[str] = "en"


class PubMedQACollector:
    """Converte o PubMedQA rotulado em registros de QA biomédico (contexto em `input`)."""

    name = SOURCE_NAME

    def download(self, dest_dir: Path) -> Path:
        """Baixa via `datasets` e salva como JSON (lista de dicts) em `dest_dir`."""
        from datasets import load_dataset  # import tardio: dependência pesada/opcional

        dataset = load_dataset(DATASET_ID, DATASET_CONFIG)
        rows = [dict(row) for row in dataset[DATASET_SPLIT]]
        target = Path(dest_dir) / RAW_FILENAME
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        logger.info("pubmedqa baixado: %d itens", len(rows))
        return target

    def to_records(self, raw_path: Path) -> list[CorpusRecord]:
        """Lê o JSON bruto e mapeia cada item para CorpusRecord."""
        rows = json.loads(Path(raw_path).read_text(encoding="utf-8"))
        return [self._to_record(row) for row in rows]

    @staticmethod
    def _to_record(row: dict) -> CorpusRecord:
        """Contexto -> input; decisão + resposta longa -> output."""
        question = row["question"]
        contexts = row.get("context", {}).get("contexts", [])
        output = f"{row['final_decision']}. {row['long_answer']}"
        return CorpusRecord(
            id=make_record_id(SOURCE_NAME, str(row["pubid"]), question),
            source=SOURCE_NAME,
            task_type=TaskType.QA_BIOMEDICAL,
            instruction=question,
            input="\n".join(contexts),
            output=output,
            language=SOURCE_LANGUAGE,
            license=PUBMEDQA_LICENSE,
        )
