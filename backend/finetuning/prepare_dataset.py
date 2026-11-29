"""
==================================================================================================
MÓDULO: finetuning/prepare_dataset.py — Orquestra a preparação do dataset da F2 (plano 2.5)
==================================================================================================
Fluxo: raw -> clean -> anonymize (NER pt/en, fail-closed) -> gate P-047 -> curate -> format -> split.
Saídas (sob `data/finetuning/`): processed/{train,val,test}.jsonl, reports/data_quality_report.json,
reports/test_sha256.json, reports/audit_sample.jsonl (RIPD 24.8; apagar após a auditoria) e
dataset_card.md. O relatório contém apenas contagens e códigos: nunca texto nem valores de PII.
Uso (a partir de backend/):  python -m finetuning.prepare_dataset
==================================================================================================
"""

from __future__ import annotations

import argparse
import json
import logging
import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import yaml

from finetuning.io import ENCODING, read_jsonl, sha256_file
from finetuning.preprocessing import curation
from finetuning.preprocessing.anonymizer import Anonymizer, PIIGate, load_nlp
from finetuning.preprocessing.cleaning import clean_record, exceeds_token_budget
from finetuning.preprocessing.formatter import source_doc_of, stratified_group_split, to_messages
from finetuning.schemas import P040_MARKER, CorpusRecord, TaskType

logger = logging.getLogger(__name__)

BASE_DIR: Final[Path] = Path("data/finetuning")
EN_MODEL: Final[str] = "en_core_web_lg"
# Rótulo oficial como separador: o anonimizador o trata como span protegido (o NER não o engole).
SEPARATOR_LABEL: Final[str] = "[NOME]"
SEPARATOR: Final[str] = f"\n\n{SEPARATOR_LABEL}\n\n"
SEPARATOR_COUNT: Final[int] = 2
SYNTHETIC_PREFIX: Final[str] = "synthetic_"
SYNTHETIC_ALERT_RATE: Final[float] = 0.02  # RIPD 24.5: descarte por código, sintético
PUBLIC_ALERT_RATE: Final[float] = 0.05  # RIPD 24.5: descarte por código, público
AUDIT_SEED: Final[int] = 20261127
AUDIT_SIZE: Final[int] = 300
AUDIT_MIN_SIZE: Final[int] = 100
AUDIT_SMALL_LOT: Final[int] = 600
AUDIT_STRATUM_FLOOR: Final[int] = 10
AUDIT_RISKY_FLOOR: Final[int] = 30
AUDIT_RISKY_TASKS: Final[frozenset[str]] = frozenset({"laudo", "receita_sugestao", "procedimento", "faq_medico"})
AUDIT_EXTRA_RISK_CASES: Final[int] = 50
AUDIT_RISK_MIN_DIRECT_IDS: Final[int] = 3
AUDIT_TEST_MIN_SHARE: Final[float] = 0.30
DIRECT_ID_LABELS: Final[frozenset[str]] = frozenset(
    {"CPF", "CNS", "RG", "TELEFONE", "EMAIL", "PACIENTE", "PROFISSIONAL"}
)
SPLIT_NAMES: Final[tuple[str, str, str]] = ("train", "val", "test")
JSON_INDENT: Final[int] = 2


@dataclass
class PipelineState:
    """Contadores do pipeline (só números e códigos; nunca texto)."""

    input_total: int = 0
    discards: Counter = field(default_factory=Counter)  # (source, task_type, motivo) -> n
    gate_codes: Counter = field(default_factory=Counter)  # (source, codigo) -> n
    substituted: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))  # source -> entidade -> n
    residual: Counter = field(default_factory=Counter)  # (source, codigo) -> n
    anonymized_by_source: Counter = field(default_factory=Counter)
    direct_ids: dict[str, int] = field(default_factory=dict)  # id -> nº de identificadores diretos


def _discard(state: PipelineState, record: CorpusRecord, reason: str) -> None:
    state.discards[(record.source, record.task_type.value, reason)] += 1


def _language_key(record: CorpusRecord) -> str:
    return "en" if record.language.lower().startswith("en") else "pt"


class RecordProcessor:
    """Limpa, anonimiza e passa pelo gate um registro (unidade = registro, RIPD 24.1)."""

    def __init__(self, nlp_by_lang: dict[str, Any], max_tokens: int, tokens_per_char: float) -> None:
        self._anonymizers = {lang: Anonymizer(nlp) for lang, nlp in nlp_by_lang.items() if nlp is not None}
        self._gates = {lang: PIIGate(nlp) for lang, nlp in nlp_by_lang.items() if nlp is not None}
        self._max_tokens = max_tokens
        self._tokens_per_char = tokens_per_char

    def process(self, record: CorpusRecord, state: PipelineState) -> CorpusRecord | None:
        """Devolve o registro anonimizado ou None (descarte já contabilizado)."""
        cleaned = clean_record(record)
        if cleaned is None:
            _discard(state, record, "vazio_apos_limpeza")
            return None
        if exceeds_token_budget(cleaned, self._max_tokens, self._tokens_per_char):
            _discard(state, record, "excede_orcamento_tokens")
            return None
        lang = _language_key(cleaned)
        if lang not in self._anonymizers:
            _discard(state, record, "ner_indisponivel")
            return None
        anonymized = self._anonymize(cleaned, lang, state)
        if anonymized is None:
            return None
        return self._apply_gate(anonymized, lang, state)

    def _anonymize(self, record: CorpusRecord, lang: str, state: PipelineState) -> CorpusRecord | None:
        combined = SEPARATOR.join((record.instruction, record.input, record.output))
        try:
            result = self._anonymizers[lang].anonymize(combined, record.id)
        except Exception as exc:  # noqa: BLE001 - fail-closed (24.1 item 3)
            logger.warning("anonimizacao falhou: %s", type(exc).__name__)  # só o tipo, nunca o conteúdo
            _discard(state, record, "erro_processamento")
            return None
        parts = result.text.split(SEPARATOR)
        if len(parts) != 3 or not parts[0].strip() or not parts[2].strip():
            _discard(state, record, "erro_processamento")
            return None
        state.anonymized_by_source[record.source] += 1
        entities = dict(result.entities_found)
        entities["NOME"] = entities.get("NOME", 0) - SEPARATOR_COUNT  # remove os separadores da contagem
        entities = {e: c for e, c in entities.items() if c > 0}
        for entity, count in entities.items():
            state.substituted[record.source][entity] += count
        state.direct_ids[record.id] = sum(c for e, c in entities.items() if e in DIRECT_ID_LABELS)
        if record.task_type is TaskType.RECEITA_SUGESTAO and P040_MARKER not in parts[2]:
            _discard(state, record, "marcador_p040_perdido")
            return None
        return record.model_copy(update={"instruction": parts[0], "input": parts[1], "output": parts[2]})

    def _apply_gate(self, record: CorpusRecord, lang: str, state: PipelineState) -> CorpusRecord | None:
        text = "\n\n".join((record.instruction, record.input, record.output))
        codes = self._gates[lang].has_residual_pii(text)
        if not codes:
            return record
        for code in codes:
            state.gate_codes[(record.source, code)] += 1
            state.residual[(record.source, code)] += 1
        _discard(state, record, "pii_residual")
        return None


def _load_config() -> dict:
    return curation.load_config()


def _curate(records: list[CorpusRecord], cfg: dict, state: PipelineState) -> list[CorpusRecord]:
    """Dedup, filtros, poisoning e balanceamento; contabiliza descartes por diferença de ids."""

    def track(before: list[CorpusRecord], after: list[CorpusRecord], reason: str) -> None:
        kept = {r.id for r in after}
        for record in before:
            if record.id not in kept:
                _discard(state, record, reason)

    step = curation.dedupe_exact(records)
    track(records, step, "duplicata_exata")
    near = curation.dedupe_near(step, cfg["dedup"]["near"]["threshold"])
    track(step, near, "duplicata_quase_exata")
    filtered, rejected = curation.apply_quality_filters(near)
    for reason, rejected_records in rejected.items():
        for record in rejected_records:
            _discard(state, record, f"filtro_{reason}")
    safe = curation.drop_poisoned(filtered)
    track(filtered, safe, "poisoning")
    balanced = curation.balance_by_task_type(safe, cfg["balance"]["max_share"], cfg["seed"])
    track(safe, balanced, "balanceamento_max_share")
    return balanced


def _message_row(record: CorpusRecord, system_prompt: str) -> dict:
    row = to_messages(record, system_prompt)
    row["meta"]["source_doc"] = source_doc_of(record)
    return row


def _write_rows(rows: list[dict], path: Path) -> None:
    ordered = sorted(rows, key=lambda row: row["meta"]["id"])
    body = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in ordered)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body.encode(ENCODING))


def _write_json(data: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=JSON_INDENT) + "\n"
    path.write_bytes(text.encode(ENCODING))


# ------------------------------------------------------------------------------------------------
# Amostra de auditoria (RIPD 24.8)
# ------------------------------------------------------------------------------------------------
def _audit_size(total: int) -> int:
    if total < AUDIT_SMALL_LOT:
        return max(AUDIT_MIN_SIZE, total // 2)
    return AUDIT_SIZE


def _stratum_quotas(strata: dict[tuple[str, str], list[str]], size: int) -> dict[tuple[str, str], int]:
    total = sum(len(ids) for ids in strata.values())
    quotas = {}
    for key, ids in strata.items():
        floor = AUDIT_RISKY_FLOOR if key[1] in AUDIT_RISKY_TASKS else AUDIT_STRATUM_FLOOR
        quotas[key] = min(len(ids), max(floor, round(size * len(ids) / total)))
    return quotas


def select_audit_ids(rows_by_split: dict[str, list[dict]], direct_ids: dict[str, int], seed: int) -> set[str]:
    """Seleção estratificada source x task_type + casos de risco + cobertura mínima de 30% do test."""
    rng = random.Random(seed)
    all_rows = [row for rows in rows_by_split.values() for row in rows]
    strata: dict[tuple[str, str], list[str]] = defaultdict(list)
    for row in all_rows:
        strata[(row["meta"]["source"], row["meta"]["task_type"])].append(row["meta"]["id"])
    chosen: set[str] = set()
    for key, quota in _stratum_quotas(strata, _audit_size(len(all_rows))).items():
        chosen.update(rng.sample(sorted(strata[key]), quota))
    risky = sorted(i for i, n in direct_ids.items() if n >= AUDIT_RISK_MIN_DIRECT_IDS and i not in chosen)
    chosen.update(rng.sample(risky, min(AUDIT_EXTRA_RISK_CASES, len(risky))))
    test_ids = sorted(row["meta"]["id"] for row in rows_by_split["test"])
    missing = int(len(test_ids) * AUDIT_TEST_MIN_SHARE + 0.999) - len(chosen & set(test_ids))
    pending = [i for i in test_ids if i not in chosen]
    if missing > 0:
        chosen.update(rng.sample(pending, min(missing, len(pending))))
    return chosen


def _write_audit_sample(rows_by_split: dict[str, list[dict]], chosen: set[str], path: Path) -> int:
    lines = []
    for split, rows in rows_by_split.items():
        for row in sorted(rows, key=lambda r: r["meta"]["id"]):
            if row["meta"]["id"] in chosen:
                lines.append(json.dumps({"split": split, **row}, ensure_ascii=False, sort_keys=True))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(("\n".join(lines) + "\n").encode(ENCODING))
    return len(lines)


# ------------------------------------------------------------------------------------------------
# Relatório e dataset card
# ------------------------------------------------------------------------------------------------
def _nested(counter: Counter) -> dict:
    out: dict = {}
    for key, value in counter.items():
        node = out
        for part in key[:-1]:
            node = node.setdefault(part, {})
        node[key[-1]] = value
    return out


def _gate_alerts(state: PipelineState, processed_by_source: Counter) -> list[dict]:
    alerts = []
    for (source, code), count in sorted(state.gate_codes.items()):
        total = processed_by_source[source]
        rate = count / total if total else 0.0
        limit = SYNTHETIC_ALERT_RATE if source.startswith(SYNTHETIC_PREFIX) else PUBLIC_ALERT_RATE
        if rate > limit:
            alerts.append({"source": source, "gate_code": code, "rate": round(rate, 4), "limit": limit})
    return alerts


def build_report(
    state: PipelineState, final: list[CorpusRecord], splits: dict[str, list[CorpusRecord]],
    cfg: dict, raw_by_source: Counter,
) -> dict:
    by_source = Counter(r.source for r in final)
    by_task = Counter(r.task_type.value for r in final)
    discard_rates = {s: round(sum(n for (src, _, _), n in state.discards.items() if src == s) / t, 4)
                     for s, t in raw_by_source.items()}
    min_warn = cfg["balance"]["min_records_warning"]
    return {
        "input_total": state.input_total,
        "output_total": len(final),
        "split_counts": {name: len(rows) for name, rows in splits.items()},
        "by_source": dict(sorted(by_source.items())),
        "by_task_type": dict(sorted(by_task.items())),
        "by_split_task_type": {n: dict(sorted(Counter(r.task_type.value for r in rows).items()))
                               for n, rows in splits.items()},
        "discards_by_reason": dict(sorted(
            Counter({r: sum(n for (_, _, x), n in state.discards.items() if x == r)
                     for r in {k[2] for k in state.discards}}).items())),
        "discards_by_source_task_reason": _nested(state.discards),
        "discard_rate_by_source": dict(sorted(discard_rates.items())),
        "pii_substituida": {s: dict(sorted(c.items())) for s, c in sorted(state.substituted.items())},
        "pii_residual_descartada": _nested(state.residual),
        "gate_alerts": _gate_alerts(state, state.anonymized_by_source),
        "min_records_warning": {
            "threshold": min_warn,
            "task_types": sorted(t for t in (x.value for x in TaskType) if 0 < by_task.get(t, 0) < min_warn),
        },
        "audit_seed": AUDIT_SEED,
        "seed": cfg["seed"],
    }


def _card_text(report: dict, test_hash: str) -> str:
    lines = [
        "# Dataset Card — assistente medico (F2)", "",
        "Dataset de instrucoes (formato `messages`, agnostico de modelo) para o fine-tuning da F3.", "",
        "## Composicao", f"- Registros de entrada: {report['input_total']}; finais: {report['output_total']}",
        f"- Splits (train/val/test, por grupo `source_doc`, estratificado por task_type): {report['split_counts']}",
        f"- Por fonte: {report['by_source']}", f"- Por tarefa: {report['by_task_type']}", "",
        "## Processamento",
        "limpeza -> anonimizacao (regex + NER pt/en, politica RIPD secao 24) -> gate P-047 (G1-G7, descarta) ->",
        "dedup exata/quase-exata -> filtros de qualidade -> anti-poisoning -> balanceamento (max_share 0.4) -> split.",
        "Pseudonimos em rotulos (`[PACIENTE_n]`...); `PAC-NNN`, UF e pais sao preservados; idade >= 90 generalizada.", "",
        "## Descartes", f"- Por motivo: {report['discards_by_reason']}",
        f"- Alertas do gate: {report['gate_alerts'] or 'nenhum'}",
        f"- Avisos de volume minimo: {report['min_records_warning']['task_types'] or 'nenhum'}", "",
        "## Limitacoes",
        "- Fontes publicas em ingles (pubmedqa, medquad) sofrem descarte pelo G5; ha vies para textos sem nomes.",
        "- Sinteticos sao tratados sem salvo-conduto; faq_medico tem poucos registros (apenas sinalizado).",
        "- Conteudo educacional e de apoio; nao substitui avaliacao medica (P-040).", "",
        "## Integridade", f"- SHA-256 do `test.jsonl` (congelado para a F10): `{test_hash}`",
        "- Valido somente apos aprovacao da auditoria por amostragem do DPO (RIPD 24.8).", "",
    ]
    return "\n".join(lines)


def run(base_dir: Path = BASE_DIR, nlp_by_lang: dict[str, Any] | None = None) -> dict:
    """Executa o pipeline completo e grava todas as saidas; devolve o relatorio."""
    cfg = _load_config()
    if nlp_by_lang is None:
        nlp_by_lang = _load_nlps()
    raw = read_jsonl(base_dir / "corpus_raw.jsonl")
    state = PipelineState(input_total=len(raw))
    processor = RecordProcessor(nlp_by_lang, cfg["max_tokens"], cfg["tokens_per_char_estimate"])
    anonymized = [r for r in (processor.process(rec, state) for rec in raw) if r is not None]
    final = _curate(anonymized, cfg, state)
    ratios = cfg["split"]["ratios"]
    parts = stratified_group_split(final, (ratios["train"], ratios["val"], ratios["test"]), seed=cfg["split"]["seed"])
    splits = dict(zip(SPLIT_NAMES, parts))
    rows_by_split = {n: [_message_row(r, cfg["system_prompt"]) for r in rs] for n, rs in splits.items()}
    for name, rows in rows_by_split.items():
        _write_rows(rows, base_dir / "processed" / f"{name}.jsonl")
    test_hash = sha256_file(base_dir / "processed" / "test.jsonl")
    reports = base_dir / "reports"
    _write_json({"file": "processed/test.jsonl", "sha256": test_hash}, reports / "test_sha256.json")
    report = build_report(state, final, splits, cfg, Counter(r.source for r in raw))
    chosen = select_audit_ids(rows_by_split, state.direct_ids, AUDIT_SEED)
    report["audit_sample_size"] = _write_audit_sample(rows_by_split, chosen, reports / "audit_sample.jsonl")
    report["test_sha256"] = test_hash
    _write_json(report, reports / "data_quality_report.json")
    (base_dir / "dataset_card.md").write_bytes(_card_text(report, test_hash).encode(ENCODING))
    return report


def _load_nlps() -> dict[str, Any]:
    """Carrega NER pt e en; modelo ausente => None (registros do idioma descartados: ner_indisponivel)."""
    nlps: dict[str, Any] = {}
    for lang, model in (("pt", None), ("en", EN_MODEL)):
        try:
            nlps[lang] = load_nlp(model) if model else load_nlp()
        except RuntimeError:
            logger.error("NER indisponivel para o idioma %s", lang)
            nlps[lang] = None
    return nlps


def main(argv: list[str] | None = None) -> int:
    """CLI: roda o pipeline da F2."""
    parser = argparse.ArgumentParser(description="Prepara o dataset de fine-tuning (F2)")
    parser.add_argument("--base-dir", type=Path, default=BASE_DIR)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    report = run(args.base_dir)
    logger.info("dataset pronto: %d registros finais", report["output_total"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
