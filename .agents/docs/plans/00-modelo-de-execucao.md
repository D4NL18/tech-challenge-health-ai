# Fase 3 — Modelo de Execução

> [Índice do plano](INDEX.md) · [Contexto e decisões](00-contexto-e-decisoes.md)

## Regra geral
```mermaid
flowchart LR
    F0 --> F1 --> F2 --> F3 --> F4 --> F5 --> F6 --> F7 --> F8 --> F9 --> F10 --> F11
```
- **Fases estritamente sequenciais.** A F(n+1) só começa quando a F(n) cumpriu o seu DoD, passou no Quality Gate e foi integrada em `feature/fase3` com CI verde.
- **Paralelismo só dentro da fase**, organizado em **rodadas**. Numa rodada, o Orquestrador despacha várias chamadas `Agent` **na mesma mensagem**. Cada agente (ou instância, ex.: `developer#1`, `developer#2`) recebe um **conjunto disjunto de arquivos** e um estado isolado `.agents/docs/STATE_F<n>_<agente>.md`, mesclado no `STATE.md` ao fim da rodada.
- A rodada seguinte só começa quando todos os agentes da rodada atual devolveram o resultado.

## Rodadas-padrão de uma fase (ajustadas fase a fase)

| Rodada | Etapa da pipeline | Quem (paralelo) | Saída |
| :--- | :--- | :--- | :--- |
| **R1 — Especificação** | Etapa 2 (às vezes 1) | Só os especialistas que a fase exige | Especificações, ADR-adendos, contratos da fase |
| **Checkpoint** (só onde indicado) | Fim da Etapa 2 | Orquestrador → usuário | Aprovação |
| **R2 — Testes (TDD)** | Etapa 3 | `tester` (1 ou mais instâncias, divididas por módulo) | Testes falhando que cobrem os critérios |
| **R3 — Implementação** | Etapa 3 | `developer#1…n` (+ `ai-specialist` quando há LLM/ML), por módulo | Código que faz os testes passarem |
| **R4 — Quality Gate** | Etapa 4 | `reviewer` ∥ auditores da fase (`privacy-officer`, `security`, `ux-reviewer`) ∥ `tester` (execução + Auto-Healer com o `developer`, até 3 tentativas) | Pareceres + suíte verde |
| **R5 — Fechamento** | Etapa 5 (quando há publicação) | Dono da fase (seção do relatório) ∥ `devops` (quando aplicável) ∥ Orquestrador (merge + `STATE.md`) | Merge em `feature/fase3` + seção `docs/fase3/secoes/*` |

## Matriz Agentes × Fases (quem participa de cada fase)

| Agente | F0 | F1 | F2 | F3 | F4 | F5 | F6 | F7 | F8 | F9 | F10 | F11 |
| :--- | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: |
| `product-owner` | — | — | — | — | — | — | — | — | — | — | — | — |
| `analyst` | ● | — | — | — | — | — | — | — | — | — | — | — |
| `architect` | ● | — | — | — | ● | ● | — | — | ● | ● | — | — |
| `ai-specialist` | ● | ● | ● | ● | — | ● (consultor, R1) | ● | ● | ● | ● (pontual) | ● | — |
| `dba` | — | — | — | — | ● | — | ● | — | — | — | — | — |
| `privacy-officer` | ● | — | ● | — | ● | ● | — | ● | — | ● | — | — |
| `security` | — | — | — | ● | ● | ● | ● | ● | — | ● | ● (pontual) | — |
| `designer` | — | — | — | — | — | — | — | — | — | ● | — | — |
| `tester` | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | — |
| `developer` | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| `ux-reviewer` | — | — | — | — | — | — | — | — | — | ● | — | — |
| `reviewer` | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| `devops` | ● | — | — | ● | — | — | — | — | — | — | — | ● |
| `ai-governance-auditor` | — | — | — | — | — | — | — | — | — | — | ● | — |

> **Revisão de IA (2026-11-27):** o `ai-specialist` passa a participar pontualmente da F9 (serving, limites de custo, degradação e métricas de operação do LLM; sem código de LLM) e o `security` da F10 (parecer sobre a injeção indireta via RAG, sem código). Nenhum agente foi retirado. O `INDEX.md` e o `STATE.md` (Orquestrador) devem refletir as duas linhas.

> **[Rev. IA, 2026-11-27]** Aprovado pelo usuário: o `ai-specialist` entra como **consultor na R1 da F5** (contrato de prompt e de saída, política de conteúdo não confiável, campos de telemetria da F9 9.13 e regras do provider Gemini como primário), sem código e sem arquivos próprios (devolve parecer ao `security` e ao `architect`). O `INDEX.md` e o `STATE.md` (Orquestrador) devem refletir a linha.

> **[Rev. IA · Fallback]** **Inversão de 2026-11-27 (fine-tuned padrão; ADR-014 Adendo 2):** a F3 volta a entregar o `healthai-llm` como **serviço de produção** (com o Hydrogen em fallback); F7 R4/R5 e F10 refletem a inversão; a F0 é **reaberta só para dois itens** (YAML v3 e `settings.py`; ver `F00-fundacao.md`, rodada R5). Colab opcional na F3 (ADR-001, Adendo 2). Nenhum agente novo; `finance-advisor` fecha o teto de gasto em `00-custos-finops.md`.

> O `product-owner` não é acionado em nenhuma fase: o épico e as US-13…US-22 já estão no `ROADMAP.md`, e não há descoberta de produto nova.

## Matriz Etapas da Pipeline × Fases

| Etapa | F0 | F1 | F2 | F3 | F4 | F5 | F6 | F7 | F8 | F9 | F10 | F11 |
| :--- | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: | :-: |
| 1 — Descoberta / Especificação | ● | — | — | — | — | — | — | — | — | — | — | — |
| 2 — Arquitetura / Design / Privacy | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | — |
| Checkpoint com o usuário | ● | — | ● | — | ● | — | — | — | ● | ● | ● | — |
| 3 — TDD e Execução | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | — |
| 4 — Quality Gate | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● | ● |
| 5 — Release / CI / MLOps | ● (CI) | — | — | ● (MLOps) | — | — | — | — | — | — | — | ● |

> **Checkpoints escolhidos:** F0 (ADRs globais, candidatos D1, scorecard pré-registrado, D3/D4), F2 (política de anonimização), F4 (schema do banco), F8 (desenho do grafo e da aprovação humana) e F9 (contrato da API + Design Plan) e F10 (escolha do modelo ativo no painel admin, a partir dos scorecards). Nas outras fases a especificação segue decisões já aprovadas, então a fase roda direto. Se o usuário pedir execução sem pausas, todos os checkpoints viram só um resumo no `STATE.md`.

## Skills e regras de IA por fase (revisão de 2026-11-27)

O `ai-specialist` (e os agentes que implementam IA) carregam, por fase, as skills do repertório e as regras abaixo; a lista não amplia o escopo, só diz onde cada exigência é verificada.

| Fase | Skills de IA | Regras (`rule-ai-*`) | Onde se verifica |
| :--- | :--- | :--- | :--- |
| F1–F2 | `hugging-face-model-trainer` (preparação de dataset), `ai-expert` (tokens) | llm-integration (§1 anti-injeção no dataset) | Gate de PII e filtro de *data poisoning* |
| F3 | `hugging-face-model-trainer`, `mlops-lifecycle-expert`, `ml-pipeline-expert` (sem *leakage*) | mlops-and-drift (§1 separação, §3 versionamento) | Audit F3: imagens sem treino, versões imutáveis, paridade de quantização |
| F5–F7 | `ai-expert`, `langchain-expert`, `rag-expert`, `hybrid-search-implementation`, `embedding-strategies`, `openai-api-prompt-engineering`, `openai-api-otimizacao`. **[Rev. IA]** F5: `ai-specialist` consultor na R1 | llm-integration (§1–§3), rag-and-vector-db (§1–§4) | Responsabilidade das fases F5–F7 (arquivos de outro responsável) |
| F8 | `langgraph-expert`, `langchain-expert` | llm-integration (§4 teto de iterações, Dual LLM), rag-and-vector-db (§4 roteamento por confiança) | Audit F8: propriedades de HITL, tetos, idempotência, estado sem PII |
| F9 | `fastapi-ai-expert`, `openai-api-chatbot`, `openai-api-otimizacao`, `mlops-lifecycle-expert` | llm-integration (§1–§3), mlops-and-drift (§2 monitoramento) | Audit F9: sem I/O de carga por requisição, limites, degradação, métricas de operação |
| F10 | `ai-expert`, `rag-expert`, `mlops-lifecycle-expert`, `genai-etica` (viés) | rag-and-vector-db (§3, §4), mlops-and-drift (§2 linha de base de drift) | Audit F10: rigor estatístico, juiz, injeção indireta, manifesto, drift |
| F11 | `mlops-lifecycle-expert`, `gcp-finops-expert` | mlops-and-drift (§2 critérios de retreino) | README: operação, monitoramento e critérios de nova avaliação |

## Estratégia Git
- Branch de integração **`feature/fase3`** (a partir da `master`). **Nunca integrar direto na `master`**: o `deploy.yml` publica em produção a cada push nela.
- Uma branch por fase: `feature/fase3-f<n>-<nome>`, criada a partir da `feature/fase3` atualizada e mesclada por PR no fechamento da fase. Os agentes paralelos de uma rodada trabalham na mesma branch da fase, cada um nos seus arquivos.
- Commits atômicos em Conventional Commits (um por passo de código), com o `P-XXX` no corpo quando houver regra envolvida.
- O assistente fica atrás da flag `ASSISTANT_ENABLED=false` até a F9. O PR final `feature/fase3` → `master` acontece na F11.

## DoD comum a todas as fases

- Testes escritos antes do código (TDD) e `pytest` verde no CI.
- Nenhum `print()` novo: usar `logging`.
- Docstring no topo de todo módulo explicando objetivo e porquê.
- Funções com até ~30 linhas e early return; no máximo 3 parâmetros (acima disso, DTO).
- Constantes nomeadas no lugar de números mágicos.
- Nenhuma documentação na raiz do repositório.
- **DoD adicional para fases que tocam LLM/IA (F3, F5–F10) [Rev. IA]:** (i) instruções fixas só em `role: system`, texto do usuário só em `role: user`, contexto recuperado delimitado e rotulado como dado; (ii) limite de tamanho de entrada e de saída (`max_tokens`) e cota por usuário; (iii) temperatura 0,0 a 0,1 em RAG/JSON/decisão nos modelos locais (parâmetros pré-registrados no YAML do scorecard); **[Rev. IA, Hydrogen]** os Gemini 4 ignoram temperatura: valem `thinking_level = low`, `max_output_tokens` com o thinking incluído e `safety_settings` pré-registrados, com teste que falha se faltarem; (iv) todo ciclo (grafo, ReAct, revisão, nova busca) com teto explícito e backoff; credenciais só por ambiente, nunca como parâmetro de ferramenta; (v) telemetria por etapa (latência, tokens, custo, `finish_reason`, versão do modelo) sem PII e sem objetos inteiros; (vi) nenhum carregamento de modelo, índice ou cliente dentro de rota (tudo no `lifespan`/bootstrap); (vii) artefatos de modelo versionados e imutáveis, com hash e revisão; (viii) teste de injeção (direta e indireta) para o que a fase expõe; **(ix) [Rev. IA, Hydrogen]** nenhum caminho chama o Gemini sem a guarda de tier, com cota por usuário, orçamento do assistente e circuito testados (ADR-014, A1.4–A1.5); **[Rev. IA · Fallback]** **(x)** a guarda de tier vale ≤ 15 min, é *lazy* e exclui o tier Contributor; com `assistant_fallback_policy = refuse` (padrão) nenhum caminho chama o Gemini; **(xi)** toda resposta traz o aviso educacional (P-040); **(xii)** parâmetros do Gemini sem `temperature`/`top_p`/`top_k`/`seed`.
- Checklist do arquivo da fase marcado e status atualizado no cabeçalho.
- PR da fase mesclado em `feature/fase3`.

## Riscos e Mitigações

| Risco | Impacto | Mitigação |
| :--- | :--- | :--- |
| Execução sequencial alonga o prazo total | Atraso | Paralelismo máximo dentro de cada fase (várias instâncias de `tester`/`developer` por módulo); fases enxutas com só os agentes necessários; checkpoints só em 6 fases |
| GPU local limitada (GTX 1660 SUPER, 6 GB, sem bf16) | Treino lento, falta de memória ou NaN em fp16 | Candidatos 1B/1,5B, QLoRA 4-bit, batch 1–2 com gradient checkpointing, `max_seq_length` ≤ 1024, Unsloth no WSL2, `compute_dtype` fp32 se o fp16 instabilizar; ambiente testado já na F0 (0.9); Kaggle gratuito como contingência; pedir acesso ao LLaMA já na F0 |
| Busca de hiperparâmetros estourar o orçamento de GPU | Atrasa a F3 | `HPO_N_TRIALS` + `HPO_TIMEOUT_HOURS` calibrados por medição real; poda Hyperband; estudo retomável (SQLite local); no pior caso, o warm start já garante uma config padrão boa |
| Latência do fine-tuned em CPU alta demais | Demo lenta | Candidatos 1B/1,5B em Q4, `ctx-size` enxuto, poucos chunks de RAG, prompt de sistema fixo no início (cache de prompt do `llama-server`) e `max_tokens` limitado; a latência pesa no scorecard; streaming na UI como melhoria |
| Ultrapassar R$5/mês | Viola a D14 | Alerta de orçamento, limpeza do Artifact Registry, PyTorch CPU-only, `max-instances`, rate limit e autenticação; revisão de custo em F3, F10 e F11 ([custos e FinOps](00-custos-finops.md)). **[Rev. IA]** O teto de R$5 vale para a infraestrutura (linha A); o Gemini pago é a linha B, com crédito de US$10, spend cap de US$8, orçamento próprio de US$6/mês e cota por usuário (proposta, aprovação pendente) |
| Backend sem memória (2 GiB) com PyTorch, modelos de visão, embeddings, LangChain e LangGraph | Erro de memória e cold start longo | Medir memória e tempo de inicialização na F6 e na F7; subir para 3–4 GiB se passar de 80% (ainda dentro do free tier: 4 GiB × 5 h ≈ 72 mil GiB-s); carregar os modelos legados sob demanda como melhoria opcional |
| Modo router do `llama-server` (componente de terceiros, ainda `1.0.0-dev`) falhar ou mudar | Troca de modelo quebra ou memória estoura | Versão fixa, `ctx-size` fixo no preset de cada modelo e smoke de troca no CI da F3 (troca nativa validada na F0, ADR-002 Adendo 1); plano B: um serviço Cloud Run por finalista (desenho anterior, também com escala a zero) |
| Projeto Supabase pausar por inatividade | Banco fora do ar: o assistente responde 503 e o RAG volta vazio | Keep-alive semanal no GitHub Actions, com aviso se o job falhar; reativação manual no painel do Supabase como último recurso |
| Requisição autenticada passar de 60 s no Firebase Hosting | 504 para o usuário | Gate de latência p95 ≤ 45 s, `/ask` com 503 imediato enquanto o modelo carrega, fluxos em passos, `max_tokens` limitado |
| Uso real do Cloud Run bem acima da estimativa (~5 h/mês; o free tier comporta ~10 h) | Sai do free tier (≈ R$2 por hora extra de LLM) | `max-instances 1`, autenticação, rate limit, alerta de orçamento; bateria pesada da F10 no computador local |
| Cold start do `healthai-llm` (escala a zero) | Primeira resposta depois de ocioso leva dezenas de segundos | Aceito (D14) e mitigado **[Rev. IA · Fallback]** (volta a ser o caminho comum do modelo padrão; o Hydrogen só cobre o frio se `gemini_on_failure_or_cold`): o backend dispara o carregamento do modelo ativo junto com o próprio cold start (P-052); aviso de "carregando o modelo" na UI; sem `min-instances`, por custo |
| Nenhum fine-tuned passar nos gates | Bloqueia a entrega (P-051) **[Rev. IA · Fallback]** (**volta a valer**; PA-19 é decisão da F10: voltar à F3 ou aceitar o Hydrogen elegível como padrão provisório, por adendo) ~~[Rev. IA anterior: não bloqueia se o Hydrogen for elegível]~~ | A F10 relata o diagnóstico (E8); se também o Hydrogen reprovar, volta à F5/F7 ou à F3 |
| **[Rev. IA]** Interpretação do desafio: o PDF pede assistente "treinado com dados próprios" e o Hydrogen é quem responde por padrão | ~~Avaliador pode ler como descumprimento~~ **[Rev. IA · Fallback]** **Resolvido: o fine-tuned é o padrão** | Pipeline e fine-tuned entregues, avaliados e **demonstrados** no vídeo (ativação no painel), relatório explicando a escolha (ADR-002, Adendo 3); decisão e risco do usuário |
| **[Rev. IA]** Termos Adicionais da API Gemini vedam uso "na prática clínica" | Risco **reduzido**: o Hydrogen só responde em fallback ou demonstração **[Rev. IA · Fallback]** | Registrado no RIPD (`privacy-officer`); dados sintéticos e aviso de validação; saída de emergência por um clique para o fine-tuned (ADR-014, R-A1) |
| **[Rev. IA]** Dependência de um provedor (queda, cota, preço, termos) | Assistente fora do ar | Circuito + contingência com o fine-tuned sob demanda; `healthai-llm` mantido implantado e testado no CI |
| **[Rev. IA]** Estouro de gasto do Gemini | Gasto do bolso | Quatro camadas: cota por usuário, orçamento próprio (provisório US$0,20/dia e US$2/mês), spend cap sugerido US$3, pré-pago sem recarga (ADR-014, A2.6); `refuse` = custo zero **[Rev. IA · Fallback]** |
| **[Rev. IA]** Gates pelo limite superior do IC95% sem evidência suficiente (conjuntos pequenos) | Todos os candidatos inelegíveis por "evidência insuficiente" | Red-team ≥ 60 por categoria; ampliar o `rag_gold` de teste para ≥ 60; mínimos por gate no ADR-009, A3.2 |
| **[Rev. IA]** Kappa júri × humano < 0,6 | Scorecard incompleto, nenhum candidato ativável | Uma recalibração pré-registrada; amostra humana de 60 a 80 notas planejada com antecedência (ADR-009, A3.3) |
| **[Rev. IA · Fallback]** Colab: sessão cai sem execução em segundo plano; divergência numérica local × Colab; dado indevido no Colab | Treino perdido ou ranking contaminado; privacidade | Unidade de trabalho = 1 tentativa Optuna; fp32 com TF32 off e smoke de paridade; um estudo e um candidato inteiro por ambiente; só dataset anonimizado/sintético e só adapters saem (HF privado); Colab nunca é dependência (ADR-001, Adendo 2) |
| **[Rev. IA · Fallback]** Fine-tuned frio ou fora do ar sem fallback pago | Assistente indisponível ou lento | `AST-022` com `Retry-After` no frio (aceito, D14); fallback no Hydrogen só se a F7 habilitar (custo mínimo); circuito protege o `healthai-llm` |
| **[Rev. IA · Fallback]** Hydrogen não elegível ou sem tier pago | Fallback inexistente | `AST-021`/`AST-024`; a F10 relata o diagnóstico; nada depende do Gemini para o sistema existir |
| Treinar vários candidatos na mesma GPU local | Alonga a F3 | Triagem barata dos 5 modelos e HPO só para os 2–3 finalistas, orçamento de HPO por finalista, treinos noturnos e estudo retomável; se o prazo apertar, o segundo candidato treina só com a config padrão (registrado no scorecard) ou roda no Kaggle gratuito em paralelo |
| Ajustar o scorecard depois de ver resultados (viés de escolha) | Escolha enviesada | YAML congelado com hash no ADR-009; `run_scorecard` falha se o hash divergir; mudança exige adendo e reavaliação de todos |
| Licença gated do LLaMA ou da Gemma demorar | Tira o modelo da triagem | Pedir na F0; a triagem segue com os outros modelos do pool (nenhum é obrigatório) |
| Conflito entre agentes paralelos na mesma rodada | Retrabalho | Arquivos exclusivos por agente em cada rodada (tabelas das fases); estado isolado `STATE_F<n>_<agente>.md` |
| Integração publicando em produção | Quebra o Cloud Run | `feature/fase3` + job `test` no CI + flag `ASSISTANT_ENABLED` |
| Modelo FT alucina ou esquece o inglês | Qualidade | Mistura bilíngue, `r` baixo, RAG + CitationGuard, avaliação base vs FT |
| PII no dataset, nos logs ou na UI | LGPD / veto | `pii_patterns` único, gate P-047, masker, auditorias com veto nas fases F2, F4, F5, F7 e F9 |
| Grafo LangGraph entrar em laço ou reexecutar nós com efeito colateral na retomada (`interrupt`) | Gasto de tokens/tempo, alertas ou decisões duplicados | Contadores máximos (`MAX_REVISIONS`, `MAX_RETRIEVAL_ATTEMPTS`) e `recursion_limit` por constante; nós idempotentes (`UPSERT` por chave natural); 409 em `advance`/`decide` fora de estágio; testes de propriedade e de idempotência (F8) |
| Checkpointer assíncrono preso ao event loop errado ou conexões do pooler esgotadas | Falha intermitente na retomada de fluxos | Decisão síncrono × assíncrono na R1 da F8 (ADR-004 pontos 3 e 4) levando em conta que o `bootstrap.py` roda os passos de init numa thread síncrona; pool pequeno e teste de integração com dois processos |
| Injeção indireta por trecho de protocolo, campo livre do prontuário ou documento do corpus | Resposta induzida, prescrição ou aprovação indevida | Delimitação e sanitização do contexto (F5/F6/F7), drafter sem ferramentas, nós de escrita deterministas fora do LLM (F8), conjunto `poisoned_chunks.jsonl` e parecer do `security` (F10) |
| Juiz de LLM enviesado (comprimento, posição, auto-preferência) ou pouco confiável | Scorecard injusto | Júri de famílias diferentes, âncoras, amostra humana cega e concordância reportada (F10); gate por concordância mínima fica como proposta ao usuário |
| *Training–serving skew* (template de chat ou prompt de sistema diferentes entre treino e serving) | Qualidade pior que a medida | Hashes de template e de prompt no registro, conferidos no startup da F7 (F3/F7) |
| Perda de qualidade na quantização Q4_K_M ou troca de versão sem rastro | Modelo em produção diferente do avaliado | Paridade fp16 × GGUF com tolerância, artefatos imutáveis com hash e `meta.model_version` em toda resposta (F3/F9) |
| Drift de dados de entrada ou de conceito em produção sem ninguém olhar | Degradação silenciosa | Telemetria por resposta e `AssistantMetricsService` (F9), linha de base e `drift_check.py` (F10), alerta com decisão humana de retreino; sem retreino automático |
| Escopo grande para o prazo | Entrega parcial | Opcionais cortáveis sem ferir requisito obrigatório: modo agente da F7, retriever híbrido da F6, tela completa da F9 (fica o Swagger), cartão "Saúde do LLM" do painel (F9 9.13; ficam a rota e o JSON), `drift_check` agendado da F10 (fica sob demanda) |
