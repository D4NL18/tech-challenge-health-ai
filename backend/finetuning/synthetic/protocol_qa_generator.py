"""
==================================================================================================
MÓDULO: finetuning/synthetic/protocol_qa_generator.py — QA sintético a partir de PDFs de protocolo
==================================================================================================
Objetivo:
    Fatiar PDFs de diretrizes em trechos e pedir ao LLM (injetado) 2-3 pares pergunta/resposta por
    trecho, com a referência (arquivo, página) copiada do trecho (P-041).

Regras:
    - Cache em disco por trecho (sha256): a segunda execução não chama o LLM (free tier).
    - JSON inválido ou `pairs` vazio descarta o trecho; erros de cota usam backoff (llm_support).
    - O trecho vai ao prompt como DADO, nunca como instrução (prompts/protocol_qa.md).
==================================================================================================
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
from pathlib import Path
from typing import Final

from finetuning.schemas import CorpusRecord, SourceRef, TaskType, make_record_id
from finetuning.synthetic.llm_support import (
    LLMClient,
    call_with_backoff,
    fill_placeholders,
    load_prompt_sections,
    parse_json_object,
)

logger = logging.getLogger(__name__)

SOURCE_NAME: Final[str] = "synthetic_protocol_qa"
PROMPT_FILE: Final[str] = "protocol_qa.md"
SYSTEM_SECTION: Final[str] = "SYSTEM"
USER_SECTION: Final[str] = "USER"
PAIR_COUNT_CHOICES: Final[tuple[int, ...]] = (3, 4)
CHUNK_MAX_CHARS: Final[int] = 1200
CHUNK_MIN_CHARS: Final[int] = 200
DISCLAIMER: Final[str] = "Conteúdo educacional; a decisão clínica cabe ao médico responsável."
SYNTHETIC_LICENSE: Final[str] = "Sintético derivado de diretriz; não validado por médico"
CACHE_KEY_HEX_LENGTH: Final[int] = 32

Chunk = tuple[str, str, int]  # (texto, source_file, page)


class ProtocolQAGenerator:
    """Gera registros `protocol_qa` a partir de trechos (texto, arquivo, página)."""

    def __init__(self, seed: int, llm_client: LLMClient, cache_dir: Path) -> None:
        self.seed = seed
        self.llm = llm_client
        self.cache_dir = Path(cache_dir)
        sections = load_prompt_sections(PROMPT_FILE)
        self._system = sections[SYSTEM_SECTION]
        self._user = sections[USER_SECTION]

    def generate(self, chunks: list[Chunk]) -> list[CorpusRecord]:
        """Um conjunto de registros por trecho; trechos sem pares válidos não geram registros."""
        rng = random.Random(self.seed)
        records: list[CorpusRecord] = []
        for text, source_file, page in chunks:
            n_pairs = rng.choice(PAIR_COUNT_CHOICES)
            pairs = self._pairs_for_chunk(text, source_file, page, n_pairs)
            records.extend(self._to_records(pairs, source_file, page))
        return records

    def generate_from_pdfs(self, pdf_paths: list[Path]) -> list[CorpusRecord]:
        """Fatia PDFs em trechos por página e gera os registros."""
        chunks: list[Chunk] = []
        for pdf_path in pdf_paths:
            chunks.extend(_slice_pdf(Path(pdf_path)))
        logger.info("Trechos de PDF para QA: %d", len(chunks))
        return self.generate(chunks)

    def _pairs_for_chunk(self, text: str, source_file: str, page: int, n_pairs: int) -> list[dict]:
        """Pares do cache ou do LLM; só respostas válidas são gravadas em cache."""
        cache_path = self._cache_path(text, source_file, page)
        if cache_path.exists():
            return json.loads(cache_path.read_text(encoding="utf-8"))
        prompt = self._build_prompt(text, n_pairs)
        parsed = parse_json_object(call_with_backoff(self.llm, prompt))
        pairs = _valid_pairs(parsed)
        if pairs:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(pairs, ensure_ascii=False), encoding="utf-8")
        return pairs

    def _build_prompt(self, text: str, n_pairs: int) -> str:
        """Prompt único: regras fixas + trecho como DADO."""
        system = fill_placeholders(self._system, {"N_PAIRS": str(n_pairs)})
        user = fill_placeholders(self._user, {"CHUNK": text})
        return f"{system}\n\n{user}"

    def _cache_path(self, text: str, source_file: str, page: int) -> Path:
        """Chave de cache estável por conteúdo, origem, página e prompt."""
        prompt_hash = hashlib.sha256(self._system.encode("utf-8")).hexdigest()[:8]
        digest = hashlib.sha256(f"{source_file}|{page}|{prompt_hash}|{text}".encode("utf-8")).hexdigest()
        return self.cache_dir / f"{digest[:CACHE_KEY_HEX_LENGTH]}.json"

    def _to_records(self, pairs: list[dict], source_file: str, page: int) -> list[CorpusRecord]:
        """Converte pares em CorpusRecord com a referência do trecho (P-041)."""
        return [
            CorpusRecord(
                id=make_record_id(SOURCE_NAME, source_file, str(page), pair["question"]),
                source=SOURCE_NAME,
                task_type=TaskType.PROTOCOL_QA,
                instruction=pair["question"],
                output=_with_disclaimer(pair["answer"]),
                references=[SourceRef(source_file=source_file, page=page)],
                license=SYNTHETIC_LICENSE,
            )
            for pair in pairs
        ]


def _valid_pairs(parsed: dict | None) -> list[dict]:
    """Mantém só pares com pergunta e resposta textuais não vazias."""
    if not parsed or not isinstance(parsed.get("pairs"), list):
        return []
    return [
        {"question": pair["question"].strip(), "answer": pair["answer"].strip()}
        for pair in parsed["pairs"]
        if isinstance(pair, dict)
        and isinstance(pair.get("question"), str) and pair["question"].strip()
        and isinstance(pair.get("answer"), str) and pair["answer"].strip()
    ]


def _with_disclaimer(answer: str) -> str:
    """Garante o aviso educacional ao final da resposta."""
    return answer if answer.endswith(DISCLAIMER) else f"{answer} {DISCLAIMER}"


def _slice_pdf(pdf_path: Path) -> list[Chunk]:
    """Extrai o texto por página (pypdf, lazy) e quebra em trechos de até `CHUNK_MAX_CHARS`."""
    from pypdf import PdfReader

    chunks: list[Chunk] = []
    for page_number, page in enumerate(PdfReader(str(pdf_path)).pages, start=1):
        text = " ".join((page.extract_text() or "").split())
        for start in range(0, len(text), CHUNK_MAX_CHARS):
            piece = text[start:start + CHUNK_MAX_CHARS]
            if len(piece) >= CHUNK_MIN_CHARS:
                chunks.append((piece, pdf_path.name, page_number))
    return chunks
