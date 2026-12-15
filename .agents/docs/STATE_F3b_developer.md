# Estado Isolado — `developer` (F3b · T4 hotfix estágio 2 da HPO · Etapa 3)

- **Entregue (sem commit):**
  - `backend/finetuning/eval_generation.py` (novo, CPU puro): `extract_yes_no_maybe`, `build_prompt_messages`, `select_eval_prompts` (estratificada, determinística, independente da ordem), `score_pubmedqa`, `score_format_compliance`, `evaluate_generations` (fail-closed se faltar QA ou documentos no split de seleção).
  - `backend/finetuning/train_qlora.py`: `RunResult.generate_fn` (`exclude=True`, `repr=False`); `build_generate_fn` (greedy, `max_new_tokens=512`, template por modelo via `data_module`); `train_once` (smoke e real) devolve o closure; dataset passa por `prepare_records_for_model` (Gemma/Tucano). O closure fica inválido após `detach_adapter`.
  - `backend/finetuning/hpo/run_hpo.py`: `build_stage2_evaluator` (RuntimeError sem `generate_fn`, libera VRAM após cada run, repassa `adapter_dir`); `main()` usa o avaliador; `getattr(..., 0.0)` removidos.
  - `backend/finetuning/data_module.py`: `make_proxy_split`, `compute_data_profile` e `tokenize_with_chat_template` leem `meta.task_type`/`meta.language` com fallback para o topo.
  - `backend/finetuning/colab_sync.py`: `sync_adapter_artifacts` + `sync-artifacts --adapters-dir` (lista de permissão, atômico, idempotente, destino `<backup>/adapters/<run_id>/`).
  - Notebook `colab_finetuning.ipynb`: `LOCAL_ADAPTERS_DIR`, `--adapters-dir` em `hpo_stage2`, nota no markdown; zero outputs.
  - Testes novos em `tests/finetuning/test_train_smoke.py` e `tests/finetuning/test_colab_sync.py`.
- **Resultado:** `pytest tests/finetuning tests/assistant/llm` -> 440 passed, 1 skipped (rede/`datasets.load_dataset`). `optuna==5.1.0` instalado no venv (já listado em `requirements-training.txt`).
- **Desvio do contrato do tester:** o cabeçalho de laudo/procedimento aceita os títulos reais do corpus (RELATÓRIO/LAUDO/SUMÁRIO/EXAME; RESUMO TÉCNICO DO PROCEDIMENTO/FLUXO OPERACIONAL/GUIA EDUCACIONAL/`Procedimento:`), pois o teste âncora exige 1.0 nos gabaritos reais do `val.jsonl`.
