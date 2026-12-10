"""
==================================================================================================
ALEMBIC ENV: migrations/env.py — Execução de migrações do Prontuário Estruturado (F4)
==================================================================================================
Objetivo:
    Resolver a URL de conexão direta (`DATABASE_DIRECT_URL`, com fallback para `DATABASE_URL`)
    via `app.core.settings` ou variáveis de ambiente, importar `Base.metadata` de `app.db.models`
    e executar migrações online/offline sem expor credenciais em logs.
==================================================================================================
"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.settings import get_settings
from app.db.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _normalize_postgres_driver(url: str) -> str:
    """Garante uso do driver psycopg 3 quando a URL usar esquema genérico postgresql://."""
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url.removeprefix("postgres://")
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url


def _resolve_database_url() -> str:
    """Resolve DATABASE_DIRECT_URL (preferencial para DDL) ou DATABASE_URL sem logar segredos."""
    settings = get_settings()
    if settings.database_direct_url is not None:
        return _normalize_postgres_driver(settings.database_direct_url.get_secret_value())
    if settings.database_url is not None:
        return _normalize_postgres_driver(settings.database_url.get_secret_value())

    env_url = os.environ.get("DATABASE_DIRECT_URL") or os.environ.get("DATABASE_URL")
    if env_url:
        return _normalize_postgres_driver(env_url)

    ini_url = config.get_main_option("sqlalchemy.url")
    if ini_url:
        return _normalize_postgres_driver(ini_url)

    raise RuntimeError(
        "URL de banco não configurada para Alembic. Defina DATABASE_DIRECT_URL ou DATABASE_URL."
    )


def run_migrations_offline() -> None:
    """Executa migrações em modo offline (gera SQL sem abrir conexão)."""
    url = _resolve_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Executa migrações em modo online usando NullPool na conexão direta."""
    url = _resolve_database_url()
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = url

    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
