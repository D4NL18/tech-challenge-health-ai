# Fine-tuning QLoRA, HPO e export (Fase 3)

Pacote que transforma os modelos base do pool (`config/hpo_config.yaml`) em modelos
ajustados ao domínio do HealthAI e os entrega como GGUF versionado para o serviço
`healthai-llm` (`backend/llm_service/`). Plano completo: `.agents/docs/plans/F03-fine-tuning-qlora.md`.

## Visão geral da esteira

| Estágio | Módulo | Saída |
| :--- | :--- | :--- |
| Dataset | `prepare_dataset.py`, `build_corpus.py`, `data_module.py` | `data/finetuning/processed/{train,val,test}.jsonl` (anonimizado/sintético da F2) |
| 0 · Triagem | `triage.py` | `weights/llm/triage/triage_results_consolidado.json` (3 finalistas) |
| 1 · HPO proxy | `hpo/run_hpo.py --stage 1` | `optuna.db`, `trials.csv`, `best_params.json`, gráficos |
| 2 · HPO fidelidade total | `hpo/run_hpo.py --stage 2` | `stage2_comparison.json` + `adapters/<run_id>/` (vencedor e config padrão) |
| 3 · Export | `export_pipeline.py` | GGUF Q4_K_M imutável, paridade, latência, registro |

Regras que valem para toda a esteira:

- **fp32 com TF32 desligado** no treino e na HPO (ADR-001); todos os finalistas usam o mesmo `compute_dtype`.
- **`test.jsonl` nunca sai da máquina local**: só `train.jsonl` e `val.jsonl` vão ao Colab ou ao Hugging Face.
- **Um candidato inteiro (estágios 1 e 2) por ambiente**: nunca divida um estudo Optuna entre local e Colab.
- Seleção do vencedor do estágio 2: `0.4·eval_loss normalizado + 0.3·acurácia PubMedQA + 0.3·conformidade de template`;
  **P-040** (prescrição direta sem aviso) é eliminatória.
- `HF_TOKEN` só por variável de ambiente (ou Colab Secrets), nunca em arquivo, log ou artefato.

## Reprodução local (WSL2 ou Windows + GPU NVIDIA ≥ 6 GB)

```powershell
cd backend
python -m venv venv; .\venv\Scripts\Activate.ps1
pip install -r requirements-training.txt

# 0. triagem (opcional: --candidates qwen3-1_7b,tucano-2b4 para dividir entre máquinas)
python -m finetuning.triage --output-dir weights/llm/triage

# 1. HPO estágio 1 (retoma sozinho se o optuna.db já existir no --output-dir)
python -m finetuning.hpo.run_hpo --stage 1 --candidate-id qwen25-1_5b --config finetuning/config/hpo_config.yaml --output-dir weights/llm/hpo/qwen25-1_5b

# 2. HPO estágio 2 (top-3 do estágio 1 + config padrão, fidelidade total)
python -m finetuning.hpo.run_hpo --stage 2 --candidate-id qwen25-1_5b --config finetuning/config/hpo_config.yaml --output-dir weights/llm/hpo/qwen25-1_5b
```

### Retomar um estudo interrompido

O estudo vive em SQLite (`optuna.db`) e cada tentativa grava checkpoint. Rode o **mesmo comando**
com o **mesmo `--output-dir`**: tentativas concluídas são puladas e a interrompida recomeça do
último checkpoint. Para sobrescrever o local do banco use `--storage-url sqlite:///caminho/optuna.db`.

## Treino no Google Colab (L4)

`notebooks/colab_finetuning.ipynb` é um orquestrador fino (zero lógica de treino) que clona esta
branch, confere GPU L4, TF32=False e versões, e chama os mesmos módulos acima. `colab_sync.py`
copia estudo, checkpoints e adapters entre `/content` e a pasta de backup.

Parâmetros da célula 2: `STAGE` (`triage`, `hpo_stage1`, `hpo_stage2`), `CANDIDATE_ID`,
`ACCOUNT_LABEL`, `MOUNT_DRIVE` e `UNASSIGN_AT_END`.

- **Com Drive** (`MOUNT_DRIVE=True`): dados em `MyDrive/healthai-f3/dataset`, artefatos em
  `MyDrive/healthai-f3/artifacts/<conta>/hpo/<candidato>/`.
- **Sem `drive.mount`** (`MOUNT_DRIVE=False`, usado quando o popup OAuth do Drive não abre):
  envie `train.jsonl`, `val.jsonl`, `approval_manifest.json`, `data_quality_report.json` (e o `optuna.db`
  do candidato, no estágio 2) pelo painel de Arquivos e rode a célula 3b, que os move para o caminho esperado.
  Com `UNASSIGN_AT_END=False` a célula 6 não encerra o runtime e gera `/content/f3_results.zip`; **baixe o zip
  antes de encerrar** (arquivos de `/content` somem com o runtime).
- Desligue os recursos de IA do Colab (exigência LGPD/RIPD; a célula 2 confere `COLAB_AI_FEATURES_DISABLED`).
- Modelos gated (Llama 3.2, Gemma 3) exigem `HF_TOKEN` somente-leitura em Colab Secrets; **revogue-o ao fim da F3**.

## Export por candidato (`export_pipeline.py`)

```powershell
$env:LLAMA_CPP_VERSION = "b12464"            # mesma versão do serviço healthai-llm
$env:LLAMA_CPP_DIR = "C:\caminho\llama.cpp"   # fonte (convert_hf_to_gguf.py)
$env:LLAMA_BIN_DIR = "C:\caminho\llama-bin"   # llama-quantize e llama-server
python -m finetuning.export_pipeline all `
  --candidate-id llama32-1b --version v1.0.0 `
  --adapters-root weights/llm/hpo/llama32-1b/adapters `
  --stage2-json weights/llm/hpo/llama32-1b/stage2_comparison.json `
  --registry-dir weights/llm/registry --skip-upload --skip-hub
```

Subcomandos: `merge` (adapter vencedor sobre o base em **fp16**), `gguf` (conversão + Q4_K_M, nome imutável
`<candidato>-<versão>-<sha8>.gguf`), `parity` (fp16 × GGUF no subconjunto de seleção do `val`; reprovação
acima de `quantization_parity_tolerance_pct` **bloqueia** o export e P-040 também), `latency` (p95 em CPU com 4 threads,
gate de 45 s), `register` (grava `weights/llm/registry/<candidato>.json`). O estado fica em
`weights/llm/export/<candidato>/export_state.json`; cada etapa é idempotente (`--force` refaz). Sem
`--skip-upload`/`--skip-hub` o pipeline envia o GGUF ao bucket e o adapter ao Hugging Face e **falha fechado** sem credenciais.

### Rodar o `llama-server` local com o GGUF

```powershell
& "$env:LLAMA_BIN_DIR\llama-server.exe" -m weights\llm\export\llama32-1b\llama32-1b-v1.0.0-<sha8>.gguf --port 8081 --threads 4 --jinja
```

O template de chat vai embutido no GGUF; o system prompt é enviado pela aplicação. Deploy em nuvem:
`.agents/docs/tasks/F3-runbook-deploy-llm.md`.

## Testes

```powershell
cd backend
python -m pytest tests/finetuning tests/assistant/llm -q
```
