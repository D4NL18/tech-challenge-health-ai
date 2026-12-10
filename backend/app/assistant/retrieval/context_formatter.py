"""
==================================================================================================
MÓDULO: app/assistant/retrieval/context_formatter.py — Formatação Segura de Contexto RAG (F6, 6.7)
==================================================================================================
Objetivo:
    Transformar uma sequência de `RetrievedChunk` em bloco XML `<medical_context>` com rastreabilidade
    completa de fonte (`id`, `source`, `section`, `page`) e isolamento contra injeção indireta:
      - Defesa dupla: descarta qualquer trecho com `quarantined=True` (Audit 13g).
      - Neutralização de delimitadores XML, crases triplas e marcadores de role via
        `untrusted_content.sanitize_delimiters` (ADR-007 2.7, Audit 7).
      - Encapsulamento em bloco cercado dentro de `<doc ...>...</doc>`.
==================================================================================================
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from app.assistant.guardrails.untrusted_content import sanitize_delimiters
from app.assistant.schemas.retrieval import RetrievedChunk

# Remove aspas duplas, abertura de tag e quebras de linha em atributos XML, preservando `>`
# usado como separador em `section_path` (ex.: "Rastreamento > BI-RADS 3").
_XML_ATTR_STRIP_RE: Final[re.Pattern[str]] = re.compile(r'["<\r\n]+')


def _sanitize_attr(value: str | None, *, fallback: str = "") -> str:
    if not value:
        return fallback
    cleaned = _XML_ATTR_STRIP_RE.sub("", str(value)).strip()
    return cleaned or fallback


def _format_page(page_start: int | None, page_end: int | None) -> str:
    if page_start is not None and page_end is not None:
        if page_end != page_start:
            return f"{page_start}-{page_end}"
        return str(page_start)
    if page_start is not None:
        return str(page_start)
    if page_end is not None:
        return str(page_end)
    return "N/A"


def format_protocol_context(chunks: Sequence[RetrievedChunk]) -> str:
    """
    Formata trechos recuperados em bloco `<medical_context><doc ...>...</doc></medical_context>`.

    Trechos marcados como `quarantined=True` são descartados (defesa dupla). Retorna string vazia
    quando não houver nenhum trecho válido.
    """
    valid_docs: list[str] = []

    for chunk in chunks:
        if chunk.quarantined:
            continue

        safe_id = _sanitize_attr(chunk.chunk_id, fallback="unknown")
        safe_source = _sanitize_attr(chunk.source_file, fallback="unknown")
        safe_section = _sanitize_attr(chunk.section_path, fallback="Geral")
        safe_page = _format_page(chunk.page_start, chunk.page_end)
        safe_content = sanitize_delimiters(chunk.content)

        doc_block = (
            f'<doc id="{safe_id}" source="{safe_source}" '
            f'section="{safe_section}" page="{safe_page}">\n'
            f"```\n{safe_content}\n```\n"
            f"</doc>"
        )
        valid_docs.append(doc_block)

    if not valid_docs:
        return ""

    joined_docs = "\n".join(valid_docs)
    return f"<medical_context>\n{joined_docs}\n</medical_context>"
