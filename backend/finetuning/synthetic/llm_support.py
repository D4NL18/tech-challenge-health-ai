"""
==================================================================================================
MÓDULO: finetuning/synthetic/llm_support.py — Apoio compartilhado dos geradores com LLM
==================================================================================================
Objetivo:
    Concentrar o que `protocol_qa_generator` e `physician_faq_generator` têm em comum: leitura das
    seções dos prompts em `prompts/*.md`, chamada com backoff exponencial para erros de cota,
    parse seguro de JSON, adaptador de cliente Gemini (google-genai) e adaptador de retriever real
    sobre o Chroma existente. Dependências pesadas (google-genai, langchain) são importadas de
    forma lazy: os testes com mocks não exigem rede nem modelos.

Segurança:
    - A chave Gemini vem do ambiente (`GEMINI_API_KEY`); prompts e respostas NUNCA são logados.
==================================================================================================
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Final, Protocol

logger = logging.getLogger(__name__)

PROMPTS_DIR: Final[Path] = Path(__file__).parent / "prompts"
VECTOR_DB_DIR: Final[Path] = Path(__file__).resolve().parents[2] / "knowledge_base" / "vector_db"
EMBEDDING_MODEL_NAME: Final[str] = "all-MiniLM-L6-v2"
GEMINI_MODEL: Final[str] = "gemini-flash-latest"
GEMINI_KEY_ENV: Final[str] = "GEMINI_API_KEY"
GENERATION_TEMPERATURE: Final[float] = 0.2
MAX_ATTEMPTS: Final[int] = 5
BACKOFF_BASE_SECONDS: Final[float] = 2.0
RETRIEVER_TOP_K: Final[int] = 6
SECTION_MARKER: Final[str] = "## "
PLACEHOLDER_KEY_HINT: Final[str] = "sua_chave"
DATA_FENCE_CLOSE: Final[str] = "DADO>>>"
JSON_FENCES: Final[tuple[str, ...]] = ("```json", "```")


class LLMClient(Protocol):
    """Contrato mínimo de cliente LLM injetável: prompt em texto, resposta em texto (JSON cru)."""

    def generate(self, prompt: str) -> str: ...


def load_prompt_sections(file_name: str) -> dict[str, str]:
    """Divide o prompt markdown em seções `## TÍTULO` -> corpo (título em maiúsculas, sem acento de traço)."""
    text = (PROMPTS_DIR / file_name).read_text(encoding="utf-8")
    sections: dict[str, list[str]] = {}
    current = ""
    for line in text.splitlines():
        if line.startswith(SECTION_MARKER):
            current = line[len(SECTION_MARKER):].strip()
            sections[current] = []
        elif current:
            sections[current].append(line)
    return {title: "\n".join(body).strip() for title, body in sections.items()}


def fill_placeholders(template: str, values: dict[str, str]) -> str:
    """Substitui `{{CHAVE}}` por valores; texto externo é neutralizado para não fechar o bloco DADO."""
    for key, value in values.items():
        safe_value = value.replace(DATA_FENCE_CLOSE, "")
        template = template.replace("{{" + key + "}}", safe_value)
    return template


def call_with_backoff(llm: LLMClient, prompt: str) -> str | None:
    """Chama o LLM com backoff exponencial (cota 429); devolve None após esgotar as tentativas."""
    for attempt in range(MAX_ATTEMPTS):
        try:
            return llm.generate(prompt)
        except Exception as error:  # noqa: BLE001 - qualquer falha de provedor entra no retry
            logger.warning("Falha na chamada LLM (tentativa %d): %s", attempt + 1, type(error).__name__)
            time.sleep(BACKOFF_BASE_SECONDS * (2 ** attempt))
    logger.error("LLM indisponível após %d tentativas; item descartado", MAX_ATTEMPTS)
    return None


def parse_json_object(raw: str | None) -> dict[str, Any] | None:
    """Converte a resposta em dict; JSON inválido ou não-objeto vira None (registro descartado)."""
    if not raw:
        return None
    cleaned = raw
    for fence in JSON_FENCES:
        cleaned = cleaned.replace(fence, "")
    try:
        parsed = json.loads(cleaned.strip())
    except json.JSONDecodeError:
        logger.warning("Resposta do LLM não é JSON válido; descartada")
        return None
    return parsed if isinstance(parsed, dict) else None


class GeminiClient:
    """Adaptador google-genai: `generate(prompt) -> str` com saída JSON, chave por ambiente."""

    def __init__(self, model_name: str = GEMINI_MODEL) -> None:
        self.model_name = model_name

    def generate(self, prompt: str) -> str:
        """Gera conteúdo JSON; levanta RuntimeError sem chave e propaga erros de cota para o backoff."""
        api_key = os.getenv(GEMINI_KEY_ENV, "")
        if not api_key or PLACEHOLDER_KEY_HINT in api_key:
            raise RuntimeError(f"{GEMINI_KEY_ENV} ausente no ambiente")
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                temperature=GENERATION_TEMPERATURE, response_mime_type="application/json"
            ),
        )
        return response.text or ""


class ChromaRetriever:
    """Retriever real: `similarity_search` no Chroma existente; devolve (texto, source, page 1-based)."""

    def __init__(self, persist_directory: Path = VECTOR_DB_DIR) -> None:
        self.persist_directory = persist_directory
        self._store: Any = None

    def __call__(self, query: str) -> list[tuple[str, str, int]]:
        """Busca os trechos mais próximos e copia source/page dos metadados (P-041)."""
        documents = self._get_store().similarity_search(query, k=RETRIEVER_TOP_K)
        return [self._to_tuple(document) for document in documents]

    def _get_store(self) -> Any:
        """Carrega Chroma + embeddings sob demanda (lazy)."""
        if self._store is None:
            from langchain_community.vectorstores import Chroma
            from langchain_huggingface import HuggingFaceEmbeddings

            embeddings = HuggingFaceEmbeddings(model_name=EMBEDDING_MODEL_NAME)
            self._store = Chroma(
                persist_directory=str(self.persist_directory), embedding_function=embeddings
            )
        return self._store

    @staticmethod
    def _to_tuple(document: Any) -> tuple[str, str, int]:
        """PyPDFLoader grava `page` 0-based e `source` como caminho; normaliza para nome e 1-based."""
        metadata = document.metadata
        return (
            document.page_content,
            Path(str(metadata.get("source", ""))).name,
            int(metadata.get("page", 0)) + 1,
        )
