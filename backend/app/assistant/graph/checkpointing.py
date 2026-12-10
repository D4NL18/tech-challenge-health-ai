"""
==================================================================================================
MÓDULO: app/assistant/graph/checkpointing.py — Checkpointer Persistente LangGraph (F8 8.5)
==================================================================================================
Objetivo:
    Construir o checkpointer `PostgresSaver` (`langgraph-checkpoint-postgres`) apoiado por um pool
    síncrono `psycopg_pool.ConnectionPool` com `autocommit=True` e prepared statements desativados
    (`prepare_threshold=None`) para compatibilidade com o pooler do Supabase em modo transação
    (ADR-004 Adendo 3, ADR-011).

Regras inegociáveis:
    - Fail-closed: `build_checkpointer` recusa inicialização sem `database_url` válido.
    - Produção nunca usa checkpointer em memória: somente persistência em PostgreSQL.
    - `setup()` das tabelas de checkpoint ocorre exclusivamente via migração, nunca no startup.
==================================================================================================
"""

from __future__ import annotations

from typing import Any, Final

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

DEFAULT_POOL_MIN_SIZE: Final[int] = 1
DEFAULT_POOL_MAX_SIZE: Final[int] = 4

_SQLALCHEMY_PREFIXES: Final[tuple[str, ...]] = (
    "postgresql+psycopg://",
    "postgresql+psycopg2://",
    "postgres+psycopg://",
    "postgres+psycopg2://",
)


def _normalize_postgres_url(database_url: str) -> str:
    """Converte URLs no formato SQLAlchemy (`postgresql+psycopg://`) para DSN puro do psycopg."""
    cleaned = database_url.strip()
    for prefix in _SQLALCHEMY_PREFIXES:
        if cleaned.startswith(prefix):
            return "postgresql://" + cleaned[len(prefix) :]
    return cleaned


def build_checkpointer(
    database_url: str | None,
    *,
    min_size: int = DEFAULT_POOL_MIN_SIZE,
    max_size: int = DEFAULT_POOL_MAX_SIZE,
    open_pool: bool = True,
) -> Any:
    """
    Constrói o `PostgresSaver` de produção sobre um `ConnectionPool` próprio e enxuto.

    - Recusa fail-closed se `database_url` for vazio ou `None`.
    - Configura `autocommit=True` e `prepare_threshold=None` (pooler Supabase).
    - Nunca chama `checkpointer.setup()` no startup (tabelas criadas via migração).
    """
    if database_url is None or not str(database_url).strip():
        raise ValueError("database_url obrigatório para checkpointer de produção")

    conninfo = _normalize_postgres_url(str(database_url))
    pool = ConnectionPool(
        conninfo=conninfo,
        min_size=min_size,
        max_size=max_size,
        open=open_pool,
        kwargs={
            "autocommit": True,
            "prepare_threshold": None,
            "row_factory": dict_row,
        },
    )
    return PostgresSaver(pool)
