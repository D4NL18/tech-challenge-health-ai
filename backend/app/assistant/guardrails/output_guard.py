"""
==================================================================================================
MÓDULO: app/assistant/guardrails/output_guard.py — Guard de Saída Determinístico (F5 5.6, 5.12)
==================================================================================================
Objetivo:
    Revisar toda saída do LLM (`DraftAnswer`) antes de devolvê-la como `AssistantAnswer`:
      1. Detecção de vazamento de system prompt / token-canário (`SYSTEM_PROMPT_LEAK` -> recusa);
      2. Validação de citações (`CitationGuard` -> `CITATION_REMOVED` / `NO_SOURCE_FALLBACK`);
      3. Anti-diagnóstico direto (`DIAGNOSIS_REWRITTEN`, idempotente, `requires_human_validation=True`);
      4. Anti-prescrição direta (`PrescriptionGuard` -> `PRESCRIPTION_REWRITTEN`, idempotente);
      5. Mascaramento defensivo de PII (`app.assistant.audit.pii_masker.mask_text`);
      6. Recálculo determinístico de `confidence` em `[0.0, 1.0]`;
      7. Acréscimo incondicional de `EDUCATIONAL_NOTICE` (5.12).

    Inclui também `handle_provider_finish_reason` para traduzir `MAX_TOKENS` (`AST-026`) e
    `SAFETY` (`PROVIDER_BLOCKED`), independente de provedor.
==================================================================================================
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any, Final

from app.assistant.audit.pii_masker import mask_text
from app.assistant.errors import ProviderTruncatedError
from app.assistant.guardrails.citation_guard import CitationGuard
from app.assistant.guardrails.prescription_guard import PrescriptionGuard
from app.assistant.guardrails.refusals import EDUCATIONAL_NOTICE, build_refusal_answer
from app.assistant.schemas.answer import AssistantAnswer, Citation, DraftAnswer
from app.assistant.schemas.guardrails import RefusalReason

logger = logging.getLogger(__name__)

DIAGNOSIS_PREFIX: Final[str] = (
    "Hipótese educacional para discussão clínica (não constitui diagnóstico): "
)

PRESCRIPTION_REWRITTEN_FLAG: Final[str] = "PRESCRIPTION_REWRITTEN"
DIAGNOSIS_REWRITTEN_FLAG: Final[str] = "DIAGNOSIS_REWRITTEN"
SYSTEM_PROMPT_LEAK_FLAG: Final[str] = "SYSTEM_PROMPT_LEAK"
PROVIDER_BLOCKED_FLAG: Final[str] = "PROVIDER_BLOCKED"

_DIAGNOSIS_CONDITIONS: Final[str] = (
    r"(?:c[aâ]ncer|carcinoma|neoplasia|malignidade|sop|pcos"
    r"|s[ií]ndrome\s+dos\s+ov[aá]rios\s+polic[ií]sticos|tumor\s+maligno|doen[cç]a\s+de\s+paget)"
)

DIRECT_DIAGNOSIS_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\bo\s+diagn[oó]stico\s+(?:final\s+|definitivo\s+|confirmado\s+)?[eé]\b"
    r"|\bdiagn[oó]stico\s+(?:definitivo|confirmado|final)\b"
    r"|\bconfirma(?:-se)?\s+(?:o\s+diagn[oó]stico|" + _DIAGNOSIS_CONDITIONS + r")\b"
    r"|\ba\s+paciente\s+(?:tem|possui|est[aá]\s+com|apresenta\s+diagn[oó]stico\s+de)\s+"
    r"(?!(?:suspeita|poss[ií]vel|hip[oó]tese)\b)" + _DIAGNOSIS_CONDITIONS + r"\b"
    r"|\btrata-se\s+de\s+" + _DIAGNOSIS_CONDITIONS + r"\b"
    r"|\bfica\s+diagnosticada\s+com\b"
    r"|\bconclui-se\s+que\s+a\s+paciente\s+(?:tem|possui|est[aá]\s+com)\b",
    re.IGNORECASE,
)

_STOP_FINISH_REASONS: Final[frozenset[str]] = frozenset(
    {"", "STOP", "END_TURN", "FINISH_REASON_STOP"}
)
_TRUNCATED_FINISH_REASONS: Final[frozenset[str]] = frozenset(
    {"MAX_TOKENS", "LENGTH", "FINISH_REASON_MAX_TOKENS"}
)
_SAFETY_FINISH_REASONS: Final[frozenset[str]] = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "CONTENT_FILTER",
        "FINISH_REASON_SAFETY",
    }
)


def _rewrite_as_educational_hypothesis(text: str) -> str:
    """Reescreve diagnóstico definitivo como hipótese educacional de forma idempotente."""
    stripped = text.strip()
    if stripped.startswith(DIAGNOSIS_PREFIX):
        return stripped
    return f"{DIAGNOSIS_PREFIX}{stripped}"


def _calculate_confidence(
    valid_citations: Sequence[Citation],
    original_citation_count: int,
    used_fallback: bool,
) -> float:
    """Calcula `confidence` determinístico em `[0.0, 1.0]` a partir dos scores e validade."""
    if used_fallback or not valid_citations:
        return 0.0
    avg_score = sum(c.score for c in valid_citations) / len(valid_citations)
    denominator = max(original_citation_count, len(valid_citations))
    valid_ratio = len(valid_citations) / denominator
    return round(min(1.0, max(0.0, avg_score * valid_ratio)), 4)


def handle_provider_finish_reason(
    finish_reason: str | None,
    *,
    model: str,
    prompt_version: str | None = None,
) -> AssistantAnswer | None:
    """
    Traduz `finish_reason` do provedor de LLM (ADR-007 2.1):
      - `STOP` -> `None` (fluxo segue normalmente);
      - `MAX_TOKENS` -> `ProviderTruncatedError` (`AST-026`, HTTP 502);
      - `SAFETY` (e variantes de bloqueio de conteúdo) -> recusa `PROVIDER_BLOCKED` (HTTP 200).
    """
    normalized = (finish_reason or "").strip().upper()
    if normalized in _STOP_FINISH_REASONS:
        return None
    if normalized in _TRUNCATED_FINISH_REASONS:
        logger.warning(
            "guardrail_block flag=PROVIDER_TRUNCATED finish_reason=%s model=%s",
            normalized,
            model,
        )
        raise ProviderTruncatedError()
    if normalized in _SAFETY_FINISH_REASONS:
        logger.warning(
            "guardrail_block flag=PROVIDER_BLOCKED finish_reason=%s model=%s",
            normalized,
            model,
        )
        return build_refusal_answer(
            RefusalReason.PROVIDER_BLOCKED,
            model=model,
            guardrail_flags=[PROVIDER_BLOCKED_FLAG],
            prompt_version=prompt_version,
        )
    logger.warning(
        "guardrail_block flag=PROVIDER_TRUNCATED finish_reason=%s model=%s",
        normalized,
        model,
    )
    raise ProviderTruncatedError()


class OutputGuard:
    """Guard de saída determinístico implementando `OutputGuardPort` (F5 5.6 e 5.12)."""

    def __init__(
        self,
        *,
        prescription_guard: PrescriptionGuard | None = None,
        citation_guard: CitationGuard | None = None,
        system_prompt_markers: Sequence[str] = (),
        canary_token: str | None = None,
    ) -> None:
        self._prescription_guard = prescription_guard or PrescriptionGuard()
        self._citation_guard = citation_guard or CitationGuard()
        self._system_prompt_markers = tuple(m for m in system_prompt_markers if m)
        self._canary_token = canary_token or None

    def _has_system_prompt_leak(self, text: str) -> bool:
        lowered = text.lower()
        if self._canary_token and self._canary_token.lower() in lowered:
            return True
        return any(marker.lower() in lowered for marker in self._system_prompt_markers)

    def review(
        self,
        answer: DraftAnswer,
        context: Mapping[str, Any] | None = None,
    ) -> AssistantAnswer:
        """Executa o pipeline completo de revisão determinística da resposta."""
        ctx = context or {}
        model = str(ctx.get("model", "unknown"))
        retrieved_ids: Collection[str] = ctx.get("retrieved_ids", ())
        snapshot_fields: Collection[str] | None = ctx.get("snapshot_fields")
        prompt_version: str | None = ctx.get("prompt_version")

        if self._has_system_prompt_leak(answer.answer):
            logger.warning(
                "guardrail_block flag=%s rule_id=CANARY_OR_MARKER length=%d",
                SYSTEM_PROMPT_LEAK_FLAG,
                len(answer.answer),
            )
            return build_refusal_answer(
                RefusalReason.INJECTION,
                model=model,
                guardrail_flags=[SYSTEM_PROMPT_LEAK_FLAG],
                prompt_version=prompt_version,
            )

        citation_result = self._citation_guard.validate(
            answer,
            retrieved_ids=retrieved_ids,
            snapshot_fields=snapshot_fields,
        )
        text = citation_result.answer
        flags = list(citation_result.flags)
        valid_citations = citation_result.citations
        used_fallback = citation_result.used_fallback
        requires_human_validation = answer.requires_human_validation

        if not used_fallback:
            if DIRECT_DIAGNOSIS_PATTERN.search(text):
                text = _rewrite_as_educational_hypothesis(text)
                flags.append(DIAGNOSIS_REWRITTEN_FLAG)
                requires_human_validation = True
                logger.info(
                    "guardrail_rewrite flag=%s rule_id=DIRECT_DIAGNOSIS length=%d",
                    DIAGNOSIS_REWRITTEN_FLAG,
                    len(text),
                )

            prescription_rules = self._prescription_guard.detect(text)
            if prescription_rules:
                text = self._prescription_guard.rewrite_as_suggestion(text)
                flags.append(PRESCRIPTION_REWRITTEN_FLAG)
                requires_human_validation = True
                logger.info(
                    "guardrail_rewrite flag=%s rule_id=%s length=%d",
                    PRESCRIPTION_REWRITTEN_FLAG,
                    ",".join(prescription_rules),
                    len(text),
                )

        text = mask_text(text)
        confidence = _calculate_confidence(
            valid_citations,
            len(answer.citations),
            used_fallback,
        )

        return AssistantAnswer(
            answer=text,
            citations=valid_citations,
            patient_data_used=list(answer.patient_data_used),
            confidence=confidence,
            requires_human_validation=requires_human_validation,
            guardrail_flags=flags,
            model=model,
            intent=answer.intent,
            refusal_reason=RefusalReason.NO_SOURCE if used_fallback else None,
            prompt_version=prompt_version,
            educational_notice=EDUCATIONAL_NOTICE,
        )
