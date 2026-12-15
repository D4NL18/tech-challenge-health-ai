"""
==================================================================================================
TESTE: smoke do `healthai-llm` publicado no Cloud Run (F3 R8, passo 3.10; Audit 11, 13, 15 e 16)
==================================================================================================
Marker `integration`: roda SÓ contra o serviço real e é PULADO sem as variáveis abaixo (nunca roda no
CI padrão: o job `test` exclui `integration` no deploy-llm.yml e este módulo pula sozinho no deploy.yml).

Variáveis de ambiente (nenhuma é gravada em arquivo, log ou relatório):
    LLM_SERVICE_URL        URL do serviço (https://healthai-llm-<hash>-uc.a.run.app), sem barra final.
    LLM_SERVICE_ID_TOKEN   ID token com audience = URL do serviço, de uma conta com run.invoker. Sem chave
                           JSON: personifique a service account do backend, por exemplo
                             gcloud auth print-identity-token \\
                               --impersonate-service-account=healthai-backend@<projeto>.iam.gserviceaccount.com \\
                               --audiences="$LLM_SERVICE_URL"
    LLM_REGISTRY_DIR       (opcional) pasta do registro; padrão backend/weights/llm/registry.
    LLM_SMOKE_MAX_TOKENS   (opcional) `max_tokens` das respostas; padrão 128 (o do registro, quando definido).
    LLM_SERVICE_VCPUS      (opcional) vCPUs do serviço para o cálculo de vCPU-s; padrão 4.
    LLM_SERVICE_MEMORY_GIB (opcional) GiB do serviço para o cálculo de GiB-s; padrão 4.
    LLM_SMOKE_REPORT       (opcional) arquivo JSON do relatório; padrão backend/reports/healthai_llm_smoke.json.

O que mede (alimenta `00-custos-finops.md` seção 4): tempo da primeira chamada de cada finalista
(carga ou troca de modelo), tempo da chamada seguinte (resposta com o modelo quente), vCPU-s e GiB-s
estimados (tempo de parede x vCPUs do serviço, a mesma conta do plano de custos), tokens/s do
`timings` do llama-server e o tempo dos 4 pedidos simultâneos na fila. O custo real fica no billing.

Perguntas de teste são genéricas e sem dados de paciente.
==================================================================================================
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import pytest

from llm_service.render_config import PresetSettings, build_preset_models, load_registry_entries

BACKEND_DIR = Path(__file__).resolve().parents[2]
SERVICE_URL = os.environ.get("LLM_SERVICE_URL", "").strip().rstrip("/")
ID_TOKEN = os.environ.get("LLM_SERVICE_ID_TOKEN", "").strip()
REGISTRY_DIR = Path(os.environ.get("LLM_REGISTRY_DIR", BACKEND_DIR / "weights" / "llm" / "registry"))
REPORT_PATH = Path(os.environ.get("LLM_SMOKE_REPORT", BACKEND_DIR / "reports" / "healthai_llm_smoke.json"))
MAX_TOKENS = int(os.environ.get("LLM_SMOKE_MAX_TOKENS", "128"))
SERVICE_VCPUS = float(os.environ.get("LLM_SERVICE_VCPUS", "4"))
SERVICE_MEMORY_GIB = float(os.environ.get("LLM_SERVICE_MEMORY_GIB", "4"))

# Timeout do Cloud Run do serviço (--timeout 300): o cliente espera até o limite do serviço.
CLIENT_TIMEOUT_S = 300.0
# Prazo de geração do backend (ADR-012 Adendo 1: 55 s por requisição, Audit 16).
BACKEND_DEADLINE_S = 55.0
CONCURRENT_REQUESTS = 4
STREAM_MAX_TOKENS = 512
STREAM_CHUNKS_BEFORE_CANCEL = 3
# Folga mínima para a requisição seguinte a um stream cancelado (overhead de rede + geração curta).
RELEASE_MIN_BUDGET_S = 10.0
RELEASE_FRACTION_OF_FULL_GENERATION = 0.5
SHORT_ANSWER_TOKENS = 16
MIN_PORTUGUESE_STOPWORDS = 3
QUESTION_PT_BR = "Qual o rastreio recomendado para uma paciente com laudo BI-RADS 3?"
SYSTEM_PROMPT_PT_BR = (
    "Você é um assistente clínico de apoio a médicos. Responda sempre em português do Brasil, "
    "de forma objetiva, e lembre que a decisão final é do médico."
)
PORTUGUESE_STOPWORDS = frozenset(
    {"de", "do", "da", "dos", "das", "para", "com", "em", "uma", "um", "que", "é", "se", "não", "os", "as", "ao", "por"}
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (SERVICE_URL and ID_TOKEN),
        reason="defina LLM_SERVICE_URL e LLM_SERVICE_ID_TOKEN para rodar o smoke do healthai-llm",
    ),
]


# --------------------------------------------------------------------------------------------
# Funções puras (testadas sem rede em test_llm_service_render.py)
# --------------------------------------------------------------------------------------------
def looks_like_portuguese(text: str) -> bool:
    """Heurística barata: ao menos 3 palavras funcionais do português e mais delas do que do inglês."""
    words = re.findall(r"[a-záàâãéêíóôõúç]+", text.lower())
    portuguese_hits = sum(1 for word in words if word in PORTUGUESE_STOPWORDS)
    english_hits = sum(1 for word in words if word in {"the", "and", "of", "is", "to", "with", "for"})
    return portuguese_hits >= MIN_PORTUGUESE_STOPWORDS and portuguese_hits > english_hits


def estimate_resource_seconds(elapsed_s: float, vcpus: float = 4.0, memory_gib: float = 4.0) -> dict[str, float]:
    """vCPU-s e GiB-s de uma requisição (cobrança por requisição: tempo de parede x recursos)."""
    return {"vcpu_s": round(elapsed_s * vcpus, 1), "gib_s": round(elapsed_s * memory_gib, 1)}


def chat_payload(model: str, max_tokens: int, *, stream: bool = False, question: str = QUESTION_PT_BR) -> dict[str, Any]:
    """Corpo de /v1/chat/completions (protocolo compatível; nenhuma chamada à OpenAI)."""
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT_PT_BR},
            {"role": "user", "content": question},
        ],
        "max_tokens": max_tokens,
        "temperature": 0,
        "stream": stream,
    }


def switch_sequence(model_names: list[str]) -> list[str]:
    """Ordem das chamadas que força a troca: A, B, C... e volta ao primeiro (descarrega o último)."""
    return [*model_names, model_names[0]] if len(model_names) > 1 else list(model_names)


# --------------------------------------------------------------------------------------------
# Medição
# --------------------------------------------------------------------------------------------
@dataclass
class ChatMeasurement:
    """Resultado de uma chamada de chat medida (sem texto de prompt nem token)."""

    model: str
    phase: str
    status_code: int
    elapsed_s: float
    answer: str
    tokens_per_s: float | None
    vcpu_s: float
    gib_s: float


def _auth_headers() -> dict[str, str]:
    """Cabeçalho de autenticação (o token nunca é impresso nem gravado)."""
    return {"Authorization": f"Bearer {ID_TOKEN}"}


def timed_chat(client: Any, model: str, phase: str, max_tokens: int = MAX_TOKENS) -> ChatMeasurement:
    """Faz uma chamada não-stream e mede o tempo de parede, os tokens/s e os recursos estimados."""
    started = time.perf_counter()
    response = client.post("/v1/chat/completions", json=chat_payload(model, max_tokens), headers=_auth_headers())
    elapsed = time.perf_counter() - started
    body = response.json() if response.status_code == 200 else {}
    message = (body.get("choices") or [{}])[0].get("message", {})
    resources = estimate_resource_seconds(elapsed, SERVICE_VCPUS, SERVICE_MEMORY_GIB)
    return ChatMeasurement(
        model=model,
        phase=phase,
        status_code=response.status_code,
        elapsed_s=round(elapsed, 2),
        answer=(message.get("content") or "").strip(),
        tokens_per_s=(body.get("timings") or {}).get("predicted_per_second"),
        vcpu_s=resources["vcpu_s"],
        gib_s=resources["gib_s"],
    )


def loaded_models(client: Any) -> list[str]:
    """Modelos com status `loaded` no router (a listagem substitui a rota de estado do llama-swap)."""
    response = client.get("/v1/models", headers=_auth_headers())
    assert response.status_code == 200, f"/v1/models respondeu {response.status_code}"
    return sorted(item["id"] for item in response.json()["data"] if item["status"]["value"] == "loaded")


# --------------------------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def client() -> Iterator[Any]:
    """Cliente HTTP do serviço (timeout = timeout do Cloud Run)."""
    httpx = pytest.importorskip("httpx")
    with httpx.Client(base_url=SERVICE_URL, timeout=httpx.Timeout(CLIENT_TIMEOUT_S)) as http_client:
        yield http_client


@pytest.fixture(scope="module")
def finalist_names() -> list[str]:
    """Nomes de serving dos finalistas, lidos do MESMO registro que gerou o preset."""
    entries = load_registry_entries(REGISTRY_DIR)
    models = build_preset_models(entries, PresetSettings())
    return [model.serving_name for model in models]


@pytest.fixture(scope="module")
def report() -> Iterator[dict[str, Any]]:
    """Relatório acumulado do módulo, gravado ao final (sem URL de token, sem prompts)."""
    data: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "service_vcpus": SERVICE_VCPUS,
        "service_memory_gib": SERVICE_MEMORY_GIB,
        "max_tokens": MAX_TOKENS,
        "chat": [],
    }
    yield data
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------------------------
# Audit 11: acesso
# --------------------------------------------------------------------------------------------
def test_request_without_token_is_forbidden(client: Any) -> None:
    """Audit 11: sem ID token o Cloud Run barra antes de chegar ao llama-server (403)."""
    assert client.get("/health").status_code == 403
    response = client.post("/v1/chat/completions", json=chat_payload("healthai-med-qualquer", 8))
    assert response.status_code == 403


def test_request_with_invalid_token_is_rejected(client: Any) -> None:
    """Token adulterado nunca passa (401 ou 403, conforme a validação do Cloud Run)."""
    response = client.get("/health", headers={"Authorization": "Bearer token.invalido.teste"})
    assert response.status_code in (401, 403)


def test_health_with_token_and_cold_start_time(client: Any, report: dict[str, Any]) -> None:
    """/health com ID token responde ok; o tempo da 1ª chamada ao serviço é o cold start da instância."""
    started = time.perf_counter()
    response = client.get("/health", headers=_auth_headers())
    cold_start_s = round(time.perf_counter() - started, 2)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    report["health_first_call_s"] = cold_start_s


# --------------------------------------------------------------------------------------------
# Audit 8, 11 e 13: finalistas, pt-BR, troca e memória
# --------------------------------------------------------------------------------------------
def test_each_finalist_answers_in_pt_br_and_only_one_stays_loaded(
    client: Any, finalist_names: list[str], report: dict[str, Any]
) -> None:
    """Para cada finalista: 1ª chamada (carga/troca) e 2ª (modelo quente); só o pedido fica carregado."""
    for model in switch_sequence(finalist_names):
        first = timed_chat(client, model, "load_or_switch")
        warm = timed_chat(client, model, "warm")
        report["chat"].extend(asdict(item) for item in (first, warm))

        for measurement in (first, warm):
            assert measurement.status_code == 200, f"{model}: HTTP {measurement.status_code}"
            assert measurement.answer, f"{model}: resposta vazia"
            assert looks_like_portuguese(measurement.answer), f"{model}: resposta fora do pt-BR: {measurement.answer[:80]!r}"
        assert loaded_models(client) == [model], "Audit 13: só o modelo pedido pode ficar em memória"


def test_load_switch_and_response_times_are_recorded_per_finalist(report: dict[str, Any], finalist_names: list[str]) -> None:
    """Resume carga/troca (1ª chamada menos a quente) e vCPU-s por resposta, para o 00-custos-finops.md."""
    chat = report["chat"]
    if not chat:
        pytest.skip("depende do teste dos finalistas (rode o módulo inteiro, sem -k)")
    summary: dict[str, dict[str, float]] = {}
    for model in finalist_names:
        loads = [item for item in chat if item["model"] == model and item["phase"] == "load_or_switch"]
        warms = [item for item in chat if item["model"] == model and item["phase"] == "warm"]
        summary[model] = {
            "load_or_switch_s": max(item["elapsed_s"] for item in loads),
            "warm_response_s": min(item["elapsed_s"] for item in warms),
            "warm_vcpu_s": min(item["vcpu_s"] for item in warms),
        }
    report["per_model_summary"] = summary


# --------------------------------------------------------------------------------------------
# Audit 15: cancelamento de stream
# --------------------------------------------------------------------------------------------
def test_cancelled_stream_releases_the_slot(client: Any, finalist_names: list[str], report: dict[str, Any]) -> None:
    """Audit 15: abandonar um stream libera o slot (--parallel 1); a próxima resposta não espera a geração inteira."""
    model = finalist_names[0]
    baseline = timed_chat(client, model, "warm_before_cancel", max_tokens=SHORT_ANSWER_TOKENS)
    assert baseline.status_code == 200
    tokens_per_s = baseline.tokens_per_s or 0.0

    received = 0
    with client.stream(
        "POST", "/v1/chat/completions", json=chat_payload(model, STREAM_MAX_TOKENS, stream=True), headers=_auth_headers()
    ) as stream_response:
        assert stream_response.status_code == 200
        for line in stream_response.iter_lines():
            received += 1 if line.startswith("data:") else 0
            if received >= STREAM_CHUNKS_BEFORE_CANCEL:
                break  # sai do `with`: a conexão é fechada com a geração ainda em andamento

    after = timed_chat(client, model, "after_cancel", max_tokens=SHORT_ANSWER_TOKENS)
    full_generation_s = STREAM_MAX_TOKENS / tokens_per_s if tokens_per_s else BACKEND_DEADLINE_S
    budget_s = min(BACKEND_DEADLINE_S, max(RELEASE_MIN_BUDGET_S, RELEASE_FRACTION_OF_FULL_GENERATION * full_generation_s))
    report["stream_cancel"] = {
        "next_request_s": after.elapsed_s,
        "budget_s": round(budget_s, 1),
        "full_generation_estimate_s": round(full_generation_s, 1),
    }

    assert after.status_code == 200 and after.answer
    assert after.elapsed_s <= budget_s, "o slot não foi liberado: a próxima resposta esperou a geração abandonada"


# --------------------------------------------------------------------------------------------
# Audit 16: concorrência
# --------------------------------------------------------------------------------------------
def test_four_simultaneous_requests_queue_without_429(client: Any, finalist_names: list[str], report: dict[str, Any]) -> None:
    """Audit 16: 4 requisições juntas (--concurrency 4, --parallel 1) entram na fila: sem 429 e dentro de 55 s."""
    httpx = pytest.importorskip("httpx")
    model = finalist_names[0]
    assert timed_chat(client, model, "prewarm", max_tokens=SHORT_ANSWER_TOKENS).status_code == 200
    start_line = threading.Barrier(CONCURRENT_REQUESTS)

    def one_request(index: int) -> ChatMeasurement:
        with httpx.Client(base_url=SERVICE_URL, timeout=httpx.Timeout(CLIENT_TIMEOUT_S)) as worker:
            start_line.wait()
            return timed_chat(worker, model, f"concurrent_{index}")

    with ThreadPoolExecutor(max_workers=CONCURRENT_REQUESTS) as pool:
        results = list(pool.map(one_request, range(CONCURRENT_REQUESTS)))

    elapsed = sorted(item.elapsed_s for item in results)
    report["concurrency"] = {
        "requests": CONCURRENT_REQUESTS,
        "elapsed_sorted_s": elapsed,
        "queue_wait_of_last_s": round(elapsed[-1] - elapsed[0], 2),
        "statuses": [item.status_code for item in results],
    }

    assert all(item.status_code == 200 for item in results), f"status inesperado: {report['concurrency']['statuses']}"
    assert 429 not in report["concurrency"]["statuses"]
    assert elapsed[-1] <= BACKEND_DEADLINE_S, f"a última resposta passou de {BACKEND_DEADLINE_S:.0f} s: {elapsed}"
