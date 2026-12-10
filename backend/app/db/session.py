"""
==================================================================================================
MÓDULO: app/db/session.py — Engine, SessionFactory e verificação de conectividade (Fase F4)
==================================================================================================
Objetivo:
    Configurar o acesso SQLAlchemy 2.0 ao PostgreSQL do Supabase (via pooler Supavisor em modo
    transação com `psycopg` 3, `NullPool` e prepared statements desativados) e a SQLite local
    para testes unitários.

Decisões:
    - `NullPool` + `prepare_threshold=None`: o Supavisor já faz o pool em modo transação e o
      Cloud Run escala instâncias horizontalmente.
    - `init_records_db()` apenas executa `SELECT 1` para validar conectividade no startup.
      Nunca executa migrações nem seeds no startup, e nunca registra `DATABASE_URL` em logs.
==================================================================================================
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator
from typing import TypeAlias

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.core.settings import AssistantSettings, get_settings

logger = logging.getLogger(__name__)

SessionFactory: TypeAlias = sessionmaker[Session]


def _normalize_database_url(url: str) -> str:
    """Garante o dialeto `postgresql+psycopg` quando a URL usa prefixo Postgres genérico."""
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def build_engine(url: str) -> Engine:
    """Cria engine SQLAlchemy 2.0 compatível com Supabase Supavisor (Postgres) e SQLite."""
    normalized_url = _normalize_database_url(url)

    if normalized_url.startswith("sqlite"):
        sqlite_kwargs: dict[str, object] = {
            "connect_args": {"check_same_thread": False},
            "echo": False,
        }
        if ":memory:" in normalized_url:
            sqlite_kwargs["poolclass"] = StaticPool
        return create_engine(normalized_url, **sqlite_kwargs)

    return create_engine(
        normalized_url,
        poolclass=NullPool,
        connect_args={"prepare_threshold": None},
        echo=False,
    )


def create_session_factory(engine: Engine) -> SessionFactory:
    """Cria fábrica de sessões SQLAlchemy 2.0 com `autoflush=False` e `expire_on_commit=False`."""
    return sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
        class_=Session,
    )


@contextlib.contextmanager
def session_scope(session_factory: SessionFactory) -> Iterator[Session]:
    """Gerenciador de contexto transacional seguro com commit e rollback automáticos."""
    session = session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_records_db(settings: AssistantSettings | None = None) -> bool:
    """
    Valida conectividade com o banco de prontuários executando `SELECT 1`.

    Nunca roda migrações nem seeds no startup e nunca loga credenciais ou URLs.
    """
    resolved_settings = settings if settings is not None else get_settings()
    if resolved_settings.database_url is None:
        logger.warning("records_db_unconfigured database_url_missing=true")
        return False

    engine: Engine | None = None
    try:
        engine = build_engine(resolved_settings.database_url.get_secret_value())
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except SQLAlchemyError as exc:
        logger.warning("records_db_connectivity_failed error_type=%s", type(exc).__name__)
        return False
    finally:
        if engine is not None:
            engine.dispose()
