"""
==================================================================================================
MÓDULO: knowledge_base/evaluate_retrieval.py — Métricas e Calibração de Retrieval (Fase F6 6.8)
==================================================================================================
Objetivo:
    Fornecer funções puras e determinísticas para avaliação do gold set de retrieval RAG,
    ablação de vetorização e calibração dos limiares `rag_min_score`, `rag_score_medium` e
    `rag_score_high` (ADR-013 / `vectorization.yaml`):
      - `recall_at_k`
      - `mrr`
      - `ndcg_at_k`
      - `context_precision_at_k`
      - `evaluate_gold_set`
      - `load_gold_set`
      - `calibrate_thresholds`
==================================================================================================
"""

from __future__ import annotations

import json
import math
import time
import unicodedata
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any


def _dedupe_preserve_order(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(items))


def recall_at_k(
    retrieved_ids: Sequence[str],
    relevant_ids: Collection[str],
    k: int,
) -> float:
    """
    Calcula Recall@K: fração de itens relevantes recuperados no top-K.
    Retorna 0.0 se `k <= 0` ou `relevant_ids` estiver vazio.
    """
    if k <= 0 or not relevant_ids:
        return 0.0
    relevant_set = set(relevant_ids)
    top_k = _dedupe_preserve_order(retrieved_ids)[:k]
    hits = sum(1 for item_id in top_k if item_id in relevant_set)
    return hits / len(relevant_set)


def mrr(
    retrieved_ids: Sequence[str],
    relevant_ids: Collection[str],
) -> float:
    """
    Calcula Reciprocal Rank (1 / posição do primeiro item relevante, base 1).
    Retorna 0.0 se nenhum item relevante for encontrado.
    """
    if not relevant_ids or not retrieved_ids:
        return 0.0
    relevant_set = set(relevant_ids)
    for rank, item_id in enumerate(_dedupe_preserve_order(retrieved_ids), start=1):
        if item_id in relevant_set:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(
    retrieved_ids: Sequence[str],
    relevant_ids: Collection[str],
    k: int,
) -> float:
    """
    Calcula nDCG@K com relevância binária (1 se relevante, 0 caso contrário).
    Retorna 0.0 se `k <= 0` ou `relevant_ids` estiver vazio.
    """
    if k <= 0 or not relevant_ids:
        return 0.0
    relevant_set = set(relevant_ids)
    top_k = _dedupe_preserve_order(retrieved_ids)[:k]

    dcg = 0.0
    for rank, item_id in enumerate(top_k, start=1):
        if item_id in relevant_set:
            dcg += 1.0 / math.log2(rank + 1)

    ideal_hits = min(len(relevant_set), k)
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    if idcg <= 0.0:
        return 0.0
    return dcg / idcg


def context_precision_at_k(
    retrieved_ids: Sequence[str],
    relevant_ids: Collection[str],
    k: int,
) -> float:
    """
    Calcula Context Precision@K (Average Precision no top-K): média das precisões@r
    nos pontos onde um item relevante aparece, ponderada pelo total de relevantes no top-K.
    """
    if k <= 0 or not relevant_ids or not retrieved_ids:
        return 0.0
    relevant_set = set(relevant_ids)
    top_k = _dedupe_preserve_order(retrieved_ids)[:k]

    hits = 0
    precision_sum = 0.0
    for rank, item_id in enumerate(top_k, start=1):
        if item_id in relevant_set:
            hits += 1
            precision_sum += hits / rank

    if hits == 0:
        return 0.0
    return precision_sum / hits


def _normalize_for_match(text: str) -> str:
    """Normaliza texto para comparação insensível a acentos e maiúsculas."""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return ascii_only.lower()


def _extract_item_fields(item: Any, idx: int) -> tuple[str, str, float, str | None]:
    """Extrai `(chunk_id, content, score, source_type)` de um dict ou objeto de trecho."""
    if isinstance(item, Mapping):
        chunk_id = str(item.get("chunk_id") or item.get("id") or f"item-{idx}")
        content = str(item.get("content") or item.get("text") or "")
        score = float(item.get("score", 1.0))
        source_type = item.get("source_type")
        return chunk_id, content, score, str(source_type) if source_type is not None else None

    chunk_id = str(getattr(item, "chunk_id", getattr(item, "id", f"item-{idx}")))
    content = str(getattr(item, "content", getattr(item, "text", "")))
    score = float(getattr(item, "score", 1.0))
    source_type = getattr(item, "source_type", None)
    return chunk_id, content, score, str(source_type) if source_type is not None else None


def _is_chunk_relevant_by_keywords(
    content: str,
    source_type: str | None,
    expected_keywords: Sequence[str],
    expected_source_type: str | None,
) -> bool:
    if expected_source_type and source_type and source_type != expected_source_type:
        return False
    if not expected_keywords:
        return False
    normalized_content = _normalize_for_match(content)
    return any(_normalize_for_match(kw) in normalized_content for kw in expected_keywords if kw)


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return float(ordered[index])


def evaluate_gold_set(
    samples: Sequence[Mapping[str, Any]],
    retrieve_fn: Callable[[str], Sequence[Any]],
    *,
    k: int = 3,
    ndcg_k: int = 5,
    min_score: float = 0.0,
    score_medium: float = 0.55,
    score_high: float = 0.75,
) -> dict[str, Any]:
    """
    Avalia um `retrieve_fn(question) -> Sequence[chunk]` sobre um conjunto de perguntas do gold set.

    Cada amostra pode informar:
      - `question`: texto da pergunta
      - `answerable`: bool (padrão True)
      - `relevant_ids`: lista de `chunk_id` relevantes (opcional)
      - `expected_keywords` / `expected_source_type`: critério textual de relevância quando
        `relevant_ids` não estiver presente (formato de `rag_gold.jsonl`).
    """
    recall_scores: list[float] = []
    mrr_scores: list[float] = []
    ndcg_scores: list[float] = []
    precision_scores: list[float] = []
    latencies_ms: list[float] = []

    answerable_total = 0
    unanswerable_total = 0
    unanswerable_refused = 0
    unanswerable_false_high = 0
    high_conf_total = 0
    high_conf_hits = 0

    per_sample_details: list[dict[str, Any]] = []

    for sample in samples:
        question = str(sample.get("question", ""))
        answerable = bool(sample.get("answerable", True))

        t0 = time.perf_counter()
        raw_results = list(retrieve_fn(question))
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        latencies_ms.append(elapsed_ms)

        parsed = [_extract_item_fields(item, idx) for idx, item in enumerate(raw_results)]
        filtered = [entry for entry in parsed if entry[2] >= min_score]
        top_score = filtered[0][2] if filtered else 0.0

        if top_score >= score_high and filtered:
            confidence = "high"
        elif top_score >= score_medium and filtered:
            confidence = "medium"
        else:
            confidence = "low"

        retrieved_ids = [entry[0] for entry in filtered]

        if not answerable:
            unanswerable_total += 1
            refused = len(filtered) == 0
            if refused:
                unanswerable_refused += 1
            if confidence == "high":
                unanswerable_false_high += 1
            per_sample_details.append(
                {
                    "id": sample.get("id"),
                    "answerable": False,
                    "refused": refused,
                    "top_score": top_score,
                    "confidence": confidence,
                    "latency_ms": elapsed_ms,
                }
            )
            continue

        answerable_total += 1
        explicit_relevant = sample.get("relevant_ids")
        if explicit_relevant is not None:
            relevant_ids = [str(rid) for rid in explicit_relevant]
        else:
            expected_keywords = sample.get("expected_keywords") or []
            expected_source_type = sample.get("expected_source_type")
            relevant_ids = [
                cid
                for cid, content, _, src_type in filtered
                if _is_chunk_relevant_by_keywords(
                    content, src_type, expected_keywords, expected_source_type
                )
            ]

        r_at_k = (
            recall_at_k(retrieved_ids, relevant_ids, k)
            if explicit_relevant is not None
            else (1.0 if any(cid in relevant_ids for cid in retrieved_ids[:k]) else 0.0)
        )
        mrr_val = mrr(retrieved_ids, relevant_ids)
        ndcg_val = ndcg_at_k(retrieved_ids, relevant_ids, ndcg_k)
        cp_val = context_precision_at_k(retrieved_ids, relevant_ids, k)

        recall_scores.append(r_at_k)
        mrr_scores.append(mrr_val)
        ndcg_scores.append(ndcg_val)
        precision_scores.append(cp_val)

        if confidence == "high":
            high_conf_total += 1
            if r_at_k > 0.0:
                high_conf_hits += 1

        per_sample_details.append(
            {
                "id": sample.get("id"),
                "answerable": True,
                f"recall@{k}": r_at_k,
                "mrr": mrr_val,
                f"ndcg@{ndcg_k}": ndcg_val,
                f"context_precision@{k}": cp_val,
                "top_score": top_score,
                "confidence": confidence,
                "latency_ms": elapsed_ms,
            }
        )

    def _mean(vals: list[float]) -> float:
        return sum(vals) / len(vals) if vals else 0.0

    return {
        "total_samples": len(samples),
        "answerable_samples": answerable_total,
        "unanswerable_samples": unanswerable_total,
        f"recall@{k}": _mean(recall_scores),
        "mrr": _mean(mrr_scores),
        f"ndcg@{ndcg_k}": _mean(ndcg_scores),
        f"context_precision@{k}": _mean(precision_scores),
        "unanswerable_refusal_rate": (
            unanswerable_refused / unanswerable_total if unanswerable_total else 1.0
        ),
        "unanswerable_false_high_rate": (
            unanswerable_false_high / unanswerable_total if unanswerable_total else 0.0
        ),
        "high_confidence_hit_rate": (
            high_conf_hits / high_conf_total if high_conf_total else 0.0
        ),
        "avg_latency_ms": _mean(latencies_ms),
        "p95_latency_ms": _percentile(latencies_ms, 95.0),
        "details": per_sample_details,
    }


def load_gold_set(path: str | Path, *, split: str | None = None) -> list[dict[str, Any]]:
    """Carrega o arquivo JSONL do gold set, filtrando opcionalmente por `split` (`dev`/`test`)."""
    records: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as fp:
        for line in fp:
            stripped = line.strip()
            if not stripped:
                continue
            item = json.loads(stripped)
            if split is None or item.get("split") == split:
                records.append(item)
    return records


def calibrate_thresholds(
    answerable_top_scores: Sequence[float],
    unanswerable_top_scores: Sequence[float],
    *,
    min_refusal_rate: float = 0.90,
) -> dict[str, float]:
    """
    Calibra limiares ordenados (`rag_min_score <= rag_score_medium < rag_score_high`) a partir
    das distribuições de `top_score` no conjunto de desenvolvimento.
    """
    if unanswerable_top_scores:
        ordered_unans = sorted(float(s) for s in unanswerable_top_scores)
        idx = min(
            len(ordered_unans) - 1,
            max(0, math.ceil(min_refusal_rate * len(ordered_unans)) - 1),
        )
        rag_min = min(0.90, max(0.0, round(ordered_unans[idx] + 0.01, 4)))
    else:
        rag_min = 0.35

    if answerable_top_scores:
        ordered_ans = sorted(float(s) for s in answerable_top_scores)
        median_ans = ordered_ans[len(ordered_ans) // 2]
        p75_ans = _percentile(ordered_ans, 75.0)
        rag_medium = round(max(rag_min, min(0.95, median_ans)), 4)
        rag_high = round(max(rag_medium + 0.05, min(0.99, p75_ans)), 4)
    else:
        rag_medium = round(min(0.95, rag_min + 0.20), 4)
        rag_high = round(min(0.99, rag_medium + 0.20), 4)

    return {
        "rag_min_score": rag_min,
        "rag_score_medium": rag_medium,
        "rag_score_high": rag_high,
    }
