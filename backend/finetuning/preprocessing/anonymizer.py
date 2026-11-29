"""
==================================================================================================
MÓDULO: finetuning/preprocessing/anonymizer.py — Anonimização e PIIGate do dataset (F2, P-047)
==================================================================================================
Implementa a política da seção 24 do RIPD:
    - Regex de `app/core/pii_patterns.py` (fonte única, sem duplicar) na ordem de `PII_PATTERNS`,
      depois NER (spaCy, injetável) sobre o texto já substituído. NER nunca reescreve rótulo.
    - Pseudônimos em rótulo numerado por documento e categoria ([PACIENTE_n], [PROFISSIONAL_n],
      [PESSOA_n], [LOCAL_n]); `PAC-NNN` e rótulos oficiais já presentes são preservados.
    - `CLINICAL_ALLOWLIST` vale SOMENTE para saídas do NER; nunca isenta achado de regex.
    - `PIIGate` (G1-G7) roda sobre o texto anonimizado, não o altera e devolve apenas códigos.
    - Fail-closed: exceção do NER propaga (o orquestrador descarta com `erro_processamento`).
    - Nada aqui registra em log texto ou entidades; `replacements` vive só em memória.
Desvios documentados: a allowlist está neste módulo (a sugestão do RIPD de arquivo próprio fica
para a revisão do DPO); o gate reporta DATE em G4 e PERSON_CONTEXT em G5 (sem duplicar em G1).
==================================================================================================
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Final

from app.core.pii_patterns import (
    BR_UF_CODES,
    CARD_NUMBER_PATTERN,
    DATE_PATTERN,
    EMAIL_PATTERN,
    PATIENT_CODE_PATTERN,
    PERSON_CONTEXT_PATTERN,
    PII_PATTERNS,
    is_allowlisted_plate,
    is_valid_cpf,
    is_valid_ip,
    is_valid_luhn,
)

DEFAULT_PT_MODEL: Final[str] = "pt_core_news_lg"
AGE_GENERALIZATION_THRESHOLD: Final[int] = 90
AGE_REPLACEMENT: Final[str] = "90 anos ou mais"

NUMBERED_CATEGORIES: Final[tuple[str, ...]] = ("PACIENTE", "PROFISSIONAL", "PESSOA", "LOCAL")
SIMPLE_LABELS: Final[tuple[str, ...]] = (
    "CPF", "CNS", "RG", "TELEFONE", "EMAIL", "DATA", "ENDERECO", "CEP", "PRONTUARIO", "CRM",
    "REGISTRO_PROFISSIONAL", "PLACA", "IP", "SEGREDO", "ID", "NOME", "AUTOR",
)
LABEL_RE: Final[re.Pattern[str]] = re.compile(
    r"\[(?:" + "|".join(SIMPLE_LABELS) + r"|(?:" + "|".join(NUMBERED_CATEGORIES) + r")(?:_\d+)?)\]"
)
_NUMBERED_LABEL_RE: Final[re.Pattern[str]] = re.compile(
    r"\[(" + "|".join(NUMBERED_CATEGORIES) + r")_(\d+)\]"
)

# ------------------------------------------------------------------------------------------------
# Padrões complementares (regras da seção 24 que o módulo de padrões não cobre)
# ------------------------------------------------------------------------------------------------
_CNS_LOOSE_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\d)[12789](?:[ .-]?\d){14}(?!\d)")
_BIRTH_CONTEXT = (
    r"nascimento|nascid[oa]|nasc\.?|atendimento|interna[çc][ãa]o|internad[oa]|coleta|alta"
)
_MONTH_YEAR_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:" + _BIRTH_CONTEXT + r")\b[^\d\n]{0,15}?((?:0?[1-9]|1[0-2])/\d{4})(?![\d/])", re.IGNORECASE
)
_AGE_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\d)(\d{2,3})\s+anos\b(?!\s+ou\s+mais)", re.IGNORECASE)
_LONG_DIGITS_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\d)\d(?:[.\-/()]?\d){10,}(?!\d)")
_CPF_CONTEXT_RE: Final[re.Pattern[str]] = re.compile(r"(?:cpf|documento)\W{0,6}$", re.IGNORECASE)
_RULE_ID_RE: Final[re.Pattern[str]] = re.compile(r"\bP-\d{3}\b")  # IDs de regra de negócio: não são PII
# Autor de citação ("Nome Sobrenome et al.", "SOBRENOME et al."): rótulo único [AUTOR] (auditoria D1).
_AUTHOR_TOKEN = r"(?:[A-ZÀ-Ý][\wà-ÿ'-]+|[A-ZÀ-Ý]{2,})"
_AUTHOR_RE: Final[re.Pattern[str]] = re.compile(
    r"(" + _AUTHOR_TOKEN + r"(?:[ \t]+(?:(?:de|da|do|dos|das|e|di|van|von)[ \t]+)?" + _AUTHOR_TOKEN + r"){0,3})"
    r"[ \t]+et[ \t]+al\b"
)
_AUTHOR_LEAD_WORDS: Final[frozenset[str]] = frozenset({
    "segundo", "conforme", "fonte", "ver", "em", "por", "de", "da", "do", "com", "acordo", "para",
    "estudo", "estudos", "dados", "ref", "referencia", "referencias", "apud", "according", "to",
})
# Estatística (IC 2.06-7.17) não é data: número colado ao trecho, com separador, invalida o match.
_NUM_BEFORE_RE: Final[re.Pattern[str]] = re.compile(r"\d[.,\-/]$")
_NUM_AFTER_RE: Final[re.Pattern[str]] = re.compile(r"^[.,\-/]\d")


def is_statistical_number(text: str, start: int, end: int) -> bool:
    """True se o trecho está colado a números (ex.: '06-7.17' em '2.06-7.17'): não é data real."""
    return bool(_NUM_BEFORE_RE.search(text[max(0, start - 2):start])) or bool(_NUM_AFTER_RE.match(text[end:end + 2]))

# ------------------------------------------------------------------------------------------------
# CLINICAL_ALLOWLIST (RIPD 24.4) — só NER; comparação sem acento/caixa, por token
# ------------------------------------------------------------------------------------------------
CLINICAL_ALLOWLIST: Final[tuple[str, ...]] = (
    "Paget", "Rotterdam", "Papanicolaou", "Graves", "Basedow", "Hashimoto", "Cushing", "Addison",
    "Turner", "Klinefelter", "Sheehan", "Asherman", "Meigs", "Krukenberg", "Bartholin", "Skene",
    "Naboth", "Montgomery", "Cooper", "Douglas", "Graaf", "Wolff", "Muller", "Mulleriano",
    "Stein-Leventhal", "Mayer-Rokitansky-Kuster-Hauser", "Lynch", "Li-Fraumeni", "Cowden",
    "Peutz-Jeghers", "Hodgkin", "Halsted", "Patey", "Madden", "Pfannenstiel",
    "Ferriman-Gallwey", "Gail", "Tyrer-Cuzick", "Nottingham", "Bloom-Richardson",
    "Scarff-Bloom-Richardson", "Breslow", "Bethesda", "Apgar", "Likert", "BI-RADS", "TNM", "FIGO",
    "CID", "ACR", "Oxford",
    "BRCA1", "BRCA2", "PALB2", "CHEK2", "ATM", "PTEN", "CDH1", "TP53", "HER2", "Ki-67", "ER", "PR",
    "CA-125", "CA 15-3", "HOMA-IR", "AMH", "SHBG", "FSH", "LH", "TSH", "HPV",
    "Kaplan-Meier", "Cox", "Wilcoxon", "Mann-Whitney", "Kruskal-Wallis", "Fisher", "Student",
    "Pearson", "Spearman", "Bonferroni", "Cohen", "Hardy-Weinberg",
    "INCA", "SUS", "Ministério da Saúde", "FEBRASGO", "SBM", "OMS", "WHO", "NCCN", "ASCO", "ESMO",
    "NHS", "NIH", "MedlinePlus", "PubMed",
    "tamoxifeno", "letrozol", "anastrozol", "metformina", "SOP", "PCOS", "DIU",
    # Siglas/estadiamento/escalas clínicas inequívocas (auditoria F2 D2) - só saída do NER.
    "T1", "T2", "T3", "T4", "T4a", "T4b", "T4c", "T4d", "Tis", "N0", "N1", "N2", "N3", "M0", "M1",
    "PAAF", "BAAF", "CDI", "CLI", "CDIS", "IPF", "OSA", "CPAP", "BiPAP", "ESS", "PSQI", "FOSQ", "BDI",
    # Rótulos estruturais dos templates sintéticos (laudo/procedimento/receita) - só saída do NER.
    "Achados", "Achado", "Categoria", "Sinais", "alerta", "Indicação", "Preparo", "Etapas",
    "Cuidados", "Aviso", "Quadro", "Status", "Técnica", "Conclusão", "Impressão", "Recomendação",
    "Classificação", "Descrição", "Procedimento", "Opções",
    # Termos anatômicos/clínicos e categorias BI-RADS vindos dos laudos sintéticos (D2).
    "Útero", "Bexiga", "Hematoma", "Mastalgia", "Desconforto", "Suspeito", "Correlação", "Estruture",
    "Malignidade", "Inconclusivo", "Benigno", "biopsy", "core", "4A", "4B", "4C",
    "0", "1", "2", "3", "4", "5", "6",
    # Termos clínicos, siglas oncológicas e rótulos estruturais auditados nos sintéticos enriquecidos.
    "linfonodomegalias", "Complementar", "hamartoma", "mamário", "Sítio", "Conduta", "anteversoflexão",
    "retroversoflexão", "Miométrio", "Cavidade", "Parênquima", "Padrão", "ULTRASSONOGRAFIA", "PÉLVICA",
    "MAMOGRÁFICO", "ESTRUTURADO", "Contexto", "Alternativas", "Mastite", "Artralgia", "levonorgestrel",
    "Náuseas", "Estado", "Vigilância", "Câncer", "denosumabe", "Monitorar", "Fibroadenoma",
    "Quimioprevenção", "Linfedema", "Hiperprolactinemia", "Colposcopia", "Histeroscopia", "Vaginoscopia",
    "Hidratação", "Hiperglicemia", "Lugol", "Ayre", "Eklund", "Orientações", "Sintetize", "Febre",
    "Ultrassonografia", "Realizado", "Marcação", "Dor", "ectocérvice", "ECM", "Ambiente", "Monte",
    "SBOC", "CBR", "BRCA", "PARP", "T-DM1", "CEA", "CDK4/6", "RP", "RE", "Genes",
)
# Termos que coincidem com sobrenomes comuns: só protegidos com contexto clínico antes (24.4).
GENERIC_ALLOWLIST: Final[frozenset[str]] = frozenset({
    "cooper", "douglas", "turner", "graves", "montgomery", "cox", "fisher", "student", "cohen",
    "gail", "oxford", "madden", "lynch", "wolff", "skene", "naboth", "patey", "cowden",
})
_PARTICLES: Final[frozenset[str]] = frozenset({"de", "da", "do", "das", "dos", "e", "di", "du"})
_TITLES: Final[frozenset[str]] = frozenset({"dr", "dra", "sr", "sra", "enf", "prof", "doutor", "doutora"})
_CLINICAL_CONTEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:ligamentos?|fundo\s+de\s+saco|fol[ií]culos?|gl[âa]ndulas?|doen[çc]a|s[íi]ndrome|teste|escala"
    r"|classifica[çc][ãa]o|crit[ée]rios|disease|syndrome|test|scale)\s+(?:de|do|da|of)?\s*$",
    re.IGNORECASE,
)
_PROFESSIONAL_CONTEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:\b(?:dr|dra|enf|prof|doutor|doutora|m[ée]dic[oa]|enfermeir[oa])\.?"
    r"|m[ée]dic[oa]\s+identificad[oa]\W{0,3}|assinad[oa]\s+por)\s*$",
    re.IGNORECASE,
)
_CITATION_BEFORE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:conforme|segundo|de\s+acordo\s+com|according\s+to)\s*$", re.IGNORECASE
)
_CITATION_AFTER_RE: Final[re.Pattern[str]] = re.compile(r"\s*et\s+al\b", re.IGNORECASE)
_NEXT_CAPITALIZED_RE: Final[re.Pattern[str]] = re.compile(r"[ \t]+([A-ZÀ-Ý][\wà-ÿ-]*)")
_TITLE_PREFIX_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:(?:dr|dra|sr|sra|enf|prof|doutor|doutora)\.?\s+)+", re.IGNORECASE
)
_GEO_PRESERVED: Final[frozenset[str]] = frozenset({
    "brasil", "brazil", "estados unidos", "eua", "usa", "reino unido", "portugal", "argentina",
    "franca", "alemanha", "italia", "espanha", "canada", "mexico", "china", "japao", "india",
    "america", "america do sul", "america do norte", "america latina", "europa", "asia", "africa",
    "oceania", "antartida",
})
_LABEL_WORDS: Final[frozenset[str]] = frozenset(
    {label.lower() for label in SIMPLE_LABELS} | {"paciente", "pessoa", "local", "profissional"}
)
_STRICT_LOC_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:hospital|cl[ií]nica|rua|avenida|munic[ií]pio|cidade|laborat[óo]rio)\b", re.IGNORECASE
)


def _norm(text: str) -> str:
    """Minúsculas, sem acento (NFKD)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


_UPPER_WORD_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\w)[A-ZÀ-Ý]{2,}(?!\w)")


def _detection_view(text: str) -> str:
    """Texto só para o NER: palavras em CAIXA ALTA viram Title Case (mesmo comprimento/offsets).

    O NER pt marca títulos ("LAUDO...") como PER; em Title Case deixam de ser nome, e nomes em
    maiúsculas ("MARIA SILVA") continuam detectáveis. Offsets valem para o texto original.
    """
    view = _UPPER_WORD_RE.sub(lambda m: m.group(0).capitalize(), text)
    return view if len(view) == len(text) else text


def _alnum_tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", _norm(text)) if t]


_ALLOWLIST_PIECES: Final[frozenset[str]] = frozenset(
    token for term in CLINICAL_ALLOWLIST for token in _alnum_tokens(term)
)


def _is_allowlisted(entity_text: str, text_before: str) -> bool:
    """Allowlist clínica (só NER): todo token na lista; genérico exige contexto clínico antes."""
    tokens = _alnum_tokens(entity_text)
    if not tokens or not all(t in _ALLOWLIST_PIECES or t in _PARTICLES for t in tokens):
        return False
    if any(t in GENERIC_ALLOWLIST for t in tokens):
        return bool(_CLINICAL_CONTEXT_RE.search(text_before))
    return True


def _overlaps(span: tuple[int, int], spans: list[tuple[int, int]]) -> bool:
    return any(span[0] < end and start < span[1] for start, end in spans)


def _protected_spans(text: str) -> list[tuple[int, int]]:
    """Rótulos oficiais e PAC-NNN: nunca reescritos."""
    return (
        [m.span() for m in LABEL_RE.finditer(text)]
        + [m.span() for m in PATIENT_CODE_PATTERN.finditer(text)]
        + [m.span() for m in _RULE_ID_RE.finditer(text)]
    )


def _apply_edits(text: str, edits: list[tuple[int, int, str]]) -> str:
    for start, end, replacement in sorted(edits, key=lambda e: e[0], reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def _name_tokens(name: str) -> tuple[str, ...]:
    return tuple(t for t in _alnum_tokens(name) if t not in _PARTICLES and t not in _TITLES)


def _subset(tokens: tuple[str, ...], other: tuple[str, ...]) -> bool:
    return all(any(t == o or (len(t) == 1 and o.startswith(t)) for o in other) for t in tokens)


@dataclass
class AnonymizationResult:
    """Resultado por documento. `replacements` (original -> pseudônimo) fica só em memória."""

    text: str
    entities_found: dict[str, int] = field(default_factory=dict)
    replacements: dict[str, str] = field(default_factory=dict, repr=False)  # nunca no repr (PII)


class _DocState:
    """Estado por documento: contadores, pessoas, locais e métricas. Descartado a cada registro."""

    def __init__(self, text: str) -> None:
        self.counters: dict[str, int] = dict.fromkeys(NUMBERED_CATEGORIES, 0)
        self.persons: list[tuple[tuple[str, ...], str]] = []
        self.locals: dict[str, str] = {}
        self.found: dict[str, int] = {}
        self.replacements: dict[str, str] = {}
        for match in LABEL_RE.finditer(text):  # rótulos já presentes: preservados e contados
            base = match.group(0)[1:-1]
            numbered = _NUMBERED_LABEL_RE.fullmatch(match.group(0))
            if numbered:
                base = numbered.group(1)
                self.counters[base] = max(self.counters[base], int(numbered.group(2)))
            self.count(base)

    def count(self, label: str) -> None:
        self.found[label] = self.found.get(label, 0) + 1

    def record(self, original: str, label: str, category: str) -> None:
        self.count(category)
        self.replacements[original] = label

    def _new_label(self, category: str) -> str:
        self.counters[category] += 1
        return f"[{category}_{self.counters[category]}]"

    def person_label(self, name: str, category: str) -> str:
        tokens = _name_tokens(name) or (_norm(name),)
        for known_tokens, label in self.persons:
            if set(known_tokens) == set(tokens):
                return label
        supersets = [label for known, label in self.persons if _subset(tokens, known)]
        if len(supersets) == 1:
            return supersets[0]
        label = self._new_label(category)
        self.persons.append((tokens, label))
        return label

    def local_label(self, name: str) -> str:
        key = " ".join(_alnum_tokens(name))
        if key not in self.locals:
            self.locals[key] = self._new_label("LOCAL")
        return self.locals[key]


class Anonymizer:
    """Anonimiza um documento. `nlp` é injetável (interface spaCy: `nlp(text).ents`)."""

    def __init__(self, nlp: Any) -> None:
        self._nlp = nlp
        keys = [k for k in PII_PATTERNS if k not in ("PESSOA", "DATA")]
        order: list[tuple[str, re.Pattern[str], int]] = []
        for key in keys:
            if key == "PRONTUARIO":  # data antes de prontuário: "atendimento em 01-02-2024" é [DATA]
                order.append(("DATA", PII_PATTERNS["DATA"], 0))
                order.append(("DATA", _MONTH_YEAR_RE, 1))
            order.append((key, PII_PATTERNS[key], 0))
            if key == "CNS":
                order.append(("CNS", _CNS_LOOSE_RE, 0))
        self._passes = order

    # -------------------------------------------------------------------------------- regex
    @staticmethod
    def _accept(key: str, match: re.Match[str], text: str) -> bool:
        value = match.group(0)
        if key == "SEGREDO" and CARD_NUMBER_PATTERN.fullmatch(value):
            return is_valid_luhn(value)  # cartão só é segredo com Luhn; senão segue a regra do CNS/CPF
        if key == "DATA" and is_statistical_number(text, match.start(), match.end()):
            return False  # intervalo/estatística ("CI 2.06-7.17"), não data
        if key == "IP":
            return is_valid_ip(value)
        if key == "PLACA":
            return not is_allowlisted_plate(value)
        if key == "CPF" and re.fullmatch(r"\d{11}", value):
            return is_valid_cpf(value) or bool(_CPF_CONTEXT_RE.search(text[max(0, match.start() - 12):match.start()]))
        return True

    def _regex_pass(self, text: str, state: _DocState, key: str, pattern: re.Pattern[str], group: int) -> str:
        protected = _protected_spans(text)
        label = f"[{key}]"
        edits: list[tuple[int, int, str]] = []
        for match in pattern.finditer(text):
            span = match.span(group)
            if _overlaps(span, protected) or not self._accept(key, match, text):
                continue
            edits.append((span[0], span[1], label))
            state.record(text[span[0]:span[1]], label, key)
        return _apply_edits(text, edits)

    @staticmethod
    def _age_pass(text: str, state: _DocState) -> str:
        protected = _protected_spans(text)
        edits: list[tuple[int, int, str]] = []
        for match in _AGE_RE.finditer(text):
            if int(match.group(1)) >= AGE_GENERALIZATION_THRESHOLD and not _overlaps(match.span(), protected):
                edits.append((match.start(), match.end(), AGE_REPLACEMENT))
                state.record(match.group(0), AGE_REPLACEMENT, "IDADE")
        return _apply_edits(text, edits)

    @staticmethod
    def _id_pass(text: str, state: _DocState) -> str:
        """Identificador numérico longo que nenhuma regra classificou vira [ID] (RIPD 24.2)."""
        protected = _protected_spans(text)
        edits = []
        for match in _LONG_DIGITS_RE.finditer(text):
            if not _overlaps(match.span(), protected):
                edits.append((match.start(), match.end(), "[ID]"))
                state.record(match.group(0), "[ID]", "ID")
        return _apply_edits(text, edits)

    @staticmethod
    def _author_pass(text: str, state: _DocState) -> str:
        """Autor de citação ("Fulano Silva et al.", "SILVA et al.") vira [AUTOR] (auditoria D1).

        Roda antes das regex para que o "al." de "et al." não seja lido como endereço; o trecho
        substituído inclui o "et al.".
        """
        protected = _protected_spans(text)
        edits: list[tuple[int, int, str]] = []
        for match in _AUTHOR_RE.finditer(text):
            start = match.start(1)
            words = list(re.finditer(r"\S+", text[start:match.end(1)]))
            skip = 0
            while skip < len(words) and _norm(words[skip].group(0)) in _AUTHOR_LEAD_WORDS:
                skip += 1
            if skip == len(words):
                continue
            start += words[skip].start()
            end = match.end() + (1 if text[match.end():match.end() + 1] == "." else 0)
            if _overlaps((start, end), protected):
                continue
            edits.append((start, end, "[AUTOR]"))
            state.record(text[start:end], "[AUTOR]", "AUTOR")
        return _apply_edits(text, edits)

    # -------------------------------------------------------------------------------- pessoas / NER
    @staticmethod
    def _ner_person_category(text: str, start: int, end: int) -> str:
        before = text[max(0, start - 30):start]
        if _PROFESSIONAL_CONTEXT_RE.search(before):
            return "PROFISSIONAL"
        if _CITATION_BEFORE_RE.search(before) or _CITATION_AFTER_RE.match(text[end:end + 10]):
            return "PESSOA"
        return "PACIENTE"

    def _person_candidates(self, text: str, protected: list[tuple[int, int]]) -> list[tuple[int, int, str]]:
        """(start, end, categoria) de nomes: contexto (regex) tem prioridade sobre o NER."""
        accepted: list[tuple[int, int, str]] = []
        for match in PERSON_CONTEXT_PATTERN.finditer(text):
            span = match.span(1)
            if _overlaps(span, protected):
                continue
            context_word = _norm(text[match.start():span[0]]).strip(" .:")
            category = "PROFISSIONAL" if context_word.startswith(("dr", "enf")) else "PACIENTE"
            accepted.append((span[0], span[1], category))
        doc = self._nlp(_detection_view(text))  # exceção propaga: fail-closed (G7)
        ents = sorted(doc.ents, key=lambda e: (e.start_char, -(e.end_char - e.start_char)))
        taken = [(s, e) for s, e, _ in accepted] + protected
        for ent in ents:
            candidate = self._ner_candidate(text, ent)
            if candidate is None or _overlaps(candidate[:2], taken):
                continue
            accepted.append(candidate)
            taken.append(candidate[:2])
        return sorted(accepted, key=lambda c: c[0])

    def _ner_candidate(self, text: str, ent: Any) -> tuple[int, int, str] | None:
        label = ent.label_
        if label not in ("PER", "LOC", "ORG"):
            return None
        start, end = ent.start_char, ent.end_char
        title = _TITLE_PREFIX_RE.match(text[start:end])
        if title:
            start += title.end()
        surface = text[start:end]
        norm_surface = _norm(surface).strip()
        if not surface.strip() or norm_surface in _LABEL_WORDS or norm_surface in _GEO_PRESERVED:
            return None
        if label != "PER" and surface.strip() in BR_UF_CODES:
            return None
        if _is_allowlisted(surface, text[max(0, start - 40):start]):
            end = self._extend_name(text, end) if label == "PER" else end
            if end == ent.end_char:
                return None  # termo clínico sozinho: preservado
            surface = text[start:end]
        if label == "PER":
            return start, end, self._ner_person_category(text, start, end)
        return start, end, "LOCAL"

    @staticmethod
    def _extend_name(text: str, end: int) -> int:
        """Regra 24.4 item 4: termo da allowlist + token capitalizado fora da lista é nome."""
        extended = end
        while True:
            nxt = _NEXT_CAPITALIZED_RE.match(text, extended)
            if not nxt:
                return extended
            token = _norm(nxt.group(1))
            if token in _ALLOWLIST_PIECES or token in _GEO_PRESERVED or token in _PARTICLES:
                return extended
            extended = nxt.end()

    def _person_and_ner_pass(self, text: str, state: _DocState) -> str:
        protected = _protected_spans(text)
        edits: list[tuple[int, int, str]] = []
        for start, end, category in self._person_candidates(text, protected):
            surface = text[start:end]
            if category == "LOCAL":
                label = state.local_label(surface)
            else:
                label = state.person_label(surface, category)
            edits.append((start, end, label))
            state.record(surface, label, label[1:].split("_")[0].rstrip("]"))
        return _apply_edits(text, edits)

    # -------------------------------------------------------------------------------- API
    def anonymize(self, text: str, doc_id: str) -> AnonymizationResult:
        """Anonimiza um documento (estado de pseudônimos isolado por chamada; `doc_id` só identifica)."""
        state = _DocState(text)
        text = self._author_pass(text, state)
        for key, pattern, group in self._passes:
            text = self._regex_pass(text, state, key, pattern, group)
        text = self._age_pass(text, state)
        text = self._id_pass(text, state)
        text = self._person_and_ner_pass(text, state)
        return AnonymizationResult(text=text, entities_found=state.found, replacements=state.replacements)


def __getattr__(name: str) -> Any:
    """Reexporta `PIIGate` (agora em gate.py) sem import circular; mantém o import histórico."""
    if name == "PIIGate":
        from finetuning.preprocessing.gate import PIIGate

        return PIIGate
    raise AttributeError(name)


def load_nlp(model: str = DEFAULT_PT_MODEL) -> Any:
    """Fábrica do NER spaCy. Falha com erro claro se spaCy ou o modelo não estiverem instalados."""
    try:
        import spacy
    except ImportError as exc:
        raise RuntimeError("spaCy nao instalado: o anonimizador exige NER (fail-closed).") from exc
    try:
        return spacy.load(model)
    except OSError as exc:
        raise RuntimeError(
            f"Modelo spaCy '{model}' indisponivel: registros serao descartados (ner_indisponivel)."
        ) from exc
