"""
==================================================================================================
MÓDULO: app/assistant/llm/skew_check.py — Verificação de Skew de Prompt e Chat Template (F7)
==================================================================================================
Objetivo:
    Detectar divergência entre os hashes SHA-256 registrados no `ModelCandidate` fine-tuned
    (`system_prompt_sha256`, `chat_template_sha256`) e os hashes esperados no runtime local,
    evitando degradação silenciosa de qualidade por train/serving skew.
==================================================================================================
"""

from __future__ import annotations

from dataclasses import dataclass

from app.assistant.schemas.llm import ModelCandidate


@dataclass(frozen=True, slots=True)
class SkewCheckResult:
    """Resultado imutável da verificação de train/serving skew para um candidato."""

    ok: bool
    mismatched_fields: tuple[str, ...] = ()
    reason: str = ""


def check_candidate_skew(
    candidate: ModelCandidate,
    *,
    expected_system_prompt_sha256: str | None = None,
    expected_chat_template_sha256: str | None = None,
) -> SkewCheckResult:
    """
    Compara os hashes de `system_prompt` e `chat_template` do candidato contra os esperados.
    Candidatos `api` externos não possuem `chat_template` local e não são sinalizados por skew.
    """
    if candidate.kind == "api":
        return SkewCheckResult(ok=True, mismatched_fields=(), reason="")

    mismatches: list[str] = []

    if (
        expected_system_prompt_sha256 is not None
        and candidate.system_prompt_sha256 != expected_system_prompt_sha256
    ):
        mismatches.append("system_prompt_sha256")

    if (
        expected_chat_template_sha256 is not None
        and candidate.chat_template_sha256 != expected_chat_template_sha256
    ):
        mismatches.append("chat_template_sha256")

    if mismatches:
        joined = ", ".join(mismatches)
        return SkewCheckResult(
            ok=False,
            mismatched_fields=tuple(mismatches),
            reason=f"Divergência de hash detectada para {candidate.candidate_id}: {joined}.",
        )

    return SkewCheckResult(ok=True, mismatched_fields=(), reason="")
