"""
==================================================================================================
MÓDULO: app/core/trace.py — Contexto de correlação (`trace_id`) por requisição/execução (Fase F5)
==================================================================================================
Objetivo:
    Fornecer o `ContextVar` oficial de `trace_id` para correlacionar logs JSON, eventos de
    auditoria (`AuditEvent`) e respostas de erro HTTP sem jamais derivar o identificador de dados
    pessoais ou clínicos (RIPD seção 7.2, F5 item 5.2).
==================================================================================================
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar

trace_id_var: ContextVar[str | None] = ContextVar("trace_id", default=None)


def generate_trace_id() -> str:
    """Gera um identificador técnico aleatório (UUID4 hex), sem vínculo com usuário ou paciente."""
    return uuid.uuid4().hex


def new_trace_id() -> str:
    """Gera um novo `trace_id`, vincula-o ao contexto atual e retorna o valor gerado."""
    trace_id = generate_trace_id()
    trace_id_var.set(trace_id)
    return trace_id


def current_trace_id() -> str | None:
    """Retorna o `trace_id` ativo no contexto atual, ou `None` quando não houver vínculo."""
    return trace_id_var.get()
