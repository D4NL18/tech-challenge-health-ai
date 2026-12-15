# F3 — Runbook do deploy do `healthai-llm` (ações que SÓ O USUÁRIO executa na nuvem)

> **Autor:** `devops` · **Fase:** F3, R8 (passo 3.10) · **Plano:** [F03-fine-tuning-qlora.md](../plans/F03-fine-tuning-qlora.md) ("Publicação em produção", Audit 11 a 13 e 15 a 17) · **ADR:** ADR-002 (Adendos 1 e 4), ADR-012 (Adendo 1), [custos e FinOps](../plans/00-custos-finops.md) seção 4.
>
> **Nada deste runbook foi executado.** Os arquivos locais (Dockerfile, gerador do preset, workflow, testes) estão prontos na branch; tudo abaixo altera o projeto Google Cloud e **só pode ser executado por você**. Nenhum comando contém segredo: credenciais vêm do `gcloud` autenticado e do secret `GCP_CREDENTIALS` que o `deploy.yml` já usa.
>
> Pré-requisito: as ações **A0, A2, A3 e A5** de [F0-runbook-infra.md](F0-runbook-infra.md) (conferências, limpeza do Artifact Registry, bucket `healthai-llm-models`, service account do backend) já executadas.

## O que foi entregue no repositório

| Arquivo | Papel |
| :--- | :--- |
| `backend/llm_service/Dockerfile` | `llama-server` (llama.cpp **b12464**, commit `d3c3e242c16b8cbf51400fad410cd69b22d64f35`, o build validado na F0) em modo router; CPU portátil (`GGML_NATIVE=OFF`, variantes de CPU em tempo de execução); multi-stage; não-root (uid 10001); sem pesos |
| `backend/llm_service/entrypoint.sh` | `llama-server --host 0.0.0.0 --port $PORT --models-preset /app/models.ini --models-max 1 --no-ui` |
| `backend/llm_service/render_config.py` | Gera o preset INI a partir de `backend/weights/llm/registry/*.json` (um `healthai-med-<candidate_id>` por finalista, `ctx-size 4096`, `threads 4`, `parallel 1`, `cache-ram 512`, sem descarga por ociosidade) |
| `.github/workflows/deploy-llm.yml` | `test` → `image` (preset, build, verificação, push) → `deploy` (Cloud Run, IAM, verificação de acesso privado) |
| `backend/tests/finetuning/test_llm_service_render.py` | Unitários do gerador e contratos estáticos do Dockerfile e do workflow (rodam no CI) |
| `backend/tests/finetuning/test_llm_service_smoke.py` | Smoke contra o serviço publicado (marker `integration`; pula sem `LLM_SERVICE_URL` e `LLM_SERVICE_ID_TOKEN`) |

Para atualizar a versão do llama.cpp: trocar **juntos** `LLAMA_CPP_REF` e `LLAMA_CPP_COMMIT` no Dockerfile, reconverter os GGUF com a mesma versão (o `merge_and_export` usa o llama.cpp do servidor) e repetir o smoke.

## Convenções

- Shell: Bash (Cloud Shell, WSL2 ou Git Bash), `gcloud` autenticado como dono do projeto.
- **Reversível** / **Não reversível** como no runbook da F0. **Custo esperado:** dentro do free tier (ver a seção 4 de `00-custos-finops.md`); cada hora extra de instância do LLM ≈ US$0,38.

```bash
export PROJECT_ID=healthai-diagnostics
export REGION=us-central1
export MODELS_BUCKET=healthai-llm-models      # se na A3 você usou healthai-llm-models-$PROJECT_ID, mude aqui E em deploy-llm.yml (env MODELS_BUCKET)
export LLM_SA=healthai-llm@$PROJECT_ID.iam.gserviceaccount.com
export BACKEND_SA=healthai-backend@$PROJECT_ID.iam.gserviceaccount.com
# Conta usada pelo GitHub Actions (client_email do secret GCP_CREDENTIALS), a mesma de A5 do runbook da F0.
export DEPLOYER_SA="<client_email da conta usada no secret GCP_CREDENTIALS>"
gcloud config set project "$PROJECT_ID"
```

## Resumo

| # | Ação | Reversível | Custo esperado | Ordem |
| :-- | :--- | :--- | :--- | :--- |
| B1 | Service account `healthai-llm` (leitura do bucket) | Sim | R$0 | 1 |
| B2 | Permissões da conta de deploy do GitHub Actions | Sim | R$0 | 2 |
| B3 | Upload dos GGUF finalistas ao bucket (nomes imutáveis) | Parcial (objetos podem ser apagados; o nome não se reutiliza) | R$0 (≤ 5 GB no free tier) | 3 |
| B4 | Teste local da imagem (opcional, recomendado antes do primeiro deploy) | Sim | R$0 | 4 |
| B5 | Primeira execução do workflow `deploy-llm.yml` | Sim (serviço pode ser excluído) | R$0 no deploy; requisições do smoke dentro do free tier | 5 |
| B6 | Conferir acesso privado e escala a zero (Audit 11 e 12) | Sim (só leitura) | R$0 | 6 |
| B7 | Smoke contra o serviço publicado (Audit 11, 13, 15, 16) | Sim | ≈ 5 a 10 min de 4 vCPU (≈ 1.200 a 2.400 vCPU-s) | 7 |
| B8 | Medir com e sem `--load-mode none` (R8) e atualizar o plano de custos | Sim | ≈ 10 min de 4 vCPU | 8 |
| B9 | Retirar o serviço entre demonstrações (opcional) | Sim (o próximo deploy recria) | Evita custo | Sob demanda |

---

## B1 — Service account `healthai-llm` · Reversível · R$0

Identidade só do serviço: lê os GGUF do bucket e nada mais. Sem papéis no nível do projeto e **sem chave JSON**.

```bash
gcloud iam service-accounts create healthai-llm \
  --display-name="HealthAI LLM (Cloud Run)" \
  --description="Identidade do serviço healthai-llm; somente leitura do bucket de modelos"

# Leitura (inclui listar) do bucket inteiro; é o que o volume do Cloud Storage precisa.
gcloud storage buckets add-iam-policy-binding "gs://$MODELS_BUCKET" \
  --member="serviceAccount:$LLM_SA" --role=roles/storage.objectViewer
```

- **Reverter:** `gcloud iam service-accounts delete "$LLM_SA"` (apague o serviço antes, B9).

---

## B2 — Permissões da conta de deploy (GitHub Actions) · Reversível · R$0

O workflow usa a mesma credencial do deploy do backend (`secrets.GCP_CREDENTIALS`). Ela precisa, além do que já tem para o backend:

```bash
# Agir como a service account do serviço no deploy.
gcloud iam service-accounts add-iam-policy-binding "$LLM_SA" \
  --member="serviceAccount:$DEPLOYER_SA" --role=roles/iam.serviceAccountUser

# Publicar a imagem no repositório que o deploy do backend já usa.
gcloud artifacts repositories add-iam-policy-binding cloud-run-source-deploy \
  --location="$REGION" --member="serviceAccount:$DEPLOYER_SA" --role=roles/artifactregistry.writer

# Conferir (só leitura) que os GGUF do preset existem antes de publicar.
gcloud storage buckets add-iam-policy-binding "gs://$MODELS_BUCKET" \
  --member="serviceAccount:$DEPLOYER_SA" --role=roles/storage.objectViewer
```

- O deploy também exige `roles/run.admin` (criar o serviço e definir o IAM `run.invoker`). Se o deploy do backend já funciona com `google-github-actions/deploy-cloudrun`, essa conta já o tem; confira com `gcloud projects get-iam-policy "$PROJECT_ID" --flatten=bindings --filter="bindings.members:$DEPLOYER_SA" --format='value(bindings.role)'`.
- **Reverter:** os mesmos comandos com `remove-iam-policy-binding`.

---

## B3 — Upload dos GGUF finalistas · Parcial · R$0

O R7 (`merge_and_export.upload_to_gcs`) já envia cada GGUF com o nome imutável `<candidate_id>-<version>-<sha8>.gguf` e **recusa sobrescrever**. Se o upload automático não foi feito, faça à mão (o `--no-clobber` mantém a regra):

```bash
cd backend
# 1) Confira o hash local contra o registro ANTES de enviar (gguf_sha256 do JSON do candidato).
sha256sum <caminho>/<candidate_id>-<version>-<sha8>.gguf
python -c "import json,sys; print(json.load(open('weights/llm/registry/<candidate_id>.json'))['gguf_sha256'])"

# 2) Envie sem sobrescrever; o nome tem de ser exatamente o do registro (artifacts.gguf_uri).
gcloud storage cp --no-clobber <caminho>/<candidate_id>-<version>-<sha8>.gguf "gs://$MODELS_BUCKET/"

# 3) Liste o bucket: um objeto por finalista, tudo na RAIZ (é o que aparece em /models).
gcloud storage ls -l "gs://$MODELS_BUCKET/"
```

- Meta: ≤ ~4,5 GB no total (dentro dos 5 GB gratuitos, somados com os buckets de build). Confira com `gcloud storage du --summarize --readable-sizes gs://$MODELS_BUCKET`.
- O preset só inclui candidatos `kind=finetuned` e `selectable=true`; o workflow **falha antes de publicar** se algum GGUF do preset não existir no bucket.
- **Reverter:** `gcloud storage rm gs://$MODELS_BUCKET/<nome>.gguf` (a cópia permanece no Hugging Face Hub). Nunca reutilize um nome apagado com conteúdo diferente: gere nova `version`.

---

## B4 — Teste local da imagem (opcional) · Reversível · R$0

Valida o Dockerfile na sua máquina (Docker Desktop) sem tocar na nuvem. A compilação do llama.cpp leva alguns minutos.

```bash
cd backend
python -m llm_service.render_config --registry-dir weights/llm/registry --out llm_service/models.ini \
  --expect-llama-cpp-version b12464
docker build -t healthai-llm:local llm_service

# Sem finetuning/, datasets nem *.gguf (Audit 17), usuário não-root e /models vazio.
docker run --rm --entrypoint find healthai-llm:local / -xdev \
  \( -name finetuning -o -name datasets -o -name '*.gguf' -o -name '*.safetensors' -o -name requirements-training.txt \) \
  -not -path '/usr/share/*'
docker run --rm --entrypoint id healthai-llm:local -u          # esperado: 10001
docker image ls healthai-llm:local                              # esperado < 150 MB

# Router com a porta vinda de $PORT e os GGUF reais montados somente leitura.
docker run --rm -p 9090:9090 -e PORT=9090 -v "<pasta com os GGUF>:/models:ro" healthai-llm:local
curl -s localhost:9090/health ; curl -s localhost:9090/v1/models
```

---

## B5 — Primeira execução do workflow · Reversível · R$0

O workflow roda sozinho em push na `master` que mude `backend/llm_service/**` ou `backend/weights/llm/registry/**`. Para disparar à mão (só publica na `master`, como o `deploy.yml`):

```bash
gh workflow run deploy-llm.yml --ref master
gh run watch                       # acompanhe: test -> image -> deploy
# Variante de medição (B8):  gh workflow run deploy-llm.yml --ref master -f load_mode=none
```

- **Registro vazio:** enquanto `backend/weights/llm/registry/` não tiver JSON (R7 pendente), o job `image` avisa e encerra sem publicar; registro com JSON mas sem finalista válido **falha** com mensagem clara.
- O que o workflow faz: gera o preset → constrói a imagem → confere que não há `finetuning/`, datasets, `*.gguf` nem root → sobe o container sem pesos e sonda `/health` e `/v1/models` → confere os GGUF no bucket → envia ao Artifact Registry → `gcloud run deploy healthai-llm` (`--cpu 4 --memory 4Gi --concurrency 4 --min-instances 0 --max-instances 1 --no-allow-unauthenticated --execution-environment gen2 --cpu-throttling --timeout 300`, volume do bucket somente leitura em `/models`, probe de startup em `/health`) → concede `run.invoker` só à `$BACKEND_SA` → **reprova** se o serviço estiver público ou tiver outro invoker.
- **Reverter:** B9.

---

## B6 — Conferir acesso privado e escala a zero (Audit 11 e 12) · Só leitura · R$0

```bash
export LLM_URL=$(gcloud run services describe healthai-llm --region="$REGION" --format='value(status.url)')

# Sem token -> 403 (Audit 11).
curl -s -o /dev/null -w '%{http_code}\n' "$LLM_URL/health"

# Só a service account do backend como invoker; nada de allUsers.
gcloud run services get-iam-policy healthai-llm --region="$REGION" --format='yaml(bindings)'

# Parâmetros em vigor.
gcloud run services describe healthai-llm --region="$REGION" \
  --format='yaml(spec.template.metadata.annotations,spec.template.spec.containerConcurrency,spec.template.spec.timeoutSeconds,spec.template.spec.serviceAccountName)'
```

- **Audit 12:** ~15 min depois da última chamada, no console (Cloud Run > `healthai-llm` > Métricas) a métrica **Contagem de instâncias de contêiner** (`run.googleapis.com/container/instance_count`) deve estar em **0**.

---

## B7 — Smoke contra o serviço publicado · Reversível · ≈ 1.200 a 2.400 vCPU-s

O smoke precisa de um ID token com audience = URL do serviço. Sem chave JSON: personifique a service account do backend (a única com `run.invoker`).

```bash
# Permissão TEMPORÁRIA para você gerar token como a service account do backend.
export ME=$(gcloud config get-value account)
gcloud iam service-accounts add-iam-policy-binding "$BACKEND_SA" \
  --member="user:$ME" --role=roles/iam.serviceAccountTokenCreator

# Token curto (1 h). Não grave em arquivo nem cole em chat/log.
export LLM_SERVICE_URL="$LLM_URL"
export LLM_SERVICE_ID_TOKEN=$(gcloud auth print-identity-token \
  --impersonate-service-account="$BACKEND_SA" --audiences="$LLM_SERVICE_URL")

cd backend
python -m pytest tests/finetuning/test_llm_service_smoke.py -m integration -v -s

# Ao terminar: apague o token da sessão e revogue a permissão temporária.
unset LLM_SERVICE_ID_TOKEN
gcloud iam service-accounts remove-iam-policy-binding "$BACKEND_SA" \
  --member="user:$ME" --role=roles/iam.serviceAccountTokenCreator
```

O que o smoke cobre: `/health` com e sem token (403), `/v1/chat/completions` para **cada finalista forçando a troca** (A, B, ..., A) com resposta em pt-BR, só **um** modelo `loaded` por vez (Audit 13), **cancelamento de stream** (a próxima resposta não espera a geração abandonada; Audit 15) e **4 requisições simultâneas** sem 429 e dentro de 55 s (Audit 16). O relatório com os tempos (1ª chamada de cada finalista = carga/troca, 2ª = resposta com o modelo quente), vCPU-s e GiB-s estimados, tokens/s, fila e cold start sai em `backend/reports/healthai_llm_smoke.json` (não versionar o arquivo com a URL; copie só os números para `00-custos-finops.md`).

- A memória (≤ 4 GiB, Audit 13) confira no console (Cloud Run > Métricas > Utilização de memória do contêiner) logo depois da troca entre os finalistas.
- Falhas comuns: **403 com token** (a conta não é a `$BACKEND_SA` ou o `audience` difere da URL); **503/502 na 1ª chamada** (cold start: repita; o tempo vai para o relatório); **`failed to open GGUF`** nos logs (nome do objeto diferente do registro, ou objeto fora da raiz do bucket); **permissão negada ao ler `/models`** (falta `objectViewer` da `$LLM_SA`, B1).

---

## B8 — Medir com e sem `--load-mode none` (R8) · Reversível · ≈ 10 min de 4 vCPU

O plano manda medir a carga pelo volume do Cloud Storage com e sem mmap e ficar com a mais rápida. No llama.cpp b12464 a chave é `--load-mode` (`none` = sem mmap; o padrão é `auto` = mmap).

```bash
gh workflow run deploy-llm.yml --ref master -f load_mode=none   # reimplanta com load-mode = none no preset
# repita B7 e guarde o relatório; depois volte ao padrão:
gh workflow run deploy-llm.yml --ref master
# repita B7 e compare "load_or_switch_s" de cada finalista nos dois relatórios.
```

Se `none` for mais rápido, fixe-o: passe `--load-mode none` no passo "Gerar o preset do router" de `deploy-llm.yml` (ou defina o valor padrão em `PresetSettings.load_mode`). Em seguida atualize a seção 4 de `00-custos-finops.md` com cold start, carga/troca e vCPU-s por resposta medidos (a estimativa atual de 30 a 60 s de cold start e 120 vCPU-s por resposta de 30 s é premissa, não medição).

---

## B9 — Retirar o serviço entre demonstrações (opcional) · Reversível · Evita custo

Retirar deixa o assistente sem o modelo padrão (`AST-021`/`AST-022`, ou contingência pelo Gemini se a política permitir). O estado de custo de um serviço parado já é zero (escala a zero); retire só se quiser eliminar qualquer chance de tráfego.

```bash
gcloud run services delete healthai-llm --region="$REGION"
# Reimplantar: gh workflow run deploy-llm.yml --ref master
```

Voltar para a revisão anterior (sem apagar): `gcloud run services update-traffic healthai-llm --region="$REGION" --to-revisions=<REVISAO>=100` (lista: `gcloud run revisions list --service=healthai-llm --region="$REGION"`).

---

## Depois do deploy: ligar o backend (F7, não faz parte desta ação)

O backend usa `LLM_SERVICE_URL` (URL do serviço) e `LLM_AUTH_MODE=cloud_run_id_token` (ID token com audience = URL, da `$BACKEND_SA`). Essas variáveis entram no deploy do backend quando a F7 estiver integrada; o `deploy.yml` não as define hoje.

## Pontos de atenção registrados pelo `devops`

1. **Deploy só na `master`.** Como no `deploy.yml`, o workflow só publica em push/disparo na `master`. Para publicar antes do merge, é preciso decidir à parte (não implementado, para manter o mesmo guardrail).
2. **Imagem do backend e `weights/`.** O `backend/Dockerfile` copia `weights/` inteira (os modelos clássicos das Fases 1 e 2 moram lá), então `weights/` **não** foi excluída do `.dockerignore`/`.gcloudignore` do backend; foram excluídos `weights/llm/hpo*/`, `weights/llm/triage/`, `weights/llm/logs/`, `weights/llm/run_*.json`, `*.gguf`, `*.safetensors` e `llm_service/`. O registro (`weights/llm/registry/*.json`) continua na imagem do backend, que lista os candidatos por ele.
3. **`render_config.py` não vai na imagem.** O plano cita o gerador entre os itens da imagem, mas a imagem não tem Python; o gerador roda no CI e o preset resultante (`models.ini`) é que entra na imagem (assim a imagem também fica com o preset exato da versão publicada).
