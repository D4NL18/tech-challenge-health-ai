"""
==================================================================================================
PACOTE: app/assistant/retrieval — Recuperação Híbrida de Protocolos Clínicos (Fase F6)
==================================================================================================
Exporta os componentes públicos da camada de recuperação RAG sem acoplar o import do pacote a
dependências pesadas opcionais.
==================================================================================================
"""

from app.assistant.retrieval.context_formatter import format_protocol_context
from app.assistant.retrieval.protocol_retriever import (
    PostgresProtocolSearchBackend,
    ProtocolRetriever,
)
from app.assistant.retrieval.query_rewriter import rewrite_query

__all__ = [
    "PostgresProtocolSearchBackend",
    "ProtocolRetriever",
    "format_protocol_context",
    "rewrite_query",
]
