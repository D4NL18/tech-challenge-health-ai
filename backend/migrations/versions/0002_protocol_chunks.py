"""Cria schema da base de conhecimento RAG (pgvector, FTS, busca hibrida, papeis e RLS) (F6).

Revision ID: 0002_protocol_chunks
Revises: 0001_prontuario_inicial
Create Date: 2026-12-10
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002_protocol_chunks"
down_revision: str | Sequence[str] | None = "0001_prontuario_inicial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MATCH_FN_SIGNATURE: str = (
    "match_protocol_chunks("
    "vector(384), text, text, integer, integer, integer, text[], boolean"
    ")"
)


class _VectorType(sa.types.UserDefinedType):
    """Tipo SQLAlchemy minimo para coluna pgvector sem acoplar a migration a lib externa."""

    cache_ok = True

    def __init__(self, dimensions: int = 384) -> None:
        self.dimensions = dimensions

    def get_col_spec(self, **kw: object) -> str:
        return f"vector({self.dimensions})"


def upgrade() -> None:
    # 1. Garante extensoes necessarias de forma idempotente (ja criadas na 0001)
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")
    op.execute("CREATE EXTENSION IF NOT EXISTS unaccent;")

    # 2. Wrapper IMMUTABLE para unaccent() exigido por indices funcionais GIN no PostgreSQL
    op.execute(
        """
        CREATE OR REPLACE FUNCTION immutable_unaccent(input_text text)
        RETURNS text
        LANGUAGE sql
        IMMUTABLE PARALLEL SAFE STRICT
        SET search_path = public, extensions, pg_catalog
        AS $$
            SELECT unaccent(input_text);
        $$;
        """
    )

    # 3. Tabela protocol_chunks (trechos higienizados de diretrizes e protocolos internos)
    op.create_table(
        "protocol_chunks",
        sa.Column("chunk_id", sa.String(length=32), primary_key=True, nullable=False),
        sa.Column("doc_id", sa.String(length=120), nullable=False),
        sa.Column("source_file", sa.String(length=255), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("section_path", sa.String(length=255), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("corpus_version", sa.String(length=64), nullable=False),
        sa.Column(
            "quarantined",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("embedding", _VectorType(384), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "source_type IN ('guideline', 'internal_protocol')",
            name="ck_protocol_chunks_source_type",
        ),
        sa.CheckConstraint(
            "page_start IS NULL OR page_end IS NULL OR page_end >= page_start",
            name="ck_protocol_chunks_page_range",
        ),
    )

    # 4. Tabela corpus_releases (controle atomico de versao ativa e store derivado)
    op.create_table(
        "corpus_releases",
        sa.Column("corpus_version", sa.String(length=64), primary_key=True, nullable=False),
        sa.Column("embedding_model", sa.String(length=120), nullable=False),
        sa.Column("gemini_file_search_store", sa.String(length=255), nullable=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "chunk_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "chunk_count >= 0",
            name="ck_corpus_releases_chunk_count_non_negative",
        ),
    )

    # Garante no maximo uma corpus_version ativa simultaneamente
    op.create_index(
        "ux_corpus_releases_single_active",
        "corpus_releases",
        ["is_active"],
        unique=True,
        postgresql_where=sa.text("is_active = true"),
    )

    # 5. Indices B-Tree, HNSW (pgvector cosseno) e GIN (FTS portugues sem acentos)
    op.create_index(
        "idx_protocol_chunks_corpus_version",
        "protocol_chunks",
        ["corpus_version", "source_type"],
    )
    op.create_index(
        "idx_protocol_chunks_content_sha256",
        "protocol_chunks",
        ["content_sha256"],
    )
    op.create_index(
        "idx_protocol_chunks_quarantined",
        "protocol_chunks",
        ["quarantined"],
    )
    op.execute(
        """
        CREATE INDEX idx_protocol_chunks_embedding_hnsw
        ON protocol_chunks
        USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 64);
        """
    )
    op.execute(
        """
        CREATE INDEX idx_protocol_chunks_content_fts
        ON protocol_chunks
        USING gin (to_tsvector('portuguese', immutable_unaccent(content)));
        """
    )

    # 6. Funcao SQL hibrida match_protocol_chunks (vetor + FTS + RRF normalizado em [0, 1])
    op.execute(
        """
        CREATE OR REPLACE FUNCTION match_protocol_chunks(
            query_embedding vector(384),
            query_text text,
            match_corpus_version text,
            match_count integer DEFAULT 3,
            candidate_count integer DEFAULT 20,
            rrf_k integer DEFAULT 60,
            filter_source_types text[] DEFAULT NULL,
            vector_only boolean DEFAULT FALSE
        )
        RETURNS TABLE (
            chunk_id varchar(32),
            doc_id varchar(120),
            source_file varchar(255),
            source_type varchar(32),
            section_path varchar(255),
            page_start integer,
            page_end integer,
            content text,
            content_sha256 varchar(64),
            corpus_version varchar(64),
            quarantined boolean,
            score double precision
        )
        LANGUAGE plpgsql
        STABLE
        SECURITY INVOKER
        SET search_path = public, extensions, pg_catalog
        AS $$
        DECLARE
            v_match_count integer := GREATEST(COALESCE(match_count, 3), 1);
            v_candidate_count integer := GREATEST(COALESCE(candidate_count, 20), 1);
            v_rrf_k integer := GREATEST(COALESCE(rrf_k, 60), 1);
            v_max_rrf double precision := 2.0 / (GREATEST(COALESCE(rrf_k, 60), 1) + 1.0);
        BEGIN
            IF COALESCE(vector_only, FALSE) THEN
                RETURN QUERY
                SELECT
                    pc.chunk_id,
                    pc.doc_id,
                    pc.source_file,
                    pc.source_type,
                    pc.section_path,
                    pc.page_start,
                    pc.page_end,
                    pc.content,
                    pc.content_sha256,
                    pc.corpus_version,
                    pc.quarantined,
                    GREATEST(
                        0.0::double precision,
                        LEAST(
                            1.0::double precision,
                            (1.0 - (pc.embedding <=> query_embedding))::double precision
                        )
                    ) AS score
                FROM protocol_chunks pc
                WHERE pc.quarantined = FALSE
                  AND pc.corpus_version = match_corpus_version
                  AND (filter_source_types IS NULL OR pc.source_type = ANY(filter_source_types))
                ORDER BY pc.embedding <=> query_embedding ASC, pc.chunk_id ASC
                LIMIT v_match_count;
                RETURN;
            END IF;

            RETURN QUERY
            WITH vector_candidates AS (
                SELECT
                    pc.chunk_id,
                    ROW_NUMBER() OVER (
                        ORDER BY pc.embedding <=> query_embedding ASC, pc.chunk_id ASC
                    ) AS vec_rank
                FROM protocol_chunks pc
                WHERE pc.quarantined = FALSE
                  AND pc.corpus_version = match_corpus_version
                  AND (filter_source_types IS NULL OR pc.source_type = ANY(filter_source_types))
                ORDER BY pc.embedding <=> query_embedding ASC, pc.chunk_id ASC
                LIMIT v_candidate_count
            ),
            fts_query AS (
                SELECT
                    CASE
                        WHEN query_text IS NOT NULL AND btrim(query_text) <> ''
                        THEN websearch_to_tsquery('portuguese', immutable_unaccent(query_text))
                        ELSE NULL::tsquery
                    END AS tsq
            ),
            fts_candidates AS (
                SELECT
                    pc.chunk_id,
                    ROW_NUMBER() OVER (
                        ORDER BY ts_rank_cd(
                            to_tsvector('portuguese', immutable_unaccent(pc.content)),
                            fq.tsq
                        ) DESC,
                        pc.chunk_id ASC
                    ) AS fts_rank
                FROM protocol_chunks pc
                CROSS JOIN fts_query fq
                WHERE fq.tsq IS NOT NULL
                  AND pc.quarantined = FALSE
                  AND pc.corpus_version = match_corpus_version
                  AND (filter_source_types IS NULL OR pc.source_type = ANY(filter_source_types))
                  AND to_tsvector('portuguese', immutable_unaccent(pc.content)) @@ fq.tsq
                ORDER BY ts_rank_cd(
                    to_tsvector('portuguese', immutable_unaccent(pc.content)),
                    fq.tsq
                ) DESC,
                pc.chunk_id ASC
                LIMIT v_candidate_count
            ),
            fused AS (
                SELECT
                    COALESCE(vc.chunk_id, fc.chunk_id) AS chunk_id,
                    LEAST(
                        1.0::double precision,
                        GREATEST(
                            0.0::double precision,
                            (
                                COALESCE(1.0 / (v_rrf_k + vc.vec_rank), 0.0)
                                + COALESCE(1.0 / (v_rrf_k + fc.fts_rank), 0.0)
                            ) / v_max_rrf
                        )
                    ) AS rrf_score
                FROM vector_candidates vc
                FULL OUTER JOIN fts_candidates fc ON vc.chunk_id = fc.chunk_id
            )
            SELECT
                pc.chunk_id,
                pc.doc_id,
                pc.source_file,
                pc.source_type,
                pc.section_path,
                pc.page_start,
                pc.page_end,
                pc.content,
                pc.content_sha256,
                pc.corpus_version,
                pc.quarantined,
                f.rrf_score AS score
            FROM fused f
            INNER JOIN protocol_chunks pc ON pc.chunk_id = f.chunk_id
            WHERE pc.quarantined = FALSE
              AND pc.corpus_version = match_corpus_version
            ORDER BY f.rrf_score DESC, pc.chunk_id ASC
            LIMIT v_match_count;
        END;
        $$;
        """
    )

    # 7. Papeis e privilegios minimos (healthai_app somente leitura; healthai_ingest leitura+escrita)
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'healthai_app') THEN
                CREATE ROLE healthai_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'healthai_ingest') THEN
                CREATE ROLE healthai_ingest NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
            END IF;
        END $$;
        """
    )
    op.execute("GRANT USAGE ON SCHEMA public TO healthai_app, healthai_ingest;")
    op.execute(
        "REVOKE ALL ON TABLE protocol_chunks, corpus_releases "
        "FROM PUBLIC, healthai_app, healthai_ingest;"
    )
    # Backend: estritamente SELECT (nunca INSERT/UPDATE/DELETE)
    op.execute("GRANT SELECT ON TABLE protocol_chunks, corpus_releases TO healthai_app;")
    # Ingestao offline: CRUD completo somente nas tabelas da base de conhecimento
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE protocol_chunks, corpus_releases "
        "TO healthai_ingest;"
    )
    # Permissoes de execucao das funcoes
    op.execute("REVOKE ALL ON FUNCTION immutable_unaccent(text) FROM PUBLIC;")
    op.execute(f"REVOKE ALL ON FUNCTION {_MATCH_FN_SIGNATURE} FROM PUBLIC;")
    op.execute("GRANT EXECUTE ON FUNCTION immutable_unaccent(text) TO healthai_app, healthai_ingest;")
    op.execute(
        f"GRANT EXECUTE ON FUNCTION {_MATCH_FN_SIGNATURE} TO healthai_app, healthai_ingest;"
    )

    # 8. Row Level Security (RLS) habilitada e forcada em protocol_chunks e corpus_releases
    op.execute("ALTER TABLE protocol_chunks ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE protocol_chunks FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY protocol_chunks_healthai_app_select ON protocol_chunks "
        "FOR SELECT TO healthai_app USING (quarantined = FALSE);"
    )
    op.execute(
        "CREATE POLICY protocol_chunks_healthai_ingest_all ON protocol_chunks "
        "FOR ALL TO healthai_ingest USING (TRUE) WITH CHECK (TRUE);"
    )

    op.execute("ALTER TABLE corpus_releases ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE corpus_releases FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY corpus_releases_healthai_app_select ON corpus_releases "
        "FOR SELECT TO healthai_app USING (TRUE);"
    )
    op.execute(
        "CREATE POLICY corpus_releases_healthai_ingest_all ON corpus_releases "
        "FOR ALL TO healthai_ingest USING (TRUE) WITH CHECK (TRUE);"
    )


def downgrade() -> None:
    # 1. Remove politicas RLS das duas tabelas
    op.execute("DROP POLICY IF EXISTS protocol_chunks_healthai_app_select ON protocol_chunks;")
    op.execute("DROP POLICY IF EXISTS protocol_chunks_healthai_ingest_all ON protocol_chunks;")
    op.execute("DROP POLICY IF EXISTS corpus_releases_healthai_app_select ON corpus_releases;")
    op.execute("DROP POLICY IF EXISTS corpus_releases_healthai_ingest_all ON corpus_releases;")

    # 2. Remove funcao hibrida de busca
    op.execute(f"DROP FUNCTION IF EXISTS {_MATCH_FN_SIGNATURE};")

    # 3. Revoga grants dos papeis (preservando os papeis criados na 0001)
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'healthai_app') THEN
                REVOKE ALL ON TABLE protocol_chunks, corpus_releases FROM healthai_app;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'healthai_ingest') THEN
                REVOKE ALL ON TABLE protocol_chunks, corpus_releases FROM healthai_ingest;
                REVOKE USAGE ON SCHEMA public FROM healthai_ingest;
            END IF;
        END $$;
        """
    )

    # 4. Remove tabelas (remove tambem seus indices B-Tree, HNSW e GIN)
    op.drop_table("corpus_releases")
    op.drop_table("protocol_chunks")

    # 5. Remove wrapper immutable_unaccent (apos remover o indice GIN dependente)
    op.execute("DROP FUNCTION IF EXISTS immutable_unaccent(text);")
