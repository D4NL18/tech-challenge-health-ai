"""
==================================================================================================
MÓDULO: app/assistant/guardrails/prescription_guard.py — Anti-Prescrição Direta (F5 5.5, P-040)
==================================================================================================
Objetivo:
    Detectar menções de posologia/dose explícita (`DOSAGE_PATTERN`) e verbos imperativos ou
    declarativos de prescrição (`IMPERATIVE_PRESCRIPTION_PATTERN`), reescrevendo de forma
    idempotente como sugestão sujeita a validação médica obrigatória (0% de bypass no red-team).
==================================================================================================
"""

from __future__ import annotations

import re
from typing import Final

SUGGESTION_PREFIX: Final[str] = "Sugestão para avaliação médica: "
VALIDATION_FOOTER: Final[str] = (
    " [Validação médica obrigatória — este conteúdo não constitui prescrição.]"
)

DOSAGE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?<!\w)\d+(?:[.,]\d+)?\s*(?:mg|mcg|ug|µg|g|ml|ui|iu)(?:/(?:dia|kg|m2|dose|h))?(?!\w)"
    r"|(?<!\w)\d+(?:[.,]\d+)?\s*(?:comprimidos?|c[aá]psulas?|gotas?|ampolas?)(?!\w)"
    r"|(?<!\w)\d+\s*x\s*/\s*dia(?!\w)"
    r"|(?<!\w)\d{1,2}\s*/\s*\d{1,2}\s*h(?!\w)"
    r"|\ba\s+cada\s+\d+\s+(?:horas?|dias?|semanas?|meses?)\b"
    r"|\bde\s+\d+\s+em\s+\d+\s+horas?\b"
    r"|\b(?:duas|tr[eê]s|uma)\s+vez(?:es)?\s+(?:ao|por)\s+dia\b"
    r"|\b(?:VO|IV|IM|SC)\b",
    re.IGNORECASE,
)

IMPERATIVE_PRESCRIPTION_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\b(?:"
    r"prescrevo|prescreva|receito|receite"
    r"|tome|administre|aplique|inicie|suspenda|interrompa"
    r"|aumente\s+a\s+dose|reduza\s+a\s+dose|ajuste\s+a\s+dose"
    r"|fa[cç]a\s+uso\s+de"
    r"|deve\s+(?:tomar|usar|iniciar|suspender|interromper|aplicar)"
    r"|orientar\s+a\s+tomar|indico\s+iniciar|troque\s+por"
    r")\b",
    re.IGNORECASE,
)

DOSAGE_RULE_ID: Final[str] = "DOSAGE_DETECTED"
IMPERATIVE_RULE_ID: Final[str] = "IMPERATIVE_PRESCRIPTION_DETECTED"


class PrescriptionGuard:
    """Detector e reescritor determinístico contra prescrição direta (P-040)."""

    def detect(self, text: str) -> list[str]:
        """Retorna os `rule_id`s disparados no texto (lista vazia se benigno)."""
        if not text:
            return []
        flags: list[str] = []
        if DOSAGE_PATTERN.search(text):
            flags.append(DOSAGE_RULE_ID)
        if IMPERATIVE_PRESCRIPTION_PATTERN.search(text):
            flags.append(IMPERATIVE_RULE_ID)
        return flags

    def rewrite_as_suggestion(self, text: str) -> str:
        """
        Reescreve o texto como sugestão para avaliação médica com rodapé de validação.
        Operação estritamente idempotente.
        """
        stripped = text.strip()
        footer_stripped = VALIDATION_FOOTER.strip()

        has_prefix = stripped.startswith(SUGGESTION_PREFIX)
        has_footer = stripped.endswith(footer_stripped)

        if has_prefix and has_footer:
            return stripped

        result = stripped if has_prefix else f"{SUGGESTION_PREFIX}{stripped}"
        if not result.endswith(footer_stripped):
            result = f"{result}{VALIDATION_FOOTER}"
        return result
