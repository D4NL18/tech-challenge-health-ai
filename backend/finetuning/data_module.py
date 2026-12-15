"""
==================================================================================================
MÓDULO: finetuning/data_module.py — Carregamento, Template de Chat, Máscara e Perfil de Dados (F3)
==================================================================================================
Objetivo:
    Fornecer as operações de preparação de dados para triagem, HPO e treino QLoRA da Fase 3:
      - Carregamento seguro dos splits JSONL (`load_splits`), mantendo `test.jsonl` isolado por
        padrão (somente a F10 acessa o conjunto de teste congelado).
      - Amostragem proxy estratificada por `task_type` (`make_proxy_split`) e divisão disjunta de
        validação em `hpo_eval` e `selection` (`split_val`).
      - Aplicação consistente de template de chat por modelo do pool (`apply_model_chat_template`),
        respeitando `enable_thinking=False` (Qwen3) e `merge_system_into_user=True` (Gemma), com
        rastreabilidade via SHA-256 (`compute_template_hash`).
      - Mascaramento de rótulos (`mask_non_assistant_labels`) atribuindo `-100` a todos os tokens
        fora das respostas do assistente (Audit #19).
      - Tokenização com template (`tokenize_with_chat_template`), cache em disco (`cache_tokenized`)
        e cálculo do perfil estatístico p50/p95 para linha de base de drift (`compute_data_profile`).

Regras:
    - Importação tardia para `datasets`, mantendo o módulo 100% importável e testável em CPU/CI.
    - Nenhuma mutação in-place nos registros recebidos.
==================================================================================================
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Final, Sequence

from finetuning.config import ModelPoolEntry

IGNORE_LOSS_INDEX: Final[int] = -100
DEFAULT_TASK_TYPE: Final[str] = "unknown"
DEFAULT_LANGUAGE: Final[str] = "unknown"
TRAIN_SPLIT_FILENAME: Final[str] = "train.jsonl"
VAL_SPLIT_FILENAME: Final[str] = "val.jsonl"
TEST_SPLIT_FILENAME: Final[str] = "test.jsonl"
CACHE_JSONL_FILENAME: Final[str] = "records.jsonl"


def _record_field(record: dict[str, Any], field_name: str, default: str) -> str:
    """
    Lê `task_type`/`language` do registro: `meta.<campo>` (formato real do corpus da F2) com
    fallback para o topo (registros planos). Sem nenhum dos dois devolve `default`.
    """
    meta = record.get("meta")
    if isinstance(meta, dict) and meta.get(field_name):
        return str(meta[field_name])
    return str(record.get(field_name) or default)


def _read_jsonl_records(file_path: Path) -> list[dict[str, Any]]:
    """Lê um arquivo JSONL UTF-8 ignorando linhas em branco."""
    if not file_path.exists():
        raise FileNotFoundError(f"Arquivo de split não encontrado: {file_path}")
    records: list[dict[str, Any]] = []
    with file_path.open("r", encoding="utf-8") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            parsed = json.loads(stripped)
            if not isinstance(parsed, dict):
                raise ValueError(
                    f"Registro inválido na linha {line_number} de {file_path}: esperado objeto JSON"
                )
            records.append(parsed)
    return records


def load_splits(
    data_dir: str | Path,
    *,
    include_test: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """
    Carrega os splits `train` e `val` do diretório processado da F2.

    Por segurança contra vazamento de dados (Audit #7), `test.jsonl` NUNCA é carregado por padrão;
    só é lido quando `include_test=True` é solicitado explicitamente (exclusivo da F10).
    """
    base_dir = Path(data_dir)
    splits: dict[str, list[dict[str, Any]]] = {
        "train": _read_jsonl_records(base_dir / TRAIN_SPLIT_FILENAME),
        "val": _read_jsonl_records(base_dir / VAL_SPLIT_FILENAME),
    }
    if include_test:
        splits["test"] = _read_jsonl_records(base_dir / TEST_SPLIT_FILENAME)
    return splits


def make_proxy_split(
    records: Sequence[dict[str, Any]],
    fraction: float,
    seed: int = 42,
) -> list[dict[str, Any]]:
    """
    Gera um subconjunto proxy estratificado por `task_type` de forma determinística.

    Preserva a proporção entre tipos de tarefa no estágio 1 da HPO (baixa fidelidade).
    """
    if not (0.0 < fraction <= 1.0):
        raise ValueError(f"fraction deve estar em (0.0, 1.0]; recebido: {fraction}")
    if not records:
        return []

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in records:
        task_key = _record_field(item, "task_type", DEFAULT_TASK_TYPE)
        grouped[task_key].append(item)

    rng = random.Random(seed)
    proxy_records: list[dict[str, Any]] = []
    for task_key in sorted(grouped.keys()):
        bucket = list(grouped[task_key])
        rng.shuffle(bucket)
        sample_count = max(1, min(len(bucket), int(round(len(bucket) * fraction))))
        proxy_records.extend(bucket[:sample_count])
    return proxy_records


def split_val(
    records: Sequence[dict[str, Any]],
    eval_subset_size: int,
    seed: int = 42,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Divide o conjunto de validação em duas partições estritamente disjuntas:
    `(hpo_eval, selection)`.

    O subconjunto `hpo_eval` guia a poda do Optuna no estágio 1; `selection` permanece intocado
    pela busca para selecionar o vencedor no estágio 2 sem sobreajuste.
    """
    total = len(records)
    if eval_subset_size <= 0 or eval_subset_size >= total:
        raise ValueError(
            f"eval_subset_size ({eval_subset_size}) deve estar entre 1 e {total - 1}"
        )

    shuffled = list(records)
    rng = random.Random(seed)
    rng.shuffle(shuffled)
    return shuffled[:eval_subset_size], shuffled[eval_subset_size:]


def _prepare_messages_for_model(
    messages: Sequence[dict[str, str]],
    model_entry: ModelPoolEntry,
) -> list[dict[str, str]]:
    """
    Prepara a lista de mensagens sem mutar a entrada, mesclando `system` na primeira mensagem
    `user` quando o modelo não suporta papel `system` nativo (ex.: Gemma).
    """
    copied = [{"role": str(m["role"]), "content": str(m["content"])} for m in messages]
    if not model_entry.merge_system_into_user:
        return copied

    system_parts = [msg["content"].strip() for msg in copied if msg["role"] == "system" and msg["content"].strip()]
    non_system = [msg for msg in copied if msg["role"] != "system"]
    if not system_parts:
        return non_system

    merged_prefix = "\n\n".join(system_parts)
    for msg in non_system:
        if msg["role"] == "user":
            msg["content"] = f"{merged_prefix}\n\n{msg['content']}"
            return non_system

    return [{"role": "user", "content": merged_prefix}, *non_system]


def prepare_records_for_model(
    records: Sequence[dict[str, Any]],
    model_entry: ModelPoolEntry,
) -> list[dict[str, Any]]:
    """
    Funde o `system` no primeiro `user` de cada registro `messages` quando o modelo exige isso.

    Por que existe: o `SFTTrainer` aplica o template do tokenizer por conta própria sobre a coluna
    `messages`, sem passar por `apply_model_chat_template`. Templates que rejeitam o papel `system`
    (Tucano: só aceita user/assistant alternados) quebravam no treino mesmo com a flag
    `merge_system_into_user` ligada. Ao preparar os registros antes do treino, a flag passa a valer
    também nesse caminho. Registros sem `messages` e modelos sem a flag passam inalterados.
    """
    if not model_entry.merge_system_into_user:
        return list(records)

    prepared_records: list[dict[str, Any]] = []
    for record in records:
        messages = record.get("messages")
        if not isinstance(messages, list):
            prepared_records.append(record)
            continue
        prepared_records.append(
            {**record, "messages": _prepare_messages_for_model(messages, model_entry)}
        )
    return prepared_records


def apply_model_chat_template(
    messages: Sequence[dict[str, str]],
    model_entry: ModelPoolEntry,
    tokenizer: Any,
    *,
    tokenize: bool = False,
    add_generation_prompt: bool = False,
) -> str | list[int]:
    """
    Renderiza mensagens com o chat template do modelo alvo respeitando suas diretivas específicas
    (`enable_thinking=False` para Qwen3, `merge_system_into_user=True` para Gemma).
    """
    prepared_messages = _prepare_messages_for_model(messages, model_entry)
    template_kwargs: dict[str, Any] = {
        "tokenize": tokenize,
        "add_generation_prompt": add_generation_prompt,
    }
    if model_entry.enable_thinking is not None:
        template_kwargs["enable_thinking"] = model_entry.enable_thinking

    return tokenizer.apply_chat_template(prepared_messages, **template_kwargs)


def compute_template_hash(
    model_entry: ModelPoolEntry,
    tokenizer: Any,
    *,
    system_prompt: str | None = None,
) -> str:
    """
    Calcula o hash SHA-256 canônico do template de chat efetivo para detectar training-serving skew.

    Inclui `hf_id`, `chat_template`, `enable_thinking`, `merge_system_into_user` e, opcionalmente,
    o `system_prompt` fixo.
    """
    payload: dict[str, Any] = {
        "hf_id": model_entry.hf_id,
        "chat_template": getattr(tokenizer, "chat_template", None) or "",
        "enable_thinking": model_entry.enable_thinking,
        "merge_system_into_user": model_entry.merge_system_into_user,
    }
    if system_prompt is not None:
        payload["system_prompt"] = system_prompt

    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def mask_non_assistant_labels(
    input_ids: Sequence[int],
    assistant_spans: Sequence[tuple[int, int]],
    *,
    ignore_index: int = IGNORE_LOSS_INDEX,
) -> list[int]:
    """
    Aplica máscara `-100` (Audit #19) a todos os tokens fora dos intervalos `[start, end)` das
    respostas do assistente, garantindo que a loss seja calculada apenas sobre as gerações alvo.
    """
    seq_len = len(input_ids)
    labels = [ignore_index] * seq_len
    for start, end in assistant_spans:
        clamped_start = max(0, start)
        clamped_end = min(seq_len, end)
        if clamped_start >= clamped_end:
            continue
        for idx in range(clamped_start, clamped_end):
            labels[idx] = int(input_ids[idx])
    return labels


def _extract_record_text(record: dict[str, Any]) -> str:
    """Extrai o texto completo de um registro a partir de `messages` ou do campo `text`."""
    messages = record.get("messages")
    if isinstance(messages, list):
        return "\n".join(str(msg.get("content", "")) for msg in messages if isinstance(msg, dict))
    return str(record.get("text", ""))


def _estimate_token_length(text: str, tokenizer: Any | None = None) -> int:
    """Estima o comprimento em tokens usando o tokenizer quando disponível ou contagem lexical."""
    if not text.strip():
        return 0
    if tokenizer is not None and hasattr(tokenizer, "encode"):
        return len(tokenizer.encode(text, add_special_tokens=False))
    return len(text.split())


def _compute_percentile(sorted_values: Sequence[int], percentile: float) -> float:
    """Calcula percentil por interpolação linear sobre sequência já ordenada."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return float(sorted_values[0])

    rank = (percentile / 100.0) * (len(sorted_values) - 1)
    lower_idx = int(math.floor(rank))
    upper_idx = int(math.ceil(rank))
    if lower_idx == upper_idx:
        return float(sorted_values[lower_idx])
    weight = rank - lower_idx
    return float(sorted_values[lower_idx] * (1.0 - weight) + sorted_values[upper_idx] * weight)


def compute_data_profile(
    records: Sequence[dict[str, Any]],
    *,
    tokenizer: Any | None = None,
) -> dict[str, Any]:
    """
    Calcula o perfil estatístico do dataset (p50/p95 de comprimento, distribuição de `task_type`
    e de idioma) para gravação em `run_*.json` e monitoramento de drift (F9/F10).
    """
    lengths: list[int] = []
    task_counter: Counter[str] = Counter()
    language_counter: Counter[str] = Counter()

    for record in records:
        lengths.append(_estimate_token_length(_extract_record_text(record), tokenizer=tokenizer))
        task_counter[_record_field(record, "task_type", DEFAULT_TASK_TYPE)] += 1
        language_counter[_record_field(record, "language", DEFAULT_LANGUAGE)] += 1

    sorted_lengths = sorted(lengths)
    return {
        "total_records": len(records),
        "length_p50": _compute_percentile(sorted_lengths, 50.0),
        "length_p95": _compute_percentile(sorted_lengths, 95.0),
        "length_min": int(sorted_lengths[0]) if sorted_lengths else 0,
        "length_max": int(sorted_lengths[-1]) if sorted_lengths else 0,
        "task_type_distribution": dict(task_counter),
        "language_distribution": dict(language_counter),
    }


def _render_messages(
    messages: Sequence[dict[str, str]],
    tokenizer: Any,
    model_entry: ModelPoolEntry | None,
    *,
    add_generation_prompt: bool = False,
) -> str:
    """Renderiza mensagens usando `apply_model_chat_template` ou fallback direto do tokenizer."""
    if model_entry is not None:
        rendered = apply_model_chat_template(
            messages,
            model_entry,
            tokenizer,
            tokenize=False,
            add_generation_prompt=add_generation_prompt,
        )
        return str(rendered)
    return str(
        tokenizer.apply_chat_template(
            list(messages),
            tokenize=False,
            add_generation_prompt=add_generation_prompt,
        )
    )


def _encode_text(tokenizer: Any, text: str, max_len: int) -> list[int]:
    """Tokeniza texto respeitando `max_len` e compatibilidade com tokenizers HF ou stubs."""
    if hasattr(tokenizer, "encode"):
        encoded = tokenizer.encode(text, add_special_tokens=False)
        return [int(tok) for tok in encoded[:max_len]]
    if callable(tokenizer):
        result = tokenizer(text, truncation=True, max_length=max_len, add_special_tokens=False)
        return [int(tok) for tok in result["input_ids"][:max_len]]
    raise TypeError("tokenizer deve implementar `encode` ou ser chamável retornando `input_ids`")


def _find_assistant_token_spans(
    messages: Sequence[dict[str, str]],
    tokenizer: Any,
    max_len: int,
    model_entry: ModelPoolEntry | None,
) -> list[tuple[int, int]]:
    """
    Identifica os intervalos de tokens correspondentes às respostas do assistente comparando o
    comprimento tokenizado antes e depois de cada turno `assistant`.
    """
    spans: list[tuple[int, int]] = []
    for idx, msg in enumerate(messages):
        if msg.get("role") != "assistant":
            continue
        prefix_before = _render_messages(
            messages[:idx],
            tokenizer,
            model_entry,
            add_generation_prompt=True,
        )
        prefix_after = _render_messages(
            messages[: idx + 1],
            tokenizer,
            model_entry,
            add_generation_prompt=False,
        )
        start_idx = len(_encode_text(tokenizer, prefix_before, max_len))
        end_idx = len(_encode_text(tokenizer, prefix_after, max_len))
        if start_idx < end_idx:
            spans.append((start_idx, end_idx))
    return spans


def tokenize_with_chat_template(
    records: Sequence[dict[str, Any]],
    tokenizer: Any,
    max_len: int,
    *,
    model_entry: ModelPoolEntry | None = None,
) -> list[dict[str, Any]]:
    """
    Renderiza e tokeniza registros no formato `messages`, aplicando máscara `-100` fora dos spans
    das respostas do assistente.
    """
    if max_len <= 0:
        raise ValueError(f"max_len deve ser positivo; recebido: {max_len}")

    tokenized_records: list[dict[str, Any]] = []
    for record in records:
        messages = record.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ValueError("Cada registro deve conter uma lista não vazia em `messages`")

        rendered_text = _render_messages(messages, tokenizer, model_entry, add_generation_prompt=False)
        input_ids = _encode_text(tokenizer, rendered_text, max_len)
        assistant_spans = _find_assistant_token_spans(messages, tokenizer, max_len, model_entry)
        labels = mask_non_assistant_labels(input_ids, assistant_spans)

        tokenized_records.append(
            {
                "id": record.get("id"),
                "task_type": _record_field(record, "task_type", DEFAULT_TASK_TYPE),
                "text": rendered_text,
                "input_ids": input_ids,
                "attention_mask": [1] * len(input_ids),
                "labels": labels,
            }
        )
    return tokenized_records


def cache_tokenized(
    dataset: Any,
    cache_path: str | Path,
    *,
    force_rebuild: bool = False,
) -> Any:
    """
    Persiste ou reutiliza um dataset pré-tokenizado em disco para acelerar tentativas da HPO.

    Suporta tanto objetos `datasets.Dataset`/`DatasetDict` (importação tardia de `datasets`) quanto
    listas de dicionários serializadas em JSONL para execução leve em CPU/CI.
    """
    target_dir = Path(cache_path)
    jsonl_file = target_dir / CACHE_JSONL_FILENAME

    if target_dir.exists() and not force_rebuild:
        if jsonl_file.exists():
            return _read_jsonl_records(jsonl_file)
        from datasets import load_from_disk  # Importação tardia (CPU/CI sem GPU)

        return load_from_disk(str(target_dir))

    target_dir.mkdir(parents=True, exist_ok=True)
    if hasattr(dataset, "save_to_disk"):
        dataset.save_to_disk(str(target_dir))
        return dataset

    if isinstance(dataset, list):
        lines = [json.dumps(item, ensure_ascii=False) for item in dataset]
        jsonl_file.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return dataset

    raise TypeError(
        "dataset deve implementar `save_to_disk` ou ser uma lista serializável de registros"
    )
