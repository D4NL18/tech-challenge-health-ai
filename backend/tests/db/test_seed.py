"""
==================================================================================================
TESTES DE SEEDS SINTÉTICOS E AUDITORIA DE PII (TDD First — Fase F4, R2)
==================================================================================================
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from pydantic import BaseModel
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.assistant.schemas.records import PATIENT_CODE_PATTERN
from app.core.pii_patterns import PII_PATTERNS, matches_any_pii

MIN_SEED_PATIENTS = 30

REQUIRED_SCENARIO_LABELS: frozenset[str] = frozenset({
    "overdue_exam",
    "birads4_no_conduct",
    "birads2_up_to_date",
    "sop_spironolactone_potassium",
    "tamoxifen_fluoxetine",
    "no_pending_issues",
    "combined_high_risk",
})

_ISO_SQL_DATE_OR_TS = re.compile(
    r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)?$"
)
_SQL_STRING_LITERAL = re.compile(r"'((?:''|[^'])*)'")


def _extract_field(record: Any, field_name: str) -> Any:
    if isinstance(record, Mapping):
        return record[field_name]
    return getattr(record, field_name)


def _normalize_scenarios(raw_scenarios: Any) -> list[Any]:
    if isinstance(raw_scenarios, Mapping):
        return list(raw_scenarios.values())
    if isinstance(raw_scenarios, Sequence) and not isinstance(raw_scenarios, (str, bytes)):
        return list(raw_scenarios)
    raise TypeError(f"Tipo inesperado para SEED_SCENARIOS: {type(raw_scenarios).__name__}")


def _iter_strings(obj: Any, path: str = "SEED_SCENARIOS") -> Iterator[tuple[str, str]]:
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, Mapping):
        for key, value in obj.items():
            yield from _iter_strings(value, f"{path}.{key}")
    elif dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        for field in dataclasses.fields(obj):
            yield from _iter_strings(getattr(obj, field.name), f"{path}.{field.name}")
    elif isinstance(obj, BaseModel):
        for key, value in obj.model_dump().items():
            yield from _iter_strings(value, f"{path}.{key}")
    elif isinstance(obj, (list, tuple, set, frozenset)):
        for index, item in enumerate(obj):
            yield from _iter_strings(item, f"{path}[{index}]")


def _find_pii_labels(text: str) -> list[str]:
    return [label for label, pattern in PII_PATTERNS.items() if pattern.search(text)]


def _count_entities(session: Session) -> dict[str, int]:
    from app.db.models import Diagnosis, Exam, Medication, Patient

    return {
        "patients": session.execute(select(func.count()).select_from(Patient)).scalar_one(),
        "exams": session.execute(select(func.count()).select_from(Exam)).scalar_one(),
        "diagnoses": session.execute(select(func.count()).select_from(Diagnosis)).scalar_one(),
        "medications": session.execute(select(func.count()).select_from(Medication)).scalar_one(),
    }


def _build_fresh_sqlite_session() -> tuple[Any, Session]:
    from app.db.models import Base

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return engine, Session(bind=engine)


def test_seed_scenarios_has_at_least_30_patients_and_covers_all_required_labels() -> None:
    from app.db.seed import SEED_SCENARIOS

    scenarios = _normalize_scenarios(SEED_SCENARIOS)
    patient_codes = [_extract_field(item, "patient_code") for item in scenarios]
    scenario_labels = {_extract_field(item, "scenario_label") for item in scenarios}

    assert len(scenarios) >= MIN_SEED_PATIENTS
    assert len(set(patient_codes)) == len(patient_codes)
    assert all(PATIENT_CODE_PATTERN.fullmatch(code) for code in patient_codes)
    assert "PAC-001" in patient_codes
    assert "PAC-030" in patient_codes
    assert REQUIRED_SCENARIO_LABELS.issubset(scenario_labels)


def test_seed_database_is_idempotent_and_marks_all_patients_synthetic(sqlite_session) -> None:
    from app.db.models import Base, Patient
    from app.db.seed import seed_database

    Base.metadata.create_all(sqlite_session.get_bind())

    seed_database(sqlite_session)
    counts_after_first = _count_entities(sqlite_session)

    seed_database(sqlite_session)
    counts_after_second = _count_entities(sqlite_session)

    data_origins = set(sqlite_session.execute(select(Patient.data_origin)).scalars().all())

    assert counts_after_first["patients"] >= MIN_SEED_PATIENTS
    assert counts_after_first["exams"] > 0
    assert counts_after_first["diagnoses"] > 0
    assert counts_after_first["medications"] > 0
    assert counts_after_second == counts_after_first
    assert data_origins == {"synthetic"}


def test_seed_database_is_deterministic_across_independent_sessions() -> None:
    from app.db.models import Patient
    from app.db.seed import seed_database

    engine_a, session_a = _build_fresh_sqlite_session()
    engine_b, session_b = _build_fresh_sqlite_session()

    try:
        seed_database(session_a)
        seed_database(session_b)

        counts_a = _count_entities(session_a)
        counts_b = _count_entities(session_b)

        patients_a = session_a.execute(
            select(
                Patient.patient_code,
                Patient.birth_year,
                Patient.sex,
                Patient.scenario_label,
            ).order_by(Patient.patient_code)
        ).all()
        patients_b = session_b.execute(
            select(
                Patient.patient_code,
                Patient.birth_year,
                Patient.sex,
                Patient.scenario_label,
            ).order_by(Patient.patient_code)
        ).all()

        assert counts_a == counts_b
        assert patients_a == patients_b
    finally:
        session_a.close()
        engine_a.dispose()
        session_b.close()
        engine_b.dispose()


def test_seed_scenarios_contain_zero_pii_or_free_text_dates() -> None:
    from app.db.seed import SEED_SCENARIOS

    violations: list[tuple[str, list[str]]] = []
    for path, text in _iter_strings(SEED_SCENARIOS):
        if matches_any_pii(text):
            violations.append((path, _find_pii_labels(text)))

    assert violations == [], f"Vazamento de PII detectado em SEED_SCENARIOS: {violations}"


def test_export_sql_is_deterministic_and_free_of_pii() -> None:
    from app.db.seed import export_sql

    non_date_patterns = {
        label: pattern for label, pattern in PII_PATTERNS.items() if label != "DATA"
    }

    sql_first = export_sql()
    sql_second = export_sql()

    global_non_date_hits = [
        label for label, pattern in non_date_patterns.items() if pattern.search(sql_first)
    ]

    comment_hits: list[tuple[int, list[str]]] = []
    for line_number, line in enumerate(sql_first.splitlines(), start=1):
        stripped = line.lstrip()
        if stripped.startswith("--") and matches_any_pii(stripped):
            comment_hits.append((line_number, _find_pii_labels(stripped)))

    literal_hits: list[tuple[int, list[str]]] = []
    for match_index, match in enumerate(_SQL_STRING_LITERAL.finditer(sql_first)):
        literal_value = match.group(1).replace("''", "'")
        if _ISO_SQL_DATE_OR_TS.fullmatch(literal_value):
            continue
        if matches_any_pii(literal_value):
            literal_hits.append((match_index, _find_pii_labels(literal_value)))

    assert isinstance(sql_first, str)
    assert "INSERT INTO" in sql_first.upper()
    assert sql_first == sql_second
    assert global_non_date_hits == [], f"PII encontrada no SQL exportado: {global_non_date_hits}"
    assert comment_hits == [], f"PII/data encontrada em comentários SQL: {comment_hits}"
    assert literal_hits == [], f"PII/data em texto livre encontrada em literais SQL: {literal_hits}"
