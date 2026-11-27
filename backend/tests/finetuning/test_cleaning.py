"""
TDD (F2 R2) — cleaning.py (plano 2.1).

Contrato assumido:
  - normalize_unicode(text) -> NFC (remove caracteres de controle e zero-width, mantem \\n e \\t).
  - strip_html(text) -> remove tags/scripts/styles e decodifica entidades (&amp; -> &).
  - collapse_whitespace(text) -> espacos/tabs repetidos viram 1 espaco, 3+ quebras viram 2, trim.
  - exceeds_token_budget(record, max_tokens, tokens_per_char=0.30) -> True se
    len(instruction + input + output) * tokens_per_char > max_tokens.
  - clean_record(record) -> CorpusRecord limpo (nova instancia) ou None se instruction/output
    ficarem vazios apos a limpeza.
"""

from __future__ import annotations

import unicodedata

import pytest

from finetuning.preprocessing.cleaning import (
    clean_record,
    collapse_whitespace,
    exceeds_token_budget,
    normalize_unicode,
    strip_html,
)
from finetuning.schemas import P040_MARKER, CorpusRecord, TaskType


def make(instruction: str = "Qual a conduta no BI-RADS 4?", output: str = "Biopsia e indicada.",
         input_: str = "", task: TaskType = TaskType.PROTOCOL_QA) -> CorpusRecord:
    return CorpusRecord(id="r1", source="synthetic_x", task_type=task, instruction=instruction,
                        input=input_, output=output)


# ------------------------------------------------------------------ normalize_unicode
def test_normalize_unicode_composes_to_nfc() -> None:
    decomposed = unicodedata.normalize("NFD", "ação mamária")
    result = normalize_unicode(decomposed)
    assert result == "ação mamária"
    assert unicodedata.is_normalized("NFC", result)


def test_normalize_unicode_removes_zero_width_and_control() -> None:
    assert normalize_unicode("a​b­c\x00d﻿e") == "abcde"


def test_normalize_unicode_keeps_newline_and_tab() -> None:
    assert normalize_unicode("a\nb\tc") == "a\nb\tc"


def test_normalize_unicode_empty() -> None:
    assert normalize_unicode("") == ""


def test_normalize_unicode_replaces_nbsp_with_space() -> None:
    assert normalize_unicode("a b") == "a b"


# ------------------------------------------------------------------ strip_html
def test_strip_html_removes_tags() -> None:
    assert strip_html("<p>Olá <b>mundo</b></p>") == "Olá mundo"


def test_strip_html_decodes_entities() -> None:
    assert strip_html("A &amp; B &lt; C") == "A & B < C"


def test_strip_html_drops_script_and_style_content() -> None:
    assert strip_html("x<script>alert(1)</script><style>p{}</style>y") == "xy"


def test_strip_html_plain_text_untouched() -> None:
    assert strip_html("IMC < 18 e p > 0.05") == "IMC < 18 e p > 0.05"


def test_strip_html_br_becomes_whitespace() -> None:
    assert strip_html("linha1<br>linha2").replace("\n", " ") == "linha1 linha2"


# ------------------------------------------------------------------ collapse_whitespace
def test_collapse_whitespace_spaces_and_tabs() -> None:
    assert collapse_whitespace("a   b\t\tc") == "a b c"


def test_collapse_whitespace_trims() -> None:
    assert collapse_whitespace("  texto  \n") == "texto"


def test_collapse_whitespace_limits_blank_lines() -> None:
    assert collapse_whitespace("a\n\n\n\n\nb") == "a\n\nb"


def test_collapse_whitespace_keeps_single_newline() -> None:
    assert collapse_whitespace("a\nb") == "a\nb"


def test_collapse_whitespace_only_spaces_is_empty() -> None:
    assert collapse_whitespace("   \n\t ") == ""


# ------------------------------------------------------------------ exceeds_token_budget
def test_budget_under_limit() -> None:
    assert exceeds_token_budget(make(), max_tokens=1024) is False


def test_budget_over_limit() -> None:
    assert exceeds_token_budget(make(output="x" * 5000), max_tokens=1024) is True


def test_budget_boundary_exact_does_not_exceed() -> None:
    # 1000 chars * 0.30 = 300 tokens
    record = make(instruction="i" * 400, input_="n" * 100, output="o" * 500)
    assert exceeds_token_budget(record, max_tokens=300) is False
    assert exceeds_token_budget(record, max_tokens=299) is True


def test_budget_counts_all_three_fields() -> None:
    record = make(instruction="i" * 2000, input_="n" * 2000, output="o" * 2000)
    assert exceeds_token_budget(record, max_tokens=1024) is True


# ------------------------------------------------------------------ clean_record
def test_clean_record_applies_all_steps() -> None:
    record = make(instruction="<p>Qual   a​ conduta?</p>", output="  <b>Biopsia</b>\n\n\n\nindicada. ")
    cleaned = clean_record(record)
    assert cleaned is not None
    assert cleaned.instruction == "Qual a conduta?"
    assert cleaned.output == "Biopsia\n\nindicada."


def test_clean_record_returns_none_when_output_becomes_empty() -> None:
    assert clean_record(make(output="<br> ​ ")) is None


def test_clean_record_returns_none_when_instruction_becomes_empty() -> None:
    assert clean_record(make(instruction="<div>  </div>")) is None


def test_clean_record_preserves_metadata() -> None:
    cleaned = clean_record(make())
    assert cleaned is not None
    assert (cleaned.id, cleaned.source, cleaned.task_type) == ("r1", "synthetic_x", TaskType.PROTOCOL_QA)
    assert cleaned.language == "pt-BR"


def test_clean_record_does_not_mutate_input() -> None:
    record = make(instruction="<p>Qual a conduta?</p>")
    clean_record(record)
    assert record.instruction == "<p>Qual a conduta?</p>"


def test_clean_record_keeps_p040_marker() -> None:
    record = make(output=f"Sugestao: metformina.\n{P040_MARKER}", task=TaskType.RECEITA_SUGESTAO)
    cleaned = clean_record(record)
    assert cleaned is not None and P040_MARKER in cleaned.output


def test_clean_record_is_idempotent() -> None:
    once = clean_record(make(instruction="<p>Qual  a conduta?</p>"))
    assert once is not None
    assert clean_record(once) == once


@pytest.mark.parametrize("field", ["instruction", "output", "input"])
def test_clean_record_normalizes_unicode_in_every_field(field: str) -> None:
    decomposed = unicodedata.normalize("NFD", "ação")
    kwargs = {"instruction": "Pergunta valida?", "output": "Resposta valida.", "input_": ""}
    kwargs["input_" if field == "input" else field] = decomposed
    cleaned = clean_record(make(**kwargs))
    assert cleaned is not None
    assert "ação" in getattr(cleaned, field)
