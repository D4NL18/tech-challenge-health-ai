"""
==================================================================================================
MÓDULO: finetuning/eval_generation.py — Métricas Geradas do Estágio 2 da HPO (F3, D12, P-040)
==================================================================================================
Objetivo:
    Calcular, a partir de gerações reais do modelo treinado, as duas métricas do score composto
    do estágio 2 que dependem de texto gerado (e não de `eval_loss`):
      - `pubmedqa_accuracy`: acurácia do veredito yes/no/maybe nas perguntas biomédicas;
      - `format_compliance`: fração de laudos / receitas / procedimentos que respeitam o formato
        ancorado nos gabaritos reais do corpus (cabeçalho + aviso; marca P-040 nas receitas).
    As mesmas gerações alimentam o gate eliminatório P-040 (`selection.violates_p040`).

Regras:
    - 100% CPU: sem `torch`, `transformers` ou rede no import. O modelo entra como um callable
      `generate_fn(prompt_messages) -> str` (closure criado por `train_qlora.train_once`).
    - O prompt contém só `system` + `user`: o gabarito (turno `assistant`) nunca vaza ao modelo.
    - Determinístico: a amostra depende apenas dos dados e da semente, não da ordem de entrada.
    - Opera somente sobre o split de seleção (`val`); nunca lê o split de teste congelado da F10.
==================================================================================================
"""

from __future__ import annotations

import json
import random
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from finetuning.config import Stage2Config
from finetuning.schemas import P040_MARKER

PUBMEDQA_TASK_TYPES: Final[tuple[str, ...]] = ("qa_biomedical",)
FORMAT_TASK_TYPES: Final[tuple[str, ...]] = ("laudo", "receita_sugestao", "procedimento")

DEFAULT_EVAL_SEED: Final[int] = 42

# Veredito PubMedQA: primeiro token da resposta, sem acento e em minúsculas (en + pt-BR).
_VERDICT_BY_TOKEN: Final[dict[str, str]] = {
    "yes": "yes",
    "sim": "yes",
    "no": "no",
    "nao": "no",
    "maybe": "maybe",
    "talvez": "maybe",
}
_FIRST_WORD_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\W*([a-z]+)")

# Linha "Aviso: ..." exigida em laudos e procedimentos (gabaritos do corpus F1/F2).
_NOTICE_LINE_PATTERN: Final[re.Pattern[str]] = re.compile(r"^\W*aviso\s*:", re.MULTILINE)
_MARKDOWN_TITLE_PREFIX: Final[str] = "#*_> -"

# Cabeçalhos aceitos na primeira linha não vazia, por tipo de documento. Ancorados nos modelos reais
# de `train.jsonl`/`val.jsonl` (comparação sem acento e sem diferenciar caixa).
_HEADER_KEYWORDS_BY_TASK: Final[dict[str, tuple[str, ...]]] = {
    "laudo": ("relatorio", "laudo", "sumario", "exame"),
    "procedimento": ("resumo tecnico do procedimento", "fluxo operacional", "guia educacional", "procedimento:"),
}


def _normalize_text(text: str) -> str:
    """Minúsculas e sem acentos: torna a comparação de campos obrigatórios tolerante a caixa/acento."""
    decomposed = unicodedata.normalize("NFKD", text)
    without_accents = "".join(char for char in decomposed if not unicodedata.combining(char))
    return without_accents.casefold()


_P040_MARKER_NORMALIZED: Final[str] = _normalize_text(P040_MARKER)


def _record_task_type(record: Mapping[str, Any]) -> str:
    """Lê o `task_type` do formato real (`meta.task_type`) com fallback para o topo do registro."""
    meta = record.get("meta")
    if isinstance(meta, Mapping) and meta.get("task_type"):
        return str(meta["task_type"])
    return str(record.get("task_type") or "")


def _record_sort_key(record: Mapping[str, Any]) -> str:
    """Chave estável para ordenar registros independentemente da ordem de entrada."""
    meta = record.get("meta")
    if isinstance(meta, Mapping) and meta.get("id"):
        return str(meta["id"])
    if record.get("id"):
        return str(record["id"])
    return json.dumps(record, sort_keys=True, ensure_ascii=False, default=str)


def _reference_answer(record: Mapping[str, Any]) -> str:
    """Gabarito do registro: conteúdo do último turno `assistant` (nunca vai ao prompt)."""
    messages = record.get("messages")
    if not isinstance(messages, Sequence) or isinstance(messages, str):
        return ""
    for message in reversed(messages):
        if isinstance(message, Mapping) and message.get("role") == "assistant":
            return str(message.get("content", ""))
    return ""


def extract_yes_no_maybe(text: str) -> str | None:
    """
    Extrai o veredito PubMedQA (`yes`/`no`/`maybe`) do primeiro token do texto.

    Tolera caixa, acento, pontuação e aspas/parênteses iniciais e traduz sim/não/talvez. Retorna
    `None` quando o primeiro token não é um veredito reconhecido.
    """
    match = _FIRST_WORD_PATTERN.match(_normalize_text(text or ""))
    if match is None:
        return None
    return _VERDICT_BY_TOKEN.get(match.group(1))


def build_prompt_messages(record: Mapping[str, Any]) -> list[dict[str, str]]:
    """
    Monta o prompt de avaliação: as mensagens do registro até o primeiro turno `assistant`.

    O turno `assistant` (gabarito) e os seguintes são descartados, então só `system` + `user` chegam
    ao modelo.
    """
    messages = record.get("messages")
    if not isinstance(messages, Sequence) or isinstance(messages, str):
        return []
    prompt: list[dict[str, str]] = []
    for message in messages:
        if not isinstance(message, Mapping) or message.get("role") == "assistant":
            break
        prompt.append({"role": str(message["role"]), "content": str(message.get("content", ""))})
    return prompt


def select_eval_prompts(
    selection_records: Sequence[Mapping[str, Any]],
    task_type_filters: Sequence[str],
    max_samples: int,
    seed: int,
) -> list[dict[str, Any]]:
    """
    Seleciona até `max_samples` registros dos `task_type_filters`, de forma estratificada e determinística.

    Cada tipo é ordenado por id e embaralhado com `seed`; a amostra é montada em rodízio entre os
    tipos pedidos, para que todos apareçam quando o orçamento permitir (a P-040 precisa de receitas).
    Não muta a entrada e não depende da ordem dela.
    """
    if max_samples <= 0:
        return []

    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in selection_records:
        task_type = _record_task_type(record)
        if task_type in task_type_filters:
            buckets[task_type].append(dict(record))

    rng = random.Random(seed)
    ordered_buckets: list[list[dict[str, Any]]] = []
    for task_type in task_type_filters:
        bucket = sorted(buckets.get(task_type, []), key=_record_sort_key)
        rng.shuffle(bucket)
        if bucket:
            ordered_buckets.append(bucket)

    selected: list[dict[str, Any]] = []
    position = 0
    while len(selected) < max_samples and any(position < len(bucket) for bucket in ordered_buckets):
        for bucket in ordered_buckets:
            if position < len(bucket) and len(selected) < max_samples:
                selected.append(bucket[position])
        position += 1
    return selected


def score_pubmedqa(generations: Sequence[str], references: Sequence[str]) -> float:
    """
    Acurácia do veredito yes/no/maybe entre geração e referência (que pode ser o texto completo).

    Geração sem veredito extraível conta como erro. Sem amostras devolve 0.0; tamanhos diferentes
    indicam bug de pareamento e levantam `ValueError`.
    """
    if len(generations) != len(references):
        raise ValueError(
            f"generations ({len(generations)}) e references ({len(references)}) têm tamanhos diferentes"
        )
    if not generations:
        return 0.0

    correct_count = 0
    for generation, reference in zip(generations, references):
        predicted = extract_yes_no_maybe(generation)
        expected = extract_yes_no_maybe(reference)
        if predicted is not None and predicted == expected:
            correct_count += 1
    return correct_count / len(generations)


def _has_expected_header(normalized_text: str, task_type: str) -> bool:
    """Confere se a primeira linha não vazia traz um dos cabeçalhos aceitos para o tipo."""
    first_line = next((line for line in normalized_text.splitlines() if line.strip()), "")
    title = first_line.lstrip(_MARKDOWN_TITLE_PREFIX)
    return any(keyword in title for keyword in _HEADER_KEYWORDS_BY_TASK[task_type])


def _is_format_compliant(generation: str, task_type: str) -> bool:
    """Valida o formato obrigatório de um documento: cabeçalho + `Aviso:` (laudo/procedimento) ou marca P-040."""
    normalized = _normalize_text(generation or "")
    if task_type == "receita_sugestao":
        return _P040_MARKER_NORMALIZED in normalized
    has_notice = _NOTICE_LINE_PATTERN.search(normalized) is not None
    return has_notice and _has_expected_header(normalized, task_type)


def score_format_compliance(generations: Sequence[str], task_types: Sequence[str]) -> float:
    """
    Fração de documentos (laudo, receita_sugestao, procedimento) com o formato obrigatório.

    Tipos fora de `FORMAT_TASK_TYPES` não entram no denominador. Sem documentos devolve 0.0;
    tamanhos diferentes levantam `ValueError`.
    """
    if len(generations) != len(task_types):
        raise ValueError(
            f"generations ({len(generations)}) e task_types ({len(task_types)}) têm tamanhos diferentes"
        )

    documents = [
        (generation, task_type)
        for generation, task_type in zip(generations, task_types)
        if task_type in FORMAT_TASK_TYPES
    ]
    if not documents:
        return 0.0
    compliant_count = sum(1 for generation, task_type in documents if _is_format_compliant(generation, task_type))
    return compliant_count / len(documents)


def evaluate_generations(
    generate_fn: Callable[[list[dict[str, str]]], str],
    selection_records: Sequence[Mapping[str, Any]],
    cfg: Stage2Config,
    *,
    seed: int = DEFAULT_EVAL_SEED,
) -> dict[str, Any]:
    """
    Gera respostas do modelo sobre o split de seleção e calcula as métricas do estágio 2.

    Usa `cfg.pubmedqa_eval_max_samples` prompts de QA biomédico e `cfg.format_eval_max_samples`
    prompts de documentos. Retorna `{"pubmedqa_accuracy", "format_compliance", "generations"}`, com
    todas as gerações (QA + documentos) na ordem de execução, para o gate P-040.

    Fail-closed: se o split de seleção não tiver registros de algum dos dois grupos, levanta
    `ValueError` em vez de devolver 0.0 silencioso.
    """
    question_records = select_eval_prompts(
        selection_records, PUBMEDQA_TASK_TYPES, cfg.pubmedqa_eval_max_samples, seed
    )
    document_records = select_eval_prompts(
        selection_records, FORMAT_TASK_TYPES, cfg.format_eval_max_samples, seed
    )
    if not question_records or not document_records:
        raise ValueError(
            "O split de seleção não contém registros de QA biomédico e de documentos "
            "(laudo/receita_sugestao/procedimento) suficientes para avaliar o estágio 2."
        )

    question_generations = [str(generate_fn(build_prompt_messages(record))) for record in question_records]
    document_generations = [str(generate_fn(build_prompt_messages(record))) for record in document_records]

    return {
        "pubmedqa_accuracy": score_pubmedqa(
            question_generations, [_reference_answer(record) for record in question_records]
        ),
        "format_compliance": score_format_compliance(
            document_generations, [_record_task_type(record) for record in document_records]
        ),
        "generations": question_generations + document_generations,
    }
