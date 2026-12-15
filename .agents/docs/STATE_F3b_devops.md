# Estado — F3 R8 (`devops` — serviço `healthai-llm` em produção, passo 3.10)

> **Data:** 2026-12-15 · **Agente:** `devops` · **Status:** concluído localmente, **sem commit e sem nenhuma ação em nuvem**
> **Plano:** `plans/F03-fine-tuning-qlora.md` (3.10, "Publicação em produção", Audit 11–13 e 15–17) · ADR-002 Adendos 1 e 4 · ADR-012 Adendo 1 · `plans/00-custos-finops.md`

## Arquivos

| Arquivo | Situação |
| :--- | :--- |
| `backend/llm_service/{__init__.py,Dockerfile,entrypoint.sh,.dockerignore,render_config.py}` | novos |
| `.github/workflows/deploy-llm.yml` | novo |
| `backend/tests/finetuning/test_llm_service_render.py` | novo (unitários + contratos estáticos) |
| `backend/tests/finetuning/test_llm_service_smoke.py` | novo (marker `integration`, pula sem `LLM_SERVICE_URL`/`LLM_SERVICE_ID_TOKEN`) |
| `backend/.dockerignore`, `backend/.gcloudignore` | + `llm_service/`, `weights/llm/{hpo,hpo_smoke,triage,logs}/`, `weights/llm/run_*.json`, `**/*.gguf`, `**/*.safetensors` |
| `backend/pytest.ini` | descrição do marker `integration` |
| `.gitignore`, `.gitattributes` | `backend/llm_service/models.ini` (gerado) ignorado; `entrypoint.sh` e `Dockerfile` com LF |
| `.agents/docs/tasks/F3-runbook-deploy-llm.md` | novo: comandos que só o usuário executa (B1 a B9) |

## Decisões

1. **llama.cpp `b12464`** (commit `d3c3e242c16b8cbf51400fad410cd69b22d64f35`): é exatamente o build validado na F0 (A9: modo router, `--models-preset`, `--models-max 1`). Dois `ARG` (tag + commit); o build confere o commit.
2. **Validado localmente com o binário oficial `b12464` (Windows, CPU)**, sem Docker (daemon desligado): o preset gerado é aceito (`version = 1`, comentários `;`, chaves `model`, `ctx-size`, `threads`, `parallel`, `cache-ram`, `load-mode`); `/health` responde antes de qualquer modelo; `/v1/models` mostra `status.value` `loaded`/`unloaded`; com os 2 GGUF da F0 só um fica `loaded` após cada troca, o stream cancelado libera o slot (próxima resposta em 0,8 s) e 4 pedidos simultâneos entram em fila sem erro. Isso confirma a lógica do smoke. O **Dockerfile em si não foi construído** (sem daemon): a primeira prova é o job `image` do workflow ou o B4 do runbook.
3. **UI/HF:** o b12464 baixa os assets da UI de um bucket do Hugging Face durante o build por padrão; o Dockerfile desliga (`LLAMA_BUILD_UI=OFF`, `LLAMA_USE_PREBUILT_UI=OFF`) e o servidor roda com `--no-ui`. `LLAMA_OPENSSL=OFF`: o serviço não baixa modelos.
4. **`--no-mmap` não existe no b12464:** a chave é `--load-mode` (`none` = sem mmap). `render_config` e o `workflow_dispatch` aceitam `load_mode` para a medição do R8.
5. **`cache-ram = 512` (acréscimo ao plano):** o padrão do llama.cpp é 8192 MiB de cache de prompts, acima dos 4 GiB do serviço; sem teto, perguntas longas e diferentes em sequência poderiam estourar a memória (Audit 13). Configurável (`--cache-ram-mib`).
6. **`render_config.py` só com biblioteca padrão** (não importa `app.*`, que arrasta LangChain): roda no CI sem instalar o backend; os testes gravam o registro com o `ModelRegistry` real, então o schema é conferido. Exige `serving_ref == healthai-med-<candidate_id>`, `provider=llama_cpp`, GGUF na **raiz** do bucket `healthai-llm-models` e sha8 do nome igual ao `gguf_sha256`; versão do llama.cpp divergente do Dockerfile é só aviso.
7. **`render_config.py` fica fora da imagem** (a imagem não tem Python); a imagem leva o `models.ini` gerado. Contexto de build = `backend/llm_service` com `.dockerignore` em lista de permissão.
8. **Workflow:** mesmo padrão do `deploy.yml` (`google-github-actions/auth@v2` + `secrets.GCP_CREDENTIALS`, projeto `healthai-diagnostics`, deploy só na `master`, nunca em PR). Job `test` próprio (não dá para `needs` entre arquivos) roda a suíte sem `integration`; `deploy` depende de `image`, que depende de `test`. Build no runner, teste da imagem (`docker run ... find`, `/models` vazio, não-root, tamanho ≤ 250 MB com meta < 150 MB, container sobe e sonda `/health` e `/v1/models` com `PORT=9090`), conferência dos GGUF no bucket, push ao repositório `cloud-run-source-deploy` (política de manter 2 versões), deploy, `run.invoker` só da SA do backend e **verificação que reprova** serviço público ou com invoker extra. Registro vazio (R7 pendente): o job `image` avisa e encerra sem erro; registro sem finalista válido: erro.
9. **Service account do serviço:** `healthai-llm@healthai-diagnostics.iam.gserviceaccount.com` (nome fixado; runbook B1). A conta de deploy precisa de `iam.serviceAccountUser` nela, `artifactregistry.writer` e `storage.objectViewer` no bucket (runbook B2).
10. **`weights/` não foi excluída por inteiro** do `.dockerignore`/`.gcloudignore` do backend: o `backend/Dockerfile` copia `weights/` e os modelos clássicos (Fases 1 e 2) moram lá. Excluídos só os artefatos pesados de `weights/llm`; o registro continua na imagem.
11. **Smoke:** `LLM_SERVICE_ID_TOKEN` por personificação da SA do backend (sem chave JSON; runbook B7). vCPU-s = tempo de parede × vCPUs (mesma conta do plano de custos). Relatório JSON em `backend/reports/healthai_llm_smoke.json` (a URL do serviço está nele: não versionar).

## Testes

- `pytest tests/finetuning/test_llm_service_render.py tests/finetuning/test_llm_service_smoke.py tests/finetuning/test_registry.py`: 43 passed, 7 skipped (smoke sem variáveis).
- Suíte do CI (`-m "not slow and not gpu and not llm_live and not integration"`): 1260 passed.
- `yaml.safe_load` do `deploy-llm.yml`: ok (jobs `test`, `image`, `deploy`).

## Pendências do usuário

Runbook `tasks/F3-runbook-deploy-llm.md`: B1 a B3 (SA, permissões, upload dos GGUF), B5 (primeira execução na `master`), B6 a B8 (acesso privado, smoke, medição com/sem `load-mode none`) e atualização da seção 4 de `00-custos-finops.md` com os valores medidos.
