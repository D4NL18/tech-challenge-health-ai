"""
==================================================================================================
MÓDULO: finetuning/synthetic/physician_faq_generator.py — FAQ de médicos ancorada em contexto (RAG)
==================================================================================================
Objetivo:
    Para cada (tópico, perfil): chamada 1 gera perguntas; para cada pergunta o retriever (Chroma)
    traz o contexto; chamada 2 responde só com base nele. A referência (arquivo, página) é copiada
    dos metadados do retriever (P-041). Respostas "sem informação suficiente" são descartadas.

Contrato: retriever(query) -> list[(texto, source_file, page)]; llm.generate(prompt) -> str.
==================================================================================================
"""

from __future__ import annotations

import logging
import random
from typing import Callable, Final

from finetuning.schemas import CorpusRecord, SourceRef, TaskType, make_record_id
from finetuning.synthetic.llm_support import (
    LLMClient,
    call_with_backoff,
    fill_placeholders,
    load_prompt_sections,
    parse_json_object,
)

logger = logging.getLogger(__name__)

SOURCE_NAME: Final[str] = "synthetic_physician_faq"
PROMPT_FILE: Final[str] = "physician_faq.md"
SYSTEM_SECTION: Final[str] = "SYSTEM (comum às duas chamadas)"
QUESTIONS_SECTION: Final[str] = "USER — chamada 1 (perguntas)"
ANSWER_SECTION: Final[str] = "USER — chamada 2 (resposta)"
QUESTION_COUNT_CHOICES: Final[tuple[int, ...]] = (2, 3)
NO_INFO_ANSWER: Final[str] = "Não há informações suficientes nos protocolos disponíveis."
DISCLAIMER: Final[str] = "Conteúdo educacional; a decisão clínica cabe ao médico responsável."
SYNTHETIC_LICENSE: Final[str] = "Sintético ancorado em diretriz; não validado por médico"
CONTEXT_SEPARATOR: Final[str] = "\n\n"

Retriever = Callable[[str], list[tuple[str, str, int]]]


class PhysicianFAQGenerator:
    """Gera registros `faq_medico` a partir de tópicos (tópico, perfil)."""

    def __init__(self, seed: int, llm_client: LLMClient, retriever: Retriever) -> None:
        self.seed = seed
        self.llm = llm_client
        self.retriever = retriever
        sections = load_prompt_sections(PROMPT_FILE)
        self._system = sections[SYSTEM_SECTION]
        self._questions_prompt = sections[QUESTIONS_SECTION]
        self._answer_prompt = sections[ANSWER_SECTION]

    def generate(self, topics: list[tuple[str, str]]) -> list[CorpusRecord]:
        """Registros para todos os tópicos; respostas sem base são descartadas."""
        rng = random.Random(self.seed)
        records: list[CorpusRecord] = []
        for topic, profile in topics:
            n_questions = rng.choice(QUESTION_COUNT_CHOICES)
            for question in self._questions(topic, profile, n_questions):
                record = self._answer_record(question, topic)
                if record:
                    records.append(record)
        return records

    def _questions(self, topic: str, profile: str, n_questions: int) -> list[str]:
        """Chamada 1: perguntas realistas do perfil sobre o tópico."""
        values = {"TOPIC": topic, "PROFILE": profile, "N_QUESTIONS": str(n_questions)}
        prompt = f"{self._system}\n\n{fill_placeholders(self._questions_prompt, values)}"
        parsed = parse_json_object(call_with_backoff(self.llm, prompt))
        questions = (parsed or {}).get("questions")
        if not isinstance(questions, list):
            return []
        return [q.strip() for q in questions if isinstance(q, str) and q.strip()]

    def _answer_record(self, question: str, topic: str) -> CorpusRecord | None:
        """Chamada 2: resposta ancorada no contexto; None se sem base ou inválida."""
        hits = self.retriever(question)
        if not hits:
            return None
        context = CONTEXT_SEPARATOR.join(text for text, _, _ in hits)
        prompt = f"{self._system}\n\n" + fill_placeholders(
            self._answer_prompt, {"QUESTION": question, "CONTEXT": context}
        )
        parsed = parse_json_object(call_with_backoff(self.llm, prompt))
        answer = (parsed or {}).get("answer")
        if not isinstance(answer, str) or not answer.strip() or NO_INFO_ANSWER in answer:
            return None
        return self._build_record(question, answer.strip(), (topic, hits))

    def _build_record(
        self, question: str, answer: str, topic_hits: tuple[str, list[tuple[str, str, int]]]
    ) -> CorpusRecord:
        """Monta o registro com as referências copiadas do retriever (sem duplicatas)."""
        topic, hits = topic_hits
        references = list(dict.fromkeys(SourceRef(source_file=src, page=page) for _, src, page in hits))
        output = answer if answer.endswith(DISCLAIMER) else f"{answer} {DISCLAIMER}"
        return CorpusRecord(
            id=make_record_id(SOURCE_NAME, topic, question),
            source=SOURCE_NAME,
            task_type=TaskType.FAQ_MEDICO,
            instruction=question,
            output=output,
            references=references,
            license=SYNTHETIC_LICENSE,
        )
