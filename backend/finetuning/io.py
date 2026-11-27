"""finetuning/io.py — leitura/escrita JSONL idempotente, sha256 e manifest do corpus (F1 passo 1.2).

Idempotência: registros ordenados por id, UTF-8 sem escape ASCII, newline final, mesmos bytes sempre.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Final

from finetuning.schemas import CorpusRecord

logger = logging.getLogger(__name__)

ENCODING: Final[str] = "utf-8"
HASH_CHUNK_BYTES: Final[int] = 1024 * 1024
MANIFEST_INDENT: Final[int] = 2


def read_jsonl(path: Path) -> list[CorpusRecord]:
    """Lê um JSONL validando cada linha como CorpusRecord (inválido levanta ValidationError)."""
    lines = Path(path).read_text(encoding=ENCODING).splitlines()
    return [CorpusRecord.model_validate_json(line) for line in lines if line.strip()]


def write_jsonl(records: list[CorpusRecord], path: Path) -> None:
    """Grava registros ordenados por id; saída determinística (idempotente)."""
    ordered = sorted(records, key=lambda record: record.id)
    lines = [json.dumps(r.model_dump(mode="json"), ensure_ascii=False, sort_keys=True) for r in ordered]
    body = "\n".join(lines) + "\n" if lines else ""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(body.encode(ENCODING))
    logger.info("jsonl gravado: %s (%d registros)", path, len(ordered))


def sha256_file(path: Path) -> str:
    """Hash sha256 hex do arquivo, lido em blocos."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_manifest(path: Path, *, name: str, version: str, license: str, sha256: str, count: int) -> None:
    """Grava o manifest (fonte, versão, licença, hash, contagem) de forma determinística."""
    data = {"name": name, "version": version, "license": license, "sha256": sha256, "count": count}
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=MANIFEST_INDENT) + "\n"
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(text.encode(ENCODING))
