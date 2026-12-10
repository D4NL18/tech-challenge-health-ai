"""
==================================================================================================
MÓDULO: knowledge_base/file_search_sync.py — Sincronização opcional com Gemini File Search (F6 6.11)
==================================================================================================
Objetivo:
    Publicar uma cópia derivada dos trechos higienizados da `corpus_version` em um store do
    Gemini File Search (ADR-014), mantendo o pgvector como fonte única da verdade:
      - Quando `file_search_sync_enabled=False` (padrão no ADR-014 Adendo 2): no-op absoluto,
        retorna `None` sem acionar o cliente nem bloquear a ingestão.
      - Quando `file_search_sync_enabled=True`: exclui `quarantined=True`, deduplica por
        `chunk_id`, envia 1 documento `<chunk_id>.md` por trecho limpo com `custom_metadata`
        completo e `max_overlap_tokens=0`, e valida contagem `documentos == trechos`.
      - `delete_file_search_store`: remove store antigo com `force=True` somente após ativação.
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final, Protocol

from knowledge_base.chunking import ChunkRecord

DEFAULT_STORE_NAME_PREFIX: Final[str] = "healthai-protocols-"
_MIN_MAX_TOKENS_PER_CHUNK: Final[int] = 1024


class FileSearchSyncError(RuntimeError):
    """Erro levantado quando a sincronização com o Gemini File Search falha ou diverge."""


class FileSearchClientPort(Protocol):
    """Contrato mínimo de cliente File Search (compatível com adaptador real ou fake de teste)."""

    def create_store(self, display_name: str) -> str: ...

    def upload_document(
        self,
        *,
        store_name: str,
        filename: str,
        content: str,
        custom_metadata: dict[str, Any],
        chunking_config: dict[str, Any],
    ) -> dict[str, Any]: ...

    def list_documents(self, store_name: str) -> list[dict[str, Any]]: ...

    def delete_store(self, store_name: str, *, force: bool = False) -> None: ...


def _format_page_label(page_start: int | None, page_end: int | None) -> str:
    if page_start is None and page_end is None:
        return "N/A"
    if page_end is None or page_start == page_end:
        return str(page_start)
    if page_start is None:
        return str(page_end)
    return f"{page_start}-{page_end}"


def _format_chunk_document(chunk: ChunkRecord) -> str:
    page_label = _format_page_label(chunk.page_start, chunk.page_end)
    header = (
        f"[chunk_id: {chunk.chunk_id} | Documento: {chunk.doc_id} | "
        f"Seção: {chunk.section_path} | Página: {page_label}]"
    )
    return f"{header}\n\n{chunk.content}"


def _build_custom_metadata(chunk: ChunkRecord, corpus_version: str) -> dict[str, Any]:
    return {
        "chunk_id": chunk.chunk_id,
        "doc_id": chunk.doc_id,
        "source_type": chunk.source_type,
        "section_path": chunk.section_path,
        "page_start": chunk.page_start,
        "page_end": chunk.page_end,
        "corpus_version": corpus_version,
    }


def sync_file_search_store(
    corpus_version: str,
    chunks: Sequence[ChunkRecord],
    *,
    file_search_sync_enabled: bool = False,
    client: FileSearchClientPort | Any | None = None,
    store_name_prefix: str = DEFAULT_STORE_NAME_PREFIX,
) -> str | None:
    """
    Sincroniza trechos limpos para um store dedicado da `corpus_version` no Gemini File Search.

    Retorna `None` quando `file_search_sync_enabled=False`.
    Levanta `FileSearchSyncError` em qualquer erro de criação, upload ou divergência de contagem.
    """
    if not file_search_sync_enabled:
        return None

    if client is None:
        raise FileSearchSyncError(
            "Cliente Gemini File Search não fornecido com file_search_sync_enabled=True."
        )

    seen_ids: set[str] = set()
    clean_chunks: list[ChunkRecord] = []
    for chunk in chunks:
        if chunk.quarantined or chunk.chunk_id in seen_ids:
            continue
        seen_ids.add(chunk.chunk_id)
        clean_chunks.append(chunk)

    display_name = f"{store_name_prefix}{corpus_version}"
    try:
        store_name = client.create_store(display_name)
    except Exception as exc:
        raise FileSearchSyncError(
            f"Falha ao criar File Search Store '{display_name}': {exc}"
        ) from exc

    max_chunk_words = max((len(c.content.split()) for c in clean_chunks), default=0)
    max_tokens_per_chunk = max(_MIN_MAX_TOKENS_PER_CHUNK, max_chunk_words * 2 + 128)
    chunking_config: dict[str, Any] = {
        "white_space_config": {
            "max_tokens_per_chunk": max_tokens_per_chunk,
            "max_overlap_tokens": 0,
        }
    }

    for chunk in clean_chunks:
        filename = f"{chunk.chunk_id}.md"
        doc_content = _format_chunk_document(chunk)
        metadata = _build_custom_metadata(chunk, corpus_version)
        try:
            client.upload_document(
                store_name=store_name,
                filename=filename,
                content=doc_content,
                custom_metadata=metadata,
                chunking_config=chunking_config,
            )
        except Exception as exc:
            raise FileSearchSyncError(
                f"Falha ao enviar chunk '{chunk.chunk_id}' para '{store_name}': {exc}"
            ) from exc

    try:
        indexed_docs = client.list_documents(store_name)
    except Exception as exc:
        raise FileSearchSyncError(
            f"Falha ao validar contagem de documentos em '{store_name}': {exc}"
        ) from exc

    if len(indexed_docs) != len(clean_chunks):
        raise FileSearchSyncError(
            f"Contagem divergente no File Search Store '{store_name}': "
            f"esperado {len(clean_chunks)} documento(s), encontrado(s) {len(indexed_docs)}."
        )

    return store_name


def delete_file_search_store(
    store_name: str | None,
    *,
    client: FileSearchClientPort | Any | None = None,
) -> None:
    """Remove um File Search Store antigo com `force=True` após ativação da nova versão."""
    if not store_name:
        return
    if client is None:
        raise FileSearchSyncError("Cliente Gemini File Search não fornecido para remoção.")
    try:
        client.delete_store(store_name, force=True)
    except Exception as exc:
        raise FileSearchSyncError(
            f"Falha ao remover File Search Store '{store_name}': {exc}"
        ) from exc
