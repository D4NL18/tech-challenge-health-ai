"""
==================================================================================================
TESTES DE CONTRATO (TDD First): PatientRecordsPort via SqlPatientRecords (Fase F4 — R2)
==================================================================================================
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from pydantic import ValidationError

from app.assistant.errors import PATIENT_NOT_FOUND_CODE
from app.assistant.ports import PatientRecordsPort
from app.assistant.schemas.records import (
    DEFAULT_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    AlertDraft,
    AlertSeverity,
    CareSuggestionItem,
    ClinicalAlertItem,
    Page,
    PatientSnapshot,
    PendingExam,
    SuggestionDecision,
    SuggestionDraft,
    SuggestionStatus,
)
from app.core.pii_patterns import matches_any_pii

ALLOWED_SNAPSHOT_FIELDS: frozenset[str] = frozenset({
    "patient_code",
    "birth_year",
    "sex",
    "active_diagnoses",
    "pending_exams",
    "recent_results",
    "active_medications",
    "risk_flags",
})

FORBIDDEN_PII_AND_INTERNAL_KEYS: frozenset[str] = frozenset({
    "full_name",
    "name",
    "patient_name",
    "social_name",
    "mother_name",
    "cpf",
    "rg",
    "cns",
    "ssn",
    "national_id",
    "email",
    "phone",
    "mobile",
    "whatsapp",
    "address",
    "street",
    "cep",
    "zip_code",
    "city",
    "neighborhood",
    "birth_date",
    "date_of_birth",
    "dob",
    "doctor_name",
    "crm",
    "professional_email",
    "scenario_label",
    "data_origin",
})


def _collect_keys(payload: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(payload, dict):
        for key, value in payload.items():
            keys.add(str(key))
            keys.update(_collect_keys(value))
    elif isinstance(payload, (list, tuple)):
        for item in payload:
            keys.update(_collect_keys(item))
    return keys


def _iter_strings(payload: Any) -> Iterator[str]:
    if isinstance(payload, str):
        yield payload
    elif isinstance(payload, dict):
        for value in payload.values():
            yield from _iter_strings(value)
    elif isinstance(payload, (list, tuple)):
        for item in payload:
            yield from _iter_strings(item)


@pytest.fixture
def records_port(sqlite_session) -> PatientRecordsPort:
    from app.db.models import Base
    from app.db.seed import seed_database
    from app.repositories.records_adapter import SqlPatientRecords

    Base.metadata.create_all(sqlite_session.get_bind())
    seed_database(sqlite_session)
    return SqlPatientRecords(sqlite_session)


def test_sql_patient_records_implements_patient_records_port_protocol(records_port) -> None:
    assert isinstance(records_port, PatientRecordsPort) is True


def test_get_snapshot_returns_strictly_minimized_patient_snapshot(records_port) -> None:
    patient_code = "PAC-001"
    snapshot = records_port.get_snapshot(patient_code)
    serialized = snapshot.model_dump()
    all_keys = _collect_keys(serialized)
    leaked_pii = [text for text in _iter_strings(serialized) if matches_any_pii(text)]

    assert isinstance(snapshot, PatientSnapshot)
    assert snapshot.patient_code == patient_code
    assert set(serialized.keys()) == ALLOWED_SNAPSHOT_FIELDS
    assert all_keys.isdisjoint(FORBIDDEN_PII_AND_INTERNAL_KEYS)
    assert leaked_pii == []


@pytest.mark.parametrize(
    ("forbidden_field", "forbidden_value"),
    [
        ("full_name", "Maria da Silva"),
        ("cpf", "123.456.789-09"),
        ("cns", "898 0012 3456 7891"),
        ("email", "paciente@example.com"),
        ("phone", "(11) 98888-7777"),
        ("address", "Rua das Flores, 123"),
        ("birth_date", "1985-03-12"),
        ("scenario_label", "overdue_exam"),
    ],
)
def test_patient_snapshot_forbids_extra_fields(
    forbidden_field: str,
    forbidden_value: str,
) -> None:
    payload: dict[str, Any] = {
        "patient_code": "PAC-001",
        "birth_year": 1978,
        "sex": "F",
        forbidden_field: forbidden_value,
    }
    with pytest.raises(ValidationError) as exc_info:
        PatientSnapshot(**payload)
    assert any(error["type"] == "extra_forbidden" for error in exc_info.value.errors())


@pytest.mark.parametrize("invalid_code", ["", "PAC-1", "PAC-12", "12345", "Maria Silva"])
def test_patient_snapshot_rejects_invalid_patient_code(invalid_code: str) -> None:
    payload = {
        "patient_code": invalid_code,
        "birth_year": 1980,
        "sex": "F",
    }
    with pytest.raises(ValidationError):
        PatientSnapshot(**payload)


def test_get_snapshot_unknown_patient_raises_patient_not_found(records_port) -> None:
    from app.assistant.errors import PatientNotFound

    with pytest.raises(PatientNotFound) as exc_info:
        records_port.get_snapshot("PAC-999")

    error = exc_info.value
    assert error.code == PATIENT_NOT_FOUND_CODE
    assert error.code == "AST-404"
    assert error.http_status == 404
    assert error.to_payload()["code"] == "AST-404"


def test_list_pending_exams_unknown_patient_raises_patient_not_found(records_port) -> None:
    from app.assistant.errors import PatientNotFound

    with pytest.raises(PatientNotFound) as exc_info:
        records_port.list_pending_exams("PAC-999", limit=DEFAULT_PAGE_LIMIT, offset=0)

    assert exc_info.value.code == "AST-404"
    assert exc_info.value.http_status == 404


def test_list_pending_exams_clamps_limit_and_returns_valid_page(records_port) -> None:
    page = records_port.list_pending_exams("PAC-001", limit=1000)

    assert isinstance(page, Page)
    assert page.limit <= MAX_PAGE_LIMIT
    assert page.limit == MAX_PAGE_LIMIT
    assert page.offset == 0
    assert page.total >= len(page.items)
    assert len(page.items) >= 1
    assert all(isinstance(item, PendingExam) for item in page.items)


def test_list_pending_exams_defaults_and_offset_beyond_total(records_port) -> None:
    default_page = records_port.list_pending_exams("PAC-001")
    empty_tail_page = records_port.list_pending_exams("PAC-001", limit=10, offset=9999)

    assert default_page.limit == DEFAULT_PAGE_LIMIT
    assert default_page.total >= len(default_page.items)
    assert empty_tail_page.items == []
    assert empty_tail_page.total == default_page.total
    assert empty_tail_page.offset == 9999


def test_save_suggestion_starts_pending_and_transitions_to_approved(
    records_port,
    sqlite_session,
) -> None:
    from sqlalchemy import select
    from app.db.models import CareSuggestion

    draft = SuggestionDraft(
        patient_code="PAC-001",
        content="Priorizar agendamento de exame pendente conforme protocolo vigente.",
        citations=["protocolo-rastreamento-mamografia-2025"],
        model_id="qwen2.5-3b-qlora",
        trace_id="trace-contract-001",
    )
    thread_id = "thr-contract-approve-001"

    suggestion_id = records_port.save_suggestion(draft, thread_id=thread_id)
    persisted_before = sqlite_session.execute(
        select(CareSuggestion).where(CareSuggestion.thread_id == thread_id)
    ).scalar_one()

    decision = SuggestionDecision(
        suggestion_id=suggestion_id,
        status=SuggestionStatus.APROVADA,
        reviewed_by="med-001",
        comment="Conduta validada após revisão do prontuário.",
    )
    updated = records_port.set_suggestion_status(decision)

    assert isinstance(suggestion_id, str)
    assert len(suggestion_id) > 0
    assert str(persisted_before.status) == SuggestionStatus.PENDENTE_VALIDACAO_MEDICA
    assert persisted_before.requires_human_validation is True
    assert isinstance(updated, CareSuggestionItem)
    assert updated.suggestion_id == suggestion_id
    assert updated.patient_code == "PAC-001"
    assert updated.thread_id == thread_id
    assert updated.status == SuggestionStatus.APROVADA
    assert updated.reviewed_by == "med-001"
    assert updated.review_comment == "Conduta validada após revisão do prontuário."
    assert updated.reviewed_at is not None


def test_save_suggestion_transitions_to_rejected_with_reviewer(records_port) -> None:
    draft = SuggestionDraft(
        patient_code="PAC-006",
        content="Sugestão de conduta complementar sujeita a revisão clínica.",
        citations=["diretriz-birads-4"],
    )
    thread_id = "thr-contract-reject-001"

    suggestion_id = records_port.save_suggestion(draft, thread_id=thread_id)
    decision = SuggestionDecision(
        suggestion_id=suggestion_id,
        status=SuggestionStatus.REJEITADA,
        reviewed_by="med-002",
        comment="Conduta já definida em consulta especializada.",
    )
    updated = records_port.set_suggestion_status(decision)

    assert isinstance(updated, CareSuggestionItem)
    assert updated.suggestion_id == suggestion_id
    assert updated.status == SuggestionStatus.REJEITADA
    assert updated.reviewed_by == "med-002"
    assert updated.reviewed_at is not None


def test_save_suggestion_unknown_patient_raises_patient_not_found(records_port) -> None:
    from app.assistant.errors import PatientNotFound

    draft = SuggestionDraft(
        patient_code="PAC-999",
        content="Conduta para paciente inexistente.",
    )
    with pytest.raises(PatientNotFound) as exc_info:
        records_port.save_suggestion(draft, thread_id="thr-contract-missing-999")

    assert exc_info.value.code == "AST-404"
    assert exc_info.value.http_status == 404


def test_create_alerts_persists_and_list_alerts_returns_paginated_page(records_port) -> None:
    drafts = [
        AlertDraft(
            patient_code="PAC-001",
            severity=AlertSeverity.HIGH,
            rule_code="OVERDUE_EXAM_SLA",
            title="Exame pendente acima do SLA",
            description="Exame solicitado permanece sem conclusão após prazo institucional.",
            thread_id="thr-alert-001",
        ),
        AlertDraft(
            patient_code="PAC-006",
            severity=AlertSeverity.CRITICAL,
            rule_code="BIRADS_4_NO_CONDUCT",
            title="BI-RADS 4 sem conduta registrada",
            description="Laudo de mamografia categoria BI-RADS 4 requer avaliação prioritária.",
            thread_id="thr-alert-002",
        ),
    ]

    created_ids = records_port.create_alerts(drafts)
    page = records_port.list_alerts(limit=20, offset=0)
    filtered_page = records_port.list_alerts(
        limit=20,
        offset=0,
        patient_code="PAC-001",
        unresolved_only=True,
    )
    clamped_page = records_port.list_alerts(limit=1000, offset=0)

    assert isinstance(created_ids, list)
    assert len(created_ids) == 2
    assert len(set(created_ids)) == 2
    assert all(isinstance(alert_id, str) and len(alert_id) > 0 for alert_id in created_ids)

    assert isinstance(page, Page)
    assert page.limit == 20
    assert page.offset == 0
    assert page.total >= 2
    assert all(isinstance(item, ClinicalAlertItem) for item in page.items)
    returned_ids = {item.alert_id for item in page.items}
    assert set(created_ids).issubset(returned_ids)

    assert filtered_page.total >= 1
    assert all(item.patient_code == "PAC-001" and item.resolved is False for item in filtered_page.items)
    assert clamped_page.limit <= MAX_PAGE_LIMIT


def test_create_alerts_empty_list_returns_empty_list(records_port) -> None:
    assert records_port.create_alerts([]) == []
