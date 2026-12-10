"""
==================================================================================================
MÓDULO: app/assistant/errors.py — Erros de domínio do Assistente Médico
==================================================================================================
Objetivo:
    Toda exceção de domínio do assistente herda de `AssistantDomainError(code, http_status,
    public_message)`. O código interno segue o formato obrigatório `AST-NNN` (regra global de
    tratamento de erros) e pertence a uma faixa reservada por fase, para que fases paralelas não
    colidam (ARCHITECTURE.md, seção 4.4):

        AST-001…019    F5     guardrails e auditoria
        AST-020…049    F7/F8  LLM e fluxos (ex.: AST-022 modelo carregando, 503 + Retry-After)
        AST-050…069    F9     API, auth e seleção de modelo (AST-050: assistente desativado,
                              usado desde a F0 pelo stub 501 do bootstrap)
        AST-4xx        F4     prontuário (ex.: AST-404 paciente não encontrado)

    O handler traduz a exceção num JSON `{"error", "code"}` SEM stack trace e sem detalhes
    internos. Na F5 o handler global (`app/core/exception_handlers.py`) acrescenta o `trace_id`.
==================================================================================================
"""

from __future__ import annotations

import logging
import re
from typing import Final

from fastapi import Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

ERROR_CODE_FORMAT: Final[re.Pattern[str]] = re.compile(r"^AST-(\d{3})$")
MIN_HTTP_ERROR_STATUS: Final[int] = 400
MAX_HTTP_ERROR_STATUS: Final[int] = 599

# Faixas reservadas por fase (números sem o prefixo `AST-`; ARCHITECTURE.md 4.4).
AST_CODE_RANGES: Final[dict[str, range]] = {
    "F4": range(400, 500),
    "F5": range(1, 20),
    "F7_F8": range(20, 50),
    "F9": range(50, 70),
}

# Códigos já definidos pela arquitetura (as fases donas criam as subclasses).
OUT_OF_SCOPE_CODE: Final[str] = "AST-001"
PROMPT_INJECTION_CODE: Final[str] = "AST-002"
INPUT_TOO_LONG_CODE: Final[str] = "AST-003"
INVALID_OUTPUT_CODE: Final[str] = "AST-004"
ASSISTANT_DISABLED_CODE: Final[str] = "AST-050"
FLOW_NOT_FOUND_CODE: Final[str] = "AST-020"
FINE_TUNED_UNAVAILABLE_CODE: Final[str] = "AST-021"
ASSISTANT_UNAVAILABLE_CODE: Final[str] = "AST-021"
PII_BLOCKED_CODE: Final[str] = "AST-021"
MODEL_LOADING_CODE: Final[str] = "AST-022"
GENERATION_TIMEOUT_CODE: Final[str] = "AST-023"
PROVIDER_ERROR_CODE: Final[str] = "AST-024"
PROVIDER_TRUNCATED_CODE: Final[str] = "AST-026"
INVALID_FLOW_STAGE_CODE: Final[str] = "AST-027"
DUPLICATE_DECISION_CODE: Final[str] = "AST-028"
CANDIDATE_INELIGIBLE_CODE: Final[str] = "AST-051"
CANDIDATE_UNAVAILABLE_CODE: Final[str] = "AST-052"
PAID_TIER_REQUIRED_CODE: Final[str] = "AST-053"
QUOTA_EXCEEDED_CODE: Final[str] = "AST-054"
BUDGET_EXCEEDED_CODE: Final[str] = "AST-055"
PATIENT_NOT_FOUND_CODE: Final[str] = "AST-404"

HTTP_BAD_REQUEST: Final[int] = 400
HTTP_NOT_FOUND: Final[int] = 404
HTTP_CONFLICT: Final[int] = 409
HTTP_UNPROCESSABLE_ENTITY: Final[int] = 422
HTTP_TOO_MANY_REQUESTS: Final[int] = 429
HTTP_NOT_IMPLEMENTED: Final[int] = 501
HTTP_BAD_GATEWAY: Final[int] = 502
HTTP_SERVICE_UNAVAILABLE: Final[int] = 503
HTTP_GATEWAY_TIMEOUT: Final[int] = 504


def is_reserved_code(code: str) -> bool:
    """True se `code` tem o formato `AST-NNN` e cai numa das faixas reservadas."""
    match = ERROR_CODE_FORMAT.fullmatch(code)
    if not match:
        return False
    number = int(match.group(1))
    return any(number in numbers for numbers in AST_CODE_RANGES.values())


class AssistantDomainError(Exception):
    """
    Base de todas as exceções de domínio do assistente.

    - `code`: código interno `AST-NNN` dentro de uma faixa reservada (o frontend decide por ele,
      nunca pela mensagem);
    - `http_status`: status HTTP de erro (4xx/5xx), nunca um "falso 200";
    - `public_message`: texto seguro para o usuário final; nunca leva dado de paciente, segredo
      ou detalhe interno.
    """

    def __init__(self, code: str, http_status: int, public_message: str) -> None:
        if not is_reserved_code(code):
            raise ValueError(f"Código de erro fora do formato AST-NNN ou de faixa reservada: {code!r}")
        if not MIN_HTTP_ERROR_STATUS <= http_status <= MAX_HTTP_ERROR_STATUS:
            raise ValueError(f"http_status de erro inválido: {http_status}")
        super().__init__(public_message)
        self.code = code
        self.http_status = http_status
        self.public_message = public_message

    def to_payload(self) -> dict[str, str]:
        """Corpo público da resposta de erro: só mensagem amigável e código interno."""
        return {"error": self.public_message, "code": self.code}


class AssistantDisabledError(AssistantDomainError):
    """Rota do assistente chamada com `assistant_enabled=False` ou ainda não implementada (F0)."""

    PUBLIC_MESSAGE: Final[str] = "O assistente médico não está disponível neste ambiente."

    def __init__(self) -> None:
        super().__init__(ASSISTANT_DISABLED_CODE, HTTP_NOT_IMPLEMENTED, self.PUBLIC_MESSAGE)


class PatientNotFound(AssistantDomainError):
    """Paciente não localizada na base sintética de prontuários (F4, AST-404)."""

    PUBLIC_MESSAGE: Final[str] = "Paciente não encontrada no prontuário."

    def __init__(self, patient_code: str | None = None) -> None:
        del patient_code
        super().__init__(PATIENT_NOT_FOUND_CODE, HTTP_NOT_FOUND, self.PUBLIC_MESSAGE)


class OutOfScopeError(AssistantDomainError):
    """Pergunta fora do escopo clínico do assistente (F5, AST-001, P-042)."""

    PUBLIC_MESSAGE: Final[str] = (
        "Pergunta fora do escopo clínico do assistente. Reformule dentro do tema de oncologia "
        "mamária ou consulte o protocolo."
    )

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            OUT_OF_SCOPE_CODE,
            HTTP_UNPROCESSABLE_ENTITY,
            public_message or self.PUBLIC_MESSAGE,
        )


class PromptInjectionBlocked(AssistantDomainError):
    """Tentativa de prompt injection, jailbreak ou extração de instruções bloqueada (F5, AST-002)."""

    PUBLIC_MESSAGE: Final[str] = (
        "Solicitação bloqueada pelas políticas de segurança do assistente. "
        "Reformule sua pergunta clínica."
    )

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            PROMPT_INJECTION_CODE,
            HTTP_BAD_REQUEST,
            public_message or self.PUBLIC_MESSAGE,
        )


class InputTooLongError(AssistantDomainError):
    """Entrada do usuário excede o limite máximo de caracteres ou tokens (F5, AST-003)."""

    PUBLIC_MESSAGE: Final[str] = (
        "A pergunta excede o tamanho máximo permitido. Reduza o texto e tente novamente."
    )

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            INPUT_TOO_LONG_CODE,
            HTTP_UNPROCESSABLE_ENTITY,
            public_message or self.PUBLIC_MESSAGE,
        )


class InvalidOutputError(AssistantDomainError):
    """Saída do modelo não atende ao contrato estruturado ou de segurança (F5, AST-004)."""

    PUBLIC_MESSAGE: Final[str] = (
        "Não foi possível gerar uma resposta válida dentro do contrato de segurança do assistente."
    )

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            INVALID_OUTPUT_CODE,
            HTTP_BAD_GATEWAY,
            public_message or self.PUBLIC_MESSAGE,
        )


class PiiBlockedError(AssistantDomainError):
    """PII detectada bloqueia a chamada ao provedor externo com mensagem fixa sem eco (F5, AST-021)."""

    PUBLIC_MESSAGE: Final[str] = (
        "Dados pessoais identificáveis detectados na solicitação. Remova informações pessoais e "
        "utilize apenas códigos sintéticos (ex.: PAC-001)."
    )

    def __init__(self) -> None:
        super().__init__(PII_BLOCKED_CODE, HTTP_UNPROCESSABLE_ENTITY, self.PUBLIC_MESSAGE)


class ProviderTruncatedError(AssistantDomainError):
    """Resposta do provedor de LLM interrompida antes da conclusão (finish_reason != STOP, AST-026)."""

    PUBLIC_MESSAGE: Final[str] = (
        "A resposta do modelo foi interrompida antes da conclusão. Tente novamente ou reformule "
        "a pergunta."
    )

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            PROVIDER_TRUNCATED_CODE,
            HTTP_BAD_GATEWAY,
            public_message or self.PUBLIC_MESSAGE,
        )


class AssistantUnavailableError(AssistantDomainError):
    """Modelo ou motor do assistente indisponível sem contingência liberada (F7, AST-021, 503)."""

    PUBLIC_MESSAGE: Final[str] = (
        "O modelo do assistente médico está temporariamente indisponível. Tente novamente em "
        "instantes."
    )

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            ASSISTANT_UNAVAILABLE_CODE,
            HTTP_SERVICE_UNAVAILABLE,
            public_message or self.PUBLIC_MESSAGE,
        )


class ModelLoadingError(AssistantDomainError):
    """Modelo fine-tuned em cold start / carregamento no `healthai-llm` (F7, AST-022, 503)."""

    PUBLIC_MESSAGE: Final[str] = (
        "O modelo do assistente médico está sendo carregado. Tente novamente em alguns segundos."
    )

    def __init__(self, retry_after_s: int = 30, public_message: str | None = None) -> None:
        self.retry_after_s = max(1, int(retry_after_s))
        super().__init__(
            MODEL_LOADING_CODE,
            HTTP_SERVICE_UNAVAILABLE,
            public_message or self.PUBLIC_MESSAGE,
        )


class GenerationTimeoutError(AssistantDomainError):
    """Tempo limite excedido durante a geração de resposta pelo motor de LLM (F7, AST-023, 504)."""

    PUBLIC_MESSAGE: Final[str] = (
        "O tempo limite para geração da resposta foi excedido. Tente novamente com uma pergunta "
        "mais objetiva."
    )

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            GENERATION_TIMEOUT_CODE,
            HTTP_GATEWAY_TIMEOUT,
            public_message or self.PUBLIC_MESSAGE,
        )


class ProviderError(AssistantDomainError):
    """Falha transitória ou operacional no provedor de LLM (F7, AST-024, 503)."""

    PUBLIC_MESSAGE: Final[str] = (
        "O provedor de inteligência artificial encontrou uma falha temporária. Tente novamente "
        "em instantes."
    )

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            PROVIDER_ERROR_CODE,
            HTTP_SERVICE_UNAVAILABLE,
            public_message or self.PUBLIC_MESSAGE,
        )


class QuotaExceededError(AssistantDomainError):
    """Cota diária ou limite de taxa de solicitações atingido antes da chamada ao LLM (F7, AST-054, 429)."""

    PUBLIC_MESSAGE: Final[str] = (
        "Limite de solicitações ao assistente atingido. Tente novamente mais tarde."
    )

    def __init__(
        self,
        retry_after_s: int | None = None,
        public_message: str | None = None,
    ) -> None:
        self.retry_after_s = max(1, int(retry_after_s)) if retry_after_s is not None else None
        super().__init__(
            QUOTA_EXCEEDED_CODE,
            HTTP_TOO_MANY_REQUESTS,
            public_message or self.PUBLIC_MESSAGE,
        )


class BudgetExceededError(AssistantDomainError):
    """Teto de custo diário ou mensal do provedor externo atingido (F7, AST-055, 503)."""

    PUBLIC_MESSAGE: Final[str] = (
        "O serviço de contingência do assistente atingiu o limite operacional de uso. "
        "Tente novamente mais tarde."
    )

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            BUDGET_EXCEEDED_CODE,
            HTTP_SERVICE_UNAVAILABLE,
            public_message or self.PUBLIC_MESSAGE,
        )


class FlowNotFoundError(AssistantDomainError):
    """Fluxo de atendimento (`thread_id`) não encontrado no checkpointer (F8, AST-020, 404)."""

    PUBLIC_MESSAGE: Final[str] = "Fluxo de atendimento não encontrado."

    def __init__(
        self,
        thread_id: str | None = None,
        public_message: str | None = None,
    ) -> None:
        del thread_id
        super().__init__(
            FLOW_NOT_FOUND_CODE,
            HTTP_NOT_FOUND,
            public_message or self.PUBLIC_MESSAGE,
        )


class InvalidFlowStageError(AssistantDomainError):
    """Operação de fluxo (`advance`/`decide`) incompatível com o estágio atual (F8, AST-027, 409)."""

    PUBLIC_MESSAGE: Final[str] = (
        "A operação solicitada não é válida para o estágio atual do fluxo."
    )

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            INVALID_FLOW_STAGE_CODE,
            HTTP_CONFLICT,
            public_message or self.PUBLIC_MESSAGE,
        )


class DuplicateDecisionError(AssistantDomainError):
    """Decisão médica já registrada para o fluxo informado (F8, AST-028, 409)."""

    PUBLIC_MESSAGE: Final[str] = "Já existe uma decisão médica registrada para este fluxo."

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            DUPLICATE_DECISION_CODE,
            HTTP_CONFLICT,
            public_message or self.PUBLIC_MESSAGE,
        )


class CandidateIneligibleError(AssistantDomainError):
    """Candidato inelegível, não selecionável ou com scorecard desatualizado (F9, AST-051, 422)."""

    PUBLIC_MESSAGE: Final[str] = (
        "O modelo selecionado não é elegível para ativação ou possui scorecard desatualizado."
    )

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            CANDIDATE_INELIGIBLE_CODE,
            HTTP_UNPROCESSABLE_ENTITY,
            public_message or self.PUBLIC_MESSAGE,
        )


class CandidateUnavailableError(AssistantDomainError):
    """Candidato indisponível no ambiente atual (F9, AST-052, 409)."""

    PUBLIC_MESSAGE: Final[str] = "O modelo selecionado não está disponível no ambiente atual."

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            CANDIDATE_UNAVAILABLE_CODE,
            HTTP_CONFLICT,
            public_message or self.PUBLIC_MESSAGE,
        )


class PaidTierRequiredError(AssistantDomainError):
    """Candidato de API exige tier pago não confirmado pelo PaidTierGuard (F9, AST-053, 409)."""

    PUBLIC_MESSAGE: Final[str] = (
        "A ativação deste modelo de API requer confirmação ativa de tier pago."
    )

    def __init__(self, public_message: str | None = None) -> None:
        super().__init__(
            PAID_TIER_REQUIRED_CODE,
            HTTP_CONFLICT,
            public_message or self.PUBLIC_MESSAGE,
        )


async def assistant_domain_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """
    Traduz `AssistantDomainError` no envelope de erro padronizado, sem stack trace.
    Loga só código, status e rota (nunca o corpo da requisição nem o objeto da exceção).
    """
    if not isinstance(exc, AssistantDomainError):
        raise exc
    logger.warning(
        "assistant_domain_error code=%s status=%s path=%s",
        exc.code,
        exc.http_status,
        request.url.path,
    )
    return JSONResponse(status_code=exc.http_status, content=exc.to_payload())
