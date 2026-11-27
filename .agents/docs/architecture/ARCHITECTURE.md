# Arquitetura Técnica do Sistema

> **Localização Mandatória:** `.agents/docs/architecture/ARCHITECTURE.md`  
> **Responsável:** Arquiteto (`architect.md`)  
> **Última Atualização:** 2026-11-27 — **[Rev. IA · Fallback]** inversão decidida pelo usuário: o **fine-tuned com dados próprios é o modelo padrão** e o `gemini-4-hydrogen` é **fallback e candidato** (ADR-014 Adendo 2; ADR-002 Adendo 4; ADR-009 Adendo 4); Colab opcional em fp32 (ADR-001 Adendo 2); custo mínimo. Antes (superado): 2026-11-27 — **[Rev. IA]** `gemini-4-hydrogen` como modelo ativo/padrão do assistente e `gemini-4-neon` descartado (ADR-014, Adendo 1; ADR-002, Adendo 3); topologia da F8 com RAG adaptativo (ADR-004, Adendo 1); D14 em duas linhas (ADR-010, Adendo 1). Antes: 2026-11-21 — mudança de escopo pós-F0 (Gemini pago escolhível, ADR-014; `llama-server` em modo router, Adendo 1 do ADR-002). Descreve o que existe hoje (Fases 1 e 2) e a arquitetura-alvo do assistente médico (Fase 3).  
> **Status:** Aceita no checkpoint da F0 (2026-11-20). Os trechos marcados com **[ADR-014, proposto]** dependem do checkpoint da mudança; os marcados **[Rev. IA]** vêm da decisão do usuário de 2026-11-27 (Hydrogen ativo) e substituem o que estiver dito de outro modo na mesma linha; os marcados **[Rev. IA · Fallback]** (2026-11-27, fine-tuned padrão) **substituem os [Rev. IA] sobre "Hydrogen ativo/padrão"**; onde um item [Rev. IA] diga "Hydrogen ativo", leia "Hydrogen em fallback". As seções marcadas com **[alvo]** ainda não existem no código.

---

## 1. Visão Geral da Arquitetura

O HealthAI é um **monólito modular** (um backend FastAPI e um frontend Angular) para apoio à decisão em saúde da mulher. Três capacidades convivem no mesmo backend:

| Fase | Capacidade | Situação |
| :--- | :--- | :--- |
| 1 | Triagem diagnóstica (modelos tabulares, visão e texto com RAG) e laudo explicativo por LLM | Em produção |
| 2 | Otimização de hiperparâmetros por algoritmo genético e roteirização logística (VRP) com chat | Em produção |
| 3 | **Assistente médico**: LLM **fine-tuned com dados próprios** como modelo padrão (QLoRA, finalista escolhido por scorecard, servido pelo `healthai-llm`) **[Rev. IA · Fallback]**, com o `gemini-4-hydrogen` (tier pago) como fallback e candidato; assistente **educacional, nunca para diagnóstico**; prontuário estruturado, RAG com fontes, fluxos LangGraph com validação humana, auditoria | **[alvo]** F0–F11 |

### Objetivos não funcionais

| Atributo | Meta | Onde está decidido |
| :--- | :--- | :--- |
| Custo | Projeto inteiro no free tier ou até R$5/mês. **[Rev. IA]** D14 em duas linhas (ADR-010 Adendo 2) **[Rev. IA · Fallback]**: infraestrutura no teto de R$5 (inclui o `healthai-llm` em uso normal); Gemini API só em fallback e na F10, **custo mínimo**: spend cap sugerido de US$3 e teto próprio provisório de US$2/mês (o `finance-advisor` fecha em `00-custos-finops.md`); treino local (nuvem zero), Colab opcional com as unidades já incluídas no Google AI Pro | D14, ADR-010 (Adendo 1), ADR-014 (Adendo 1) |
| Disponibilidade | Escala a zero em tudo; cold start aceito e sinalizado na tela. **[Rev. IA]** ~~com o Hydrogen ativo não há cold start de modelo~~ superado: **[Rev. IA · Fallback]** o fine-tuned padrão tem cold start (503 `AST-022` com `Retry-After`, P-052); falha real do `healthai-llm` aciona o circuito e o fallback no Hydrogen conforme a política (ADR-014 A2.4) | ADR-002 (Adendo 3), ADR-014 (A1.4) |
| Latência | Toda rota autenticada abaixo de 60 s; prazo único de 55 s no backend; geração com p95 ≤ 45 s para qualquer provider | ADR-012 (Adendo 1) |
| Durabilidade | Prontuário, auditoria, fluxos e vetores sobrevivem a cold starts | ADR-011 |
| Privacidade | Minimização no contrato; dados de paciente nunca vão ao Gemini gratuito. **[Rev. IA]** dado sintético vai ao Hydrogen só quando ele é o modelo escolhido ou o fallback (sem paciente, salvo decisão da F7), com a guarda de tier (validade ≤ 15 min, Contributor excluído); dado de paciente fica no `healthai-llm` por padrão; dado real vetado em qualquer fase. **[Rev. IA · Fallback]** A cláusula de uso clínico dos Termos Adicionais da API Gemini é risco registrado no RIPD; saída de emergência: ativar um fine-tuned no painel | ADR-002, ADR-003, ADR-014, RIPD |
| Segurança clínica | Nenhuma conduta aprovada sem médico identificado; **aviso educacional obrigatório** (UI e respostas): o assistente é educacional, não diagnostica e não substitui avaliação médica (BR-030 P-040) **[Rev. IA · Fallback]** | ADR-004 |
| Escala esperada | Uso acadêmico: poucos usuários simultâneos, cerca de 5 h de uso por mês | `plans/00-custos-finops.md` |

### Princípio de convivência
A Fase 3 **não refatora o legado**. O assistente entra por um único ponto de ligação (seção 5), fica atrás de uma feature flag e, desligado, não altera o comportamento das Fases 1 e 2.

---

## 2. Stack Tecnológica Oficial

| Camada | Tecnologia |
| :--- | :--- |
| Linguagem (backend) | Python 3.12 (`python:3.12-slim`) |
| Framework de backend | FastAPI + uvicorn (ASGI), Pydantic; `pydantic-settings` **[alvo]** |
| Frontend | Angular 21 (componentes standalone), hospedado no Firebase Hosting |
| ML clássico (Fases 1 e 2) | scikit-learn, PyTorch (CPU-only **[alvo]**), ensemble tabular, visão, texto |
| LLM legado | Gemini e OpenAI por `clinical_llm.py` e `logistics_llm.py`, com cadeia de fallback própria |
| LLM do assistente **[alvo]** | Modelos de 1 a 2,5B com QLoRA, exportados em GGUF Q4_K_M, servidos pelo `llama-server` em modo router (`--models-max 1`) em CPU. ~~[Rev. IA] O modelo ativo/padrão é `gemini-4-hydrogen`~~ superado. **[Rev. IA · Fallback]** **O modelo padrão é o fine-tuned elegível** (servido pelo `healthai-llm`, aquecido no cold start); o `gemini-4-hydrogen` (tier pago, `thinking_level = low`, SDK `google-genai`; `temperature`/`top_p`/`top_k`/`seed` não enviados) é fallback e candidato `-pgv` selecionável; `gemini-4-neon` fora; **nenhum Gemini é tunado** (ADR-014 Adendo 2) |
| Orquestração de LLM **[alvo]** | LangChain (LCEL, tools), LangGraph (`StateGraph`, `PostgresSaver`, `interrupt`) |
| RAG | Hoje: LangChain + Chroma em disco. **[alvo]**: pgvector, busca híbrida, embeddings de 384 dimensões. ~~o Hydrogen usa o File Search no `/ask`~~ superado: **[Rev. IA · Fallback]** **pgvector para todos os modelos**, inclusive o Hydrogen (`-pgv`); o File Search é opcional (`-fs`, decisão da F7 7.10/F10, só por adendo) |
| Banco de dados | Hoje: só SQLite do cache de rotas. **[alvo]**: Postgres do Supabase, SQLAlchemy 2.0, Alembic, `psycopg` 3 |
| Nuvem | Google Cloud (Cloud Run, Cloud Storage, Artifact Registry, Cloud Build, Logging), Firebase Hosting, Supabase |
| Treino (offline) **[alvo]** | Computador pessoal com GPU, `transformers` + `peft` + `trl` + Optuna; fora da imagem de produção. **[Rev. IA · Fallback]** Computador pessoal primário; **Colab (Google AI Pro, 200 un./mês, sem execução em segundo plano) opcional**, só em fp32 com TF32 desligado, um estudo Optuna e um candidato inteiro por ambiente, só dataset anonimizado/sintético, só adapters saem (HF privado); triagem, GGUF, latência e F10 ficam locais (ADR-001 Adendo 2) |
| Qualidade e CI/CD | pytest, GitHub Actions (`deploy.yml`; job de testes bloqueando deploy **[alvo]**) |

---

## 3. Camadas Existentes (Fases 1 e 2)

### 3.1 Backend (`backend/app/`)

| Camada | Pasta | Responsabilidade | Observações |
| :--- | :--- | :--- | :--- |
| Entrada | `main.py` | Cria o app, `lifespan` (carrega os modelos na memória), rate limiter por IP, CORS, registra 3 routers, health check em `/` | O entrypoint é `backend/app/main.py` (`uvicorn app.main:app`) |
| API | `api/routers/` | `anamnesis.py` (`/api/v1/anamnesis`), `routes_router.py` (`/api/v1/routes`), `admin.py` (`/admin`) | Sem envelope `data`/`meta` (L11). `routes_router.py` concentra lógica além de roteamento |
| Contratos | `models/schemas.py` | DTOs Pydantic de entrada e saída | — |
| Serviços | `services/` | `inference.py` (orquestra os modelos e lê o modelo ativo), `clinical_llm.py`, `logistics_llm.py`, `llm_governance.py` (guard anti-injection e cache por similaridade), `geo/` (OSRM e cache SQLite) | `llm_governance.py` é reaproveitado pelo assistente |
| Inferência | `ml/` | `tabular.py`, `vision.py`, `text.py` (usa o RAG), `ensemble.py` | Modelos congelados em `weights/` |
| Otimização | `genetic/` | `hyperopt/` (AG de hiperparâmetros) e `routing/` (VRP) | — |
| Conhecimento | `backend/knowledge_base/` | Ingestão de PDFs e consulta ao Chroma (`get_rag_context`) | Migra para pgvector na F6, mantendo a assinatura |
| Laboratório | `backend/training_scripts/` | Treino offline dos modelos clássicos | Não deveria ir para a imagem (L12) |

Não há camada de repositório nem banco relacional de domínio. Logs são feitos com `print()` (L3).

### 3.2 Frontend (`frontend/src/app/`)

| Camada | Pasta | Conteúdo |
| :--- | :--- | :--- |
| Rotas | `app.routes.ts` | `/` (anamnese), `/routes` (logística), `/admin/login`, `/admin/dashboard` (protegida) |
| Páginas (containers) | `pages/` | `anamnesis`, `dashboard`, `medical-routes`, `admin-login`, `admin-dashboard` |
| Componentes visuais | `components/` | `button`, `card`, `input` |
| Serviços | `services/` | `anamnesis.service.ts`, `routes.service.ts`, `admin.service.ts`, `auth.service.ts` |
| Transversais | `guards/`, `interceptors/` | `auth.guard.ts` (síncrono), `auth.interceptor.ts` (Bearer) |

O token de admin fica em `localStorage` (L7) e as chamadas vão direto ao `run.app`.

### 3.3 Dívidas conhecidas do legado (fora do escopo da Fase 3, salvo indicação)

| # | Dívida | Tratamento |
| :--- | :--- | :--- |
| L3 | `print()` em vez de log estruturado | Código novo usa log estruturado (F5); o legado fica |
| L7 | JWT em `localStorage` | Resolvida na F9 (ADR-012, ADR-008) |
| L11 | Routers sem envelope | Só os routers novos nascem com envelope |
| L13 | `GET /admin/active-models` sem autenticação | Endpoints novos nascem protegidos |
| — | `admin.py` cai em segredo e senha padrão quando a variável não existe | Substituído por `core/security.py` na F9 |
| — | Rate limiter em memória, por instância | Mantido; o assistente ganha limite por usuário |

---

## 4. Onde o Assistente se Encaixa **[alvo]**

O assistente é um **módulo novo dentro do mesmo backend**, organizado por portas e adaptadores. O núcleo (`app/assistant/`) não importa FastAPI, SQLAlchemy nem clientes de nuvem diretamente: depende de ports, e as implementações são ligadas no bootstrap.

### 4.1 Regra de dependência

```
api/routers  →  services  →  assistant (cadeias, grafo, guardrails, ports, schemas)
                                  ▲
                                  │ implementam os ports
   repositories + db   ·   assistant/llm (cliente HTTP)   ·   assistant/retrieval (pgvector)   ·   assistant/audit/sinks
```

- **Routers** só recebem, chamam um service e devolvem o envelope.
- **Services** (`assistant_service`, `flow_service`, `model_selection_service`) orquestram casos de uso.
- **Núcleo do assistente** contém as regras: guardrails, citação, alertas, topologia do grafo.
- **Adaptadores** falam com Postgres, com o `healthai-llm`, com o Cloud Storage e com o Gemini (geração e File Search). O único ponto que conhece SDK de LLM é `build_answer_engine(candidate)` em `app/assistant/llm/` (ADR-014, 2.3).
- **O legado não importa o assistente**, e o assistente só reaproveita do legado utilitários sem estado (`llm_governance.py`).

### 4.2 Mapa de módulos e fase que cria cada um

| Módulo | Conteúdo | Fase |
| :--- | :--- | :-: |
| `app/core/` | `settings.py`, `pii_patterns.py` | F0 |
| | `logging_config.py`, `trace.py`, `exception_handlers.py` | F5 |
| | `security.py` (papéis, cookie) | F9 |
| `app/db/`, `app/repositories/` | Sessão, models, seed, repositórios, `records_adapter.py` | F4 |
| `app/assistant/errors.py`, `bootstrap.py` | Erros de domínio e ponto único de ligação | F0 (o bootstrap evolui até a F9) |
| `app/assistant/ports.py`, `schemas/` | Ports e schemas de domínio | F4–F8 |
| `app/assistant/audit/`, `guardrails/` | Auditoria com `trace_id`, mascaramento de PII, guards de entrada e saída | F5 |
| `app/assistant/retrieval/` | Embeddings, retriever, formatação do contexto com fonte | F6 |
| `app/assistant/llm/` | Registro, modelo ativo, provider, autenticação no Cloud Run, aquecimento; `prompts/`, `tools/`, `chains/`. **[ADR-014, proposto]** `AnswerEnginePort` e os motores `LocalRagEngine`, `GeminiPgvectorEngine`, `GeminiFileSearchEngine`; `RequestDeadline`; `GeminiPaidTierProbe`; circuit breaker da contingência. **[Rev. IA · Fallback]** (o circuito agora protege o `healthai-llm`; `UsageBudget` limita só o Hydrogen) **[Rev. IA anterior]** `UsageBudget` (orçamento diário e mensal do assistente e cota por usuário, ADR-014 A1.5) e eventos `LLM_BUDGET`/`LLM_CIRCUIT` | F3, F7 |
| `app/assistant/graph/` | Estado, regras de alerta, nós, fluxo, checkpoint | F8 |
| `app/services/` | `assistant_service.py`, `flow_service.py`, `model_selection_service.py` | F7, F8, F9 |
| `app/api/` | `envelope.py`, `dependencies/rate_limit.py`, routers `auth`, `assistant`, `admin_audit`, `admin_models` | F9 |
| `backend/llm_service/` | Imagem do serviço `healthai-llm` | F3 |
| `backend/finetuning/`, `backend/evaluation/` | Laboratório offline, fora da imagem do backend | F1–F3, F10 |
| `backend/knowledge_base/` (CLI de ingestão) | **[ADR-014, proposto]** sincronização do store do File Search com a `corpus_version` (um documento por trecho) | F6 |
| `backend/migrations/` | Alembic | F4, F6, F8 |
| `frontend/.../pages/medical-assistant/`, `components/assistant/` | Tela do assistente e seção de modelos no admin | F9 |

### 4.3 Caminho de uma pergunta (`POST /api/v1/assistant/ask`)

1. Router valida o DTO e o papel `MEDICO`; o middleware cria o `RequestDeadline` (55 s, Adendo 1 do ADR-012); chama `AssistantService.ask`.
2. Gera `trace_id`; resolve o candidato ativo ~~**[Rev. IA]** (… `assistant_default_candidate`, que em produção é o Hydrogen …)~~ **[Rev. IA · Fallback]** (escolha do admin → recomendado `finetuned` elegível → `assistant_default_candidate` = finalista de maior score; o Hydrogen nunca é resolvido sozinho; sem troca silenciosa, ADR-014 A2.3). Cota por usuário e orçamento do assistente conferidos aqui (`AST-054`/`AST-055`). Fine-tuned ativo fora de `READY` → 503 `AST-022` na hora (sem Hydrogen, salvo `gemini_on_failure_or_cold`). **[ADR-014, proposto]** candidato de API sem a guarda de tier → contingência ou `AST-025`, sem enviar nada.
3. `InputGuard` (injection, escopo, PII no texto).
4. Em paralelo: snapshot minimizado do prontuário (port) e, se o motor pede (`needs_pre_retrieval`), trechos de protocolo (retriever pgvector). Com File Search, a busca acontece dentro da geração.
5. Prompt com contexto rotulado → `AnswerEnginePort.generate` (fine-tuned no `healthai-llm` ou Gemini pago), com timeout tirado do prazo único; contingência conforme a política **[Rev. IA · Fallback]**: **fine-tuned cai (falha real) → Hydrogen**, só sem paciente e sem PII, com a guarda de tier e dado sintético, e só se estiver elegível (ADR-014 A2.4); sem Hydrogen disponível → `AST-021`/`AST-024`; **Hydrogen escolhido pelo admin cai → fine-tuned sob demanda**, com ou sem paciente. A política fina é decisão da F7.
6. `attach_citations` (igual para todos os motores) → `OutputGuard` (prescrição direta, citação obrigatória, vazamento de PII).
7. Auditoria de cada etapa (`LLM_CALL` com tokens, inclusive thinking); resposta no envelope, com `citations`, `patient_data_used`, `meta.model` e o **aviso educacional** **[Rev. IA · Fallback]**.

### 4.4 Tratamento de erros
- Toda exceção de domínio do assistente herda de `AssistantDomainError(code, http_status, public_message)`.
- Um handler global (F5) traduz para `{error, code, trace_id}`, sem stack trace.
- Faixas de código reservadas:

| Faixa | Dono | Exemplos já definidos |
| :--- | :--- | :--- |
| `AST-001…019` | F5 (guardrails, auditoria) | — |
| `AST-020…049` | F7 e F8 (LLM, fluxos) | `AST-020` fluxo não encontrado · `AST-021` fine-tuned indisponível com dados de paciente (ou sem Hydrogen elegível para o fallback) **[Rev. IA · Fallback]** · `AST-022` modelo carregando · **reservados à F8 (ADR-004, Adendo 1):** `AST-027` operação do fluxo fora do estágio (409) · `AST-028` decisão já registrada ou em andamento (409) · **propostos (ADR-014/ADR-012 Adendo 1):** `AST-023` geração excedeu o tempo (504) · `AST-024` provider de API indisponível ou sem cota (503) · `AST-025` Gemini bloqueado, tier pago não confirmado (503) · `AST-026` saída incompleta ou fora do schema (502) |
| `AST-050…069` | F9 (API, auth, seleção de modelo) | `AST-050` assistente desligado (stub 501, F0) · `AST-051` candidato inelegível · `AST-052` candidato indisponível · **proposto:** `AST-053` ativação recusada por tier pago não confirmado (409) · **[Rev. IA, propostos]** `AST-054` cota diária do usuário excedida (429) · `AST-055` orçamento do assistente esgotado sem contingência (503) |
| `AST-4xx` | F4 (prontuário) | `AST-404` paciente não encontrado |

---

## 5. Bootstrap: Ponto Único de Ligação **[alvo]**

### 5.1 Contrato
`app/assistant/bootstrap.py` expõe duas funções, e são as **únicas** referências ao assistente em `backend/app/main.py`:

| Função | Quando roda | Responsabilidade |
| :--- | :--- | :--- |
| `register_assistant(app)` | Na importação do módulo, depois dos `include_router` existentes | Registra routers, handlers de exceção e middlewares do assistente, conforme as flags |
| `init_assistant_resources()` | Primeira instrução do `lifespan`, antes de `inference_service.load_all_models()` | Inicializa recursos (conexão com o banco, serviços, aquecimento do LLM). Nunca derruba o backend |

A edição no `main.py` é feita uma vez, na F0. Dali em diante, cada fase liga o que produz **dentro do bootstrap**, sem tocar no `main.py`.

### 5.2 Evolução por fase

| Fase | `register_assistant(app)` | `init_assistant_resources()` |
| :-: | :--- | :--- |
| F0 | Router stub: `/api/v1/assistant/*` → 501 com a flag desligada | Não faz nada |
| F4 | — | `init_records_db()`: só confere a conexão |
| F5 | `register_security(app)`: middleware de `trace_id`, handlers globais de exceção e `configure_logging` | — |
| F6 | — | `init_retriever()`: carrega o modelo de embeddings uma única vez |
| F7 | — | `init_assistant_service()`; dispara o aquecimento do modelo ativo se ele for fine-tuned, sem bloquear **[Rev. IA]** (~~com o Hydrogen ativo, nenhum aquecimento~~ superado: **[Rev. IA · Fallback]** o aquecimento do fine-tuned ativo **volta a valer** no cold start, sem bloquear; no-op se o ativo for o Hydrogen). **[ADR-014, proposto]** ~~dispara também, em thread própria, a checagem de tier pago~~ superado: **[Rev. IA · Fallback]** a checagem de tier é **lazy** (só quando o Gemini vai ser usado), validade ≤ 15 min, nunca no startup |
| F8 | — | Checkpointer e `FlowService` |
| F9 | Routers `auth`, `assistant`, `admin_audit`, `admin_models`; o stub 501 sai. Com a flag desligada, só o `auth` fica ativo | — |

### 5.3 Regras do bootstrap
1. **Falha isolada:** erro ao inicializar um recurso do assistente é registrado em log e marca o assistente como indisponível (as rotas respondem 503). O backend sobe e as Fases 1 e 2 funcionam.
2. **Sem trabalho pesado no startup:** nada de migração, seed, DDL ou carga de modelo de LLM dentro do processo do backend.
3. **Sem bloqueio:** o aquecimento do LLM é disparado e não esperado (P-052).
4. **Composição explícita:** o bootstrap é o único lugar que conhece as implementações concretas dos ports. Testes trocam as implementações pela fixture `settings_override` e por ports falsos.
5. **Idempotência:** chamar as duas funções mais de uma vez (testes, recarga) não duplica routers nem recursos.

---

## 6. `AssistantSettings` e Feature Flags **[alvo]**

`app/core/settings.py`: `AssistantSettings(BaseSettings)`, lida por `get_settings()` com cache. É a única fonte de configuração do assistente; nenhum módulo lê `os.environ` direto.

| Setting | Finalidade | Produção | Desenvolvimento |
| :--- | :--- | :--- | :--- |
| `assistant_enabled` | Flag principal do assistente | `true` a partir da F11 | `false` por padrão |
| `assistant_default_candidate` | Modelo usado antes de existir escolha no painel. **[Rev. IA]** | **[Rev. IA · Fallback]** finalista fine-tuned de maior score (`<finalista>-ft`; `None` até a F3 fixá-lo) | fine-tuned local |
| `active_model_store_uri` | Onde fica a escolha do modelo ativo | objeto no Cloud Storage | arquivo local |
| `llm_service_url` | Endereço do servidor de LLM | URL do `healthai-llm` | `llama-server` local em modo router |
| `llm_auth_mode` | `none` ou `cloud_run_id_token` | `cloud_run_id_token` | `none` |
| `gemini_fallback_model` | **[Rev. IA · Fallback]** `serving_ref` do Gemini do fallback; id fixo, nunca `-latest`. Padrão `"gemini-4-hydrogen"` (era `"gemini-3.8-flash"`, que passa a ser só o juiz do YAML) | `gemini-4-hydrogen` | idem |
| `assistant_gemini_api_key` **[ADR-014, proposto]** | Chave do Gemini do assistente (projeto com faturamento), separada da `GEMINI_API_KEY` legada | segredo | `.env` local |
| `gemini_paid_tier_confirmed` **[ADR-014, proposto]** | Confirmação humana do tier pago; `false` bloqueia todo candidato de API | `true` só depois da conferência no AI Studio | `false` |
| `gemini_paid_tier_probe_ttl_s` **[ADR-014, proposto]** | ~~Validade da checagem de tier ~6 h~~ **[Rev. IA · Fallback]** **15 min** (`gemini_tier_check_ttl_s`) | ≤ 900 s | idem |
| `gemini_file_search_store` **[ADR-014, proposto]** | Nome do recurso do store da `corpus_version` ativa | publicado junto com `corpus_version` | store de desenvolvimento |
| `assistant_contingency_policy` **[ADR-014, proposto]** | **[Rev. IA]** ~~`finetuned_on_demand`~~ **[Rev. IA · Fallback]** renomeada para `assistant_fallback_policy`: `refuse` (padrão, fail-safe), `gemini_on_failure` (recomendada em produção) ou `gemini_on_failure_or_cold` (ADR-014, A2.4); valor de produção é decisão da F7 | `refuse` até a F7 | `refuse` |
| `llm_daily_quota_per_user`, `assistant_api_budget_daily_usd`, `assistant_api_budget_monthly_usd` **[Rev. IA, propostas]** | Cota por usuário e orçamento próprio do assistente (ADR-014, A1.5) | **[Rev. IA · Fallback]** 30 / **0,20 / 2,00 (provisório; o `finance-advisor` fecha)** | idem |
| `gemini_tier_probe_model` **[Rev. IA]** | **[Rev. IA · Fallback]** **Removida** (Neon fora, também como sonda). Substituída por `gemini_tier_check_method` (`none` \| `flex_probe` \| `billing_info`; padrão `none` = Gemini indisponível), `gemini_tier_check_ttl_s` (padrão 900, máximo 900, *lazy*) e `gemini_not_contributor_confirmed` (padrão `false`; Contributor excluído) | `flex_probe` ou `billing_info` | `none` |
| `circuit_failures`, `circuit_window_s`, `circuit_open_s` **[Rev. IA, propostas]** | Circuito (3 falhas em 60 s ou 1 persistente; aberto por 300 s). **[Rev. IA · Fallback]** Protege o **`healthai-llm`** (gatilho do fallback); o do Hydrogen segue a mesma regra | 3 / 60 / 300 | idem |
| `assistant_gemini_patient_context_enabled`, `assistant_data_mode` **[Rev. IA · Fallback]** | Gate organizacional do RIPD: libera contexto sintético de paciente ao Hydrogen (padrão `false`); modo de dados (`synthetic` obrigatório; fail-closed) | `false` / `synthetic` | idem |
| `gemini_paid_tier_confirmed` + `gemini_not_contributor_confirmed` **[Rev. IA · Fallback]** | Confirmação humana (tier pago **e** projeto fora do tier Contributor). Ambas `false` por padrão; sem as duas, o Hydrogen é indisponível | `true` só após a conferência no AI Studio | `false` |
| `request_deadline_s`, `min_generation_window_s`, `llm_generation_timeout_s`, `post_generation_reserve_s` **[ADR-012 Adendo 1, proposto]** | Divisão dos 60 s | 55 / 10 / 45 / 3 | idem |
| `database_url` | Conexão da aplicação | pooler do Supabase, modo transação | Postgres local em Docker |
| `database_direct_url` | Conexão para migrações e seed | conexão com sessão completa | Postgres local |
| `embedding_model` | Modelo de embeddings escolhido na ablação | embutido na imagem | idem |
| `corpus_version` | Versão ativa do corpus do RAG | definido | definido |
| `rag_min_score` | Corte mínimo de relevância | definido | definido |
| `exam_sla_days` | Prazo para alerta de exame pendente | definido | definido |
| `doctor_username`, `doctor_password` | Usuário médico de demonstração | segredo | `.env` local |

### Feature flags

| Flag | Efeito | Origem |
| :--- | :--- | :--- |
| `ASSISTANT_ENABLED` | Desligada: rotas do assistente respondem 501 (F0) e, a partir da F9, só o `auth` fica ativo. Nenhum recurso do assistente é inicializado | F0 |
| `ALLOW_BEARER_TRANSITION` | Aceita Bearer além do cookie, durante a migração do auth | F9 |
| Modo agente (tool calling) | Liga o modo agente na cadeia de perguntas; o padrão é o modo determinístico | F7 (nome ainda não definido) |

Regras: sem valor padrão inseguro para segredos (sem segredo configurado, o recurso não sobe); `.env.example` documenta todas as variáveis; segredos só nos cofres do GitHub Actions e do Cloud Run.

---

## 7. Serviços Externos e Implantação

| Serviço | Papel | Configuração relevante | ADR |
| :--- | :--- | :--- | :--- |
| **Cloud Run — backend** (`healthai-diagnostics`, us-central1) | API FastAPI: Fases 1 e 2 e o assistente | Público, 2 GiB, `min-instances 0`, `max-instances 2`, cobrança por requisição | — |
| **Cloud Run — `healthai-llm`** | Inferência do fine-tuned (`llama-server` em modo router, CPU). ~~Opcional e sob demanda~~ **[Rev. IA · Fallback]** **Serviço de produção do modelo padrão**: escala a zero, free tier, aquecido no cold start do backend (P-052); sustenta também a contingência do Hydrogen escolhido | Privado (IAM + ID token), 4 vCPU / 4 GiB, `max-instances 1`, escala a zero, só o modelo ativo em memória (`--models-max 1`), `ctx-size` fixo no preset de cada modelo | ADR-002 (Adendo 1) |
| **Cloud Storage** (`healthai-llm-models`) | GGUF dos finalistas (volume somente leitura do `healthai-llm`) e o objeto com a escolha do modelo ativo | us-central1, privado, lifecycle | ADR-002 |
| **Supabase (Postgres)** | Prontuário, auditoria, sugestões, alertas, checkpoints e vetores | Free tier, pooler em modo transação, RLS, keep-alive | ADR-011 |
| **Firebase Hosting** | Frontend Angular e rewrite `/api/**` para o backend (mesma origem) | Limite de 60 s, cookie `__session`, `no-store` | ADR-012 |
| **Gemini API (free tier)** | No legado: laudos e chat das Fases 1 e 2. **[Rev. IA]** Fora do assistente | Nunca recebe contexto de paciente do assistente; projeto separado do pago (ADR-010, G12, decisão pendente) | ADR-002 |
| **Gemini API (tier pago) [ADR-014, Adendo 1]** | ~~Modelo ativo~~ **[Rev. IA · Fallback]** **Fallback e candidato** `gemini-4-hydrogen-pgv` (sem Neon, nem como sonda; sem tuning); File Search só se o `-fs` for adotado (opcional) | Chave e projeto próprios; guarda de tier fail-closed; spend cap sugerido de **US$3** bruto/mês (o `finance-advisor` fecha), pré-pago sem recarga e orçamento próprio (ADR-010 G13/G14); sem estado no servidor (`store = false` se usar a Interactions API); só protocolos no store, nunca prontuário | ADR-014 |
| **OpenAI API** | Só no legado (fallback das Fases 1 e 2) | Fora do assistente | — |
| **OSRM** | Rotas da Fase 2 | Legado | — |
| **Artifact Registry / Cloud Build** | Imagens do backend e do `healthai-llm` | Só as 2 versões mais recentes | ADR-010 |
| **Hugging Face Hub** | Adapters, model cards e cópia dos GGUF | Offline; não participa da execução. **[Rev. IA · Fallback]** Recebe os adapters (repositório privado) também do Colab | ADR-001 |
| **Google Colab (AI Pro)** **[Rev. IA · Fallback]** | Treino opcional (HPO/estágios de um candidato inteiro) | 200 un./mês incluídas; L4 em fp32, TF32 off; sem execução em segundo plano; só dataset anonimizado/sintético; só adapters saem | ADR-001 (Adendo 2) |
| **GitHub Actions** | CI, deploy, keep-alive do Supabase | Deploy só com testes verdes | — |

### Diagrama

```mermaid
flowchart LR
    U["Médico / Admin<br/>(navegador)"]

    subgraph FB["Firebase Hosting · web.app"]
        SPA["Angular SPA"]
        RW["Rewrite /api/**<br/>limite de 60 s · cookie __session"]
    end

    subgraph CR["Google Cloud · us-central1"]
        subgraph BE["Cloud Run · backend FastAPI (público, escala a zero)"]
            MAIN["main.py<br/>lifespan + routers"]
            LEG["Legado: anamnesis · routes · admin<br/>inference · genetic · geo"]
            BOOT["assistant/bootstrap<br/>register_assistant · init_assistant_resources"]
            API["Routers do assistente<br/>auth · assistant · admin_models · admin_audit"]
            SVC["Services<br/>AssistantService · FlowService · ModelSelectionService"]
            CORE["Núcleo do assistente<br/>guardrails · cadeias LCEL · grafo LangGraph · auditoria"]
            ADP["Adaptadores<br/>repositórios · retriever · motores de resposta (AnswerEnginePort) · warmup · guarda de tier"]
        end
        LLM["Cloud Run · healthai-llm (privado, escala a zero)<br/>llama-server em modo router · CPU<br/>modelo padrão (fine-tuned) e candidatos"]
        GCS[("Cloud Storage<br/>GGUF dos finalistas<br/>+ escolha do modelo ativo")]
    end

    SUPA[("Supabase · Postgres<br/>prontuário · auditoria · checkpoints · pgvector")]
    GEM["Gemini API (free tier)<br/>só legado (Fases 1 e 2)"]
    GEMP["Gemini API (tier pago) · ADR-014 Adendo 1<br/>gemini-4-hydrogen-pgv (fallback e candidato)<br/>File Search opcional (-fs)"]
    ING["CLI de ingestão (offline, F6)"]

    U --> SPA
    SPA -- "rotas autenticadas (mesma origem)" --> RW
    RW --> MAIN
    SPA -. "endpoints públicos legados (direto no run.app)" .-> MAIN

    MAIN --> LEG
    MAIN --> BOOT
    BOOT --> API
    API --> SVC --> CORE --> ADP

    ADP -- "ID token · protocolo compatível OpenAI" --> LLM
    ADP -- "pooler em modo transação" --> SUPA
    ADP -- "lê e grava a escolha" --> GCS
    ADP -- "fallback ou escolha do admin, só com guarda de tier (≤ 15 min)" --> GEMP
    ING -- "trechos da corpus_version (pgvector)" --> SUPA
    ING -- "mesmos trechos, 1 documento por chunk_id" --> GEMP
    BOOT -. "aquecimento do fine-tuned ativo no cold start, P-052" .-> LLM
    LLM -- "volume somente leitura" --> GCS
    LEG -. "LLM legado" .-> GEM
```

---

## 8. Padrões de Projeto e Governança

### 8.1 Padrões adotados no código novo
- **Monólito modular** com **portas e adaptadores** no módulo do assistente; o legado mantém a organização atual em camadas (router → service → ml).
- **Repository Pattern** para todo acesso a banco; listagens sempre paginadas; índice em toda chave estrangeira.
- **Controllers finos:** recebem, chamam o service, devolvem o envelope.
- **Injeção por composição** no bootstrap (sem contêiner de injeção de dependência).
- **Regras clínicas determinísticas fora do LLM** (alertas, interações, guardrails); o LLM só redige.
- **Separação entre laboratório e produção:** `finetuning/`, `evaluation/`, `training_scripts/` e dados brutos ficam fora da imagem do backend.

### 8.2 Contratos de API
- Documentados em `.agents/docs/api_contracts/<entidade>.md` (o contrato do assistente sai na F9).
- Rotas novas: envelope `{data, meta}`, `snake_case`, status HTTP semânticos, erros `{error, code, trace_id}`, paginação com `limit` e `offset` e total em `meta`.
- Toda entrada validada por DTO Pydantic.

### 8.3 Documentação e comentários (padrão obrigatório para o Desenvolvedor)
- **Swagger/OpenAPI:** toda rota nova com `summary`, `response_model`, `responses` com os códigos de erro e `tags`; esquema de segurança do cookie declarado.
- **Docstrings:** todo módulo novo com docstring de topo dizendo o objetivo; toda função pública com docstring dizendo o que faz e por quê; regras de negócio citam o código `P-XXX`.
- **Sem `print()`** em código novo: log estruturado com `trace_id`, sem objetos inteiros e sem PII.
- **Frontend:** sem `any`; componentes visuais sem chamada de API; interfaces do contrato em `models/`.

### 8.4 ADRs da Fase 3

| ADR | Assunto | Dono |
| :--- | :--- | :--- |
| ADR-001 | Pool de triagem, finalistas, QLoRA, ambiente e HPO. **[Rev. IA · Fallback]** Adendo 2: Colab opcional em fp32 | `ai-specialist` |
| ADR-002 | Fine-tuned em produção no `healthai-llm` e contingência. **[Rev. IA]** Adendo 3 (**superado**) · **[Rev. IA · Fallback]** **Adendo 4 (2026-11-27): fine-tuned volta a ser o padrão em produção** | `architect` |
| ADR-003 | Prontuário e acesso do LLM aos dados | `architect` |
| ADR-004 | LangGraph e validação humana. **[Rev. IA]** Adendo 1: RAG adaptativo e checkpointer | `architect` |
| ADR-005 | Dataset e anonimização | `ai-specialist` |
| ADR-006 | Avaliação | `ai-specialist` |
| ADR-007 | Guardrails (F5) | `security` |
| ADR-008 | Auth por cookie HttpOnly (F9) | `security` |
| ADR-009 | Seleção do modelo por scorecard. **[Rev. IA]** Adendo 3: gates por IC95% superior, kappa júri × humano · **[Rev. IA · Fallback]** Adendo 4: scorecard v3 (fine-tuned padrão, `-pgv` selecionável, YAML a regravar) | `ai-specialist` |
| ADR-010 | Orçamento no free tier. **[Rev. IA]** Adendo 1 (superado nos valores) · **[Rev. IA · Fallback]** Adendo 2: linha B mínima (spend cap sugerido US$3) | `devops` |
| ADR-011 | Persistência no Supabase | `architect` |
| ADR-012 | API na mesma origem e orçamento de 60 s | `architect` |
| ADR-013 | Vetorização do RAG (F6) | `ai-specialist` |
| ADR-014 | Gemini (tier pago) como candidato escolhível, provider único, File Search e guarda de tier (proposto em 2026-11-21). Adendo 1 (2026-11-27, **superado** no que diz respeito ao padrão) · **[Rev. IA · Fallback]** **Adendo 2 (2026-11-27): fine-tuned padrão, Hydrogen fallback e candidato, sonda de tier sem o Neon (≤ 15 min), tetos mínimos** | `architect` |

Os ADRs 007, 008 e 013 são escritos nas fases indicadas, não na F0. O número 013 continua reservado para a vetorização da F6; por isso a mudança do Gemini usa o 014.
