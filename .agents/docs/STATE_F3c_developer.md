# Estado — F3 Rodada R7 (`developer`, export por candidato)

**Escopo:** `finetuning/export_pipeline.py` (itens 3.7 e 3.9): só código e testes sem GPU/rede. A execução real é do orquestrador.

## Arquivos
- `backend/finetuning/export_pipeline.py` (novo): subcomandos `merge`, `gguf`, `parity`, `latency`, `register`, `all` (+ `--dry-run`, `--skip-upload`, `--skip-hub`, `--force`). Estado entre etapas em `<work_dir>/<candidate_id>/export_state.json` (sem segredos).
- `backend/tests/finetuning/test_export_pipeline.py` (novo): 35 testes com fakes de subprocess, llama-server, torch, GCS e Hub.
- `backend/finetuning/merge_and_export.py`: `convert_to_gguf` ganhou `quantize_bin` opcional e detecção de `llama-quantize(.exe)` (o release binário do llama.cpp não traz o conversor).
- `backend/finetuning/register_candidates.py`: `hf_revision` do `build_finetuned_candidate` aceita `None` (execução com `--skip-hub`).

## Decisões
- Gates antes de publicar: vencedor sem P-040, versão ainda livre no registro, GGUF com o mesmo SHA-256 do estado, paridade aprovada, latência medida, credenciais presentes, tag da versão livre no Hub e objeto livre no bucket. Nada é enviado se um deles falha.
- `dataset_sha256` = `dataset_approval.test_sha256` do `hpo_config.yaml`; `system_prompt_sha256` = SHA-256 do system prompt único do dataset; `chat_template_sha256` = `compute_template_hash(entry, tokenizer)`.
- Adapter padrão vira entrada `kind=reference` `<candidate_id>-warm-start-default`; se o padrão venceu, não há segundo artefato.
- Fator de conversão local → Cloud Run ainda não foi medido (KNOWLEDGE_GRAPH): `--conversion-factor` (padrão 1.0) e o valor fica gravado em `training.cpu_latency`.

## Validação
`cd backend; .\venv\Scripts\python.exe -m pytest tests/finetuning tests/assistant/llm` -> 514 passed, 8 skipped. Nenhum commit.
