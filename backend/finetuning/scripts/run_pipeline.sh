#!/usr/bin/env bash
# ==============================================================================
# SCRIPT: backend/finetuning/scripts/run_pipeline.sh (Fase 3 — Execução Local)
# ==============================================================================
# Orquestrador fino para execução local (WSL2 Ubuntu + tmux) dos CLIs oficiais:
#   1. Calibração / smoke de paridade (`finetuning.train_qlora`, 20 passos, fp32)
#   2. HPO Estágio 1 (`finetuning.hpo.run_hpo --stage 1`)
#   3. HPO Estágio 2 (`finetuning.hpo.run_hpo --stage 2`)
#   4. Merge fp16 + Export GGUF Q4_K_M (`finetuning.merge_and_export`)
#
# Uso:
#   export HF_TOKEN="<token-fine-grained>"
#   tmux new -s f3-llama32 './finetuning/scripts/run_pipeline.sh llama32-1b'
#
# Segurança:
#   HF_TOKEN é lido exclusivamente do ambiente e nunca gravado em logs ou disco.
# ==============================================================================

set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Uso: $0 <candidate_id> [qlora_config] [hpo_config]" >&2
  exit 1
fi

CANDIDATE_ID="$1"
QLORA_CONFIG="${2:-finetuning/config/qlora_config.yaml}"
HPO_CONFIG="${3:-finetuning/config/hpo_config.yaml}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
cd "${BACKEND_DIR}"

if [[ -z "${HF_TOKEN:-}" ]]; then
  echo "ERRO: variável de ambiente HF_TOKEN não definida." >&2
  exit 1
fi

LOG_DIR="${BACKEND_DIR}/weights/llm/logs"
mkdir -p "${LOG_DIR}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOG_FILE="${LOG_DIR}/pipeline_${CANDIDATE_ID}_${TIMESTAMP}.log"

exec > >(tee -a "${LOG_FILE}") 2>&1

echo "=============================================================================="
echo "[F3 Local Pipeline] Candidato: ${CANDIDATE_ID} | Início UTC: ${TIMESTAMP}"
echo "Log: ${LOG_FILE}"
echo "=============================================================================="

echo "[1/4] Verificando ambiente local (fp32, TF32=False)..."
"${PYTHON_BIN}" -m finetuning.colab_sync verify-env \
  --kind local \
  --requirements-path requirements-training.txt \
  --output-json "weights/llm/hpo/${CANDIDATE_ID}/training_environment.json"

echo "[2/4] Calibração / smoke de paridade (20 passos, seed 42)..."
"${PYTHON_BIN}" -m finetuning.train_qlora \
  --config "${QLORA_CONFIG}" \
  --candidate "${CANDIDATE_ID}" \
  --max-steps 20 \
  --seed 42

echo "[3/4] Executando HPO Estágio 1 (proxy TPE + Hyperband)..."
"${PYTHON_BIN}" -m finetuning.hpo.run_hpo \
  --stage 1 \
  --candidate "${CANDIDATE_ID}" \
  --config "${HPO_CONFIG}"

echo "[4/4] Executando HPO Estágio 2 (fidelidade total) e export GGUF..."
"${PYTHON_BIN}" -m finetuning.hpo.run_hpo \
  --stage 2 \
  --candidate "${CANDIDATE_ID}" \
  --config "${HPO_CONFIG}"

"${PYTHON_BIN}" -m finetuning.merge_and_export \
  --candidate "${CANDIDATE_ID}"

echo "=============================================================================="
echo "[F3 Local Pipeline] Concluído com sucesso para: ${CANDIDATE_ID}"
echo "=============================================================================="
