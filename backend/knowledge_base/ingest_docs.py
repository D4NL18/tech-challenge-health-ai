"""
==================================================================================================
MÓDULO: knowledge_base/ingest_docs.py — Ingestão Versionada de Protocolos RAG (Fase F6 6.4)
==================================================================================================
Objetivo:
    Orquestrar a esteira offline de ingestão:
      extração -> higienização (PII + injeção) -> chunking -> vetorização (com reuso por
      `content_sha256`) -> upsert em `protocol_chunks` -> sincronização opcional no File Search ->
      smoke test -> ativação atômica em `corpus_releases` -> limpeza opcional da versão anterior.

    Contém também `PostgresChunkStore` (SQL estritamente parametrizado via SQLAlchemy) e CLI
    offline para publicação de novas `corpus_version`.
==================================================================================================
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from app.assistant.retrieval.embeddings import EmbeddingService
from knowledge_base.chunking import ChunkRecord, chunk_sections
from knowledge_base.extract import (
    SanitizationReport,
    Section,
    extract_markdown_sections,
    extract_pdf_sections,
    sanitize_sections,
)


@dataclass(frozen=True)
class IngestionResult:
    """Resumo operacional de uma execução de ingestão versionada."""

    corpus_version: str
    total_chunks: int
    embedded: int
    reused: int
    quarantined: int
    activated: bool
    file_search_store: str | None = None
    previous_version: str | None = None


def _format_pgvector(vector: Sequence[float]) -> str:
    """Serializa lista de floats no literal textual aceito por pgvector (`[0.1,0.2,...]`)."""
    return "[" + ",".join(f"{float(v):.8f}" for v in vector) + "]"


def _parse_pgvector(raw: Any) -> list[float]:
    """Converte saída de coluna `vector` do PostgreSQL em `list[float]`."""
    if isinstance(raw, (list, tuple)):
        return [float(v) for v in raw]
    text_val = str(raw).strip()
    if text_val.startswith("[") and text_val.endswith("]"):
        inner = text_val[1:-1].strip()
        if not inner:
            return []
        return [float(part) for part in inner.split(",")]
    return []


class PostgresChunkStore:
    """
    Repositório SQL parametrizado para `protocol_chunks` e `corpus_releases` (migration 0002).
    Utilizado apenas pela CLI offline com o papel `healthai_ingest`.
    """

    def __init__(
        self,
        database_url: str,
        *,
        embedding_model: str = "intfloat/multilingual-e5-small",
    ) -> None:
        from sqlalchemy import create_engine

        self._engine = create_engine(database_url, future=True)
        self._embedding_model = embedding_model
        self._last_active_version: str | None = None
        self._last_active_file_search_store: str | None = None

    @property
    def active_version(self) -> str | None:
        from sqlalchemy import text

        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT corpus_version, gemini_file_search_store "
                    "FROM corpus_releases WHERE is_active = TRUE LIMIT 1"
                )
            ).fetchone()
        if row is None:
            return self._last_active_version
        self._last_active_version = row[0]
        self._last_active_file_search_store = row[1]
        return row[0]

    @property
    def active_file_search_store(self) -> str | None:
        _ = self.active_version
        return self._last_active_file_search_store

    def get_existing_embeddings(self, content_hashes: list[str]) -> dict[str, list[float]]:
        if not content_hashes:
            return {}
        from sqlalchemy import bindparam, text

        query = text(
            "SELECT DISTINCT ON (content_sha256) content_sha256, embedding::text "
            "FROM protocol_chunks "
            "WHERE content_sha256 IN :hashes "
            "ORDER BY content_sha256, created_at DESC"
        ).bindparams(bindparam("hashes", expanding=True))

        with self._engine.connect() as conn:
            rows = conn.execute(query, {"hashes": list(content_hashes)}).fetchall()
        return {str(row[0]): _parse_pgvector(row[1]) for row in rows}

    def upsert_chunks(self, corpus_version: str, records: list[dict[str, Any]]) -> int:
        if not records:
            return 0
        from sqlalchemy import text

        upsert_chunk_sql = text(
            """
            INSERT INTO protocol_chunks (
                chunk_id, doc_id, source_file, source_type, section_path,
                page_start, page_end, content, content_sha256, corpus_version,
                quarantined, embedding
            )
            VALUES (
                :chunk_id, :doc_id, :source_file, :source_type, :section_path,
                :page_start, :page_end, :content, :content_sha256, :corpus_version,
                :quarantined, CAST(:embedding AS vector)
            )
            ON CONFLICT (chunk_id) DO UPDATE SET
                doc_id = EXCLUDED.doc_id,
                source_file = EXCLUDED.source_file,
                source_type = EXCLUDED.source_type,
                section_path = EXCLUDED.section_path,
                page_start = EXCLUDED.page_start,
                page_end = EXCLUDED.page_end,
                content = EXCLUDED.content,
                content_sha256 = EXCLUDED.content_sha256,
                corpus_version = EXCLUDED.corpus_version,
                quarantined = EXCLUDED.quarantined,
                embedding = EXCLUDED.embedding
            """
        )
        upsert_release_sql = text(
            """
            INSERT INTO corpus_releases (
                corpus_version, embedding_model, is_active, chunk_count
            )
            VALUES (:corpus_version, :embedding_model, FALSE, :chunk_count)
            ON CONFLICT (corpus_version) DO UPDATE SET
                embedding_model = EXCLUDED.embedding_model,
                chunk_count = EXCLUDED.chunk_count
            """
        )

        payloads = [
            {
                "chunk_id": rec["chunk_id"],
                "doc_id": rec["doc_id"],
                "source_file": rec["source_file"],
                "source_type": rec["source_type"],
                "section_path": rec["section_path"],
                "page_start": rec.get("page_start"),
                "page_end": rec.get("page_end"),
                "content": rec["content"],
                "content_sha256": rec["content_sha256"],
                "corpus_version": corpus_version,
                "quarantined": bool(rec.get("quarantined", False)),
                "embedding": _format_pgvector(rec["embedding"]),
            }
            for rec in records
        ]

        with self._engine.begin() as conn:
            conn.execute(upsert_chunk_sql, payloads)
            conn.execute(
                upsert_release_sql,
                {
                    "corpus_version": corpus_version,
                    "embedding_model": self._embedding_model,
                    "chunk_count": len(payloads),
                },
            )
        return len(payloads)

    def activate_corpus_version(
        self,
        corpus_version: str,
        file_search_store: str | None = None,
    ) -> None:
        from sqlalchemy import text

        deactivate_sql = text(
            "UPDATE corpus_releases SET is_active = FALSE WHERE is_active = TRUE"
        )
        activate_sql = text(
            """
            INSERT INTO corpus_releases (
                corpus_version, embedding_model, gemini_file_search_store,
                is_active, activated_at
            )
            VALUES (
                :corpus_version, :embedding_model, :file_search_store,
                TRUE, now()
            )
            ON CONFLICT (corpus_version) DO UPDATE SET
                is_active = TRUE,
                gemini_file_search_store = EXCLUDED.gemini_file_search_store,
                activated_at = now()
            """
        )

        with self._engine.begin() as conn:
            conn.execute(deactivate_sql)
            conn.execute(
                activate_sql,
                {
                    "corpus_version": corpus_version,
                    "embedding_model": self._embedding_model,
                    "file_search_store": file_search_store,
                },
            )
        self._last_active_version = corpus_version
        self._last_active_file_search_store = file_search_store

    def delete_corpus_version(self, corpus_version: str) -> None:
        from sqlalchemy import text

        with self._engine.begin() as conn:
            conn.execute(
                text("DELETE FROM protocol_chunks WHERE corpus_version = :corpus_version"),
                {"corpus_version": corpus_version},
            )
            conn.execute(
                text(
                    "DELETE FROM corpus_releases "
                    "WHERE corpus_version = :corpus_version AND is_active = FALSE"
                ),
                {"corpus_version": corpus_version},
            )


def ingest_chunks(
    chunks: Sequence[ChunkRecord],
    *,
    corpus_version: str,
    embedding_service: Any,
    store: Any,
    smoke_fn: Callable[[str], bool] | None = None,
    file_search_sync_fn: Callable[[str, list[ChunkRecord]], str | None] | None = None,
    delete_previous: bool = False,
    delete_file_search_fn: Callable[[str], None] | None = None,
) -> IngestionResult:
    """
    Executa a ingestão versionada de chunks:
      1. Rejeita lista vazia com `ValueError` sem tocar na versão ativa.
      2. Reaproveita embeddings já persistidos por `content_sha256` (0 chamadas ao modelo
         quando nenhum trecho mudou).
      3. Faz upsert em `store.upsert_chunks`.
      4. Opcionalmente sincroniza o store do File Search (`file_search_sync_fn`) com trechos
         não quarentenados — qualquer exceção bloqueia a ativação.
      5. Executa `smoke_fn(corpus_version)` — falha levanta `RuntimeError` e bloqueia ativação.
      6. Ativa `corpus_version` (e `file_search_store`) atomicamente no `store`.
      7. Opcionalmente remove a versão anterior (e o store anterior) após a ativação.
    """
    if not chunks:
        raise ValueError("A lista de chunks não pode estar vazia para ingestão.")

    seen_ids: set[str] = set()
    unique_chunks: list[ChunkRecord] = []
    for chunk in chunks:
        if chunk.chunk_id not in seen_ids:
            seen_ids.add(chunk.chunk_id)
            unique_chunks.append(chunk)

    unique_hashes = list(dict.fromkeys(chunk.content_sha256 for chunk in unique_chunks))
    existing_embeddings: dict[str, list[float]] = dict(
        store.get_existing_embeddings(unique_hashes)
    )

    missing_chunks = [
        chunk for chunk in unique_chunks if chunk.content_sha256 not in existing_embeddings
    ]

    embedded_count = 0
    if missing_chunks:
        # Deduplica textos a vetorizar por content_sha256 dentro do próprio lote
        unique_missing_by_hash: dict[str, ChunkRecord] = {}
        for chunk in missing_chunks:
            unique_missing_by_hash.setdefault(chunk.content_sha256, chunk)

        ordered_hashes = list(unique_missing_by_hash.keys())
        texts_to_embed = [unique_missing_by_hash[h].vectorized_text for h in ordered_hashes]
        vectors = embedding_service.embed_passages(texts_to_embed)
        if len(vectors) != len(ordered_hashes):
            raise RuntimeError(
                f"Quantidade de embeddings ({len(vectors)}) difere dos textos ({len(ordered_hashes)})."
            )
        for sha, vec in zip(ordered_hashes, vectors):
            existing_embeddings[sha] = [float(v) for v in vec]
        embedded_count = len(missing_chunks)

    reused_count = len(unique_chunks) - embedded_count
    quarantined_count = sum(1 for chunk in unique_chunks if chunk.quarantined)

    records: list[dict[str, Any]] = [
        {
            "chunk_id": chunk.chunk_id,
            "doc_id": chunk.doc_id,
            "source_file": chunk.source_file,
            "source_type": chunk.source_type,
            "section_path": chunk.section_path,
            "page_start": chunk.page_start,
            "page_end": chunk.page_end,
            "content": chunk.content,
            "content_sha256": chunk.content_sha256,
            "corpus_version": corpus_version,
            "quarantined": chunk.quarantined,
            "embedding": existing_embeddings[chunk.content_sha256],
        }
        for chunk in unique_chunks
    ]

    store.upsert_chunks(corpus_version, records)

    file_search_store: str | None = None
    if file_search_sync_fn is not None:
        clean_chunks = [chunk for chunk in unique_chunks if not chunk.quarantined]
        file_search_store = file_search_sync_fn(corpus_version, clean_chunks)

    if smoke_fn is not None:
        smoke_ok = smoke_fn(corpus_version)
        if not smoke_ok:
            raise RuntimeError(
                f"Smoke test falhou para corpus_version '{corpus_version}'; ativação bloqueada."
            )

    previous_version: str | None = getattr(store, "active_version", None)
    previous_fs_store: str | None = getattr(store, "active_file_search_store", None)

    store.activate_corpus_version(corpus_version, file_search_store=file_search_store)

    if delete_previous and previous_version and previous_version != corpus_version:
        if hasattr(store, "delete_corpus_version"):
            store.delete_corpus_version(previous_version)
        if (
            delete_file_search_fn is not None
            and previous_fs_store
            and previous_fs_store != file_search_store
        ):
            delete_file_search_fn(previous_fs_store)

    return IngestionResult(
        corpus_version=corpus_version,
        total_chunks=len(unique_chunks),
        embedded=embedded_count,
        reused=reused_count,
        quarantined=quarantined_count,
        activated=True,
        file_search_store=file_search_store,
        previous_version=previous_version,
    )


def load_vectorization_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Carrega parâmetros de vetorização a partir de `knowledge_base/config/vectorization.yaml`."""
    resolved = (
        Path(config_path)
        if config_path is not None
        else Path(__file__).resolve().parent / "config" / "vectorization.yaml"
    )
    with resolved.open("r", encoding="utf-8") as fp:
        return yaml.safe_load(fp) or {}


def collect_corpus_sections(
    *,
    docs_dir: Path,
    internal_protocols_dir: Path,
    doc_version: str = "1.0",
) -> tuple[list[Section], SanitizationReport]:
    """Extrai e higieniza PDFs de diretrizes e Markdowns de protocolos internos."""
    raw_sections: list[Section] = []

    if docs_dir.exists():
        for pdf_file in sorted(docs_dir.glob("*.pdf")):
            raw_sections.extend(
                extract_pdf_sections(
                    pdf_file,
                    doc_id=pdf_file.stem,
                    source_type="guideline",
                    doc_version=doc_version,
                )
            )

    if internal_protocols_dir.exists():
        for md_file in sorted(internal_protocols_dir.glob("*.md")):
            raw_sections.extend(
                extract_markdown_sections(
                    md_file,
                    doc_id=md_file.stem,
                    source_type="internal_protocol",
                    doc_version=doc_version,
                )
            )

    report = sanitize_sections(raw_sections)
    all_sanitized = [*report.clean_sections, *report.quarantined_sections]
    return all_sanitized, report


def main(argv: Sequence[str] | None = None) -> int:
    """CLI offline para ingestão versionada de protocolos no PostgreSQL/pgvector."""
    parser = argparse.ArgumentParser(
        description="Ingestão versionada offline da base de conhecimento RAG (pgvector)."
    )
    parser.add_argument(
        "--corpus-version",
        default=datetime.now(timezone.utc).strftime("v%Y-%m-%d-%H%M%S"),
        help="Identificador da nova corpus_version.",
    )
    parser.add_argument(
        "--database-url",
        default=os.environ.get("INGEST_DATABASE_URL") or os.environ.get("DATABASE_URL", ""),
        help="URL de conexão PostgreSQL do papel `healthai_ingest`.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Caminho opcional para vectorization.yaml.",
    )
    parser.add_argument(
        "--delete-previous",
        action="store_true",
        help="Remove a corpus_version anterior após a ativação bem-sucedida.",
    )
    args = parser.parse_args(argv)

    if not args.database_url:
        raise SystemExit("Erro: informe --database-url ou defina INGEST_DATABASE_URL / DATABASE_URL.")

    cfg = load_vectorization_config(args.config)
    chunk_cfg = cfg.get("chunking", {})
    emb_cfg = cfg.get("embeddings", {})

    base_dir = Path(__file__).resolve().parent
    sections, report = collect_corpus_sections(
        docs_dir=base_dir / "docs",
        internal_protocols_dir=base_dir / "internal_protocols",
        doc_version=args.corpus_version,
    )
    chunks = chunk_sections(
        sections,
        chunk_size_tokens=int(chunk_cfg.get("chunk_size_tokens", 350)),
        chunk_overlap_tokens=int(chunk_cfg.get("chunk_overlap_tokens", 50)),
        contextual_header_enabled=bool(chunk_cfg.get("contextual_header_enabled", True)),
    )

    model_name = str(emb_cfg.get("default_model", "intfloat/multilingual-e5-small"))
    embedding_service = EmbeddingService(
        model_name=model_name,
        cache_max_size=int(emb_cfg.get("query_cache_max_size", 512)),
        normalize=bool(emb_cfg.get("normalize_embeddings", True)),
    )
    store = PostgresChunkStore(args.database_url, embedding_model=model_name)

    result = ingest_chunks(
        chunks,
        corpus_version=args.corpus_version,
        embedding_service=embedding_service,
        store=store,
        delete_previous=bool(args.delete_previous),
    )
    print(
        f"Ingestão concluída: version={result.corpus_version} "
        f"total={result.total_chunks} embedded={result.embedded} reused={result.reused} "
        f"quarantined={result.quarantined} pii_masked={report.pii_masked_count} "
        f"activated={result.activated}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
