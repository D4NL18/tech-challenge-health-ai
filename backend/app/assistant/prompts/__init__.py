"""Prompts modulares versionados e compositor do Assistente Médico (F7 7.3)."""

from app.assistant.prompts.composer import (
    CANARY_TOKEN,
    PROMPT_VERSION,
    ComposedPrompt,
    PromptComposer,
    PromptTarget,
    build_messages,
)

__all__ = [
    "CANARY_TOKEN",
    "PROMPT_VERSION",
    "ComposedPrompt",
    "PromptComposer",
    "PromptTarget",
    "build_messages",
]
