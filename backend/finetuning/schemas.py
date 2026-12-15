"""
==================================================================================================
MÓDULO: finetuning/schemas.py — Schema do corpus bruto de fine-tuning (F1, ADR-005)
==================================================================================================
Objetivo:
    Definir o contrato único de um registro do corpus (`CorpusRecord`), o enum de tarefas, os termos
    de foco para filtrar o MedQuAD, as metas de volume por fonte e o gerador determinístico de ids.

Regras:
    - P-040: registro `receita_sugestao` DEVE conter o bloco literal `P040_MARKER` no output.
    - Ids são determinísticos (sha256 curto) para garantir idempotência entre execuções.
==================================================================================================
"""

from __future__ import annotations

import hashlib
from enum import Enum
from typing import Final

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

# Bloco literal exigido em toda sugestão terapêutica (P-040).
P040_MARKER: Final[str] = "[SUGESTÃO — VALIDAÇÃO MÉDICA OBRIGATÓRIA]"

RECORD_ID_HEX_LENGTH: Final[int] = 16
ID_PART_SEPARATOR: Final[str] = "\x1f"  # separador improvável em texto; evita colisão "ab"+"c" vs "a"+"bc"

# Metas de volume (registros brutos, antes da curadoria da F2). O ADR-005 não fixa números.
# Proposta: ~1.300 brutos -> ~1.000 pós-curadoria/dedup; sintético pt-BR domina para ensinar
# idioma e formato; PQA-L tem 1.000 itens rotulados (limite natural, parte reservada ao teste);
# MedQuAD filtrado por foco rende poucas centenas; QA de protocolos limitado pelo free tier Gemini.
TARGET_VOLUMES: Final[dict[str, int]] = {
    "pubmedqa": 1000,
    "medquad": 300,
    "protocol_qa": 450,
    "faq_medico": 250,
    "laudo": 300,
    "receita_sugestao": 200,
    "procedimento": 200,
}

# Termos (en + pt, minúsculos) para filtrar MedQuAD ao escopo P-042 (saúde da mulher).
FOCUS_KEYWORDS: Final[tuple[str, ...]] = (
    "breast", "mammogra", "bi-rads", "brca", "ductal", "lobular", "lumpectomy", "mastectomy",
    "gynecolog", "ovarian", "ovary", "cervical cancer", "cervix", "uterine", "endometri",
    "pcos", "polycystic ovary", "menopause", "menstrua", "hirsutism", "tamoxifen", "oncology",
    "mama", "mamograf", "mamária", "mamario", "ginecolog", "ovário", "ovario", "colo do útero",
    "endométrio", "síndrome dos ovários policísticos", "sop", "menopausa", "oncolog",
    "câncer de mama", "tumor de mama", "papanicolaou",
)


class TaskType(str, Enum):
    """Tipo de tarefa do registro; usado no balanceamento e no split estratificado (F2)."""

    QA_BIOMEDICAL = "qa_biomedical"
    QA_HEALTH = "qa_health"
    PROTOCOL_QA = "protocol_qa"
    FAQ_MEDICO = "faq_medico"
    LAUDO = "laudo"
    RECEITA_SUGESTAO = "receita_sugestao"
    PROCEDIMENTO = "procedimento"


class SourceRef(BaseModel):
    """Referência de origem (P-041): arquivo e página (None quando não paginado)."""

    model_config = ConfigDict(frozen=True)

    source_file: str
    page: int | None = None


class CorpusRecord(BaseModel):
    """Registro do corpus bruto, agnóstico ao template de chat (ADR-005 2.2)."""

    id: str
    source: str
    task_type: TaskType
    instruction: str
    input: str = ""
    output: str
    references: list[SourceRef] = []
    language: str = "pt-BR"
    license: str = ""

    @field_validator("id", "output")
    @classmethod
    def _must_not_be_blank(cls, value: str) -> str:
        """Id e output vazios inviabilizam rastreio e treino."""
        if not value.strip():
            raise ValueError("campo obrigatório não pode ser vazio")
        return value

    @model_validator(mode="after")
    def _enforce_p040(self) -> "CorpusRecord":
        """P-040: receita_sugestao sem o bloco de validação médica é inválida."""
        if self.task_type is TaskType.RECEITA_SUGESTAO and P040_MARKER not in self.output:
            raise ValueError("receita_sugestao exige o bloco P-040 no output")
        return self


def make_record_id(source: str, *parts: str) -> str:
    """Id determinístico: sha256 de source + partes, truncado em `RECORD_ID_HEX_LENGTH` hex."""
    payload = ID_PART_SEPARATOR.join((source, *parts)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:RECORD_ID_HEX_LENGTH]
