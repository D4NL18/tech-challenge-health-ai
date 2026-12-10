"""
==================================================================================================
TESTES TDD (R2 / F4): Repositórios do Prontuário Estruturado e Auditoria
==================================================================================================
Objetivo:
    Validar (antes do código produtivo — TDD First) os contratos dos repositórios SQLAlchemy 2.0
    da Fase F4 (`PatientRepository`, `ExamRepository`, `SuggestionRepository`, `AlertRepository`,
    `AuditRepository`) e a integridade das constraints do schema (`prontuario.md`).
==================================================================================================
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator
from datetime import date, timedelta

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.assistant.schemas.records import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    AlertSeverity,
    ExamStatus,
    SuggestionStatus,
)
from app.db.models import (
    AuditEventRow,
    Base,
    CareSuggestion,
    ClinicalAlert,
    Diagnosis,
    Exam,
    Medication,
    Patient,
)
from app.repositories.alert_repository import AlertRepository
from app.repositories.audit_repository import AuditRepository
from app.repositories.exam_repository import ExamRepository
from app.repositories.patient_repository import PatientRepository
from app.repositories.suggestion_repository import SuggestionRepository

REFERENCE_DATE = date(2026, 6, 15)
FORBIDDEN_DIRECT_PII_COLUMNS = frozenset(
    {"name", "full_name", "cpf", "cns", "rg", "email", "phone", "address", "birth_date"}
)


@contextlib.contextmanager
def count_sql_queries(engine: Engine) -> Iterator[list[str]]:
    """Registra instruções DML/DQL executadas no engine durante o bloco."""
    executed_statements: list[str] = []

    def _before_cursor_execute(
        conn, cursor, statement: str, parameters, context, executemany
    ) -> None:
        normalized = statement.strip().upper()
        if normalized.startswith(("SELECT", "INSERT", "UPDATE", "DELETE")):
            executed_statements.append(statement)

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        yield executed_statements
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)


@pytest.fixture
def db_session(sqlite_session: Session) -> Session:
    """Cria o schema da F4 em SQLite em memória isolado por teste."""
    Base.metadata.create_all(sqlite_session.get_bind())
    return sqlite_session


def _create_patient(
    session: Session,
    *,
    patient_code: str = "PAC-001",
    birth_year: int = 1978,
    sex: str = "F",
    risk_flags: list[str] | None = None,
    scenario_label: str | None = None,
) -> Patient:
    patient = Patient(
        patient_code=patient_code,
        birth_year=birth_year,
        sex=sex,
        risk_flags=risk_flags if risk_flags is not None else [],
        scenario_label=scenario_label,
    )
    session.add(patient)
    session.flush()
    return patient


def _add_exam(
    session: Session,
    *,
    patient_id: uuid.UUID,
    exam_type: str = "MAMOGRAFIA",
    status: ExamStatus = ExamStatus.PENDING,
    requested_at: date = date(2026, 5, 1),
    due_date: date | None = date(2026, 5, 20),
    completed_at: date | None = None,
    result_summary: str | None = None,
    birads_category: int | None = None,
) -> Exam:
    exam = Exam(
        patient_id=patient_id,
        exam_type=exam_type,
        status=status,
        requested_at=requested_at,
        due_date=due_date,
        completed_at=completed_at,
        result_summary=result_summary,
        birads_category=birads_category,
    )
    session.add(exam)
    return exam


def _build_alert(
    *,
    patient_id: uuid.UUID,
    alert_key: str,
    rule_code: str = "OVERDUE_EXAM",
    title: str = "Exame acima do SLA",
    severity: AlertSeverity = AlertSeverity.HIGH,
    description: str = "Mamografia pendente acima do prazo clínico.",
    is_resolved: bool = False,
    thread_id: str | None = "thr-001",
) -> ClinicalAlert:
    return ClinicalAlert(
        patient_id=patient_id,
        alert_key=alert_key,
        rule_code=rule_code,
        title=title,
        severity=severity,
        description=description,
        is_resolved=is_resolved,
        thread_id=thread_id,
    )


class TestPatientRepositoryNPlusOne:
    def test_get_with_clinical_data_fixed_query_count_1_vs_50_exams(
        self, db_session: Session
    ) -> None:
        patient_small = _create_patient(db_session, patient_code="PAC-001", risk_flags=["alto_risco"])
        _add_exam(db_session, patient_id=patient_small.id, exam_type="MAMOGRAFIA_0")
        db_session.add(
            Diagnosis(
                patient_id=patient_small.id,
                icd10_code="C50.9",
                description="Neoplasia maligna da mama",
                is_active=True,
                diagnosed_at=date(2025, 1, 10),
            )
        )
        db_session.add(
            Medication(
                patient_id=patient_small.id,
                drug_name="Tamoxifeno",
                dosage="20mg",
                frequency="1x/dia",
                is_active=True,
                started_at=date(2025, 2, 1),
            )
        )

        patient_large = _create_patient(db_session, patient_code="PAC-002", risk_flags=["multi_exame"])
        for index in range(50):
            _add_exam(
                db_session,
                patient_id=patient_large.id,
                exam_type=f"EXAME_{index:02d}",
                status=ExamStatus.PENDING if index % 2 == 0 else ExamStatus.COMPLETED,
                requested_at=date(2026, 1, 1) + timedelta(days=index),
                due_date=date(2026, 1, 15) + timedelta(days=index),
                completed_at=(date(2026, 1, 10) + timedelta(days=index)) if index % 2 == 1 else None,
                result_summary=f"Resultado sintético {index}" if index % 2 == 1 else None,
            )
        for diag_idx in range(3):
            db_session.add(
                Diagnosis(
                    patient_id=patient_large.id,
                    icd10_code=f"E28.{diag_idx}",
                    description=f"Diagnóstico sintético {diag_idx}",
                    is_active=True,
                    diagnosed_at=date(2025, 3, 1),
                )
            )
        for med_idx in range(3):
            db_session.add(
                Medication(
                    patient_id=patient_large.id,
                    drug_name=f"Medicamento_{med_idx}",
                    dosage="50mg",
                    frequency="1x/dia",
                    is_active=True,
                    started_at=date(2025, 4, 1),
                )
            )
        db_session.flush()
        db_session.expire_all()

        repo = PatientRepository(db_session)
        engine = db_session.get_bind()

        with count_sql_queries(engine) as queries_small:
            loaded_small = repo.get_with_clinical_data("PAC-001")
            assert loaded_small is not None
            small_exams_count = len(loaded_small.exams)
            small_diag_count = len(loaded_small.diagnoses)
            small_med_count = len(loaded_small.medications)

        db_session.expire_all()

        with count_sql_queries(engine) as queries_large:
            loaded_large = repo.get_with_clinical_data("PAC-002")
            assert loaded_large is not None
            large_exams_count = len(loaded_large.exams)
            large_diag_count = len(loaded_large.diagnoses)
            large_med_count = len(loaded_large.medications)

        assert small_exams_count == 1
        assert small_diag_count == 1
        assert small_med_count == 1
        assert large_exams_count == 50
        assert large_diag_count == 3
        assert large_med_count == 3
        assert 1 <= len(queries_small) <= 4
        assert 1 <= len(queries_large) <= 4
        assert len(queries_small) == len(queries_large)


class TestPatientNotFound:
    def test_get_with_clinical_data_returns_none_for_unknown_patient(
        self, db_session: Session
    ) -> None:
        repo = PatientRepository(db_session)
        assert repo.get_with_clinical_data("PAC-999") is None

    def test_get_with_clinical_data_returns_none_for_empty_code(
        self, db_session: Session
    ) -> None:
        repo = PatientRepository(db_session)
        assert repo.get_with_clinical_data("") is None

    def test_adapter_get_snapshot_raises_patient_not_found(
        self, db_session: Session
    ) -> None:
        from app.assistant.errors import PATIENT_NOT_FOUND_CODE, PatientNotFound
        from app.repositories.records_adapter import SqlPatientRecords

        adapter = SqlPatientRecords(db_session)
        with pytest.raises(PatientNotFound) as exc_info:
            adapter.get_snapshot("PAC-999")

        assert exc_info.value.code == PATIENT_NOT_FOUND_CODE
        assert exc_info.value.http_status == 404


class TestExamRepository:
    def test_list_pending_uses_default_limit_20_and_excludes_completed_or_cancelled(
        self, db_session: Session
    ) -> None:
        patient = _create_patient(db_session, patient_code="PAC-010")
        for idx in range(25):
            status = (
                ExamStatus.PENDING
                if idx % 3 == 0
                else (ExamStatus.SCHEDULED if idx % 3 == 1 else ExamStatus.OVERDUE)
            )
            _add_exam(
                db_session,
                patient_id=patient.id,
                exam_type=f"PEND_{idx:02d}",
                status=status,
                requested_at=date(2026, 4, 1) + timedelta(days=idx),
                due_date=date(2026, 5, 1) + timedelta(days=idx),
            )
        for done_idx in range(3):
            _add_exam(
                db_session,
                patient_id=patient.id,
                exam_type=f"DONE_{done_idx}",
                status=ExamStatus.COMPLETED,
                completed_at=date(2026, 5, 10),
                result_summary="Normal",
            )
        for cancel_idx in range(2):
            _add_exam(
                db_session,
                patient_id=patient.id,
                exam_type=f"CANCEL_{cancel_idx}",
                status=ExamStatus.CANCELLED,
            )
        db_session.flush()
        repo = ExamRepository(db_session)

        page_1_rows, page_1_total = repo.list_pending("PAC-010")
        page_2_rows, page_2_total = repo.list_pending("PAC-010", offset=20)

        assert page_1_total == 25
        assert len(page_1_rows) == DEFAULT_PAGE_LIMIT == 20
        assert all(
            row.status not in {ExamStatus.COMPLETED, ExamStatus.CANCELLED}
            for row in page_1_rows
        )
        assert page_2_total == 25
        assert len(page_2_rows) == 5

    def test_list_pending_clamps_limit_1000_to_100(self, db_session: Session) -> None:
        patient = _create_patient(db_session, patient_code="PAC-011")
        for idx in range(105):
            _add_exam(
                db_session,
                patient_id=patient.id,
                exam_type=f"EXAM_{idx:03d}",
                status=ExamStatus.PENDING,
                requested_at=date(2026, 1, 1) + timedelta(days=idx % 90),
                due_date=date(2026, 5, 1) + timedelta(days=idx % 90),
            )
        db_session.flush()
        repo = ExamRepository(db_session)

        rows, total = repo.list_pending("PAC-011", limit=1000)

        assert total == 105
        assert len(rows) == MAX_PAGE_LIMIT == 100

    def test_list_pending_returns_empty_for_unknown_or_clean_patient(
        self, db_session: Session
    ) -> None:
        patient = _create_patient(db_session, patient_code="PAC-012")
        _add_exam(
            db_session,
            patient_id=patient.id,
            exam_type="MAMOGRAFIA",
            status=ExamStatus.COMPLETED,
            completed_at=date(2026, 5, 1),
            result_summary="BI-RADS 2",
        )
        db_session.flush()
        repo = ExamRepository(db_session)

        rows_clean, total_clean = repo.list_pending("PAC-012")
        rows_unknown, total_unknown = repo.list_pending("PAC-999")

        assert rows_clean == [] and total_clean == 0
        assert rows_unknown == [] and total_unknown == 0

    def test_list_overdue_respects_reference_date_sla_and_pagination_clamp(
        self, db_session: Session
    ) -> None:
        patient = _create_patient(db_session, patient_code="PAC-013")
        sla_days = 30

        for idx in range(105):
            _add_exam(
                db_session,
                patient_id=patient.id,
                exam_type=f"OVERDUE_{idx:03d}",
                status=ExamStatus.PENDING if idx % 2 == 0 else ExamStatus.OVERDUE,
                requested_at=REFERENCE_DATE - timedelta(days=sla_days + 5 + (idx % 10)),
                due_date=REFERENCE_DATE - timedelta(days=1 + (idx % 10)),
            )

        _add_exam(
            db_session,
            patient_id=patient.id,
            exam_type="ON_TIME",
            status=ExamStatus.PENDING,
            requested_at=REFERENCE_DATE - timedelta(days=5),
            due_date=REFERENCE_DATE + timedelta(days=15),
        )
        _add_exam(
            db_session,
            patient_id=patient.id,
            exam_type="OLD_COMPLETED",
            status=ExamStatus.COMPLETED,
            requested_at=REFERENCE_DATE - timedelta(days=60),
            due_date=REFERENCE_DATE - timedelta(days=30),
            completed_at=REFERENCE_DATE - timedelta(days=25),
            result_summary="Concluído",
        )
        _add_exam(
            db_session,
            patient_id=patient.id,
            exam_type="OLD_CANCELLED",
            status=ExamStatus.CANCELLED,
            requested_at=REFERENCE_DATE - timedelta(days=60),
            due_date=REFERENCE_DATE - timedelta(days=30),
        )
        db_session.flush()
        repo = ExamRepository(db_session)

        default_rows, default_total = repo.list_overdue(
            reference_date=REFERENCE_DATE,
            sla_days=sla_days,
        )
        clamped_rows, clamped_total = repo.list_overdue(
            reference_date=REFERENCE_DATE,
            sla_days=sla_days,
            limit=1000,
        )

        assert default_total == 105
        assert len(default_rows) == DEFAULT_PAGE_LIMIT == 20
        assert clamped_total == 105
        assert len(clamped_rows) == MAX_PAGE_LIMIT == 100
        assert all(
            row.exam_type.startswith("OVERDUE_")
            and row.status not in {ExamStatus.COMPLETED, ExamStatus.CANCELLED}
            for row in clamped_rows
        )


class TestSuggestionRepository:
    def test_create_always_starts_as_pendente_validacao_medica(
        self, db_session: Session
    ) -> None:
        patient = _create_patient(db_session, patient_code="PAC-020")
        repo = SuggestionRepository(db_session)

        created = repo.create(
            patient_id=patient.id,
            thread_id="thr-sugg-001",
            suggestion_text="Solicitar biópsia core para achado BI-RADS 4.",
            citations=["protocolo_mama_v1#sec3"],
            model_used="qwen2.5-3b-qlora",
            trace_id="trace-sugg-001",
        )
        db_session.flush()
        db_session.expire_all()
        reloaded = db_session.get(CareSuggestion, created.id)

        assert reloaded is not None
        assert reloaded.status == SuggestionStatus.PENDENTE_VALIDACAO_MEDICA
        assert reloaded.requires_human_validation is True
        assert reloaded.reviewed_by is None
        assert reloaded.reviewed_at is None
        assert reloaded.citations == ["protocolo_mama_v1#sec3"]

    @pytest.mark.parametrize(
        "target_status,reviewer,comment",
        [
            (SuggestionStatus.APROVADA, "med-042", "Conduta alinhada ao protocolo."),
            (SuggestionStatus.REJEITADA, "med-099", "Paciente já realizou biópsia externa."),
        ],
    )
    def test_set_status_updates_decision_reviewer_and_timestamp(
        self,
        db_session: Session,
        target_status: SuggestionStatus,
        reviewer: str,
        comment: str,
    ) -> None:
        patient = _create_patient(db_session, patient_code="PAC-021")
        repo = SuggestionRepository(db_session)
        created = repo.create(
            patient_id=patient.id,
            thread_id=f"thr-{target_status.value.lower()}",
            suggestion_text="Avaliar ajuste terapêutico.",
        )
        db_session.flush()

        updated = repo.set_status(
            created.id,
            status=target_status,
            reviewed_by=reviewer,
            review_comment=comment,
        )
        db_session.flush()
        db_session.expire_all()
        reloaded = db_session.get(CareSuggestion, created.id)

        assert updated is not None
        assert reloaded is not None
        assert reloaded.status == target_status
        assert reloaded.reviewed_by == reviewer
        assert reloaded.reviewed_at is not None
        assert reloaded.review_comment == comment

    def test_set_status_returns_none_for_unknown_suggestion_id(
        self, db_session: Session
    ) -> None:
        repo = SuggestionRepository(db_session)
        assert (
            repo.set_status(
                uuid.uuid4(),
                status=SuggestionStatus.APROVADA,
                reviewed_by="med-001",
            )
            is None
        )


class TestAlertRepository:
    def test_create_many_is_idempotent_by_alert_key(self, db_session: Session) -> None:
        patient = _create_patient(db_session, patient_code="PAC-030")
        repo = AlertRepository(db_session)
        first_batch = [
            _build_alert(patient_id=patient.id, alert_key="PAC-030:OVERDUE:1"),
            _build_alert(patient_id=patient.id, alert_key="PAC-030:BIRADS4:2", severity=AlertSeverity.CRITICAL),
        ]
        second_batch_with_duplicate = [
            _build_alert(patient_id=patient.id, alert_key="PAC-030:OVERDUE:1"),
            _build_alert(patient_id=patient.id, alert_key="PAC-030:DRUG_INTERACTION:3"),
            _build_alert(patient_id=patient.id, alert_key="PAC-030:DRUG_INTERACTION:3"),
        ]

        repo.create_many(first_batch)
        db_session.flush()
        repo.create_many(second_batch_with_duplicate)
        db_session.flush()
        empty_result = repo.create_many([])
        rows, total = repo.list(limit=20, offset=0)

        assert empty_result == []
        assert total == 3
        assert len(rows) == 3
        assert {row.alert_key for row in rows} == {
            "PAC-030:OVERDUE:1",
            "PAC-030:BIRADS4:2",
            "PAC-030:DRUG_INTERACTION:3",
        }

    def test_list_paginates_default_20_and_clamps_limit_1000_to_100(
        self, db_session: Session
    ) -> None:
        patient = _create_patient(db_session, patient_code="PAC-031")
        repo = AlertRepository(db_session)
        alerts = [
            _build_alert(
                patient_id=patient.id,
                alert_key=f"PAC-031:ALERT:{idx:03d}",
                title=f"Alerta {idx:03d}",
            )
            for idx in range(105)
        ]
        repo.create_many(alerts)
        db_session.flush()

        default_rows, default_total = repo.list()
        clamped_rows, clamped_total = repo.list(limit=1000, offset=0)
        tail_rows, tail_total = repo.list(limit=20, offset=100)

        assert default_total == 105
        assert len(default_rows) == DEFAULT_PAGE_LIMIT == 20
        assert clamped_total == 105
        assert len(clamped_rows) == MAX_PAGE_LIMIT == 100
        assert tail_total == 105
        assert len(tail_rows) == 5

    def test_list_filters_by_patient_code_and_unresolved_only(
        self, db_session: Session
    ) -> None:
        pac_a = _create_patient(db_session, patient_code="PAC-032")
        pac_b = _create_patient(db_session, patient_code="PAC-033")
        repo = AlertRepository(db_session)
        repo.create_many(
            [
                _build_alert(patient_id=pac_a.id, alert_key="A:1", is_resolved=False),
                _build_alert(patient_id=pac_a.id, alert_key="A:2", is_resolved=True),
                _build_alert(patient_id=pac_b.id, alert_key="B:1", is_resolved=False),
            ]
        )
        db_session.flush()

        rows, total = repo.list(patient_code="PAC-032", unresolved_only=True)

        assert total == 1
        assert len(rows) == 1
        assert rows[0].alert_key == "A:1"


class TestAuditRepository:
    def test_audit_repository_is_strictly_append_only(self) -> None:
        assert hasattr(AuditRepository, "append")
        assert hasattr(AuditRepository, "list")
        assert not hasattr(AuditRepository, "update")
        assert not hasattr(AuditRepository, "delete")
        assert not hasattr(AuditRepository, "remove")
        assert not hasattr(AuditEventRow, "updated_at")

    def test_append_and_list_by_trace_id_with_pagination_and_clamp(
        self, db_session: Session
    ) -> None:
        repo = AuditRepository(db_session)
        for idx in range(105):
            repo.append(
                trace_id="trace-main",
                event_type="ASSISTANT_STEP",
                actor_id="system",
                actor_role="SYSTEM",
                patient_code="PAC-040",
                payload={"step": idx},
            )
        for idx in range(3):
            repo.append(
                trace_id="trace-other",
                event_type="SUGGESTION_REVIEWED",
                actor_id="med-007",
                actor_role="MEDICO",
                patient_code="PAC-040",
                payload={"decision": "APROVADA", "seq": idx},
            )
        db_session.flush()

        default_rows, default_total = repo.list(trace_id="trace-main")
        clamped_rows, clamped_total = repo.list(trace_id="trace-main", limit=1000, offset=0)
        other_rows, other_total = repo.list(trace_id="trace-other")

        assert default_total == 105
        assert len(default_rows) == DEFAULT_PAGE_LIMIT == 20
        assert all(row.trace_id == "trace-main" for row in default_rows)
        assert clamped_total == 105
        assert len(clamped_rows) == MAX_PAGE_LIMIT == 100
        assert other_total == 3
        assert len(other_rows) == 3
        assert all(row.trace_id == "trace-other" for row in other_rows)


class TestSqlInjectionProtection:
    def test_patient_lookup_treats_drop_table_payload_as_literal(
        self, db_session: Session
    ) -> None:
        _create_patient(db_session, patient_code="PAC-001")
        repo = PatientRepository(db_session)
        malicious_payload = "PAC-001'; DROP TABLE patients;--"

        injected_result = repo.get_with_clinical_data(malicious_payload)
        intact_patient = repo.get_with_clinical_data("PAC-001")

        assert injected_result is None
        assert intact_patient is not None
        assert intact_patient.patient_code == "PAC-001"

    def test_exam_and_audit_queries_treat_tautology_payload_as_literal(
        self, db_session: Session
    ) -> None:
        patient = _create_patient(db_session, patient_code="PAC-001")
        _add_exam(db_session, patient_id=patient.id, status=ExamStatus.PENDING)
        audit_repo = AuditRepository(db_session)
        audit_repo.append(
            trace_id="trace-safe",
            event_type="QUERY",
            actor_id="med-001",
            actor_role="MEDICO",
            patient_code="PAC-001",
            payload={},
        )
        db_session.flush()
        exam_repo = ExamRepository(db_session)
        tautology = "PAC-001' OR '1'='1"

        exam_rows, exam_total = exam_repo.list_pending(tautology)
        audit_rows, audit_total = audit_repo.list(trace_id="' OR '1'='1")

        assert exam_rows == [] and exam_total == 0
        assert audit_rows == [] and audit_total == 0


class TestDataOriginAndPrivacyConstraints:
    def test_patient_data_origin_defaults_to_synthetic(self, db_session: Session) -> None:
        patient = _create_patient(db_session, patient_code="PAC-050")
        assert patient.data_origin == "synthetic"

    @pytest.mark.parametrize("invalid_origin", ["real", "production", "anonymized", ""])
    def test_patient_data_origin_check_constraint_rejects_non_synthetic(
        self, db_session: Session, invalid_origin: str
    ) -> None:
        patient = Patient(
            patient_code="PAC-051",
            birth_year=1982,
            sex="F",
            data_origin=invalid_origin,
        )
        db_session.add(patient)

        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()

    def test_patient_table_has_no_direct_pii_columns(self) -> None:
        columns = set(Patient.__table__.columns.keys())
        assert columns.isdisjoint(FORBIDDEN_DIRECT_PII_COLUMNS)


@pytest.mark.integration
class TestPostgresRepositoriesIntegration:
    def test_postgres_anti_n_plus_1_and_synthetic_constraint_and_alert_idempotency(
        self, postgres_session: Session
    ) -> None:
        bind = postgres_session.get_bind()
        Base.metadata.create_all(bind)

        patient = _create_patient(postgres_session, patient_code="PAC-901")
        for idx in range(50):
            _add_exam(
                postgres_session,
                patient_id=patient.id,
                exam_type=f"PG_EXAM_{idx:02d}",
                status=ExamStatus.PENDING,
            )
        postgres_session.flush()
        postgres_session.expire_all()

        patient_repo = PatientRepository(postgres_session)
        with count_sql_queries(bind.engine) as queries:
            loaded = patient_repo.get_with_clinical_data("PAC-901")
            assert loaded is not None
            exams_count = len(loaded.exams)

        alert_repo = AlertRepository(postgres_session)
        alert_repo.create_many([_build_alert(patient_id=patient.id, alert_key="PG:IDEMP:1")])
        alert_repo.create_many([_build_alert(patient_id=patient.id, alert_key="PG:IDEMP:1")])
        postgres_session.flush()
        alert_rows, alert_total = alert_repo.list(patient_code="PAC-901")

        assert exams_count == 50
        assert 1 <= len(queries) <= 4
        assert alert_total == 1
        assert len(alert_rows) == 1

        invalid_patient = Patient(
            patient_code="PAC-902",
            birth_year=1990,
            sex="F",
            data_origin="real",
        )
        postgres_session.add(invalid_patient)
        with pytest.raises(IntegrityError):
            postgres_session.flush()
        postgres_session.rollback()
