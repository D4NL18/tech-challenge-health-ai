"""
==================================================================================================
TESTES: llm_service/render_config.py + contratos estáticos do Dockerfile e do deploy-llm.yml (F3 3.10)
==================================================================================================
Sem rede, sem Docker, sem GPU. O registro de teste é gravado com o `ModelRegistry` real, então o
gerador do preset é conferido contra o schema de `app/assistant/llm/registry.py` (se o schema mudar
de nome de campo, estes testes quebram antes do deploy).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from llm_service import render_config
from llm_service.render_config import PresetSettings, RenderConfigError

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = BACKEND_DIR.parent
DOCKERFILE_PATH = BACKEND_DIR / "llm_service" / "Dockerfile"
WORKFLOW_PATH = REPO_DIR / ".github" / "workflows" / "deploy-llm.yml"

SHA_A = "a" * 64
SHA_B = "b1" * 32
BUCKET = "healthai-llm-models"


def _finetuned_payload(
    candidate_id: str,
    *,
    sha: str = SHA_A,
    version: str = "v1.0.0",
    selectable: bool = True,
    with_uri: bool = True,
) -> dict[str, Any]:
    """Payload válido de um finalista fine-tuned (mesmo formato de `register_candidates`)."""
    payload: dict[str, Any] = {
        "candidate_id": candidate_id,
        "display_name": f"{candidate_id} FT",
        "kind": "finetuned",
        "base_model": "meta-llama/Llama-3.2-1B-Instruct",
        "provider": "llama_cpp",
        "serving_ref": f"healthai-med-{candidate_id}",
        "selectable": selectable,
        "version": version,
        "hf_revision": "abcdef1234567890",
        "gguf_sha256": sha,
        "dataset_sha256": "c" * 64,
        "llama_cpp_version": "b12464",
        "chat_template_sha256": "d" * 64,
        "system_prompt_sha256": "e" * 64,
        "artifacts": {},
    }
    if with_uri:
        payload["artifacts"] = {"gguf_uri": f"gs://{BUCKET}/{candidate_id}-{version}-{sha[:8]}.gguf"}
    return payload


def _reference_payload(candidate_id: str = "qwen3-0.6b") -> dict[str, Any]:
    """Não finalista da triagem: registrado, mas nunca publicado."""
    return {
        "candidate_id": candidate_id,
        "display_name": f"{candidate_id} (triagem)",
        "kind": "reference",
        "base_model": "Qwen/Qwen3-0.6B",
        "provider": "llama_cpp",
        "serving_ref": f"reference-{candidate_id}",
        "selectable": False,
        "role": "non_finalist_triage",
    }


def _api_payload() -> dict[str, Any]:
    """Candidato Gemini: servido pela API, nunca pelo healthai-llm."""
    return {
        "candidate_id": "gemini-4-hydrogen-pgv",
        "display_name": "Gemini 4 Hydrogen",
        "kind": "api",
        "base_model": "gemini-4-hydrogen",
        "provider": "gemini",
        "serving_ref": "gemini-4-hydrogen",
        "selectable": True,
        "role": "fallback_and_candidate",
        "pinned_model_id": "gemini-4-hydrogen",
    }


def _write_registry(registry_dir: Path, payloads: list[dict[str, Any]]) -> Path:
    """Grava os candidatos com o `ModelRegistry` real (valida o schema de verdade)."""
    from app.assistant.llm.registry import ModelCandidate, ModelRegistry

    registry = ModelRegistry(registry_dir)
    registry_dir.mkdir(parents=True, exist_ok=True)
    for payload in payloads:
        registry.upsert(ModelCandidate.model_validate(payload))
    return registry_dir


def _sections(preset_text: str) -> dict[str, dict[str, str]]:
    """Parser mínimo do INI do preset (chaves `a = b` por seção `[nome]`)."""
    sections: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None
    for raw_line in preset_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith((";", "#")):
            continue
        header = re.fullmatch(r"\[(.+)\]", line)
        if header:
            current = sections.setdefault(header.group(1), {})
            continue
        key, _, value = line.partition("=")
        if current is not None:
            current[key.strip()] = value.strip()
    return sections


@pytest.fixture()
def registry_dir(tmp_path: Path) -> Path:
    """Registro com 2 finalistas + 1 finalista não selecionável + 1 referência + Gemini."""
    return _write_registry(
        tmp_path / "registry",
        [
            _finetuned_payload("llama32-1b"),
            _finetuned_payload("qwen25-15b", sha=SHA_B, version="v2.1.0"),
            _finetuned_payload("gemma2-2b", selectable=False),
            _reference_payload(),
            _api_payload(),
        ],
    )


# --------------------------------------------------------------------------------------------
# Quem entra no preset
# --------------------------------------------------------------------------------------------
def test_only_selectable_finetuned_finalists_become_sections(registry_dir: Path) -> None:
    """Só `kind=finetuned` + `selectable`; referência, API e não selecionável ficam de fora."""
    result = render_config.render_from_registry(registry_dir, PresetSettings())

    sections = _sections(result.preset_text)
    assert sorted(sections) == ["healthai-med-llama32-1b", "healthai-med-qwen25-15b"]
    assert [model.candidate_id for model in result.models] == ["llama32-1b", "qwen25-15b"]
    assert "gemini" not in result.preset_text
    assert "gemma2-2b" not in result.preset_text
    assert "qwen3-0.6b" not in result.preset_text


def test_section_points_to_immutable_gguf_with_fixed_limits(registry_dir: Path) -> None:
    """Cada seção aponta para /models/<nome imutável> e fixa ctx-size, threads e parallel."""
    preset = render_config.render_from_registry(registry_dir, PresetSettings()).preset_text

    section = _sections(preset)["healthai-med-llama32-1b"]
    assert section["model"] == f"/models/llama32-1b-v1.0.0-{SHA_A[:8]}.gguf"
    assert section["ctx-size"] == "4096"
    assert section["threads"] == "4"
    assert section["parallel"] == "1"
    assert section["cache-ram"] == "512"
    other = _sections(preset)["healthai-med-qwen25-15b"]
    assert other["model"] == f"/models/qwen25-15b-v2.1.0-{SHA_B[:8]}.gguf"


def test_preset_never_enables_idle_unload(registry_dir: Path) -> None:
    """Sem descarga por ociosidade: nenhuma chave de sleep/idle/unload no preset."""
    preset = render_config.render_from_registry(registry_dir, PresetSettings()).preset_text

    assert not re.search(r"sleep|idle|unload|ttl", preset, flags=re.IGNORECASE)
    assert preset.startswith("; ")
    assert "\nversion = 1\n" in preset


def test_settings_are_overridable_and_load_mode_is_optional(registry_dir: Path) -> None:
    """`ctx-size`, `threads` e `load-mode` vêm das configurações; `load-mode` só aparece se pedido."""
    default_preset = render_config.render_from_registry(registry_dir, PresetSettings()).preset_text
    tuned = PresetSettings(ctx_size=2048, threads=2, load_mode="none")
    tuned_preset = render_config.render_from_registry(registry_dir, tuned).preset_text

    assert "load-mode" not in default_preset
    section = _sections(tuned_preset)["healthai-med-llama32-1b"]
    assert (section["ctx-size"], section["threads"], section["load-mode"]) == ("2048", "2", "none")


def test_rendering_is_deterministic(registry_dir: Path) -> None:
    """Mesma entrada, mesmo texto (sem relógio nem caminho local): o CI pode comparar hashes."""
    first = render_config.render_from_registry(registry_dir, PresetSettings()).preset_text
    second = render_config.render_from_registry(registry_dir, PresetSettings()).preset_text

    assert first == second
    assert first.endswith("\n") and "\r" not in first


def test_gguf_name_is_derived_from_version_and_hash_when_uri_is_missing(tmp_path: Path) -> None:
    """Sem `artifacts.gguf_uri`, o nome sai de `<id>-<version>-<sha8>.gguf` (regra do export)."""
    directory = _write_registry(tmp_path / "registry", [_finetuned_payload("llama32-1b", with_uri=False)])

    preset = render_config.render_from_registry(directory, PresetSettings()).preset_text

    assert f"model = /models/llama32-1b-v1.0.0-{SHA_A[:8]}.gguf" in preset


# --------------------------------------------------------------------------------------------
# Erros claros
# --------------------------------------------------------------------------------------------
def test_empty_registry_is_an_error(tmp_path: Path) -> None:
    """Registro sem nenhum JSON: não há o que publicar."""
    empty = tmp_path / "registry"
    empty.mkdir()

    with pytest.raises(RenderConfigError, match="Nenhum finalista"):
        render_config.render_from_registry(empty, PresetSettings())


def test_missing_registry_directory_is_an_error(tmp_path: Path) -> None:
    """Pasta inexistente também falha com mensagem acionável (não gera preset vazio)."""
    with pytest.raises(RenderConfigError, match="não existe"):
        render_config.render_from_registry(tmp_path / "nao-existe", PresetSettings())


def test_registry_without_finalists_is_an_error(tmp_path: Path) -> None:
    """Só referências e Gemini: nenhuma seção seria gerada, então o deploy é barrado."""
    directory = _write_registry(tmp_path / "registry", [_reference_payload(), _api_payload()])

    with pytest.raises(RenderConfigError, match="Nenhum finalista"):
        render_config.render_from_registry(directory, PresetSettings())


def test_finalist_without_gguf_is_an_error(tmp_path: Path) -> None:
    """Finalista sem `gguf_uri` e sem hash/versão para derivar o nome: erro citando o candidato."""
    payload = _finetuned_payload("llama32-1b", with_uri=False)
    payload["gguf_sha256"] = None
    directory = _write_registry(tmp_path / "registry", [payload])

    with pytest.raises(RenderConfigError, match="llama32-1b: finalista sem GGUF"):
        render_config.render_from_registry(directory, PresetSettings())


def test_gguf_name_must_match_registered_hash(tmp_path: Path) -> None:
    """Nome do objeto com sha8 diferente do `gguf_sha256` indica registro velho: barra o deploy."""
    payload = _finetuned_payload("llama32-1b")
    payload["artifacts"] = {"gguf_uri": f"gs://{BUCKET}/llama32-1b-v1.0.0-deadbeef.gguf"}
    directory = _write_registry(tmp_path / "registry", [payload])

    with pytest.raises(RenderConfigError, match="sha8"):
        render_config.render_from_registry(directory, PresetSettings())


@pytest.mark.parametrize(
    ("uri", "message"),
    [
        (f"gs://outro-bucket/llama32-1b-v1.0.0-{SHA_A[:8]}.gguf", "monta gs://healthai-llm-models"),
        (f"gs://{BUCKET}/sub/llama32-1b-v1.0.0-{SHA_A[:8]}.gguf", "fora da raiz"),
        (f"https://exemplo.test/llama32-1b-v1.0.0-{SHA_A[:8]}.gguf", "gs://"),
    ],
)
def test_gguf_uri_must_live_at_the_root_of_the_mounted_bucket(tmp_path: Path, uri: str, message: str) -> None:
    """O volume monta só o bucket dos modelos, na raiz: qualquer outro destino não apareceria em /models."""
    payload = _finetuned_payload("llama32-1b")
    payload["artifacts"] = {"gguf_uri": uri}
    directory = _write_registry(tmp_path / "registry", [payload])

    with pytest.raises(RenderConfigError, match=re.escape(message)):
        render_config.render_from_registry(directory, PresetSettings())


def test_serving_ref_must_match_preset_name(tmp_path: Path) -> None:
    """O backend envia `serving_ref` no campo `model`; divergir do nome da seção daria 404 em produção."""
    payload = _finetuned_payload("llama32-1b")
    payload["serving_ref"] = "healthai-med-outro-nome"
    directory = _write_registry(tmp_path / "registry", [payload])

    with pytest.raises(RenderConfigError, match="serving_ref"):
        render_config.render_from_registry(directory, PresetSettings())


def test_corrupt_registry_file_is_reported_by_name(tmp_path: Path) -> None:
    """JSON quebrado cita o arquivo, em vez de um traceback do `json`."""
    directory = tmp_path / "registry"
    directory.mkdir()
    (directory / "quebrado.json").write_text("{nao e json", encoding="utf-8")

    with pytest.raises(RenderConfigError, match="quebrado.json"):
        render_config.render_from_registry(directory, PresetSettings())


@pytest.mark.parametrize(
    "settings",
    [
        PresetSettings(ctx_size=0),
        PresetSettings(threads=-1),
        PresetSettings(parallel=0),
        PresetSettings(cache_ram_mib=0),
        PresetSettings(load_mode="inventado"),
        PresetSettings(models_dir="models"),
    ],
)
def test_invalid_settings_are_rejected(registry_dir: Path, settings: PresetSettings) -> None:
    """Limites inválidos jamais viram um preset (ctx-size 0 = contexto do modelo = estouro de memória)."""
    with pytest.raises(RenderConfigError):
        render_config.render_from_registry(registry_dir, settings)


def test_llama_cpp_version_mismatch_is_a_warning_not_an_error(registry_dir: Path) -> None:
    """GGUF convertido com outro llama.cpp gera aviso (o job mostra), mas não impede o deploy."""
    result = render_config.render_from_registry(
        registry_dir, PresetSettings(), expected_llama_cpp_version="b99999"
    )
    matching = render_config.render_from_registry(
        registry_dir, PresetSettings(), expected_llama_cpp_version="b12464"
    )

    assert len(result.warnings) == 2
    assert "b99999" in result.warnings[0]
    assert matching.warnings == ()


# --------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------
def test_cli_writes_preset_and_lists_models(registry_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`python -m llm_service.render_config --registry-dir ... --out ...` grava o INI e imprime o mapa."""
    out_path = tmp_path / "saida" / "models.ini"

    exit_code = render_config.main(["--registry-dir", str(registry_dir), "--out", str(out_path)])

    assert exit_code == 0
    assert "[healthai-med-llama32-1b]" in out_path.read_text(encoding="utf-8")
    stdout = capsys.readouterr().out
    assert f"healthai-med-llama32-1b -> /models/llama32-1b-v1.0.0-{SHA_A[:8]}.gguf" in stdout


def test_cli_returns_error_code_and_writes_nothing_on_empty_registry(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Falha de configuração: código 2, mensagem em stderr e nenhum arquivo parcial."""
    empty = tmp_path / "registry"
    empty.mkdir()
    out_path = tmp_path / "models.ini"

    exit_code = render_config.main(["--registry-dir", str(empty), "--out", str(out_path)])

    assert exit_code == 2
    assert "ERRO:" in capsys.readouterr().err
    assert not out_path.exists()


def test_cli_warns_on_llama_cpp_mismatch(registry_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """O aviso de versão vai para stderr e o preset é gerado mesmo assim."""
    out_path = tmp_path / "models.ini"

    exit_code = render_config.main(
        ["--registry-dir", str(registry_dir), "--out", str(out_path), "--expect-llama-cpp-version", "b1"]
    )

    assert exit_code == 0 and out_path.exists()
    assert "AVISO:" in capsys.readouterr().err


def test_render_config_is_standalone_stdlib() -> None:
    """O gerador roda no CI sem o backend inteiro: não pode importar `app.*` nem libs de terceiros."""
    source = (BACKEND_DIR / "llm_service" / "render_config.py").read_text(encoding="utf-8")

    imports = re.findall(r"^(?:from|import)\s+(\w+)", source, flags=re.MULTILINE)
    assert "app" not in imports
    assert set(imports) <= {
        "__future__", "argparse", "json", "re", "sys", "dataclasses", "pathlib", "typing",
    }


# --------------------------------------------------------------------------------------------
# Funções puras do smoke (o smoke em si só roda contra o serviço publicado)
# --------------------------------------------------------------------------------------------
def test_smoke_helpers_detect_portuguese_and_compute_resources() -> None:
    """Heurística de pt-BR, ordem de troca entre finalistas e conta de vCPU-s do plano de custos."""
    from tests.finetuning import test_llm_service_smoke as smoke

    assert smoke.looks_like_portuguese("O rastreio para BI-RADS 3 é feito com acompanhamento de seis meses.")
    assert not smoke.looks_like_portuguese("The recommended follow-up is a short interval imaging with the radiologist.")
    assert smoke.switch_sequence(["a", "b", "c"]) == ["a", "b", "c", "a"]
    assert smoke.switch_sequence(["a"]) == ["a"]
    # Plano de custos: resposta de 30 s em 4 vCPU / 4 GiB = 120 vCPU-s e 120 GiB-s.
    assert smoke.estimate_resource_seconds(30.0, 4.0, 4.0) == {"vcpu_s": 120.0, "gib_s": 120.0}
    payload = smoke.chat_payload("healthai-med-x", 64, stream=True)
    assert payload["stream"] is True and payload["max_tokens"] == 64 and payload["temperature"] == 0


# --------------------------------------------------------------------------------------------
# Contratos estáticos do Dockerfile (Audit 17 e regras do plano)
# --------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def dockerfile_text() -> str:
    """Conteúdo do Dockerfile do healthai-llm."""
    return DOCKERFILE_PATH.read_text(encoding="utf-8")


def test_dockerfile_pins_llama_cpp_version_and_commit(dockerfile_text: str) -> None:
    """A versão do llama.cpp é fixa por ARG (tag + commit completo), sem `latest`/`master`."""
    ref = re.search(r"^ARG LLAMA_CPP_REF=(b\d+)$", dockerfile_text, flags=re.MULTILINE)
    commit = re.search(r"^ARG LLAMA_CPP_COMMIT=([0-9a-f]{40})$", dockerfile_text, flags=re.MULTILINE)

    assert ref and commit
    assert "git rev-parse HEAD" in dockerfile_text
    assert not re.search(r"--branch\s+(master|main)\b|:server\b|:latest\b", dockerfile_text)


def test_dockerfile_builds_portable_cpu_binary(dockerfile_text: str) -> None:
    """Sem `-march=native`; variantes de CPU escolhidas em tempo de execução."""
    assert "-DGGML_NATIVE=OFF" in dockerfile_text
    assert "-DGGML_CPU_ALL_VARIANTS=ON" in dockerfile_text
    assert "-DGGML_BACKEND_DL=ON" in dockerfile_text
    code_lines = [line for line in dockerfile_text.splitlines() if not line.lstrip().startswith("#")]
    assert not any("march=native" in line or "GGML_NATIVE=ON" in line for line in code_lines)


def test_dockerfile_is_multistage_non_root_and_free_of_weights_and_training(dockerfile_text: str) -> None:
    """Multi-stage, USER não-root e nenhuma cópia de pesos, treino ou datasets."""
    copy_lines = [line for line in dockerfile_text.splitlines() if line.startswith("COPY")]

    assert dockerfile_text.count("\nFROM ") >= 2
    assert re.search(r"^USER healthai$", dockerfile_text, flags=re.MULTILINE)
    assert all(
        not re.search(r"finetuning|datasets?|requirements-training|\.gguf|weights|training_scripts", line)
        for line in copy_lines
    )
    assert {line.split()[-2] for line in copy_lines if "--from=build" not in line} == {
        "entrypoint.sh", "models.ini",
    }


def test_entrypoint_uses_port_router_mode_and_single_loaded_model() -> None:
    """Porta por $PORT, preset do router, um modelo em memória e sem interface web."""
    script = (BACKEND_DIR / "llm_service" / "entrypoint.sh").read_text(encoding="utf-8")

    assert '--port "${PORT}"' in script and 'PORT="${PORT:-8080}"' in script
    assert "--models-preset /app/models.ini" in script
    assert "--models-max 1" in script
    assert "--no-ui" in script
    assert "sleep-idle" not in script
    assert "\r" not in script


def test_dockerignore_of_the_service_context_is_an_allowlist() -> None:
    """O contexto de build do serviço só admite entrypoint.sh e models.ini."""
    lines = [
        line.strip()
        for line in (BACKEND_DIR / "llm_service" / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]

    assert lines == ["*", "!entrypoint.sh", "!models.ini"]


@pytest.mark.parametrize("ignore_name", [".dockerignore", ".gcloudignore"])
def test_backend_ignore_files_exclude_training_and_heavy_llm_artifacts(ignore_name: str) -> None:
    """Imagem do backend sem treino, datasets de fine-tuning nem artefatos pesados de `weights/llm`."""
    lines = {
        line.strip()
        for line in (BACKEND_DIR / ignore_name).read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }

    required = {
        "finetuning/", "data/finetuning/", "requirements-training.txt", "*.gguf", "*.safetensors",
        "weights/llm/hpo/", "weights/llm/hpo_smoke/", "weights/llm/triage/", "weights/llm/logs/",
        "weights/llm/run_*.json", "llm_service/",
    }
    assert required <= lines
    # `weights/` inteiro NÃO pode ser excluído: o backend serve os modelos clássicos de lá.
    assert "weights/" not in lines and "weights" not in lines


# --------------------------------------------------------------------------------------------
# Contratos estáticos do workflow deploy-llm.yml
# --------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def workflow() -> dict[Any, Any]:
    """Workflow carregado com PyYAML (a chave `on` vira `True` no YAML 1.1)."""
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))


def test_workflow_triggers_and_paths(workflow: dict[Any, Any]) -> None:
    """workflow_dispatch + push em llm_service/** e no registro; sem segredos em texto."""
    triggers = workflow.get("on", workflow.get(True))

    assert "workflow_dispatch" in triggers
    push_paths = triggers["push"]["paths"]
    assert "backend/llm_service/**" in push_paths
    assert "backend/weights/llm/registry/**" in push_paths
    assert triggers["push"]["branches"] == ["master"]


def test_workflow_deploy_requires_test_job_and_master(workflow: dict[Any, Any]) -> None:
    """O deploy depende do job `test` (e da imagem verificada) e só roda na master, fora de PR."""
    jobs = workflow["jobs"]
    deploy = jobs["deploy"]

    assert "test" in jobs and "image" in jobs
    assert {"test", "image"} <= set(deploy["needs"])
    assert "refs/heads/master" in deploy["if"] and "pull_request" in deploy["if"]


def test_workflow_deploy_command_matches_the_plan() -> None:
    """Flags de produção do `gcloud run deploy healthai-llm` (plano F3 3.10, ADR-002, FinOps)."""
    text = WORKFLOW_PATH.read_text(encoding="utf-8")

    for expected in (
        "gcloud run deploy healthai-llm",
        "--cpu 4",
        "--memory 4Gi",
        "--concurrency 4",
        "--min-instances 0",
        "--max-instances 1",
        "--no-allow-unauthenticated",
        "--execution-environment gen2",
        "--region us-central1",
        "--timeout 300",
        "--cpu-throttling",
        "MODELS_BUCKET: healthai-llm-models",
        "bucket=${MODELS_BUCKET}",
        "readonly=true",
        "mount-path=/models",
        "roles/run.invoker",
        "google-github-actions/auth@v2",
        "secrets.GCP_CREDENTIALS",
    ):
        assert expected in text, f"faltou no deploy-llm.yml: {expected}"
    assert "--allow-unauthenticated" not in text.replace("--no-allow-unauthenticated", "")
    assert "--min-instances 1" not in text and "--no-cpu-throttling" not in text
    # `allUsers` aparece só na verificação que BARRA acesso público, nunca como `--member` de um binding.
    assert "--member allUsers" not in text and "--member \"allUsers" not in text


def test_workflow_image_job_checks_for_forbidden_content(workflow: dict[Any, Any]) -> None:
    """Teste de CI da imagem: `docker run ... find` sem finetuning/, datasets nem *.gguf."""
    steps_text = json.dumps(workflow["jobs"]["image"])

    assert "docker run" in steps_text and "find" in steps_text
    for forbidden in ("finetuning", "datasets", "*.gguf", "*.safetensors", "requirements-training.txt"):
        assert forbidden in steps_text
