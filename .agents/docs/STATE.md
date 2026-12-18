# Status Atual do Desenvolvimento (Context Window)

Este documento é mantido exclusivamente pelo **Orquestrador**. Ele serve como uma memória persistente do estado exato onde a conversa e a funcionalidade se encontram, prevenindo que as diretrizes se percam em contextos (prompts) longos.

## Tarefa em Andamento — Fase 3 (planejada em 2026-11-07; F0 iniciada em 2026-11-13)
- **Feature/Entidade:** Fase 3 — Assistente Médico Personalizado (Fine-tuning + LangChain + LangGraph)
- **Plano Mestre:** `.agents/docs/plans/INDEX.md` (v3 — um arquivo por fase em `.agents/docs/plans/F00…F11`; fases **sequenciais**, paralelismo só entre agentes dentro de cada fase, em rodadas com arquivos exclusivos)
- **Triagem:** T1 (Full-Stack + IA + PII). Os agentes são escolhidos fase a fase (matriz em `.agents/docs/plans/00-modelo-de-execucao.md`); o `product-owner` não é acionado (backlog já fatiado).
- **Etapa Atual do Fluxo:** **F0 concluída em 2026-11-21**; próxima fase: **F1 — Coleta e Geração do Corpus** (`.agents/docs/plans/F01-corpus.md`). Decisões consolidadas em `.agents/docs/KNOWLEDGE_GRAPH.md`.
- **Branch de integração planejada:** `feature/fase3` (uma branch por fase, mesclada ao fim de cada uma; nada direto na `master`).

### Fases (uma de cada vez)
| Fase | Agentes acionados | Checkpoint | Status |
| :--- | :--- | :-: | :--- |
| F0 Fundação | analyst, architect, ai-specialist, privacy-officer, devops, tester, developer, reviewer (+ finance-advisor de apoio na R1) | ✓ | ✅ Concluída em 2026-11-20 (pendências de nuvem com o usuário) |
| F1 Corpus | ai-specialist, tester×2, developer×2, reviewer | — | ⏳ |
| F2 Anonimização e curadoria | privacy-officer, ai-specialist, tester×2, developer×2, reviewer | ✓ | ✅ Concluída em 2026-11-27 (325 registros; pendente R6/merge) |
| F3 Fine-tuning QLoRA + HPO (Optuna) por candidato + triagem de 5 modelos + serviço único `healthai-llm` (troca sob demanda, aquecimento automático) | ai-specialist, tester×2, developer×3, devops, security, reviewer | — | 🔄 Em andamento (iniciada em 2026-11-29; treino planejado no Colab com 2 contas AI Pro) |
| F4 Prontuário (Supabase) | dba, architect, privacy-officer, security, tester×2, developer×2, reviewer | ✓ | ⏳ |
| F5 Segurança e auditoria | security, architect, privacy-officer, tester×2, developer×2, reviewer | — | ⏳ |
| F6 RAG: vetorização e busca híbrida (pgvector) | ai-specialist, dba, security, tester×2, developer×2, reviewer | — | ⏳ |
| F7 Assistente LangChain | ai-specialist, security, privacy-officer, tester×2, developer×2, reviewer | — | ⏳ |
| F8 Fluxos LangGraph | architect, ai-specialist, tester×2, developer×2, reviewer | ✓ | ⏳ |
| F9 API, auth e UI | architect, designer, security, privacy-officer, tester×2, developer×2, ux-reviewer, reviewer | ✓ | ⏳ |
| F10 Avaliação + scorecard dos candidatos | ai-specialist, tester, developer×2, ai-governance-auditor, reviewer | ✓ (escolha do modelo no painel) | ⏳ |
| F11 Documentação e release | devops, developer, orchestrator, reviewer | — | ⏳ |
## F0 — Execução (Fundação, Governança e Infraestrutura de Testes)
- **Plano da fase:** `.agents/docs/plans/F00-fundacao.md` · **Triagem:** T1 (Full-Stack + IA + PII), só as etapas 1, 2, checkpoint, 3, 4 e 5 (CI) que a F0 exige.
- **Branch:** `feature/fase3-f0-fundacao`, criada de `feature/fase3`, criada da `master` (`fa08e23`). Ambas locais, sem push. A alteração local do usuário em `AGENTS.md` segue intocada e fora dos commits.
- **Estados isolados da rodada:** `.agents/docs/STATE_F0_<agente>.md` (mesclados aqui ao fim de cada rodada).

| Rodada | Quem | Estado |
| :--- | :--- | :--- |
| R1 (Etapas 1–2) | `analyst`, `architect`, `ai-specialist`, `privacy-officer`, `devops`, `finance-advisor` (apoio) | ✅ Concluída em 2026-11-20 neste computador (reexecutada do zero em 2026-11-16 por decisão do usuário; as entregas parciais do outro computador devem ser descartadas). Entregas: BR-030, GLOSSARY, RIPD, ADR-001…006, 009…012, ARCHITECTURE.md, scorecard (hash inicial `644f5b02…ad27`, substituído no checkpoint pelo vigente `4236cf76…2a04`), requirements (27 testes verdes em venv limpo, Python 3.12.1), CI com job `test`, keep-alive a cada 3 dias, compose dev, runbook `tasks/F0-runbook-infra.md`. Estados isolados em `STATE_F0_*.md` |
| Checkpoint | Orquestrador → usuário (D1, D13, D3, D4, D14, D15, D16 + ações na nuvem) | ✅ Aprovado em 2026-11-20 (recomendações do Orquestrador, ver "Decisões do checkpoint F0") |
| R2 (Etapa 3) | `tester`, `developer` | ✅ 2026-11-20: `app/core/{settings,pii_patterns}.py`, `app/assistant/{errors,bootstrap}.py`, 2 linhas no `app/main.py`, `pytest.ini`, `conftest.py`, 269 testes novos |
| R3 (Etapa 4) | `reviewer` ∥ `tester` | ✅ APROVADO COM RESSALVAS; I-1 (semente só no teste do VRP), I-2 (`AST-050`) e I-3 (teste de configuração inválida) corrigidos pelo Orquestrador; I-4: hash versionado em `model_scorecard.sha256`, `.agents/` segue fora do git. Venv limpo: 298 passed, 1 skipped, 5/5 execuções estáveis; stub real 501 `AST-050`; cold start local 7,5 s |
| R4 (Fechamento) | Orquestrador | ✅ 2026-11-20: 11 commits atômicos na `feature/fase3-f0-fundacao`, merge em `feature/fase3`, push das duas branches. CI no GitHub verde na `feature/fase3` (run 44781593316); prova do bloqueio com teste quebrado (run 44780797129: job `test` falhou, deploys pulados; branch descartável apagada). Imagem Docker auditada (4,13 GB, sem libs de treino nem dados). Testes de integração com pgvector: 2 passed. Passo 0.9 (A8, A9, A10 local) executado: ver `STATE_F0_smoke-gpu.md` |

## F1 — Execução (Coleta e Geração do Corpus) · iniciada em 2026-11-27
- **Plano:** `.agents/docs/plans/F01-corpus.md` · **Triagem:** T1 parcial (IA, sem PII real: dados públicos + sintéticos com PII fictícia), sem checkpoint, Etapas 2, 3 e 4.
- **Branch:** `feature/fase3-f1-corpus`, criada do HEAD de `chore/update-ai-agents-skills` (contém F0 R5: scorecard v3 e settings; `feature/fase3` é ancestral). Estados isolados: `STATE_F1_<agente>.md`.
- **Acionados:** ai-specialist, tester×2, developer×2, reviewer. **Pulados:** PO/analyst (sem escopo novo), architect (ADR-005), dba, privacy-officer (auditoria na F2), security, designer/ux-reviewer, devops (nada publicado).
- **Rodadas:** R1 ⏳ (ai-specialist: schema, prompts, templates) · R2 · R3 · R4 · R5 · R6.

### Mudança de escopo pós-F0 (pedida pelo usuário em 2026-11-21) — Gemini escolhível com tier pago
Triagem: T1 parcial (só Etapa 2 + checkpoint; sem código nesta rodada). Agentes: `finance-advisor`, `analyst`, `privacy-officer`, `architect` (onda 1) e `ai-specialist` (onda 2). Pulados: `product-owner`, `dba`, `designer`/`ux-reviewer` (UI só na F9), `security` (entra na F5/F7), `tester`/`developer` (sem código).
1. **Gemini deixa de ser só referência/contingência e passa a candidato escolhível no painel admin**, ao lado dos fine-tuned locais, decidido por métricas e benchmarks no scorecard (F10).
2. **Modelos Gemini:** `gemini-4-hydrogen` (US$1,50/US$7,50 por 1M tokens entrada/saída, segundo o post de lançamento do Google) e `gemini-4-neon` (US$3/US$15). Recomendação do Orquestrador: **permitir os dois** como candidatos; a escolha entre eles e os locais sai do benchmark. Ambos aparecem na `models.list` da chave do projeto (2026-11-21).
3. **Tier pago obrigatório para o Gemini** (no tier gratuito o Google pode usar prompts e respostas para melhorar produtos e há revisão humana). Com tier pago, dado de paciente **sintético** pode ir ao Gemini quando ele for o modelo ativo; dado real continua vetado em qualquer fase.
4. **RAG do Gemini:** Gemini + File Search (RAG gerenciado do Google sobre os mesmos protocolos). Os locais seguem com pgvector (F6). A F10 compara o sistema completo e a ablação Gemini + pgvector, para separar o efeito do modelo do efeito da busca.
5. **Benchmark de custo-benefício além das métricas pré-definidas** (pedido do usuário): custo por resposta, custo por resposta correta, qualidade por dólar, fronteira de Pareto qualidade × custo × latência, custo mensal projetado no perfil de uso, tokens por resposta (incluindo thinking).
6. **Impacto a decidir no checkpoint:** o teto D14 (R$5/mês) não comporta o Gemini pago como modelo ativo nem a avaliação da F10; o usuário tem US$10/mês de crédito no GCP (confirmar se cobre o Gemini API).
7. Scorecard congelado (`4236cf76…`): muda por adendo no ADR-009 e hash novo; nenhum candidato foi avaliado ainda.
8. **Cláusula de uso clínico conferida pelo Orquestrador em 2026-11-21** (Termos Adicionais da API Gemini, https://aistudio.google.com/docs/terms, seção "Uso Proibido", versão em português): *"Você não pode usar os Serviços na prática clínica, para oferecer orientação médica ou de qualquer maneira que seja supervisionada ou que exija aprovação de uma agência reguladora de dispositivos médicos."* Resolve o [A CONFIRMAR] do RIPD 21.3 (texto integral). Opções O1–O4 do `privacy-officer` vão ao checkpoint.

### Revisão dos planos com as skills de IA (pedida pelo usuário em 2026-11-27)
Triagem: T1 parcial, só Etapa 2, sem código. Acionados: `ai-specialist` ×2 em paralelo, com arquivos exclusivos. Pulados: PO, analyst, dba, designer/ux-reviewer, security/privacy (sem superfície nova nesta rodada), tester/developer (sem código).
- **Instância 1** (F05, F06, F07, `00-vetorizacao-rag`): `STATE_REV_ia-llm-rag.md`. **Instância 2** (F03, F08, F09, F10, `00-modelo-de-execucao`, `00-contexto-e-decisoes`): `STATE_REV_langgraph-serving-avaliacao.md`.
- D1–D17 e scorecard intactos. Cache clínico exato (não por cosseno); checkpointer do LangGraph persistente (decisão síncrono × assíncrono na R1 da F8, pois o `bootstrap.py` roda em thread daemon).
- **Aguardam decisão do usuário:** SSE no `/ask` (spike de 1 h no Hosting); adendo no ADR-009 (gates pelo IC95% e concordância juiz × humano); adendo no ADR-004 (diagrama da F8); e as 6 propostas do relatório da instância 1 (streaming, `ai-specialist` consultor na F5, cache L2/resumo por LLM, MMR, Dual LLM, temperatura com thinking no Gemini 4).
- **Pendências de consistência:** `settings.py` usa `gemini-3.8-flash` (ADR-014 fala em Gemini 4); P-053 falta no catálogo/BR-030; reservar `AST-027/028`; `db/knowledge_base.md` precisa das colunas novas da F6.

### Fine-tuned padrão + Hydrogen fallback; F0 fechada (decidido pelo usuário em 2026-11-27, SUBSTITUI a seção "Hydrogen como LLM ativo" abaixo)
Triagem: T1 parcial; Etapa 2 (planejamento) + R5 da F0 (Etapas 3 e 4). Acionados: `ai-specialist` ×3 (Colab/Gemini, planos, alinhamento), `architect`, `finance-advisor`, `privacy-officer`, `tester`, `developer`, `reviewer`. Pulados: PO, analyst, dba, designer/ux-reviewer, security dedicado, devops (sem release).
- **Decisões do usuário:** LLM treinada com dados próprias é o padrão; Hydrogen só fallback (tuning impossível); crédito de US$10 com custo mínimo; projeto educacional; parâmetros do Gemini determinados; demais decisões ficam para cada fase.
- **Colab:** AI Pro dá 200 unidades/mês, sem execução em segundo plano; complemento opcional (HPO dos finalistas e `tucano-2b4` se estourar tempo), fp32, só adapters saem. Decisão de usar ou não: fim da R4 da F3.
- **Gemini (Hydrogen):** sem temperature/top_p/top_k/seed; `thinking_level=low`; `max_output_tokens` 4096; schema raso + Pydantic; cache implícito; pgvector; Standard.
- **Custo:** operação ≈ US$0,31/mês; F10 ≈ US$1,5 (US$2,0 com margem); projeto ≈ US$3. Spend cap Gemini US$1,50 (US$3,00 no mês da F10). Cotas: Hydrogen 5/dia/usuário, US$0,10/dia, US$0,50/mês; fine-tuned 15/dia/usuário e 40/dia global.
- **F0 R5 (código):** `settings.py` fail-safe, scorecard **v3** (hash `2bd95f82…e2222`, ADR-009 A4.5), 433 testes verdes (1 pulado: Postgres de integração). Reviewer: **APROVADO**, sem bloqueador. **Nada commitado.** Sugestões abertas: S1 (comentário do topo de `settings.py` sobre o Neon), S2 (renomear `budget.gemini_spend_cap_usd`), S3 (validar diário ≤ mensal).
- **Com o usuário (F0):** ações de nuvem do runbook A0–A7 e A10; A1–A6 do RIPD (aceite do risco do fallback, reconferir termos do Google e a cláusula clínica integral, atestar chaves/logs, atestado do Colab antes do 1º treino, não publicar dataset/adapters, texto do aviso); confirmar se o crédito de US$10 é único ou mensal e se cobre a Gemini paga; `AGENTS.md` aparece deletado no stage e no `.gitignore` (confirmar se é intencional).
- **Decisões de cada fase (com recomendação nos ADR-014 A2.10 e STATE_REV_fallback-arquitetura):** política fina de fallback, busca pgvector × File Search, PA-19, quem rotula o kappa, SSE, uso do Colab, tolerância do smoke de paridade, número final do teto de gasto.
- **Próxima fase:** F1 — Coleta e Geração do Corpus.

### (Superado) Hydrogen como LLM ativo (decidido pelo usuário em 2026-11-27)
Triagem: T1 parcial, só Etapa 2, sem código. Acionados: `architect` (ADRs, BR-030, custos, contexto, scorecard, F05, F09, modelo de execução), `ai-specialist` (F03, F06, F07, F08, F10, vetorização), `privacy-officer` (adendo 1.3 no RIPD). Pulados: PO, analyst, dba, designer/ux-reviewer, security, tester/developer (sem código).
- Relatórios: `STATE_REV_hydrogen-arquitetura.md`, `STATE_REV_hydrogen-ia.md`, `STATE_REV_hydrogen-privacidade.md`. Aprovadas e aplicadas: `ai-specialist` na F5, checkpointer decidido na R1 da F8, topologia da F8, kappa ≥ 0,6, gates por IC95% superior, red-team ≥ 60 por categoria, telemetria 9.13. Adiadas: SSE, cache L2, MMR, Dual LLM, réplicas, MLflow, over-refusal como gate, expiração de fluxos, histórico, thinking_level.
- **Decisões do usuário pendentes:** (1) contingência (fine-tuned sob demanda × 503 `AST-024`); (2) tetos propostos: 30 resp./dia/usuário, US$0,50/dia, US$6/mês, spend cap US$8; (3) confirmar na conta GCP que o crédito de US$10 cobre a Gemini API; (4) busca do Hydrogen: pgvector × File Search; (5) cláusula de uso clínico: O1 + plano O3 (Vertex); (6) risco de leitura do PDF ("treinado com dados próprios"): ativar o fine-tuned no painel durante o vídeo; (7) sonda de tier sem o Neon e exclusão do tier Contributor; (8) quem rotula 60–80 notas humanas (kappa); (9) PA-19 e reprovação de gate pelo Hydrogen; (10) bloquear × mascarar PII, alias `PACIENTE_ATUAL`, chaves paga/gratuita em projetos separados, acionar `ai-governance-auditor` antes da F7.
- **Pendências de consistência:** YAML do scorecard e ADR-009 ainda trazem o Neon (hash novo na implementação); `settings.py` (`gemini-3.8-flash`) fica para a F7; F4 precisa da coluna `data_origin`; allowlist da F5 precisa de `entity_types`/`entity_count`/`block_reason`; validade da checagem de tier (ADR-014: 6 h × RIPD: 15 min); `finance-advisor` recalcular o orçamento da F10 (≈ US$14,3); termos do Google a reconferir no navegador; atualizar `KNOWLEDGE_GRAPH.md`.

### Pendências que ficam abertas depois da F0
- **`compute_dtype` — decidido em 2026-11-21:** fp32 com peft + trl (opção B, aprovada pelo usuário). ADR-001 Adendo 1; contingência de VRAM no `tucano-2b4` com Unsloth mantendo fp32.
- **`llama-swap` — decidido em 2026-11-21 pela regra do ADR-002 (ponto 5):** sai; `llama-server` em modo router com `ctx-size` fixo no preset de cada modelo. ADR-002 Adendo 1.
- **Ações de nuvem (runbook A0–A7 e A10 no Cloud Run):** não executadas. A ativação da Cloud Billing API foi negada pelo modo automático; o usuário roda os comandos do runbook. Artifact Registry com 3,5 GB (~US$0,30/mês).
- **Supabase (A6):** a conta só tem a organização "Fitoherb" (projeto "Fitoherb Website"); o projeto do HealthAI não deve ser criado lá. O usuário cria uma organização pessoal e o projeto em `us-east-1`.
- **Prova do bloqueio de deploy na `master`:** feita com `workflow_dispatch` numa branch descartável (job `test` falhou, deploys pulados); a prova na própria `master` só acontece no primeiro push para ela.
- **Porta 5433 ocupada nesta máquina** por outro Postgres: usar `DEV_POSTGRES_PORT=5434` e `TEST_DATABASE_URL=postgresql+psycopg://healthai:healthai_dev@localhost:5434/healthai_dev`.
- **Imagem Docker de 4,13 GB:** `nvidia` (205 MB) numa imagem só de CPU e `kubernetes` (119 MB, via `chromadb`); revisar quando a F6 remover o `chromadb`.
- **Tier da chave do Gemini:** conferir no AI Studio.
- **Dívidas técnicas (T4):** `app/ml/vision.py:105` sem `import json`; modelos scikit-learn salvos com 1.5.2 e carregados com 1.3.2; GA do VRP sem garantia de balanceamento. Sessão de hotfix proposta.
- **Sugestões do reviewer:** S-6 (`REQUIRE_TEST_DB=1` no CI), S-7 (`::add-mask::` no keep-alive) e S-12 (`backend/.gcloudignore`) aplicadas em 2026-11-21. Seguem abertas S-1…S-5 e S-8…S-11 em `STATE_F0_reviewer.md` (fases F5, F7, F9, F11).
- **`backend/venv`:** reinstalado em 2026-11-21 com `requirements.txt` + `requirements-dev.txt` (usado pelo hook de `.agents/hooks.json`).

### Agentes acionados e pulados na F0
- **Acionados (plano):** `analyst`, `architect`, `ai-specialist`, `privacy-officer`, `devops` (R1); `tester`, `developer` (R2); `reviewer`, `tester` (R3).
- **Acrescentado pelo Orquestrador:** `finance-advisor` na R1, só para conferir free tiers e preços de lista nas páginas oficiais (tarefa do plano para a F0; o `devops` não tem ferramenta web). Entrega em `.agents/docs/STATE_F0_finance-advisor.md`.
- **Pulados:** `product-owner` (backlog já fatiado em US-13…US-22), `dba` (o schema é desenhado na F4), `designer`/`ux-reviewer` (sem UI), `security` (sem superfície nova; auth só na F9), `ai-governance-auditor` (ainda não há modelo).

### Ocorrências
- **2026-11-13 — hooks do GSD:** os hooks globais do GSD em `C:\Users\PC\.claude\settings.json` (sintaxe PowerShell executada em bash) bloqueavam `Write`, `Edit` e `Bash` para o Orquestrador e para os subagentes. O usuário decidiu não usar mais o GSD: hooks e statusLine removidos do `settings.json`; agentes, skills, hooks e núcleo do GSD movidos para `C:\Users\PC\.claude-gsd-backup-20261113\` (backup reversível, nada apagado).
- **`.agents/` está no `.gitignore`:** ADRs, BR-030, glossário e RIPD não são versionados. Dos commits `docs(adr)` previstos na F0, só `backend/evaluation/scorecard/model_scorecard.yaml` entra no git. Levar ao checkpoint.
- **Ações que alteram contas externas** (alerta de orçamento, limpeza do Artifact Registry, bucket, service account, projeto Supabase, secrets, deploy temporário, `git push`) e o **smoke de GPU no WSL2 (passo 0.9)** só acontecem depois da aprovação do usuário no checkpoint. Na R1 o `devops` entrega os arquivos locais e o runbook.
- **`.agents/hooks.json` e `.agents/mcp_config.json`:** sincronizados com a stack em 2026-11-20 (pytest do backend; Postgres do `docker-compose.dev.yml`).
- **2026-11-13 — pausa da R1 (rate limit):** os 6 subagentes da R1 (`analyst`, `architect`, `ai-specialist`, `privacy-officer`, `devops`, `finance-advisor`) atingiram o limite de 5h do Claude antes de gravar qualquer arquivo (`STATE_F0_*.md`, ADRs, `BR-030`, scorecard, runbooks). Estado e planos salvos em commit na branch `feature/fase3-f0-fundacao` para retomada a partir da R1 em outro ambiente.
- **2026-11-16 — retomada no computador principal (GTX 1660 SUPER 6 GB, WSL2 Ubuntu):** a R1 foi reexecutada numa sessão Remote Control em **outro computador** (GTX 1650 4 GB, WSL só com `docker-desktop`), que parou de novo por rate limit. Lá: onda 1 (`analyst`, `privacy-officer`, `finance-advisor`) concluída; onda 2 (`architect`, `ai-specialist`, `devops`) interrompida. As entregas (~6.400 linhas) estão **só no disco daquele computador**, sem commit nem push; o remoto continua em `9fc0385`. Para trazê-las: no outro computador, `git add -A` + `git add -f .agents/docs` (a pasta está no `.gitignore`), commit e `git push origin feature/fase3-f0-fundacao`.
- **Linha de base dos testes antigos (medida na outra sessão):** os 27 testes passam em venv limpo desde que `matplotlib` seja declarado no `requirements.txt` e o `numpy` fique abaixo de 2.x (o `matplotlib` sem restrição puxa o numpy 2 e quebra o `scikit-learn==1.3.2`). O Python global não tem `google-genai`. Repassar ao `devops` na onda 2.
- **Smoke de GPU (passo 0.9):** só roda neste computador (o outro não atende a D3).

## Última Tarefa Concluída (Fase 2)
- **Feature/Entidade:** Auditoria de Camadas e Garantia de Não Sobreposição do Header (.app-header)
- **Branch Atual:** `main` / `feature/fase2-tech-challenge`
- **Etapa Atual do Fluxo:** Etapa 4 (Quality Gate & Refinamento Visual UX)
- **Diretrizes Ativas Atendidas:**
  1. **Hierarquia Rigorosa de Camadas (Z-Index):**
     - `.app-header` elevado para `z-index: var(--z-nav, 1500)` com fundo opaco em [app.scss](file:///c:/GitHub/tech-challenge-health-ai/frontend/src/app/app.scss).
     - Escala global padronizada em [styles.scss](file:///c:/GitHub/tech-challenge-health-ai/frontend/src/styles.scss): `--z-base: 0; --z-map: 1; --z-sticky: 200; --z-dropdown: 500; --z-nav: 1500; --z-drawer: 2000; --z-modal: 3000; --z-toast: 4000; --z-tooltip: 5000;`.
     - `.search-bar-wrapper` (`z-index: 100`) e `.search-dropdown` (`z-index: 110`) em [medical-routes.component.scss](file:///c:/GitHub/tech-challenge-health-ai/frontend/src/app/pages/medical-routes/medical-routes.component.scss) calibrados para ficarem confortavelmente acima do mapa (`z-index: 1`), mas rigorosamente abaixo do `.app-header` (`z-index: 1500`), garantindo que todo conteúdo da página deslize sob o cabeçalho ao rolar a página.
  2. **Isolamento de Stacking Context:**
     - `.map-card` com `isolation: isolate; position: relative; z-index: 1;`, impedindo vazamento de z-index de controles internos do Leaflet.
  3. **100% Visual / 0% Lógica:** Zero alterações em regras TypeScript ou serviços.
  4. **Compilação Validada:** `npm --prefix frontend run build` executado com código 0.

## Progresso do Workflow (Checklist da Pipeline de 12 Passos)
- [x] 1. Quebra de Escopo no Backlog (Product Owner) - *ROADMAP.md atualizado*
- [x] 2. Especificação e Regras de Negócio P-XXX (Analista) - *BR-010 e BR-020*
- [x] 3. Projetar Arquitetura, Contratos, UI e Revisão de Privacy by Design (Arquiteto, Designer & AI Specialist)
- [x] 4. Modelagem de Dados Segura e Cache Local SQLite (DBA)
- [x] 5. Planejar Tarefas e Decomposição de Checklist (Arquiteto)
- [x] 6. Desenvolver Testes Unitários TDD - Pré-código (Tester)
- [x] 7. Executar Código na Branch de Feature (Desenvolvedor) - *Alinhamento de layout concluído*
- [x] 8. Code Review de Clean Code & Auditoria de Código LGPD (Reviewer & Privacy Officer)
- [x] 9. UX Review / Vibe Check e Filtro Anti-IA Slop (UX Reviewer) - *Aprovado*
- [x] 10. Validação de Testes QA e Loop de Auto-Healer (Tester) - *Frontend build código 0; 27 testes backend passando*
- [x] 11. Auditoria de Cibersegurança e Red Teaming (SecOps)
- [x] 12. Validação de CI/CD, Documentação e Relatórios Técnicos (DevOps)
## F2 — Execução (Anonimização e Curadoria) · iniciada em 2026-11-27
- **Branch:** `feature/fase3-f2-anonimizacao`, movida da worktree `-f2` para o checkout principal em 2026-11-27, após o fim da F1 (worktree removida). R2 (testes) e R3 (código) concluídas e commitadas; R4 aguarda o NER (venv `backend/venv_f2`).
- **R1 ✅:** `privacy-officer` (RIPD seção 24, Adendo 1.5) e `ai-specialist` (`backend/finetuning/preprocessing/curation_config.yaml`). Estado: `STATE_F2_privacy-officer.md`.
- **Checkpoint ⏸ aguardando o usuário:** política de anonimização (24.9, 7 pontos) e parâmetros de curadoria (desbalanço pubmedqa 55%, faq_medico com 1 registro, idioma inglês, descarte de perguntas "do trecho", filtro de posologia, tokenizer).
- **Pulados:** security, dba, architect, designer/ux-reviewer, devops (pipeline offline). R2–R6 pendentes.
- **F2 concluída em 2026-11-27 (R1–R5):** 325 registros finais (train 244 / val 43 / test 38; 1809 de entrada), splits sem interseção de `source_doc`. R5: 1º lote **vetado pelo DPO** (autores em "et al.", [LOCAL] em excesso, rótulos) e bloqueador de split vazando grupo; Auto-Healer tentativas 1 e 2 corrigiram; reauditoria **aprovada com ressalvas**, revisão 2 **aprovada com ressalvas**, 697 testes verdes. Commits atômicos na `feature/fase3-f2-anonimizacao`. `test.jsonl` com hash em `reports/test_sha256.json` (congelar só após decidir se regera).
- **Pendências:** pelvic com G5 em 9% (acima do alerta de 2%), super-mascaramento residual de siglas em [LOCAL_n], laudos sintéticos incoerentes (BI-RADS × texto) e baixa variedade dos templates (≈95% de duplicatas): são do gerador da F1; `faq_medico` com 6; laudo/procedimento/receita com <20 registros. Seção "Preparação e anonimização" (R6) não escrita. Sem push, sem merge.

## Execução Direta F4 → F9 (iniciada em 2026-12-10)
- **Ordem do usuário:** executar F4 até F9 em execução direta (sem pausar nos checkpoints), abrindo `feature/fase3-f4-prontuario` a partir de `feature/fase3-f2-anonimizacao` (pulando apenas testes `llm_live` da F7 que dependem da F3). Schedule automático de 5h agendado (`task-6`).
- **Branch atual:** `feature/fase3-f4-prontuario` (a partir de `feature/fase3-f2-anonimizacao`, commit `96171f5`; WIP local da F3 preservado em `git stash`).
- **Ambiente local:** `backend/venv` disponível; Docker Desktop offline neste momento (testes unitários/contrato em SQLite em memória; testes `integration` de Postgres marcados para rodar quando Docker/Supabase estiver ativo).

### F4 — Execução (Base Estruturada de Prontuários e Registros) · ✅ Concluída em 2026-12-10
- **Plano:** `.agents/docs/plans/F04-prontuario.md` · **Triagem:** T2/T5 (Backend + Banco + PII sintética; sem UI, sem LLM).
- **Acionados:** `dba`, `architect`, `privacy_officer`, `security`, `tester`×2, `developer`×2, `reviewer`.
- **Pulados:** `product_owner` (US-17 já fatiada), `analyst` (P-040…P-052 vigentes), `ai_specialist` (sem LLM na F4), `designer`/`ux_reviewer` (sem UI), `devops` (projeto Supabase/keep-alive já configurados na F0).
- **Rodadas:** R1 ✅ (`dba`, `architect`, `privacy_officer`) · Checkpoint (dispensado) · R2 ✅ (`tester#1`, `tester#2`) · R3 ✅ (`developer#1`, `developer#2`) · R4 ✅ (`developer#2`) · R5 ✅ (`reviewer`: APROVADO COM RESSALVAS; `privacy_officer`: APROVADO V1–V8; `security`: APROVADO COM RESSALVAS; ajustes de hardening aplicados: remoção de `assert` em `records_adapter.py`, `SET search_path = ''` no trigger e `USING (data_origin = 'synthetic')` na RLS de `patients`) · R6 ✅ (commits atômicos na `feature/fase3-f4-prontuario`; **410 passed** em `tests/db + tests/assistant + tests/api + tests/core`).

### F5 — Execução (Segurança, Guardrails, Auditoria e Explainability) · ✅ Concluída em 2026-12-10
- **Branch:** `feature/fase3-f5-seguranca` (a partir de `feature/fase3-f4-prontuario`, `bbd1b7a`).
- **Plano:** `.agents/docs/plans/F05-seguranca-auditoria.md` · **Triagem:** T2 (Backend + Segurança + PII; sem UI, sem Banco novo).
- **Acionados:** `security`, `architect`, `privacy_officer`, `tester`×2, `developer`×2, `reviewer`.
- **Pulados:** `product_owner`/`analyst` (regras P-040…P-057 vigentes), `dba` (tabela `audit_events` pronta na F4), `designer`/`ux_reviewer` (sem UI), `devops`.
- **Rodadas:** R1 ✅ (`architect`, `security`: `ADR-007` + 480 prompts red-team, `privacy_officer`: RIPD Seção 26) · R2 ✅ (`tester#1`, `tester#2`) · R3+R4 ✅ (`developer#1`, `developer#2`) · R5 ✅ (`reviewer`: APROVADO COM RESSALVAS; `security`: APROVADO COM RESSALVAS; `privacy_officer`: VETO V5 levantado pelo Auto-Healer Tentativa 1 → **APROVADO** V1–V8; hardening NFKC + `X-Trace-Id` allowlist aplicados) · R6 ✅ (commits atômicos na `feature/fase3-f5-seguranca`; **496 passed**).

### F6 — Execução (RAG de Protocolos: Vetorização, Busca Híbrida e Rastreabilidade de Fonte) · ✅ Concluída em 2026-12-10
- **Branch:** `feature/fase3-f6-rag` (a partir de `feature/fase3-f5-seguranca`, `fbb9e41`).
- **Plano:** `.agents/docs/plans/F06-rag-fontes.md` · **Triagem:** T2 (IA + RAG + Banco pgvector; sem UI).
- **Acionados:** `ai_specialist`, `dba`, `tester`×2, `developer`×2, `security`, `reviewer`.
- **Pulados:** `product_owner`/`analyst` (US-19 já fatiada), `privacy_officer` (corpus público/sintético; consulta passa por `pii_masker`), `designer`/`ux_reviewer`, `devops`.
- **Rodadas:** R1 ✅ (`ai_specialist`: `ADR-013`, `vectorization.yaml`, `rag_gold.jsonl` 80 perguntas, `schemas/retrieval.py`, `ProtocolRetrieverPort`; `dba`: `db/knowledge_base.md`, `0002_protocol_chunks`) · R2 ✅ (`tester#1`, `tester#2`) · R3+R4 ✅ (`developer#1`, `developer#2`) · R5 ✅ (`reviewer`: APROVADO COM RESSALVAS; `security`: APROVADO COM RESSALVAS; hardening `sanitize_delimiters` aplicado em `query_rag.py`) · R6 ✅ (commits atômicos na `feature/fase3-f6-rag`; **550 passed**).

### F7 — Execução (Assistente Médico com LangChain) · ✅ Concluída em 2026-12-10
- **Branch:** `feature/fase3-f7-assistente` (a partir de `feature/fase3-f6-rag`, `28f20cc`).
- **Plano:** `.agents/docs/plans/F07-assistente-langchain.md` (Alinhamento final: fine-tuned padrão, `gemini-4-hydrogen` fallback/candidato; **testes `llm_live` pulados por ordem do usuário** pois dependem da F3).
- **Triagem:** T2 (IA + LangChain + PII sintética; sem UI, sem schema novo).
- **Acionados:** `ai_specialist`, `tester`×2, `developer`×2, `security`, `privacy_officer`, `reviewer`.
- **Pulados:** `product_owner`/`analyst`, `architect`, `dba`, `designer`/`ux_reviewer`, `devops`.
- **Rodadas:** R1 ✅ (`ai_specialist`) · R2 ✅ (`tester#1`, `tester#2`) · R3+R4 ✅ (`developer#1`, `developer#2`, `ai_specialist`) · R5 ✅ (`privacy_officer`: APROVADO COM RESSALVAS; `reviewer`: APROVADO COM RESSALVAS; `security`: APROVADO COM RESSALVAS; hardening aplicado: fail-closed `PaidTierGuard` em `contingency.py`/`provider.py`, remoção de `temperature` + `validate_external_patient_context` em `GeminiPgvectorEngine`, `canary_token` padrão em `ClinicalQAChain` e guarda de `patient_data_used`/`PAC-NNN` no cache do `AssistantService`) · R6 ✅ (commits atômicos na `feature/fase3-f7-assistente`; **654 passed**).

### F8 — Execução (Fluxos Automatizados com LangGraph e Aprovação Humana) · ✅ Concluída em 2026-12-10
- **Branch:** `feature/fase3-f8-langgraph` (a partir de `feature/fase3-f7-assistente`, `64cfccc`).
- **Plano:** `.agents/docs/plans/F08-fluxos-langgraph.md` · **Triagem:** T2 (LangGraph + HITL + Regras P-045; sem UI, sem schema novo).
- **Acionados:** `architect`, `ai_specialist`, `tester`×2, `developer`×2, `reviewer`.
- **Pulados:** `product_owner`/`analyst`, `dba`, `security`, `privacy_officer` (coberto pelo teste de estado/logs sem PII), `designer`/`ux_reviewer`, `devops`.
- **Rodadas:** R1 ✅ (`architect`: `schemas/flow.py`, `state.py`, `AST-020/027/028`, Adendo 3 ADR-004; `ai_specialist`: `alert_rules`, `interaction_rules`, `routing`) · Checkpoint (dispensado) · R2/R3/R4 ✅ (`developer#1`: `nodes`+`patient_intake_flow`, `developer#2`: `checkpointing`+`export_diagram`+`flow_service`, `tester#1`: 68/68, `tester#2`: 18/18 + `docs/fase3/diagramas/patient_intake_flow.mmd`) · R5 ✅ (`reviewer`: APROVADO COM RESSALVAS; ajuste R1 aplicado em `notify_team` para atribuir `HUMAN_DECISION` a `reviewed_by`) · R6 ✅ (commits atômicos na `feature/fase3-f8-langgraph`; **740 passed**).

### F9 — Execução (API, Autenticação Cookie HttpOnly e Interface do Assistente) · ✅ Concluída em 2026-12-10
- **Branch:** `feature/fase3-f9-api-ui` (a partir de `feature/fase3-f8-langgraph`, `0f4c419`).
- **Plano:** `.agents/docs/plans/F09-api-auth-interface.md` · **Triagem:** T1 (Full-Stack: API FastAPI + Auth Cookie `__session` HttpOnly + UI Angular + Painel Admin de Modelos + Firebase Hosting same-origin).
- **Acionados:** `architect`, `designer`, `security`, `privacy_officer`, `tester`×2, `developer`×2, `ux_reviewer`, `reviewer`.
- **Pulados:** `product_owner`/`analyst` (US-21 fatiada), `dba` (sem schema novo), `devops` (deploy na F11).
- **Rodadas:** R1 ✅ (`architect`, `designer`, `security`) · Checkpoint (dispensado) · R2+R3 ✅ (`developer#1` Backend: **768 passed**; `developer#2` Frontend: `npm run build` código 0, 0 JWT em `localStorage`) · R4 ✅ (`privacy_officer`, `ux_reviewer`, `reviewer` APROVADOS COM RESSALVAS; `security` B1/B2/B3 em `admin.py` + `returnUrl` + `daily_quota` corrigidos → reauditoria **APROVADO**) · R5 ✅ (commits atômicos na `feature/fase3-f9-api-ui`; **768 passed** + `npm run build` exit 0).

**Resumo F4 → F9 (2026-12-10):** Todas as fases **F4, F5, F6, F7, F8 e F9** concluídas em cadeia sequencial limpa a partir de `feature/fase3-f2-anonimizacao` (sem `push`; WIP da F3 preservado em `git stash`). Próximos passos: finalizar F3 no Colab, rodar testes `llm_live` da F7, mesclar com `feature/fase3` e avançar para F10/F11.

## F3 — Execução (Fine-tuning QLoRA, HPO e Publicação do Modelo) · iniciada em 2026-11-29
- **Plano:** `.agents/docs/plans/F03-fine-tuning-qlora.md` · **Triagem:** T1 parcial (IA + MLOps + Cloud Run/SecOps; sem UI, sem banco, sem PII nova pois o dataset foi auditado na F2).
- **Branch:** `feature/fase3-f3-finetuning`, criada a partir de `feature/fase3-f2-anonimizacao` (`7b6b2be`). Estados isolados: `STATE_F3_<agente>.md`.
- **Decisão do usuário (2026-11-29):** usar **Google Colab** para o treinamento utilizando **2 planos Google AI Pro** (2 × 200 = 400 unidades/mês). Manter `compute_dtype=float32` + TF32 desligado (paridade ADR-001) e 1 candidato/estudo inteiro por conta/ambiente; GGUF, latência em CPU e deploy Cloud Run permanecem locais/CI.
- **Acionados:** `ai_specialist`, `tester`×2, `developer`×3, `devops`, `security`, `reviewer`.
- **Pulados:** `product_owner` (US-16 já fatiada), `analyst` (P-040…P-052 vigentes), `architect` (ADR-001/002/009/014 vigentes), `dba` (sem banco), `designer`/`ux_reviewer` (sem UI), `privacy_officer` (dataset auditado na F2; fail-closed e recursos de IA do Colab desligados garantidos no código e no plano).
- **Rodadas:** R1 ✅ (`qlora_config.yaml`, `hpo_config.yaml`, `config.py`, `F3-plano-colab-duas-contas.md` recalibrados para 1.410 registros: `train=993`, `val=248`, `test=169`, `test_sha256=de8f21a6…b32e`) · R2 ✅ (51 testes TDD) · R3 ✅ (8 commits atômicos com push em `origin/feature/fase3-f3-finetuning`, 313/313 testes de finetuning verdes, `--smoke` real validado no WSL2 `~/venvs/healthai-train` com `torch 2.14.1+cu126`/`peft 0.22.0`/`trl 1.18.2`, reauditoria DPO **APROVADO COM RESSALVAS** em `AUDITORIA_F2_DATASET.md` e `audit_sample.jsonl` removido conforme RIPD 24.8) · R4 🔄 (2026-12-05: smoke `gemma3-1b` na L4 da Conta A em 2026-11-29, `eval_loss` 1,393; **triagem lote A concluída na L4 da Conta A** (`danielmarinho1705`, modo Drive): `qwen3-1_7b` 85,05 (loss 0,740) · `llama32-1b` 84,71 (0,779) · `gemma3-1b` 81,44 (0,941); finalistas parciais qwen3 + llama32 (empate dentro da margem de 2 pts). Divisão revista: gated (gemma3/llama32) na Conta A por ter `HF_TOKEN`; `llama32-1b` saiu do PC local para manter a mesma GPU. **Paridade entre contas ✅ (2026-12-05 22h46):** smoke `gemma3-1b` 20 passos na L4 da Conta B `eval_loss` 1,3971 × Conta A 1,3930 → Δ 0,30% (≤ 2%); JSONs em `backend/weights/llm/hpo_smoke/`. Atenção: editar a célula 2 via `monaco setValue` não é registrado pelo Colab (rodou a config original); editar digitando. O fallback para T4 regrava o tipo salvo do runtime: reselecionar L4 antes de cada conexão. **Triagem completa (5/5) ✅ 2026-12-06** (lote B na L4 da Conta A, pasta `conta_b`): `qwen25-1_5b` **85,23** (loss 0,726) · `qwen3-1_7b` 85,05 (0,740) · `llama32-1b` 84,71 (0,779) · `gemma3-1b` 81,44 (0,941) · `tucano-2b4` 80,13 (0,997; 42 min, 4,35 GB VRAM). **Finalistas (3, gaps ≤ 2 pts):** `qwen25-1_5b`, `qwen3-1_7b`, `llama32-1b`; gemma3 e tucano ficam como referência. O `tucano-2b4` falhou na 1ª tentativa (template rejeita `system`) e foi corrigido com `merge_system_into_user: true` + `data_module.prepare_records_for_model` chamado em `triage.py` (alterações locais ainda sem commit; `hpo/run_hpo.py` não usa o helper, só importa se o Tucano virar finalista). Latência CPU local ainda não medida (`latency_p95_s` = 0). Próximo: HPO stage1/2 dos 3 finalistas, divididos entre as duas contas. Consolidado: `backend/weights/llm/triage/triage_results_consolidado.json`; parciais do lote B em `.../conta_b/`. Cópia local: `backend/weights/llm/triage/conta_a/triage_results.json`) · R5 ⏳ · R6 ⏳ · R7 ⏳ · R8 ⏳ · R9 ⏳.

## F3 — Retomada e Conclusão (ordem direta do usuário em 2026-12-15: "rode a f3 até finalizar, sem perguntas")
- **Branch:** `feature/fase3-f3-integracao` (merge de `feature/fase3-f3-finetuning` sobre `feature/fase3-f9-api-ui`, commit `d9cce1e`; 377 testes de finetuning/llm verdes). Patch do callback de poda reaplicado do `stash@{0}`.
- **Triagem (T1 parcial):** acionados `tester`, `developer`, `devops`, `ai-specialist`, `security`, `reviewer`. Pulados: PO/analyst/architect (ADRs vigentes), dba, designer/ux-reviewer, privacy-officer (dataset auditado na F2).
- **Achados:** Drive da Conta A só guarda JSON/CSV/optuna.db (sem adapters); `qwen3-1_7b` não tem resultado de HPO no Drive nem local; stage2 de `llama32-1b` e `qwen25-1_5b` foi decidido só por `eval_loss` (RunResult sem PubMedQA/formato/P-040).
- **Rodada F3b-R1 (paralela):** `tester` (TDD do avaliador de geração do estágio 2, `STATE_F3b_tester.md`) ∥ `devops` (R8: `llm_service/`, `deploy-llm.yml`, runbook, `STATE_F3b_devops.md`).

## F3 — Transferência para outro PC (18/12)

- Treino e HPO dos 3 finalistas concluídos (vencedores: llama32-1b trial-2, qwen25-1_5b trial-4, qwen3-1_7b trial-5).
- Paridade Q4_K_M reprovada em llama32-1b e qwen25-1_5b; não medida em qwen3-1_7b. Nenhum candidato registrado.
- Trabalho parado porque o PC reiniciou várias vezes. Detalhes em docs/fase3/secoes/02-fine-tuning.md.
- Fora do git (copiar à parte): backend/weights/llm/ (adapters e GGUF) e os datasets em backend/data/finetuning/.
