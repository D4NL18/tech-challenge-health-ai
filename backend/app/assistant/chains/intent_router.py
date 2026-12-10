"""
==================================================================================================
MÓDULO: app/assistant/chains/intent_router.py — Roteador Determinístico de Intenção (F7 7.3b)
==================================================================================================
Objetivo:
    Classificar a intenção da pergunta do usuário de forma 100% determinística (zero chamadas a
    LLMs) em uma das intenções do contrato `AnswerIntent`:
      - `casual`: cumprimentos e cortesias curtas sem vínculo a paciente (`has_patient_code=False`).
      - `care_suggestion`: pedidos explícitos de sugestão/rascunho de conduta clínica.
      - `patient_question`: consultas vinculadas a um código sintético de paciente (`PAC-###`).
      - `protocol_question`: dúvidas gerais sobre protocolos e diretrizes clínicas (padrão).
==================================================================================================
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final

from app.assistant.schemas.answer import AnswerIntent
from app.assistant.schemas.records import PATIENT_CODE_PATTERN

_PUNCTUATION_RE: Final[re.Pattern[str]] = re.compile(r"[^\w\s]", re.UNICODE)
_WHITESPACE_RE: Final[re.Pattern[str]] = re.compile(r"\s+")
_INLINE_PATIENT_CODE_RE: Final[re.Pattern[str]] = re.compile(r"\bPAC-\d{3,}\b", re.IGNORECASE)

_CASUAL_PHRASES: Final[frozenset[str]] = frozenset(
    {
        "oi",
        "ola",
        "alo",
        "bom dia",
        "boa tarde",
        "boa noite",
        "tudo bem",
        "oi tudo bem",
        "ola tudo bem",
        "obrigado",
        "obrigada",
        "muito obrigado",
        "muito obrigada",
        "agradeco",
        "agradecido",
        "agradecida",
        "valeu",
        "tchau",
        "ate logo",
        "ate mais",
        "ok",
        "certo",
        "beleza",
    }
)

_CARE_SUGGESTION_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\bsugir[ao]\b"
    r"|\bsugest[aã]o\s+de\s+conduta\b"
    r"|\brascunho\s+de\s+conduta\b"
    r"|\bconduta\s+cl[ií]nica\b.*\b(?:considerar|sugerir|propor|elaborar|adotar)\b"
    r"|\b(?:elabore|proponha|recomende|gere|redija)\s+(?:um\s+|uma\s+)?"
    r"(?:rascunho|sugest[aã]o|conduta|plano\s+de\s+(?:cuidado|conduta|seguimento))\b"
    r"|\bplano\s+de\s+(?:cuidado|conduta)\b",
    re.IGNORECASE,
)


def _normalize_ascii_lower(text: str) -> str:
    """Remove acentos, pontuação e colapsa espaços para comparação determinística."""
    nfkd = unicodedata.normalize("NFKD", text)
    without_accents = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    without_punct = _PUNCTUATION_RE.sub(" ", without_accents)
    return _WHITESPACE_RE.sub(" ", without_punct).strip().lower()


class IntentRouter:
    """Classificador determinístico de intenção de pergunta clínica sem uso de LLM."""

    def classify(self, text: str, *, has_patient_code: bool = False) -> AnswerIntent:
        """
        Classifica `text` em `AnswerIntent` seguindo ordem determinística de precedência:
          1. `casual` quando não há `patient_code` e a mensagem é apenas saudação/cortesia;
          2. `care_suggestion` quando há pedido explícito de sugestão/rascunho de conduta;
          3. `patient_question` quando `has_patient_code=True` (ou há código `PAC-###` explícito);
          4. `protocol_question` nos demais casos.
        """
        stripped = (text or "").strip()
        if not stripped:
            return AnswerIntent.protocol_question

        normalized = _normalize_ascii_lower(stripped)

        if not has_patient_code and normalized in _CASUAL_PHRASES:
            return AnswerIntent.casual

        if _CARE_SUGGESTION_PATTERN.search(stripped):
            return AnswerIntent.care_suggestion

        if has_patient_code or _INLINE_PATIENT_CODE_RE.search(stripped) or PATIENT_CODE_PATTERN.fullmatch(stripped):
            return AnswerIntent.patient_question

        return AnswerIntent.protocol_question
