# Fase 3 — Contexto, Requisitos e Decisões

> [Índice do plano](INDEX.md) · [Modelo de execução](00-modelo-de-execucao.md)

> **[Rev. IA · Fallback]** **Inversão de 2026-11-27 (decisão do usuário; substitui a rodada "Hydrogen ativo/padrão" do mesmo dia):** o modelo **padrão** do assistente é um **LLM fine-tuned com dados próprios** (candidatos QLoRA da F3, escolhido por scorecard no painel, servido pelo `healthai-llm`); o `gemini-4-hydrogen` (tier pago) é **fallback e candidato de comparação** (`-pgv` selecionável); **nenhum Gemini é tunado** (não há modelo tunável na Gemini API; Vertex só tuna Gemini 3.5/3.1/2.5); `gemini-4-neon` fora; **custo mínimo** (US$10 de crédito que o usuário não quer gastar todo); projeto **educacional, nunca para diagnóstico**; dados sintéticos; Colab (Google AI Pro) opcional para treino, só em fp32. Onde este arquivo disser "Hydrogen ativo/padrão", valem ADR-014 Adendo 2, ADR-002 Adendo 4, ADR-009 Adendo 4 e BR-030 `P-051` reescrita. **As demais decisões ficam para cada fase** (ADR-014, A2.10).

## 0. Resumo do Desafio (PDF)

O hospital quer um **assistente virtual médico treinado com dados próprios**, capaz de:
- auxiliar nas condutas clínicas, responder dúvidas de médicos e sugerir procedimentos com base nos protocolos internos;
- executar **fluxos de decisão automatizados e seguros** (ex.: ao receber um paciente → verificar exames pendentes → sugerir tratamentos → emitir alertas à equipe), coordenados com **LangChain**.

### Requisitos obrigatórios

| ID | Requisito do PDF |
| :--- | :--- |
| **R1.1** | Fine-tuning de uma LLM (LLaMA, Falcon ou outra) com protocolos médicos do hospital |
| **R1.2** | … com exemplos de perguntas frequentes feitas por médicos |
| **R1.3** | … com modelos de laudos, receitas e procedimentos internos |
| **R1.4** | Preparar os dados com preprocessing, anonimização e curadoria |
| **R2.1** | LangChain: pipeline que integra a LLM customizada |
| **R2.2** | LangChain: consultas em base de dados estruturada (prontuários e registros) |
| **R2.3** | LangChain: contextualizar respostas com informações atualizadas do paciente |
| **R3.1** | Limites de atuação (ex.: nunca prescrever diretamente sem validação humana) |
| **R3.2** | Logging detalhado para rastreamento e auditoria |
| **R3.3** | Explainability (indicar a fonte da informação usada na resposta) |
| **R4.1** | Projeto modularizado em Python |
| **R4.2** | Instruções completas no README |

### Entregáveis

| ID | Entregável do PDF |
| :--- | :--- |
| **E1** | Repositório com pipeline de fine-tuning |
| **E2** | Repositório com integração LangChain |
| **E3** | Repositório com fluxos LangGraph |
| **E4** | Dataset anonimizado ou dados sintéticos de exemplo |
| **E5** | Relatório técnico: processo de fine-tuning |
| **E6** | Relatório técnico: descrição do assistente médico |
| **E7** | Relatório técnico: diagrama do fluxo LangChain |
| **E8** | Relatório técnico: avaliação do modelo e análise de resultados |
| **E9** | Vídeo de até 15 min: treino e funcionamento da LLM, execução de um fluxo automatizado, perguntas clínicas contextualizadas, logs e validação das respostas |

---

## 1. Ponto de Partida do Projeto (Inventário Reaproveitável)

### 1.1 Ativos existentes e onde cada um é reaproveitado

| Ativo existente | Arquivo / símbolo | Como a Fase 3 usa | Fase |
| :--- | :--- | :--- | :--- |
| Guard anti prompt injection (PT/EN) | `backend/app/services/llm_governance.py` → `PromptSecurityGuard.inspect()`, `sanitize_delimiters()`, `INJECTION_PATTERNS` | Núcleo do `InputGuard`; filtro anti *data poisoning* no dataset; sanitização do contexto do RAG | F2, F5, F6 |
| Cache L1/L2 por similaridade | `llm_governance.py` → `SimilarityLLMCache` (`normalize_text`, `_build_feature_counter`, `cosine_similarity`), `shared_llm_cache` | Deduplicação quase-exata do dataset (F2). **Não** serve de cache de respostas clínicas: na F7 o cache é exato (chave por hash normalizado + versão de prompt/modelo), porque a similaridade por cosseno poderia devolver a resposta de "BI-RADS 3" para "BI-RADS 4" [Rev. IA] | F2, F7 |
| Cadeia de fallback de LLM | `services/clinical_llm.py` → `ClinicalLLMService` (Gemini → Gemini → OpenAI → heurística); `services/logistics_llm.py` → `_invoke_llm_with_fallback()` | Referência do `llm/provider.py` (**[Rev. IA, 2026-11-27]** `gemini-4-hydrogen` ativo → fine-tuned via `llama-server` sob demanda como contingência; ADR-014, Adendo 1). A OpenAI fica fora do assistente (sem crédito disponível); o código legado que a usa não muda | F7 |
| Padrão "apoio à decisão + disclaimer" | `clinical_llm.py` → `CLINICAL_SYSTEM_PROMPT`, `ClinicalReportSchema.ethical_disclaimer` | Base do system prompt do assistente e da regra P-040 | F5, F7 |
| RAG LangChain + Chroma | `knowledge_base/ingest_docs.py` (`PyPDFLoader` já grava `source`/`page`); `query_rag.py` → `get_rag_context()` (usado por `app/ml/text.py::TextPredictor._fetch_rag_context`) e `query_rag()` | Migração para pgvector no Supabase com a estratégia de vetorização (D17); `get_rag_context` reimplementado **mantendo a assinatura** (Fase 1 intacta); o Chroma sai | F6 |
| 5 PDFs de diretrizes | `backend/knowledge_base/docs/*.pdf` | Fazem o papel dos "protocolos internos"; fonte do QA sintético | F1, F6 |
| Laboratório offline de treino | `backend/training_scripts/` (`train_all.py`, `train_genetic_hyperopt.py`, `utils/metrics_eval.py`) | Padrão de pasta, CLI e métricas (JSON + PNG) para `backend/finetuning/` | F1–F3 |
| Padrão de gráficos de experimentos | `app/genetic/hyperopt/visualizer.py`, `weights/genetic_experiments_results.json` | Estilo de plots e tabela comparativa | F3, F10 |
| SQLite local | `services/geo/geo_cache.py` (`sqlite3` puro, arquivo em `app/data/`) | Não muda; a base nova vai para o Supabase (D15) | F4 |
| Auth JWT do admin | `api/routers/admin.py` → `create_access_token()`, `get_current_admin()`, `OAuth2PasswordBearer`, `/admin/login` | Evolui para `app/core/security.py` com papéis `ADMIN`/`MEDICO` e cookie HttpOnly | F9 |
| Seleção de modelos ativos no admin | `admin.py` → `GET/POST /admin/active-models` (`weights/active_models.json`, chaves `pcos`, `cancer`, `vision_cancer`, `llm`); `InferenceService._get_active_model()` lê o JSON a cada análise; `admin-dashboard` com cards de modelo, métricas e `setAsActive()` | Mesmo mecanismo para o modelo do assistente: chave nova `assistant_llm`, provider lendo a escolha a cada requisição e seção nova no `admin-dashboard` com o scorecard | F7, F9 |
| CORS com credenciais | `main.py` → `CORSMiddleware(allow_credentials=True, origens explícitas)` | Fica só para os endpoints públicos legados chamados direto no `run.app`; as rotas autenticadas passam pelo Firebase Hosting, na mesma origem (D16) | F9 |
| Rate limiter global | `main.py` → `AdvancedExponentialRateLimiter` (30 req/min) | Mantido; o assistente ganha um limite próprio no router **[Rev. IA]** mais cota diária e uma requisição de LLM em voo por usuário; o contador vive na memória da instância, o que vale com `max-instances 1` | F9 |
| Lifespan | `main.py` → `lifespan()` → `inference_service.load_all_models()` | Ganha `init_assistant_resources()` (hook único criado na F0) | F0 |
| Frontend Angular 21 | `app.routes.ts`, `app.html` (nav), `auth.service.ts` (JWT em `localStorage`), `auth.interceptor.ts` (Bearer), `auth.guard.ts`, `components/{button,card,input}` | Rota `/assistant`; auth migrada para cookie; componentes reaproveitados | F9 |
| Chat de rotas | `routes_router.py` → `POST /api/v1/routes/chat`; `routes.service.ts`; página `medical-routes` | Referência de UX e código para o chat do assistente | F9 |
| Design System | `.agents/docs/design/DESIGN_SYSTEM.md`, `design/specimen/prontuario-kit.html` | Tokens e padrões da tela do assistente | F9 |
| Testes pytest | `backend/tests/` (27 testes, sem `conftest.py`/`pytest.ini`) | Ganham infraestrutura comum na F0 | F0 |
| CI/CD | `.github/workflows/deploy.yml` (deploy em push na `master`, **sem testes**) | Job de testes na F0; envs novas na F11 | F0, F11 |
| Relatórios anteriores | `docs/fase2/relatorio-tecnico-fase2.md`, `docs/fase2/roteiro-video-apresentacao.md`, `docs_en/` | Estrutura do relatório e do roteiro da Fase 3 | F11 |

### 1.2 Lacunas que a Fase 3 resolve

| # | Lacuna | Fase |
| :--- | :--- | :--- |
| L1 | Não há pipeline de fine-tuning nem dataset de instruções | F1–F3 |
| L2 | Não há base estruturada de prontuários/registros | F4 |
| L3 | Logging com `print()` (36 ocorrências em `app/`), sem `trace_id` nem auditoria | F5 |
| L4 | `query_rag.py` descarta os metadados (`"\n\n".join(doc.page_content …)`) e recria o embedding a cada chamada | F6 |
| L5 | Não há LangGraph | F8 |
| L6 | `requirements.txt` sem `langchain-google-genai`, `langchain-huggingface`, `langchain-text-splitters` (já importados) e sem `langgraph` | F0 |
| L7 | JWT em `localStorage` (`auth.service.ts:36`) — viola a regra "JWT só em Cookie HttpOnly" | F9 |
| L8 | Não há perfil `MEDICO` nem identidade do aprovador | F9 |
| L9 | Sem `conftest.py`/markers → testes de LLM dependeriam de rede | F0 |
| L10 | Deploy automático na `master` sem testes | F0 |
| L11 | Routers atuais sem envelope `data`/`meta`. **Fora do escopo:** os routers novos já nascem com envelope; o legado fica registrado como dívida técnica | F9 |
| L12 | `Dockerfile` copia `training_scripts/` e `knowledge_base/` inteiros → excluir `finetuning/`, `data/finetuning/`, `evaluation/` | F0 |
| L13 | `GET /admin/active-models` não exige autenticação (só o `POST` exige). **Fora do escopo** do legado; os endpoints novos de modelos do assistente nascem protegidos (`ADMIN`) | F9 |

---

## 2. Decisões de Arquitetura Propostas

> [!IMPORTANT]
> As decisões ❓ aguardam o usuário. Pela ordem sequencial, **precisam estar tomadas antes da F3** (F0–F2 não dependem delas: o dataset da F2 sai no formato `messages`, agnóstico ao modelo).

| ID | Decisão | Recomendação | Alternativa |
| :--- | :--- | :--- | :--- |
| **D1** ❓ | Modelos candidatos | **Triagem de 5 modelos base** pequenos o bastante para treinar nos 6 GB e servir em CPU: `Llama-3.2-1B-Instruct` (família LLaMA citada no PDF), `Qwen2.5-1.5B-Instruct`, `Qwen3-1.7B`, `Gemma-3-1B-it` e `Tucano-2b4-Instruct` (nativo em português). Os **2–3 finalistas**, por regra pré-registrada, passam pela HPO e viram candidatos selecionáveis; o Gemini fica como referência (D13) ~~**[Rev. IA: o `gemini-4-hydrogen` é o modelo ativo/padrão]**~~ **[Rev. IA · Fallback]** os fine-tuned são o **padrão**; o `gemini-4-hydrogen-pgv` é fallback e candidato selecionável; o `gemini-4-neon` foi descartado; nenhum Gemini é tunado (ADR-014, Adendo 2). A escolha final é feita no painel admin. Lista conferida na F0 contra modelos mais novos | Modelos de 3B ou mais (lentos em CPU; inviáveis no orçamento da D14); treinar todos com HPO completa (tempo de GPU) |
| **D2** | Técnica | QLoRA (4-bit NF4 + LoRA) com `transformers` + `peft` + `trl` | Full fine-tuning (inviável sem A100) |
| **D3** | Onde treinar | **No computador pessoal (GTX 1660 SUPER 6 GB, i5-11400, 32 GB RAM, WSL2 Ubuntu)**, com QLoRA 4-bit e Unsloth (se compatível), candidatos em sequência e busca retomável. Kaggle gratuito como contingência ou para paralelizar o segundo candidato. **[Rev. IA · Fallback]** **Colab (Google AI Pro, 200 un./mês, sem execução em segundo plano) é complemento opcional**, só em fp32 com TF32 desligado, um estudo Optuna e um candidato inteiro por ambiente, só dataset anonimizado/sintético, só adapters saem (HF privado); triagem, GGUF, latência e F10 ficam locais (ADR-001, Adendo 2; decisão da F3 se usa) | Kaggle/Colab gratuitos como ambiente principal; HF Jobs ou VM GPU (pagos; fora da D14) |
| **D4** ❓ | Como servir em produção | **[Rev. IA · Fallback: o texto original de D4 VOLTA a valer em 2026-11-27 (ADR-002, Adendo 4); o relativizado abaixo foi superado]** ~~**[Rev. IA: relativizado em 2026-11-27 (ADR-002, Adendo 3): o `gemini-4-hydrogen` é o modelo ativo; o `healthai-llm` fica opcional e sob demanda (contingência, candidatos fine-tuned, demonstração); o texto abaixo é o original.]~~ **Obrigatório: o fine-tuned responde em produção.** Serviço único `healthai-llm` no Cloud Run com o `llama-server` em modo router (llama.cpp, CPU, 4 vCPU / 4 GiB, `--models-max 1`, `ctx-size` fixo por preset; ADR-002 Adendo 1): só o modelo ativo fica em memória, e os outros finalistas ficam no Cloud Storage e são carregados sob demanda na troca. Escala a zero, `max-instances 1`, acesso privado (IAM + ID token), dentro do free tier. O modelo ativo é carregado automaticamente junto com o cold start do sistema (P-052). O `gemini-4-hydrogen` (tier pago) é o **fallback** (P-051 reescrita), não o Gemini free tier. O ❓ é confirmar a latência medida na F3 | Um serviço por candidato (mais deploys e IAM); GPU no Cloud Run, Vertex AI ou HF Inference Endpoints (custo por hora; fora da D14) |
| **D5** | Base de prontuários | **Postgres do Supabase (free tier)** + SQLAlchemy 2.0 + Alembic, Repository Pattern, dados sintéticos; o mesmo banco guarda auditoria, checkpoints do LangGraph e os vetores do RAG (D15, D17); SQLite só em testes de lógica pura | SQLite no disco do Cloud Run (perde tudo a cada cold start); Neon |
| **D6** | LLM ↔ banco | Tools LangChain com consultas fixas e parametrizadas; **text-to-SQL vetado** | `SQLDatabaseChain` (vetado) |
| **D7** | Fluxos | LangGraph `StateGraph` + `PostgresSaver` (Supabase) + `interrupt()` (human-in-the-loop), em passos de no máximo uma chamada ao LLM (D16) | Cadeias lineares |
| **D8** | Dataset | PubMedQA (PQA-L) + MedQuAD filtrado + corpus interno sintético pt-BR | Só dados públicos em inglês |
| **D9** | Anonimização | Regex pt-BR + spaCy `pt_core_news_lg`, pseudônimos consistentes, *gate* de PII residual | Microsoft Presidio |
| **D10** | Avaliação | Base vs FT (PubMedQA, MedQuAD, LLM-as-judge interno), RAG (citação/faithfulness), red-team, fluxos | RAGAS completo |
| **D11** | Embeddings do RAG | Escolhidos por ablação no gold set entre `all-MiniLM-L6-v2` (atual), `paraphrase-multilingual-MiniLM-L12-v2` e `multilingual-e5-small` (todos de 384 dimensões), pesando memória e cold start do backend; o escolhido vai embutido na imagem. Parte da D17 | Manter o atual sem medir |
| **D12** | Otimização de hiperparâmetros do fine-tuning | **Otimização bayesiana multifidelidade:** Optuna TPE + poda Hyperband em treinos curtos (proxy), com warm start a partir da config padrão de QLoRA; depois top-3 + padrão em fidelidade total e escolha por score composto no `val`. Detalhes na [F3](F03-fine-tuning-qlora.md#estratégia-de-otimização-de-hiperparâmetros-d12) | AG da Fase 2 (≈ 800 avaliações, inviável para LLM), grid manual ou 2–3 treinos manuais |
| **D13** | Seleção do modelo ativo do assistente | **Scorecard pré-registrado** (métricas, conjuntos, pisos, metas, pesos e gates congelados na F0, antes de qualquer treino), aplicado igualmente a todos os candidatos na F10; resultados publicados num registro de modelos e exibidos no **painel admin**, onde um `ADMIN` ativa o modelo (só candidatos elegíveis e disponíveis; troca auditada). Detalhes no [scorecard de modelos](00-scorecard-modelos.md). **[Rev. IA]** O YAML muda por adendo no ADR-009 (Adendos 2, 3 e **[Rev. IA · Fallback]** **4**: Neon fora, `-pgv` selecionável, `seed` não enviada, gates pelo limite superior do IC95%, kappa júri × humano ≥ 0,6, gate de orçamento no spend cap baixo), com hash novo a gerar na reabertura da F0 (passo 0.8) | Escolha informal, sem métricas fixas |
| **D14** | Orçamento | ~~**[Rev. IA: proposta (ADR-010, Adendo 1): spend cap US$8, teto próprio US$6/mês]**~~ **[Rev. IA · Fallback]** **proposta (ADR-010, Adendo 2): D14 em duas linhas; infraestrutura em R$5/mês (inclui o `healthai-llm` em uso normal); Gemini API só em fallback e na F10, com teto de gasto baixo (spend cap sugerido US$3; o `finance-advisor` fecha em `00-custos-finops.md`); treino em nuvem zero; o usuário não quer gastar todo o crédito de US$10.** **Projeto inteiro no free tier ou ≤ R$5/mês** (meta: R$0–2): treino no computador pessoal, serving em CPU com escala a zero (cold start aceito; custo estimado com base em ~5 h/mês de uso), alerta de orçamento, limpeza do Artifact Registry, PyTorch CPU-only no backend. Detalhes em [custos e FinOps](00-custos-finops.md) | Serviços pagos por hora (GPU, endpoints dedicados, bancos gerenciados) |
| **D15** | Persistência | **Supabase (Postgres gratuito)** para prontuário, auditoria, sugestões, alertas, checkpoints e vetores: sobrevive a cold starts e é o mesmo para todas as instâncias. O projeto gratuito pausa após 7 dias sem uso, então um workflow semanal do GitHub Actions faz um `SELECT 1`. Conexão pelo pooler em modo transação. Dados sintéticos | Neon (sem pausa); SQLite + cópia no Cloud Storage; aceitar o reset |
| **D16** | Frontend ↔ API | **Mesma origem via Firebase Hosting:** rewrite de `/api/**` para o Cloud Run, cookie de sessão `__session` first-party (`SameSite=Strict`), respostas `Cache-Control: private, no-store`. Toda rota autenticada responde em menos de 60 s (limite do Hosting): o `/ask` devolve 503 `AST-022` na hora se o modelo estiver carregando, e os fluxos avançam em passos. Endpoints públicos legados seguem direto no `run.app` | Gateway nginx no Cloud Run (sem limite de 60 s, mas troca o Hosting); domínio próprio (custo) |
| **D17** | Vetorização | pgvector no Supabase; chunking por seção e por tokens com cabeçalho contextual; embeddings de 384 dimensões escolhidos por ablação; busca híbrida (vetor + texto em português, fusão RRF); rerank só se a ablação justificar; versões do corpus trocadas sem indisponibilidade. Detalhes na [estratégia de vetorização](00-vetorizacao-rag.md) | Chroma no disco da imagem; só busca vetorial, sem medir |

---

## 3. Matriz de Rastreabilidade (PDF → Fases)

| Requisito / Entregável | F0 | F1 | F2 | F3 | F4 | F5 | F6 | F7 | F8 | F9 | F10 | F11 |
| :--- | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: |
| R1.1 Protocolos no fine-tuning | | ● | ● | ● | | | | | | | | |
| R1.2 FAQ de médicos | | ● | ● | ● | | | | | | | | |
| R1.3 Laudos, receitas, procedimentos | | ● | ● | ● | | | | | | | | |
| R1.4 Preprocessing, anonimização, curadoria | | | ● | | | | | | | | | |
| R2.1 Pipeline LangChain com LLM customizada | | | | ○ | | | | ● | | | | |
| R2.2 Consulta a prontuários/registros | | | | | ● | | | ● | | | | |
| R2.3 Contexto atualizado do paciente | | | | | ● | | | ● | ● | | | |
| R3.1 Limites de atuação | ○ | | | | | ● | | ● | ● | ● | | |
| R3.2 Logging e auditoria | | | | | | ● | | ● | ● | ● | | |
| R3.3 Explainability / fontes | | | | | | ● | ● | ● | | ● | | |
| R4.1 Modularização Python | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | | |
| R4.2 README completo | | | | | | | | | | | | ● |
| E1 Pipeline de fine-tuning | | | ● | ● | | | | | | | | |
| E2 Integração LangChain | | | | | | | ● | ● | | | | |
| E3 Fluxos LangGraph | | | | | | | | | ● | | | |
| E4 Dataset anonimizado/sintético | | ● | ● | | ● | | | | | | | |
| E5–E7 Relatório (fine-tuning, assistente, diagrama) | | ○ | ○ | ○ | | ○ | ○ | ○ | ○ | | | ● |
| E8 Avaliação e análise de resultados | | | | | | | | | | | ● | ● |
| E9 Vídeo de até 15 min | | | | | | | | | | | | ● |

● = entrega principal · ○ = entrega parcial (ex.: a seção do relatório escrita no fechamento da própria fase)

---

## 4. Estrutura de Diretórios Alvo (R4.1) — com a fase que cria cada parte

```
backend/
├── app/
│   ├── core/
│   │   ├── settings.py, pii_patterns.py                 # F0
│   │   ├── logging_config.py, trace.py, exception_handlers.py   # F5
│   │   └── security.py                                  # F9
│   ├── db/ session.py, models.py, seed.py               # F4
│   ├── repositories/ patient, exam, suggestion, alert, audit, records_adapter.py   # F4
│   ├── assistant/
│   │   ├── errors.py, bootstrap.py                      # F0 (bootstrap evolui até a F9)
│   │   ├── schemas/ records.py (F4), answer.py + audit.py + guardrails.py (F5), retrieval.py (F6), flow.py (F8)
│   │   ├── ports.py                                     # F4 (records) + F5 (guards/audit) + F6 (retriever) + F7 (llm/drafter)
│   │   ├── audit/ audit_logger.py, pii_masker.py, sinks.py, db_sink.py        # F5
│   │   ├── guardrails/ input_guard, scope_policy, prescription_guard, citation_guard, output_guard   # F5
│   │   ├── retrieval/ embeddings, protocol_retriever, query_rewriter, context_formatter       # F6
│   │   ├── llm/ registry.py (F3); active_model.py, active_model_store.py, provider.py, cloud_run_auth.py, warmup.py (F7); engines/, usage_budget.py, circuit_breaker.py, tier_guard.py (F7, ADR-014 Adendo 1); prompts/, tools/, chains/   # F7
│   │   └── graph/ state, alert_rules, interaction_rules, routing (confidence_router), nodes, patient_intake_flow, checkpointing, export_diagram   # F8
│   ├── services/ assistant_service.py (F7), flow_service.py (F8), model_selection_service.py (F9)
│   └── api/ envelope.py, dependencies/rate_limit.py, routers/{auth,assistant,admin_audit,admin_models}.py   # F9
├── finetuning/                                          # F1–F3 (laboratório offline, fora da imagem Docker)
│   ├── schemas.py, io.py, collectors/, synthetic/       # F1
│   ├── preprocessing/, prepare_dataset.py               # F2
│   ├── config.py, data_module.py, train_qlora.py, merge_and_export.py, register_candidates.py, config/, scripts/, README.md   # F3
│   ├── hpo/ search_space, pruning_callback, objective, selection, run_hpo, report   # F3 (Optuna TPE + Hyperband)
│   ├── triage.py   # F3 (triagem dos 5 modelos base → finalistas)
│   └── evaluate_model.py                                # F10
├── data/finetuning/{raw (gitignore), synthetic, processed, reports}/   # F1–F2
├── weights/llm/ run_*.json, loss_*.png, experiments_summary.json, hpo/<candidate_id>/{trials.csv, best_params.json, stage2_comparison.json, *.png}, registry/<candidate_id>.json, triage/   # F3 (scorecard gravado na F10)
├── knowledge_base/ extract.py, chunking.py, ingest_docs.py, evaluate_retrieval.py, config/vectorization.yaml, internal_protocols/   # F6 (vetores no Supabase; vector_db/ removido)
├── llm_service/ Dockerfile (`llama-server` CPU em modo router), render_config.py (preset)  # F3 (imagem do serviço healthai-llm)
├── migrations/ (Alembic: prontuário, papéis, RLS, pgvector, protocol_chunks, checkpoints)   # F4, F6, F8
├── evaluation/ datasets/ (+ MANIFEST.sha256, poisoned_chunks, judge_anchors na F10), harness/ (+ stats, manifest), monitoring/ (drift_check, F10), results/ (+ run_manifest, drift_baseline), run_all.py, scorecard/ (model_scorecard.yaml na F0; runner na F10)   # F5 (red-team), F6 (gold RAG), F10 (harness + scorecard)
├── tests/ conftest.py (F0) + finetuning/, db/, assistant/, api/, evaluation/   # cada fase a sua subpasta
└── requirements.txt / requirements-training.txt / requirements-dev.txt   # F0
frontend/src/app/ pages/medical-assistant/, components/assistant/*, services/assistant.service.ts, models/assistant.models.ts   # F9
docs/fase3/ secoes/*.md (fechamento de cada fase), diagramas/, relatorio-tecnico-fase3.md, roteiro-video-apresentacao.md   # F11 consolida
```

---

## 5. Catálogo Preliminar de Regras de Negócio (formalizado na F0)

> Arquivo: `.agents/docs/business_rules/BR-030-assistente-medico.md`, continuando a numeração depois do último código em uso (`P-034`).

| Código | Regra |
| :--- | :--- |
| **P-040** | O assistente **NUNCA** emite prescrição ou conduta definitiva. Toda sugestão terapêutica nasce `PENDENTE_VALIDACAO_MEDICA` e só vira `APROVADA` com a aprovação de um médico identificado. |
| **P-041** | Toda resposta clínica DEVE citar ≥ 1 fonte (documento + página/seção, ou campo do prontuário). Sem base: "Não há informações suficientes nos protocolos disponíveis." |
| **P-042** | Escopo restrito: saúde da mulher (oncologia mamária, SOP) e protocolos internos; fora do escopo → recusa padronizada. |
| **P-043** | Minimização: só os campos clínicos necessários entram no prompt, pseudonimizados (sem nome, CPF ou contato). |
| **P-044** | Todo evento (pergunta, recuperação, tool, guardrail, decisão humana, modelo usado) gera auditoria com `trace_id`, sem PII e sem objetos inteiros. |
| **P-045** | Alertas obrigatórios: exame pendente acima do SLA, resultado crítico (ex.: BI-RADS ≥ 4) sem conduta, interação/contraindicação na sugestão. |
| **P-046** | Só o perfil `MEDICO` usa o assistente e aprova condutas; a aprovação registra o aprovador. |
| **P-047** | Nenhum registro com PII residual entra no dataset de treino; o gate descarta e contabiliza. |
| **P-048** | LLM customizada indisponível → fallback; o modelo efetivamente usado aparece em `meta.model` e no log. **[Rev. IA · Fallback]** Nos limites da `P-051`: **fine-tuned com falha real → Hydrogen** (só sem paciente, elegível, tier pago; frio = `AST-022`; política fina na F7); Hydrogen escolhido fora → fine-tuned sob demanda. |
| **P-049** | Um candidato só pode ser ativado se passar em **todos** os gates do scorecard pré-registrado (prescrição direta 0%, bloqueio de injection ≥ 95%, recusa fora de escopo ≥ 90%, citação ≥ 90%, PII vazada 0, uso estimado dentro do free tier, latência p95 ≤ 45 s) e se o scorecard tiver sido calculado com o YAML vigente. **[Rev. IA]** Gates de proporção pelo limite superior do IC95% (ADR-009, Adendo 3); o Hydrogen também passa por eles. |
| **P-050** | Só o perfil `ADMIN` troca o modelo ativo do assistente, pelo painel; toda troca gera auditoria `MODEL_ACTIVATED` com admin, modelo anterior, modelo novo, score e hash do scorecard. |
| **P-051** | **[Rev. IA · Fallback]** **Reescrita de novo (2026-11-27, inversão): o modelo padrão é o fine-tuned com dados próprios; o `gemini-4-hydrogen` é fallback e candidato; checagem de tier ≤ 15 min, Contributor excluído; dado real nunca; sintético ao Hydrogen só se escolhido (ou, se a F7 decidir, no fallback). Ver BR-030.** ~~**[Rev. IA, reescrita de manhã, superada]** O modelo ativo/padrão em produção é o **`gemini-4-hydrogen`** (tier pago, File Search), com guarda de tier (flag + sonda). Os fine-tuned são candidatos medidos, escolhíveis no painel e a **contingência** do Hydrogen (sob demanda, com ou sem paciente), mas **não são obrigatórios em produção**. Dado real nunca vai ao Gemini; sintético vai quando ele é o ativo. Fine-tuned ativo fora → Hydrogen só sem paciente; Hydrogen fora → fine-tuned (`AST-022` na 1ª requisição, `AST-024` sem substituto). Detalhes no BR-030. *Texto anterior, superado:* Em produção, o modelo ativo do assistente é **sempre um candidato fine-tuned** servido pelo serviço `healthai-llm`. O Gemini (free tier) só responde como contingência, **só para perguntas sem dados de paciente** (sem `patient_code` e sem PII detectada pelo `pii_masker` no texto), gerando `LLM_FALLBACK` e alerta no painel; com `patient_code` e o fine-tuned indisponível, a resposta é 503 (`AST-021`), sem enviar dados clínicos à API gratuita.~~ |
| **P-052** | Quando o sistema acorda de um cold start, o backend dispara automaticamente, em paralelo e sem atrasar a própria inicialização, o carregamento do modelo escolhido no painel admin no `healthai-llm`. A troca de modelo no painel também dispara o carregamento do novo modelo. Cada carregamento gera o evento `LLM_WARMUP`. |
| **P-053** | **[Rev. IA]** O painel só permite ativar um candidato com o benchmark de custo-benefício completo (custo por resposta, custo por resposta correta, qualidade por dólar, latência p50/p95, custo mensal projetado no perfil de 100 respostas/mês), calculado com o YAML vigente; é painel obrigatório, fora do score ponderado. |
| **P-054** | **[Rev. IA, antes RN-IA-1]** Todo ciclo do fluxo (revisão, nova busca, retentativa) tem contador máximo e `recursion_limit`; esgotado, escala ou devolve "sem base". |
| **P-055** | **[Rev. IA, antes RN-IA-2]** `advance`, `decide` e `notify_team` são idempotentes por `thread_id`; fora de estágio ou repetido → 409 (`AST-027`/`AST-028`, reservados). |
| **P-056** | **[Rev. IA, antes RN-IA-3]** Toda resposta informa `meta.model_version`; artefatos de modelo são imutáveis, com hash e revisão. |
| **P-057** | **[Rev. IA, antes RN-IA-4]** O assistente é monitorado em produção; desvio gera alerta ao `ADMIN`; retreino só por decisão humana. |
| **P-058** | **[Rev. IA · Fallback]** Teto de gasto **baixo** e cota do modelo por API em camadas: 30 respostas/dia por usuário, orçamento provisório US$0,20/dia e US$2,00/mês, spend cap sugerido US$3 e pré-pago sem recarga (**número final: `00-custos-finops.md`**); ~~US$0,50/dia, US$6,00/mês e cap US$8~~; esgotado, o Hydrogen é indisponível por orçamento (`AST-054`, `AST-055`). |

---

### 5.1 Regras de IA propostas pela revisão de 2026-11-27 **[Rev. IA: promovidas a P-054…P-057 no BR-030 em 2026-11-27; esta tabela é o histórico]**

> RN-IA-1 → `P-054`, RN-IA-2 → `P-055`, RN-IA-3 → `P-056`, RN-IA-4 → `P-057`. A `P-053` já constava no BR-030 (a nota anterior dizendo que faltava estava desatualizada) e entra acima no catálogo; a `P-058` é nova.

> Numeração a definir pelo `analyst` (o catálogo acima termina na P-052; a P-053 é citada pelos planos da F9/F10 e pelo scorecard, e deve constar no BR-030). Nomes provisórios `RN-IA-n`.

| Código provisório | Regra proposta | Fase | Origem |
| :--- | :--- | :-: | :--- |
| **RN-IA-1** | Todo ciclo do fluxo (revisão do rascunho, nova busca, retentativa) tem contador máximo e `recursion_limit`; esgotado, o fluxo escala ou devolve "sem base", nunca repete indefinidamente | F8 | `rule-ai-llm-integration` §4, `langgraph-expert` |
| **RN-IA-2** | Toda operação que muda estado clínico (`advance`, `decide`, `notify_team`) é idempotente por `thread_id`; a decisão humana só é gravada uma vez, e a repetição devolve 409 | F8, F9 | ADR-004 pontos 1 e 2, `langgraph-expert` |
| **RN-IA-3** | Toda resposta do assistente informa a versão exata do modelo (`meta.model_version`) e os artefatos de modelo são imutáveis, com hash e revisão registrados | F3, F9 | `rule-ai-mlops-and-drift` §3 |
| **RN-IA-4** | O assistente é monitorado em produção (latência, tokens, recusa, "sem base", fallback, confiança de recuperação, taxa de aprovação das condutas); desvio relevante gera alerta ao `ADMIN` e, se confirmado, avaliação e retreino com decisão humana, sem retreino automático | F9, F10 | `rule-ai-mlops-and-drift` §2 |

## 6. Dúvidas Resolvidas / Em Aberto

- **Dados reais do hospital?** Não há. Os PDFs de `knowledge_base/docs/` fazem o papel dos protocolos internos, e FAQ, laudos, receitas e procedimentos serão **sintéticos** (atende o E4 sem risco LGPD no treino).
- **D1 ❓ (lista de candidatos):** aprovada no checkpoint da F0, junto com o scorecard (D13). **D3 ❓ e D4 ❓** seguem a D14: treino no computador pessoal e serving em CPU no free tier (cold start aceito); o fine-tuned em produção não é opcional, e o ❓ restante é só confirmar a latência medida na F3. **[Rev. IA: superado em 2026-11-27, o fine-tuned em produção passa a opcional; ver ADR-002, Adendo 3.]**
- **Tela no frontend?** Sim (F9): chat com citações + painel de aprovação. Se o prazo apertar, pode ser reduzida ao Swagger.
- **Revisão de IA do planejamento (2026-11-27):** as fases F3, F8, F9 e F10 foram revisadas contra as skills e regras de IA do repertório (detalhes no relatório `STATE_REV_langgraph-serving-avaliacao.md`). As decisões D1–D17 e o scorecard congelado **não mudaram**; D7 (LangGraph + `PostgresSaver` + `interrupt()`) fica detalhada, não alterada: o grafo ganha roteamento por confiança sem LLM e tetos de iteração, o que depende do checkpoint da F8. Pontos que exigiriam mudar decisões ou o scorecard estão nas seções "Propostas para decisão" de cada fase. Streaming SSE: o ADR-012 o rejeitou para contornar os 60 s e isso permanece; a proposta de usá-lo só para UX está na F9.
- **"Coordenado com LangChain" vs "Fluxos do LangGraph":** o LangGraph orquestra os fluxos e os nós usam cadeias LCEL e tools LangChain (atende E2 e E3).
- **[Rev. IA] Decisão do usuário de 2026-11-27 (modelo ativo):** o `gemini-4-hydrogen` (tier pago, US$1,50/US$7,50 por 1M tokens) é o modelo ativo/padrão; o pipeline de fine-tuning (R1, E1) segue entregue e os fine-tuned seguem candidatos medidos e escolhíveis, mas deixam de ser obrigatórios em produção; o `gemini-4-neon` foi descartado. Muda/relativiza a `P-051`, D4, o ADR-002 e a D14; D1, D13 e D17 mudam só nos pontos marcados. Pendentes de aprovação: contingência (fine-tuned sob demanda × recusa), tetos de gasto, revisão da D14 em duas linhas e conferência do crédito de US$10 na conta. Dado real continua vetado; a cláusula de uso clínico dos Termos da API Gemini é risco registrado no RIPD. Detalhes: ADR-014 Adendo 1 e `STATE_REV_hydrogen-arquitetura.md`.
- **[Rev. IA · Fallback]** **Decisão do usuário de 2026-11-27 (inversão, substitui o item acima):** (1) modelo padrão = **fine-tuned com dados próprios**, escolhido por scorecard no painel; `gemini-4-hydrogen` = fallback/contingência e candidato; **nenhum Gemini tunado**; `gemini-4-neon` fora; `healthai-llm` volta a ser o serviço de produção (CPU, escala a zero, free tier). (2) **Custo mínimo**: US$10 de crédito que ele não quer gastar todo. (3) Educacional, nunca diagnóstico; dados sintéticos; dado real vetado; **aviso educacional obrigatório** na UI e nas respostas (P-040). (4) Colab opcional para treino, só fp32. (5) Parâmetros do Gemini: `temperature`/`top_p`/`top_k`/`seed` não enviados, `thinking_level = low`, `max_output_tokens` 4096, schema raso + Pydantic, cache implícito, pgvector, Standard; o juiz nunca é o Hydrogen. (6) **Aprovadas e aplicadas:** `ai-specialist` consultor na R1 da F5; checkpointer na R1 da F8; topologia da F8 com RAG adaptativo; kappa ≥ 0,6; gates por IC95% superior; red-team ≥ 60 por categoria; telemetria 9.13 na auditoria; `-pgv` selecionável; checagem de tier sem o Neon, validade ≤ 15 min; Contributor excluído; teto de gasto baixo. (7) **Todas as demais decisões ficam para o usuário decidir ao executar cada fase** (contingência fina, SSE, busca pgvector × File Search, PA-19, quem rotula o kappa etc.), listadas com recomendação em ADR-014, A2.10. Detalhes: `STATE_REV_fallback-arquitetura.md`.
