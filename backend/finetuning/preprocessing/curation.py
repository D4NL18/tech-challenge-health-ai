"""Curadoria do corpus F2: dedup, filtros de qualidade, anti-poisoning, balanceamento e amostra de revisão.

Parâmetros em curation_config.yaml. Reusa normalização/cosseno do SimilarityLLMCache (sem instanciá-lo)
e o PromptSecurityGuard.inspect (com max_chars ampliado) de app/services/llm_governance.py.
"""
from __future__ import annotations

import hashlib
import random
import re
from collections import defaultdict
from pathlib import Path

import yaml

from app.services.llm_governance import PromptSecurityGuard, SimilarityLLMCache
from finetuning.schemas import CorpusRecord

_CONFIG_PATH = Path(__file__).with_name("curation_config.yaml")
_POISON_MAX_CHARS = 100_000


def load_config() -> dict:
    """Configuração de curadoria (YAML versionado), compartilhada com o pipeline de preparo."""
    with _CONFIG_PATH.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


_CFG = load_config()
_QF = _CFG["quality_filters"]
_LEN = _CFG["lengths"]
_FLAGS = re.IGNORECASE if _QF.get("case_insensitive") else 0
_CTX = [re.compile(p, _FLAGS) for p in _QF["question_dependent_on_context"]["patterns"]]
_CTX_TASKS = set(_QF["question_dependent_on_context"]["applies_to"])
_META = [re.compile(p, _FLAGS) for p in _QF["meta_questions"]["patterns"]]
_META_TASKS = set(_QF["meta_questions"]["applies_to"])
_PLACEHOLDER = [re.compile(p) for p in _QF["empty_or_placeholder"]]  # TODO é case-sensitive
_DOSAGE = re.compile(_QF["prescribing_in_output"]["pattern"], re.IGNORECASE)
_DOSAGE_EXEMPT = set(_QF["prescribing_in_output"]["exempt_task_types"])


def _norm_key(record: CorpusRecord) -> str:
    text = SimilarityLLMCache.normalize_text(f"{record.instruction} {record.output}")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def dedupe_exact(records: list[CorpusRecord]) -> list[CorpusRecord]:
    """Remove duplicatas exatas (instruction+output normalizados), mantendo a primeira."""
    seen: set[str] = set()
    out = []
    for r in records:
        key = _norm_key(r)
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def dedupe_near(records: list[CorpusRecord], threshold: float = 0.9) -> list[CorpusRecord]:
    """Remove quase-duplicatas por cosseno, em blocos por task_type (mantém a primeira)."""
    kept_by_task: dict[object, list] = defaultdict(list)
    out = []
    for r in records:
        text = SimilarityLLMCache.normalize_text(f"{r.instruction} {r.output}")
        vec = SimilarityLLMCache._build_feature_counter(text)
        block = kept_by_task[r.task_type]
        if any(SimilarityLLMCache.cosine_similarity(vec, v) >= threshold for v in block):
            continue
        block.append(vec)
        out.append(r)
    return out


def _reject_reason(r: CorpusRecord) -> str | None:
    task = r.task_type.value
    for field, name in ((r.instruction, "instruction"), (r.input, "input"), (r.output, "output")):
        n = len(field.strip())
        lim = _LEN[name]
        if n < lim["min"] and not (name == "input" and n == 0):
            return f"{name}_too_short"
        if n > lim["max"]:
            return f"{name}_too_long"
    for field in (r.instruction, r.output):
        if any(p.search(field) for p in _PLACEHOLDER):
            return "placeholder"
    if task in _CTX_TASKS and any(p.search(r.instruction) for p in _CTX):
        return "context_dependent_question"
    if task in _META_TASKS and any(p.search(r.instruction) for p in _META):
        return "meta_question"
    if task not in _DOSAGE_EXEMPT and _DOSAGE.search(r.output):
        return "dosage_outside_receita"
    return None


def apply_quality_filters(records: list[CorpusRecord]) -> tuple[list[CorpusRecord], dict[str, list[CorpusRecord]]]:
    """Retorna (mantidos, rejeitados por motivo); cada registro recebe só o primeiro motivo."""
    kept: list[CorpusRecord] = []
    rejected: dict[str, list[CorpusRecord]] = defaultdict(list)
    for r in records:
        reason = _reject_reason(r)
        if reason:
            rejected[reason].append(r)
        else:
            kept.append(r)
    return kept, dict(rejected)


def drop_poisoned(records: list[CorpusRecord]) -> list[CorpusRecord]:
    """Remove registros com padrões de prompt injection em instruction/input/output."""
    return [
        r for r in records
        if all(PromptSecurityGuard.inspect(t, max_chars=_POISON_MAX_CHARS).is_safe
               for t in (r.instruction, r.input, r.output))
    ]


def balance_by_task_type(records: list[CorpusRecord], max_share: float, seed: int = 42) -> list[CorpusRecord]:
    """Downsample aleatório determinístico até nenhum task_type exceder max_share do total."""
    rng = random.Random(seed)
    idx_by_task: dict[object, list[int]] = defaultdict(list)
    for i, r in enumerate(records):
        idx_by_task[r.task_type].append(i)
    if len(idx_by_task) < 2:
        return list(records)
    keep = {t: list(v) for t, v in idx_by_task.items()}
    # Passe único em ordem decrescente de tamanho: cada task acima do teto (sobre o total original) é cortada uma vez,
    # com alvo calculado sobre o restante (evita cascata quando o teto é inatingível).
    orig_total = len(records)
    for t in sorted(keep, key=lambda x: (-len(keep[x]), x.value)):
        n = len(keep[t])
        total = sum(len(v) for v in keep.values())
        if n / orig_total > max_share + 1e-12:
            target = int(max_share * (total - n) / (1 - max_share))
            if target < n:
                keep[t] = sorted(rng.sample(keep[t], target))
    selected = sorted(i for v in keep.values() for i in v)
    return [records[i] for i in selected]


def export_review_sample(records: list[CorpusRecord], n: int, seed: int = 42) -> list[CorpusRecord]:
    """Amostra determinística para revisão humana."""
    rng = random.Random(seed)
    return rng.sample(list(records), min(n, len(records)))
