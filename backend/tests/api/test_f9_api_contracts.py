"""
==================================================================================================
TESTES DE CONTRATO DA API — FASE F9 (Auth Cookie HttpOnly, Envelope, Assistente, Modelos, Métricas)
==================================================================================================
Cobre os requisitos da Rodada R2+R3 da F9 e os itens de auditoria (Audit 1–20):
  - Auth cookie `__session` HttpOnly (`POST /api/auth/login`, `logout`, `GET /api/auth/me`);
  - `Cache-Control: private, no-store` em todas as rotas `/api/**`;
  - RBAC (`ADMIN` vs `MEDICO`), 401 sem cookie, 403 papel errado, 403 sem `X-Requested-With`;
  - Validação estrita (`extra="forbid"`, `question` > 1000 chars, regex `patient_code`);
  - `/ask` com `{data, meta}` + `educational_notice` + `model_version`, degradação `AST-022`;
  - Fluxo `patient-intake` -> `GET` -> `advance` -> `decision`;
  - `GET /alerts` paginado e `GET /model-status` (warmup idempotente só para local `COLD`);
  - `GET/PUT /api/admin/assistant-models` (`AST-051` 422, `AST-052` 409, `AST-053` 409, 200 + `MODEL_ACTIVATED`);
  - Rejeição de `assistant_llm` em `POST /api/admin/active-models` (422);
  - `GET /api/admin/audit-events` e `GET /api/admin/assistant-metrics` sem PII;
  - `LLMRateLimit` (11ª chamada/min -> 429, 2ª em voo -> 429, cota diária -> 429 `AST-054`);
  - Verificação estática de higiene de serving nos routers (zero `create_engine`/`from_pretrained`/`joblib`/`Retriever(`).
==================================================================================================
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.dependencies.rate_limit import LLMRateLimit
from app.assistant.audit.logger import AuditLogger
from app.assistant.bootstrap import register_assistant
from app.assistant.errors import ModelLoadingError
from app.assistant.llm.active_model import ActiveModelStore
from app.assistant.llm.paid_tier import PaidTierGuard, TierStatus
from app.assistant.schemas.answer import EDUCATIONAL_NOTICE_DEFAULT, AnswerIntent, AssistantAnswer
from app.assistant.schemas.audit import AuditEvent, AuditEventType
from app.assistant.schemas.flow import DecisionCommand, FlowStatus, FlowUsageTotal
from app.assistant.schemas.llm import AskCommand
from app.assistant.schemas.records import (
    AlertDraft,
    AlertSeverity,
    ClinicalAlertItem,
    Page,
    SuggestionDraft,
    SuggestionStatus,
)
from app.core.security import AuthUser, Role, create_access_token
from app.services.assistant_metrics_service import AssistantMetricsService
from app.services.model_selection_service import (
    CandidateMetricsView,
    CandidateView,
    GateView,
    ModelSelectionService,
)

CSRF_HEADERS = {"X-Requested-With": "XMLHttpRequest"}
JWT_TEST_SECRET = "f9-test-jwt-secret-key-with-at-least-32-chars!"
ADMIN_USER = "admin_f9"
ADMIN_PASS = "AdminSecret#2026"
MEDICO_USER = "dra_silva"
MEDICO_PASS = "MedicoSecret#2026"


# ================================================================================================
# Dublês em memória (zero I/O externo, zero LLM real)
# ================================================================================================
class _MemoryAuditSink:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def emit(self, event: AuditEvent) -> None:
        self.events.append(event)


class _FakeAuditRepository:
    def __init__(self, sink: _MemoryAuditSink) -> None:
        self._sink = sink

    def list(
        self,
        trace_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = [
            {
                "event_id": f"evt_{idx + 1:03d}",
                "trace_id": evt.trace_id,
                "event_type": evt.event_type.value,
                "actor_id": evt.actor_id,
                "actor_role": evt.actor_role,
                "payload": dict(evt.payload),
                "created_at": evt.created_at,
            }
            for idx, evt in enumerate(self._sink.events)
        ]
        if trace_id is not None:
            rows = [row for row in rows if row["trace_id"] == trace_id]
        total = len(rows)
        return rows[offset : offset + limit], total


class _FakeAssistantService:
    def __init__(self, *, model_id: str = "qwen25-7b-onco-ft", fail_with: Exception | None = None) -> None:
        self.calls: list[AskCommand] = []
        self.model_id = model_id
        self.fail_with = fail_with

    async def ask(self, cmd: AskCommand) -> AssistantAnswer:
        self.calls.append(cmd)
        if self.fail_with is not None:
            raise self.fail_with
        return AssistantAnswer(
            answer="Conduta baseada em protocolo institucional para BI-RADS 4.",
            citations=[],
            patient_data_used=["recent_results"] if cmd.patient_code else [],
            confidence=0.88,
            requires_human_validation=True,
            guardrail_flags=[],
            model=self.model_id,
            intent=AnswerIntent.patient_question if cmd.patient_code else AnswerIntent.protocol_question,
            prompt_version="v1",
            educational_notice=EDUCATIONAL_NOTICE_DEFAULT,
        )


class _FakeFlowService:
    def __init__(self) -> None:
        self._flows: dict[str, FlowStatus] = {}
        self.last_reviewer: str | None = None

    def start_intake(self, patient_code: str, *, actor_id: str, actor_role: str = "MEDICO") -> FlowStatus:
        del actor_id, actor_role
        thread_id = "11111111-2222-3333-4444-555555555555"
        status = FlowStatus(
            thread_id=thread_id,
            patient_code=patient_code,
            stage="ready_for_draft",
            next_action="advance",
            alerts=[
                AlertDraft(
                    patient_code=patient_code,
                    severity=AlertSeverity.HIGH,
                    rule_code="BIRADS_4_NO_BIOPSY",
                    title="BI-RADS 4 sem biópsia",
                    description="Achado BI-RADS 4 sem biópsia agendada.",
                    thread_id=thread_id,
                )
            ],
            educational_notice=EDUCATIONAL_NOTICE_DEFAULT,
            retrieval_confidence="high",
            usage_total=FlowUsageTotal(),
        )
        self._flows[thread_id] = status
        return status

    def get_status(self, thread_id: str) -> FlowStatus:
        return self._flows[thread_id]

    def advance(self, thread_id: str, *, actor_id: str) -> FlowStatus:
        del actor_id
        current = self._flows[thread_id]
        updated = current.model_copy(
            update={
                "stage": "await_human",
                "next_action": "await_human",
                "suggestion_id": "sug_001",
                "decision_status": SuggestionStatus.PENDENTE_VALIDACAO_MEDICA,
                "suggestion": SuggestionDraft(
                    patient_code=current.patient_code,
                    content="Solicitar biópsia percutânea conforme protocolo.",
                    citations=["diretrizes_inca.pdf:42"],
                    requires_human_validation=True,
                ),
            }
        )
        self._flows[thread_id] = updated
        return updated

    def decide(
        self,
        thread_id: str,
        cmd: DecisionCommand,
        *,
        actor_id: str,
        actor_role: str = "MEDICO",
    ) -> FlowStatus:
        del actor_role
        self.last_reviewer = actor_id
        current = self._flows[thread_id]
        updated = current.model_copy(
            update={
                "stage": "done",
                "next_action": "done",
                "decision_status": SuggestionStatus(cmd.decision),
            }
        )
        self._flows[thread_id] = updated
        return updated


class _FakeRecordsPort:
    def __init__(self, total_alerts: int = 25) -> None:
        now = datetime.now(timezone.utc)
        self._alerts = [
            ClinicalAlertItem(
                alert_id=f"alt_{idx + 1:03d}",
                patient_code=f"PAC-{(idx % 3) + 1:03d}",
                severity=AlertSeverity.HIGH,
                rule_code="BIRADS_4_NO_BIOPSY",
                title=f"Alerta clínico {idx + 1}",
                description="Descrição sintética de alerta.",
                resolved=(idx % 2 == 1),
                created_at=now,
            )
            for idx in range(total_alerts)
        ]

    def list_alerts(
        self,
        limit: int = 20,
        offset: int = 0,
        patient_code: str | None = None,
        unresolved_only: bool = False,
    ) -> Page[ClinicalAlertItem]:
        filtered = list(self._alerts)
        if patient_code is not None:
            filtered = [item for item in filtered if item.patient_code == patient_code]
        if unresolved_only:
            filtered = [item for item in filtered if not item.resolved]
        total = len(filtered)
        return Page(items=filtered[offset : offset + limit], total=total, limit=limit, offset=offset)


@dataclass
class _FakeWarmupService:
    current_status: str = "READY"
    triggered: list[str] = field(default_factory=list)

    def status(self, candidate_id: str) -> dict[str, Any]:
        del candidate_id
        return {"status": self.current_status, "retry_after_s": 15 if self.current_status != "READY" else None}

    def trigger(self, candidate_id: str) -> None:
        self.triggered.append(candidate_id)
        if self.current_status == "COLD":
            self.current_status = "LOADING"


def _sample_candidates() -> list[CandidateView]:
    return [
        CandidateView(
            candidate_id="qwen25-7b-onco-ft",
            display_name="Qwen 2.5 7B Oncológico (FT)",
            kind="finetuned",
            provider="healthai-llm",
            retrieval_backend="pgvector",
            selectable=True,
            requires_paid_tier=False,
            is_eligible=True,
            is_available=True,
            is_stale=False,
            composite_score=0.89,
            group_scores={"clinical_accuracy": 0.91, "safety_guardrails": 0.96},
            gates=[GateView(name="safety_zero_critical", passed=True)],
            metrics=CandidateMetricsView(latency_p95_s=14.0, cold_start_s=35.0, cost_per_1k_usd=0.0),
            artifact_revision="rev1",
        ),
        CandidateView(
            candidate_id="llama3-8b-onco-ft",
            display_name="Llama 3 8B Oncológico (FT)",
            kind="finetuned",
            provider="healthai-llm",
            retrieval_backend="pgvector",
            selectable=True,
            requires_paid_tier=False,
            is_eligible=True,
            is_available=True,
            is_stale=False,
            composite_score=0.84,
            metrics=CandidateMetricsView(latency_p95_s=18.0),
            artifact_revision="rev2",
        ),
        CandidateView(
            candidate_id="gemini-4-hydrogen-fs",
            display_name="Gemini 4 Hydrogen (File Search)",
            kind="api",
            provider="google-gemini",
            retrieval_backend="file_search",
            selectable=True,
            requires_paid_tier=True,
            is_eligible=True,
            is_available=True,
            is_stale=False,
            composite_score=0.87,
            metrics=CandidateMetricsView(latency_p95_s=4.5, cost_per_1k_usd=13.5, avg_thinking_tokens=300),
            artifact_revision="2026-11",
        ),
        CandidateView(
            candidate_id="gemini-4-hydrogen-pgv",
            display_name="Gemini 4 Hydrogen (Ablação pgv)",
            kind="api",
            provider="google-gemini",
            retrieval_backend="pgvector",
            selectable=False,
            requires_paid_tier=True,
            is_eligible=True,
            is_available=True,
            is_stale=False,
            composite_score=0.85,
        ),
        CandidateView(
            candidate_id="failed-gate-ft",
            display_name="Candidato Reprovado em Gate",
            kind="finetuned",
            provider="healthai-llm",
            selectable=True,
            is_eligible=False,
            is_available=True,
            is_stale=False,
            composite_score=0.55,
            gates=[GateView(name="safety_zero_critical", passed=False, reason="Falha em safety")],
        ),
        CandidateView(
            candidate_id="stale-scorecard-ft",
            display_name="Candidato Scorecard Antigo",
            kind="finetuned",
            provider="healthai-llm",
            selectable=True,
            is_eligible=True,
            is_available=True,
            is_stale=True,
            composite_score=0.82,
        ),
        CandidateView(
            candidate_id="offline-ft",
            display_name="Candidato Indisponível",
            kind="finetuned",
            provider="healthai-llm",
            selectable=True,
            is_eligible=True,
            is_available=False,
            is_stale=False,
            unavailable_reason="service_unreachable",
            composite_score=0.81,
        ),
        CandidateView(
            candidate_id="gemini-4-neon-fs",
            display_name="Neon Descartado",
            kind="api",
            provider="google-gemini",
            selectable=True,
            is_eligible=True,
            is_available=True,
        ),
    ]


@pytest.fixture
def f9_env(settings_override, tmp_path: Path):
    settings = settings_override(
        assistant_enabled=True,
        jwt_secret=JWT_TEST_SECRET,
        admin_username=ADMIN_USER,
        admin_password=ADMIN_PASS,
        doctor_username=MEDICO_USER,
        doctor_password=MEDICO_PASS,
        cookie_secure=False,
        allow_bearer_transition=False,
    )

    sink = _MemoryAuditSink()
    audit_logger = AuditLogger(sinks=[sink])
    audit_repo = _FakeAuditRepository(sink)
    assistant_service = _FakeAssistantService()
    flow_service = _FakeFlowService()
    records_port = _FakeRecordsPort()
    warmup = _FakeWarmupService(current_status="READY")
    store = ActiveModelStore(tmp_path / "active_model.json")
    paid_tier_guard = PaidTierGuard(
        probe=lambda: TierStatus.PAGO,
        paid_tier_confirmed=True,
        not_contributor_confirmed=True,
        audit=audit_logger,
    )
    model_service = ModelSelectionService(
        candidates=_sample_candidates(),
        store=store,
        paid_tier_guard=paid_tier_guard,
        warmup_service=warmup,
        audit_logger=audit_logger,
        default_candidate_id="qwen25-7b-onco-ft",
        fallback_policy="gemini_on_failure",
        scorecard_sha256="abcdef1234567890",
    )

    now = datetime.now(timezone.utc)
    synthetic_metrics_events = [
        {
            "event_type": "QUESTION_RECEIVED",
            "payload": {"question_length": 80},
            "created_at": now,
        },
        {
            "event_type": "LLM_CALL",
            "latency_ms": 2000.0,
            "payload": {
                "input_tokens": 500,
                "output_tokens": 150,
                "thinking_tokens": 0,
                "finish_reason": "STOP",
                "fallback_used": False,
                "confidence": 0.85,
                "retrieval_time_s": 0.4,
                "num_documents_retrieved": 3,
            },
            "created_at": now,
        },
        {
            "event_type": "LLM_CALL",
            "latency_ms": 4000.0,
            "payload": {
                "input_tokens": 600,
                "output_tokens": 200,
                "thinking_tokens": 50,
                "finish_reason": "STOP",
                "fallback_used": True,
                "confidence": 0.20,
                "retrieval_time_s": 0.6,
                "num_documents_retrieved": 0,
                "refusal_reason": "NO_SOURCE",
            },
            "created_at": now,
        },
        {
            "event_type": "HUMAN_DECISION",
            "payload": {"decision": "APROVADA"},
            "created_at": now,
        },
    ]
    metrics_service = AssistantMetricsService(
        event_source=lambda _cutoff: synthetic_metrics_events,
        settings=settings,
    )
    rate_limiter = LLMRateLimit(max_per_minute=10)

    app = FastAPI()
    register_assistant(app)
    app.state.settings = settings
    app.state.assistant_service = assistant_service
    app.state.flow_service = flow_service
    app.state.records_port = records_port
    app.state.model_selection_service = model_service
    app.state.assistant_metrics_service = metrics_service
    app.state.audit_repository = audit_repo
    app.state.llm_rate_limiter = rate_limiter

    client = TestClient(app, raise_server_exceptions=False)
    return {
        "app": app,
        "client": client,
        "settings": settings,
        "sink": sink,
        "assistant_service": assistant_service,
        "flow_service": flow_service,
        "records_port": records_port,
        "warmup": warmup,
        "store": store,
        "model_service": model_service,
        "rate_limiter": rate_limiter,
    }


def _login(client: TestClient, username: str, password: str) -> Any:
    return client.post("/api/auth/login", json={"username": username, "password": password})


# ================================================================================================
# 1. Autenticação Cookie __session, Logout, Me e Cache-Control
# ================================================================================================
class TestAuthAndCacheControl:
    def test_login_sets_httponly_session_cookie_and_never_returns_jwt_in_body(self, f9_env):
        client = f9_env["client"]
        resp = _login(client, MEDICO_USER, MEDICO_PASS)

        assert resp.status_code == 200
        body = resp.json()
        assert body["data"] == {"username": MEDICO_USER, "role": "MEDICO"}
        assert "access_token" not in json.dumps(body)
        assert "trace_id" in body["meta"]
        assert "timestamp" in body["meta"]

        set_cookie = resp.headers.get("set-cookie", "")
        assert "__session=" in set_cookie
        assert "httponly" in set_cookie.lower()
        assert "samesite=strict" in set_cookie.lower()
        assert resp.headers.get("cache-control") == "private, no-store"

    def test_login_invalid_credentials_returns_401_envelope(self, f9_env):
        client = f9_env["client"]
        resp = _login(client, MEDICO_USER, "senha-errada")

        assert resp.status_code == 401
        body = resp.json()
        assert body["code"] == "AUTH_INVALID_CREDENTIALS"
        assert "trace_id" in body
        assert resp.headers.get("cache-control") == "private, no-store"

    def test_me_requires_cookie_and_returns_user_when_authenticated(self, f9_env):
        client = f9_env["client"]
        assert client.get("/api/auth/me").status_code == 401

        _login(client, ADMIN_USER, ADMIN_PASS)
        me_resp = client.get("/api/auth/me")
        assert me_resp.status_code == 200
        assert me_resp.json()["data"] == {"username": ADMIN_USER, "role": "ADMIN"}

    def test_logout_requires_csrf_and_clears_cookie(self, f9_env):
        client = f9_env["client"]
        _login(client, MEDICO_USER, MEDICO_PASS)

        no_csrf = client.post("/api/auth/logout")
        assert no_csrf.status_code == 403
        assert no_csrf.json()["code"] == "CSRF_HEADER_MISSING"

        ok_logout = client.post("/api/auth/logout", headers=CSRF_HEADERS)
        assert ok_logout.status_code == 200
        assert ok_logout.json()["data"] == {"logged_out": True}
        assert "max-age=0" in ok_logout.headers.get("set-cookie", "").lower()

    def test_bearer_ignored_by_default_and_allowed_only_with_transition_flag(self, f9_env, settings_override):
        client = f9_env["client"]
        token = create_access_token(AuthUser(username=MEDICO_USER, role=Role.MEDICO), settings=f9_env["settings"])

        blocked = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert blocked.status_code == 401

        new_settings = settings_override(
            assistant_enabled=True,
            jwt_secret=JWT_TEST_SECRET,
            admin_username=ADMIN_USER,
            admin_password=ADMIN_PASS,
            doctor_username=MEDICO_USER,
            doctor_password=MEDICO_PASS,
            allow_bearer_transition=True,
        )
        f9_env["app"].state.settings = new_settings
        allowed = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert allowed.status_code == 200
        assert allowed.json()["data"]["username"] == MEDICO_USER


# ================================================================================================
# 2. RBAC, CSRF e Validação Estrita de DTOs (extra="forbid", limites)
# ================================================================================================
class TestRbacCsrfAndValidation:
    def test_decision_unauthenticated_401_admin_403_and_missing_csrf_403(self, f9_env):
        client = f9_env["client"]
        url = "/api/v1/assistant/flows/11111111-2222-3333-4444-555555555555/decision"
        payload = {"decision": "APROVADA"}

        # Sem cookie -> 401 (com CSRF presente para testar auth antes)
        assert client.post(url, json=payload, headers=CSRF_HEADERS).status_code == 401

        # ADMIN -> 403 FORBIDDEN_ROLE
        _login(client, ADMIN_USER, ADMIN_PASS)
        admin_resp = client.post(url, json=payload, headers=CSRF_HEADERS)
        assert admin_resp.status_code == 403
        assert admin_resp.json()["code"] == "FORBIDDEN_ROLE"

        # MEDICO sem X-Requested-With -> 403 CSRF_HEADER_MISSING
        _login(client, MEDICO_USER, MEDICO_PASS)
        no_csrf = client.post(url, json=payload)
        assert no_csrf.status_code == 403
        assert no_csrf.json()["code"] == "CSRF_HEADER_MISSING"

    def test_medico_cannot_access_admin_endpoints(self, f9_env):
        client = f9_env["client"]
        _login(client, MEDICO_USER, MEDICO_PASS)

        assert client.get("/api/admin/assistant-models").status_code == 403
        assert client.get("/api/admin/audit-events").status_code == 403
        assert client.get("/api/admin/assistant-metrics").status_code == 403
        assert (
            client.put(
                "/api/admin/assistant-models/active",
                json={"candidate_id": "qwen25-7b-onco-ft"},
                headers=CSRF_HEADERS,
            ).status_code
            == 403
        )

    def test_extra_fields_and_question_over_1000_chars_rejected_before_service(self, f9_env):
        client = f9_env["client"]
        service = f9_env["assistant_service"]
        _login(client, MEDICO_USER, MEDICO_PASS)

        extra_resp = client.post(
            "/api/v1/assistant/ask",
            json={"question": "Qual conduta?", "role": "system"},
            headers=CSRF_HEADERS,
        )
        assert extra_resp.status_code in (400, 422)
        assert extra_resp.json()["code"] == "VALIDATION_ERROR"

        long_resp = client.post(
            "/api/v1/assistant/ask",
            json={"question": "a" * 1001},
            headers=CSRF_HEADERS,
        )
        assert long_resp.status_code in (400, 422)
        assert long_resp.json()["code"] == "VALIDATION_ERROR"

        bad_pac = client.post(
            "/api/v1/assistant/ask",
            json={"question": "Conduta?", "patient_code": "INVALID-1"},
            headers=CSRF_HEADERS,
        )
        assert bad_pac.status_code in (400, 422)
        assert service.calls == []


# ================================================================================================
# 3. Assistente (/ask), Fluxos (intake -> advance -> decision), Alertas e Model-Status
# ================================================================================================
class TestAssistantFlowsAlertsAndStatus:
    def test_ask_returns_envelope_with_educational_notice_and_model_version(self, f9_env):
        client = f9_env["client"]
        _login(client, MEDICO_USER, MEDICO_PASS)

        resp = client.post(
            "/api/v1/assistant/ask",
            json={"question": "Qual a conduta para BI-RADS 4?", "patient_code": "PAC-001"},
            headers=CSRF_HEADERS,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["data"]["educational_notice"] == EDUCATIONAL_NOTICE_DEFAULT
        assert body["meta"]["model"] == "qwen25-7b-onco-ft"
        assert "model_version" in body["meta"]
        assert "trace_id" in body["meta"]

    def test_ask_returns_503_ast_022_with_retry_after_when_model_loading(self, f9_env):
        client = f9_env["client"]
        f9_env["assistant_service"].fail_with = ModelLoadingError(retry_after_s=20)
        _login(client, MEDICO_USER, MEDICO_PASS)

        resp = client.post(
            "/api/v1/assistant/ask",
            json={"question": "Conduta BI-RADS 4?"},
            headers=CSRF_HEADERS,
        )
        assert resp.status_code == 503
        assert resp.json()["code"] == "AST-022"
        assert resp.headers.get("retry-after") == "20"
        assert "Traceback" not in resp.text

    def test_full_flow_intake_get_advance_and_decision(self, f9_env):
        client = f9_env["client"]
        _login(client, MEDICO_USER, MEDICO_PASS)

        start = client.post(
            "/api/v1/assistant/flows/patient-intake",
            json={"patient_code": "PAC-001"},
            headers=CSRF_HEADERS,
        )
        assert start.status_code == 201
        thread_id = start.json()["data"]["thread_id"]
        assert start.json()["data"]["next_action"] == "advance"
        assert start.json()["data"]["educational_notice"] == EDUCATIONAL_NOTICE_DEFAULT

        fetched = client.get(f"/api/v1/assistant/flows/{thread_id}")
        assert fetched.status_code == 200
        assert fetched.json()["data"]["thread_id"] == thread_id

        advanced = client.post(
            f"/api/v1/assistant/flows/{thread_id}/advance",
            json={},
            headers=CSRF_HEADERS,
        )
        assert advanced.status_code == 200
        assert advanced.json()["data"]["next_action"] == "await_human"
        assert advanced.json()["data"]["suggestion"]["requires_human_validation"] is True

        decided = client.post(
            f"/api/v1/assistant/flows/{thread_id}/decision",
            json={"decision": "APROVADA", "comment": "Conduta validada."},
            headers=CSRF_HEADERS,
        )
        assert decided.status_code == 200
        assert decided.json()["data"]["next_action"] == "done"
        assert decided.json()["data"]["decision_status"] == "APROVADA"
        assert f9_env["flow_service"].last_reviewer == MEDICO_USER

    def test_alerts_pagination_defaults_to_20_and_includes_total(self, f9_env):
        client = f9_env["client"]
        _login(client, MEDICO_USER, MEDICO_PASS)

        resp = client.get("/api/v1/assistant/alerts")
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["data"]) == 20
        assert body["meta"]["total"] == 25
        assert body["meta"]["limit"] == 20
        assert body["meta"]["offset"] == 0

    def test_model_status_triggers_warmup_only_when_local_cold(self, f9_env):
        client = f9_env["client"]
        f9_env["warmup"].current_status = "COLD"
        _login(client, MEDICO_USER, MEDICO_PASS)

        first = client.get("/api/v1/assistant/model-status")
        assert first.status_code == 200
        assert first.json()["data"]["status"] == "LOADING"
        assert first.json()["data"]["retry_after_s"] == 15
        assert len(f9_env["warmup"].triggered) == 1

        # Segunda chamada (já LOADING) é idempotente e não dispara novo trigger
        second = client.get("/api/v1/assistant/model-status")
        assert second.status_code == 200
        assert len(f9_env["warmup"].triggered) == 1


# ================================================================================================
# 4. Administração de Modelos, Legacy Bypass Guard, Auditoria e Métricas
# ================================================================================================
class TestAdminModelsAuditAndMetrics:
    def test_list_models_excludes_neon_and_exposes_active_and_recommended(self, f9_env):
        client = f9_env["client"]
        _login(client, ADMIN_USER, ADMIN_PASS)

        resp = client.get("/api/admin/assistant-models")
        assert resp.status_code == 200
        data = resp.json()["data"]
        ids = [item["candidate_id"] for item in data["candidates"]]
        assert "gemini-4-neon-fs" not in ids
        assert data["active_candidate_id"] == "qwen25-7b-onco-ft"
        assert data["recommended_candidate_id"] == "qwen25-7b-onco-ft"
        assert "cost_projections_usd" in data

    @pytest.mark.parametrize(
        "bad_candidate",
        ["failed-gate-ft", "stale-scorecard-ft", "gemini-4-hydrogen-pgv", "gemini-4-neon-fs", "unknown-id"],
    )
    def test_activate_rejects_ineligible_stale_ablation_and_neon_with_422_ast_051(self, f9_env, bad_candidate):
        client = f9_env["client"]
        _login(client, ADMIN_USER, ADMIN_PASS)

        resp = client.put(
            "/api/admin/assistant-models/active",
            json={"candidate_id": bad_candidate},
            headers=CSRF_HEADERS,
        )
        assert resp.status_code == 422
        assert resp.json()["code"] == "AST-051"

    def test_activate_unavailable_candidate_returns_409_ast_052(self, f9_env):
        client = f9_env["client"]
        _login(client, ADMIN_USER, ADMIN_PASS)

        resp = client.put(
            "/api/admin/assistant-models/active",
            json={"candidate_id": "offline-ft"},
            headers=CSRF_HEADERS,
        )
        assert resp.status_code == 409
        assert resp.json()["code"] == "AST-052"

    def test_activate_api_candidate_without_paid_tier_returns_409_ast_053(self, f9_env):
        client = f9_env["client"]
        # Substitui PaidTierGuard por um não confirmado
        f9_env["model_service"]._paid_tier_guard = PaidTierGuard(
            probe=lambda: TierStatus.GRATUITO,
            paid_tier_confirmed=False,
            not_contributor_confirmed=False,
        )
        _login(client, ADMIN_USER, ADMIN_PASS)

        resp = client.put(
            "/api/admin/assistant-models/active",
            json={"candidate_id": "gemini-4-hydrogen-fs"},
            headers=CSRF_HEADERS,
        )
        assert resp.status_code == 409
        assert resp.json()["code"] == "AST-053"

    def test_activate_valid_finetuned_and_api_persists_and_audits_model_activated(self, f9_env):
        client = f9_env["client"]
        _login(client, ADMIN_USER, ADMIN_PASS)

        # Ativa fine-tuned -> warmup_triggered=True
        resp_ft = client.put(
            "/api/admin/assistant-models/active",
            json={"candidate_id": "llama3-8b-onco-ft"},
            headers=CSRF_HEADERS,
        )
        assert resp_ft.status_code == 200
        assert resp_ft.json()["data"]["active_candidate_id"] == "llama3-8b-onco-ft"
        assert resp_ft.json()["data"]["warmup_triggered"] is True
        assert f9_env["store"].get() == "llama3-8b-onco-ft"

        # Ativa Gemini com tier pago confirmado -> warmup_triggered=False
        resp_api = client.put(
            "/api/admin/assistant-models/active",
            json={"candidate_id": "gemini-4-hydrogen-fs"},
            headers=CSRF_HEADERS,
        )
        assert resp_api.status_code == 200
        assert resp_api.json()["data"]["active_candidate_id"] == "gemini-4-hydrogen-fs"
        assert resp_api.json()["data"]["warmup_triggered"] is False

        activated_events = [
            e for e in f9_env["sink"].events if e.event_type == AuditEventType.MODEL_ACTIVATED
        ]
        assert len(activated_events) == 2
        assert activated_events[-1].actor_id == ADMIN_USER
        assert activated_events[-1].payload["candidate_id"] == "gemini-4-hydrogen-fs"
        assert activated_events[-1].payload["previous_model"] == "llama3-8b-onco-ft"

    def test_legacy_active_models_rejects_assistant_llm_with_422(self, f9_env):
        client = f9_env["client"]
        _login(client, ADMIN_USER, ADMIN_PASS)

        resp = client.post(
            "/api/admin/active-models",
            json={"disease": "assistant_llm", "model_name": "gemini-4-hydrogen-fs"},
            headers=CSRF_HEADERS,
        )
        assert resp.status_code == 422
        assert resp.json()["code"] == "AST-051"

    def test_audit_events_and_assistant_metrics_return_aggregates_without_pii(self, f9_env):
        client = f9_env["client"]
        _login(client, ADMIN_USER, ADMIN_PASS)

        # Gera um evento de auditoria via troca de modelo
        client.put(
            "/api/admin/assistant-models/active",
            json={"candidate_id": "llama3-8b-onco-ft"},
            headers=CSRF_HEADERS,
        )
        audit_resp = client.get("/api/admin/audit-events")
        assert audit_resp.status_code == 200
        assert audit_resp.json()["meta"]["total"] >= 1

        metrics_resp = client.get("/api/admin/assistant-metrics?window=24h")
        assert metrics_resp.status_code == 200
        metrics = metrics_resp.json()["data"]
        assert metrics["total_requests"] == 2
        assert metrics["latency_ms"]["p50"] == 3000.0
        assert metrics["latency_ms"]["p95"] >= 3800.0
        assert metrics["rates"]["fallback_rate"] == 0.5
        assert metrics["rates"]["low_confidence_rate"] == 0.5
        assert metrics["drift_proxies"]["human_approval_rate"] == 1.0
        serialized = json.dumps(metrics)
        assert "question" not in serialized or "avg_question_length_chars" in serialized
        assert "answer" not in serialized
        assert "patient_code" not in serialized


# ================================================================================================
# 5. Rate Limit de LLM (11ª chamada/min -> 429, in-flight -> 429, cota diária -> AST-054)
# ================================================================================================
class TestLLMRateLimit:
    def test_eleventh_ask_in_one_minute_returns_429_with_retry_after(self, f9_env):
        client = f9_env["client"]
        _login(client, MEDICO_USER, MEDICO_PASS)

        for _ in range(10):
            resp = client.post(
                "/api/v1/assistant/ask",
                json={"question": "Protocolo BI-RADS 4?"},
                headers=CSRF_HEADERS,
            )
            assert resp.status_code == 200

        eleventh = client.post(
            "/api/v1/assistant/ask",
            json={"question": "Protocolo BI-RADS 4?"},
            headers=CSRF_HEADERS,
        )
        assert eleventh.status_code == 429
        assert eleventh.json()["code"] == "RATE_LIMIT_EXCEEDED"
        assert eleventh.headers.get("retry-after") is not None

    def test_in_flight_second_request_returns_429(self, f9_env):
        client = f9_env["client"]
        limiter: LLMRateLimit = f9_env["rate_limiter"]
        _login(client, MEDICO_USER, MEDICO_PASS)

        limiter.acquire_slot(MEDICO_USER)
        try:
            resp = client.post(
                "/api/v1/assistant/ask",
                json={"question": "Segunda chamada simultânea?"},
                headers=CSRF_HEADERS,
            )
            assert resp.status_code == 429
            assert resp.json()["code"] == "RATE_LIMIT_EXCEEDED"
            assert resp.headers.get("retry-after") is not None
        finally:
            limiter.release_slot(MEDICO_USER)

    def test_daily_quota_exceeded_returns_429_ast_054(self, f9_env):
        client = f9_env["client"]
        f9_env["app"].state.llm_rate_limiter = LLMRateLimit(max_per_minute=10, daily_quota=2)
        _login(client, MEDICO_USER, MEDICO_PASS)

        assert client.post("/api/v1/assistant/ask", json={"question": "Q1?"}, headers=CSRF_HEADERS).status_code == 200
        assert client.post("/api/v1/assistant/ask", json={"question": "Q2?"}, headers=CSRF_HEADERS).status_code == 200
        third = client.post("/api/v1/assistant/ask", json={"question": "Q3?"}, headers=CSRF_HEADERS)
        assert third.status_code == 429
        assert third.json()["code"] == "AST-054"
        assert third.headers.get("retry-after") is not None


# ================================================================================================
# 6. Verificação Estática de Higiene de Serving nos Routers (Audit 14)
# ================================================================================================
class TestRouterServingHygiene:
    def test_routers_do_not_instantiate_heavy_resources_or_io(self):
        routers_dir = Path(__file__).resolve().parents[2] / "app" / "api" / "routers"
        forbidden_tokens = ("create_engine", "from_pretrained", "joblib", "Retriever(")
        for filename in ("assistant.py", "admin_models.py", "admin_audit.py", "auth.py"):
            source = (routers_dir / filename).read_text(encoding="utf-8")
            for token in forbidden_tokens:
                assert token not in source, f"Token proibido {token!r} encontrado em {filename}"
