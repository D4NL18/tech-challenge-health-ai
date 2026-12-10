"""
==================================================================================================
MÓDULO: app/assistant/chains/clinical_qa_chain.py — Cadeia Clínica de QA (Fase F7 7.4)
==================================================================================================
Objetivo:
    Orquestrar a geração de resposta clínica explicável sobre `AnswerEnginePort`, `ProtocolRetrieverPort`,
    `PatientRecordsPort`, `PromptComposer`, `TokenBudget` e `OutputGuard`:
      - Curto-circuito para `AnswerIntent.casual` (sem retriever, sem prontuário e sem LLM);
      - Recuperação híbrida de protocolos (quando `engine.needs_pre_retrieval=True`) e consulta
        minimizada de prontuário (quando `patient_code` informado);
      - Fallback determinístico P-041 (`NO_SOURCE_FALLBACK`) quando não há evidência recuperada
        nem contexto de prontuário;
      - No máximo 1 retry em `InvalidOutputError` -> fallback seguro `NO_SOURCE_FALLBACK` (sem 500);
      - Neutralização de delimitadores via `format_protocol_context` / `wrap_untrusted`;
      - Revisão obrigatória pelo `OutputGuard` garantindo `EDUCATIONAL_NOTICE` em todos os caminhos.
==================================================================================================
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Final

from app.assistant.chains.intent_router import IntentRouter
from app.assistant.chains.token_budget import TokenBudget
from app.assistant.errors import InvalidOutputError
from app.assistant.guardrails.output_guard import OutputGuard, handle_provider_finish_reason
from app.assistant.guardrails.refusals import EDUCATIONAL_NOTICE
from app.assistant.guardrails.untrusted_content import sanitize_delimiters, wrap_untrusted
from app.assistant.ports import (
    AnswerEnginePort,
    OutputGuardPort,
    PatientRecordsPort,
    ProtocolRetrieverPort,
)
from app.assistant.prompts.composer import PROMPT_VERSION, PromptComposer, PromptTarget
from app.assistant.retrieval.context_formatter import format_protocol_context
from app.assistant.schemas.answer import AnswerIntent, AssistantAnswer, DraftAnswer
from app.assistant.schemas.llm import GenerationRequest, GenerationResult
from app.assistant.schemas.records import PatientSnapshot
from app.assistant.schemas.retrieval import RetrievedChunk

logger = logging.getLogger(__name__)

MAX_INVALID_OUTPUT_RETRIES: Final[int] = 1
DEFAULT_RETRIEVAL_K: Final[int] = 3

CASUAL_REPLY_TEXT: Final[str] = (
    "Olá! Sou o assistente clínico educacional de saúde da mulher. "
    "Posso ajudar com dúvidas sobre protocolos institucionais (oncologia mamária e SOP) "
    "ou consultar dados minimizados de prontuário por código de paciente (ex.: PAC-001)."
)


def resolve_prompt_target(engine: AnswerEnginePort) -> PromptTarget:
    """Resolve o alvo de prompt compatível com o `ModelCandidate` do motor."""
    candidate = engine.candidate
    if candidate.kind == "finetuned":
        return "local"
    if candidate.retrieval_backend == "file_search":
        return "gemini_fs"
    return "gemini_pgv"


def format_patient_snapshot(snapshot: PatientSnapshot) -> tuple[str, set[str]]:
    """
    Formata o `PatientSnapshot` minimizado (P-043) em bloco textual seguro e devolve
    o conjunto de identificadores de campos válidos para validação de citações (`CitationGuard`).
    """
    lines: list[str] = [
        f"patient_code: {snapshot.patient_code}",
        f"birth_year: {snapshot.birth_year}",
        f"sex: {snapshot.sex}",
    ]
    valid_fields: set[str] = {
        f"patient_record:{snapshot.patient_code}",
        "patient_code",
        "birth_year",
        "sex",
    }

    if snapshot.active_diagnoses:
        valid_fields.update({"active_diagnoses", "patient_record:active_diagnoses"})
        diag_items = [
            f"{d.icd10_code} - {sanitize_delimiters(d.description)} ({d.diagnosed_at.isoformat()})"
            for d in snapshot.active_diagnoses
        ]
        lines.append("active_diagnoses: " + "; ".join(diag_items))

    if snapshot.pending_exams:
        valid_fields.update({"pending_exams", "patient_record:pending_exams"})
        exam_items = [
            f"{sanitize_delimiters(e.exam_type)} [status={e.status.value}, requested={e.requested_at.isoformat()}"
            + (f", due={e.due_date.isoformat()}]" if e.due_date else "]")
            for e in snapshot.pending_exams
        ]
        lines.append("pending_exams: " + "; ".join(exam_items))

    if snapshot.recent_results:
        valid_fields.update({"recent_results", "patient_record:recent_results"})
        result_items = [
            f"{sanitize_delimiters(r.exam_type)} ({r.performed_at.isoformat()}): "
            f"{sanitize_delimiters(r.result_summary)}"
            + (f" [BI-RADS {r.birads_category}]" if r.birads_category is not None else "")
            + (" [CRÍTICO]" if r.is_critical else "")
            for r in snapshot.recent_results
        ]
        lines.append("recent_results: " + "; ".join(result_items))

    if snapshot.active_medications:
        valid_fields.update({"active_medications", "patient_record:active_medications"})
        med_items = [
            f"{sanitize_delimiters(m.drug_name)} {sanitize_delimiters(m.dosage)} "
            f"({sanitize_delimiters(m.frequency)})"
            for m in snapshot.active_medications
        ]
        lines.append("active_medications: " + "; ".join(med_items))

    if snapshot.risk_flags:
        valid_fields.update({"risk_flags", "patient_record:risk_flags"})
        lines.append("risk_flags: " + ", ".join(sanitize_delimiters(f) for f in snapshot.risk_flags))

    return "\n".join(lines), valid_fields


class ClinicalQAChain:
    """Cadeia clínica de perguntas e respostas com RAG, prontuário minimizado e guardrails."""

    def __init__(
        self,
        *,
        engine: AnswerEnginePort,
        retriever: ProtocolRetrieverPort | None = None,
        records: PatientRecordsPort | None = None,
        output_guard: OutputGuardPort | None = None,
        prompt_composer: PromptComposer | None = None,
        intent_router: IntentRouter | None = None,
        token_budget: TokenBudget | None = None,
        top_k: int = DEFAULT_RETRIEVAL_K,
    ) -> None:
        self._engine = engine
        self._retriever = retriever
        self._records = records
        from app.assistant.prompts.composer import CANARY_TOKEN

        self._output_guard: OutputGuardPort = output_guard or OutputGuard(
            canary_token=CANARY_TOKEN
        )
        self._prompt_composer = prompt_composer or PromptComposer()
        self._intent_router = intent_router or IntentRouter()
        self._token_budget = token_budget or TokenBudget()
        self._top_k = top_k
        self._last_generation_result: GenerationResult | None = None

    @property
    def model_id(self) -> str:
        """Identificador do candidato configurado no motor ativo."""
        return self._engine.candidate.candidate_id

    @property
    def last_generation_result(self) -> GenerationResult | None:
        """Último `GenerationResult` retornado pelo motor (usado para telemetria no serviço)."""
        return self._last_generation_result

    def _build_casual_answer(self) -> AssistantAnswer:
        return AssistantAnswer(
            answer=CASUAL_REPLY_TEXT,
            citations=[],
            patient_data_used=[],
            confidence=1.0,
            requires_human_validation=False,
            guardrail_flags=[],
            model=self._engine.candidate.candidate_id,
            intent=AnswerIntent.casual,
            refusal_reason=None,
            prompt_version=PROMPT_VERSION,
            educational_notice=EDUCATIONAL_NOTICE,
        )

    def _build_no_source_answer(
        self,
        *,
        intent: AnswerIntent,
        prompt_version: str,
        snapshot_fields: set[str] | None = None,
    ) -> AssistantAnswer:
        empty_draft = DraftAnswer(
            answer="",
            citations=[],
            patient_data_used=[],
            intent=intent,
            requires_human_validation=intent == AnswerIntent.care_suggestion,
        )
        return self._output_guard.review(
            empty_draft,
            context={
                "model": self._engine.candidate.candidate_id,
                "retrieved_ids": (),
                "snapshot_fields": snapshot_fields,
                "prompt_version": prompt_version,
            },
        )

    async def _generate_with_single_retry(
        self,
        request: GenerationRequest,
    ) -> GenerationResult | None:
        """Executa `engine.generate` com no máximo 1 retry em `InvalidOutputError`."""
        max_attempts = 1 + MAX_INVALID_OUTPUT_RETRIES
        for attempt in range(max_attempts):
            try:
                return await self._engine.generate(request)
            except InvalidOutputError:
                logger.warning(
                    "clinical_qa_invalid_output attempt=%d max_attempts=%d model=%s",
                    attempt + 1,
                    max_attempts,
                    self._engine.candidate.candidate_id,
                )
                if attempt + 1 >= max_attempts:
                    return None
        return None

    async def ainvoke(
        self,
        *,
        question: str,
        patient_code: str | None = None,
        history: Sequence[Mapping[str, str]] | None = None,
        intent: AnswerIntent | None = None,
        top_k: int | None = None,
    ) -> AssistantAnswer:
        """
        Executa a cadeia clínica completa e retorna `AssistantAnswer` sempre revisado pelo
        `OutputGuard` com `EDUCATIONAL_NOTICE`.
        """
        self._last_generation_result = None
        resolved_intent = intent or self._intent_router.classify(
            question,
            has_patient_code=bool(patient_code),
        )

        # 1. Curto-circuito casual: não aciona retriever, prontuário nem LLM.
        if resolved_intent == AnswerIntent.casual and not patient_code:
            return self._build_casual_answer()

        target = resolve_prompt_target(self._engine)
        composed = self._prompt_composer.compose(resolved_intent, target=target)

        # 2. Prontuário minimizado (quando `patient_code` informado).
        snapshot: PatientSnapshot | None = None
        patient_context = ""
        snapshot_fields: set[str] | None = None
        if patient_code and self._records is not None:
            snapshot = self._records.get_snapshot(patient_code)
            raw_patient_ctx, snapshot_fields = format_patient_snapshot(snapshot)
            patient_context = wrap_untrusted("patient_context", raw_patient_ctx)

        # 3. Recuperação de protocolos clínicos (quando o motor exige pré-recuperação).
        chunks: list[RetrievedChunk] = []
        if self._engine.needs_pre_retrieval and self._retriever is not None:
            effective_k = top_k if top_k is not None else self._top_k
            retrieval = self._retriever.retrieve_with_stats(question, k=effective_k)
            chunks = list(retrieval.chunks)

        # 4. Sem evidência recuperada e sem prontuário -> fallback determinístico P-041.
        if self._engine.needs_pre_retrieval and not chunks and snapshot is None:
            return self._build_no_source_answer(
                intent=resolved_intent,
                prompt_version=composed.prompt_version,
                snapshot_fields=snapshot_fields,
            )

        # 5. Orçamento de tokens (corta histórico antigo -> chunks de menor score -> nunca system/question).
        budget_result = self._token_budget.apply(
            system_prompt=composed.system_prompt,
            question=question,
            history=history or (),
            chunks=chunks,
        )
        protocol_context = format_protocol_context(budget_result.chunks)

        request = GenerationRequest(
            question=budget_result.question,
            system_prompt=budget_result.system_prompt,
            protocol_context=protocol_context,
            patient_context=patient_context,
            history=budget_result.history,
            intent=resolved_intent,
            patient_code=patient_code,
            has_patient_context=snapshot is not None,
            max_output_tokens=self._engine.candidate.max_output_tokens,
            retrieved_chunks=budget_result.chunks,
        )

        # 6. Chamada ao motor de resposta com no máximo 1 retry em InvalidOutputError.
        result = await self._generate_with_single_retry(request)
        if result is None:
            return self._build_no_source_answer(
                intent=resolved_intent,
                prompt_version=composed.prompt_version,
                snapshot_fields=snapshot_fields,
            )

        self._last_generation_result = result

        # 7. Validação de `finish_reason` do provedor.
        provider_refusal = handle_provider_finish_reason(
            result.usage.finish_reason,
            model=result.model_id,
            prompt_version=composed.prompt_version,
        )
        if provider_refusal is not None:
            return provider_refusal

        # 8. Revisão final pelo OutputGuard (citações, anti-prescrição, PII, notice).
        draft = result.draft
        if resolved_intent == AnswerIntent.care_suggestion and not draft.requires_human_validation:
            draft = draft.model_copy(update={"requires_human_validation": True})

        retrieved_ids = {chunk.chunk_id for chunk in budget_result.chunks}
        retrieved_ids.update(chunk.chunk_id for chunk in result.evidence)

        return self._output_guard.review(
            draft,
            context={
                "model": result.model_id,
                "retrieved_ids": retrieved_ids,
                "snapshot_fields": snapshot_fields,
                "prompt_version": composed.prompt_version,
            },
        )
