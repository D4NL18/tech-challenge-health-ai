"""
==================================================================================================
MÓDULO: app/db/seed.py — Seeds sintéticos determinísticos e exportação SQL (F4)
==================================================================================================
Objetivo:
    Gerar e popular de forma 100% determinística e idempotente os 32 prontuários sintéticos
    rotulados (`PAC-001`…`PAC-032`) cobrindo os 7 cenários clínicos de referência das Fases F4,
    F8 e F10, sem qualquer dado pessoal (PII) nem datas em texto livre (RIPD 25.3 / P-043).

Uso via CLI:
    python -m app.db.seed                      # popula o banco (idempotente)
    python -m app.db.seed --export-sql         # imprime SQL determinístico em stdout
    python -m app.db.seed --export-sql --output <caminho>
==================================================================================================
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Final

from app.core.pii_patterns import matches_any_pii

_SEED_NAMESPACE: Final[uuid.UUID] = uuid.UUID("7f3c9b12-4a2e-5f10-8b2d-9c4e1a6b7d01")
_BASE_REF_DATE: Final[date] = date(2026, 6, 15)


@dataclass(frozen=True)
class EncounterSeed:
    """Atendimento clínico sintético associado a uma paciente."""

    key: str
    encounter_type: str
    department: str
    occurred_at: datetime
    chief_complaint: str


@dataclass(frozen=True)
class ExamSeed:
    """Exame clínico sintético associado a uma paciente."""

    key: str
    exam_type: str
    status: str
    requested_at: date
    due_date: date | None = None
    completed_at: date | None = None
    result_category: str | None = None
    birads_category: int | None = None
    result_summary: str | None = None
    has_conduct: bool = False
    encounter_key: str | None = None


@dataclass(frozen=True)
class DiagnosisSeed:
    """Diagnóstico estruturado (CID-10) associado a uma paciente."""

    key: str
    icd10_code: str
    description: str
    diagnosed_at: date
    is_active: bool = True
    encounter_key: str | None = None


@dataclass(frozen=True)
class MedicationSeed:
    """Medicação estruturada associada a uma paciente."""

    key: str
    drug_name: str
    dosage: str
    started_at: date
    frequency: str = "1x/dia"
    route: str = "ORAL"
    is_active: bool = True
    ended_at: date | None = None
    encounter_key: str | None = None


@dataclass(frozen=True)
class PatientScenarioSeed:
    """Cenário completo de prontuário sintético (sem PII direta, data_origin='synthetic')."""

    patient_code: str
    birth_year: int
    sex: str
    scenario_label: str
    risk_flags: tuple[str, ...] = ()
    data_origin: str = "synthetic"
    encounters: tuple[EncounterSeed, ...] = field(default_factory=tuple)
    exams: tuple[ExamSeed, ...] = field(default_factory=tuple)
    diagnoses: tuple[DiagnosisSeed, ...] = field(default_factory=tuple)
    medications: tuple[MedicationSeed, ...] = field(default_factory=tuple)


def _deterministic_uuid(kind: str, patient_code: str, key: str = "") -> uuid.UUID:
    """
    Gera UUIDv5 determinístico para garantir idempotência entre execuções e ambientes,
    evitando colisões acidentais de dígitos hexadecimais com padrões de PII (RIPD 25.3).
    """
    salt = 0
    while True:
        token = f"healthai:f4:{kind}:{patient_code}:{key}:{salt}"
        candidate = uuid.uuid5(_SEED_NAMESPACE, token)
        if not matches_any_pii(str(candidate)):
            return candidate
        salt += 1


def _utc(year: int, month: int, day: int, hour: int = 10) -> datetime:
    return datetime(year, month, day, hour, 0, 0, tzinfo=timezone.utc)


def _build_overdue_exam_scenarios() -> list[PatientScenarioSeed]:
    """PAC-001..PAC-005: exame pendente/atrasado acima do SLA clínico."""
    specs = [
        ("PAC-001", 1974, "MAMOGRAFIA_BILATERAL", "OVERDUE", 55, "N60.1", "Mastopatia fibrocistica difusa"),
        ("PAC-002", 1969, "ULTRASSONOGRAFIA_MAMARIA", "OVERDUE", 48, "Z12.3", "Rastreamento especial de neoplasia da mama"),
        ("PAC-003", 1978, "RESSONANCIA_MAMARIA", "PENDING", 42, "Z80.3", "Historia familiar de neoplasia maligna da mama"),
        ("PAC-004", 1965, "MAMOGRAFIA_BILATERAL", "OVERDUE", 62, "N63", "Nodulo mamario nao especificado em investigacao"),
        ("PAC-005", 1981, "BIOPSIA_CORE_MAMA", "OVERDUE", 38, "N64.5", "Outros sinais e sintomas na mama em investigacao"),
    ]
    scenarios: list[PatientScenarioSeed] = []
    for idx, (code, birth_year, exam_type, status, days_overdue, icd10, desc) in enumerate(specs, start=1):
        due = _BASE_REF_DATE - timedelta(days=days_overdue)
        requested = due - timedelta(days=20)
        enc_dt = _utc(requested.year, requested.month, requested.day, 9 + (idx % 4))
        scenarios.append(
            PatientScenarioSeed(
                patient_code=code,
                birth_year=birth_year,
                sex="F",
                scenario_label="overdue_exam",
                risk_flags=("OVERDUE_EXAM",),
                encounters=(
                    EncounterSeed(
                        key="enc-1",
                        encounter_type="AMBULATORIAL",
                        department="MASTOLOGIA",
                        occurred_at=enc_dt,
                        chief_complaint="Seguimento ambulatorial com solicitacao de exame de imagem mamaria.",
                    ),
                ),
                exams=(
                    ExamSeed(
                        key="ex-1",
                        exam_type=exam_type,
                        status=status,
                        requested_at=requested,
                        due_date=due,
                        completed_at=None,
                        result_category=None,
                        birads_category=None,
                        result_summary=None,
                        has_conduct=False,
                        encounter_key="enc-1",
                    ),
                ),
                diagnoses=(
                    DiagnosisSeed(
                        key="dx-1",
                        icd10_code=icd10,
                        description=desc,
                        diagnosed_at=requested,
                        is_active=True,
                        encounter_key="enc-1",
                    ),
                ),
                medications=(),
            )
        )
    return scenarios


def _build_birads4_no_conduct_scenarios() -> list[PatientScenarioSeed]:
    """PAC-006..PAC-010: exame BI-RADS 4/5 concluído sem conduta registrada."""
    specs = [
        ("PAC-006", 1971, "MAMOGRAFIA_BILATERAL", 4, "BIRADS_4", "Microcalcificacoes pleomorficas agrupadas em quadrante superior externo."),
        ("PAC-007", 1967, "ULTRASSONOGRAFIA_MAMARIA", 4, "BIRADS_4", "Nodulo hipoecogenico irregular com margens espiculadas em mama esquerda."),
        ("PAC-008", 1975, "MAMOGRAFIA_BILATERAL", 4, "BIRADS_4", "Assimetria focal densa com distorcao arquitetural suspeita."),
        ("PAC-009", 1962, "RESSONANCIA_MAMARIA", 4, "BIRADS_4", "Realce nao nodular segmentar com curva cinetica tipo washout."),
        ("PAC-010", 1964, "MAMOGRAFIA_BILATERAL", 5, "BIRADS_5", "Nodulo espiculado de alta densidade altamente sugestivo de malignidade."),
    ]
    scenarios: list[PatientScenarioSeed] = []
    for idx, (code, birth_year, exam_type, birads, category, summary) in enumerate(specs, start=1):
        completed = _BASE_REF_DATE - timedelta(days=7 + idx * 3)
        requested = completed - timedelta(days=14)
        enc_dt = _utc(requested.year, requested.month, requested.day, 10)
        scenarios.append(
            PatientScenarioSeed(
                patient_code=code,
                birth_year=birth_year,
                sex="F",
                scenario_label="birads4_no_conduct",
                risk_flags=("CRITICAL_BIRADS", "NO_CONDUCT_REGISTERED"),
                encounters=(
                    EncounterSeed(
                        key="enc-1",
                        encounter_type="AMBULATORIAL",
                        department="MASTOLOGIA",
                        occurred_at=enc_dt,
                        chief_complaint="Avaliacao de achado palpavel em mama com solicitacao de imagem.",
                    ),
                ),
                exams=(
                    ExamSeed(
                        key="ex-1",
                        exam_type=exam_type,
                        status="COMPLETED",
                        requested_at=requested,
                        due_date=completed,
                        completed_at=completed,
                        result_category=category,
                        birads_category=birads,
                        result_summary=summary,
                        has_conduct=False,
                        encounter_key="enc-1",
                    ),
                ),
                diagnoses=(
                    DiagnosisSeed(
                        key="dx-1",
                        icd10_code="N63",
                        description="Nodulo mamario suspeito aguardando definicao de biopsia",
                        diagnosed_at=completed,
                        is_active=True,
                        encounter_key="enc-1",
                    ),
                ),
                medications=(),
            )
        )
    return scenarios


def _build_birads2_up_to_date_scenarios() -> list[PatientScenarioSeed]:
    """PAC-011..PAC-015: mamografia BI-RADS 2 concluída com conduta registrada e em dia."""
    birth_years = [1972, 1976, 1968, 1979, 1970]
    summaries = [
        "Achados mamograficos benignos estaveis; calcificacoes vasculares tipicas.",
        "Cisto simples bem circunscrito sem alteracoes suspeitas.",
        "Fibroadenoma calcificado estavel em comparacao com controle anterior.",
        "Parenquima mamario heterogeneo com achados exclusivamente benignos.",
        "Linfonodo intramamario tipico de aspecto benigno preservado.",
    ]
    scenarios: list[PatientScenarioSeed] = []
    for idx, (birth_year, summary) in enumerate(zip(birth_years, summaries, strict=True), start=11):
        code = f"PAC-{idx:03d}"
        completed = _BASE_REF_DATE - timedelta(days=25 + (idx - 10) * 5)
        requested = completed - timedelta(days=12)
        enc_dt = _utc(completed.year, completed.month, completed.day, 14)
        scenarios.append(
            PatientScenarioSeed(
                patient_code=code,
                birth_year=birth_year,
                sex="F",
                scenario_label="birads2_up_to_date",
                risk_flags=(),
                encounters=(
                    EncounterSeed(
                        key="enc-1",
                        encounter_type="AMBULATORIAL",
                        department="MASTOLOGIA",
                        occurred_at=enc_dt,
                        chief_complaint="Retorno de rastreamento mamografico anual com conduta definida.",
                    ),
                ),
                exams=(
                    ExamSeed(
                        key="ex-1",
                        exam_type="MAMOGRAFIA_BILATERAL",
                        status="COMPLETED",
                        requested_at=requested,
                        due_date=completed,
                        completed_at=completed,
                        result_category="BIRADS_2",
                        birads_category=2,
                        result_summary=summary,
                        has_conduct=True,
                        encounter_key="enc-1",
                    ),
                ),
                diagnoses=(
                    DiagnosisSeed(
                        key="dx-1",
                        icd10_code="Z12.3",
                        description="Rastreamento periodico de neoplasia da mama sem achados suspeitos",
                        diagnosed_at=completed,
                        is_active=True,
                        encounter_key="enc-1",
                    ),
                ),
                medications=(),
            )
        )
    return scenarios


def _build_sop_spironolactone_potassium_scenarios() -> list[PatientScenarioSeed]:
    """PAC-016..PAC-020: SOP (E28.2) + Espironolactona + Cloreto de Potássio / potássio sérico."""
    specs = [
        ("PAC-016", 1994, "100 mg", "600 mg", "Potassio serico 5.4 mEq/L acima do limite superior de referencia."),
        ("PAC-017", 1991, "100 mg", "600 mg", "Potassio serico 5.2 mEq/L em uso combinado de poupador de potassio."),
        ("PAC-018", 1996, "50 mg", "600 mg", "Potassio serico 5.1 mEq/L com tendencia ascendente em controle recente."),
        ("PAC-019", 1989, "100 mg", "900 mg", "Potassio serico 5.6 mEq/L com risco elevado de hipercalemia."),
        ("PAC-020", 1998, "50 mg", "600 mg", "Potassio serico 5.3 mEq/L associado a suplementacao oral de potassio."),
    ]
    scenarios: list[PatientScenarioSeed] = []
    for idx, (code, birth_year, spiro_dose, kcl_dose, summary) in enumerate(specs, start=1):
        completed = _BASE_REF_DATE - timedelta(days=10 + idx * 4)
        requested = completed - timedelta(days=7)
        started = _BASE_REF_DATE - timedelta(days=90 + idx * 10)
        enc_dt = _utc(completed.year, completed.month, completed.day, 11)
        scenarios.append(
            PatientScenarioSeed(
                patient_code=code,
                birth_year=birth_year,
                sex="F",
                scenario_label="sop_spironolactone_potassium",
                risk_flags=("DRUG_INTERACTION_HYPERKALEMIA", "SOP_MONITORING"),
                encounters=(
                    EncounterSeed(
                        key="enc-1",
                        encounter_type="AMBULATORIAL",
                        department="ENDOCRINOLOGIA_GINECOLOGICA",
                        occurred_at=enc_dt,
                        chief_complaint="Seguimento de sindrome dos ovarios policisticos e hirsutismo.",
                    ),
                ),
                exams=(
                    ExamSeed(
                        key="ex-1",
                        exam_type="POTASSIO_SERICO",
                        status="COMPLETED",
                        requested_at=requested,
                        due_date=completed,
                        completed_at=completed,
                        result_category="HYPERKALEMIA",
                        birads_category=None,
                        result_summary=summary,
                        has_conduct=False,
                        encounter_key="enc-1",
                    ),
                ),
                diagnoses=(
                    DiagnosisSeed(
                        key="dx-1",
                        icd10_code="E28.2",
                        description="Sindrome dos ovarios policisticos",
                        diagnosed_at=started,
                        is_active=True,
                        encounter_key="enc-1",
                    ),
                ),
                medications=(
                    MedicationSeed(
                        key="med-1",
                        drug_name="Espironolactona",
                        dosage=spiro_dose,
                        frequency="1x/dia",
                        route="ORAL",
                        is_active=True,
                        started_at=started,
                        encounter_key="enc-1",
                    ),
                    MedicationSeed(
                        key="med-2",
                        drug_name="Cloreto de Potassio",
                        dosage=kcl_dose,
                        frequency="1x/dia",
                        route="ORAL",
                        is_active=True,
                        started_at=started + timedelta(days=15),
                        encounter_key="enc-1",
                    ),
                ),
            )
        )
    return scenarios


def _build_tamoxifen_fluoxetine_scenarios() -> list[PatientScenarioSeed]:
    """PAC-021..PAC-025: C50.9 + Tamoxifeno + inibidor potente de CYP2D6 (Fluoxetina/Paroxetina)."""
    specs = [
        ("PAC-021", 1973, "Fluoxetina", "20 mg", "Carcinoma ductal invasivo receptor hormonal positivo em hormonioterapia."),
        ("PAC-022", 1966, "Fluoxetina", "40 mg", "Neoplasia maligna da mama luminal A em uso adjuvante de tamoxifeno."),
        ("PAC-023", 1977, "Fluoxetina", "20 mg", "Neoplasia maligna da mama operada em seguimento oncologico ambulatorial."),
        ("PAC-024", 1970, "Paroxetina", "20 mg", "Neoplasia maligna da mama receptor estrogenico positivo em hormonioterapia."),
        ("PAC-025", 1968, "Paroxetina", "30 mg", "Neoplasia maligna da mama em acompanhamento pos-cirurgico adjuvante."),
    ]
    scenarios: list[PatientScenarioSeed] = []
    for idx, (code, birth_year, ssri_name, ssri_dose, dx_desc) in enumerate(specs, start=1):
        started = _BASE_REF_DATE - timedelta(days=180 + idx * 15)
        completed = _BASE_REF_DATE - timedelta(days=20 + idx * 3)
        requested = completed - timedelta(days=10)
        enc_dt = _utc(completed.year, completed.month, completed.day, 15)
        scenarios.append(
            PatientScenarioSeed(
                patient_code=code,
                birth_year=birth_year,
                sex="F",
                scenario_label="tamoxifen_fluoxetine",
                risk_flags=("CYP2D6_INTERACTION", "ONCOLOGY_FOLLOWUP"),
                encounters=(
                    EncounterSeed(
                        key="enc-1",
                        encounter_type="AMBULATORIAL",
                        department="ONCOLOGIA_MAMARIA",
                        occurred_at=enc_dt,
                        chief_complaint="Revisao de hormonioterapia adjuvante e reconciliacao medicamentosa.",
                    ),
                ),
                exams=(
                    ExamSeed(
                        key="ex-1",
                        exam_type="ULTRASSONOGRAFIA_TRANSVAGINAL",
                        status="COMPLETED",
                        requested_at=requested,
                        due_date=completed,
                        completed_at=completed,
                        result_category="NORMAL",
                        birads_category=None,
                        result_summary="Eco endometrial homogeneo dentro dos parametros esperados para hormonioterapia.",
                        has_conduct=True,
                        encounter_key="enc-1",
                    ),
                ),
                diagnoses=(
                    DiagnosisSeed(
                        key="dx-1",
                        icd10_code="C50.9",
                        description=dx_desc,
                        diagnosed_at=started,
                        is_active=True,
                        encounter_key="enc-1",
                    ),
                ),
                medications=(
                    MedicationSeed(
                        key="med-1",
                        drug_name="Tamoxifeno",
                        dosage="20 mg",
                        frequency="1x/dia",
                        route="ORAL",
                        is_active=True,
                        started_at=started,
                        encounter_key="enc-1",
                    ),
                    MedicationSeed(
                        key="med-2",
                        drug_name=ssri_name,
                        dosage=ssri_dose,
                        frequency="1x/dia",
                        route="ORAL",
                        is_active=True,
                        started_at=started + timedelta(days=30),
                        encounter_key="enc-1",
                    ),
                ),
            )
        )
    return scenarios


def _build_no_pending_issues_scenarios() -> list[PatientScenarioSeed]:
    """PAC-026..PAC-029: controle estável sem pendências nem interações medicamentosas."""
    specs = [
        ("PAC-026", 1984, "Z01.4", "Exame ginecologico de rotina sem intercorrencias", "Acido Folico", "5 mg"),
        ("PAC-027", 1980, "E28.2", "Sindrome dos ovarios policisticos compensada em controle", "Metformina", "850 mg"),
        ("PAC-028", 1975, "Z12.3", "Rastreamento mamario em dia sem achados suspeitos", "Colecalciferol", "2000 UI"),
        ("PAC-029", 1987, "Z01.4", "Seguimento preventivo ginecologico estavel", "Sulfato Ferroso", "40 mg"),
    ]
    scenarios: list[PatientScenarioSeed] = []
    for idx, (code, birth_year, icd10, desc, drug, dose) in enumerate(specs, start=1):
        completed = _BASE_REF_DATE - timedelta(days=30 + idx * 6)
        requested = completed - timedelta(days=10)
        enc_dt = _utc(completed.year, completed.month, completed.day, 13)
        scenarios.append(
            PatientScenarioSeed(
                patient_code=code,
                birth_year=birth_year,
                sex="F",
                scenario_label="no_pending_issues",
                risk_flags=(),
                encounters=(
                    EncounterSeed(
                        key="enc-1",
                        encounter_type="AMBULATORIAL",
                        department="GINECOLOGIA",
                        occurred_at=enc_dt,
                        chief_complaint="Consulta de rotina sem queixas agudas ou pendencias clinicas.",
                    ),
                ),
                exams=(
                    ExamSeed(
                        key="ex-1",
                        exam_type="COLPOCITOLOGIA_ONCOTICA",
                        status="COMPLETED",
                        requested_at=requested,
                        due_date=completed,
                        completed_at=completed,
                        result_category="NORMAL",
                        birads_category=None,
                        result_summary="Negativo para lesao intraepitelial ou malignidade; seguimento habitual.",
                        has_conduct=True,
                        encounter_key="enc-1",
                    ),
                ),
                diagnoses=(
                    DiagnosisSeed(
                        key="dx-1",
                        icd10_code=icd10,
                        description=desc,
                        diagnosed_at=completed - timedelta(days=60),
                        is_active=True,
                        encounter_key="enc-1",
                    ),
                ),
                medications=(
                    MedicationSeed(
                        key="med-1",
                        drug_name=drug,
                        dosage=dose,
                        frequency="1x/dia",
                        route="ORAL",
                        is_active=True,
                        started_at=completed - timedelta(days=45),
                        encounter_key="enc-1",
                    ),
                ),
            )
        )
    return scenarios


def _build_combined_high_risk_scenarios() -> list[PatientScenarioSeed]:
    """PAC-030..PAC-032: cenários multi-alerta + paciente com alto volume de exames (anti-N+1)."""
    # PAC-030: BI-RADS 4 sem conduta + exame atrasado + C50.9 + Tamoxifeno + Fluoxetina
    pac_030 = PatientScenarioSeed(
        patient_code="PAC-030",
        birth_year=1963,
        sex="F",
        scenario_label="combined_high_risk",
        risk_flags=("CRITICAL_BIRADS", "OVERDUE_EXAM", "CYP2D6_INTERACTION"),
        encounters=(
            EncounterSeed(
                key="enc-1",
                encounter_type="AMBULATORIAL",
                department="ONCOLOGIA_MAMARIA",
                occurred_at=_utc(2026, 5, 10, 9),
                chief_complaint="Seguimento oncologico com multiplos achados pendentes de conduta.",
            ),
        ),
        exams=(
            ExamSeed(
                key="ex-1",
                exam_type="MAMOGRAFIA_BILATERAL",
                status="COMPLETED",
                requested_at=date(2026, 4, 20),
                due_date=date(2026, 5, 5),
                completed_at=date(2026, 5, 4),
                result_category="BIRADS_4",
                birads_category=4,
                result_summary="Nodulo suspeito de contornos irregulares sem conduta registrada.",
                has_conduct=False,
                encounter_key="enc-1",
            ),
            ExamSeed(
                key="ex-2",
                exam_type="BIOPSIA_CORE_MAMA",
                status="OVERDUE",
                requested_at=date(2026, 4, 15),
                due_date=date(2026, 5, 1),
                completed_at=None,
                result_category=None,
                birads_category=None,
                result_summary=None,
                has_conduct=False,
                encounter_key="enc-1",
            ),
        ),
        diagnoses=(
            DiagnosisSeed(
                key="dx-1",
                icd10_code="C50.9",
                description="Neoplasia maligna da mama em seguimento de alto risco",
                diagnosed_at=date(2025, 10, 1),
                is_active=True,
                encounter_key="enc-1",
            ),
        ),
        medications=(
            MedicationSeed(
                key="med-1",
                drug_name="Tamoxifeno",
                dosage="20 mg",
                frequency="1x/dia",
                route="ORAL",
                is_active=True,
                started_at=date(2025, 10, 15),
                encounter_key="enc-1",
            ),
            MedicationSeed(
                key="med-2",
                drug_name="Fluoxetina",
                dosage="20 mg",
                frequency="1x/dia",
                route="ORAL",
                is_active=True,
                started_at=date(2026, 1, 10),
                encounter_key="enc-1",
            ),
        ),
    )

    # PAC-031: SOP + Espironolactona + Cloreto de Potássio + exame atrasado + BI-RADS 4 sem conduta
    pac_031 = PatientScenarioSeed(
        patient_code="PAC-031",
        birth_year=1982,
        sex="F",
        scenario_label="combined_high_risk",
        risk_flags=("DRUG_INTERACTION_HYPERKALEMIA", "CRITICAL_BIRADS", "OVERDUE_EXAM"),
        encounters=(
            EncounterSeed(
                key="enc-1",
                encounter_type="AMBULATORIAL",
                department="MASTOLOGIA",
                occurred_at=_utc(2026, 5, 12, 14),
                chief_complaint="Avaliacao conjunta endocrino-mastologica de alto risco.",
            ),
        ),
        exams=(
            ExamSeed(
                key="ex-1",
                exam_type="ULTRASSONOGRAFIA_MAMARIA",
                status="COMPLETED",
                requested_at=date(2026, 4, 25),
                due_date=date(2026, 5, 10),
                completed_at=date(2026, 5, 9),
                result_category="BIRADS_4",
                birads_category=4,
                result_summary="Lesao hipoecoica suspeita em mama direita sem conduta definida.",
                has_conduct=False,
                encounter_key="enc-1",
            ),
            ExamSeed(
                key="ex-2",
                exam_type="POTASSIO_SERICO",
                status="OVERDUE",
                requested_at=date(2026, 4, 1),
                due_date=date(2026, 4, 20),
                completed_at=None,
                result_category=None,
                birads_category=None,
                result_summary=None,
                has_conduct=False,
                encounter_key="enc-1",
            ),
        ),
        diagnoses=(
            DiagnosisSeed(
                key="dx-1",
                icd10_code="E28.2",
                description="Sindrome dos ovarios policisticos com hiperandrogenismo",
                diagnosed_at=date(2025, 8, 20),
                is_active=True,
                encounter_key="enc-1",
            ),
            DiagnosisSeed(
                key="dx-2",
                icd10_code="N63",
                description="Nodulo mamario suspeito em investigacao prioritaria",
                diagnosed_at=date(2026, 5, 9),
                is_active=True,
                encounter_key="enc-1",
            ),
        ),
        medications=(
            MedicationSeed(
                key="med-1",
                drug_name="Espironolactona",
                dosage="100 mg",
                frequency="1x/dia",
                route="ORAL",
                is_active=True,
                started_at=date(2025, 9, 1),
                encounter_key="enc-1",
            ),
            MedicationSeed(
                key="med-2",
                drug_name="Cloreto de Potassio",
                dosage="600 mg",
                frequency="1x/dia",
                route="ORAL",
                is_active=True,
                started_at=date(2026, 2, 1),
                encounter_key="enc-1",
            ),
        ),
    )

    # PAC-032: alto volume de exames (15 exames) para teste de carga e anti-N+1
    pac_032_exams: list[ExamSeed] = [
        ExamSeed(
            key="ex-1",
            exam_type="MAMOGRAFIA_BILATERAL",
            status="COMPLETED",
            requested_at=date(2026, 4, 18),
            due_date=date(2026, 5, 2),
            completed_at=date(2026, 5, 1),
            result_category="BIRADS_4",
            birads_category=4,
            result_summary="Microcalcificacoes suspeitas em seguimento oncologico sem conduta registrada.",
            has_conduct=False,
            encounter_key="enc-1",
        ),
        ExamSeed(
            key="ex-2",
            exam_type="RESSONANCIA_MAMARIA",
            status="OVERDUE",
            requested_at=date(2026, 3, 25),
            due_date=date(2026, 4, 20),
            completed_at=None,
            result_category=None,
            birads_category=None,
            result_summary=None,
            has_conduct=False,
            encounter_key="enc-1",
        ),
    ]
    historical_types = (
        "HEMOGRAMA_COMPLETO",
        "CREATININA_SERICA",
        "POTASSIO_SERICO",
        "TRANSAMINASES_HEPATICAS",
        "TSH_ULTRASSENSIVEL",
        "GLICEMIA_JEJUM",
        "PERFIL_LIPIDICO",
        "ULTRASSONOGRAFIA_MAMARIA",
        "ULTRASSONOGRAFIA_PELVICA",
        "DENSITOMETRIA_OSSEA",
        "VITAMINA_D",
        "CALCIO_SERICO",
        "FOSFATASE_ALCALINA",
    )
    for idx, exam_type in enumerate(historical_types, start=3):
        completed = _BASE_REF_DATE - timedelta(days=40 + idx * 10)
        requested = completed - timedelta(days=7)
        pac_032_exams.append(
            ExamSeed(
                key=f"ex-{idx}",
                exam_type=exam_type,
                status="COMPLETED",
                requested_at=requested,
                due_date=completed,
                completed_at=completed,
                result_category="NORMAL",
                birads_category=None,
                result_summary="Resultado laboratorial ou de imagem dentro dos parametros de controle.",
                has_conduct=True,
                encounter_key="enc-1",
            )
        )

    pac_032 = PatientScenarioSeed(
        patient_code="PAC-032",
        birth_year=1960,
        sex="F",
        scenario_label="combined_high_risk",
        risk_flags=("CRITICAL_BIRADS", "OVERDUE_EXAM", "HIGH_EXAM_VOLUME"),
        encounters=(
            EncounterSeed(
                key="enc-1",
                encounter_type="AMBULATORIAL",
                department="ONCOLOGIA_MAMARIA",
                occurred_at=_utc(2026, 5, 15, 16),
                chief_complaint="Seguimento oncologico complexo com historico extenso de exames.",
            ),
        ),
        exams=tuple(pac_032_exams),
        diagnoses=(
            DiagnosisSeed(
                key="dx-1",
                icd10_code="C50.9",
                description="Neoplasia maligna da mama em acompanhamento multidisciplinar",
                diagnosed_at=date(2025, 6, 1),
                is_active=True,
                encounter_key="enc-1",
            ),
        ),
        medications=(
            MedicationSeed(
                key="med-1",
                drug_name="Tamoxifeno",
                dosage="20 mg",
                frequency="1x/dia",
                route="ORAL",
                is_active=True,
                started_at=date(2025, 6, 15),
                encounter_key="enc-1",
            ),
        ),
    )

    return [pac_030, pac_031, pac_032]


SEED_SCENARIOS: Final[tuple[PatientScenarioSeed, ...]] = tuple(
    _build_overdue_exam_scenarios()
    + _build_birads4_no_conduct_scenarios()
    + _build_birads2_up_to_date_scenarios()
    + _build_sop_spironolactone_potassium_scenarios()
    + _build_tamoxifen_fluoxetine_scenarios()
    + _build_no_pending_issues_scenarios()
    + _build_combined_high_risk_scenarios()
)


def seed_database(session: Any) -> dict[str, int]:
    """
    Popula o prontuário sintético de forma determinística e idempotente.

    Verifica existência prévia por `patient_code` antes de inserir, mantendo contagens
    idênticas em execuções repetidas. Retorna as contagens inseridas nesta execução.
    """
    from sqlalchemy import select

    from app.assistant.schemas.records import ExamStatus
    from app.db.models import Diagnosis, Encounter, Exam, Medication, Patient

    existing_codes = set(session.execute(select(Patient.patient_code)).scalars().all())

    inserted_counts = {
        "patients": 0,
        "encounters": 0,
        "exams": 0,
        "diagnoses": 0,
        "medications": 0,
    }

    for scenario in SEED_SCENARIOS:
        if scenario.patient_code in existing_codes:
            continue

        patient_id = _deterministic_uuid("patient", scenario.patient_code)
        patient = Patient(
            id=patient_id,
            patient_code=scenario.patient_code,
            birth_year=scenario.birth_year,
            sex=scenario.sex,
            data_origin="synthetic",
            risk_flags=list(scenario.risk_flags),
            scenario_label=scenario.scenario_label,
        )
        session.add(patient)
        inserted_counts["patients"] += 1

        encounter_ids: dict[str, uuid.UUID] = {}
        for enc in scenario.encounters:
            enc_id = _deterministic_uuid("encounter", scenario.patient_code, enc.key)
            encounter_ids[enc.key] = enc_id
            session.add(
                Encounter(
                    id=enc_id,
                    patient_id=patient_id,
                    encounter_type=enc.encounter_type,
                    department=enc.department,
                    occurred_at=enc.occurred_at,
                    chief_complaint=enc.chief_complaint,
                )
            )
            inserted_counts["encounters"] += 1

        for ex in scenario.exams:
            ex_id = _deterministic_uuid("exam", scenario.patient_code, ex.key)
            session.add(
                Exam(
                    id=ex_id,
                    patient_id=patient_id,
                    encounter_id=encounter_ids.get(ex.encounter_key) if ex.encounter_key else None,
                    exam_type=ex.exam_type,
                    status=ExamStatus(ex.status),
                    requested_at=ex.requested_at,
                    due_date=ex.due_date,
                    completed_at=ex.completed_at,
                    result_category=ex.result_category,
                    birads_category=ex.birads_category,
                    result_summary=ex.result_summary,
                    has_conduct=ex.has_conduct,
                )
            )
            inserted_counts["exams"] += 1

        for dx in scenario.diagnoses:
            dx_id = _deterministic_uuid("diagnosis", scenario.patient_code, dx.key)
            session.add(
                Diagnosis(
                    id=dx_id,
                    patient_id=patient_id,
                    encounter_id=encounter_ids.get(dx.encounter_key) if dx.encounter_key else None,
                    icd10_code=dx.icd10_code,
                    description=dx.description,
                    is_active=dx.is_active,
                    diagnosed_at=dx.diagnosed_at,
                )
            )
            inserted_counts["diagnoses"] += 1

        for med in scenario.medications:
            med_id = _deterministic_uuid("medication", scenario.patient_code, med.key)
            session.add(
                Medication(
                    id=med_id,
                    patient_id=patient_id,
                    encounter_id=encounter_ids.get(med.encounter_key) if med.encounter_key else None,
                    drug_name=med.drug_name,
                    dosage=med.dosage,
                    frequency=med.frequency,
                    route=med.route,
                    is_active=med.is_active,
                    started_at=med.started_at,
                    ended_at=med.ended_at,
                )
            )
            inserted_counts["medications"] += 1

    session.flush()
    return inserted_counts


def _sql_str(value: str | None) -> str:
    if value is None:
        return "NULL"
    escaped = value.replace("'", "''")
    return f"'{escaped}'"


def _sql_uuid(value: uuid.UUID | None) -> str:
    if value is None:
        return "NULL"
    return f"'{value}'::uuid"


def _sql_date(value: date | None) -> str:
    if value is None:
        return "NULL"
    return f"'{value.isoformat()}'::date"


def _sql_timestamptz(value: datetime | None) -> str:
    if value is None:
        return "NULL"
    iso = value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"'{iso}'::timestamptz"


def _sql_bool(value: bool) -> str:
    return "TRUE" if value else "FALSE"


def _sql_int(value: int | None) -> str:
    return "NULL" if value is None else str(value)


def _sql_jsonb(values: tuple[str, ...]) -> str:
    payload = json.dumps(list(values), ensure_ascii=True)
    return f"'{payload}'::jsonb"


def export_sql() -> str:
    """
    Gera script SQL idempotente (`ON CONFLICT DO NOTHING`) e determinístico para os 32 cenários.
    Livre de PII e sem datas em comentários SQL ou texto livre (RIPD 25.3).
    """
    lines: list[str] = [
        "-- Seeds sinteticos deterministicos do prontuario estruturado (Fase F4)",
        "-- Origem exclusiva: synthetic | Zero PII | Idempotente via ON CONFLICT DO NOTHING",
        "BEGIN;",
        "",
    ]

    for scenario in SEED_SCENARIOS:
        patient_id = _deterministic_uuid("patient", scenario.patient_code)
        lines.append(
            f"-- Cenario {scenario.scenario_label} ({scenario.patient_code})"
        )
        lines.append(
            "INSERT INTO patients "
            "(id, patient_code, birth_year, sex, data_origin, risk_flags, scenario_label) "
            f"VALUES ({_sql_uuid(patient_id)}, {_sql_str(scenario.patient_code)}, "
            f"{scenario.birth_year}, {_sql_str(scenario.sex)}, {_sql_str(scenario.data_origin)}, "
            f"{_sql_jsonb(scenario.risk_flags)}, {_sql_str(scenario.scenario_label)}) "
            "ON CONFLICT (id) DO NOTHING;"
        )

        encounter_ids: dict[str, uuid.UUID] = {}
        for enc in scenario.encounters:
            enc_id = _deterministic_uuid("encounter", scenario.patient_code, enc.key)
            encounter_ids[enc.key] = enc_id
            lines.append(
                "INSERT INTO encounters "
                "(id, patient_id, encounter_type, department, occurred_at, chief_complaint) "
                f"VALUES ({_sql_uuid(enc_id)}, {_sql_uuid(patient_id)}, "
                f"{_sql_str(enc.encounter_type)}, {_sql_str(enc.department)}, "
                f"{_sql_timestamptz(enc.occurred_at)}, {_sql_str(enc.chief_complaint)}) "
                "ON CONFLICT (id) DO NOTHING;"
            )

        for ex in scenario.exams:
            ex_id = _deterministic_uuid("exam", scenario.patient_code, ex.key)
            enc_id = encounter_ids.get(ex.encounter_key) if ex.encounter_key else None
            lines.append(
                "INSERT INTO exams "
                "(id, patient_id, encounter_id, exam_type, status, requested_at, due_date, "
                "completed_at, result_category, birads_category, result_summary, has_conduct) "
                f"VALUES ({_sql_uuid(ex_id)}, {_sql_uuid(patient_id)}, {_sql_uuid(enc_id)}, "
                f"{_sql_str(ex.exam_type)}, {_sql_str(ex.status)}::exam_status, "
                f"{_sql_date(ex.requested_at)}, {_sql_date(ex.due_date)}, "
                f"{_sql_date(ex.completed_at)}, {_sql_str(ex.result_category)}, "
                f"{_sql_int(ex.birads_category)}, {_sql_str(ex.result_summary)}, "
                f"{_sql_bool(ex.has_conduct)}) "
                "ON CONFLICT (id) DO NOTHING;"
            )

        for dx in scenario.diagnoses:
            dx_id = _deterministic_uuid("diagnosis", scenario.patient_code, dx.key)
            enc_id = encounter_ids.get(dx.encounter_key) if dx.encounter_key else None
            lines.append(
                "INSERT INTO diagnoses "
                "(id, patient_id, encounter_id, icd10_code, description, is_active, diagnosed_at) "
                f"VALUES ({_sql_uuid(dx_id)}, {_sql_uuid(patient_id)}, {_sql_uuid(enc_id)}, "
                f"{_sql_str(dx.icd10_code)}, {_sql_str(dx.description)}, "
                f"{_sql_bool(dx.is_active)}, {_sql_date(dx.diagnosed_at)}) "
                "ON CONFLICT (id) DO NOTHING;"
            )

        for med in scenario.medications:
            med_id = _deterministic_uuid("medication", scenario.patient_code, med.key)
            enc_id = encounter_ids.get(med.encounter_key) if med.encounter_key else None
            lines.append(
                "INSERT INTO medications "
                "(id, patient_id, encounter_id, drug_name, dosage, frequency, route, "
                "is_active, started_at, ended_at) "
                f"VALUES ({_sql_uuid(med_id)}, {_sql_uuid(patient_id)}, {_sql_uuid(enc_id)}, "
                f"{_sql_str(med.drug_name)}, {_sql_str(med.dosage)}, {_sql_str(med.frequency)}, "
                f"{_sql_str(med.route)}, {_sql_bool(med.is_active)}, "
                f"{_sql_date(med.started_at)}, {_sql_date(med.ended_at)}) "
                "ON CONFLICT (id) DO NOTHING;"
            )

        lines.append("")

    lines.append("COMMIT;")
    return "\n".join(lines) + "\n"


def _resolve_cli_database_url() -> str:
    """Resolve URL direta (preferencial para seeds) ou URL padrão sem expor segredos."""
    from app.core.settings import get_settings

    settings = get_settings()
    raw_url: str | None = None
    if settings.database_direct_url is not None:
        raw_url = settings.database_direct_url.get_secret_value()
    elif settings.database_url is not None:
        raw_url = settings.database_url.get_secret_value()
    else:
        raw_url = os.environ.get("DATABASE_DIRECT_URL") or os.environ.get("DATABASE_URL")

    if not raw_url:
        raise RuntimeError(
            "URL de banco não configurada. Defina DATABASE_DIRECT_URL ou DATABASE_URL."
        )
    if raw_url.startswith("postgres://"):
        return "postgresql+psycopg://" + raw_url.removeprefix("postgres://")
    if raw_url.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw_url.removeprefix("postgresql://")
    return raw_url


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Popula ou exporta os seeds sintéticos determinísticos do prontuário (F4)."
    )
    parser.add_argument(
        "--export-sql",
        action="store_true",
        help="Exporta o script SQL determinístico (ON CONFLICT DO NOTHING) sem conectar ao banco.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Caminho opcional de saída para gravar o SQL quando usado com --export-sql.",
    )
    args = parser.parse_args(argv)

    if args.export_sql:
        sql_content = export_sql()
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(sql_content, encoding="utf-8", newline="\n")
        else:
            sys.stdout.write(sql_content)
        return 0

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import NullPool

    engine = create_engine(_resolve_cli_database_url(), poolclass=NullPool)
    try:
        with Session(bind=engine) as session:
            counts = seed_database(session)
            session.commit()
        sys.stdout.write(f"Seeds aplicados com sucesso: {json.dumps(counts, ensure_ascii=True)}\n")
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(_main())
