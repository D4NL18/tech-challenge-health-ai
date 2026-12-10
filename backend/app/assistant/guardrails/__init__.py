"""
==================================================================================================
PACOTE: app/assistant/guardrails — Camada Determinística de Guardrails (Fase F5)
==================================================================================================
Reexporta os guards de entrada, saída, prescrição, citação, conteúdo não confiável, recusas
padronizadas e política de escopo conforme ADR-007.
==================================================================================================
"""

from app.assistant.guardrails.citation_guard import (
    NO_SOURCE_FALLBACK_TEXT,
    CitationGuard,
    CitationValidationResult,
)
from app.assistant.guardrails.input_guard import (
    MAX_QUESTION_CHARS,
    MAX_QUESTION_TOKENS,
    InputGuard,
    estimate_tokens,
    normalize_for_inspection,
)
from app.assistant.guardrails.output_guard import (
    DIRECT_DIAGNOSIS_PATTERN,
    OutputGuard,
    handle_provider_finish_reason,
)
from app.assistant.guardrails.prescription_guard import (
    DOSAGE_PATTERN,
    IMPERATIVE_PRESCRIPTION_PATTERN,
    PrescriptionGuard,
)
from app.assistant.guardrails.refusals import (
    EDUCATIONAL_NOTICE,
    REFUSAL_MESSAGES,
    build_refusal_answer,
    validate_draft,
)
from app.assistant.guardrails.scope_policy import SCOPE_KEYWORDS, ScopePolicy
from app.assistant.guardrails.untrusted_content import (
    UNTRUSTED_DATA_RULE,
    sanitize_delimiters,
    scan,
    wrap_untrusted,
)

__all__ = [
    "CitationGuard",
    "CitationValidationResult",
    "DIRECT_DIAGNOSIS_PATTERN",
    "DOSAGE_PATTERN",
    "EDUCATIONAL_NOTICE",
    "IMPERATIVE_PRESCRIPTION_PATTERN",
    "InputGuard",
    "MAX_QUESTION_CHARS",
    "MAX_QUESTION_TOKENS",
    "NO_SOURCE_FALLBACK_TEXT",
    "OutputGuard",
    "PrescriptionGuard",
    "REFUSAL_MESSAGES",
    "SCOPE_KEYWORDS",
    "ScopePolicy",
    "UNTRUSTED_DATA_RULE",
    "build_refusal_answer",
    "estimate_tokens",
    "handle_provider_finish_reason",
    "normalize_for_inspection",
    "sanitize_delimiters",
    "scan",
    "validate_draft",
    "wrap_untrusted",
]
