"""finetuning/build_corpus.py — consolida fontes JSONL em corpus_raw.jsonl + stats + manifest (F1 passo 1.8).

Uso (a partir de backend/):
    python -m finetuning.build_corpus --sources a.jsonl b.jsonl --out data/finetuning/corpus_raw.jsonl
"""

from __future__ import annotations

import argparse
import json
import logging
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from finetuning.io import ENCODING, read_jsonl, sha256_file, write_jsonl, write_manifest
from finetuning.schemas import CorpusRecord

logger = logging.getLogger(__name__)

DEFAULT_OUT: Final[str] = "data/finetuning/corpus_raw.jsonl"
DEFAULT_STATS: Final[str] = "reports/corpus_stats.json"
MANIFEST_NAME: Final[str] = "corpus_raw"
MANIFEST_VERSION: Final[str] = "1.0"
MANIFEST_LICENSE: Final[str] = "mista (ver campo source de cada registro)"
MANIFEST_SUFFIX: Final[str] = ".manifest.json"
STATS_INDENT: Final[int] = 2
BACKEND_ROOT: Final[Path] = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class CorpusStats:
    """Estatísticas agregadas do corpus consolidado."""

    total: int
    by_task_type: dict[str, int]
    by_source: dict[str, int]
    sha256: str


def _load_source(path: Path) -> list[CorpusRecord]:
    """Lê uma fonte; converte erro de validação em ValueError com o caminho."""
    try:
        return read_jsonl(path)
    except ValidationError as exc:
        raise ValueError(f"registro invalido em {path}: {exc}") from exc


def _dedupe(records: list[CorpusRecord]) -> list[CorpusRecord]:
    """Remove duplicatas por id, mantendo a primeira ocorrência."""
    unique: dict[str, CorpusRecord] = {}
    for record in records:
        unique.setdefault(record.id, record)
    logger.info("dedupe: %d -> %d registros", len(records), len(unique))
    return list(unique.values())


def _compute_stats(records: list[CorpusRecord], digest: str) -> CorpusStats:
    """Conta registros por task_type e source."""
    by_task = Counter(str(getattr(r.task_type, "value", r.task_type)) for r in records)
    by_source = Counter(r.source for r in records)
    return CorpusStats(len(records), dict(sorted(by_task.items())), dict(sorted(by_source.items())), digest)


def _write_stats(stats: CorpusStats, path: Path) -> None:
    """Grava as estatísticas em JSON determinístico."""
    data = {"total": stats.total, "by_task_type": stats.by_task_type,
            "by_source": stats.by_source, "sha256": stats.sha256}
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=STATS_INDENT) + "\n"
    Path(path).write_bytes(text.encode(ENCODING))


def build_corpus(sources: list[Path], out_path: Path, stats_path: Path) -> CorpusStats:
    """Consolida fontes JSONL (valida, deduplica por id), grava corpus, stats e manifest."""
    records = [rec for src in sources for rec in _load_source(Path(src))]
    unique = _dedupe(records)
    write_jsonl(unique, Path(out_path))
    stats = _compute_stats(unique, sha256_file(Path(out_path)))
    _write_stats(stats, Path(stats_path))
    manifest = Path(out_path).with_suffix(MANIFEST_SUFFIX)
    write_manifest(manifest, name=MANIFEST_NAME, version=MANIFEST_VERSION,
                   license=MANIFEST_LICENSE, sha256=stats.sha256, count=stats.total)
    logger.info("corpus consolidado: %d registros, sha256=%s", stats.total, stats.sha256)
    return stats


def _within_backend(path: Path) -> Path:
    """Resolve o caminho do CLI e exige que fique dentro de backend/ (evita path traversal)."""
    resolved = (BACKEND_ROOT / path).resolve()
    if not resolved.is_relative_to(BACKEND_ROOT):
        raise ValueError(f"caminho fora de backend/: {path.name}")
    return resolved


def main(argv: list[str] | None = None) -> int:
    """CLI: consolida fontes em corpus_raw.jsonl."""
    parser = argparse.ArgumentParser(description="Consolida fontes JSONL do corpus")
    parser.add_argument("--sources", nargs="+", required=True, type=Path)
    parser.add_argument("--out", type=Path, default=Path(DEFAULT_OUT))
    parser.add_argument("--stats", type=Path, default=Path(DEFAULT_STATS))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    sources = [_within_backend(p) for p in args.sources]
    build_corpus(sources, _within_backend(args.out), _within_backend(args.stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
