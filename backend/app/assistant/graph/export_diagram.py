"""
==================================================================================================
MÓDULO: app/assistant/graph/export_diagram.py — Exportação do Diagrama Mermaid do Grafo (F8 8.7)
==================================================================================================
Objetivo:
    Gerar a representação Mermaid diretamente a partir do grafo LangGraph compilado, garantindo
    que a documentação técnica (E7) nunca divirja da topologia real em código (ADR-004).
==================================================================================================
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def export_mermaid(graph: Any) -> str:
    """
    Extrai o diagrama Mermaid do grafo compilado (`graph.get_graph().draw_mermaid()`)
    e normaliza quebras de linha e espaços nas extremidades.
    """
    raw = str(graph.get_graph().draw_mermaid())
    normalized_lines = [line.rstrip() for line in raw.replace("\r\n", "\n").replace("\r", "\n").splitlines()]
    normalized = "\n".join(normalized_lines).strip()
    return f"{normalized}\n" if normalized else ""


def write_diagram(graph: Any, output_path: Path | str) -> Path:
    """
    Exporta o diagrama Mermaid do grafo para `output_path` (`.mmd`), criando diretórios pais
    quando necessário, e retorna o `Path` gravado.
    """
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    diagram = export_mermaid(graph)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(diagram)
    return target
