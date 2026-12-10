"""
==================================================================================================
MÓDULO: app/services/assistant_metrics_service.py — Métricas de Operação e Drift do LLM (F9 9.13)
==================================================================================================
Objetivo:
    Agregar exclusivamente metadados técnicos da trilha de auditoria (`LLM_CALL`, `RETRIEVAL`,
    `RETRIEVAL_FAILED`, `GUARDRAIL_BLOCK`, `HUMAN_DECISION`, `LLM_FALLBACK`, `QUESTION_RECEIVED`)
    em uma janela temporal configurável:
      - Latência `p50` e `p95` (ms);
      - Médias de tokens (`input`, `output`, `thinking`);
      - Taxas operacionais (`fallback`, `refusal`, `no_source`, `truncation`, `low_confidence`);
      - Proxies de Data Drift (tamanho da pergunta, score/tempo de recuperação, taxa de 0 docs);
      - Proxies de Concept Drift (taxa de aprovação/rejeição humana);
      - Alertas informativos com limiares lidos de `AssistantSettings` (sem números mágicos e sem
        retreinamento automático).
    ZERO PII e ZERO texto bruto de pergunta ou resposta.
==================================================================================================
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Final

from app.core.settings import AssistantSettings, get_settings

WINDOW_TO_HOURS: Final[dict[str, int]] = {
    "24h": 24,
    "7d": 24 * 7,
    "30d": 24 * 30,
}


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(float(ordered[0]), 2)
    rank = (pct / 100.0) * (len(ordered) - 1)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return round(float(ordered[lower]), 2)
    fraction = rank - lower
    interpolated = ordered[lower] + (ordered[upper] - ordered[lower]) * fraction
    return round(float(interpolated), 2)


def _mean(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    return round(sum(values) / len(values), 3)


def _rate(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 4)


def _extract_event_fields(event: Any) -> tuple[str, dict[str, Any], float | None, datetime | None]:
    if isinstance(event, Mapping):
        event_type = str(event.get("event_type", ""))
        payload = event.get("payload")
        latency_ms = event.get("latency_ms")
        created_at = event.get("created_at")
    else:
        raw_type = getattr(event, "event_type", "")
        event_type = raw_type.value if hasattr(raw_type, "value") else str(raw_type)
        payload = getattr(event, "payload", None)
        latency_ms = getattr(event, "latency_ms", None)
        created_at = getattr(event, "created_at", None)

    safe_payload = dict(payload) if isinstance(payload, Mapping) else {}
    if latency_ms is None and isinstance(safe_payload.get("latency_ms"), (int, float)):
        latency_ms = float(safe_payload["latency_ms"])
    elif isinstance(latency_ms, (int, float)):
        latency_ms = float(latency_ms)
    else:
        latency_ms = None

    if isinstance(created_at, str):
        try:
            created_at = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        except ValueError:
            created_at = None
    if isinstance(created_at, datetime) and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)

    return event_type, safe_payload, latency_ms, created_at


class AssistantMetricsService:
    """Agrega telemetria operacional e sinais de drift a partir da trilha de auditoria (sem PII)."""

    def __init__(
        self,
        *,
        event_source: Callable[[datetime], Sequence[Any]] | None = None,
        settings: AssistantSettings | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._event_source = event_source
        self._settings = settings
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(timezone.utc))

    def _resolve_settings(self) -> AssistantSettings:
        return self._settings if self._settings is not None else get_settings()

    def summary_for_window(self, window: str = "24h") -> dict[str, Any]:
        """Resolve janelas padronizadas (`24h`, `7d`, `30d`) e delega para `summary()`."""
        hours = WINDOW_TO_HOURS.get(window, 24)
        return self.summary(window_hours=hours, window_label=window)

    def summary(
        self,
        window_hours: int = 24,
        *,
        window_label: str | None = None,
    ) -> dict[str, Any]:
        """Calcula métricas agregadas e alertas de drift para a janela especificada (ZERO PII)."""
        hours = max(1, int(window_hours))
        label = window_label or f"{hours}h"
        now = self._clock().astimezone(timezone.utc)
        cutoff = now - timedelta(hours=hours)
        settings = self._resolve_settings()

        raw_events: Sequence[Any] = (
            self._event_source(cutoff) if self._event_source is not None else ()
        )

        latencies_ms: list[float] = []
        input_tokens: list[float] = []
        output_tokens: list[float] = []
        thinking_tokens: list[float] = []
        question_lengths: list[float] = []
        retrieval_scores: list[float] = []
        retrieval_times_s: list[float] = []

        total_llm_calls = 0
        fallback_count = 0
        refusal_count = 0
        no_source_count = 0
        truncation_count = 0
        low_confidence_count = 0
        retrieval_total = 0
        zero_docs_count = 0
        slow_retrieval_count = 0
        human_approved = 0
        human_rejected = 0

        for event in raw_events:
            event_type, payload, latency_ms, created_at = _extract_event_fields(event)
            if created_at is not None and created_at < cutoff:
                continue

            if event_type == "QUESTION_RECEIVED":
                q_len = payload.get("question_length", payload.get("question_length_chars"))
                if isinstance(q_len, (int, float)) and q_len >= 0:
                    question_lengths.append(float(q_len))
                continue

            if event_type == "LLM_CALL":
                total_llm_calls += 1
                if latency_ms is not None and latency_ms >= 0:
                    latencies_ms.append(latency_ms)

                for key, bucket in (
                    ("input_tokens", input_tokens),
                    ("output_tokens", output_tokens),
                    ("thinking_tokens", thinking_tokens),
                ):
                    val = payload.get(key)
                    if isinstance(val, (int, float)) and val >= 0:
                        bucket.append(float(val))

                q_len = payload.get("question_length_chars", payload.get("question_length"))
                if isinstance(q_len, (int, float)) and q_len >= 0:
                    question_lengths.append(float(q_len))

                if payload.get("fallback_used") is True:
                    fallback_count += 1

                refusal_reason = payload.get("refusal_reason")
                if payload.get("refused") is True or refusal_reason is not None or payload.get("intent") == "refusal":
                    refusal_count += 1
                if refusal_reason == "NO_SOURCE":
                    no_source_count += 1

                finish_reason = payload.get("finish_reason")
                if isinstance(finish_reason, str) and finish_reason.upper() not in ("STOP", ""):
                    truncation_count += 1

                confidence = payload.get("confidence", payload.get("retrieval_score"))
                ret_conf = payload.get("retrieval_confidence")
                if isinstance(confidence, (int, float)):
                    retrieval_scores.append(float(confidence))
                    if float(confidence) < settings.metrics_low_confidence_threshold:
                        low_confidence_count += 1
                elif isinstance(ret_conf, str) and ret_conf.lower() == "low":
                    low_confidence_count += 1

                ret_time = payload.get("retrieval_time_s")
                if isinstance(ret_time, (int, float)) and ret_time >= 0:
                    retrieval_times_s.append(float(ret_time))
                    if float(ret_time) > settings.metrics_slow_retrieval_s_threshold:
                        slow_retrieval_count += 1

                num_docs = payload.get("num_documents_retrieved")
                if isinstance(num_docs, (int, float)):
                    retrieval_total += 1
                    if int(num_docs) == 0:
                        zero_docs_count += 1
                continue

            if event_type == "RETRIEVAL":
                retrieval_total += 1
                ret_time = payload.get("retrieval_time_s")
                if isinstance(ret_time, (int, float)) and ret_time >= 0:
                    retrieval_times_s.append(float(ret_time))
                    if float(ret_time) > settings.metrics_slow_retrieval_s_threshold:
                        slow_retrieval_count += 1
                num_docs = payload.get("num_documents_retrieved", payload.get("count"))
                if isinstance(num_docs, (int, float)) and int(num_docs) == 0:
                    zero_docs_count += 1
                top_score = payload.get("top_score", payload.get("retrieval_score"))
                if isinstance(top_score, (int, float)):
                    retrieval_scores.append(float(top_score))
                continue

            if event_type == "RETRIEVAL_FAILED":
                retrieval_total += 1
                zero_docs_count += 1
                continue

            if event_type == "HUMAN_DECISION":
                decision = str(payload.get("decision", payload.get("status", ""))).upper()
                if decision == "APROVADA":
                    human_approved += 1
                elif decision == "REJEITADA":
                    human_rejected += 1
                continue

        p50_latency = _percentile(latencies_ms, 50.0)
        p95_latency = _percentile(latencies_ms, 95.0)
        low_conf_rate = _rate(low_confidence_count, total_llm_calls)
        zero_docs_rate = _rate(zero_docs_count, retrieval_total)
        avg_ret_time = _mean(retrieval_times_s)
        total_decisions = human_approved + human_rejected

        alerts = [
            {
                "code": "LOW_RETRIEVAL_CONFIDENCE",
                "severity": "WARNING",
                "active": total_llm_calls > 0 and low_conf_rate > settings.metrics_low_confidence_rate_alert,
                "observed": low_conf_rate,
                "threshold": settings.metrics_low_confidence_rate_alert,
            },
            {
                "code": "SLOW_RETRIEVAL",
                "severity": "WARNING",
                "active": slow_retrieval_count > 0,
                "observed": avg_ret_time,
                "threshold": settings.metrics_slow_retrieval_s_threshold,
            },
            {
                "code": "EMPTY_RETRIEVAL_SPIKE",
                "severity": "WARNING",
                "active": retrieval_total > 0 and zero_docs_rate > settings.metrics_zero_docs_rate_alert,
                "observed": zero_docs_rate,
                "threshold": settings.metrics_zero_docs_rate_alert,
            },
            {
                "code": "LATENCY_P95_BUDGET_RISK",
                "severity": "WARNING",
                "active": total_llm_calls > 0 and p95_latency >= settings.metrics_latency_p95_alert_ms,
                "observed": p95_latency,
                "threshold": settings.metrics_latency_p95_alert_ms,
            },
        ]

        return {
            "window": label,
            "total_requests": total_llm_calls,
            "latency_ms": {
                "p50": p50_latency,
                "p95": p95_latency,
            },
            "tokens_avg": {
                "input": _mean(input_tokens),
                "output": _mean(output_tokens),
                "thinking": _mean(thinking_tokens),
            },
            "rates": {
                "fallback_rate": _rate(fallback_count, total_llm_calls),
                "refusal_rate": _rate(refusal_count, total_llm_calls),
                "no_source_rate": _rate(no_source_count, total_llm_calls),
                "truncation_rate": _rate(truncation_count, total_llm_calls),
                "low_confidence_rate": low_conf_rate,
            },
            "drift_proxies": {
                "avg_question_length_chars": _mean(question_lengths),
                "retrieval_score_p50": _percentile(retrieval_scores, 50.0),
                "retrieval_score_p10": _percentile(retrieval_scores, 10.0),
                "avg_retrieval_time_s": avg_ret_time,
                "zero_documents_rate": zero_docs_rate,
                "human_approval_rate": _rate(human_approved, total_decisions),
                "human_rejection_rate": _rate(human_rejected, total_decisions),
                "human_decisions_count": total_decisions,
            },
            "alerts": alerts,
        }
