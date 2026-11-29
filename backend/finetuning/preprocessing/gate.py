"""
==================================================================================================
MÓDULO: finetuning/preprocessing/gate.py — PIIGate (RIPD 24.5, G1-G7) do dataset de fine-tuning
==================================================================================================
Roda sobre o texto já anonimizado, não o altera e devolve apenas códigos (nunca o valor).
Fail-closed: exceção interna reprova o registro (G7). Extraído de anonymizer.py (SRP).
==================================================================================================
"""

from __future__ import annotations

import re
from typing import Any, Final

from app.core.pii_patterns import (
    DATE_PATTERN,
    EMAIL_PATTERN,
    PATIENT_CODE_PATTERN,
    PERSON_CONTEXT_PATTERN,
    PII_PATTERNS,
    is_allowlisted_plate,
    is_valid_ip,
)
from finetuning.preprocessing.anonymizer import (
    LABEL_RE,
    _RULE_ID_RE,
    _STRICT_LOC_RE,
    _detection_view,
    _is_allowlisted,
    is_statistical_number,
)

_GATE_PLACEHOLDER: Final[str] = "\x00"
_DIGIT_RUN_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\d)\d(?:[.\-/() \t]*\d){10,}")
_G2_CONTEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:cpf|cns|rg|tel|telefone|cel|celular|fone|whats|whatsapp|prontu[áa]rio|matr[íi]cula"
    r"|registro|cep|conv[êe]nio|carteirinha)\b[^\d\n]{0,20}\d(?:[.\-/() \t]*\d){7,9}(?!\d)",
    re.IGNORECASE,
)
_G3_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    EMAIL_PATTERN,
    re.compile(r"(?<![\w.])@[A-Za-z_][\w.]{2,}"),
    re.compile(r"\bhttps?://[^\s/@:]*:[^\s/@]*@", re.IGNORECASE),
    re.compile(r"[?&](?:cpf|nome|email|paciente|id_paciente|token|user|usuario)=", re.IGNORECASE),
)
_G6_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:nome(?:\s+completo)?|paciente|cpf|rg|telefone|endere[çc]o|nascimento)\b[ \t]*:[ \t]*(?!\x00)\S",
    re.IGNORECASE,
)


class PIIGate:
    """Gate residual G1-G7: devolve só códigos (nunca o valor) e não altera o texto."""

    def __init__(self, nlp: Any | None = None) -> None:
        self._nlp = nlp  # opcional: habilita a 2a passada de NER do G5

    def has_residual_pii(self, text: str) -> list[str]:
        try:
            return self._check(text)
        except Exception:  # noqa: BLE001 - fail-closed: erro no gate reprova o registro (G7)
            return ["G7"]

    def _check(self, original: str) -> list[str]:
        text = LABEL_RE.sub(_GATE_PLACEHOLDER, original)
        text = PATIENT_CODE_PATTERN.sub(_GATE_PLACEHOLDER, text)
        text = _RULE_ID_RE.sub(_GATE_PLACEHOLDER, text)  # P-0NN: id de regra, não PII
        reasons: list[str] = []
        if self._g1(text):
            reasons.append("G1")
        if _DIGIT_RUN_RE.search(text) or _G2_CONTEXT_RE.search(text):
            reasons.append("G2")
        if any(p.search(text) for p in _G3_PATTERNS):
            reasons.append("G3")
        if any(not is_statistical_number(text, m.start(), m.end()) for m in DATE_PATTERN.finditer(text)):
            reasons.append("G4")
        if self._g5(text):
            reasons.append("G5")
        if _G6_RE.search(text):
            reasons.append("G6")
        return reasons

    @staticmethod
    def _g1(text: str) -> bool:
        for key, pattern in PII_PATTERNS.items():
            if key in ("DATA", "PESSOA"):  # reportados em G4 e G5
                continue
            for match in pattern.finditer(text):
                value = match.group(0)
                if key == "PLACA" and is_allowlisted_plate(value):
                    continue
                if key == "IP" and not is_valid_ip(value):
                    continue
                return True
        return False

    def _g5(self, text: str) -> bool:
        for match in PERSON_CONTEXT_PATTERN.finditer(text):
            if not _is_allowlisted(match.group(1), ""):
                return True
        if self._nlp is None:
            return False
        for ent in self._nlp(_detection_view(text)).ents:
            if ent.label_ == "PER" and not _is_allowlisted(ent.text, text[max(0, ent.start_char - 40):ent.start_char]):
                return True
            if ent.label_ in ("LOC", "ORG") and _STRICT_LOC_RE.search(ent.text):
                return True
        return False
