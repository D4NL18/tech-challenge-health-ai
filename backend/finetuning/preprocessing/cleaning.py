"""
==================================================================================================
MÓDULO: finetuning/preprocessing/cleaning.py — Limpeza textual do corpus (F2, plano 2.1)
==================================================================================================
Funções puras: normalização Unicode, remoção de HTML, colapso de espaços, orçamento de tokens e
`clean_record` (devolve nova instância ou None se instruction/output ficarem vazios).
Nunca registra em log o conteúdo dos registros.
==================================================================================================
"""

from __future__ import annotations

import html
import re
import unicodedata
from typing import Final

from finetuning.schemas import CorpusRecord

DEFAULT_TOKENS_PER_CHAR: Final[float] = 0.30
_KEEP_CONTROL: Final[frozenset[str]] = frozenset({"\n", "\t"})
_SCRIPT_STYLE_RE: Final[re.Pattern[str]] = re.compile(
    r"<(script|style)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL
)
_BR_RE: Final[re.Pattern[str]] = re.compile(r"<br\s*/?>", re.IGNORECASE)
# Tag só existe se "<" for seguido de letra, "/" ou "!" (preserva "IMC < 18" e "p > 0.05").
_TAG_RE: Final[re.Pattern[str]] = re.compile(r"</?[A-Za-z][^<>]*>|<!--.*?-->|<![^>]*>", re.DOTALL)
_HSPACE_RE: Final[re.Pattern[str]] = re.compile(r"[^\S\n]+")
_SPACE_AROUND_NL_RE: Final[re.Pattern[str]] = re.compile(r" ?\n ?")
_BLANK_LINES_RE: Final[re.Pattern[str]] = re.compile(r"\n{3,}")


def normalize_unicode(text: str) -> str:
    """NFC; remove controles e caracteres de formato (zero-width, soft hyphen, BOM); NBSP vira espaço."""
    result: list[str] = []
    for char in unicodedata.normalize("NFC", text):
        if char in _KEEP_CONTROL:
            result.append(char)
            continue
        category = unicodedata.category(char)
        if category == "Zs":
            result.append(" ")
        elif category in ("Cc", "Cf"):
            continue
        else:
            result.append(char)
    return "".join(result)


def strip_html(text: str) -> str:
    """Remove scripts/styles (com conteúdo), tags e decodifica entidades."""
    without_blocks = _SCRIPT_STYLE_RE.sub("", text)
    with_breaks = _BR_RE.sub("\n", without_blocks)
    return html.unescape(_TAG_RE.sub("", with_breaks))


def collapse_whitespace(text: str) -> str:
    """Espaços/tabs repetidos viram 1 espaço, 3+ quebras viram 2, e faz trim."""
    collapsed = _HSPACE_RE.sub(" ", text)
    collapsed = _SPACE_AROUND_NL_RE.sub("\n", collapsed)
    return _BLANK_LINES_RE.sub("\n\n", collapsed).strip()


def exceeds_token_budget(
    record: CorpusRecord, max_tokens: int, tokens_per_char: float = DEFAULT_TOKENS_PER_CHAR
) -> bool:
    """True se a estimativa de tokens (caracteres x fator) de instruction+input+output passa do limite."""
    total_chars = len(record.instruction) + len(record.input) + len(record.output)
    return total_chars * tokens_per_char > max_tokens


def _clean_text(text: str) -> str:
    return collapse_whitespace(normalize_unicode(strip_html(normalize_unicode(text))))


def clean_record(record: CorpusRecord) -> CorpusRecord | None:
    """Limpa instruction/input/output; None se instruction ou output ficarem vazios."""
    instruction = _clean_text(record.instruction)
    output = _clean_text(record.output)
    if not instruction or not output:
        return None
    return record.model_copy(
        update={"instruction": instruction, "input": _clean_text(record.input), "output": output}
    )
