"""
==================================================================================================
TESTES UNITÁRIOS: tests/assistant/graph/test_rules_and_routing.py (F8 — Rodada R2)
==================================================================================================
Cobertura:
    - Regras puras determinísticas de alerta clínico (P-045 / P-055):
      `make_alert_key`, `overdue_exam_alerts`, `critical_result_alerts`.
    - Detecção determinística de interações medicamentosas (P-045):
      `find_interactions` (medicações ativas, `suggestion_text`, normalização e casos limpos).
    - Roteadores condicionais do grafo LangGraph (P-054 / ADR-004):
      `route_after_exam_check`, `confidence_router`, `route_after_safety`.
    - Reducers puros idempotentes (P-055):
      `merge_alerts_by_key`, `merge_usage_by_key`, `merge_node_errors`.
==================================================================================================
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app.assistant.graph.alert_rules import (
    RULE_CRITICAL_RESULT_NO_CONDUCT,
    RULE_OVERDUE_EXAM,
    critical_result_alerts,
    make_alert_key,
    overdue_exam_alerts,
)
from app.assistant.graph.interaction_rules import (
    RULE_CYP2D6,
    RULE_HYPERKALEMIA,
    RULE_LACTIC_ACIDOSIS,
    find_interactions,
)
from app.assistant.graph.routing import (
    confidence_router,
    route_after_exam_check,
    route_after_safety,
)
from app.assistant.graph.state import (
    merge_alerts_by_key,
    merge_node_errors,
    merge_usage_by_key,
)
from app.assistant.schemas.flow import NodeError
from app.assistant.schemas.records import (
    ActiveMedication,
    AlertDraft,
    AlertSeverity,
    ExamStatus,
    PatientSnapshot,
    PendingExam,
    RecentExamResult,
)
from app.db.seed import (
    _BASE_REF_DATE,
    _build_birads2_up_to_date_scenarios,
    _build_birads4_no_conduct_scenarios,
    _build_overdue_exam_scenarios,
)

TODAY = date(2026, 6, 15)


# ==================================================================================================
# Helpers locais (Arrange)
# ==================================================================================================


def _make_exam(
    *,
    exam_id: str = "ex-1",
    exam_type: str = "MAMOGRAFIA_BILATERAL",
    status: ExamStatus = ExamStatus.PENDING,
    requested_at: date = TODAY - timedelta(days=10),
    due_date: date | None = TODAY + timedelta(days=5),
) -> PendingExam:
    return PendingExam(
        exam_id=exam_id,
        exam_type=exam_type,
        status=status,
        requested_at=requested_at,
        due_date=due_date,
    )


def _make_med(drug_name: str, med_id: str = "med-1") -> ActiveMedication:
    return ActiveMedication(
        medication_id=med_id,
        drug_name=drug_name,
        dosage="20 mg",
        frequency="1x/dia",
        started_at=TODAY - timedelta(days=60),
    )


def _make_snapshot(
    patient_code: str = "PAC-006",
    recent_results: list[RecentExamResult] | None = None,
) -> PatientSnapshot:
    return PatientSnapshot(
        patient_code=patient_code,
        birth_year=1972,
        sex="F",
        recent_results=recent_results or [],
    )


def _make_alert(
    patient_code: str = "PAC-001",
    rule_code: str = RULE_OVERDUE_EXAM,
    severity: AlertSeverity = AlertSeverity.MEDIUM,
    title: str = "Alerta teste",
    description: str = "Descricao teste",
    thread_id: str | None = "thr-1",
) -> AlertDraft:
    return AlertDraft(
        patient_code=patient_code,
        severity=severity,
        rule_code=rule_code,
        title=title,
        description=description,
        thread_id=thread_id,
    )


# ==================================================================================================
# 1. make_alert_key e overdue_exam_alerts (P-045 / P-055)
# ==================================================================================================


class TestMakeAlertKey:
    def test_make_alert_key_is_deterministic_and_formatted(self) -> None:
        # Arrange & Act
        key_a = make_alert_key("PAC-001", RULE_OVERDUE_EXAM, "ex-1")
        key_b = make_alert_key("PAC-001", RULE_OVERDUE_EXAM, "ex-1")
        key_trimmed = make_alert_key("  PAC-001 ", f" {RULE_OVERDUE_EXAM} ", " ex-1 ")

        # Assert
        assert key_a == key_b
        assert key_a == key_trimmed
        assert re.fullmatch(r"PAC-001:OVERDUE_EXAM:[0-9a-f]{24}", key_a)

    def test_make_alert_key_differs_when_any_component_changes(self) -> None:
        # Arrange
        base = make_alert_key("PAC-001", RULE_OVERDUE_EXAM, "ex-1")

        # Act
        diff_patient = make_alert_key("PAC-002", RULE_OVERDUE_EXAM, "ex-1")
        diff_rule = make_alert_key("PAC-001", RULE_CRITICAL_RESULT_NO_CONDUCT, "ex-1")
        diff_ref = make_alert_key("PAC-001", RULE_OVERDUE_EXAM, "ex-2")

        # Assert
        assert len({base, diff_patient, diff_rule, diff_ref}) == 4


class TestOverdueExamAlerts:
    def test_exam_within_sla_and_due_date_returns_empty(self) -> None:
        # Arrange
        exam = _make_exam(
            status=ExamStatus.PENDING,
            requested_at=TODAY - timedelta(days=10),
            due_date=TODAY + timedelta(days=5),
        )

        # Act
        alerts = overdue_exam_alerts("PAC-001", [exam], today=TODAY, sla_days=30)

        # Assert
        assert alerts == []

    def test_exam_overdue_by_5_days_emits_medium_alert(self) -> None:
        # Arrange
        exam = _make_exam(
            exam_id="ex-5d",
            exam_type="ULTRASSONOGRAFIA_MAMARIA",
            status=ExamStatus.PENDING,
            requested_at=TODAY - timedelta(days=20),
            due_date=TODAY - timedelta(days=5),
        )

        # Act
        alerts = overdue_exam_alerts(
            "PAC-002",
            [exam],
            today=TODAY,
            sla_days=30,
            thread_id="thr-002",
        )

        # Assert
        assert len(alerts) == 1
        alert = alerts[0]
        assert alert.patient_code == "PAC-002"
        assert alert.rule_code == RULE_OVERDUE_EXAM
        assert alert.severity == AlertSeverity.MEDIUM
        assert alert.thread_id == "thr-002"
        assert "5 dia(s)" in alert.description

    def test_exam_overdue_by_20_days_emits_high_alert(self) -> None:
        # Arrange
        exam = _make_exam(
            exam_id="ex-20d",
            exam_type="RESSONANCIA_MAMARIA",
            status=ExamStatus.OVERDUE,
            requested_at=TODAY - timedelta(days=40),
            due_date=TODAY - timedelta(days=20),
        )

        # Act
        alerts = overdue_exam_alerts("PAC-003", [exam], today=TODAY, sla_days=30)

        # Assert
        assert len(alerts) == 1
        assert alerts[0].severity == AlertSeverity.HIGH
        assert alerts[0].rule_code == RULE_OVERDUE_EXAM
        assert "20 dia(s)" in alerts[0].description

    def test_exam_overdue_exactly_15_days_is_medium_and_16_days_is_high(self) -> None:
        # Arrange
        exam_15 = _make_exam(
            exam_id="ex-15",
            requested_at=TODAY - timedelta(days=20),
            due_date=TODAY - timedelta(days=15),
        )
        exam_16 = _make_exam(
            exam_id="ex-16",
            requested_at=TODAY - timedelta(days=20),
            due_date=TODAY - timedelta(days=16),
        )

        # Act
        alerts = overdue_exam_alerts("PAC-004", [exam_15, exam_16], today=TODAY, sla_days=30)

        # Assert
        assert [a.severity for a in alerts] == [AlertSeverity.MEDIUM, AlertSeverity.HIGH]

    def test_exam_without_due_date_uses_sla_days_threshold(self) -> None:
        # Arrange
        exam = _make_exam(
            exam_id="ex-sla",
            requested_at=TODAY - timedelta(days=35),
            due_date=None,
        )

        # Act
        alerts = overdue_exam_alerts("PAC-005", [exam], today=TODAY, sla_days=30)

        # Assert
        assert len(alerts) == 1
        assert alerts[0].severity == AlertSeverity.MEDIUM
        assert "5 dia(s)" in alerts[0].description

    @pytest.mark.parametrize("status", [ExamStatus.COMPLETED, ExamStatus.CANCELLED])
    def test_terminal_exam_statuses_are_ignored_even_when_past_due(
        self,
        status: ExamStatus,
    ) -> None:
        # Arrange
        exam = _make_exam(
            status=status,
            requested_at=TODAY - timedelta(days=90),
            due_date=TODAY - timedelta(days=60),
        )

        # Act
        alerts = overdue_exam_alerts("PAC-001", [exam], today=TODAY, sla_days=30)

        # Assert
        assert alerts == []

    def test_empty_exams_returns_empty_list(self) -> None:
        # Arrange & Act
        alerts = overdue_exam_alerts("PAC-001", [], today=TODAY)

        # Assert
        assert alerts == []

    def test_negative_sla_days_raises_value_error(self) -> None:
        # Arrange & Act & Assert
        with pytest.raises(ValueError, match="sla_days"):
            overdue_exam_alerts("PAC-001", [], today=TODAY, sla_days=-1)

    def test_seed_overdue_scenario_pac_001_triggers_high_alert(self) -> None:
        # Arrange
        pac_001 = _build_overdue_exam_scenarios()[0]
        exams = [
            PendingExam(
                exam_id=ex.key,
                exam_type=ex.exam_type,
                status=ExamStatus(ex.status),
                requested_at=ex.requested_at,
                due_date=ex.due_date,
            )
            for ex in pac_001.exams
        ]

        # Act
        alerts = overdue_exam_alerts(pac_001.patient_code, exams, today=_BASE_REF_DATE)

        # Assert
        assert len(alerts) == 1
        assert alerts[0].patient_code == "PAC-001"
        assert alerts[0].severity == AlertSeverity.HIGH
        assert alerts[0].rule_code == RULE_OVERDUE_EXAM


# ==================================================================================================
# 2. critical_result_alerts (P-045)
# ==================================================================================================


class TestCriticalResultAlerts:
    def test_birads_2_returns_empty(self) -> None:
        # Arrange
        snapshot = _make_snapshot(
            patient_code="PAC-011",
            recent_results=[
                RecentExamResult(
                    exam_id="ex-1",
                    exam_type="MAMOGRAFIA_BILATERAL",
                    performed_at=TODAY - timedelta(days=10),
                    result_summary="Achados mamograficos benignos estaveis.",
                    birads_category=2,
                    is_critical=False,
                )
            ],
        )

        # Act
        alerts = critical_result_alerts(snapshot)

        # Assert
        assert alerts == []

    def test_birads_4_emits_high_alert(self) -> None:
        # Arrange
        snapshot = _make_snapshot(
            patient_code="PAC-006",
            recent_results=[
                RecentExamResult(
                    exam_id="ex-4",
                    exam_type="MAMOGRAFIA_BILATERAL",
                    performed_at=TODAY - timedelta(days=5),
                    result_summary="Microcalcificacoes pleomorficas suspeitas.",
                    birads_category=4,
                    is_critical=False,
                )
            ],
        )

        # Act
        alerts = critical_result_alerts(snapshot, thread_id="thr-006")

        # Assert
        assert len(alerts) == 1
        alert = alerts[0]
        assert alert.patient_code == "PAC-006"
        assert alert.severity == AlertSeverity.HIGH
        assert alert.rule_code == RULE_CRITICAL_RESULT_NO_CONDUCT
        assert alert.thread_id == "thr-006"
        assert "BI-RADS 4" in alert.title

    @pytest.mark.parametrize("birads", [5, 6])
    def test_birads_5_and_6_emit_critical_alert(self, birads: int) -> None:
        # Arrange
        snapshot = _make_snapshot(
            patient_code="PAC-010",
            recent_results=[
                RecentExamResult(
                    exam_id="ex-5",
                    exam_type="MAMOGRAFIA_BILATERAL",
                    performed_at=TODAY - timedelta(days=3),
                    result_summary="Nodulo espiculado altamente suspeito.",
                    birads_category=birads,
                    is_critical=True,
                )
            ],
        )

        # Act
        alerts = critical_result_alerts(snapshot)

        # Assert
        assert len(alerts) == 1
        assert alerts[0].severity == AlertSeverity.CRITICAL
        assert alerts[0].rule_code == RULE_CRITICAL_RESULT_NO_CONDUCT
        assert f"BI-RADS {birads}" in alerts[0].title

    def test_is_critical_without_birads_emits_high_alert(self) -> None:
        # Arrange
        snapshot = _make_snapshot(
            patient_code="PAC-016",
            recent_results=[
                RecentExamResult(
                    exam_id="ex-k",
                    exam_type="POTASSIO_SERICO",
                    performed_at=TODAY - timedelta(days=2),
                    result_summary="Potassio serico 5.6 mEq/L.",
                    birads_category=None,
                    is_critical=True,
                )
            ],
        )

        # Act
        alerts = critical_result_alerts(snapshot)

        # Assert
        assert len(alerts) == 1
        assert alerts[0].severity == AlertSeverity.HIGH
        assert "achado critico" in alerts[0].title

    def test_seed_birads_scenarios_match_expected_severities(self) -> None:
        # Arrange
        birads4_seed = _build_birads4_no_conduct_scenarios()[0]  # PAC-006 (BI-RADS 4)
        birads5_seed = _build_birads4_no_conduct_scenarios()[4]  # PAC-010 (BI-RADS 5)
        birads2_seed = _build_birads2_up_to_date_scenarios()[0]  # PAC-011 (BI-RADS 2)

        def to_snapshot(seed_patient: object) -> PatientSnapshot:
            return PatientSnapshot(
                patient_code=seed_patient.patient_code,  # type: ignore[attr-defined]
                birth_year=seed_patient.birth_year,  # type: ignore[attr-defined]
                sex=seed_patient.sex,  # type: ignore[attr-defined]
                recent_results=[
                    RecentExamResult(
                        exam_id=ex.key,
                        exam_type=ex.exam_type,
                        performed_at=ex.completed_at,
                        result_summary=ex.result_summary,
                        birads_category=ex.birads_category,
                        is_critical=False,
                    )
                    for ex in seed_patient.exams  # type: ignore[attr-defined]
                ],
            )

        # Act
        alerts_b4 = critical_result_alerts(to_snapshot(birads4_seed))
        alerts_b5 = critical_result_alerts(to_snapshot(birads5_seed))
        alerts_b2 = critical_result_alerts(to_snapshot(birads2_seed))

        # Assert
        assert len(alerts_b4) == 1 and alerts_b4[0].severity == AlertSeverity.HIGH
        assert len(alerts_b5) == 1 and alerts_b5[0].severity == AlertSeverity.CRITICAL
        assert alerts_b2 == []


# ==================================================================================================
# 3. find_interactions (P-045)
# ==================================================================================================


class TestFindInteractions:
    def test_tamoxifen_and_fluoxetine_in_active_medications(self) -> None:
        # Arrange
        meds = [_make_med("Tamoxifeno", "m1"), _make_med("Fluoxetina", "m2")]

        # Act
        findings = find_interactions(meds)

        # Assert
        assert len(findings) == 1
        assert findings[0].pair == ("tamoxifeno", "fluoxetina")
        assert findings[0].rule_code == RULE_CYP2D6
        assert findings[0].severity == AlertSeverity.HIGH

    def test_tamoxifen_and_paroxetine_in_active_medications(self) -> None:
        # Arrange
        meds = [_make_med("TAMOXIFENO 20MG", "m1"), _make_med("paroxetina", "m2")]

        # Act
        findings = find_interactions(meds)

        # Assert
        assert len(findings) == 1
        assert findings[0].pair == ("tamoxifeno", "paroxetina")
        assert findings[0].rule_code == RULE_CYP2D6
        assert findings[0].severity == AlertSeverity.HIGH

    def test_spironolactone_and_potassium_triggers_hyperkalemia(self) -> None:
        # Arrange
        meds = [_make_med("Espironolactona", "m1"), _make_med("Potassio oral", "m2")]

        # Act
        findings = find_interactions(meds)

        # Assert
        assert len(findings) == 1
        assert findings[0].pair == ("espironolactona", "potássio")
        assert findings[0].rule_code == RULE_HYPERKALEMIA
        assert findings[0].severity == AlertSeverity.HIGH

    def test_spironolactone_and_potassium_chloride_does_not_duplicate_generic_potassium(
        self,
    ) -> None:
        # Arrange
        meds = [_make_med("Espironolactona", "m1"), _make_med("Cloreto de Potássio", "m2")]

        # Act
        findings = find_interactions(meds)

        # Assert
        assert len(findings) == 1
        assert findings[0].pair == ("espironolactona", "cloreto de potássio")
        assert findings[0].rule_code == RULE_HYPERKALEMIA
        assert findings[0].severity == AlertSeverity.HIGH

    def test_metformin_and_iodinated_contrast_triggers_medium_lactic_acidosis(self) -> None:
        # Arrange
        meds = [_make_med("Metformina 850mg", "m1"), _make_med("Contraste Iodado", "m2")]

        # Act
        findings = find_interactions(meds)

        # Assert
        assert len(findings) == 1
        assert findings[0].pair == ("metformina", "contraste iodado")
        assert findings[0].rule_code == RULE_LACTIC_ACIDOSIS
        assert findings[0].severity == AlertSeverity.MEDIUM

    @pytest.mark.parametrize(
        ("active_drug", "suggestion_text", "expected_pair", "expected_rule"),
        [
            (
                "Tamoxifeno",
                "Considerar iniciar fluoxetina para sintomas vasomotores.",
                ("tamoxifeno", "fluoxetina"),
                RULE_CYP2D6,
            ),
            (
                "Fluoxetina",
                "Avaliar manutencao de tamoxifeno adjuvante.",
                ("tamoxifeno", "fluoxetina"),
                RULE_CYP2D6,
            ),
            (
                "Metformina",
                "Solicitar tomografia com contraste iodado endovenoso.",
                ("metformina", "contraste iodado"),
                RULE_LACTIC_ACIDOSIS,
            ),
            (
                "Espironolactona",
                "Prescrever suplementacao de potassio se necessario.",
                ("espironolactona", "potássio"),
                RULE_HYPERKALEMIA,
            ),
        ],
    )
    def test_detects_interaction_between_active_medication_and_suggestion_text(
        self,
        active_drug: str,
        suggestion_text: str,
        expected_pair: tuple[str, str],
        expected_rule: str,
    ) -> None:
        # Arrange
        meds = [_make_med(active_drug)]

        # Act
        findings = find_interactions(meds, suggestion_text=suggestion_text)

        # Assert
        assert len(findings) == 1
        assert findings[0].pair == expected_pair
        assert findings[0].rule_code == expected_rule

    def test_clean_medications_and_suggestion_return_no_interactions(self) -> None:
        # Arrange
        meds = [_make_med("Acido Folico", "m1"), _make_med("Colecalciferol", "m2")]

        # Act
        findings = find_interactions(
            meds,
            suggestion_text="Manter seguimento ambulatorial de rotina e exames periodicos.",
        )

        # Assert
        assert findings == []

    def test_empty_medications_never_triggers_even_if_pair_appears_in_suggestion(self) -> None:
        # Arrange & Act
        findings = find_interactions(
            [],
            suggestion_text="Tamoxifeno com fluoxetina e metformina com contraste iodado.",
        )

        # Assert
        assert findings == []


# ==================================================================================================
# 4. Roteadores condicionais (route_after_exam_check, confidence_router, route_after_safety)
# ==================================================================================================


class TestRouteAfterExamCheck:
    def test_routes_to_raise_alerts_when_alerts_present(self) -> None:
        # Arrange
        state = {"alerts": [_make_alert()]}

        # Act & Assert
        assert route_after_exam_check(state) == "raise_alerts"

    def test_routes_to_raise_alerts_when_pending_alerts_present(self) -> None:
        # Arrange
        state = {"pending_alerts": [{"rule_code": RULE_OVERDUE_EXAM}]}

        # Act & Assert
        assert route_after_exam_check(state) == "raise_alerts"

    def test_routes_to_raise_alerts_when_has_alerts_flag_true(self) -> None:
        # Arrange
        state = {"alerts": [], "has_alerts": True}

        # Act & Assert
        assert route_after_exam_check(state) == "raise_alerts"

    def test_routes_to_retrieve_protocols_when_no_alerts(self) -> None:
        # Arrange
        state = {"alerts": [], "pending_alerts": [], "has_alerts": False}

        # Act & Assert
        assert route_after_exam_check(state) == "retrieve_protocols"
        assert route_after_exam_check({}) == "retrieve_protocols"


class TestConfidenceRouter:
    @pytest.mark.parametrize(
        ("confidence", "attempts", "expected_route"),
        [
            ("high", 0, "generate"),
            ("high", 1, "generate"),
            ("high", 2, "generate"),
            ("HIGH", 0, "generate"),
            ("medium", 0, "expand_search"),
            ("medium", 1, "expand_search"),
            ("medium", 2, "no_basis"),
            ("medium", 3, "no_basis"),
            ("low", 0, "no_basis"),
            ("low", 1, "no_basis"),
            ("low", 2, "no_basis"),
            ("", 0, "no_basis"),
            (None, 0, "no_basis"),
            ("unknown", 0, "no_basis"),
            ("medium", "not-an-int", "no_basis"),
        ],
    )
    def test_confidence_router_truth_table(
        self,
        confidence: str | None,
        attempts: object,
        expected_route: str,
    ) -> None:
        # Arrange
        state = {
            "retrieval_confidence": confidence,
            "retrieval_attempts": attempts,
        }

        # Act
        route = confidence_router(state)

        # Assert
        assert route == expected_route


class TestRouteAfterSafety:
    @pytest.mark.parametrize(
        ("state", "expected_route"),
        [
            # Aprovado no guardrail -> human_approval
            ({"safety_passed": True, "revision_count": 0}, "human_approval"),
            ({"guardrail_result": {"allowed": True}, "revision_count": 0}, "human_approval"),
            (
                {"guardrail_result": SimpleNamespace(allowed=True), "revision_count": 1},
                "human_approval",
            ),
            # Reprovado com revision_count < 2 -> revise
            ({"safety_passed": False, "revision_count": 0}, "revise"),
            ({"safety_passed": False, "revision_count": 1}, "revise"),
            ({"guardrail_result": {"allowed": False}, "revision_count": 0}, "revise"),
            # Fail-closed: ausência de confirmação de segurança conta como reprovado
            ({"revision_count": 0}, "revise"),
            # Reprovado com revision_count >= 2 -> escalate
            ({"safety_passed": False, "revision_count": 2}, "escalate"),
            ({"safety_passed": False, "revision_count": 3}, "escalate"),
            ({"guardrail_result": {"allowed": False}, "revision_count": 2}, "escalate"),
            ({"safety_passed": False, "revision_count": "invalid"}, "escalate"),
            # Cost cap atingido (>= 0.05 USD) -> escalate (mesmo se safety_passed=True)
            (
                {
                    "safety_passed": True,
                    "llm_usage": [
                        {"node": "draft", "revision": 0, "estimated_cost_usd": 0.03},
                        {"node": "revise", "revision": 1, "estimated_cost_usd": 0.02},
                    ],
                },
                "escalate",
            ),
            (
                {"safety_passed": True, "total_cost_usd": 0.05},
                "escalate",
            ),
            # node_errors não vazio -> escalate (mesmo se safety_passed=True)
            (
                {
                    "safety_passed": True,
                    "node_errors": [NodeError(node="draft_suggestion", error_code="LLM_TIMEOUT")],
                },
                "escalate",
            ),
            (
                {
                    "safety_passed": True,
                    "node_errors": [{"node": "safety_review", "error_code": "GUARD_ERROR"}],
                },
                "escalate",
            ),
            # Flag escalated=True -> escalate
            ({"safety_passed": True, "escalated": True}, "escalate"),
        ],
    )
    def test_route_after_safety_truth_table(
        self,
        state: dict[str, object],
        expected_route: str,
    ) -> None:
        # Arrange & Act
        route = route_after_safety(state)

        # Assert
        assert route == expected_route


# ==================================================================================================
# 5. Reducers idempotentes (P-055)
# ==================================================================================================


class TestIdempotentReducers:
    def test_merge_alerts_by_key_deduplicates_updates_and_is_idempotent(self) -> None:
        # Arrange
        a1 = _make_alert(patient_code="PAC-001", rule_code=RULE_OVERDUE_EXAM, title="Inicial")
        a1_updated = _make_alert(
            patient_code="PAC-001",
            rule_code=RULE_OVERDUE_EXAM,
            severity=AlertSeverity.HIGH,
            title="Atualizado",
        )
        a2 = _make_alert(
            patient_code="PAC-001",
            rule_code=RULE_CRITICAL_RESULT_NO_CONDUCT,
            severity=AlertSeverity.CRITICAL,
            title="BI-RADS 5",
        )
        existing = [a1]
        incoming = [a1_updated, a2]

        # Act
        merged_once = merge_alerts_by_key(existing, incoming)
        merged_twice = merge_alerts_by_key(merged_once, incoming)

        # Assert
        assert existing == [a1]  # sem mutação in-place
        assert len(merged_once) == 2
        assert merged_once[0] == a1_updated
        assert merged_once[1] == a2
        assert merged_twice == merged_once

    def test_merge_alerts_by_key_handles_none_and_dict_entries(self) -> None:
        # Arrange
        entry = {
            "patient_code": "PAC-001",
            "rule_code": RULE_OVERDUE_EXAM,
            "thread_id": "thr-1",
            "title": "Dict alert",
        }

        # Act
        res_left_none = merge_alerts_by_key(None, [entry])
        res_right_none = merge_alerts_by_key([entry], None)
        res_both_none = merge_alerts_by_key(None, None)

        # Assert
        assert res_left_none == [entry]
        assert res_right_none == [entry]
        assert res_both_none == []

    def test_merge_usage_by_key_deduplicates_by_node_and_revision(self) -> None:
        # Arrange
        u0 = {"node": "draft", "revision": 0, "input_tokens": 100, "estimated_cost_usd": 0.001}
        u0_retry = {"node": "draft", "revision": 0, "input_tokens": 120, "estimated_cost_usd": 0.002}
        u1 = {"node": "draft", "revision": 1, "input_tokens": 150, "estimated_cost_usd": 0.003}
        existing = [u0]
        incoming = [u0_retry, u1]

        # Act
        merged_once = merge_usage_by_key(existing, incoming)
        merged_twice = merge_usage_by_key(merged_once, incoming)

        # Assert
        assert existing == [u0]
        assert merged_once == [u0_retry, u1]
        assert merged_twice == merged_once
        assert merge_usage_by_key(None, None) == []

    def test_merge_node_errors_deduplicates_by_node_and_error_code(self) -> None:
        # Arrange
        err_1 = NodeError(node="retrieve_protocols", error_code="VECTOR_TIMEOUT")
        err_1_dup = NodeError(node="retrieve_protocols", error_code="VECTOR_TIMEOUT")
        err_2 = {"node": "draft_suggestion", "error_code": "LLM_RATE_LIMIT"}
        existing = [err_1]
        incoming = [err_1_dup, err_2]

        # Act
        merged_once = merge_node_errors(existing, incoming)
        merged_twice = merge_node_errors(merged_once, incoming)

        # Assert
        assert existing == [err_1]
        assert len(merged_once) == 2
        assert merged_once[0] == err_1_dup
        assert merged_once[1] == err_2
        assert merged_twice == merged_once
        assert merge_node_errors(None, None) == []
