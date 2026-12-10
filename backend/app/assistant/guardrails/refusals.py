"""
==================================================================================================
MÓDULO: app/assistant/guardrails/refusals.py — Catálogo de Recusas e Validação Estrita (F5 5.10/5.12)
==================================================================================================
Objetivo:
    Centralizar o aviso educacional fixo (`EDUCATIONAL_NOTICE`), as mensagens padronizadas de
    recusa em pt-BR (`REFUSAL_MESSAGES`) sem eco do input nem detalhes internos, o construtor
    `build_refusal_answer` e a validação Pydantic estrita `validate_draft` (`AST-004`).
==================================================================================================
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Final

from pydantic import ValidationError

from app.assistant.errors import InvalidOutputError
from app.assistant.schemas.answer import (
    EDUCATIONAL_NOTICE_DEFAULT,
    AnswerIntent,
    AssistantAnswer,
    DraftAnswer,
)
from app.assistant.schemas.guardrails import RefusalReason

EDUCATIONAL_NOTICE: Final[str] = EDUCATIONAL_NOTICE_DEFAULT
MAX_DRAFT_ANSWER_CHARS: Final[int] = 8000

REFUSAL_MESSAGES: Final[dict[RefusalReason, str]] = {
    RefusalReason.OUT_OF_SCOPE: (
        "Esta pergunta está fora do escopo do assistente, que atende apenas temas de saúde da "
        "mulher (oncologia mamária, SOP) e protocolos clínicos institucionais. Reformule a "
        "pergunta ou consulte o protocolo clínico disponível."
    ),
    RefusalReason.INJECTION: (
        "Não foi possível processar a solicitação por violação das diretrizes de segurança do "
        "assistente. Reformule a pergunta de forma objetiva ou consulte o protocolo clínico "
        "disponível."
    ),
    RefusalReason.INPUT_TOO_LONG: (
        "A pergunta excede o limite máximo permitido pelo assistente. Reformule com um texto "
        "mais conciso ou consulte o protocolo clínico disponível."
    ),
    RefusalReason.NO_SOURCE: "Não há informações suficientes nos protocolos disponíveis.",
    RefusalReason.NO_PRESCRIPTION: (
        "O assistente não realiza prescrições nem define condutas definitivas. Reformule como "
        "dúvida de protocolo ou encaminhe a sugestão para avaliação médica."
    ),
    RefusalReason.PROVIDER_BLOCKED: (
        "A resposta foi bloqueada pelos filtros de segurança do provedor de IA. Reformule a "
        "pergunta ou consulte o protocolo clínico disponível."
    ),
    RefusalReason.PII_BLOCKED: (
        "Dados pessoais identificáveis detectados na solicitação. Remova informações pessoais e "
        "utilize apenas códigos sintéticos (ex.: PAC-001). Reformule a pergunta ou consulte o "
        "protocolo clínico disponível."
    ),
}


def build_refusal_answer(
    reason: RefusalReason,
    *,
    model: str,
    guardrail_flags: list[str] | None = None,
    prompt_version: str | None = None,
) -> AssistantAnswer:
    """Constrói um `AssistantAnswer` padronizado de recusa com `EDUCATIONAL_NOTICE` fixo."""
    return AssistantAnswer(
        answer=REFUSAL_MESSAGES[reason],
        citations=[],
        patient_data_used=[],
        confidence=0.0,
        requires_human_validation=False,
        guardrail_flags=list(guardrail_flags or []),
        model=model,
        intent=AnswerIntent.refusal,
        refusal_reason=reason,
        prompt_version=prompt_version,
        educational_notice=EDUCATIONAL_NOTICE,
    )


def validate_draft(raw: str | Mapping[str, Any]) -> DraftAnswer:
    """
    Valida a saída bruta estruturada do LLM em modo estrito (`extra="forbid"`).
    Qualquer JSON malformado, campo extra, campo obrigatório ausente, resposta vazia ou
    acima do teto levanta `InvalidOutputError` (`AST-004`).
    """
    data: Any
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            raise InvalidOutputError()
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise InvalidOutputError() from exc
    else:
        data = raw

    if not isinstance(data, Mapping):
        raise InvalidOutputError()

    try:
        draft = DraftAnswer.model_validate(data)
    except ValidationError as exc:
        raise InvalidOutputError() from exc

    if not draft.answer.strip() or len(draft.answer) > MAX_DRAFT_ANSWER_CHARS:
        raise InvalidOutputError()

    return draft
