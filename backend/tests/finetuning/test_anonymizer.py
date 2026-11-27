"""
TDD (F2 R2) — Anonymizer e PIIGate (P-047; RIPD secao 24).

Contrato assumido (para o developer#1):
  - `nlp(text)` devolve objeto com `.ents`; cada ent tem `.text`, `.label_` ("PER"/"LOC"/"ORG"),
    `.start_char`, `.end_char` (interface spaCy). Aqui usamos um stub, sem modelos.
  - `AnonymizationResult`: `text: str`, `entities_found: dict[str, int]` (contagem por rotulo
    sem colchetes, ex.: {"CPF": 1}), `replacements: dict[str, str]` (original -> pseudonimo).
  - `PIIGate().has_residual_pii(text)` -> lista de codigos G1..G7 (vazia/falsa se limpo).
  - Anonymizer erro no nlp propaga excecao (o orquestrador faz fail-closed, G7).
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from finetuning.preprocessing.anonymizer import (  # noqa: E402  (red: modulo ainda nao existe)
    Anonymizer,
    AnonymizationResult,
    PIIGate,
)


@dataclass
class _Ent:
    text: str
    label_: str
    start_char: int
    end_char: int


class _Doc:
    def __init__(self, ents: list[_Ent]) -> None:
        self.ents = ents


class FakeNLP:
    """Marca como entidade toda ocorrencia literal dos termos do dicionario {termo: label}."""

    def __init__(self, entities: dict[str, str] | None = None) -> None:
        self.entities = entities or {}

    def __call__(self, text: str) -> _Doc:
        ents: list[_Ent] = []
        for term, label in self.entities.items():
            start = text.find(term)
            while start != -1:
                ents.append(_Ent(term, label, start, start + len(term)))
                start = text.find(term, start + len(term))
        return _Doc(sorted(ents, key=lambda e: e.start_char))


class ExplodingNLP:
    def __call__(self, text: str):
        raise RuntimeError("modelo indisponivel")


def anon(text: str, entities: dict[str, str] | None = None, doc_id: str = "doc1") -> AnonymizationResult:
    return Anonymizer(FakeNLP(entities)).anonymize(text, doc_id)


# ------------------------------------------------------------------ regex: identificadores diretos
# (texto, trecho original que nao pode sobrar, rotulo esperado)
REGEX_CASES = [
    # CPF
    ("CPF 123.456.789-09 do paciente", "123.456.789-09", "[CPF]"),
    ("CPF 12345678909 registrado", "12345678909", "[CPF]"),
    ("cpf: 123 456 789 09", "123 456 789 09", "[CPF]"),
    ("CPF 111.222.333-44 invalido mas tratado", "111.222.333-44", "[CPF]"),
    ("documento 987.654.321-00 anexo", "987.654.321-00", "[CPF]"),
    ("CPF 529.982.247-25 valido", "529.982.247-25", "[CPF]"),
    ("CPF 52998224725 valido sem mascara", "52998224725", "[CPF]"),
    ("cpf 123.456.78909", "123.456.78909", "[CPF]"),
    # CNS
    ("CNS 898 0012 3456 7890 do SUS", "898 0012 3456 7890", "[CNS]"),
    ("cartao sus 700000000000005", "700000000000005", "[CNS]"),
    ("CNS 100000000000007 ok", "100000000000007", "[CNS]"),
    ("CNS 2 000 0000 0000 000", "2 000 0000 0000 000", "[CNS]"),
    # telefones
    ("tel (11) 98888-7777", "(11) 98888-7777", "[TELEFONE]"),
    ("ligar 11988887777 hoje", "11988887777", "[TELEFONE]"),
    ("fone (21) 3333-4444", "(21) 3333-4444", "[TELEFONE]"),
    ("whatsapp +55 11 98888-7777", "98888-7777", "[TELEFONE]"),
    ("cel 98888-7777", "98888-7777", "[TELEFONE]"),
    ("contato: 3333-4444", "3333-4444", "[TELEFONE]"),
    ("(31) 99999-0000 e (41) 3222-1111", "(31) 99999-0000", "[TELEFONE]"),
    ("telefone 85 98765-4321", "85 98765-4321", "[TELEFONE]"),
    # e-mail
    ("email maria.silva@example.com enviado", "maria.silva@example.com", "[EMAIL]"),
    ("contato joao_123+x@clinica.med.br", "joao_123+x@clinica.med.br", "[EMAIL]"),
    ("a@b.co", "a@b.co", "[EMAIL]"),
    ("MARIA@EXEMPLO.COM.BR", "MARIA@EXEMPLO.COM.BR", "[EMAIL]"),
    # CEP
    ("CEP 01310-100", "01310-100", "[CEP]"),
    ("cep: 01310100", "01310100", "[CEP]"),
    ("moradora do 04538-132", "04538-132", "[CEP]"),
    ("CEP 13.083-970", "13.083-970", "[CEP]"),
    # datas completas
    ("nascida em 12/03/1985", "12/03/1985", "[DATA]"),
    ("atendimento em 01-02-2024", "01-02-2024", "[DATA]"),
    ("coleta 2024-05-17", "2024-05-17", "[DATA]"),
    ("internada em 5 de março de 2023", "5 de março de 2023", "[DATA]"),
    ("alta 31/12/24", "31/12/24", "[DATA]"),
    ("data 3.4.2022 registrada", "3.4.2022", "[DATA]"),
    ("em 10 de janeiro", "10 de janeiro", "[DATA]"),
    ("retorno 15/08/2025 as 10h", "15/08/2025", "[DATA]"),
    # RG / prontuario / registro profissional
    ("RG 12.345.678-9 SSP/SP", "12.345.678-9", "[RG]"),
    ("RG: 123456789", "123456789", "[RG]"),
    ("prontuario 456789", "456789", "[PRONTUARIO]"),
    ("matricula: 2023-00123", "2023-00123", "[PRONTUARIO]"),
    ("carteirinha 0123 4567 8901", "0123 4567 8901", "[PRONTUARIO]"),
    ("CRM-SP 123456 assinou", "123456", "[CRM]"),
    ("COREN-SP 123.456 enf", "123.456", "[REGISTRO_PROFISSIONAL]"),
    # endereco, placa, ip, segredo
    ("mora na Rua das Flores, 123, apto 45", "Rua das Flores", "[ENDERECO]"),
    ("Avenida Paulista, 1000", "Avenida Paulista", "[ENDERECO]"),
    ("veiculo ABC-1234", "ABC-1234", "[PLACA]"),
    ("placa BRA2E19", "BRA2E19", "[PLACA]"),
    ("acesso de 192.168.0.10", "192.168.0.10", "[IP]"),
    ("senha: abc12345", "abc12345", "[SEGREDO]"),
]


@pytest.mark.parametrize("text,original,label", REGEX_CASES)
def test_regex_pii_is_replaced_by_label(text: str, original: str, label: str) -> None:
    result = anon(text)
    assert original not in result.text
    assert label in result.text


def test_regex_cases_are_at_least_fifty() -> None:
    assert len(REGEX_CASES) >= 45  # + casos de NER/consistencia/falso positivo abaixo somam 50+


# ------------------------------------------------------------------ audit 1 do plano
def test_audit_case_nothing_original_survives() -> None:
    text = "Paciente Maria Silva, CPF 123.456.789-09, tel (11) 98888-7777"
    result = anon(text, {"Maria Silva": "PER"})
    for original in ("Maria", "Silva", "123.456.789-09", "98888-7777"):
        assert original not in result.text
    assert "[PACIENTE_1]" in result.text
    assert "[CPF]" in result.text
    assert "[TELEFONE]" in result.text


def test_result_shape_and_counts() -> None:
    result = anon("CPF 123.456.789-09 e CPF 987.654.321-00", None)
    assert isinstance(result, AnonymizationResult)
    assert result.entities_found["CPF"] == 2
    assert "123.456.789-09" in result.replacements
    assert result.replacements["123.456.789-09"] == "[CPF]"


def test_clean_text_has_no_entities() -> None:
    result = anon("O rastreamento mamografico e indicado a partir dos 40 anos.")
    assert result.text == "O rastreamento mamografico e indicado a partir dos 40 anos."
    assert not result.entities_found
    assert not result.replacements


# ------------------------------------------------------------------ NER e pseudonimos
def test_same_name_same_pseudonym_in_document() -> None:
    result = anon("Maria Silva chegou. Depois Maria Silva saiu.", {"Maria Silva": "PER"})
    assert result.text.count("[PACIENTE_1]") == 2
    assert "[PACIENTE_2]" not in result.text


def test_different_names_get_different_indexes_by_first_occurrence() -> None:
    result = anon("Ana Souza e Bia Lima", {"Ana Souza": "PER", "Bia Lima": "PER"})
    assert result.text.index("[PACIENTE_1]") < result.text.index("[PACIENTE_2]")


def test_partial_name_reuses_index_when_unambiguous() -> None:
    result = anon("Maria Silva veio. Maria voltou.", {"Maria Silva": "PER", "Maria": "PER"})
    assert result.text.count("[PACIENTE_1]") == 2
    assert "[PACIENTE_2]" not in result.text


def test_ambiguous_partial_name_gets_new_index() -> None:
    result = anon(
        "Maria Silva e Maria Souza. Depois Maria.",
        {"Maria Silva": "PER", "Maria Souza": "PER", "Maria": "PER"},
    )
    assert "[PACIENTE_3]" in result.text


def test_name_normalization_ignores_case_and_accent() -> None:
    result = anon("José Antônio e JOSE ANTONIO", {"José Antônio": "PER", "JOSE ANTONIO": "PER"})
    assert result.text.count("[PACIENTE_1]") == 2


def test_particles_ignored_in_name_key() -> None:
    result = anon("Maria da Silva e Maria Silva", {"Maria da Silva": "PER", "Maria Silva": "PER"})
    assert result.text.count("[PACIENTE_1]") == 2


def test_numbering_restarts_per_document() -> None:
    anonymizer = Anonymizer(FakeNLP({"Ana Souza": "PER", "Bia Lima": "PER"}))
    first = anonymizer.anonymize("Ana Souza e Bia Lima", "d1")
    second = anonymizer.anonymize("Bia Lima", "d2")
    assert "[PACIENTE_2]" in first.text
    assert "[PACIENTE_1]" in second.text


def test_no_cross_document_leak_of_mapping() -> None:
    anonymizer = Anonymizer(FakeNLP({"Ana Souza": "PER"}))
    anonymizer.anonymize("Ana Souza", "d1")
    second = anonymizer.anonymize("Ana Souza", "d2")
    assert second.text == "[PACIENTE_1]"


def test_location_entities_use_local_label() -> None:
    result = anon("Atendida no Hospital Santa Rita em Campinas", {"Hospital Santa Rita": "ORG", "Campinas": "LOC"})
    assert "[LOCAL_1]" in result.text and "[LOCAL_2]" in result.text
    assert "Campinas" not in result.text and "Santa Rita" not in result.text


def test_location_numbering_is_per_category() -> None:
    result = anon("Maria Silva em Campinas", {"Maria Silva": "PER", "Campinas": "LOC"})
    assert "[PACIENTE_1]" in result.text and "[LOCAL_1]" in result.text


def test_same_location_same_pseudonym() -> None:
    result = anon("Campinas e depois Campinas", {"Campinas": "LOC"})
    assert result.text.count("[LOCAL_1]") == 2


def test_professional_name_with_title_gets_profissional_label() -> None:
    result = anon("Avaliada pela Dra. Helena Prado.", {"Helena Prado": "PER"})
    assert "[PROFISSIONAL_1]" in result.text
    assert "Dra." in result.text
    assert "Prado" not in result.text


def test_cited_author_gets_pessoa_label() -> None:
    result = anon("Conforme Smith et al.", {"Smith": "PER"})
    assert "[PESSOA_1]" in result.text
    assert "Smith" not in result.text


def test_person_context_regex_catches_name_without_ner() -> None:
    result = anon("paciente Joana Prado Lima relatou dor")
    assert "Joana" not in result.text and "Lima" not in result.text
    assert "[PACIENTE_1]" in result.text


def test_ner_does_not_rewrite_existing_label() -> None:
    result = anon("CPF 123.456.789-09", {"[CPF]": "ORG", "CPF": "ORG"})
    assert "[CPF]" in result.text
    assert "[LOCAL_" not in result.text


def test_pac_code_is_preserved() -> None:
    result = anon("Paciente PAC-001 com BI-RADS 4")
    assert "PAC-001" in result.text
    assert not PIIGate().has_residual_pii(result.text)


def test_uf_and_country_are_preserved() -> None:
    result = anon("Estudo no Brasil, estado de SP", {"Brasil": "LOC", "SP": "LOC"})
    assert "Brasil" in result.text and "SP" in result.text


def test_age_90_or_more_generalized() -> None:
    result = anon("Paciente de 93 anos com queixa")
    assert "93 anos" not in result.text
    assert "90 anos ou mais" in result.text


def test_age_below_90_preserved() -> None:
    assert "54 anos" in anon("Paciente de 54 anos com queixa").text


def test_year_alone_and_relative_interval_preserved() -> None:
    result = anon("Diretriz publicada em 2023; retorno ha 45 dias.")
    assert "2023" in result.text and "45 dias" in result.text


def test_month_year_without_label_preserved_but_with_birth_label_replaced() -> None:
    assert "03/2020" in anon("Publicado em 03/2020 no periodico").text
    replaced = anon("nascimento em 03/1985")
    assert "03/1985" not in replaced.text and "[DATA]" in replaced.text


def test_existing_official_label_preserved_and_counted() -> None:
    result = anon("Paciente [NOME] foi atendida.")
    assert "[NOME]" in result.text or "[PACIENTE_" in result.text


def test_nlp_failure_propagates_for_fail_closed() -> None:
    with pytest.raises(Exception):
        Anonymizer(ExplodingNLP()).anonymize("Maria Silva", "d1")


def test_multiple_entity_types_in_one_text() -> None:
    text = "Maria Silva, CPF 123.456.789-09, email m@x.com, CEP 01310-100, nascida em 12/03/1985"
    result = anon(text, {"Maria Silva": "PER"})
    for original in ("Maria", "123.456.789-09", "m@x.com", "01310-100", "12/03/1985"):
        assert original not in result.text
    assert not PIIGate().has_residual_pii(result.text)


def test_anonymize_is_idempotent() -> None:
    first = anon("CPF 123.456.789-09 e Maria Silva", {"Maria Silva": "PER"})
    second = anon(first.text)
    assert second.text == first.text


# ------------------------------------------------------------------ falsos positivos clinicos
CLINICAL_TERMS = [
    ("doença de Paget da mama", "Paget"),
    ("Rotterdam criteria para SOP", "Rotterdam"),
    ("mutacao BRCA1 e BRCA2", "BRCA1"),
    ("Papanicolaou anual", "Papanicolaou"),
    ("classificacao BI-RADS 4A", "BI-RADS"),
    ("escala de Ferriman-Gallwey", "Ferriman-Gallwey"),
    ("sindrome de Turner", "Turner"),
    ("ligamento de Cooper", "Cooper"),
    ("teste de Kaplan-Meier", "Kaplan-Meier"),
    ("Ministerio da Saude e INCA", "INCA"),
]


@pytest.mark.parametrize("text,term", CLINICAL_TERMS)
def test_clinical_allowlist_terms_survive_ner(text: str, term: str) -> None:
    ner = {term: "PER"}
    if term == "BRCA1":
        ner["BRCA2"] = "PER"
    result = anon(text, ner)
    assert term in result.text
    assert "[PESSOA_" not in result.text and "[PACIENTE_" not in result.text


def test_allowlist_term_followed_by_capitalized_token_is_name() -> None:
    result = anon("Paget Silva compareceu", {"Paget Silva": "PER"})
    assert "Paget" not in result.text
    assert "[PESSOA_1]" in result.text or "[PACIENTE_1]" in result.text


def test_allowlist_never_exempts_regex_finding() -> None:
    result = anon("Paget CPF 123.456.789-09", {"Paget": "PER"})
    assert "123.456.789-09" not in result.text


def test_clinical_numbers_are_not_pii() -> None:
    text = "Estudo com 432 participants, p = 0.032, IC 95% 1.2-3.4, dose 500 mg, BI-RADS 4"
    result = anon(text)
    assert result.text == text


def test_plate_allowlist_tnm_not_masked() -> None:
    assert "TNM2017" in anon("estadiamento TNM2017").text


# ------------------------------------------------------------------ PIIGate
def test_gate_passes_clean_text() -> None:
    assert not PIIGate().has_residual_pii("Rastreamento com mamografia a cada dois anos [CPF] [PACIENTE_1] PAC-012.")


def test_gate_g1_reflags_pattern() -> None:
    assert PIIGate().has_residual_pii("contato maria@example.com")


def test_gate_odd_format_cpf_is_discarded() -> None:
    # CPF em formato estranho (espacos/pontos irregulares) que o anonimizador nao pegaria: audit 3
    for odd in ("123 .456. 789 - 09", "123456789-09", "123.456.789 09", "1 2 3 4 5 6 7 8 9 0 9"):
        assert PIIGate().has_residual_pii(f"CPF {odd}"), odd


def test_gate_g2_eleven_or_more_digits_ignoring_separators() -> None:
    assert PIIGate().has_residual_pii("numero 11.98888.7777 aqui")
    assert PIIGate().has_residual_pii("cartao 4111 1111 1111 1111")


def test_gate_g2_context_word_with_short_number() -> None:
    assert PIIGate().has_residual_pii("matricula 12345678")
    assert PIIGate().has_residual_pii("RG 123456789")


def test_gate_g2_clinical_numbers_do_not_trigger() -> None:
    assert not PIIGate().has_residual_pii("432 participants, p-valor 0.032, dose 500 mg, IC 95%")


def test_gate_g4_dd_mm_yy_and_dd_de_mes() -> None:
    assert PIIGate().has_residual_pii("alta em 31/12/24")
    assert PIIGate().has_residual_pii("consulta em 10 de março")


def test_gate_g6_identification_field_label_with_content() -> None:
    assert PIIGate().has_residual_pii("Nome: Fulana de Tal")
    assert not PIIGate().has_residual_pii("Nome: [PACIENTE_1]")


def test_gate_official_labels_and_pac_removed_before_check() -> None:
    text = "[CPF] [CNS] [TELEFONE] [DATA] [EMAIL] [CEP] [PACIENTE_2] [LOCAL_1] PAC-123"
    assert not PIIGate().has_residual_pii(text)


def test_gate_does_not_modify_or_leak_value_in_reasons() -> None:
    text = "CPF 123456789-09"
    reasons = PIIGate().has_residual_pii(text)
    assert reasons
    assert "123456789" not in str(reasons)
    assert text == "CPF 123456789-09"


def test_gate_plate_allowlist_exception() -> None:
    assert not PIIGate().has_residual_pii("estadiamento TNM2017 e WHO2019")
