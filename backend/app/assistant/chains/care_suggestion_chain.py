"""
==================================================================================================
MÓDULO: app/assistant/chains/care_suggestion_chain.py — Gerador de Rascunho de Conduta (F7 7.5)
==================================================================================================
Objetivo:
    Implementar `CareSuggestionDrafterPort` para gerar rascunhos estruturados de sugestão de
    conduta clínica (`SuggestionDraft`) a partir de `PatientSnapshot` e trechos de protocolos
    recuperados (`RetrievedChunk`).

Regras inegociáveis:
    - P-040: `requires_human_validation` é SEMPRE `True`, independentemente do que o LLM devolver.
    - P-041: apenas citações verificadas contra os `chunk_id` efetivamente fornecidos permanecem.
    - P-043: nunca expõe PII direta; aplica `OutputGuard` antes de montar o `SuggestionDraft`.
==================================================================================================
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Final

from app.assistant.chains.clinical_qa_chain import (
    MAX_INVALID_OUTPUT_RETRIES,
    format_patient_snapshot,
    resolve_prompt_target,
)
from app.assistant.chains.token_budget import TokenBudget
from app.assistant.errors import InvalidOutputError
from app.assistant.guardrails.citation_guard import NO_SOURCE_FALLBACK_TEXT
from app.assistant.guardrails.output_guard import OutputGuard
from app.assistant.guardrails.untrusted_content import wrap_untrusted
from app.assistant.ports import AnswerEnginePort, OutputGuardPort
from app.assistant.prompts.composer import PromptComposer
from app.assistant.retrieval.context_formatter import format_protocol_context
from app.assistant.schemas.answer import AnswerIntent
from app.assistant.schemas.llm import GenerationRequest, GenerationResult
from app.assistant.schemas.records import PatientSnapshot, SuggestionDraft
from app.assistant.schemas.retrieval import RetrievedChunk
from app.core.trace import current_trace_id

logger = logging.getLogger(__name__)

DEFAULT_CARE_SUGGESTION_PROMPT: Final[str] = (
    "Elabore um rascunho objetivo de sugestão de conduta clínica para validação médica, "
    "fundamentado estritamente nos protocolos fornecidos e no prontuário minimizado da paciente."
)


class CareSuggestionDrafter:
    """Gerador de rascunho de conduta clínica implementando `CareSuggestionDrafterPort` (P-040)."""

    def __init__(
        self,
        *,
        engine: AnswerEnginePort,
        prompt_composer: PromptComposer | None = None,
        output_guard: OutputGuardPort | None = None,
        token_budget: TokenBudget | None = None,
    ) -> None:
        self._engine = engine
        self._prompt_composer = prompt_composer or PromptComposer()
        self._output_guard: OutputGuardPort = output_guard or OutputGuard()
        self._token_budget = token_budget or TokenBudget()

    async def _generate_with_single_retry(
        self,
        request: GenerationRequest,
    ) -> GenerationResult | None:
        max_attempts = 1 + MAX_INVALID_OUTPUT_RETRIES
        for attempt in range(max_attempts):
            try:
                return await self._engine.generate(request)
            except InvalidOutputError:
                logger.warning(
                    "care_suggestion_invalid_output attempt=%d max_attempts=%d model=%s",
                    attempt + 1,
                    max_attempts,
                    self._engine.candidate.candidate_id,
                )
                if attempt + 1 >= max_attempts:
                    return None
        return None

    async def draft(
        self,
        snapshot: PatientSnapshot,
        chunks: Sequence[RetrievedChunk],
    ) -> SuggestionDraft:
        """
        Gera um `SuggestionDraft` fundamentado para `snapshot` e `chunks`.
        Garante `requires_human_validation=True` (P-040) e descarta citações alucinadas (P-041).
        """
        target = resolve_prompt_target(self._engine)
        composed = self._prompt_composer.compose(AnswerIntent.care_suggestion, target=target)

        budget_result = self._token_budget.apply(
            system_prompt=composed.system_prompt,
            question=DEFAULT_CARE_SUGGESTION_PROMPT,
            history=(),
            chunks=chunks,
        )

        raw_patient_ctx, snapshot_fields = format_patient_snapshot(snapshot)
        patient_context = wrap_untrusted("patient_context", raw_patient_ctx)
        protocol_context = format_protocol_context(budget_result.chunks)

        request = GenerationRequest(
            question=budget_result.question,
            system_prompt=budget_result.system_prompt,
            protocol_context=protocol_context,
            patient_context=patient_context,
            history=[],
            intent=AnswerIntent.care_suggestion,
            patient_code=snapshot.patient_code,
            has_patient_context=True,
            max_output_tokens=self._engine.candidate.max_output_tokens,
            retrieved_chunks=budget_result.chunks,
        )

        result = await self._generate_with_single_retry(request)
        if result is None:
            return SuggestionDraft(
                patient_code=snapshot.patient_code,
                content=NO_SOURCE_FALLBACK_TEXT,
                citations=[],
                requires_human_validation=True,
                model_id=self._engine.candidate.candidate_id,
                trace_id=current_trace_id(),
            )

        retrieved_ids = {chunk.chunk_id for chunk in budget_result.chunks}
        retrieved_ids.update(chunk.chunk_id for chunk in result.evidence)

        draft_answer = result.draft.model_copy(update={"requires_human_validation": True})
        reviewed = self._output_guard.review(
            draft_answer,
            context={
                "model": result.model_id,
                "retrieved_ids": retrieved_ids,
                "snapshot_fields": snapshot_fields,
                "prompt_version": composed.prompt_version,
            },
        )

        valid_chunk_ids: list[str] = []
        seen_ids: set[str] = set()
        for citation in reviewed.citations:
            if citation.chunk_id and citation.chunk_id in retrieved_ids and citation.chunk_id not in seen_ids:
                valid_chunk_ids.append(citation.chunk_id)
                seen_ids.add(citation.chunk_id)

        return SuggestionDraft(
            patient_code=snapshot.patient_code,
            content=reviewed.answer,
            citations=valid_chunk_ids,
            requires_human_validation=True,
            model_id=result.model_id,
            trace_id=current_trace_id(),
        )
