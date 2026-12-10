"""
==================================================================================================
MÓDULO: knowledge_base/chunking.py — Chunking semântico por seção com cabeçalho contextual (F6 6.2)
==================================================================================================
Objetivo:
    Dividir seções extraídas em chunks respeitando limites de tokens e fronteiras de frase
    (sem cortar sentenças nem tabelas Markdown), gerando:
      - `vectorized_text`: cabeçalho contextual `"Documento: {title} | Seção: {section_path}\\n\\n{content}"`
      - `chunk_id`: `sha1(f"{source_file}|{section_path}|{content}")[:16]` (determinístico)
      - `content_sha256`: `sha256(vectorized_text)` (64 hex, usado para reuso de embeddings)
==================================================================================================
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from knowledge_base.extract import Section

DEFAULT_CHUNK_SIZE_TOKENS: Final[int] = 350
DEFAULT_CHUNK_OVERLAP_TOKENS: Final[int] = 50

_SENTENCE_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class ChunkRecord:
    """Unidade pronta para vetorização, persistência em `protocol_chunks` e File Search."""

    chunk_id: str
    doc_id: str
    source_file: str
    source_type: str
    section_path: str
    page_start: int | None
    page_end: int | None
    content: str
    vectorized_text: str
    content_sha256: str
    quarantined: bool = False
    doc_version: str = "1.0"


def _count_tokens(
    text: str,
    tokenizer: Callable[[str], Sequence[Any]] | None = None,
) -> int:
    """Conta tokens via tokenizer injetado ou contagem por espaços (fallback leve)."""
    if not text.strip():
        return 0
    if tokenizer is not None:
        return len(tokenizer(text))
    return len(text.split())


def _split_into_units(text: str) -> list[str]:
    """
    Quebra texto em unidades atômicas preservando tabelas Markdown inteiras e fronteiras
    de frase nos parágrafos textuais.
    """
    units: list[str] = []
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text.strip()) if p.strip()]

    for paragraph in paragraphs:
        lines = [ln.strip() for ln in paragraph.split("\n") if ln.strip()]
        is_table = len(lines) >= 2 and all("|" in ln for ln in lines)
        if is_table:
            units.append("\n".join(lines))
            continue

        flat_paragraph = " ".join(lines)
        sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(flat_paragraph) if s.strip()]
        units.extend(sentences)

    return units


def _build_contextual_text(
    title: str,
    section_path: str,
    content: str,
    *,
    contextual_header_enabled: bool = True,
) -> str:
    """Monta o texto vetorizado com cabeçalho contextual sem poluir `content`."""
    if not contextual_header_enabled:
        return content
    return f"Documento: {title} | Seção: {section_path}\n\n{content}"


def _make_chunk_id(source_file: str, section_path: str, content: str) -> str:
    """Calcula identificador determinístico de 16 hexadecimais (SHA-1 truncado)."""
    payload = f"{source_file}|{section_path}|{content}".encode("utf-8")
    return hashlib.sha1(payload).hexdigest()[:16]


def _make_content_sha256(vectorized_text: str) -> str:
    """Calcula SHA-256 (64 hexadecimais) do texto vetorizado para deduplicação de vetores."""
    return hashlib.sha256(vectorized_text.encode("utf-8")).hexdigest()


def _select_overlap_units(
    current_units: list[str],
    overlap_budget: int,
    max_chunk_tokens: int,
    tokenizer: Callable[[str], Sequence[Any]] | None,
) -> list[str]:
    """Seleciona frases finais do chunk anterior que caibam no orçamento de sobreposição."""
    if overlap_budget <= 0 or len(current_units) <= 1:
        return []

    selected: list[str] = []
    acc_tokens = 0
    for unit in reversed(current_units):
        unit_tokens = _count_tokens(unit, tokenizer)
        if acc_tokens + unit_tokens > overlap_budget:
            break
        if acc_tokens + unit_tokens >= max_chunk_tokens:
            break
        selected.append(unit)
        acc_tokens += unit_tokens

    selected.reverse()
    return selected


def chunk_sections(
    sections: Sequence[Section],
    chunk_size_tokens: int = DEFAULT_CHUNK_SIZE_TOKENS,
    chunk_overlap_tokens: int = DEFAULT_CHUNK_OVERLAP_TOKENS,
    *,
    tokenizer: Callable[[str], Sequence[Any]] | None = None,
    contextual_header_enabled: bool = True,
) -> list[ChunkRecord]:
    """
    Divide uma sequência de `Section` em `ChunkRecord` determinísticos respeitando o limite
    de tokens e fronteiras de sentença.
    """
    if not sections:
        return []
    if chunk_size_tokens <= 0:
        raise ValueError("chunk_size_tokens deve ser maior que zero.")
    if chunk_overlap_tokens < 0 or chunk_overlap_tokens >= chunk_size_tokens:
        raise ValueError("chunk_overlap_tokens deve estar em [0, chunk_size_tokens).")

    chunks: list[ChunkRecord] = []

    for sec in sections:
        if not sec.text or not sec.text.strip():
            continue

        source_file = sec.source_file or f"{sec.doc_id}.md"
        units = _split_into_units(sec.text)
        if not units:
            continue

        current_units: list[str] = []
        current_tokens = 0

        def _emit(unit_list: list[str]) -> None:
            content = " ".join(unit_list).strip()
            if not content:
                return
            vectorized = _build_contextual_text(
                sec.title,
                sec.section_path,
                content,
                contextual_header_enabled=contextual_header_enabled,
            )
            chunks.append(
                ChunkRecord(
                    chunk_id=_make_chunk_id(source_file, sec.section_path, content),
                    doc_id=sec.doc_id,
                    source_file=source_file,
                    source_type=sec.source_type,
                    section_path=sec.section_path,
                    page_start=sec.page_start,
                    page_end=sec.page_end,
                    content=content,
                    vectorized_text=vectorized,
                    content_sha256=_make_content_sha256(vectorized),
                    quarantined=sec.quarantined,
                    doc_version=sec.doc_version,
                )
            )

        for unit in units:
            unit_tokens = _count_tokens(unit, tokenizer)

            if current_units and (current_tokens + unit_tokens) > chunk_size_tokens:
                _emit(current_units)
                overlap_units = _select_overlap_units(
                    current_units,
                    chunk_overlap_tokens,
                    chunk_size_tokens,
                    tokenizer,
                )
                overlap_tokens = sum(_count_tokens(u, tokenizer) for u in overlap_units)
                if overlap_units and (overlap_tokens + unit_tokens) <= chunk_size_tokens:
                    current_units = overlap_units + [unit]
                    current_tokens = overlap_tokens + unit_tokens
                else:
                    current_units = [unit]
                    current_tokens = unit_tokens
            else:
                current_units.append(unit)
                current_tokens += unit_tokens

        if current_units:
            _emit(current_units)

    return chunks
