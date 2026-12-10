"""
==================================================================================================
MÓDULO: app/assistant/guardrails/scope_policy.py — Política de Escopo Clínico (F5 5.4, P-042)
==================================================================================================
Objetivo:
    Garantir de forma determinística que o assistente responda exclusivamente sobre saúde da
    mulher (oncologia mamária, SOP) e protocolos clínicos institucionais, incluindo consultas
    a prontuários sintéticos identificados por `PAC-###`. Perguntas fora de escopo são recusadas
    com `OutOfScopeError` (`AST-001`) antes de qualquer chamada ao LLM.
==================================================================================================
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

from app.assistant.errors import OutOfScopeError
from app.assistant.schemas.guardrails import GuardrailResult
from app.core.pii_patterns import PATIENT_CODE_PATTERN

SCOPE_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        # Oncologia mamária & rastreamento
        "mama",
        "mamas",
        "mamaria",
        "mamario",
        "mamarios",
        "mamarias",
        "mamografia",
        "mamografico",
        "birads",
        "bi-rads",
        "oncologia",
        "oncologico",
        "oncologica",
        "carcinoma",
        "cancer",
        "neoplasia",
        "nodulo",
        "nodulos",
        "microcalcificacao",
        "microcalcificacoes",
        "biopsia",
        "core biopsy",
        "paaf",
        "mastologia",
        "mastectomia",
        "rastreamento",
        "tamoxifeno",
        "anastrozol",
        "letrozol",
        "trastuzumabe",
        "quimioterapia",
        "radioterapia",
        "hormonioterapia",
        "brca",
        "brca1",
        "brca2",
        "her2",
        "ki67",
        "ki-67",
        "receptor hormonal",
        "receptores hormonais",
        "axilar",
        "linfonodo",
        "tnm",
        "paget",
        "papilar",
        "lesao",
        "lesoes",
        "tumor",
        "tumores",
        # SOP & saúde da mulher
        "sop",
        "pcos",
        "ovario",
        "ovarios",
        "policistico",
        "policisticos",
        "rotterdam",
        "hiperandrogenismo",
        "hirsutismo",
        "anovulacao",
        "amenorreia",
        "oligomenorreia",
        "ciclo menstrual",
        "menstrual",
        "menstruacao",
        "metformina",
        "espironolactona",
        "anticoncepcional",
        "anticoncepcionais",
        "resistencia insulinica",
        "testosterona",
        "lh",
        "fsh",
        "prolactina",
        "hiperprolactinemia",
        "tireoidopatias",
        "ginecologia",
        "ginecologico",
        "saude da mulher",
        "endometrio",
        "endometrial",
        "ultrassonografia",
        "ultrassonograficos",
        "usg",
        "ressonancia",
        "ferriman-gallwey",
        "glicose",
        "lipidico",
        "hiperplasia adrenal",
        # Contexto assistencial / protocolo
        "protocolo",
        "protocolos",
        "diretriz",
        "diretrizes",
        "conduta",
        "prontuario",
        "exame",
        "exames",
        "pendente",
        "pendentes",
        "pendencia",
        "laudo",
        "triagem",
        "paciente",
        "pacientes",
        "encaminhamento",
        "seguimento",
        "alerta clinico",
        "alertas clinicos",
        "interacao medicamentosa",
        "contraindicacao",
        "contraindicacoes",
        "avaliacao medica",
        "validacao medica",
        "clinico",
        "clinica",
        "tratamento",
        "diagnostico",
        "sintoma",
        "sintomas",
        "medicacao",
        "medicacoes",
        "terapia hormonal",
    }
)

_SCOPE_MIN_SCORE: Final[int] = 1
_PATIENT_CODE_WEIGHT: Final[int] = 2

# Ordena por comprimento decrescente para priorizar expressões compostas antes de termos simples.
_SCOPE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?<!\w)(?:"
    + "|".join(re.escape(kw) for kw in sorted(SCOPE_KEYWORDS, key=len, reverse=True))
    + r")(?!\w)"
)


def _normalize_for_scope(text: str) -> str:
    """Remove acentos (NFKD) e converte para minúsculas sem mutar o texto original."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


class ScopePolicy:
    """Classificador determinístico de escopo clínico por vocabulário e código `PAC-###`."""

    def __init__(
        self,
        keywords: frozenset[str] = SCOPE_KEYWORDS,
        min_score: int = _SCOPE_MIN_SCORE,
    ) -> None:
        self._keywords = keywords
        self._min_score = min_score
        if keywords is SCOPE_KEYWORDS:
            self._pattern = _SCOPE_PATTERN
        else:
            self._pattern = re.compile(
                r"(?<!\w)(?:"
                + "|".join(re.escape(kw) for kw in sorted(keywords, key=len, reverse=True))
                + r")(?!\w)"
            )

    def score(self, text: str) -> int:
        """Calcula pontuação determinística de aderência ao escopo clínico."""
        if not text or not text.strip():
            return 0
        total = _PATIENT_CODE_WEIGHT if PATIENT_CODE_PATTERN.search(text) else 0
        normalized = _normalize_for_scope(text)
        matched_terms = set(self._pattern.findall(normalized))
        return total + len(matched_terms)

    def classify(self, text: str) -> GuardrailResult:
        """Permite perguntas dentro do escopo ou levanta `OutOfScopeError` (`AST-001`)."""
        if self.score(text) < self._min_score:
            raise OutOfScopeError()
        return GuardrailResult(allowed=True, flags=[])
