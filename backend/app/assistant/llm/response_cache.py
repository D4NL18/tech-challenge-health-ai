"""
==================================================================================================
MÓDULO: app/assistant/llm/response_cache.py — Cache Exato SHA-256 de Respostas (Fase F7)
==================================================================================================
Objetivo:
    Armazenar respostas de perguntas gerais de protocolo usando chave SHA-256 exata (sem
    similaridade semântica, para nunca confundir BI-RADS 3 com BI-RADS 4), invalidada
    automaticamente por `model_id`, `corpus_version`, `prompt_version` e TTL.
    Regra LGPD/P-051: nunca armazena nem retorna cache quando `patient_code` está presente.
==================================================================================================
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from collections.abc import Callable

from app.assistant.schemas.answer import AssistantAnswer
from app.core.pii_patterns import PATIENT_CODE_PATTERN


class ExactResponseCache:
    """Cache em memória por hash SHA-256 exato com TTL e proibição absoluta para contexto de paciente."""

    def __init__(
        self,
        *,
        ttl_s: float = 300.0,
        max_entries: int = 256,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if ttl_s <= 0.0:
            raise ValueError("ttl_s deve ser positivo.")
        if max_entries <= 0:
            raise ValueError("max_entries deve ser positivo.")

        self._ttl_s = float(ttl_s)
        self._max_entries = int(max_entries)
        self._clock: Callable[[], float] = clock or time.monotonic
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, tuple[float, AssistantAnswer]] = OrderedDict()

    @staticmethod
    def normalize_question(question: str) -> str:
        """Normaliza caixa e espaços redundantes preservando exatamente os tokens clínicos."""
        return " ".join(question.strip().lower().split())

    def build_key(
        self,
        *,
        question: str,
        model_id: str,
        corpus_version: str,
        prompt_version: str,
    ) -> str:
        """Constrói chave determinística SHA-256 (64 hex chars) a partir dos 4 eixos de cache."""
        normalized = self.normalize_question(question)
        raw = f"{model_id}\x1f{corpus_version}\x1f{prompt_version}\x1f{normalized}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def set(
        self,
        *,
        question: str,
        model_id: str,
        corpus_version: str,
        prompt_version: str,
        answer: AssistantAnswer,
        patient_code: str | None = None,
    ) -> bool:
        """
        Armazena `answer` somente para perguntas gerais sem `patient_code` nem dados de paciente.
        Retorna `True` se armazenado, `False` se recusado por política de privacidade.
        """
        if patient_code or answer.patient_data_used or PATIENT_CODE_PATTERN.search(question):
            return False

        key = self.build_key(
            question=question,
            model_id=model_id,
            corpus_version=corpus_version,
            prompt_version=prompt_version,
        )
        now = self._clock()

        with self._lock:
            self._entries[key] = (now, answer)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
        return True

    def get(
        self,
        *,
        question: str,
        model_id: str,
        corpus_version: str,
        prompt_version: str,
        patient_code: str | None = None,
    ) -> AssistantAnswer | None:
        """
        Retorna a resposta exata se ainda dentro do TTL; retorna `None` imediatamente se
        `patient_code` estiver presente ou se houver miss/expiração.
        """
        if patient_code or PATIENT_CODE_PATTERN.search(question):
            return None

        key = self.build_key(
            question=question,
            model_id=model_id,
            corpus_version=corpus_version,
            prompt_version=prompt_version,
        )
        now = self._clock()

        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            stored_at, answer = entry
            if (now - stored_at) > self._ttl_s:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return answer

    def clear(self) -> None:
        """Limpa todas as entradas do cache."""
        with self._lock:
            self._entries.clear()
