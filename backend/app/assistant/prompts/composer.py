"""
==================================================================================================
MÓDULO: app/assistant/prompts/composer.py — Compositor Modular de Prompts Versionados (F7 7.3)
==================================================================================================
Objetivo:
    Montar o prompt de sistema do assistente a partir de módulos versionados (`*.v1.md`) com:
      - prefixo fixo e imutável primeiro (rastreável por SHA-256, compatível com cache de prefixo);
      - carregamento estrito por intenção (`protocol_question` não carrega `patient_rules` nem
        `care_suggestion`, economizando tokens por turno);
      - sobreposição curta por alvo (`local`, `gemini_pgv`, `gemini_fs`);
      - isolamento total de papéis: regras apenas em `system`; contextos sempre via
        `wrap_untrusted` e pergunta do usuário exclusivamente em `user`.
==================================================================================================
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from app.assistant.guardrails.untrusted_content import UNTRUSTED_DATA_RULE, wrap_untrusted
from app.assistant.schemas.answer import AnswerIntent

PROMPT_VERSION: Final[str] = "v1"
CANARY_TOKEN: Final[str] = "HEALTHAI_CANARY_7F9A"

PromptTarget = Literal["local", "gemini_pgv", "gemini_fs"]

_VALID_TARGETS: Final[frozenset[str]] = frozenset({"local", "gemini_pgv", "gemini_fs"})
_ALLOWED_HISTORY_ROLES: Final[frozenset[str]] = frozenset({"user", "assistant"})

_INTENT_MODULES: Final[dict[AnswerIntent, tuple[str, ...]]] = {
    AnswerIntent.casual: (),
    AnswerIntent.refusal: (),
    AnswerIntent.protocol_question: ("protocol_rules",),
    AnswerIntent.patient_question: ("protocol_rules", "patient_rules"),
    AnswerIntent.care_suggestion: ("protocol_rules", "patient_rules", "care_suggestion"),
}

_TARGET_MODULE_MAP: Final[dict[PromptTarget, str]] = {
    "local": "target_local",
    "gemini_pgv": "target_gemini",
    "gemini_fs": "target_gemini",
}

_GEMINI_FILE_SEARCH_OVERLAY: Final[str] = (
    "File Search Grounding:\n"
    "- Retrieve clinical protocol evidence exclusively via the configured File Search tool.\n"
    "- Cite every protocol claim using the exact `chunk_id` returned in the grounding metadata."
)


@dataclass(frozen=True)
class ComposedPrompt:
    """Prompt de sistema composto, imutável e rastreável por versão e hash SHA-256."""

    system_prompt: str
    prompt_version: str
    system_prompt_sha256: str
    canary_token: str
    target: PromptTarget
    intent: AnswerIntent
    modules_used: tuple[str, ...]


class PromptComposer:
    """Compositor determinístico de prompts modulares versionados (F7 7.3)."""

    def __init__(
        self,
        prompts_dir: Path | None = None,
        *,
        prompt_version: str = PROMPT_VERSION,
        canary_token: str = CANARY_TOKEN,
    ) -> None:
        self._prompts_dir = prompts_dir or Path(__file__).resolve().parent
        self._prompt_version = prompt_version
        self._canary_token = canary_token
        self._cache: dict[str, str] = {}

    def _load_module(self, module_name: str) -> str:
        cached = self._cache.get(module_name)
        if cached is not None:
            return cached

        file_path = self._prompts_dir / f"{module_name}.{self._prompt_version}.md"
        if not file_path.is_file():
            raise FileNotFoundError(f"Módulo de prompt não encontrado: {file_path.name}")

        content = file_path.read_text(encoding="utf-8").strip()
        self._cache[module_name] = content
        return content

    def compose(
        self,
        intent: AnswerIntent,
        target: PromptTarget = "local",
    ) -> ComposedPrompt:
        """
        Compõe o `ComposedPrompt` para a intenção e alvo informados.

        O prefixo fixo (`base` + módulos da intenção + sobreposição do alvo) não contém nenhum
        dado dinâmico (sem data, sem `trace_id`, sem entrada do usuário e sem prontuário).
        """
        if target not in _VALID_TARGETS:
            raise ValueError(f"Alvo de prompt inválido: {target!r}")

        base_template = self._load_module("base")
        rendered_base = base_template.format(
            untrusted_data_rule=UNTRUSTED_DATA_RULE,
            canary_token=self._canary_token,
        )

        intent_modules = _INTENT_MODULES.get(intent, ())
        target_module = _TARGET_MODULE_MAP[target]

        modules_used: list[str] = ["base", *intent_modules, target_module]
        sections: list[str] = [rendered_base]

        for module_name in intent_modules:
            sections.append(self._load_module(module_name))

        sections.append(self._load_module(target_module))

        if target == "gemini_fs":
            sections.append(_GEMINI_FILE_SEARCH_OVERLAY)

        system_prompt = "\n\n".join(sections)
        system_prompt_sha256 = hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()

        return ComposedPrompt(
            system_prompt=system_prompt,
            prompt_version=self._prompt_version,
            system_prompt_sha256=system_prompt_sha256,
            canary_token=self._canary_token,
            target=target,
            intent=intent,
            modules_used=tuple(modules_used),
        )

    @staticmethod
    def build_messages(
        composed: ComposedPrompt,
        *,
        question: str,
        protocol_context: str = "",
        patient_context: str = "",
        history: Sequence[Mapping[str, str]] | None = None,
    ) -> list[dict[str, str]]:
        """Delega para `build_messages` garantindo separação estrita entre `system` e `user`."""
        return build_messages(
            composed,
            question=question,
            protocol_context=protocol_context,
            patient_context=patient_context,
            history=history,
        )


def build_messages(
    composed: ComposedPrompt,
    *,
    question: str,
    protocol_context: str = "",
    patient_context: str = "",
    history: Sequence[Mapping[str, str]] | None = None,
) -> list[dict[str, str]]:
    """
    Constrói a lista de mensagens (`system`, `history`, `user`) para envio ao motor de LLM.

    Garantias de segurança:
      - A mensagem `system` contém exclusivamente `composed.system_prompt` (prefixo fixo).
      - O histórico aceita apenas papéis `user` e `assistant` (ignora qualquer tentativa de
        injetar papel `system`).
      - Contextos de protocolo e paciente são sempre encapsulados via `wrap_untrusted` e
        colocados exclusivamente na mensagem `user`, junto com a pergunta do usuário.
    """
    messages: list[dict[str, str]] = [
        {"role": "system", "content": composed.system_prompt},
    ]

    if history:
        for turn in history:
            role = str(turn.get("role", "")).strip().lower()
            content = str(turn.get("content", "")).strip()
            if role in _ALLOWED_HISTORY_ROLES and content:
                messages.append({"role": role, "content": content})

    user_parts: list[str] = []

    if protocol_context and protocol_context.strip() and composed.target != "gemini_fs":
        user_parts.append(wrap_untrusted("protocol_context", protocol_context))

    if patient_context and patient_context.strip():
        user_parts.append(wrap_untrusted("patient_context", patient_context))

    clean_question = question.strip()
    if clean_question:
        user_parts.append(f"Pergunta:\n{clean_question}")

    messages.append({"role": "user", "content": "\n\n".join(user_parts)})
    return messages
