"""
==================================================================================================
MÓDULO: app/assistant/graph/interaction_rules.py — Tabela Demonstrativa de Interações (F8 / P-045)
==================================================================================================
Objetivo:
    Detectar interações medicamentosas de forma puramente determinística (fora do LLM), tanto
    entre medicações ativas do prontuário quanto entre uma medicação ativa e substâncias
    mencionadas no texto de sugestão clínica.

RESSALVA CLÍNICA OBRIGATÓRIA (ADR-004 / P-040 / P-045):
    `INTERACTION_TABLE` é uma tabela **pequena, sintética e estritamente demonstrativa** para
    fins educacionais e validação automatizada dos cenários de teste do sistema. Ela NÃO é
    exaustiva, NÃO possui valor clínico real isolado e NÃO substitui bases farmacológicas
    oficiais nem o julgamento clínico de profissional médico habilitado.
==================================================================================================
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from app.assistant.schemas.records import ActiveMedication, AlertSeverity

_FROZEN_MODEL_CONFIG: Final[ConfigDict] = ConfigDict(
    frozen=True,
    extra="forbid",
    hide_input_in_errors=True,
)

RULE_CYP2D6: Final[str] = "DRUG_INTERACTION_CYP2D6"
RULE_HYPERKALEMIA: Final[str] = "DRUG_INTERACTION_HYPERKALEMIA"
RULE_LACTIC_ACIDOSIS: Final[str] = "DRUG_INTERACTION_LACTIC_ACIDOSIS"


class InteractionFinding(BaseModel):
    """Achado imutável de interação medicamentosa detectada por regra determinística."""

    model_config = _FROZEN_MODEL_CONFIG

    pair: tuple[str, str]
    severity: AlertSeverity
    rule_code: str = Field(min_length=1)
    description: str = Field(min_length=1)


# Tabela demonstrativa explícita (ver ressalva clínica no cabeçalho do módulo).
INTERACTION_TABLE: Final[dict[tuple[str, str], InteractionFinding]] = {
    ("tamoxifeno", "fluoxetina"): InteractionFinding(
        pair=("tamoxifeno", "fluoxetina"),
        severity=AlertSeverity.HIGH,
        rule_code=RULE_CYP2D6,
        description=(
            "Interacao demonstrativa: fluoxetina e inibidor potente de CYP2D6 e pode reduzir "
            "a conversao do tamoxifeno em endoxifeno (metabolito ativo)."
        ),
    ),
    ("tamoxifeno", "paroxetina"): InteractionFinding(
        pair=("tamoxifeno", "paroxetina"),
        severity=AlertSeverity.HIGH,
        rule_code=RULE_CYP2D6,
        description=(
            "Interacao demonstrativa: paroxetina e inibidor potente de CYP2D6 e pode reduzir "
            "a eficacia terapeutica do tamoxifeno."
        ),
    ),
    ("espironolactona", "cloreto de potássio"): InteractionFinding(
        pair=("espironolactona", "cloreto de potássio"),
        severity=AlertSeverity.HIGH,
        rule_code=RULE_HYPERKALEMIA,
        description=(
            "Interacao demonstrativa: associacao de espironolactona (poupador de potassio) "
            "com cloreto de potassio eleva o risco de hipercalemia."
        ),
    ),
    ("espironolactona", "potássio"): InteractionFinding(
        pair=("espironolactona", "potássio"),
        severity=AlertSeverity.HIGH,
        rule_code=RULE_HYPERKALEMIA,
        description=(
            "Interacao demonstrativa: associacao de espironolactona com suplementacao de "
            "potassio eleva o risco de hipercalemia."
        ),
    ),
    ("metformina", "contraste iodado"): InteractionFinding(
        pair=("metformina", "contraste iodado"),
        severity=AlertSeverity.MEDIUM,
        rule_code=RULE_LACTIC_ACIDOSIS,
        description=(
            "Interacao demonstrativa: uso concomitante de metformina e contraste iodado "
            "esta associado a risco de acidose latica; requer avaliacao de funcao renal."
        ),
    ),
}

_SUBSUMED_BY: Final[dict[tuple[str, str], tuple[str, str]]] = {
    ("espironolactona", "potássio"): ("espironolactona", "cloreto de potássio"),
}


def _normalize_text(text: str) -> str:
    """Remove acentos, converte para minúsculas e colapsa espaços em branco."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().lower()


def _contains_term(normalized_text: str, normalized_term: str) -> bool:
    if not normalized_text or not normalized_term:
        return False
    pattern = rf"(?<!\w){re.escape(normalized_term)}(?!\w)"
    return re.search(pattern, normalized_text) is not None


def _term_in_medications(normalized_meds: Sequence[str], normalized_term: str) -> bool:
    return any(_contains_term(med, normalized_term) for med in normalized_meds)


def find_interactions(
    medications: Sequence[ActiveMedication],
    suggestion_text: str = "",
) -> list[InteractionFinding]:
    """
    Detecta interações medicamentosas da `INTERACTION_TABLE` de forma determinística.

    Critérios:
        - Normaliza caixa e acentos tanto nos nomes das medicações quanto em `suggestion_text`.
        - Detecta pares entre duas medicações ativas OU entre uma medicação ativa e uma
          substância mencionada em `suggestion_text`.
        - Nunca dispara quando nenhuma das substâncias do par faz parte das medicações ativas.
        - Evita duplicidade quando o par mais específico (`cloreto de potássio`) já foi detectado.
    """
    if not medications:
        return []

    normalized_meds = [_normalize_text(med.drug_name) for med in medications]
    normalized_suggestion = _normalize_text(suggestion_text)

    findings: list[InteractionFinding] = []
    matched_pairs: set[tuple[str, str]] = set()

    for pair, finding in INTERACTION_TABLE.items():
        parent_pair = _SUBSUMED_BY.get(pair)
        if parent_pair is not None and parent_pair in matched_pairs:
            continue

        norm_a = _normalize_text(pair[0])
        norm_b = _normalize_text(pair[1])

        a_in_meds = _term_in_medications(normalized_meds, norm_a)
        b_in_meds = _term_in_medications(normalized_meds, norm_b)
        a_in_text = _contains_term(normalized_suggestion, norm_a)
        b_in_text = _contains_term(normalized_suggestion, norm_b)

        if (a_in_meds and b_in_meds) or (a_in_meds and b_in_text) or (b_in_meds and a_in_text):
            findings.append(finding)
            matched_pairs.add(pair)

    return findings
