"""Formatação para fine-tuning (messages agnóstico de modelo) e split estratificado por grupo."""
from __future__ import annotations

import random
from collections import defaultdict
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
    """Split train/val/test sem interseção de grupos, estratificado por task_type, determinístico."""
    key_fn = (lambda r: getattr(r, group_key)) if isinstance(group_key, str) else group_key
    rng = random.Random(seed)
    by_task: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for i, r in enumerate(records):
        by_task[r.task_type.value][str(key_fn(r))].append(i)

    assigned: list[list[int]] = [[], [], []]
    for task in sorted(by_task):
        groups = by_task[task]
        names = sorted(groups)
        rng.shuffle(names)
        total = sum(len(groups[g]) for g in names)
        targets = [ratio * total for ratio in ratios]
        counts = [0, 0, 0]
        for g in names:
            deficits = [(targets[s] - counts[s]) / targets[s] if targets[s] else float("-inf") for s in range(3)]
            s = max(range(3), key=lambda k: deficits[k])
            assigned[s].extend(groups[g])
            counts[s] += len(groups[g])
    return tuple([records[i] for i in sorted(idx)] for idx in assigned)  # type: ignore[return-value]
