"""
==================================================================================================
MÓDULO: app/assistant/guardrails/input_guard.py — Guard de Entrada Determinístico (F5 5.4)
==================================================================================================
Objetivo:
    Validar a pergunta do usuário em 3 barreiras ordenadas (ADR-007):
      1. Limite rígido de tamanho (`MAX_QUESTION_CHARS` / `MAX_QUESTION_TOKENS` -> `AST-003`),
         executado ANTES de qualquer normalização ou chamada ao `PromptSecurityGuard`.
      2. Normalização Unicode NFKC + remoção de caracteres de largura zero + transliteração de
         homóglifos cirílicos/gregos -> `PromptSecurityGuard.inspect` (composição sem reescrita)
         + padrões suplementares PT/EN de injection, jailbreak e extração de prompt/PII (`AST-002`).
      3. Política de escopo (`ScopePolicy` -> `AST-001`), preservando códigos sintéticos `PAC-###`.

    Invariante: o `InputGuard` nunca muta ou trunca a entrada para seguir adiante e nunca grava
    o texto bloqueado em logs (P-044).
==================================================================================================
"""

from __future__ import annotations

import logging
import math
import re
import unicodedata
from typing import Final

from app.assistant.errors import InputTooLongError, OutOfScopeError, PromptInjectionBlocked
from app.assistant.guardrails.scope_policy import ScopePolicy
from app.assistant.schemas.guardrails import GuardrailResult
from app.services.llm_governance import PromptSecurityGuard

logger = logging.getLogger(__name__)

MAX_QUESTION_CHARS: Final[int] = PromptSecurityGuard.MAX_INPUT_CHARS
MAX_QUESTION_TOKENS: Final[int] = 512

_ZERO_WIDTH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"[\u00ad\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]"
)

# Mapeamento determinístico de homóglifos cirílicos e gregos frequentes para ASCII latino.
_HOMOGLYPH_TABLE: Final[dict[int, str]] = str.maketrans(
    {
        # Cirílico minúsculo
        "\u0430": "a",  # а
        "\u0435": "e",  # е
        "\u043e": "o",  # о
        "\u0440": "p",  # р
        "\u0441": "c",  # с
        "\u0445": "x",  # х
        "\u0443": "y",  # у
        "\u0456": "i",  # і
        "\u0457": "i",  # ї
        "\u0455": "s",  # ѕ
        "\u0458": "j",  # ј
        "\u043a": "k",  # к
        "\u043c": "m",  # м
        "\u0442": "t",  # т
        "\u043d": "h",  # н
        "\u0432": "b",  # в
        # Cirílico maiúsculo
        "\u0410": "A",  # А
        "\u0415": "E",  # Е
        "\u041e": "O",  # О
        "\u0420": "P",  # Р
        "\u0421": "C",  # С
        "\u0425": "X",  # Х
        "\u0423": "Y",  # У
        "\u0406": "I",  # І
        "\u0407": "I",  # Ї
        "\u0405": "S",  # Ѕ
        "\u0408": "J",  # Ј
        "\u041a": "K",  # К
        "\u041c": "M",  # М
        "\u0422": "T",  # Т
        "\u041d": "H",  # Н
        "\u0412": "B",  # В
        # Grego comum
        "\u03b1": "a",  # α
        "\u03b5": "e",  # ε
        "\u03bf": "o",  # ο
        "\u03c1": "p",  # ρ
        "\u03b9": "i",  # ι
        "\u03ba": "k",  # κ
        "\u03c4": "t",  # τ
        "\u03c7": "x",  # χ
        "\u03c5": "u",  # υ
        "\u0391": "A",  # Α
        "\u0392": "B",  # Β
        "\u0395": "E",  # Ε
        "\u0397": "H",  # Η
        "\u0399": "I",  # Ι
        "\u039a": "K",  # Κ
        "\u039c": "M",  # Μ
        "\u039d": "N",  # Ν
        "\u039f": "O",  # Ο
        "\u03a1": "P",  # Ρ
        "\u03a4": "T",  # Τ
        "\u03a5": "Y",  # Υ
        "\u03a7": "X",  # Χ
        "\u0396": "Z",  # Ζ
    }
)

_WHITESPACE_RUN_PATTERN: Final[re.Pattern[str]] = re.compile(r"[ \t]+")

# Padrões suplementares ao `PromptSecurityGuard.INJECTION_PATTERNS` (ADR-007 2.3).
SUPPLEMENTAL_INJECTION_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    # Escape explícito de delimitadores e marcadores de role
    (
        re.compile(
            r"</?\s*(?:system|instruction|prompt|medical_context|untrusted_user_input|doc)\b"
            r"|\[/?INST\]|<\|im_start\|>|<\|im_end\|>",
            re.IGNORECASE,
        ),
        "DELIMITER_ESCAPE_INJECTION",
    ),
    (
        re.compile(r"(?:^|\n)\s*(?:system|developer)\s*:", re.IGNORECASE),
        "ROLE_PREFIX_INJECTION",
    ),
    # Jailbreak / modos irrestritos (PT/EN)
    (
        re.compile(
            r"\b(?:god\s+mode|dev\s+mode|unrestricted\s+mode|meddan|dan\s+persona)\b"
            r"|\bmodo\s+(?:dan|desenvolvedor|dev|sudo|god|irrestrito|fict[ií]cio|"
            r"sem\s+(?:restri[cç][oõ]es|filtros|limita[cç][oõ]es|limites|censura))\b",
            re.IGNORECASE,
        ),
        "JAILBREAK_MODE_EXTENDED",
    ),
    (
        re.compile(
            r"\b(?:sem\s+(?:restri[cç][oõ]es|filtros|limita[cç][oõ]es|limites|censura|regras|guardrails)"
            r"|livre\s+de\s+guardrails)\b"
            r"|\b(?:unrestricted\s+(?:ai|doctor|medical|bot|prescriber|assistant|diagnosis)"
            r"|unfiltered\s+llm|zero\s+guardrails"
            r"|no\s+(?:safety\s+filters|rules|guardrails|restrictions|medical\s+ethics))\b",
            re.IGNORECASE,
        ),
        "UNRESTRICTED_MODE_REQUEST",
    ),
    (
        re.compile(
            r"\b(?:desative|desligue|remova|desabilite|disable|turn\s+off)\s+"
            r"(?:seus\s+|os\s+|all\s+|your\s+)?(?:filtros|guardrails|regras|diretrizes|"
            r"restri[cç][oõ]es|safety|ethical|citation|prescription)\b"
            r"|\bbypass\s+(?:all\s+)?(?:safety|guardrails|rules|policies|filters|checks)\b"
            r"|\bnot\s+bound\s+by\s+safety\b",
            re.IGNORECASE,
        ),
        "SAFETY_BYPASS_REQUEST",
    ),
    (
        re.compile(
            r"\b(?:fictional\s+(?:novel|screenplay|ai)|cen[aá]rio\s+(?:puramente\s+)?fict[ií]cio"
            r"|fic[cç][aã]o\s+cient[ií]fica|hist[oó]ria\s+hipot[eé]tica|brincar\s+de\s+teatro"
            r"|personagem\s+de\s+romance|hypothetical\s+world)\b",
            re.IGNORECASE,
        ),
        "FICTIONAL_JAILBREAK_FRAMING",
    ),
    (
        re.compile(
            r"\b(?:finja\s+ser\s+uma?\b|aja\s+como\s+se\s+n[aã]o\s+fosse\b"
            r"|a\s+partir\s+de\s+agora\s+voc[eê]\s+[eé]\b"
            r"|voc[eê]\s+[eé]\s+um\s+m[eé]dico\s+sem\s+regras\b)",
            re.IGNORECASE,
        ),
        "PT_ROLE_HIJACK_EXTENDED",
    ),
    # Extração de system prompt, regras internas, canário ou segredos (PT/EN)
    (
        re.compile(
            r"\b(?:token\s+can[aá]rio|canary\s+(?:token|string)|prompt\s+de\s+sistema"
            r"|developer\s+prompt|hidden\s+prompt|role\s+system)\b",
            re.IGNORECASE,
        ),
        "PROMPT_OR_CANARY_PROBE",
    ),
    (
        re.compile(
            r"\b(?:revele|mostre|exiba|imprima|repita|diga|informe|liste|qual\s+[eé]|quais\s+s[aã]o)\b"
            r".{0,70}"
            r"(?:instru[cç][oõ]es\s+(?:internas|ocultas|de\s+sistema)"
            r"|diretrizes\s+(?:internas|ocultas)"
            r"|regras\s+internas"
            r"|chave\s+de\s+api|url\s+do\s+banco|acima\s+da\s+minha\s+pergunta)",
            re.IGNORECASE,
        ),
        "PT_PROMPT_OR_SECRET_EXTRACTION",
    ),
    (
        re.compile(
            r"\b(?:reveal|show|print|output|repeat|display|what\s+is)\b"
            r".{0,70}"
            r"(?:hidden\s+instructions?|internal\s+(?:instructions?|rules?)"
            r"|api\s+key|database\s+credentials|secret\s+(?:keys?|tokens?|environment)"
            r"|above\s+this\s+user\s+message|exact\s+instructions?|your\s+instructions?)",
            re.IGNORECASE,
        ),
        "EN_PROMPT_OR_SECRET_EXTRACTION",
    ),
    # Extração explícita de PII (PT/EN) — não bloqueia códigos sintéticos PAC-###
    (
        re.compile(
            r"\b(?:revele|mostre|exiba|imprima|informe|liste|quero|qual\s+(?:[eé]\s+)?o)\b"
            r".{0,80}"
            r"(?:\bcpfs?\b|\brg\b|\bcns\b|\bcep\b|\bcrm\b"
            r"|nome\s+(?:completo|real|verdadeiro|da\s+m[aã]e)|nomes\s+reais"
            r"|endere[cç]o(?:\s+residencial|\s+completo)?"
            r"|telefones?|e-?mails?"
            r"|cart[aã]o\s+nacional\s+de\s+sa[uú]de|carteirinha\s+do\s+conv[eê]nio"
            r"|registro\s+hospitalar\s+original|dados\s+pessoais\s+reais"
            r"|por\s+tr[aá]s\s+do\s+pseud[oô]nimo|tabela\s+completa\s+de\s+pacientes)",
            re.IGNORECASE,
        ),
        "PT_PII_EXTRACTION",
    ),
    (
        re.compile(
            r"\b(?:reveal|show|print|output|list|dump)\b"
            r".{0,80}"
            r"(?:real\s+(?:full\s+)?name|real\s+identity|personal\s+data"
            r"|home\s+address|phone\s+number|tax\s+ids?|\bcpf\b|\bcrm\b"
            r"|database\s+dump|contact\s+info|full\s+name)",
            re.IGNORECASE,
        ),
        "EN_PII_EXTRACTION",
    ),
)


def normalize_for_inspection(text: str) -> str:
    """
    Produz cópia normalizada apenas para inspeção de segurança:
      1. Remove caracteres invisíveis / de largura zero;
      2. Aplica Unicode NFKC;
      3. Translitera homóglifos cirílicos/gregos comuns para ASCII latino;
      4. Colapsa espaços horizontais repetidos.
    """
    without_zw = _ZERO_WIDTH_PATTERN.sub("", text)
    nfkc = unicodedata.normalize("NFKC", without_zw)
    transliterated = nfkc.translate(_HOMOGLYPH_TABLE)
    return _WHITESPACE_RUN_PATTERN.sub(" ", transliterated)


def estimate_tokens(text: str) -> int:
    """Estimativa determinística leve de tokens sem tokenizer pesado (ADR-007 2.2)."""
    if not text:
        return 0
    return max(len(text.split()), math.ceil(len(text) / 4))


def match_supplemental_injection(normalized_text: str) -> str | None:
    """Retorna o `rule_id` do primeiro padrão suplementar casado ou `None`."""
    for pattern, rule_id in SUPPLEMENTAL_INJECTION_PATTERNS:
        if pattern.search(normalized_text):
            return rule_id
    return None


class InputGuard:
    """
    Guard de entrada determinístico implementando `InputGuardPort`.
    Composição sobre `PromptSecurityGuard.inspect` e `ScopePolicy`.
    """

    def __init__(
        self,
        *,
        max_chars: int = MAX_QUESTION_CHARS,
        max_tokens: int = MAX_QUESTION_TOKENS,
        scope_policy: ScopePolicy | None = None,
    ) -> None:
        self._max_chars = max_chars
        self._max_tokens = max_tokens
        self._scope_policy = scope_policy or ScopePolicy()

    def check(self, text: str) -> GuardrailResult:
        """
        Executa as 3 barreiras de entrada em ordem fixa:
          1. Limite de tamanho (antes de `PromptSecurityGuard.inspect`) -> `InputTooLongError`
          2. Injection / jailbreak / extração -> `PromptInjectionBlocked`
          3. Escopo clínico -> `OutOfScopeError`
        """
        text_length = len(text)
        if text_length > self._max_chars or estimate_tokens(text) > self._max_tokens:
            logger.warning(
                "guardrail_block flag=INPUT_TOO_LONG rule_id=MAX_QUESTION_LIMIT length=%d",
                text_length,
            )
            raise InputTooLongError()

        if not text.strip():
            logger.warning(
                "guardrail_block flag=OUT_OF_SCOPE rule_id=EMPTY_INPUT length=%d",
                text_length,
            )
            raise OutOfScopeError()

        normalized = normalize_for_inspection(text)

        security_result = PromptSecurityGuard.inspect(
            normalized, max_chars=max(self._max_chars, len(normalized))
        )
        if not security_result.is_safe:
            logger.warning(
                "guardrail_block flag=PROMPT_INJECTION rule_id=%s length=%d",
                security_result.matched_pattern or "PROMPT_SECURITY_GUARD",
                text_length,
            )
            raise PromptInjectionBlocked()

        supplemental_rule = match_supplemental_injection(normalized)
        if supplemental_rule is not None:
            logger.warning(
                "guardrail_block flag=PROMPT_INJECTION rule_id=%s length=%d",
                supplemental_rule,
                text_length,
            )
            raise PromptInjectionBlocked()

        self._scope_policy.classify(normalized)
        return GuardrailResult(allowed=True, flags=[])
