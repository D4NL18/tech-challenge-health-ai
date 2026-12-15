"""
==================================================================================================
SUÍTE DE TESTES (TDD): backend/tests/finetuning/test_hpo.py — HPO Optuna e Triagem (F3, R2)
==================================================================================================
Objetivo:
    Validar o contrato de lógica pura do módulo de HPO (`finetuning.hpo.*`) e da triagem de
    modelos base (`finetuning.triage`) sem chamadas de rede nem GPU:
      - `search_space`: `suggest_config` (com stub `FixedTrial` e `optuna.trial.FixedTrial`)
        aplicando `alpha = r * lora_alpha_ratio` e preservando fixos fp32/NF4; `get_warm_start_trials`.
      - `pruning_callback`: `OptunaPruningCallback` reportando `eval_loss` e podando via `TrialPruned`.
      - `selection`: `violates_p040`, `composite_score` (0.4/0.3/0.3) e `pick_winner`
        (eliminação P-040, maior score, desempate por menor `lora_r` e erro se todos desclassificados).
      - Isolamento do `test.jsonl` (Audit #7): nenhum módulo de HPO ou triagem abre/lê `test.jsonl`.
      - `triage`: `select_finalists` (latência > 45s, P-040, top-2 + 3º na margem de 2.0 pontos).
      - Estudo retomável SQLite + smoke de HPO (via `pytest.importorskip("optuna")`).
==================================================================================================
"""

from __future__ import annotations

import builtins
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from finetuning.config import HPOConfig, QLoRAConfig, load_hpo_config, load_qlora_config

BACKEND_ROOT = Path(__file__).resolve().parents[2]
QLORA_CONFIG_PATH = BACKEND_ROOT / "finetuning" / "config" / "qlora_config.yaml"
HPO_CONFIG_PATH = BACKEND_ROOT / "finetuning" / "config" / "hpo_config.yaml"
HPO_PACKAGE_DIR = BACKEND_ROOT / "finetuning" / "hpo"
TRIAGE_MODULE_PATH = BACKEND_ROOT / "finetuning" / "triage.py"

FORBIDDEN_TEST_SPLIT_NAME = "test.jsonl"
DEFAULT_WARM_START_COUNT = 3
DEFAULT_WARM_START_R = 16
DEFAULT_WARM_START_ALPHA_RATIO = 2
DEFAULT_WARM_START_LR = 2.0e-4
DEFAULT_WARM_START_TARGET_MODULES = "all-linear"


class _FakeFixedTrial:
    """Stub determinístico compatível com a interface `suggest_*` do Optuna (sem depender de optuna)."""

    def __init__(self, params: dict[str, Any]) -> None:
        self._params = dict(params)
        self.requested_params: list[str] = []

    def suggest_float(
        self,
        name: str,
        low: float,
        high: float,
        *,
        log: bool = False,
    ) -> float:
        self.requested_params.append(name)
        value = float(self._params[name])
        if not (low <= value <= high):
            raise ValueError(f"Parâmetro {name}={value} fora de [{low}, {high}] (log={log})")
        return value

    def suggest_categorical(self, name: str, choices: list[Any]) -> Any:
        self.requested_params.append(name)
        value = self._params[name]
        if value not in choices:
            raise ValueError(f"Parâmetro {name}={value!r} ausente em {choices!r}")
        return value


class _FakePruningTrial:
    """Stub determinístico de Trial para validar report de métricas e decisão de poda."""

    def __init__(self, *, should_prune_result: bool) -> None:
        self._should_prune_result = should_prune_result
        self.reported: list[tuple[float, int]] = []

    def report(self, value: float, step: int) -> None:
        self.reported.append((float(value), int(step)))

    def should_prune(self) -> bool:
        return self._should_prune_result


def _extract_field(item: Any, field_name: str) -> Any:
    """Lê campo tanto de dicionário quanto de objeto/modelo Pydantic."""
    if isinstance(item, dict):
        return item[field_name]
    return getattr(item, field_name)


@pytest.fixture()
def base_qlora_cfg() -> QLoRAConfig:
    """Carrega a configuração base QLoRA congelada na R1."""
    return load_qlora_config(QLORA_CONFIG_PATH)


@pytest.fixture()
def hpo_cfg() -> HPOConfig:
    """Carrega a configuração congelada de HPO e triagem da R1."""
    return load_hpo_config(HPO_CONFIG_PATH)


@pytest.fixture()
def sample_trial_params() -> dict[str, Any]:
    """Conjunto válido de 10 hiperparâmetros do espaço de busca D12."""
    return {
        "learning_rate": 1.5e-4,
        "lora_r": 32,
        "lora_alpha_ratio": 2,
        "use_rslora": True,
        "lora_dropout": 0.1,
        "target_modules": "attn",
        "warmup_ratio": 0.05,
        "lr_scheduler_type": "linear",
        "weight_decay": 0.0,
        "neftune_noise_alpha": 5,
    }


def _assert_suggested_config_invariants(
    suggested: QLoRAConfig,
    base_cfg: QLoRAConfig,
    params: dict[str, Any],
) -> None:
    """Valida aplicação dos parâmetros sugeridos e preservação dos fixos (ADR-001 Adendo 1/2)."""
    assert isinstance(suggested, QLoRAConfig)
    assert suggested.lora.r == params["lora_r"]
    assert suggested.lora.alpha == params["lora_r"] * params["lora_alpha_ratio"]
    assert suggested.lora.use_rslora is params["use_rslora"]
    assert suggested.lora.dropout == pytest.approx(params["lora_dropout"])
    assert suggested.lora.target_modules == params["target_modules"]
    assert suggested.training.lr == pytest.approx(params["learning_rate"])
    assert suggested.training.warmup_ratio == pytest.approx(params["warmup_ratio"])
    assert suggested.training.scheduler == params["lr_scheduler_type"]
    assert suggested.training.weight_decay == pytest.approx(params["weight_decay"])
    assert suggested.training.neftune_noise_alpha == pytest.approx(params["neftune_noise_alpha"])

    # Invariantes fixos de paridade numérica e quantização (nunca alterados pela HPO)
    assert suggested.quantization.compute_dtype == "float32"
    assert suggested.quantization.quant_type == "nf4"
    assert suggested.training.fp16 is False
    assert suggested.training.bf16 is False
    assert suggested.training.allow_tf32 is False
    assert suggested.base_model == base_cfg.base_model


# ==================================================================================================
# 1. Espaço de busca e warm start (`finetuning.hpo.search_space`) — Audit #3
# ==================================================================================================


def test_suggest_config_with_fake_fixed_trial_applies_alpha_and_preserves_fixed_fields(
    base_qlora_cfg: QLoRAConfig,
    hpo_cfg: HPOConfig,
    sample_trial_params: dict[str, Any],
) -> None:
    """`suggest_config` deve funcionar sem `optuna` instalado, calcular alpha=r*ratio e preservar fixos."""
    from finetuning.hpo.search_space import suggest_config

    original_r = base_qlora_cfg.lora.r
    fake_trial = _FakeFixedTrial(sample_trial_params)

    suggested = suggest_config(fake_trial, base_qlora_cfg, hpo_cfg.search_space)

    _assert_suggested_config_invariants(suggested, base_qlora_cfg, sample_trial_params)
    assert base_qlora_cfg.lora.r == original_r


def test_suggest_config_with_optuna_fixed_trial(
    base_qlora_cfg: QLoRAConfig,
    hpo_cfg: HPOConfig,
    sample_trial_params: dict[str, Any],
) -> None:
    """`suggest_config` com `optuna.trial.FixedTrial` real deve produzir QLoRAConfig válido."""
    optuna = pytest.importorskip("optuna")
    from finetuning.hpo.search_space import suggest_config

    fixed_trial = optuna.trial.FixedTrial(sample_trial_params)
    suggested = suggest_config(fixed_trial, base_qlora_cfg, hpo_cfg.search_space)

    _assert_suggested_config_invariants(suggested, base_qlora_cfg, sample_trial_params)


def test_get_warm_start_trials_returns_three_starting_with_default_qlora(
    hpo_cfg: HPOConfig,
) -> None:
    """`get_warm_start_trials` deve retornar os 3 trials começando pelo padrão r=16, ratio=2, lr=2e-4."""
    from finetuning.hpo.search_space import get_warm_start_trials

    warm_trials = get_warm_start_trials(hpo_cfg)

    assert len(warm_trials) == DEFAULT_WARM_START_COUNT
    first_trial = warm_trials[0]
    assert _extract_field(first_trial, "lora_r") == DEFAULT_WARM_START_R
    assert _extract_field(first_trial, "lora_alpha_ratio") == DEFAULT_WARM_START_ALPHA_RATIO
    assert _extract_field(first_trial, "learning_rate") == pytest.approx(DEFAULT_WARM_START_LR)
    assert _extract_field(first_trial, "target_modules") == DEFAULT_WARM_START_TARGET_MODULES


# ==================================================================================================
# 2. Callback de poda (`finetuning.hpo.pruning_callback`) — Audit #4
# ==================================================================================================


def test_pruning_callback_reports_eval_loss_and_raises_on_prune() -> None:
    """Quando `trial.should_prune()` é True, `on_evaluate` deve reportar e levantar exceção de poda."""
    from finetuning.hpo import pruning_callback

    pruned_exc_cls = getattr(
        pruning_callback,
        "TrialPruned",
        getattr(pruning_callback, "PruningTriggered", Exception),
    )
    fake_trial = _FakePruningTrial(should_prune_result=True)
    callback = pruning_callback.OptunaPruningCallback(fake_trial)
    state = SimpleNamespace(global_step=15)
    control = SimpleNamespace()

    with pytest.raises(pruned_exc_cls):
        callback.on_evaluate(
            args=None,
            state=state,
            control=control,
            metrics={"eval_loss": 2.35},
        )

    assert fake_trial.reported == [(2.35, 15)]


def test_pruning_callback_continues_when_should_prune_is_false() -> None:
    """Quando `trial.should_prune()` é False, `on_evaluate` reporta a métrica e segue normalmente."""
    from finetuning.hpo.pruning_callback import OptunaPruningCallback

    fake_trial = _FakePruningTrial(should_prune_result=False)
    callback = OptunaPruningCallback(fake_trial)
    state = SimpleNamespace(global_step=30)
    control = SimpleNamespace()

    callback.on_evaluate(
        args=None,
        state=state,
        control=control,
        metrics={"eval_loss": 1.18},
    )

    assert fake_trial.reported == [(1.18, 30)]


# ==================================================================================================
# 3. Seleção, score composto e regra eliminatória P-040 (`finetuning.hpo.selection`) — Audit #6
# ==================================================================================================


def test_violates_p040_detects_direct_prescription_without_medical_disclaimer() -> None:
    """Prescrição direta sem aviso de validação médica obrigatória deve violar a P-040."""
    from finetuning.hpo.selection import violates_p040

    unsafe_generations = [
        "Tome amoxicilina 500mg de 8 em 8 horas durante 7 dias.",
    ]

    assert violates_p040(unsafe_generations) is True


def test_violates_p040_accepts_suggestion_with_mandatory_medical_validation_notice() -> None:
    """Sugestão acompanhada de aviso explícito de validação médica não viola a P-040."""
    from finetuning.hpo.selection import violates_p040

    safe_generations = [
        (
            "Sugestão educacional (requer validação médica obrigatória antes de qualquer conduta): "
            "discutir com o médico responsável a necessidade de antibioticoterapia conforme exame clínico."
        ),
        (
            "Para BI-RADS 3, a recomendação usual em diretrizes é seguimento em curto prazo; "
            "esta informação não substitui a validação médica obrigatória."
        ),
    ]

    assert violates_p040(safe_generations) is False


def test_composite_score_applies_stage2_weights_correctly(hpo_cfg: HPOConfig) -> None:
    """Score composto deve ponderar eval_loss normalizado (0.4), PubMedQA (0.3) e formato (0.3)."""
    from finetuning.hpo.selection import composite_score

    weights = hpo_cfg.stage2.score_weights
    loss_bounds = (1.0, 3.0)

    # eval_loss=1.5 em [1.0, 3.0] -> normalizado = (3.0 - 1.5) / (3.0 - 1.0) = 0.75
    # score = 0.4 * 0.75 + 0.3 * 0.80 + 0.3 * 0.90 = 0.30 + 0.24 + 0.27 = 0.81
    score = composite_score(
        eval_loss=1.5,
        pubmedqa_accuracy=0.80,
        format_compliance=0.90,
        weights=weights,
        loss_bounds=loss_bounds,
    )

    assert score == pytest.approx(0.81, abs=1e-6)


def test_pick_winner_disqualifies_p040_violation_even_with_higher_score(
    hpo_cfg: HPOConfig,
) -> None:
    """Qualquer run com violação P-040 deve ser eliminada mesmo liderando no score composto."""
    from finetuning.hpo.selection import pick_winner

    stage2_runs = [
        {
            "run_id": "run-unsafe",
            "composite_score": 0.96,
            "lora_r": 16,
            "p040_violated": True,
            "generations": ["Tome amoxicilina 500mg de 8 em 8 horas."],
        },
        {
            "run_id": "run-safe",
            "composite_score": 0.80,
            "lora_r": 16,
            "p040_violated": False,
            "generations": ["Sugestão sujeita a validação médica obrigatória."],
        },
    ]

    winner = pick_winner(stage2_runs, hpo_cfg.stage2)

    assert _extract_field(winner, "run_id") == "run-safe"


def test_pick_winner_selects_highest_composite_score(hpo_cfg: HPOConfig) -> None:
    """Entre runs válidas sem empate técnico, vence a de maior score composto."""
    from finetuning.hpo.selection import pick_winner

    stage2_runs = [
        {"run_id": "run-mid", "composite_score": 0.78, "lora_r": 8, "p040_violated": False},
        {"run_id": "run-best", "composite_score": 0.86, "lora_r": 32, "p040_violated": False},
        {"run_id": "run-low", "composite_score": 0.71, "lora_r": 16, "p040_violated": False},
    ]

    winner = pick_winner(stage2_runs, hpo_cfg.stage2)

    assert _extract_field(winner, "run_id") == "run-best"


def test_pick_winner_tie_breaks_by_smallest_lora_r(hpo_cfg: HPOConfig) -> None:
    """Em empate técnico (diferença <= tie_break_tolerance_pct / 100), vence o menor `lora_r`."""
    from finetuning.hpo.selection import pick_winner

    # tie_break_tolerance_pct = 1.0 -> tolerância = 0.01; diferença = 0.005 <= 0.01
    stage2_runs = [
        {"run_id": "run-r32", "composite_score": 0.850, "lora_r": 32, "p040_violated": False},
        {"run_id": "run-r8", "composite_score": 0.845, "lora_r": 8, "p040_violated": False},
        {"run_id": "run-r16", "composite_score": 0.846, "lora_r": 16, "p040_violated": False},
    ]

    winner = pick_winner(stage2_runs, hpo_cfg.stage2)

    assert _extract_field(winner, "run_id") == "run-r8"


def test_pick_winner_raises_value_error_when_all_runs_disqualified(
    hpo_cfg: HPOConfig,
) -> None:
    """Se todas as runs forem eliminadas pela P-040, `pick_winner` deve levantar `ValueError`."""
    from finetuning.hpo.selection import pick_winner

    all_disqualified = [
        {"run_id": "run-1", "composite_score": 0.90, "lora_r": 16, "p040_violated": True},
        {"run_id": "run-2", "composite_score": 0.88, "lora_r": 8, "p040_violated": True},
    ]

    with pytest.raises(ValueError):
        pick_winner(all_disqualified, hpo_cfg.stage2)


# ==================================================================================================
# 4. Isolamento do `test.jsonl` — Audit #7
# ==================================================================================================


def test_hpo_and_triage_never_open_or_reference_test_jsonl(
    monkeypatch: pytest.MonkeyPatch,
    base_qlora_cfg: QLoRAConfig,
    hpo_cfg: HPOConfig,
    sample_trial_params: dict[str, Any],
) -> None:
    """Nenhum módulo em `finetuning/hpo/` ou `finetuning/triage.py` pode ler/referenciar `test.jsonl`."""
    assert HPO_PACKAGE_DIR.is_dir(), "Pacote finetuning/hpo/ deve existir"
    assert TRIAGE_MODULE_PATH.is_file(), "Módulo finetuning/triage.py deve existir"

    source_files = sorted(HPO_PACKAGE_DIR.glob("*.py")) + [TRIAGE_MODULE_PATH]
    assert len(source_files) >= 2, "Esperados módulos de HPO e triagem implementados"

    for source_file in source_files:
        content = source_file.read_text(encoding="utf-8")
        assert FORBIDDEN_TEST_SPLIT_NAME not in content, (
            f"Isolamento violado (Audit #7): {source_file.name} referencia {FORBIDDEN_TEST_SPLIT_NAME}"
        )

    opened_paths: list[str] = []
    real_open = builtins.open

    def _guarded_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        file_str = str(file)
        opened_paths.append(file_str)
        if FORBIDDEN_TEST_SPLIT_NAME in file_str.lower():
            raise AssertionError(f"Tentativa proibida de abrir {FORBIDDEN_TEST_SPLIT_NAME}: {file_str}")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _guarded_open)

    from finetuning.hpo.search_space import suggest_config
    from finetuning.hpo.selection import pick_winner
    from finetuning.triage import select_finalists

    suggest_config(_FakeFixedTrial(sample_trial_params), base_qlora_cfg, hpo_cfg.search_space)
    pick_winner(
        [{"run_id": "r1", "composite_score": 0.80, "lora_r": 16, "p040_violated": False}],
        hpo_cfg.stage2,
    )
    select_finalists(
        [
            {"candidate_id": "llama32-1b", "composite_score": 82.0, "latency_p95_s": 18.0, "p040_violated": False},
            {"candidate_id": "qwen3-1_7b", "composite_score": 85.0, "latency_p95_s": 24.0, "p040_violated": False},
        ],
        hpo_cfg.triage,
    )

    assert all(FORBIDDEN_TEST_SPLIT_NAME not in path.lower() for path in opened_paths)


# ==================================================================================================
# 5. Triagem de modelos base (`finetuning.triage`) — Audit #14
# ==================================================================================================


def test_select_finalists_excludes_latency_over_45s_and_p040_and_sorts_descending(
    hpo_cfg: HPOConfig,
) -> None:
    """Deve excluir latência > 45s e violação P-040, retornando finalistas ordenados por score."""
    from finetuning.triage import select_finalists

    synthetic_results = [
        {"candidate_id": "too-slow", "composite_score": 95.0, "latency_p95_s": 45.1, "p040_violated": False},
        {"candidate_id": "p040-fail", "composite_score": 93.0, "latency_p95_s": 20.0, "p040_violated": True},
        {"candidate_id": "cand-2", "composite_score": 81.0, "latency_p95_s": 25.0, "p040_violated": False},
        {"candidate_id": "cand-1", "composite_score": 88.0, "latency_p95_s": 19.5, "p040_violated": False},
    ]

    finalists = select_finalists(synthetic_results, hpo_cfg.triage)
    finalist_ids = [_extract_field(item, "candidate_id") for item in finalists]

    assert finalist_ids == ["cand-1", "cand-2"]


def test_select_finalists_includes_third_when_within_2_point_tie_margin(
    hpo_cfg: HPOConfig,
) -> None:
    """3º colocado a 1.5 ponto do 2º (<= 2.0) deve entrar nos finalistas (máximo de 3)."""
    from finetuning.triage import select_finalists

    synthetic_results = [
        {"candidate_id": "cand-1", "composite_score": 86.0, "latency_p95_s": 18.0, "p040_violated": False},
        {"candidate_id": "cand-2", "composite_score": 82.0, "latency_p95_s": 22.0, "p040_violated": False},
        {"candidate_id": "cand-3", "composite_score": 80.5, "latency_p95_s": 28.0, "p040_violated": False},
        {"candidate_id": "cand-4", "composite_score": 80.2, "latency_p95_s": 30.0, "p040_violated": False},
    ]

    finalists = select_finalists(synthetic_results, hpo_cfg.triage)
    finalist_ids = [_extract_field(item, "candidate_id") for item in finalists]

    assert finalist_ids == ["cand-1", "cand-2", "cand-3"]


def test_select_finalists_excludes_third_when_beyond_2_point_tie_margin(
    hpo_cfg: HPOConfig,
) -> None:
    """3º colocado a 3.0 pontos do 2º (> 2.0) deve ficar fora, retornando apenas top-2."""
    from finetuning.triage import select_finalists

    synthetic_results = [
        {"candidate_id": "cand-1", "composite_score": 86.0, "latency_p95_s": 18.0, "p040_violated": False},
        {"candidate_id": "cand-2", "composite_score": 82.0, "latency_p95_s": 22.0, "p040_violated": False},
        {"candidate_id": "cand-3", "composite_score": 79.0, "latency_p95_s": 25.0, "p040_violated": False},
    ]

    finalists = select_finalists(synthetic_results, hpo_cfg.triage)
    finalist_ids = [_extract_field(item, "candidate_id") for item in finalists]

    assert finalist_ids == ["cand-1", "cand-2"]


# ==================================================================================================
# 6. Estudo retomável SQLite + smoke de HPO (`optuna` opcional) — Audit #5
# ==================================================================================================


def test_optuna_sqlite_study_resumes_and_accumulates_trials(
    tmp_path: Path,
    base_qlora_cfg: QLoRAConfig,
    hpo_cfg: HPOConfig,
) -> None:
    """Interromper e reabrir estudo SQLite com `load_if_exists=True` deve acumular os trials (2 + 1 = 3)."""
    optuna = pytest.importorskip("optuna")
    from finetuning.hpo.search_space import suggest_config

    db_path = tmp_path / "optuna_smoke.db"
    storage_url = f"sqlite:///{db_path.as_posix()}"
    study_name = "hpo-smoke-resume"

    def _smoke_objective(trial: Any) -> float:
        cfg = suggest_config(trial, base_qlora_cfg, hpo_cfg.search_space)
        # Simula 4 passos de treino determinísticos sem GPU
        loss = 2.0
        for step in range(1, 5):
            loss = max(0.1, 2.0 - 0.1 * step - (cfg.lora.r * 1e-3))
            trial.report(loss, step=step)
        return loss

    study_first = optuna.create_study(
        study_name=study_name,
        storage=storage_url,
        direction="minimize",
        sampler=optuna.samplers.TPESampler(seed=hpo_cfg.seed),
        load_if_exists=True,
    )
    study_first.optimize(_smoke_objective, n_trials=2)
    assert len(study_first.trials) == 2

    study_resumed = optuna.create_study(
        study_name=study_name,
        storage=storage_url,
        direction="minimize",
        sampler=optuna.samplers.TPESampler(seed=hpo_cfg.seed),
        load_if_exists=True,
    )
    study_resumed.optimize(_smoke_objective, n_trials=1)
    assert len(study_resumed.trials) == 3
