"""
==================================================================================================
MÓDULO: finetuning/synthetic/document_templates_generator.py — Geradores determinísticos por template
==================================================================================================
Objetivo:
    Gerar registros `CorpusRecord` sintéticos (laudo de mamografia, laudo de US pélvica, sugestão
    terapêutica e procedimento) a partir dos YAMLs em `templates/`, SEM LLM. Mesma seed => mesmos
    registros. Exporta também os modelos como markdown para `knowledge_base/internal_protocols/`.

Regras:
    - P-040: toda `receita_sugestao` carrega `P040_MARKER` no output (garantido pelo template).
    - PII fictícia (~`PII_RATE`) é plantada SOMENTE no `input`, para a F2 treinar anonimização;
      nunca no output clínico.
==================================================================================================
"""

from __future__ import annotations

import logging
import random
from pathlib import Path
from typing import Any, Final

import yaml

from finetuning.schemas import CorpusRecord, TaskType, make_record_id

logger = logging.getLogger(__name__)

TEMPLATES_DIR: Final[Path] = Path(__file__).parent / "templates"
PII_RATE: Final[float] = 0.10
BIRADS_CATEGORIES: Final[tuple[int, ...]] = (0, 1, 2, 3, 4, 5, 6)
ROTTERDAM_MIN_FOLLICLES: Final[int] = 20
ROTTERDAM_MIN_VOLUME_ML: Final[float] = 10.0
ALERT_LINE: Final[str] = (
    "Alerta (P-045): resultado crítico; registrar conduta e seguimento até a confirmação do médico."
)
PII_LABELS: Final[dict[str, str]] = {
    "nome_paciente": "Paciente", "cpf": "CPF", "telefone": "Telefone",
    "data_nascimento": "Data de nascimento", "email": "E-mail", "endereco": "Endereço",
}


def _load_yaml(file_name: str) -> dict[str, Any]:
    """Carrega um template YAML da pasta `templates/`."""
    with (TEMPLATES_DIR / file_name).open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def _plant_pii(rng: random.Random, plan: dict[str, Any]) -> str:
    """Monta cabeçalho de identificação fictícia (nome, CPF, telefone etc.) para o `input`."""
    pools = plan["pools"]
    lines = [f"{PII_LABELS[key]}: {rng.choice(pools[key])}" for key in plan["fields"]]
    return "\n".join(lines)


class _YamlTemplate:
    """Base: sorteia campos (rng semeado), monta input/output e planta PII ocasional no input."""

    template_file: str = ""

    def __init__(self) -> None:
        self.config = _load_yaml(self.template_file)

    def generate(self, n: int, seed: int) -> list[CorpusRecord]:
        """Gera `n` registros determinísticos para a `seed`."""
        rng = random.Random(seed)
        return [self._record(index, seed, rng) for index in range(n)]

    def _record(self, index: int, seed: int, rng: random.Random) -> CorpusRecord:
        """Um registro: instrução, input (com PII em ~10%), output do template."""
        clinical_input, output = self._compose(rng)
        instruction = rng.choice(self.config["instruction_variants"])
        plan = self.config["pii_plan"]
        if rng.random() < plan.get("rate", PII_RATE):
            clinical_input = f"{_plant_pii(rng, plan)}\n{clinical_input}"
        template_id = self.config["template_id"]
        return CorpusRecord(
            id=make_record_id(template_id, str(seed), str(index)),
            source=f"synthetic_{template_id}",
            task_type=TaskType(self.config["task_type"]),
            instruction=instruction,
            input=clinical_input,
            output=output,
            language=self.config["language"],
            license=self.config["license"],
        )

    def _pick_template(self, rng: random.Random) -> str:
        """Escolhe uma variante de output_template quando disponível."""
        variants = self.config.get("output_templates")
        if variants:
            return rng.choice(variants)
        return self.config["output_template"]

    def _compose(self, rng: random.Random) -> tuple[str, str]:
        """Devolve (input clínico, output); implementado por cada template."""
        raise NotImplementedError


class MammographyReportTemplate(_YamlTemplate):
    """Laudo de mamografia com BI-RADS 0-6 (alerta P-045 para categorias >= 4)."""

    template_file = "mammography_report.yaml"

    def _compose(self, rng: random.Random) -> tuple[str, str]:
        picked = {key: rng.choice(values) for key, values in self.config["fields"].items()}
        birads = rng.choice(BIRADS_CATEGORIES)
        details = self.config["birads"][birads]
        achados = rng.choice(details["achados"]) if "achados" in details else picked["achados"]
        template = self._pick_template(rng)
        output = template.format(
            birads=birads,
            achados=achados,
            descricao=details["descricao"],
            recomendacao=details["recomendacao"],
            **picked,
        ).rstrip()
        if birads >= self.config["alert_birads_gte"]:
            output = f"{output}\n{ALERT_LINE}"
        clinical_input = (
            f"Indicação: {picked['indicacao_clinica']}. "
            f"Achados informados ({picked['lateralidade']}, {picked['localizacao']}): {achados}. "
            f"Composição: {picked['composicao']}. "
            f"Axilas: {picked['linfonodos_axilares']}. "
            f"Comparação: {picked['comparacao_previa']}."
        )
        return clinical_input, output


class PelvicUltrasoundReportTemplate(_YamlTemplate):
    """Laudo de US pélvica com correlação aos critérios de Rotterdam (SOP)."""

    template_file = "pelvic_ultrasound_report.yaml"

    def _compose(self, rng: random.Random) -> tuple[str, str]:
        picked = {key: rng.choice(values) for key, values in self.config["fields"].items()}
        picked["correlacao_rotterdam"] = self._rotterdam_text(picked)
        template = self._pick_template(rng)
        output = template.format(**picked).rstrip()
        clinical_input = (
            f"Indicação: {picked['indicacao_clinica']}. "
            f"Abordagem {picked['via']}; útero {picked['utero']}; endométrio {picked['endometrio']}; "
            f"{picked['contagem_folicular']} folículos por ovário ({picked['distribuicao_folicular']}); "
            f"volume ovariano {picked['volume_ovariano_ml']} cm³; {picked['fundo_de_saco']}."
        )
        return clinical_input, output

    def _rotterdam_text(self, picked: dict[str, Any]) -> str:
        """Compara contagem/volume com o limiar de morfologia policística dos critérios de Rotterdam."""
        is_polycystic = (
            picked["contagem_folicular"] >= ROTTERDAM_MIN_FOLLICLES
            or picked["volume_ovariano_ml"] > ROTTERDAM_MIN_VOLUME_ML
        )
        regra = self.config["rotterdam"]["regra"]
        achado = "morfologia policística presente" if is_polycystic else "morfologia policística ausente"
        return f"critérios de Rotterdam: {achado} à ultrassonografia; regra: {regra}."


class PrescriptionSuggestionTemplate(_YamlTemplate):
    """Sugestão terapêutica educacional; o output sempre abre com `P040_MARKER` (P-040)."""

    template_file = "prescription_suggestion.yaml"

    def _compose(self, rng: random.Random) -> tuple[str, str]:
        scenario = rng.choice(self.config["cenarios"])
        contexto = rng.choice(self.config.get("contextos_clinicos", ["acompanhamento ambulatorial"]))
        template = self._pick_template(rng)
        output = template.format(
            p040_marker=self.config["p040_marker"],
            status_inicial=self.config["status_inicial"],
            contexto_clinico=contexto,
            **scenario,
        ).rstrip()
        return f"Quadro clínico ({contexto}): {scenario['quadro']}.", output


class ProcedureTemplate(_YamlTemplate):
    """Descrição educacional de procedimento (indicação, preparo, etapas, cuidados, alertas)."""

    template_file = "procedure.yaml"

    def _compose(self, rng: random.Random) -> tuple[str, str]:
        procedure = rng.choice(self.config["procedimentos"])
        contexto = rng.choice(self.config.get("contextos_execucao", ["ambiente ambulatorial"]))
        template = self._pick_template(rng)
        output = template.format(contexto_execucao=contexto, **procedure).rstrip()
        return f"Procedimento solicitado ({contexto}): {procedure['nome']}.", output


def _markdown_for_birads(config: dict[str, Any]) -> str:
    """Tabela BI-RADS em markdown."""
    rows = [
        f"- BI-RADS {cat}: {d['descricao']}. Recomendação: {d['recomendacao']}."
        for cat, d in config["birads"].items()
    ]
    return "# Protocolo interno: laudo de mamografia (BI-RADS)\n\n" + "\n".join(rows) + "\n"


def _markdown_for_rotterdam(config: dict[str, Any]) -> str:
    """Critérios de Rotterdam em markdown."""
    rot = config["rotterdam"]
    items = "\n".join(f"- {criterio}" for criterio in rot["criterios"])
    return f"# Protocolo interno: critérios de Rotterdam (SOP)\n\n{items}\n\nRegra: {rot['regra']}.\n"


def _markdown_for_procedures(config: dict[str, Any]) -> str:
    """Procedimentos em markdown."""
    blocks = [
        f"## {p['nome']}\n- Indicação: {p['indicacao']}\n- Preparo: {p['preparo']}\n"
        f"- Etapas: {p['etapas']}\n- Cuidados: {p['cuidados']}\n- Sinais de alerta: {p['sinais_alerta']}\n"
        for p in config["procedimentos"]
    ]
    return "# Protocolo interno: procedimentos\n\n" + "\n".join(blocks)


def _markdown_for_suggestions(config: dict[str, Any]) -> str:
    """Cenários de sugestão terapêutica em markdown, com o bloco P-040."""
    blocks = [
        f"## {c['quadro']}\n- Opções a avaliar: {c['classe_sugerida']}\n- Cuidados: {c['cuidados']}\n"
        for c in config["cenarios"]
    ]
    header = f"# Protocolo interno: sugestões terapêuticas\n\n{config['p040_marker']}\n\n"
    return header + "\n".join(blocks)


def export_internal_protocols(out_dir: Path) -> list[Path]:
    """Exporta os modelos como markdown (base do RAG interno, `knowledge_base/internal_protocols/`)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    exports = {
        "laudo_mamografia_birads.md": _markdown_for_birads(_load_yaml("mammography_report.yaml")),
        "criterios_rotterdam_sop.md": _markdown_for_rotterdam(_load_yaml("pelvic_ultrasound_report.yaml")),
        "procedimentos.md": _markdown_for_procedures(_load_yaml("procedure.yaml")),
        "sugestoes_terapeuticas.md": _markdown_for_suggestions(_load_yaml("prescription_suggestion.yaml")),
    }
    paths = []
    for name, content in exports.items():
        path = out_dir / name
        path.write_text(content, encoding="utf-8")
        paths.append(path)
    logger.info("Protocolos internos exportados: %d arquivos", len(paths))
    return paths
