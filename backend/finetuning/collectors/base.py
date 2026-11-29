"""collectors/base.py — contrato (Protocol) dos coletores de corpus (F1)."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from finetuning.schemas import CorpusRecord


class CorpusCollector(Protocol):
    """Coletor: baixa a fonte bruta e a converte em CorpusRecord."""

    name: str

    def download(self, dest_dir: Path) -> Path:
        """Baixa a fonte para `dest_dir` e devolve o caminho bruto."""
        ...

    def to_records(self, raw_path: Path) -> list[CorpusRecord]:
        """Converte o dado bruto em registros do corpus."""
        ...
