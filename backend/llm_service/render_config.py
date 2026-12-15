"""
==================================================================================================
MÓDULO: llm_service/render_config.py — Gerador do preset do router do `llama-server` (F3, 3.10)
==================================================================================================
Objetivo:
    Ler o registro de modelos (`backend/weights/llm/registry/*.json`, schema em
    `app/assistant/llm/registry.py`) e gerar o arquivo INI de `llama-server --models-preset`:
    uma seção `healthai-med-<candidate_id>` por finalista fine-tuned selecionável, apontando para
    o GGUF imutável montado em `/models` (volume somente leitura do bucket `healthai-llm-models`).

Regras:
    - Entram só `kind == "finetuned"` com `selectable == true`. Não finalistas (`reference`),
      candidatos de API (Gemini) e finalistas não selecionáveis ficam de fora.
    - Cada seção fixa `ctx-size` (padrão 4096), `threads` (= vCPUs do serviço), `parallel 1` e
      `cache-ram` (teto do cache de prompts, 512 MiB, para o serviço não passar dos 4 GiB).
      Sem `ctx-size` o router usaria o contexto do modelo (128k no Llama 3.2) e estouraria os
      4 GiB (ADR-002 Adendo 1). Nenhuma chave de descarga por ociosidade é emitida
      (`--sleep-idle-seconds` fica no padrão desligado): o modelo permanece carregado enquanto a
      instância existir, e a troca descarrega o anterior (`--models-max 1`).
    - Registro vazio, GGUF ausente, nome de GGUF inconsistente com o `gguf_sha256` ou objeto fora
      da raiz do bucket levantam `RenderConfigError` com mensagem acionável.
    - Funções puras (sem rede, sem relógio): a saída é determinística (seções por `candidate_id`).
    - Biblioteca padrão apenas: roda no CI sem instalar o backend inteiro e não importa `app.*`.

Uso (a partir de `backend/`):
    python -m llm_service.render_config --registry-dir weights/llm/registry --out llm_service/models.ini
==================================================================================================
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Sequence

# Nome da seção do preset = campo `model` das requisições = `serving_ref` do registro (F3 3.9).
SERVING_NAME_PREFIX: Final[str] = "healthai-med-"
# Ponto de montagem do volume do Cloud Storage dentro do container (somente leitura).
DEFAULT_MODELS_DIR: Final[str] = "/models"
DEFAULT_BUCKET: Final[str] = "healthai-llm-models"
# Contexto fixo por modelo: com o prompt de sistema + RAG k=3 + `max_tokens` do registro cabe folgado
# e mantém o maior finalista abaixo dos 4 GiB do serviço (medido na F0, ADR-002 Adendo 1).
DEFAULT_CTX_SIZE: Final[int] = 4096
# vCPUs do `healthai-llm` (`--cpu 4` no deploy-llm.yml).
DEFAULT_THREADS: Final[int] = 4
# Um slot por modelo: `--concurrency 4` do Cloud Run enfileira no servidor em vez de dar 429.
DEFAULT_PARALLEL: Final[int] = 1
# Teto do cache de prompts em RAM (`--cache-ram`, MiB). O padrão do llama.cpp é 8192 MiB, acima dos
# 4 GiB do serviço: perguntas longas e diferentes em sequência poderiam estourar a memória (Audit 13).
DEFAULT_CACHE_RAM_MIB: Final[int] = 512
SHA256_PREFIX_LENGTH: Final[int] = 8
GCS_URI_PREFIX: Final[str] = "gs://"
FINALIST_KIND: Final[str] = "finetuned"
LLAMA_CPP_PROVIDER: Final[str] = "llama_cpp"
PRESET_FORMAT_VERSION: Final[int] = 1
# Valores aceitos por `--load-mode` na versão fixada do llama.cpp (conferido com `--help` do b12464).
VALID_LOAD_MODES: Final[frozenset[str]] = frozenset(
    {"auto", "none", "mmap", "mlock", "mmap+mlock", "dio"}
)
GGUF_NAME_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}\.gguf$")
EXIT_OK: Final[int] = 0
EXIT_ERROR: Final[int] = 2


class RenderConfigError(ValueError):
    """Erro de configuração do preset (registro vazio, GGUF ausente ou inconsistente)."""


@dataclass(frozen=True)
class PresetSettings:
    """Parâmetros fixos aplicados a toda seção do preset (agrupados para não passar 6 argumentos)."""

    ctx_size: int = DEFAULT_CTX_SIZE
    threads: int = DEFAULT_THREADS
    parallel: int = DEFAULT_PARALLEL
    cache_ram_mib: int = DEFAULT_CACHE_RAM_MIB
    models_dir: str = DEFAULT_MODELS_DIR
    bucket: str = DEFAULT_BUCKET
    # `None` mantém o padrão do llama.cpp (auto = mmap); o R8 mede `none` contra o padrão.
    load_mode: str | None = None

    def validate(self) -> None:
        """Rejeita valores que gerariam um preset inválido ou um serviço sem limites."""
        if min(self.ctx_size, self.threads, self.parallel, self.cache_ram_mib) <= 0:
            raise RenderConfigError("ctx-size, threads, parallel e cache-ram devem ser inteiros positivos")
        if self.load_mode is not None and self.load_mode not in VALID_LOAD_MODES:
            raise RenderConfigError(
                f"load-mode inválido: {self.load_mode!r}; use um de {sorted(VALID_LOAD_MODES)}"
            )
        if not self.models_dir.startswith("/") or not self.bucket.strip():
            raise RenderConfigError("models_dir deve ser absoluto e bucket não pode ser vazio")


@dataclass(frozen=True)
class PresetModel:
    """Um finalista publicado: nome de serving (campo `model`) e o GGUF imutável que ele carrega."""

    candidate_id: str
    serving_name: str
    gguf_file: str
    llama_cpp_version: str | None


@dataclass(frozen=True)
class RenderResult:
    """Preset renderizado, finalistas incluídos e avisos não bloqueantes."""

    preset_text: str
    models: tuple[PresetModel, ...]
    warnings: tuple[str, ...]


# --------------------------------------------------------------------------------------------
# Leitura do registro
# --------------------------------------------------------------------------------------------
def load_registry_entries(registry_dir: str | Path) -> list[dict[str, Any]]:
    """Lê todos os `*.json` do registro como dicionários (ordem de nome de arquivo)."""
    directory = Path(registry_dir)
    if not directory.is_dir():
        raise RenderConfigError(f"Diretório do registro não existe: {directory}")
    entries: list[dict[str, Any]] = []
    for json_path in sorted(directory.glob("*.json")):
        try:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise RenderConfigError(f"JSON inválido no registro: {json_path.name}: {error}") from error
        if not isinstance(payload, dict):
            raise RenderConfigError(f"Entrada do registro não é um objeto JSON: {json_path.name}")
        entries.append(payload)
    return entries


def is_published_finalist(entry: dict[str, Any]) -> bool:
    """Finalista publicável = fine-tuned e selecionável (referências e APIs nunca entram)."""
    return entry.get("kind") == FINALIST_KIND and entry.get("selectable") is True


# --------------------------------------------------------------------------------------------
# Resolução do GGUF imutável
# --------------------------------------------------------------------------------------------
def _gguf_name_from_uri(uri: str, candidate_id: str, bucket: str) -> str:
    """Extrai o nome do objeto de `gs://<bucket>/<nome>.gguf`, exigindo o bucket e a raiz dele."""
    if not uri.startswith(GCS_URI_PREFIX):
        raise RenderConfigError(f"{candidate_id}: artifacts.gguf_uri deve começar com gs:// ({uri!r})")
    uri_bucket, _, object_name = uri[len(GCS_URI_PREFIX):].partition("/")
    if uri_bucket != bucket:
        raise RenderConfigError(
            f"{candidate_id}: GGUF está em gs://{uri_bucket}, mas o volume monta gs://{bucket}"
        )
    if "/" in object_name:
        raise RenderConfigError(
            f"{candidate_id}: GGUF fora da raiz do bucket não aparece em /models ({object_name!r})"
        )
    return object_name


def _gguf_name_from_fields(entry: dict[str, Any], candidate_id: str) -> str:
    """Deriva `<candidate_id>-<version>-<sha8>.gguf` (mesma regra de `build_immutable_gguf_name`)."""
    version = entry.get("version")
    gguf_sha256 = entry.get("gguf_sha256")
    if not version or not gguf_sha256:
        raise RenderConfigError(
            f"{candidate_id}: finalista sem GGUF; faltam artifacts.gguf_uri ou version + gguf_sha256"
        )
    return f"{candidate_id}-{version}-{str(gguf_sha256)[:SHA256_PREFIX_LENGTH]}.gguf"


def resolve_gguf_filename(entry: dict[str, Any], bucket: str = DEFAULT_BUCKET) -> str:
    """Devolve o nome imutável do GGUF do finalista, validado contra o `gguf_sha256` do registro."""
    candidate_id = str(entry.get("candidate_id", "<sem candidate_id>"))
    artifacts = entry.get("artifacts") or {}
    uri = artifacts.get("gguf_uri") if isinstance(artifacts, dict) else None
    name = _gguf_name_from_uri(str(uri), candidate_id, bucket) if uri else _gguf_name_from_fields(entry, candidate_id)
    if not GGUF_NAME_PATTERN.match(name):
        raise RenderConfigError(f"{candidate_id}: nome de GGUF inválido: {name!r}")
    gguf_sha256 = entry.get("gguf_sha256")
    expected_suffix = f"-{str(gguf_sha256)[:SHA256_PREFIX_LENGTH]}.gguf" if gguf_sha256 else None
    if expected_suffix and not name.endswith(expected_suffix):
        raise RenderConfigError(
            f"{candidate_id}: o nome {name!r} não termina com o sha8 do gguf_sha256 ({expected_suffix})"
        )
    return name


def _build_model(entry: dict[str, Any], settings: PresetSettings) -> PresetModel:
    """Converte uma entrada de finalista em `PresetModel`, validando provider e `serving_ref`."""
    candidate_id = str(entry.get("candidate_id", "")).strip()
    if not candidate_id:
        raise RenderConfigError("Entrada do registro sem candidate_id")
    if entry.get("provider") != LLAMA_CPP_PROVIDER:
        raise RenderConfigError(f"{candidate_id}: finalista fine-tuned deve ter provider=llama_cpp")
    serving_name = f"{SERVING_NAME_PREFIX}{candidate_id}"
    serving_ref = entry.get("serving_ref")
    if serving_ref != serving_name:
        # O backend envia `serving_ref` no campo `model`; divergir daria "model not found" em produção.
        raise RenderConfigError(
            f"{candidate_id}: serving_ref {serving_ref!r} difere do nome do preset {serving_name!r}"
        )
    return PresetModel(
        candidate_id=candidate_id,
        serving_name=serving_name,
        gguf_file=resolve_gguf_filename(entry, settings.bucket),
        llama_cpp_version=entry.get("llama_cpp_version"),
    )


def build_preset_models(entries: Sequence[dict[str, Any]], settings: PresetSettings) -> list[PresetModel]:
    """Seleciona e resolve os finalistas publicáveis; falha se não houver nenhum."""
    models = [_build_model(entry, settings) for entry in entries if is_published_finalist(entry)]
    if not models:
        raise RenderConfigError(
            "Nenhum finalista (kind=finetuned, selectable=true) no registro; "
            "o serviço healthai-llm não tem o que publicar"
        )
    ids = [model.candidate_id for model in models]
    duplicated = sorted({candidate_id for candidate_id in ids if ids.count(candidate_id) > 1})
    if duplicated:
        raise RenderConfigError(f"candidate_id repetido no registro: {duplicated}")
    return sorted(models, key=lambda model: model.candidate_id)


# --------------------------------------------------------------------------------------------
# Renderização do INI
# --------------------------------------------------------------------------------------------
def _render_section(model: PresetModel, settings: PresetSettings) -> list[str]:
    """Linhas INI de um modelo: caminho do GGUF, contexto fixo, threads e slot único."""
    lines = [
        f"[{model.serving_name}]",
        f"model = {settings.models_dir.rstrip('/')}/{model.gguf_file}",
        f"ctx-size = {settings.ctx_size}",
        f"threads = {settings.threads}",
        f"parallel = {settings.parallel}",
        f"cache-ram = {settings.cache_ram_mib}",
    ]
    if settings.load_mode is not None:
        lines.append(f"load-mode = {settings.load_mode}")
    return lines


def render_preset(models: Sequence[PresetModel], settings: PresetSettings) -> str:
    """Gera o texto INI do `--models-preset` (determinístico; sem relógio nem caminho local)."""
    settings.validate()
    lines = [
        "; Preset do router do llama-server (healthai-llm). GERADO por llm_service/render_config.py",
        "; a partir de weights/llm/registry/*.json; nao editar a mao. Um modelo por finalista.",
        "; Sem chave de descarga por ociosidade: o router descarrega o modelo so na troca (--models-max 1).",
        f"version = {PRESET_FORMAT_VERSION}",
    ]
    for model in models:
        lines.append("")
        lines.extend(_render_section(model, settings))
    return "\n".join(lines) + "\n"


def collect_version_warnings(models: Sequence[PresetModel], expected_llama_cpp_version: str | None) -> list[str]:
    """Avisa (sem bloquear) quando o GGUF foi convertido com outra versão do llama.cpp."""
    if not expected_llama_cpp_version:
        return []
    return [
        f"{model.candidate_id}: GGUF registrado com llama.cpp {model.llama_cpp_version!r}, "
        f"servidor fixado em {expected_llama_cpp_version!r}"
        for model in models
        if model.llama_cpp_version != expected_llama_cpp_version
    ]


def render_from_registry(
    registry_dir: str | Path,
    settings: PresetSettings,
    expected_llama_cpp_version: str | None = None,
) -> RenderResult:
    """Pipeline completo: lê o registro, escolhe os finalistas e renderiza o preset."""
    settings.validate()
    entries = load_registry_entries(registry_dir)
    models = build_preset_models(entries, settings)
    return RenderResult(
        preset_text=render_preset(models, settings),
        models=tuple(models),
        warnings=tuple(collect_version_warnings(models, expected_llama_cpp_version)),
    )


# --------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------
def build_arg_parser() -> argparse.ArgumentParser:
    """Define a CLI `python -m llm_service.render_config`."""
    parser = argparse.ArgumentParser(description="Gera o preset INI do router do llama-server (healthai-llm).")
    parser.add_argument("--registry-dir", required=True, help="Pasta com os JSON do registro de modelos")
    parser.add_argument("--out", required=True, help="Arquivo INI de saída (ex.: llm_service/models.ini)")
    parser.add_argument("--ctx-size", type=int, default=DEFAULT_CTX_SIZE)
    parser.add_argument("--threads", type=int, default=DEFAULT_THREADS, help="vCPUs do serviço")
    parser.add_argument("--parallel", type=int, default=DEFAULT_PARALLEL)
    parser.add_argument("--cache-ram-mib", type=int, default=DEFAULT_CACHE_RAM_MIB)
    parser.add_argument("--models-dir", default=DEFAULT_MODELS_DIR)
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--load-mode", default=None, help="Opcional: auto|none|mmap|mlock|mmap+mlock|dio")
    parser.add_argument("--expect-llama-cpp-version", default=None, help="Tag fixada no Dockerfile (ex.: b12464)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Executa a CLI; devolve 0 em sucesso e 2 em erro de configuração (mensagem em stderr)."""
    args = build_arg_parser().parse_args(argv)
    settings = PresetSettings(
        ctx_size=args.ctx_size,
        threads=args.threads,
        parallel=args.parallel,
        cache_ram_mib=args.cache_ram_mib,
        models_dir=args.models_dir,
        bucket=args.bucket,
        load_mode=args.load_mode,
    )
    try:
        result = render_from_registry(args.registry_dir, settings, args.expect_llama_cpp_version)
    except RenderConfigError as error:
        print(f"ERRO: {error}", file=sys.stderr)
        return EXIT_ERROR
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(result.preset_text, encoding="utf-8", newline="\n")
    for warning in result.warnings:
        print(f"AVISO: {warning}", file=sys.stderr)
    for model in result.models:
        print(f"{model.serving_name} -> {settings.models_dir.rstrip('/')}/{model.gguf_file}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
