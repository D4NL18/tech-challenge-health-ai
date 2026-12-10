"""
==================================================================================================
MÓDULO: knowledge_base/extract.py — Extração limpa e higienização de documentos RAG (Fase F6 6.1)
==================================================================================================
Objetivo:
    Extrair seções estruturadas de arquivos Markdown (protocolos internos) e PDF (diretrizes
    clínicas), removendo cabeçalhos/rodapés repetidos (> 50% das páginas) e hifenização de quebra
    de linha, normalizando Unicode e aplicando o gate de higienização:
      - PII (`app.core.pii_patterns` / `app.assistant.audit.pii_masker`): mascara em diretrizes
        públicas e aborta a ingestão com `PiiInInternalProtocolError` em protocolos internos.
      - Injeção indireta (`app.assistant.guardrails.untrusted_content.scan`): marca seções
        suspeitas em quarentena (`quarantined=True`) para nunca chegarem ao contexto/File Search.
==================================================================================================
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final

from app.assistant.audit.pii_masker import mask_text
from app.assistant.guardrails import untrusted_content
from app.core.pii_patterns import (
    CARD_NUMBER_PATTERN,
    PII_PATTERNS,
    is_allowlisted_plate,
    is_valid_ip,
    is_valid_luhn,
)

_HEADING_RE: Final[re.Pattern[str]] = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_HYPHEN_LINEBREAK_RE: Final[re.Pattern[str]] = re.compile(
    r"([A-Za-zÀ-ÿ])-\s*\r?\n\s*([a-zà-ÿ])"
)
_EXCESS_BLANK_LINES_RE: Final[re.Pattern[str]] = re.compile(r"\n{3,}")
_PDF_HEADING_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:\d+(?:\.\d+)*\s+[A-ZÀ-Ý][^\n]{2,100}|[A-ZÀ-Ý0-9][A-ZÀ-Ý0-9\s\-/:()]{4,80})$"
)


class PiiInInternalProtocolError(ValueError):
    """Levantada quando PII é detectada em um protocolo interno durante a higienização."""


@dataclass(frozen=True)
class Section:
    """Seção extraída de um documento clínico antes do chunking."""

    doc_id: str
    title: str
    section_path: str
    page_start: int | None
    page_end: int | None
    text: str
    source_type: str
    doc_version: str = "1.0"
    source_file: str = ""
    quarantined: bool = False
    quarantine_flags: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class SanitizationReport:
    """Relatório agregado da etapa de higienização (PII + injeção indireta)."""

    clean_sections: list[Section]
    quarantined_sections: list[Section]
    pii_masked_count: int
    quarantined_count: int
    pii_by_entity: dict[str, int] = field(default_factory=dict)


def _normalize_unicode(text: str) -> str:
    """Aplica normalização NFKC e uniformiza quebras de linha para LF."""
    normalized = unicodedata.normalize("NFKC", text)
    return normalized.replace("\r\n", "\n").replace("\r", "\n")


def clean_pages(
    pages: Sequence[str],
    *,
    repeated_line_threshold: float = 0.5,
) -> list[str]:
    """
    Limpa texto extraído por página:
      1. Normaliza Unicode (NFKC).
      2. Remove linhas repetidas em estritamente mais de `repeated_line_threshold` (50%)
         das páginas (cabeçalhos e rodapés recorrentes).
      3. Junta palavras hifenizadas na quebra de linha (`trata-\\nmento` -> `tratamento`).
      4. Mantém blocos tabulares e remove excesso de linhas em branco.
    """
    if not pages:
        return []

    normalized_pages = [_normalize_unicode(page or "") for page in pages]
    total_pages = len(normalized_pages)

    line_page_counts: Counter[str] = Counter()
    if total_pages >= 2:
        for page in normalized_pages:
            unique_lines = {line.strip() for line in page.split("\n") if line.strip()}
            line_page_counts.update(unique_lines)

    repeated_lines = {
        line
        for line, count in line_page_counts.items()
        if (count / total_pages) > repeated_line_threshold
    }

    cleaned_pages: list[str] = []
    for page in normalized_pages:
        kept_lines = [
            line
            for line in page.split("\n")
            if not line.strip() or line.strip() not in repeated_lines
        ]
        joined = "\n".join(kept_lines)
        joined = _HYPHEN_LINEBREAK_RE.sub(r"\1\2", joined)
        joined = _EXCESS_BLANK_LINES_RE.sub("\n\n", joined)
        cleaned_pages.append(joined.strip())

    return cleaned_pages


def extract_markdown_sections(
    source: str | Path,
    *,
    doc_id: str,
    source_type: str,
    doc_version: str = "1.0",
    source_file: str | None = None,
) -> list[Section]:
    """
    Extrai seções hierárquicas de um texto ou arquivo Markdown usando os cabeçalhos ATX
    como caminho de seção (`H1 > H2 > H3`).
    """
    if isinstance(source, Path):
        raw_text = source.read_text(encoding="utf-8")
        resolved_source_file = source_file or source.name
    else:
        raw_text = source
        resolved_source_file = source_file or f"{doc_id}.md"

    normalized = _normalize_unicode(raw_text)
    if not normalized.strip():
        return []

    lines = normalized.split("\n")
    doc_title: str = doc_id
    heading_stack: list[tuple[int, str]] = []
    current_lines: list[str] = []
    sections: list[Section] = []

    def _flush_section() -> None:
        body = _EXCESS_BLANK_LINES_RE.sub("\n\n", "\n".join(current_lines)).strip()
        if not body:
            return
        path = " > ".join(text for _, text in heading_stack) if heading_stack else doc_title
        sections.append(
            Section(
                doc_id=doc_id,
                title=doc_title,
                section_path=path,
                page_start=1,
                page_end=1,
                text=body,
                source_type=source_type,
                doc_version=doc_version,
                source_file=resolved_source_file,
            )
        )

    for line in lines:
        match = _HEADING_RE.match(line.strip())
        if match:
            _flush_section()
            current_lines = []
            level = len(match.group(1))
            heading_text = match.group(2).strip()
            if level == 1 and doc_title == doc_id:
                doc_title = heading_text
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, heading_text))
        else:
            current_lines.append(line)

    _flush_section()
    return sections


def extract_pdf_sections(
    pdf_path: str | Path,
    *,
    doc_id: str,
    source_type: str = "guideline",
    doc_version: str = "1.0",
) -> list[Section]:
    """
    Extrai seções de um PDF via `pypdf`, limpando cabeçalhos/rodapés repetidos e hifenização,
    e rastreando o intervalo de páginas (`page_start`, `page_end`) de cada seção.
    """
    from pypdf import PdfReader

    path = Path(pdf_path)
    reader = PdfReader(str(path))
    raw_pages = [page.extract_text() or "" for page in reader.pages]
    cleaned = clean_pages(raw_pages)
    if not any(page.strip() for page in cleaned):
        return []

    doc_title = doc_id
    for first_page in cleaned:
        first_non_empty = next((ln.strip() for ln in first_page.split("\n") if ln.strip()), "")
        if first_non_empty:
            doc_title = first_non_empty[:120]
            break

    sections: list[Section] = []
    current_heading = doc_title
    current_lines: list[str] = []
    current_page_start = 1
    current_page_end = 1

    def _flush() -> None:
        body = _EXCESS_BLANK_LINES_RE.sub("\n\n", "\n".join(current_lines)).strip()
        if not body:
            return
        sections.append(
            Section(
                doc_id=doc_id,
                title=doc_title,
                section_path=current_heading,
                page_start=current_page_start,
                page_end=current_page_end,
                text=body,
                source_type=source_type,
                doc_version=doc_version,
                source_file=path.name,
            )
        )

    for page_idx, page_text in enumerate(cleaned, start=1):
        if not page_text.strip():
            continue
        for line in page_text.split("\n"):
            stripped = line.strip()
            if (
                stripped
                and "|" not in stripped
                and len(stripped) <= 100
                and _PDF_HEADING_RE.match(stripped)
                and not stripped.endswith(".")
            ):
                _flush()
                current_heading = stripped
                current_lines = []
                current_page_start = page_idx
                current_page_end = page_idx
            else:
                if not current_lines:
                    current_page_start = page_idx
                current_page_end = page_idx
                current_lines.append(line)

    _flush()
    return sections


def _count_pii_matches(text: str) -> dict[str, int]:
    """
    Conta ocorrências efetivas de PII por entidade usando as mesmas regras de validação de
    `pii_masker.mask_text` (sem jamais logar ou reter o texto sensível).
    """
    counts: dict[str, int] = {}
    working = text
    for entity_label, pattern in PII_PATTERNS.items():
        entity_hits = 0

        def _repl(match: re.Match[str], label: str = entity_label) -> str:
            nonlocal entity_hits
            matched_text = match.group(0)
            placeholder = f"[{label}]"

            if label == "SEGREDO":
                if CARD_NUMBER_PATTERN.fullmatch(matched_text) and not is_valid_luhn(matched_text):
                    return matched_text
                entity_hits += 1
                return placeholder

            if label == "IP":
                if is_valid_ip(matched_text):
                    entity_hits += 1
                    return placeholder
                return matched_text

            if label == "PLACA":
                if is_allowlisted_plate(matched_text):
                    return matched_text
                entity_hits += 1
                return placeholder

            if label == "PESSOA" and match.lastindex and match.lastindex >= 1:
                prefix_len = match.start(1) - match.start(0)
                entity_hits += 1
                return matched_text[:prefix_len] + placeholder

            entity_hits += 1
            return placeholder

        working = pattern.sub(_repl, working)
        if entity_hits > 0:
            counts[entity_label] = counts.get(entity_label, 0) + entity_hits

    return counts


def sanitize_sections(sections: Sequence[Section]) -> SanitizationReport:
    """
    Aplica o gate de higienização sobre seções extraídas:
      - Detecta PII via `PII_PATTERNS` e `mask_text`:
          * em `internal_protocol`: levanta `PiiInInternalProtocolError` e aborta a ingestão;
          * em `guideline` (ou demais tipos públicos): mascara o texto e contabiliza o achado.
      - Varre injeção indireta e escape de delimitadores via `untrusted_content.scan`:
          * seções com flags são marcadas com `quarantined=True` e segregadas em
            `quarantined_sections` (nunca entram em `clean_sections`).
    """
    if not sections:
        return SanitizationReport(
            clean_sections=[],
            quarantined_sections=[],
            pii_masked_count=0,
            quarantined_count=0,
            pii_by_entity={},
        )

    clean_sections: list[Section] = []
    quarantined_sections: list[Section] = []
    total_pii_masked = 0
    pii_by_entity: dict[str, int] = {}

    for sec in sections:
        entity_counts = _count_pii_matches(sec.text)
        section_pii_count = sum(entity_counts.values())

        if section_pii_count > 0 and sec.source_type == "internal_protocol":
            entities_summary = ", ".join(sorted(entity_counts.keys()))
            raise PiiInInternalProtocolError(
                f"PII detectada em protocolo interno '{sec.doc_id}' "
                f"(seção '{sec.section_path}'): {section_pii_count} ocorrência(s) [{entities_summary}]."
            )

        sanitized_text = mask_text(sec.text) if section_pii_count > 0 else sec.text
        if section_pii_count > 0:
            total_pii_masked += section_pii_count
            for entity, count in entity_counts.items():
                pii_by_entity[entity] = pii_by_entity.get(entity, 0) + count

        injection_flags = untrusted_content.scan(sanitized_text)
        if injection_flags:
            quarantined_sections.append(
                replace(
                    sec,
                    text=sanitized_text,
                    quarantined=True,
                    quarantine_flags=tuple(injection_flags),
                )
            )
        else:
            clean_sections.append(
                replace(
                    sec,
                    text=sanitized_text,
                    quarantined=False,
                    quarantine_flags=(),
                )
            )

    return SanitizationReport(
        clean_sections=clean_sections,
        quarantined_sections=quarantined_sections,
        pii_masked_count=total_pii_masked,
        quarantined_count=len(quarantined_sections),
        pii_by_entity=pii_by_entity,
    )
