# Estado Isolado — `tester` (F3b · T4 hotfix estágio 2 da HPO · TDD First)

- **Arquivo criado:** `backend/tests/finetuning/test_stage2_generation_eval.py` (46 testes, sem GPU/rede). O cabeçalho do arquivo documenta o contrato completo.
- **Defeito:** `run_hpo._eval_stage2` usa `getattr(run_res, ...)` com default 0.0 para `pubmedqa_accuracy`/`format_compliance`/`generations`, campos que `RunResult` não possui; o gate P-040 nunca vê gerações e o score composto fica limitado a 0.4.
- **Desenho escolhido:** `RunResult.generate_fn` (campo opcional, `exclude=True`) + novo `eval_generation.py` + `run_hpo.build_stage2_evaluator` (substitui o `_eval_stage2` aninhado em `main()`).
- **Estado vermelho confirmado:** 41 erros (`ModuleNotFoundError: finetuning.eval_generation`), 5 falhas (`RunResult` rejeita `generate_fn` por `extra="forbid"`; `build_stage2_evaluator` inexistente; `getattr` ainda presente), 2 passam por serem guardas de regressão do `selection.py` já correto. Restante de `tests/finetuning`: 314 passed, 3 skipped (sem regressão).
- **Observação para o developer:** `data_module.make_proxy_split` e `compute_data_profile` leem `record["task_type"]` no topo, mas os registros reais do `val.jsonl`/`train.jsonl` guardam `meta.task_type`; a estratificação do proxy cai no balde `unknown`. Fora do escopo deste hotfix.
