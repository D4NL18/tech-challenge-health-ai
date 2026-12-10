"""
==================================================================================================
MÓDULO: app/assistant/retrieval/query_rewriter.py — Reescrita Segura de Consulta RAG (Fase F6, 6.6)
==================================================================================================
Objetivo:
    Preparar a consulta clínica antes da geração de embeddings e busca híbrida:
      1. Mascarar qualquer PII ou segredo via `mask_text` (P-044, Audit 11).
      2. Expandir siglas clínicas do domínio (SOP/PCOS, BI-RADS, MMG, USG, etc.) para aumentar
         recall lexical e semântico sem depender de LLM (Audit 5).
      3. Enriquecer opcionalmente com termos clínicos do `PatientSnapshot` (diagnósticos ativos,
         exames pendentes e resultados recentes/BI-RADS), NUNCA incluindo identificadores
         (`patient_code`, `diagnosis_id`, `exam_id`).
==================================================================================================
"""

from __future__ import annotations

import re
from typing import Final

from app.assistant.audit.pii_masker import mask_text
from app.assistant.schemas.records import PatientSnapshot

# Mapa de expansão de siglas clínicas do domínio (saúde da mulher, oncologia mamária e endocrino).
# Cada tupla contém (padrão regex com fronteiras léxicas, texto de expansão, termo-chave para evitar
# duplicação caso a consulta já traga a expressão por extenso).
_CLINICAL_ACRONYM_EXPANSIONS: Final[tuple[tuple[re.Pattern[str], str, str], ...]] = (
    (
        re.compile(r"(?<![A-Za-zÀ-ÿ0-9])(?:SOP|PCOS)(?![A-Za-zÀ-ÿ0-9])", re.IGNORECASE),
        "síndrome dos ovários policísticos",
        "ovários policísticos",
    ),
    (
        re.compile(r"(?<![A-Za-zÀ-ÿ0-9])BI-?RADS(?![A-Za-zÀ-ÿ0-9])", re.IGNORECASE),
        "mamografia rastreamento mamário mama",
        "rastreamento mamário",
    ),
    (
        re.compile(r"(?<![A-Za-zÀ-ÿ0-9])MMG(?![A-Za-zÀ-ÿ0-9])", re.IGNORECASE),
        "mamografia rastreamento mamário",
        "mamografia",
    ),
    (
        re.compile(r"(?<![A-Za-zÀ-ÿ0-9])USG(?![A-Za-zÀ-ÿ0-9])", re.IGNORECASE),
        "ultrassonografia",
        "ultrassonografia",
    ),
    (
        re.compile(r"(?<![A-Za-zÀ-ÿ0-9])PAAF(?![A-Za-zÀ-ÿ0-9])", re.IGNORECASE),
        "punção aspirativa por agulha fina",
        "punção aspirativa",
    ),
    (
        re.compile(r"(?<![A-Za-zÀ-ÿ0-9])TOTG(?![A-Za-zÀ-ÿ0-9])", re.IGNORECASE),
        "teste oral de tolerância à glicose",
        "tolerância à glicose",
    ),
    (
        re.compile(r"(?<![A-Za-zÀ-ÿ0-9])HOMA-?IR(?![A-Za-zÀ-ÿ0-9])", re.IGNORECASE),
        "resistência à insulina",
        "resistência à insulina",
    ),
    (
        re.compile(r"(?<![A-Za-zÀ-ÿ0-9])DM2(?![A-Za-zÀ-ÿ0-9])", re.IGNORECASE),
        "diabetes mellitus tipo 2",
        "diabetes mellitus",
    ),
    (
        re.compile(r"(?<![A-Za-zÀ-ÿ0-9])INCA(?![A-Za-zÀ-ÿ0-9])", re.IGNORECASE),
        "rastreamento câncer de mama",
        "câncer de mama",
    ),
    (
        re.compile(r"(?<![A-Za-zÀ-ÿ0-9])BRCA[12]?(?![A-Za-zÀ-ÿ0-9])", re.IGNORECASE),
        "alto risco câncer de mama hereditário",
        "câncer de mama hereditário",
    ),
)

_WHITESPACE_RE: Final[re.Pattern[str]] = re.compile(r"\s+")
# Remove códigos de paciente eventualmente presentes na consulta livre antes da vetorização.
_PATIENT_CODE_RE: Final[re.Pattern[str]] = re.compile(r"\bPAC-\d+\b", re.IGNORECASE)


def _normalize_spaces(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def _extract_clinical_terms(snapshot: PatientSnapshot) -> list[str]:
    """
    Extrai exclusivamente termos clínicos do `PatientSnapshot` (diagnósticos, exames pendentes,
    resultados recentes e categoria BI-RADS), descartando todos os identificadores.
    """
    terms: list[str] = []
    seen_lower: set[str] = set()

    def _add_term(raw_value: str | None) -> None:
        if not raw_value:
            return
        cleaned = _normalize_spaces(_PATIENT_CODE_RE.sub("", mask_text(raw_value)))
        if not cleaned:
            return
        key = cleaned.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            terms.append(cleaned)

    for diagnosis in snapshot.active_diagnoses:
        _add_term(diagnosis.description)

    for pending_exam in snapshot.pending_exams:
        _add_term(pending_exam.exam_type)

    for recent_result in snapshot.recent_results:
        _add_term(recent_result.exam_type)
        _add_term(recent_result.result_summary)
        if recent_result.birads_category is not None:
            _add_term(f"BI-RADS {recent_result.birads_category}")

    return terms


def _expand_acronyms(text: str) -> list[str]:
    """Retorna expansões clínicas para siglas encontradas em `text` sem duplicar termos já presentes."""
    lowered = text.lower()
    expansions: list[str] = []
    for pattern, expansion, dedup_key in _CLINICAL_ACRONYM_EXPANSIONS:
        if pattern.search(text) and dedup_key.lower() not in lowered:
            expansions.append(expansion)
            lowered = f"{lowered} {expansion.lower()}"
    return expansions


def rewrite_query(query: str, snapshot: PatientSnapshot | None = None) -> str:
    """
    Mascara PII, expande siglas clínicas e anexa termos clínicos seguros do snapshot (sem IDs).

    Retorna string vazia quando a consulta de entrada for vazia ou composta apenas por espaços.
    """
    if not query or not query.strip():
        return ""

    sanitized_query = _normalize_spaces(_PATIENT_CODE_RE.sub("", mask_text(query)))
    if not sanitized_query:
        return ""

    parts: list[str] = [sanitized_query]

    if snapshot is not None:
        clinical_terms = _extract_clinical_terms(snapshot)
        lowered_base = sanitized_query.lower()
        for term in clinical_terms:
            if term.lower() not in lowered_base:
                parts.append(term)
                lowered_base = f"{lowered_base} {term.lower()}"

    combined = " ".join(parts)
    expansions = _expand_acronyms(combined)
    if expansions:
        combined = f"{combined} {' '.join(expansions)}"

    return _normalize_spaces(combined)
