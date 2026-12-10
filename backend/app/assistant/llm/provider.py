"""
==================================================================================================
MÓDULO: app/assistant/llm/provider.py — Motores de Resposta e Provedor de LLM (Fase F7)
==================================================================================================
Objetivo:
    Implementar `AnswerEnginePort` e `ChatModelProviderPort`:
      - `LocalLlamaEngine`: cliente HTTP OpenAI-compatible (lazy `httpx.AsyncClient`) para o
        modelo fine-tuned servido localmente (`healthai-llm` / llama-server);
      - `GeminiPgvectorEngine`: cliente SDK Google GenAI (import lazy) com `PaidTierGuard` e
        cálculo determinístico de custo via `estimate_cost_usd`;
      - `AnswerEngineProvider`: resolve o candidato ativo via `ActiveModelResolver`, fabrica os
        motores sob demanda sem abrir conexões no `__init__`, verifica disponibilidade sem acordar
        serviço frio nem chamar API externa, e registra `last_model_used`.
==================================================================================================
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from app.assistant.errors import (
    AssistantUnavailableError,
    GenerationTimeoutError,
    InvalidOutputError,
    ModelLoadingError,
    ProviderError,
    ProviderTruncatedError,
)
from app.assistant.llm.active_model import ActiveModelResolver
from app.assistant.llm.contingency import CircuitBreaker
from app.assistant.llm.paid_tier import PaidTierGuard
from app.assistant.llm.pricing import estimate_cost_usd
from app.assistant.ports import AnswerEnginePort
from app.assistant.schemas.answer import AnswerIntent, DraftAnswer
from app.assistant.schemas.llm import (
    GenerationRequest,
    GenerationResult,
    ModelCandidate,
    UsageRecord,
)


def _compose_user_prompt(request: GenerationRequest) -> str:
    """Monta a mensagem do usuário combinando contexto de protocolos, paciente e pergunta."""
    sections: list[str] = []
    if request.protocol_context.strip():
        sections.append(f"[PROTOCOLOS]\n{request.protocol_context.strip()}")
    if request.patient_context.strip():
        sections.append(f"[CONTEXTO_PACIENTE]\n{request.patient_context.strip()}")
    sections.append(f"[PERGUNTA]\n{request.question.strip()}")
    return "\n\n".join(sections)


def _parse_draft_answer(raw_text: str, intent: AnswerIntent) -> DraftAnswer:
    """Faz parse estruturado de JSON para `DraftAnswer` ou encapsula texto simples seguro."""
    cleaned = raw_text.strip()
    if not cleaned:
        raise InvalidOutputError()

    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            cleaned = "\n".join(lines[1:-1]).strip()

    if cleaned.startswith("{") and cleaned.endswith("}"):
        try:
            payload = json.loads(cleaned)
            if isinstance(payload, dict) and "answer" in payload:
                payload.setdefault("intent", intent.value)
                return DraftAnswer.model_validate(payload)
        except Exception:
            pass

    return DraftAnswer(answer=cleaned, intent=intent)


class LocalLlamaEngine:
    """Motor de resposta para modelos fine-tuned servidos via HTTP OpenAI-compatible (lazy)."""

    def __init__(
        self,
        *,
        candidate: ModelCandidate,
        base_url: str = "",
        api_key: str | None = None,
        http_client: Any | None = None,
    ) -> None:
        self._candidate = candidate
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._http_client = http_client

    @property
    def candidate(self) -> ModelCandidate:
        return self._candidate

    @property
    def needs_pre_retrieval(self) -> bool:
        return self._candidate.retrieval_backend == "pgvector"

    def _build_messages(self, request: GenerationRequest) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = [{"role": "system", "content": request.system_prompt}]
        for item in request.history:
            role = item.get("role")
            content = item.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": _compose_user_prompt(request)})
        return messages

    async def generate(self, request: GenerationRequest) -> GenerationResult:
        """Executa POST `/v1/chat/completions` com import/cliente HTTP estritamente lazy."""
        if not self._base_url and self._http_client is None:
            raise AssistantUnavailableError("URL do servidor de inferência local não configurada.")

        started = time.perf_counter()
        payload = {
            "model": self._candidate.serving_ref,
            "messages": self._build_messages(request),
            "max_tokens": min(request.max_output_tokens, self._candidate.max_output_tokens),
            "temperature": 0.1,
        }
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        url = f"{self._base_url}/v1/chat/completions"

        try:
            if self._http_client is not None:
                response = await self._http_client.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=request.timeout_s,
                )
            else:
                import httpx

                async with httpx.AsyncClient(timeout=request.timeout_s) as client:
                    response = await client.post(url, json=payload, headers=headers)
        except TimeoutError as exc:
            raise GenerationTimeoutError() from exc
        except Exception as exc:
            exc_name = type(exc).__name__.lower()
            if "timeout" in exc_name:
                raise GenerationTimeoutError() from exc
            raise ProviderError() from exc

        status_code = getattr(response, "status_code", 500)
        if status_code == 503:
            retry_after = 30
            raw_headers = getattr(response, "headers", {}) or {}
            if "retry-after" in {k.lower(): v for k, v in raw_headers.items()}:
                for key, value in raw_headers.items():
                    if key.lower() == "retry-after" and str(value).isdigit():
                        retry_after = int(value)
            raise ModelLoadingError(retry_after_s=retry_after)
        if status_code == 504:
            raise GenerationTimeoutError()
        if status_code >= 400:
            raise ProviderError()

        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError()

        first_choice = choices[0]
        finish_reason = str(first_choice.get("finish_reason") or "STOP").upper()
        if finish_reason == "LENGTH":
            raise ProviderTruncatedError()

        message = first_choice.get("message") or {}
        content = str(message.get("content") or "")
        draft = _parse_draft_answer(content, request.intent)

        raw_usage = data.get("usage") or {}
        input_tokens = max(0, int(raw_usage.get("prompt_tokens", 0) or 0))
        output_tokens = max(0, int(raw_usage.get("completion_tokens", 0) or 0))
        usage = UsageRecord(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=0.0,
            finish_reason="STOP" if finish_reason in ("STOP", "EOS") else finish_reason,
        )
        latency_ms = max(0.0, (time.perf_counter() - started) * 1000.0)

        return GenerationResult(
            draft=draft,
            model_id=self._candidate.candidate_id,
            model_version=self._candidate.serving_ref,
            usage=usage,
            evidence=list(request.retrieved_chunks),
            latency_ms=latency_ms,
        )


class GeminiPgvectorEngine:
    """Motor de resposta Gemini API (contingência / explicit admin) com import SDK lazy."""

    def __init__(
        self,
        *,
        candidate: ModelCandidate,
        api_key: str | None = None,
        client: Any | None = None,
        paid_tier_guard: PaidTierGuard | None = None,
    ) -> None:
        self._candidate = candidate
        self._api_key = api_key
        self._client = client
        self._paid_tier_guard = paid_tier_guard

    @property
    def candidate(self) -> ModelCandidate:
        return self._candidate

    @property
    def needs_pre_retrieval(self) -> bool:
        return self._candidate.retrieval_backend == "pgvector"

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key:
            raise AssistantUnavailableError("Chave da API externa não configurada.")
        from google import genai

        self._client = genai.Client(api_key=self._api_key)
        return self._client

    async def generate(self, request: GenerationRequest) -> GenerationResult:
        """Executa geração no SDK Google GenAI de forma lazy, com guarda de tier pago e custo."""
        if self._candidate.requires_paid_tier:
            if self._paid_tier_guard is None:
                raise AssistantUnavailableError("Verificação de tier pago não configurada.")
            self._paid_tier_guard.assert_paid()

        if request.has_patient_context or request.patient_context.strip():
            from app.assistant.llm.data_guard import validate_external_patient_context

            validate_external_patient_context(
                data_mode="synthetic",
                patient_code=request.patient_code,
                patient_context=request.patient_context,
            )

        client = self._get_client()
        started = time.perf_counter()
        user_prompt = _compose_user_prompt(request)
        max_tokens = min(request.max_output_tokens, self._candidate.max_output_tokens)

        def _invoke() -> Any:
            config = {
                "system_instruction": request.system_prompt,
                "max_output_tokens": max_tokens,
            }
            return client.models.generate_content(
                model=self._candidate.serving_ref,
                contents=user_prompt,
                config=config,
            )

        try:
            response = await asyncio.wait_for(
                asyncio.to_thread(_invoke),
                timeout=request.timeout_s,
            )
        except TimeoutError as exc:
            raise GenerationTimeoutError() from exc
        except Exception as exc:
            exc_name = type(exc).__name__.lower()
            if "timeout" in exc_name:
                raise GenerationTimeoutError() from exc
            raise ProviderError() from exc

        text = str(getattr(response, "text", "") or "")
        finish_reason = "STOP"
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            raw_finish = getattr(candidates[0], "finish_reason", None)
            if raw_finish is not None:
                finish_reason = str(raw_finish).split(".")[-1].upper()

        if finish_reason == "MAX_TOKENS":
            raise ProviderTruncatedError()

        draft = _parse_draft_answer(text, request.intent)

        usage_meta = getattr(response, "usage_metadata", None)
        input_tokens = max(0, int(getattr(usage_meta, "prompt_token_count", 0) or 0))
        output_tokens = max(0, int(getattr(usage_meta, "candidates_token_count", 0) or 0))
        thinking_tokens = max(0, int(getattr(usage_meta, "thoughts_token_count", 0) or 0))
        cached_tokens = max(0, int(getattr(usage_meta, "cached_content_token_count", 0) or 0))

        cost_usd = estimate_cost_usd(
            self._candidate.candidate_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thinking_tokens=thinking_tokens,
            cached_input_tokens=cached_tokens,
        )
        usage = UsageRecord(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thinking_tokens=thinking_tokens,
            cached_input_tokens=cached_tokens,
            estimated_cost_usd=cost_usd,
            finish_reason=finish_reason,
        )
        latency_ms = max(0.0, (time.perf_counter() - started) * 1000.0)

        return GenerationResult(
            draft=draft,
            model_id=self._candidate.candidate_id,
            model_version=self._candidate.serving_ref,
            usage=usage,
            evidence=list(request.retrieved_chunks),
            latency_ms=latency_ms,
        )


class AnswerEngineProvider:
    """
    Implementação concreta de `ChatModelProviderPort`: resolve o candidato ativo, instancia
    motores lazy sob demanda e expõe disponibilidade sem acordar serviço frio nem chamar API.
    """

    def __init__(
        self,
        *,
        resolver: ActiveModelResolver,
        local_base_url: str = "",
        local_api_key: str | None = None,
        gemini_api_key: str | None = None,
        paid_tier_guard: PaidTierGuard | None = None,
        local_circuit: CircuitBreaker | None = None,
        external_circuit: CircuitBreaker | None = None,
        engines: dict[str, AnswerEnginePort] | None = None,
    ) -> None:
        self._resolver = resolver
        self._local_base_url = local_base_url
        self._local_api_key = local_api_key
        self._gemini_api_key = gemini_api_key
        self._paid_tier_guard = paid_tier_guard
        self._local_circuit = local_circuit
        self._external_circuit = external_circuit
        self._engines: dict[str, AnswerEnginePort] = dict(engines or {})
        self._last_model_used: str | None = None

    def resolve_active(self) -> ModelCandidate:
        """Resolve o candidato ativo via `ActiveModelResolver`."""
        return self._resolver.resolve()

    def get_engine(self, candidate: ModelCandidate | None = None) -> AnswerEnginePort:
        """Retorna (ou cria de forma lazy) o `AnswerEnginePort` para o candidato escolhido."""
        target = candidate or self.resolve_active()
        existing = self._engines.get(target.candidate_id)
        if existing is not None:
            self._last_model_used = target.candidate_id
            return existing

        engine: AnswerEnginePort
        if target.kind == "finetuned":
            engine = LocalLlamaEngine(
                candidate=target,
                base_url=self._local_base_url,
                api_key=self._local_api_key,
            )
        else:
            engine = GeminiPgvectorEngine(
                candidate=target,
                api_key=self._gemini_api_key,
                paid_tier_guard=self._paid_tier_guard,
            )

        self._engines[target.candidate_id] = engine
        self._last_model_used = target.candidate_id
        return engine

    def is_available(self, candidate: ModelCandidate) -> bool:
        """
        Verifica disponibilidade local de configuração/circuito sem acordar serviço frio nem
        efetuar chamadas externas de rede.
        """
        if not candidate.is_eligible:
            return False

        if candidate.candidate_id in self._engines:
            return True

        if candidate.kind == "finetuned":
            if self._local_circuit is not None and self._local_circuit.state == "open":
                return False
            return bool(self._local_base_url.strip())

        if self._external_circuit is not None and self._external_circuit.state == "open":
            return False
        return bool(self._gemini_api_key and self._gemini_api_key.strip())

    def mark_model_used(self, model_id: str) -> None:
        """Atualiza o identificador do último modelo efetivamente utilizado."""
        self._last_model_used = model_id

    def last_model_used(self) -> str | None:
        """Retorna o identificador do último modelo utilizado (P-048)."""
        return self._last_model_used
