"""
==================================================================================================
MÓDULO: app/repositories/patient_repository.py — Repositório de pacientes (Fase F4)
==================================================================================================
Objetivo:
    Carregar a paciente pseudonimizada e seus dados clínicos relacionados (`diagnoses`, `exams`,
    `medications`) via `selectinload`, garantindo número fixo de queries (<= 4, sem N+1) e
    consultas estritamente parametrizadas.
==================================================================================================
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db.models import Patient


class PatientRepository:
    """Acesso parametrizado a pacientes e relações clínicas sem N+1."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_with_clinical_data(self, patient_code: str) -> Patient | None:
        """
        Busca a paciente pelo `patient_code` carregando diagnósticos, exames e medicações em
        <= 4 queries fixas (`selectinload`), independentemente da quantidade de exames.
        """
        if not patient_code:
            return None

        stmt = (
            select(Patient)
            .where(Patient.patient_code == patient_code)
            .options(
                selectinload(Patient.diagnoses),
                selectinload(Patient.exams),
                selectinload(Patient.medications),
            )
        )
        return self._session.scalars(stmt).unique().one_or_none()
