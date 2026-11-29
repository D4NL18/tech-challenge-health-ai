"""Formatação para fine-tuning (messages agnóstico de modelo) e split estratificado por grupo."""
from __future__ import annotations

import random
from collections import Counter, defaultdict
from typing import Callable

from finetuning.schemas import CorpusRecord


def source_doc_of(record: CorpusRecord) -> str:
    """Documento de origem: references[0].source_file quando houver, senão o próprio id."""
    if record.references:
        src = getattr(record.references[0], "source_file", None)
        if src:
            return str(src)
    return record.id


def to_messages(record: CorpusRecord, system_prompt: str) -> dict:
    """Converte para {messages:[system,user,assistant], meta}; sem tokens de chat específicos."""
    user = f"{record.instruction}\n\n{record.input}" if record.input.strip() else record.instruction
    return {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user},
            {"role": "assistant", "content": record.output},
        ],
        "meta": {
            "id": record.id,
            "task_type": record.task_type.value,
            "source": record.source,
            "language": record.language,
        },
    }


def stratified_group_split(
    records: list[CorpusRecord],
    ratios: tuple[float, float, float] = (0.8, 0.1, 0.1),
    group_key: Callable[[CorpusRecord], object] | str = source_doc_of,
    seed: int = 42,
) -> tuple[list[CorpusRecord], list[CorpusRecord], list[CorpusRecord]]:
    """Split train/val/test com grupo GLOBAL (um documento inteiro em um único split), determinístico.

    A estratificação por task_type é aproximada: cada grupo vai ao split com maior déficit
    ponderado pela composição de tarefas do grupo (grupos maiores primeiro).
    """
    key_fn = (lambda r: getattr(r, group_key)) if isinstance(group_key, str) else group_key
    groups: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(records):
        groups[str(key_fn(r))].append(i)

    task_totals = Counter(r.task_type.value for r in records)
    targets = {t: [ratio * n for ratio in ratios] for t, n in task_totals.items()}
    counts = {t: [0, 0, 0] for t in task_totals}

    names = sorted(groups)
    random.Random(seed).shuffle(names)
    names.sort(key=lambda g: -len(groups[g]))  # estável: empates seguem a ordem sorteada

    assigned: list[list[int]] = [[], [], []]
    for name in names:
        composition = Counter(records[i].task_type.value for i in groups[name])
        split = max(range(3), key=lambda s: _deficit_score(s, composition, targets, counts))
        assigned[split].extend(groups[name])
        for task, n in composition.items():
            counts[task][split] += n
    return tuple([records[i] for i in sorted(idx)] for idx in assigned)  # type: ignore[return-value]


def _deficit_score(split: int, composition: Counter, targets: dict, counts: dict) -> float:
    score = 0.0
    for task, n in composition.items():
        target = targets[task][split]
        score += n * ((target - counts[task][split]) / target if target else -1e9)
    return score
