"""
==================================================================================================
MÓDULO: app/services/assistant_service.py — Serviço Orquestrador do Assistente Médico (F7 7.6)
==================================================================================================
Objetivo:
    Orquestrar o fluxo fim a fim de perguntas ao assistente médico:
      1. Auditoria sanitizada de recebimento (`QUESTION_RECEIVED`, sem texto bruto — P-044);
      2. Validação determinística de entrada (`InputGuard` -> bloqueio audita `GUARDRAIL_BLOCK`);
      3. Cache exato em memória SOMENTE para perguntas sem `patient_code` (preservando
         `EDUCATIONAL_NOTICE` incondicionalmente);
      4. Histórico curto por `session_id` (armazena apenas pergunta mascarada via `mask_text` e
         resposta final pós-guard, nunca trechos RAG, respeitando `max_history_tokens`);
      5. Execução de `ClinicalQAChain` + revisão `OutputGuard` + auditoria final (`LLM_CALL` e
         `GUARDRAIL_REWRITE` quando aplicável).
==================================================================================================
"""

from __future__ import annotations

import hashlib
import time
from typing import Final

from app.assistant.audit.logger import AuditLogger
from app.assistant.audit.pii_masker import mask_text
from app.assistant.chains.clinical_qa_chain import ClinicalQAChain
from app.assistant.chains.token_budget import MAX_HISTORY_TOKENS, TokenBudget
from app.assistant.errors import AssistantDomainError
from app.assistant.guardrails.citation_guard import NO_SOURCE_FALLBACK_FLAG
from app.assistant.guardrails.input_guard import InputGuard
from app.assistant.guardrails.output_guard import (
    DIAGNOSIS_REWRITTEN_FLAG,
    PRESCRIPTION_REWRITTEN_FLAG,
    OutputGuard,
)
from app.assistant.guardrails.refusals import EDUCATIONAL_NOTICE
from app.assistant.ports import InputGuardPort, OutputGuardPort
from app.assistant.schemas.answer import AnswerIntent, AssistantAnswer
from app.assistant.schemas.audit import AuditEventType
from app.assistant.schemas.llm import AskCommand

DEFAULT_CACHE_MAX_ENTRIES: Final[int] = 256
_REWRITE_FLAGS: Final[frozenset[str]] = frozenset(
    {PRESCRIPTION_REWRITTEN_FLAG, DIAGNOSIS_REWRITTEN_FLAG}
)


def _question_hash_prefix(question: str) -> str:
    return hashlib.sha256(question.encode("utf-8")).hexdigest()[:12]


class AssistantService:
    """Serviço de aplicação que encapsula guardrails, cadeia clínica, cache, histórico e auditoria."""

    def __init__(
        self,
        *,
        qa_chain: ClinicalQAChain,
        input_guard: InputGuardPort | None = None,
        output_guard: OutputGuardPort | None = None,
        audit_logger: AuditLogger | None = None,
        max_history_tokens: int = MAX_HISTORY_TOKENS,
        cache_max_entries: int = DEFAULT_CACHE_MAX_ENTRIES,
    ) -> None:
        self._qa_chain = qa_chain
        self._input_guard: InputGuardPort = input_guard or InputGuard()
        self._output_guard: OutputGuardPort = output_guard or OutputGuard()
        self._audit_logger = audit_logger or AuditLogger()
        self._max_history_tokens = max_history_tokens
        self._history_budget = TokenBudget(max_history_tokens=max_history_tokens)
        self._cache_max_entries = max(1, cache_max_entries)
        self._cache: dict[tuple[str, str], AssistantAnswer] = {}
        self._sessions: dict[str, list[dict[str, str]]] = {}

    def _cache_key(self, question: str) -> tuple[str, str]:
        normalized_q = " ".join(question.strip().lower().split())
        return (self._qa_chain.model_id, normalized_q)

    def _get_session_history(self, session_id: str) -> list[dict[str, str]]:
        raw_history = self._sessions.get(session_id, [])
        if not raw_history:
            return []
        trimmed = self._history_budget.apply(
            system_prompt="",
            question="",
            history=raw_history,
            chunks=(),
        )
        return trimmed.history

    def _append_session_history(
        self,
        session_id: str,
        *,
        raw_question: str,
        post_guard_answer: str,
    ) -> None:
        masked_question = mask_text(raw_question).strip()
        clean_answer = post_guard_answer.strip()
        if not masked_question or not clean_answer:
            return

        current = list(self._sessions.get(session_id, []))
        current.append({"role": "user", "content": masked_question})
        current.append({"role": "assistant", "content": clean_answer})

        trimmed = self._history_budget.apply(
            system_prompt="",
            question="",
            history=current,
            chunks=(),
        )
        self._sessions[session_id] = trimmed.history

    def _store_cache(self, key: tuple[str, str], answer: AssistantAnswer) -> None:
        if len(self._cache) >= self._cache_max_entries and key not in self._cache:
            oldest_key = next(iter(self._cache))
            self._cache.pop(oldest_key, None)
        self._cache[key] = answer

    def _is_cacheable(self, cmd: AskCommand, answer: AssistantAnswer) -> bool:
        from app.core.pii_patterns import PATIENT_CODE_PATTERN

        if cmd.patient_code is not None:
            return False
        if answer.patient_data_used:
            return False
        if PATIENT_CODE_PATTERN.search(cmd.question):
            return False
        if answer.intent == AnswerIntent.refusal:
            return False
        if NO_SOURCE_FALLBACK_FLAG in answer.guardrail_flags:
            return False
        return True

    async def ask(self, cmd: AskCommand) -> AssistantAnswer:
        """
        Processa um `AskCommand` completo seguindo a ordem obrigatória:
        `InputGuard` -> (cache sem `patient_code`) -> `ClinicalQAChain` -> `OutputGuard` -> `AuditLogger`.
        """
        started_at = time.perf_counter()

        self._audit_logger.record(
            AuditEventType.QUESTION_RECEIVED,
            actor_id=cmd.actor_id,
            actor_role=cmd.actor_role,
            patient_code=cmd.patient_code,
            payload={
                "question_length": len(cmd.question),
                "question_hash_prefix": _question_hash_prefix(cmd.question),
            },
        )

        # 1. InputGuard determinístico (bloqueios são auditados e propagados).
        try:
            self._input_guard.check(cmd.question)
        except AssistantDomainError as exc:
            elapsed_ms = (time.perf_counter() - started_at) * 1000.0
            self._audit_logger.record(
                AuditEventType.GUARDRAIL_BLOCK,
                actor_id=cmd.actor_id,
                actor_role=cmd.actor_role,
                patient_code=cmd.patient_code,
                latency_ms=elapsed_ms,
                payload={
                    "error_code": exc.code,
                    "http_status": exc.http_status,
                    "question_length": len(cmd.question),
                },
            )
            raise

        # 2. Cache exato SOMENTE quando não há `patient_code`.
        cache_key = self._cache_key(cmd.question) if cmd.patient_code is None else None
        if cache_key is not None and cache_key in self._cache:
            cached = self._cache[cache_key]
            if cached.educational_notice != EDUCATIONAL_NOTICE:
                cached = cached.model_copy(update={"educational_notice": EDUCATIONAL_NOTICE})

            self._append_session_history(
                cmd.session_id,
                raw_question=cmd.question,
                post_guard_answer=cached.answer,
            )
            elapsed_ms = (time.perf_counter() - started_at) * 1000.0
            self._audit_logger.record(
                AuditEventType.LLM_CALL,
                actor_id=cmd.actor_id,
                actor_role=cmd.actor_role,
                model=cached.model,
                latency_ms=elapsed_ms,
                payload={
                    "intent": cached.intent.value,
                    "guardrail_flags": list(cached.guardrail_flags),
                    "answer_length": len(cached.answer),
                    "requires_human_validation": cached.requires_human_validation,
                    "prompt_version": cached.prompt_version,
                },
            )
            return cached

        # 3. Histórico curto da sessão (respeitando `max_history_tokens`).
        session_history = self._get_session_history(cmd.session_id)

        # 4. Execução da cadeia clínica (inclui `OutputGuard`).
        answer = await self._qa_chain.ainvoke(
            question=cmd.question,
            patient_code=cmd.patient_code,
            history=session_history,
        )

        # Garantia defensiva final de `EDUCATIONAL_NOTICE`.
        if answer.educational_notice != EDUCATIONAL_NOTICE:
            answer = answer.model_copy(update={"educational_notice": EDUCATIONAL_NOTICE})

        # 5. Armazenamento em cache (somente sem `patient_code` e resposta válida).
        if cache_key is not None and self._is_cacheable(cmd, answer):
            self._store_cache(cache_key, answer)

        # 6. Atualização do histórico da sessão (pergunta mascarada + resposta pós-guard).
        self._append_session_history(
            cmd.session_id,
            raw_question=cmd.question,
            post_guard_answer=answer.answer,
        )

        # 7. Auditoria pós-geração (sem conteúdo bruto).
        elapsed_ms = (time.perf_counter() - started_at) * 1000.0
        gen_result = self._qa_chain.last_generation_result

        if any(flag in _REWRITE_FLAGS for flag in answer.guardrail_flags):
            self._audit_logger.record(
                AuditEventType.GUARDRAIL_REWRITE,
                actor_id=cmd.actor_id,
                actor_role=cmd.actor_role,
                patient_code=cmd.patient_code,
                model=answer.model,
                latency_ms=elapsed_ms,
                payload={
                    "guardrail_flags": list(answer.guardrail_flags),
                    "requires_human_validation": answer.requires_human_validation,
                },
            )

        llm_payload: dict[str, object] = {
            "intent": answer.intent.value,
            "guardrail_flags": list(answer.guardrail_flags),
            "answer_length": len(answer.answer),
            "requires_human_validation": answer.requires_human_validation,
            "prompt_version": answer.prompt_version,
        }
        if answer.refusal_reason is not None:
            llm_payload["refusal_reason"] = answer.refusal_reason.value
        if gen_result is not None:
            llm_payload.update(
                {
                    "model_version": gen_result.model_version,
                    "input_tokens": gen_result.usage.input_tokens,
                    "output_tokens": gen_result.usage.output_tokens,
                    "thinking_tokens": gen_result.usage.thinking_tokens,
                    "cached_input_tokens": gen_result.usage.cached_input_tokens,
                    "estimated_cost_usd": gen_result.usage.estimated_cost_usd,
                    "finish_reason": gen_result.usage.finish_reason,
                    "fallback_used": gen_result.fallback_used,
                    "fallback_reason": gen_result.fallback_reason,
                }
            )

        self._audit_logger.record(
            AuditEventType.LLM_CALL,
            actor_id=cmd.actor_id,
            actor_role=cmd.actor_role,
            patient_code=cmd.patient_code,
            model=answer.model,
            latency_ms=elapsed_ms,
            payload=llm_payload,
        )

        return answer
