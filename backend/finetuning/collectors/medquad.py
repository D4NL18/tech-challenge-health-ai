"""collectors/medquad.py — coletor MedQuAD filtrado por foco P-042 -> QA_HEALTH (F1 passo 1.4)."""

from __future__ import annotations

import io
import logging
import re
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Final, Iterator

from finetuning.schemas import FOCUS_KEYWORDS, CorpusRecord, TaskType, make_record_id

logger = logging.getLogger(__name__)

SOURCE_NAME: Final[str] = "medquad"
MEDQUAD_ZIP_URL: Final[str] = "https://github.com/abachaa/MedQuAD/archive/refs/heads/master.zip"
DOWNLOAD_TIMEOUT_SECONDS: Final[int] = 120
EXTRACT_SUBDIR: Final[str] = "medquad_raw"
# Licença do MedQuAD (abachaa/MedQuAD): CC BY 4.0 (conforme README do repositório; reconfirmar na Audit).
MEDQUAD_LICENSE: Final[str] = "CC BY 4.0"
MEDQUAD_VERSION: Final[str] = "master"
SOURCE_LANGUAGE: Final[str] = "en"
# Termos de até este tamanho (ex.: "sop", "pcos") exigem palavra inteira; os demais são
# radicais (ex.: "mammogra") e casam como prefixo de palavra.
WHOLE_WORD_MAX_LENGTH: Final[int] = 4


def _keyword_pattern(keyword: str) -> str:
    """Regex de um termo: palavra inteira se curto, prefixo de palavra se radical."""
    suffix = r"(?!\w)" if len(keyword) <= WHOLE_WORD_MAX_LENGTH else ""
    return rf"(?<!\w){re.escape(keyword)}{suffix}"


FOCUS_REGEX: Final[re.Pattern[str]] = re.compile(
    "|".join(_keyword_pattern(k) for k in FOCUS_KEYWORDS), re.IGNORECASE
)


def matches_focus(text: str) -> bool:
    """True se o texto contém algum termo de foco (palavra inteira / início de palavra)."""
    return FOCUS_REGEX.search(text) is not None


class MedQuADCollector:
    """Extrai QAs do MedQuAD (XML), mantendo só os do escopo e com resposta."""

    name = SOURCE_NAME

    def download(self, dest_dir: Path) -> Path:
        """Baixa o zip do repositório e extrai; devolve o diretório extraído."""
        target = Path(dest_dir) / EXTRACT_SUBDIR
        target.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(MEDQUAD_ZIP_URL, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            payload = response.read()
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            archive.extractall(target)
        logger.info("medquad extraído em %s", target)
        return target

    def to_records(self, raw_path: Path) -> list[CorpusRecord]:
        """Percorre `*.xml` (ordenado) e devolve os registros filtrados."""
        records: list[CorpusRecord] = []
        for xml_file in sorted(Path(raw_path).rglob("*.xml")):
            records.extend(self._records_from_file(xml_file))
        logger.info("medquad: %d registros no foco", len(records))
        return records

    def _records_from_file(self, xml_file: Path) -> Iterator[CorpusRecord]:
        """Gera registros de um documento XML; arquivo malformado é logado e ignorado."""
        try:
            root = ET.parse(xml_file).getroot()
        except ET.ParseError:
            logger.warning("xml inválido ignorado: %s", xml_file.name)
            return
        focus = (root.findtext("Focus") or "").strip()
        doc_id = root.get("id", xml_file.stem)
        for pair in root.iter("QAPair"):
            record = self._pair_to_record(pair, focus, doc_id)
            if record is not None:
                yield record

    @staticmethod
    def _pair_to_record(pair: ET.Element, focus: str, doc_id: str) -> CorpusRecord | None:
        """Converte um QAPair; None se sem resposta ou fora do foco."""
        question = (pair.findtext("Question") or "").strip()
        answer = (pair.findtext("Answer") or "").strip()
        if not question or not answer or not matches_focus(f"{focus} {question}"):
            return None
        return CorpusRecord(
            id=make_record_id(SOURCE_NAME, doc_id, pair.get("pid", ""), question),
            source=SOURCE_NAME,
            task_type=TaskType.QA_HEALTH,
            instruction=question,
            output=answer,
            language=SOURCE_LANGUAGE,
            license=MEDQUAD_LICENSE,
        )
