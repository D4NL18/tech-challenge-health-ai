"""Cria schema inicial do prontuario estruturado, auditoria, papeis e RLS (F4).

Revision ID: 0001_prontuario_inicial
Revises: None
Create Date: 2026-12-10
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_prontuario_inicial"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TRANSACTIONAL_TABLES: tuple[str, ...] = (
    "patients",
    "encounters",
    "exams",
    "diagnoses",
    "medications",
    "care_suggestions",
    "clinical_alerts",
)
_ALL_TABLES: tuple[str, ...] = (*_TRANSACTIONAL_TABLES, "audit_events")


def upgrade() -> None:
    # 1. Extensoes PostgreSQL idempotentes (pgvector para F6 + unaccent para buscas)
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")
    op.execute("CREATE EXTENSION IF NOT EXISTS unaccent;")

    # 2. Tipos ENUM idempotentes
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'exam_status') THEN
                CREATE TYPE exam_status AS ENUM (
                    'PENDING', 'SCHEDULED', 'OVERDUE', 'COMPLETED', 'CANCELLED'
                );
            END IF;
        END $$;
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'suggestion_status') THEN
                CREATE TYPE suggestion_status AS ENUM (
                    'PENDENTE_VALIDACAO_MEDICA', 'APROVADA', 'REJEITADA'
                );
            END IF;
        END $$;
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'alert_severity') THEN
                CREATE TYPE alert_severity AS ENUM (
                    'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'
                );
            END IF;
        END $$;
        """
    )

    exam_status_enum = postgresql.ENUM(
        "PENDING",
        "SCHEDULED",
        "OVERDUE",
        "COMPLETED",
        "CANCELLED",
        name="exam_status",
        create_type=False,
    )
    suggestion_status_enum = postgresql.ENUM(
        "PENDENTE_VALIDACAO_MEDICA",
        "APROVADA",
        "REJEITADA",
        name="suggestion_status",
        create_type=False,
    )
    alert_severity_enum = postgresql.ENUM(
        "LOW",
        "MEDIUM",
        "HIGH",
        "CRITICAL",
        name="alert_severity",
        create_type=False,
    )

    # 3. Tabela patients (zero colunas de PII direta; trava estrutural data_origin = 'synthetic')
    op.create_table(
        "patients",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("patient_code", sa.String(length=20), nullable=False, unique=True),
        sa.Column("birth_year", sa.SmallInteger(), nullable=False),
        sa.Column("sex", sa.String(length=8), nullable=False),
        sa.Column(
            "data_origin",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'synthetic'"),
        ),
        sa.Column(
            "risk_flags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("scenario_label", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "patient_code ~ '^PAC-[0-9]{3,}$'",
            name="ck_patients_patient_code_format",
        ),
        sa.CheckConstraint(
            "birth_year BETWEEN 1900 AND 2100",
            name="ck_patients_birth_year_range",
        ),
        sa.CheckConstraint(
            "sex IN ('F', 'M', 'O', 'U')",
            name="ck_patients_sex_domain",
        ),
        sa.CheckConstraint(
            "data_origin = 'synthetic'",
            name="ck_patients_data_origin_synthetic",
        ),
    )

    # 4. Tabela encounters
    op.create_table(
        "encounters",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "patient_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("patients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("encounter_type", sa.String(length=40), nullable=False),
        sa.Column("department", sa.String(length=80), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("chief_complaint", sa.String(length=300), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_encounters_patient_id", "encounters", ["patient_id"])
    op.create_index(
        "ix_encounters_patient_occurred_at",
        "encounters",
        ["patient_id", sa.text("occurred_at DESC")],
    )

    # 5. Tabela exams
    op.create_table(
        "exams",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "patient_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("patients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "encounter_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("encounters.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("exam_type", sa.String(length=80), nullable=False),
        sa.Column(
            "status",
            exam_status_enum,
            nullable=False,
            server_default=sa.text("'PENDING'::exam_status"),
        ),
        sa.Column("requested_at", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("completed_at", sa.Date(), nullable=True),
        sa.Column("result_category", sa.String(length=40), nullable=True),
        sa.Column("birads_category", sa.SmallInteger(), nullable=True),
        sa.Column("result_summary", sa.String(length=500), nullable=True),
        sa.Column(
            "has_conduct",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "birads_category IS NULL OR birads_category BETWEEN 0 AND 6",
            name="ck_exams_birads_range",
        ),
    )
    op.create_index("ix_exams_patient_id", "exams", ["patient_id"])
    op.create_index("ix_exams_encounter_id", "exams", ["encounter_id"])
    op.create_index("ix_exams_patient_status", "exams", ["patient_id", "status"])
    op.create_index("ix_exams_status_due_date", "exams", ["status", "due_date"])

    # 6. Tabela diagnoses
    op.create_table(
        "diagnoses",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "patient_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("patients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "encounter_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("encounters.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("icd10_code", sa.String(length=16), nullable=False),
        sa.Column("description", sa.String(length=240), nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("diagnosed_at", sa.Date(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_diagnoses_patient_id", "diagnoses", ["patient_id"])
    op.create_index("ix_diagnoses_encounter_id", "diagnoses", ["encounter_id"])
    op.create_index("ix_diagnoses_patient_active", "diagnoses", ["patient_id", "is_active"])

    # 7. Tabela medications
    op.create_table(
        "medications",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "patient_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("patients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "encounter_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("encounters.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("drug_name", sa.String(length=120), nullable=False),
        sa.Column("dosage", sa.String(length=80), nullable=False),
        sa.Column(
            "frequency",
            sa.String(length=80),
            nullable=False,
            server_default=sa.text("'1x/dia'"),
        ),
        sa.Column(
            "route",
            sa.String(length=40),
            nullable=False,
            server_default=sa.text("'ORAL'"),
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("started_at", sa.Date(), nullable=False),
        sa.Column("ended_at", sa.Date(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_medications_patient_id", "medications", ["patient_id"])
    op.create_index("ix_medications_encounter_id", "medications", ["encounter_id"])
    op.create_index("ix_medications_patient_active", "medications", ["patient_id", "is_active"])

    # 8. Tabela care_suggestions (P-040: sempre nasce exigindo validacao humana)
    op.create_table(
        "care_suggestions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "patient_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("patients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("thread_id", sa.String(length=64), nullable=False, unique=True),
        sa.Column("trace_id", sa.String(length=64), nullable=True),
        sa.Column(
            "status",
            suggestion_status_enum,
            nullable=False,
            server_default=sa.text("'PENDENTE_VALIDACAO_MEDICA'::suggestion_status"),
        ),
        sa.Column("suggestion_text", sa.Text(), nullable=False),
        sa.Column(
            "citations",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("model_used", sa.String(length=100), nullable=True),
        sa.Column(
            "requires_human_validation",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("reviewed_by", sa.String(length=64), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_comment", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "requires_human_validation = TRUE",
            name="ck_care_suggestions_requires_human_validation",
        ),
    )
    op.create_index("ix_care_suggestions_patient_id", "care_suggestions", ["patient_id"])
    op.create_index(
        "ix_care_suggestions_patient_status",
        "care_suggestions",
        ["patient_id", "status"],
    )
    op.create_index("ix_care_suggestions_trace_id", "care_suggestions", ["trace_id"])

    # 9. Tabela clinical_alerts
    op.create_table(
        "clinical_alerts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "patient_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("patients.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "exam_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("exams.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "suggestion_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("care_suggestions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("thread_id", sa.String(length=64), nullable=True),
        sa.Column("alert_key", sa.String(length=128), nullable=False, unique=True),
        sa.Column("rule_code", sa.String(length=50), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("severity", alert_severity_enum, nullable=False),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column(
            "is_resolved",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("resolved_by", sa.String(length=64), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_clinical_alerts_patient_id", "clinical_alerts", ["patient_id"])
    op.create_index("ix_clinical_alerts_exam_id", "clinical_alerts", ["exam_id"])
    op.create_index("ix_clinical_alerts_suggestion_id", "clinical_alerts", ["suggestion_id"])
    op.create_index(
        "ix_clinical_alerts_severity_created",
        "clinical_alerts",
        ["severity", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_clinical_alerts_resolved_created",
        "clinical_alerts",
        ["is_resolved", sa.text("created_at DESC")],
    )

    # 10. Tabela audit_events (append-only, sem updated_at)
    op.create_table(
        "audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column("event_type", sa.String(length=50), nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=False),
        sa.Column("actor_role", sa.String(length=20), nullable=False),
        sa.Column("patient_code", sa.String(length=20), nullable=True),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "actor_role IN ('MEDICO', 'ADMIN', 'SYSTEM')",
            name="ck_audit_events_actor_role",
        ),
    )
    op.create_index(
        "ix_audit_events_trace_created",
        "audit_events",
        ["trace_id", sa.text("created_at ASC")],
    )
    op.create_index(
        "ix_audit_events_type_created",
        "audit_events",
        ["event_type", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_audit_events_patient_code",
        "audit_events",
        ["patient_code"],
        postgresql_where=sa.text("patient_code IS NOT NULL"),
    )

    # 11. Trigger defensivo append-only em audit_events (bloqueia UPDATE e DELETE)
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_audit_events_mutation()
        RETURNS TRIGGER
        LANGUAGE plpgsql
        SET search_path = ''
        AS $$
        BEGIN
            RAISE EXCEPTION 'audit_events is append-only; UPDATE and DELETE are forbidden'
                USING ERRCODE = '42501';
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_events_append_only
            BEFORE UPDATE OR DELETE ON audit_events
            FOR EACH ROW
            EXECUTE FUNCTION prevent_audit_events_mutation();
        """
    )

    # 12. Papeis de menor privilegio (idempotentes, sem DDL)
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
    op.execute("REVOKE ALL ON SCHEMA public FROM healthai_app, healthai_ingest;")
    op.execute("GRANT USAGE ON SCHEMA public TO healthai_app;")
    op.execute(
        "REVOKE ALL ON TABLE "
        + ", ".join(_ALL_TABLES)
        + " FROM PUBLIC, healthai_app, healthai_ingest;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON TABLE "
        + ", ".join(_TRANSACTIONAL_TABLES)
        + " TO healthai_app;"
    )
    op.execute("GRANT SELECT, INSERT ON TABLE audit_events TO healthai_app;")

    # 13. Row Level Security (RLS) habilitada e forcada nas 8 tabelas
    for table in _TRANSACTIONAL_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")
        if table == "patients":
            op.execute(
                "CREATE POLICY patients_healthai_app_select ON patients "
                "FOR SELECT TO healthai_app USING (data_origin = 'synthetic');"
            )
            op.execute(
                "CREATE POLICY patients_healthai_app_insert ON patients "
                "FOR INSERT TO healthai_app WITH CHECK (data_origin = 'synthetic');"
            )
            op.execute(
                "CREATE POLICY patients_healthai_app_update ON patients "
                "FOR UPDATE TO healthai_app "
                "USING (data_origin = 'synthetic') WITH CHECK (data_origin = 'synthetic');"
            )
        else:
            op.execute(
                f"CREATE POLICY {table}_healthai_app_select ON {table} "
                "FOR SELECT TO healthai_app USING (TRUE);"
            )
            op.execute(
                f"CREATE POLICY {table}_healthai_app_insert ON {table} "
                "FOR INSERT TO healthai_app WITH CHECK (TRUE);"
            )
            op.execute(
                f"CREATE POLICY {table}_healthai_app_update ON {table} "
                "FOR UPDATE TO healthai_app USING (TRUE) WITH CHECK (TRUE);"
            )

    op.execute("ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE audit_events FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY audit_events_healthai_app_select ON audit_events "
        "FOR SELECT TO healthai_app USING (TRUE);"
    )
    op.execute(
        "CREATE POLICY audit_events_healthai_app_insert ON audit_events "
        "FOR INSERT TO healthai_app WITH CHECK (TRUE);"
    )


def downgrade() -> None:
    # 1. Remove trigger e funcao append-only de audit_events
    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_append_only ON audit_events;")
    op.execute("DROP FUNCTION IF EXISTS prevent_audit_events_mutation();")

    # 2. Remove politicas RLS nas 8 tabelas
    for table in _TRANSACTIONAL_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_healthai_app_select ON {table};")
        op.execute(f"DROP POLICY IF EXISTS {table}_healthai_app_insert ON {table};")
        op.execute(f"DROP POLICY IF EXISTS {table}_healthai_app_update ON {table};")

    op.execute("DROP POLICY IF EXISTS audit_events_healthai_app_select ON audit_events;")
    op.execute("DROP POLICY IF EXISTS audit_events_healthai_app_insert ON audit_events;")

    # 3. Revoga grants dos papeis (preservando os papeis e as extensoes)
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'healthai_app') THEN
                REVOKE ALL ON TABLE
                    patients, encounters, exams, diagnoses, medications,
                    care_suggestions, clinical_alerts, audit_events
                FROM healthai_app;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'healthai_ingest') THEN
                REVOKE ALL ON TABLE
                    patients, encounters, exams, diagnoses, medications,
                    care_suggestions, clinical_alerts, audit_events
                FROM healthai_ingest;
            END IF;
        END $$;
        """
    )

    # 4. Remove as 8 tabelas na ordem reversa de dependencias
    op.drop_table("audit_events")
    op.drop_table("clinical_alerts")
    op.drop_table("care_suggestions")
    op.drop_table("medications")
    op.drop_table("diagnoses")
    op.drop_table("exams")
    op.drop_table("encounters")
    op.drop_table("patients")

    # 5. Remove os 3 ENUMs (preserva extensoes vector/unaccent e papeis)
    op.execute("DROP TYPE IF EXISTS alert_severity;")
    op.execute("DROP TYPE IF EXISTS suggestion_status;")
    op.execute("DROP TYPE IF EXISTS exam_status;")
