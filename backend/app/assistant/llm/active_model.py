"""
==================================================================================================
MÓDULO: app/assistant/llm/active_model.py — Store e Resolução Fail-Safe do Modelo Ativo (F7)
==================================================================================================
Objetivo:
    Persistir em JSON local a escolha explícita do administrador (`ActiveModelStore`) e resolver
    o candidato ativo (`ActiveModelResolver`) seguindo ordem determinística fail-safe:
      1. Escolha explícita salva no `ActiveModelStore` (pode ser inclusive Hydrogen);
      2. Melhor candidato `finetuned` que seja `is_eligible=True` e `is_recommended=True`;
      3. `default_candidate` configurado (proibindo qualquer referência a Gemini/Hydrogen/Neon);
      4. Caso contrário, `AssistantUnavailableError` (`AST-021`) — nunca promove API externa
         silenciosamente.
==================================================================================================
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Final

from app.assistant.errors import AssistantUnavailableError
from app.assistant.schemas.llm import ModelCandidate

_FORBIDDEN_DEFAULT_TOKENS: Final[tuple[str, ...]] = ("gemini", "hydrogen", "neon")


def _is_forbidden_default(candidate_id: str) -> bool:
    """True se o identificador remeter a provedor externo proibido como padrão silencioso."""
    lowered = candidate_id.strip().lower()
    return any(token in lowered for token in _FORBIDDEN_DEFAULT_TOKENS)


class ActiveModelStore:
    """Persistência simples e atômica em JSON local da escolha de modelo ativo."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        """Caminho do arquivo JSON de persistência."""
        return self._path

    def get(self) -> str | None:
        """Retorna o `candidate_id` salvo em disco ou `None` se o arquivo não existir."""
        with self._lock:
            if not self._path.is_file():
                return None
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return None
            if not isinstance(raw, dict):
                return None
            candidate_id = raw.get("candidate_id")
            if not isinstance(candidate_id, str) or not candidate_id.strip():
                return None
            return candidate_id.strip()

    def set(self, candidate_id: str, *, actor_id: str = "system") -> None:
        """Grava `candidate_id` de forma atômica em JSON UTF-8, criando diretórios pais."""
        cleaned = candidate_id.strip()
        if not cleaned:
            raise ValueError("candidate_id não pode ser vazio.")

        payload = {
            "candidate_id": cleaned,
            "actor_id": actor_id,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                dir=str(self._path.parent),
                prefix=".active_model_",
                suffix=".tmp",
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, self._path)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise


class ActiveModelResolver:
    """Resolve o candidato ativo com cache curto (TTL) e bloqueio a promoção silenciosa de API."""

    def __init__(
        self,
        *,
        candidates: Sequence[ModelCandidate],
        store: ActiveModelStore,
        default_candidate: str | None = None,
        cache_ttl_s: float = 60.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if default_candidate is not None and _is_forbidden_default(default_candidate):
            raise ValueError(
                "default_candidate não pode referenciar modelos externos (gemini/hydrogen/neon)."
            )
        if cache_ttl_s < 0.0:
            raise ValueError("cache_ttl_s não pode ser negativo.")

        self._candidates: tuple[ModelCandidate, ...] = tuple(candidates)
        self._by_id: dict[str, ModelCandidate] = {c.candidate_id: c for c in self._candidates}
        self._store = store
        self._default_candidate = default_candidate
        self._cache_ttl_s = float(cache_ttl_s)
        self._clock: Callable[[], float] = clock or time.monotonic
        self._lock = threading.Lock()
        self._cached_candidate: ModelCandidate | None = None
        self._cached_at: float | None = None

    def invalidate_cache(self) -> None:
        """Limpa o cache em memória para forçar nova leitura na próxima resolução."""
        with self._lock:
            self._cached_candidate = None
            self._cached_at = None

    def resolve(self) -> ModelCandidate:
        """Retorna o `ModelCandidate` ativo seguindo Store -> recomendado local -> default local."""
        with self._lock:
            now = self._clock()
            if (
                self._cached_candidate is not None
                and self._cached_at is not None
                and (now - self._cached_at) < self._cache_ttl_s
            ):
                return self._cached_candidate

            resolved = self._resolve_uncached()
            self._cached_candidate = resolved
            self._cached_at = now
            return resolved

    def _resolve_uncached(self) -> ModelCandidate:
        # Passo 1: escolha explícita do administrador no store (inclusive Hydrogen).
        stored_id = self._store.get()
        if stored_id is not None and stored_id in self._by_id:
            return self._by_id[stored_id]

        # Passo 2: melhor candidato fine-tuned elegível e recomendado (nunca API externa).
        recommended_finetuned = [
            candidate
            for candidate in self._candidates
            if candidate.kind == "finetuned"
            and candidate.is_eligible
            and candidate.is_recommended
        ]
        if recommended_finetuned:
            return max(recommended_finetuned, key=lambda item: item.composite_score)

        # Passo 3: fallback para default_candidate local e elegível.
        if self._default_candidate is not None:
            default_item = self._by_id.get(self._default_candidate)
            if (
                default_item is not None
                and default_item.kind == "finetuned"
                and default_item.is_eligible
            ):
                return default_item

        # Passo 4: fail-safe — nunca promove modelo externo silenciosamente.
        raise AssistantUnavailableError()
