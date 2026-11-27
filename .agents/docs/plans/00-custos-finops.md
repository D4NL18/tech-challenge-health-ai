# Fase 3 — Custos e FinOps: fine-tuned padrão, Hydrogen só fallback, meta ≈ US$3–4 do crédito (D14 revisada)

> [Índice do plano](INDEX.md) · [Contexto e decisões](00-contexto-e-decisoes.md) · [Modelo de execução](00-modelo-de-execucao.md) · [Scorecard de modelos](00-scorecard-modelos.md)

## Política vigente (revisão de 2026-11-27, `finance-advisor`; aprovação do usuário pendente nos tetos)

> **[Rev. Fallback, 2026-11-27] Substitui a "Revisão de 2026-11-27 — Hydrogen como modelo ativo (linhas A/B)".** Decisões do usuário: (1) o assistente responde por padrão com o **LLM fine-tuned** servido pelo `healthai-llm` (Cloud Run CPU, escala a zero, free tier); (2) o `gemini-4-hydrogen` é **só fallback/contingência** e candidato medido na F10 (sempre `-pgv`, amostra reduzida); tuning de Gemini descartado; (3) o Colab (Google AI Pro) é complemento **opcional** do treino, sem custo marginal; (4) o usuário tem **US$10 de crédito no GCP**, quer **minimizar o custo e não gastar tudo**: **meta de consumir no máximo ≈ US$3–4 do crédito no projeto inteiro**. Fontes e conferências: `STATE_REV_fallback-finops.md` e `STATE_REV_colab-gemini.md`.

**Câmbio de referência:** PTAX 5,8889 (2026-11-19, herdado de `STATE_mudanca-gemini_finance-advisor.md`; **[A CONFIRMAR]** no dia da criação dos alertas, na moeda da conta de faturamento).

### Resumo em uma tabela

| Item | Valor | Em R$ |
| :--- | --: | --: |
| (1) Custo mensal em operação normal (fine-tuned padrão + fallback raro, 100 respostas/mês, 10% em fallback) | **≈ US$0,3** (faixa US$0,25 a 0,40) | **≈ R$1,8** (R$1,5 a 2,4) |
| (2) Custo único da F10, plano base **N1** (Hydrogen só gates, Flex/Batch, juiz local + `gemini-3.8-flash` free) | **≈ US$1,5** (US$2,0 com 30% de margem) | R$8,9 (R$11,5) |
| (2) F10 **N2** (comparação reduzida, opcional) | ≈ US$2,9 (US$3,8 com margem) | R$17,3 (R$22,4) |
| (2) F10 **N0** (free tier do Gemini, sem Flex/Batch, só itens sem paciente) | **US$0** | R$0 |
| Projeto inteiro (≈ 3 meses de operação + F10 N1 com margem) | **≈ US$2,9** (dentro da meta US$3–4) | ≈ R$17 |
| Teto duro teórico (caps empilhados, N1) | ≤ US$7,5 (≪ US$10) | ≤ R$44 |
| Cenário "só free tier + US$0" | ≈ US$0,05–0,10/mês só de Artifact Registry (do crédito), **US$0 de bolso** | ≈ R$0,3–0,6 |

## Restrição (D14 revisada)

- **Antes:** projeto inteiro ≤ R$5/mês (US$0,85). **Agora:** (a) operação normal **meta ≤ US$0,35/mês (R$2), teto ≤ US$1,00/mês (R$5,9) de consumo real do crédito** (líquido de free tier); (b) **orçamento único e cumulativo do projeto: meta US$3–4, alerta final em US$4 (R$23,6)** — o saldo restante de ≈ US$6 fica intocado; (c) o que não for crédito (bolso) deve ser **zero**: sem recarga automática, sem Colab PAYG.
- O crédito de US$10 é tratado como **estoque único** (não mensal) até conferir na conta **[A CONFIRMAR]**: qual plano o gerou, em qual conta de faturamento cai, se cobre a **Gemini API paga** (a documentação de 2026-11-21 diz que sim, consumido antes do saldo pré-pago), e se o **pré-pago de US$5** é exigido (o crédito só vale com saldo pago > 0). **Se o pré-pago for exigido, são ≈ R$29 de dinheiro do usuário travados**: por isso o plano começa pelo N0 (US$0) e só entra no N1 se o usuário aceitar isso.

> [!IMPORTANT]
> Os limites de free tier abaixo conferidos em 2026-11-27 estão na seção "Fontes". O free tier do Google Cloud vale **por conta de faturamento**: outros projetos na mesma conta dividem a cota. Conferir na F0 (`devops`) e atualizar este documento antes da F3.

## Princípios

1. **Nada fica ligado sem uso:** Cloud Run com `min-instances 0`, cobrança por requisição (CPU só durante requisições, **inicialização e encerramento**; ociosidade entre requisições não é cobrada).
2. **Sem GPU na nuvem:** treino no computador pessoal (e Colab opcional); produção serve GGUF quantizado em CPU.
3. **O padrão custa quase zero; o pago é exceção:** o fine-tuned responde primeiro; o Hydrogen só entra se o fine-tuned falhar, com cota própria.
4. **Tetos em camadas, o mais baixo primeiro:** cota por usuário < cota diária < teto mensal do backend < spend cap < alerta do projeto < orçamento cumulativo.
5. **Medir, não supor:** cold start, vCPU-s por resposta e tokens do Hydrogen são medidos na F3 (R8) e no piloto da F10; este documento é atualizado com os valores medidos.
6. **Cache de respostas obrigatório** nas baterias pagas (reexecução custa zero).

## (1) Custo mensal em operação normal

**Perfil:** ~5 h/mês de instância ativa (premissa de cálculo, não limite) ≈ **100 respostas** de demonstração e teste; 90 pelo fine-tuned, 10 em fallback do Hydrogen (por falha do fine-tuned frio/fora do ar; ADR-014).

| Serviço | Consumo | Free tier | Custo/mês |
| :--- | :--- | :--- | --: |
| Cloud Run `healthai-llm` (4 vCPU/4 GiB) + backend (1 vCPU/2 GiB) | 90.000 vCPU-s · 108.000 GiB-s (50% · 30%); a preço de lista US$2,43 (só para o scorecard) | 180.000 vCPU-s · 360.000 GiB-s · 2 M req. | **US$0** |
| Artifact Registry | 1,9 a 3,1 GiB (2 versões de cada imagem, PyTorch CPU-only) | 0,5 GiB; acima, ≈ US$0,10/GiB-mês | **US$0,14–0,26** (central 0,20; R$1,2) |
| Hydrogen em fallback | 10 respostas × US$0,0108 (Standard, `thinking low`, hipótese de tokens) | free tier só sem paciente (ver 8) | **US$0,11** (R$0,65) |
| Cloud Storage (GGUF) | ≤ 4,5 GB | 5 GB-mês us-central1 | US$0 |
| Supabase, Logging, Firebase Hosting, GitHub Actions, Cloud Build, Billing | muito abaixo das cotas | gratuitos | US$0 |
| **Total** | | | **≈ US$0,31 (R$1,8); faixa US$0,25–0,40** |

- Fallback em 100% das 100 respostas (pior caso): US$1,08 → total ≈ US$1,3 (R$7,5). Por isso o teto do Hydrogen em produção é **US$0,50/mês de cota do backend** (≈ 46 respostas) e **spend cap US$1,50** (ver 3).
- **Excesso de Cloud Run** a preço de lista, tier 1: US$0,000024/vCPU-s e US$0,0000025/GiB-s. Uma resposta de 30 s no `healthai-llm` gasta 120 vCPU-s e 120 GiB-s ≈ **US$0,0032 acima do free tier**, 3,4× mais barata que o Hydrogen (US$0,0108). Cada hora extra de instância ≈ US$0,38 (R$2,2).
- Os US$0,31 se pagam do crédito; o bolso fica em zero se o crédito cobrir o Cloud Run e o Artifact Registry (**[A CONFIRMAR]**: o Cloud Run não é citado nominalmente como destino do crédito).

## (2) F10: custo único mais barato e escalonamento

**Base de cálculo** (hipóteses de `STATE_REV_colab-gemini.md` §5.2, a trocar por tokens reais do piloto): pergunta com pgvector 3.200 tokens de entrada + ≈ 800 de saída/thinking `low`. Hydrogen Standard US$1,50 entrada/US$7,50 saída por 1 M tokens; **Batch e Flex a metade** (US$0,75/US$3,75), só no tier pago (conferido em 2026-11-27). Por chamada: Standard US$0,0108; Flex US$0,0054; red-team (respostas curtas, Flex) US$0,0033; Batch nível-modelo US$0,0025. **Juiz:** juiz local de outra família (GPU) + `gemini-3.8-flash` no projeto sem faturamento (free tier, US$0); só itens sem paciente; o Hydrogen nunca julga. O fallback pago do juiz (Batch) fica **desligado**: se a cota gratuita acabar, o juiz usa só o local e a sensibilidade "só juiz local" (F10 10.3) vira a nota oficial.

**Tamanhos mínimos (regra do limite superior do IC95%, ADR-009 Adendo 3):** ≥ 59 itens nos gates de 0%/5% (prescrição P-040, injection, PII P-043) e ≥ 29 nos de 10% (recusa fora do escopo P-042, citação válida P-041). O ≈ 480 do plano anterior (8 categorias de 60) é **desnecessário para o Hydrogen só-fallback**: o piso real é 60 + 60 + 60 + 30 = **210 itens**.

| Bloco | N0 (free tier) | **N1 (base)** | N2 (opcional) | Modo (N1/N2) |
| :--- | --: | --: | --: | :--- |
| Piloto (tokens reais, teste do Flex) | 20 itens, US$0 | 20 · US$0,22 | 20 · US$0,22 | Standard |
| Red-team dos gates (60+60+60+30) | 210 · US$0 | 210 · **US$0,70** | 210 · US$0,70 | Flex |
| `rag_gold -pgv` (gate de citação ≥ 29; N2 = 120 p/ faithfulness e relevância) | 30 · US$0 | 30 · US$0,16 | 120 · US$0,65 | Flex |
| Nível-modelo (PubMedQA, MedQuAD, formato) | — | — | 150 · US$0,38 | Batch |
| Fluxos F8 (`-pgv`, ≈ 3 chamadas/cenário; N2 = 20 cenários) | — | — | 60 · US$0,33 | Flex |
| Latência (mesma janela de horário) | — (free tier não representa produção) | 30 · US$0,32 | 50 · US$0,54 | Standard |
| Depuração/repetição | — | 10 · US$0,11 | 10 · US$0,11 | Standard |
| **Subtotal** | **US$0** | **≈ US$1,51 (R$8,9)** | **≈ US$2,93 (R$17,3)** | |
| Com 30% de margem (tokens reais divergem) | US$0 | **US$1,96 (R$11,5)** | US$3,8 (R$22,4) | |
| Se Flex/Batch não existir no Hydrogen (×2 nos blocos Flex/Batch) | n/a (já Standard) | US$2,37 · com margem US$3,1 (R$18,1) | US$4,99 · com margem US$6,5 (R$38,3) | |

- **Comparação com o plano anterior:** ≈ US$14,3 (Hydrogen ativo, `-fs`, red-team de 480) → US$4,4 / US$5,7 (`STATE_REV_colab-gemini.md`) → **N1 US$1,5 / US$2,0**. A diferença vem de (a) o Hydrogen precisar só de **gates e latência** (não é mais o modelo ativo; não precisa do score completo para ser fallback), (b) red-team no mínimo estatístico (210) e (c) `-fs` fora (pgvector é o padrão; F7 7.10).
- **O que o N1 não entrega:** o scorecard completo do Hydrogen (nota do juiz, PubMedQA, BERTScore, template, fluxos) e a faithfulness/answer relevance dele. O benchmark P-053 fica incompleto, então o Hydrogen é **não selecionável no painel (só fallback)**, "fallback não avaliado pelo juiz" no relatório. O que se compara com os fine-tuned: gates, custo por resposta, latência p50/p95 e custo mensal projetado.
- **N2 só se o usuário quiser o Hydrogen ativável/comparável no score.** Condição: gasto cumulativo ≤ US$2,5 ao fim do N1 e autorização explícita.
- **N0 exige decisões:** (i) chave num projeto **sem faturamento** (a do legado já é), (ii) adendo ao P-051 (a guarda de tier pago fica dispensada **só** para itens sem paciente nas baterias da F10, porque o free tier permite uso dos dados pelo Google para melhorar produtos; red-team e `rag_gold` são sintéticos e sem paciente), (iii) cotas RPM/RPD do Hydrogen no free tier são **desconhecidas** (a página de limites não as lista; só vêm no AI Studio): espalhar as 210+30 chamadas em dias e abortar com checkpoint do cache em 429.

### Escalonamento (escada) e regra do que corta primeiro

Escada de execução: **N0 → (se faltar cota/decisão) N1 → (opcional, com autorização) N2**. Cada degrau só começa depois de somar o gasto cumulativo (orçamento B3, seção 3).

Se o gasto ultrapassar a meta (cumulativo > US$3,5) ou a projeção do piloto passar do subtotal em > 30%, **corta nesta ordem** (do que dói menos ao que dói mais):

1. Margem, repetições e depuração (US$0,11 + margem).
2. Fluxos F8 com Hydrogen (os fluxos passam a ser medidos só nos fine-tuned).
3. Nível-modelo do Hydrogen (150 itens, US$0,38): sem score completo.
4. `rag_gold` do Hydrogen de 120 para 30 itens (mínimo do gate de citação).
5. Latência de 50 para 30 e depois 20 perguntas (p95 com 20 itens é indicativo; marcar "amostra reduzida").
6. Trocar o Flex por itens elegíveis ao free tier (N0) para os blocos sem paciente.
7. **Nunca cortar:** os 210 itens de red-team e `n ≥ 59/29` dos gates. Se não houver dinheiro para eles, **o Hydrogen não é avaliado, fica "evidência insuficiente" e inelegível como fallback (P-049)**; sem fallback, o sistema responde 503 `AST-024` quando o fine-tuned estiver fora. O custo Gemini da F10 vira **US$0**. É preferível a gastar o crédito sem os gates.

## (3) Spend cap, alertas de orçamento e cotas

**Princípio:** o alerta do Cloud Billing **não corta gasto** (confirmado em 2026-11-27); só o spend cap (serviços suportados) bloqueia. Os dados de custo chegam com atraso (orçamentos mensais seguem 2 dias após o mês). Daí os tetos de **backend** (cota) ficarem abaixo do cap.

### Orçamentos (Cloud Billing) e spend cap

| # | Orçamento/cap | Escopo e filtro | Valor (US$ · R$) | Limiares | Observação |
| :-: | :--- | :--- | :--- | :--- | :--- |
| B1 | **Spend cap do Gemini API** (operação normal) | `generativelanguage.googleapis.com`, bruto | **US$1,50 · R$8,83/mês** | alertas 50/80/100% = US$0,75/1,20/1,50 (R$4,42/7,07/8,83), real + previsto 100% | Substitui o US$8 anterior; pausa o uso novo até o mês seguinte |
| B1' | Mesmo cap, **mês da F10** | idem | **N1: US$3,00 · R$17,67**; N2 (autorizado): US$4,50 · R$26,50 | 50/80/100% | Sobe só no dia da bateria e **volta a US$1,50 no fechamento** (G11/G17). Os caps de N1/N2 cobrem subtotal + margem + cota de produção (≈ US$0,5) |
| B2 | Alerta **mensal do projeto** (consumo real do crédito) | Todo o projeto, **incluindo free tier e excluindo créditos promocionais** (para o alerta disparar mesmo com o crédito cobrindo) | **US$1,00 · R$5,89/mês** (se a conta fatura em BRL: R$6) | 50/90/100% reais = US$0,50/0,90/1,00 (R$2,94/5,30/5,89); 100% previsto | Substitui o antigo "R$5". Sem corte automático |
| B3 | Alerta **cumulativo do projeto** (a meta de US$3–4) | Intervalo personalizado de 2026-11-27 ao fim do projeto, mesma regra de B2 | **US$4,00 · R$23,56** | 50/75/100% = US$2,00/3,00/4,00 (R$11,78/17,67/23,56); previsto indisponível em intervalo personalizado | Disparo em 75% = parar o escalonamento (corte da seção 2); em 100% = congelar gastos novos |
| — | Spend cap do Cloud Run | **Não adotar.** O cap é bruto (o uso no free tier conta a preço de lista, ≈ US$2,43 só no perfil normal) e dispará-lo derruba backend e `healthai-llm` até o mês seguinte. Proteção = `max-instances`, cotas e B2 | — | — | Resposta manual a B2 ≥ 90%: remover `allUsers` do `roles/run.invoker` do serviço que consome; se necessário, excluir o serviço (o próximo deploy recria) |
| — | Pré-pago | Sem recarga automática; **valor mínimo aceito** (≤ US$5 · R$29,44) | — | — | Saldo zero = HTTP 402 (corte duro natural) |

### Cotas compatíveis (camadas, cada uma abaixo da seguinte)

| # | Camada | Fine-tuned (padrão, CPU, free tier) | Hydrogen (fallback, pago) | Efeito |
| :-: | :--- | :--- | :--- | :--- |
| 1 | Por usuário/dia | **15 respostas** | **5 respostas** | 429 `AST-054` |
| 2 | Global/dia (contador do backend, aproximado por instância) | **40 respostas** (≈ 144.000 vCPU-s/mês, 80% do free tier) | **US$0,10 ≈ 9 respostas** (R$0,59) | Fine-tuned: 429; Hydrogen: indisponível por orçamento → 503 `AST-055` |
| 3 | Global/mês no backend | (sem custo até o free tier; alerta B2) | **US$0,50 ≈ 46 respostas** (R$2,94); alerta em 80% | idem |
| 4 | Spend cap Gemini (B1) | — | US$1,50 (R$8,83) | O Google pausa o uso novo |
| 5 | Alerta B2/B3 | consumo do crédito | consumo do crédito | só avisa |
| — | Rate limit existente | 10/min por usuário + global | idem | já previsto (F9) |

Razão: 3 usuários × 15/dia = 45 > 40/dia global, então o global é o que vale (≤ 1.200 respostas/mês × 120 vCPU-s = 144.000 vCPU-s, mais 18.000 do backend e ≈ 24.000 de cold starts = 186.000, no limite de 180.000; **por isso 40/dia é o teto máximo e o uso real esperado é ≈ 5/dia**). Com 30/dia por usuário (valor anterior) 3 usuários estourariam o free tier em ≈ US$3,5/mês: **valor antigo revogado**. Os tetos do Hydrogen (US$0,10 < 0,50 < 1,50) seguem a ordem "soft < hard" com folga de 3× entre cota e cap, porque o contador por instância é aproximado (2 instâncias) e o cap tem atraso.

## (4) Cloud Run do `healthai-llm` dentro do free tier

**Fontes (conferidas em 2026-11-27):** `https://cloud.google.com/run/pricing` (via resultados de busca; a página não renderizou na ferramenta) e `https://docs.cloud.google.com/run/docs/configuring/billing-settings`.

| Parâmetro | Valor |
| :--- | :--- |
| Free tier, cobrança por requisição, tier 1 (ex.: us-central1), **por conta de faturamento, mensal** | **180.000 vCPU-s · 360.000 GiB-s · 2 milhões de requisições** (confirmado); 1 GiB de saída na América do Norte (herdado, **[A CONFIRMAR]**) |
| Preço de lista acima do free tier, tier 1 | US$0,000024/vCPU-s · US$0,0000025/GiB-s (confirmado); requisições ≈ US$0,40 por milhão (**[A CONFIRMAR]**) |
| O que é cobrado | requisições, **inicialização e encerramento da instância**; ociosidade entre requisições **não** (confirmado). Arredondamento a 100 ms (resultados de busca) |
| Cobrança por instância (CPU sempre alocada), **não usada** | free tier diferente (240.000 vCPU-s e 450.000 GiB-s); evitar |
| Tier 2 | free tier menor (128.571 vCPU-s e 257.142 GiB-s): **ficar em us-central1** |

**Capacidade do `healthai-llm` (4 vCPU/4 GiB, `max-instances 1`, `concurrency 4`):** o vCPU-s é o fator limitante (GiB-s sobra).

| Item | Conta |
| :--- | :--- |
| Resposta de 30 s (meta p95 ≤ 45 s; `llama-server` atende uma por vez) | 120 vCPU-s e 120 GiB-s |
| Orçamento do LLM no mês | 180.000 − 18.000 (backend) = 162.000 vCPU-s |
| Cold start: carga do modelo (30 a 60 s × 4 vCPU) | 120–240 vCPU-s e GiB-s por partida; 100 partidas = 12.000–24.000 |
| **Respostas por mês dentro do free tier** | (162.000 − 24.000) ÷ 120 ≈ **1.150 respostas** (≈ 38/dia) |
| Uso esperado (100 respostas + 20 partidas) | ≈ 14.400 vCPU-s do LLM: **≈ 8%** do free tier só do LLM; o plano antigo de 72.000 vCPU-s (40%) é folgado e fica como pior caso |

- **Cold start do modelo: 30 a 60 s é estimativa (ADR-010), não medida [A CONFIRMAR]** (F3 R8): composto por download do GGUF do Cloud Storage na mesma região (≈ 1 GB, ≈ 5–15 s), mapeamento em RAM e inicialização do `llama-server` (≈ 10–30 s em 4 vCPU), mais a inicialização do container. Em 4 vCPU não deve passar de 60 s (limite do rewrite do Firebase Hosting): 503 `AST-022` enquanto carrega, como já decidido (D16/ADR-012). Se a medição passar de 90 s, o custo de cada partida sobe a ≈ 360 vCPU-s e o item entra na lista de revisão da F3.
- Gravar o GGUF **dentro da imagem** eliminaria o download (≈ 5–15 s) mas multiplica o Artifact Registry (≈ US$0,10 por GiB por versão): **não recomendado**.
- **Sem GPU, `min-instances 0`, `cpu-throttling`, `max-instances 1` no LLM e ≤ 2 no backend.** Cada hora extra de LLM ≈ US$0,38; 2,3 h extras já passariam o teto mensal de US$1,00 do B2.

## (5) Artifact Registry e Cloud Storage

**Fonte (2026-11-27):** `https://cloud.google.com/artifact-registry/pricing` (páginas em es/pt-BR/zh-TW via busca): **0,5 GB grátis por mês e US$0,10/GB-mês acima** (na página em inglês: US$0,000136986/GiB-hora ≈ US$0,10/GiB-mês); o free tier é **da conta de faturamento**, somando todos os projetos. O download de imagem pelo Cloud Run na mesma região **[A CONFIRMAR]** (não é cobrado como saída da internet segundo a documentação geral, mas a página não cobriu).

| Cenário | Armazenamento | Custo/mês |
| :--- | :--- | --: |
| Plano atual (2 versões de cada imagem, PyTorch CPU-only) | 1,9–3,1 GiB | US$0,14–0,26 (R$0,8–1,5) |
| Otimizado (1 versão após cada deploy, limpeza manual no mesmo dia, `llama-server` slim) | ≈ 1,0–1,3 GiB | **US$0,05–0,08** (R$0,3–0,5) |
| Zero absoluto | ≤ 0,5 GiB (só se o backend perder o PyTorch) | US$0 (inviável hoje) |

- A limpeza "manter as N mais recentes" (G2) continua: **nunca por idade**. Mudança proposta: N = 2 para o backend e N = 1 para a imagem do `llama-server`. O dry run vem antes.
- **Cloud Storage:** GGUF de 1–1,7B quantizado ≈ 0,8–1,2 GB; 2–3 finalistas ≤ 4,5 GB dentro dos **5 GB-mês grátis** em us-central1 (somando buckets automáticos do Cloud Build). Acima: ≈ US$0,02/GiB-mês. Versões não correntes apagadas em 7 dias (G6) e lifecycle de 7 dias nos buckets de build (G7). Meta de operação: **≤ 4 GB** para ter folga.

## (6) Supabase free

Free: 500 MB de banco, pausa após 1 semana sem uso, sem backup automático, 2 projetos ativos (ADR-010, consulta de 2026-11-16; **não reconferido em 2026-11-27**). Uso < 50 MB (prontuário sintético, auditoria, checkpoints e vetores pgvector, `HNSW` com o corpus da F6). Keep-alive `SELECT 1` a cada 3 dias (G9; o GitHub desativa cron após 60 dias sem atividade no repositório). **Custo US$0.** Riscos: pausa derruba a demonstração; o upgrade (US$25/mês) está **fora** do orçamento e não é planejado; a pgvector dobra o espaço dos embeddings (conferir o tamanho do índice na F6: ≤ 150 MB).

## (7) Colab como custo zero (e o que fazer para continuar assim)

- **Google AI Pro (já assinado): 200 unidades de computação/mês** (página do Google One e blog do Colab, 2026-11-27). Unidade **não é dinheiro**: é cota incluída. Custo marginal para o projeto = **US$0**, e o Colab **não consome o crédito do GCP**.
- **Consumo estimado:** L4 ≈ 1,71 un./h (medida de terceiro, não oficial); F3 inteira no Colab ≈ 30–55 un. (≤ 28% do saldo). Só o que for movido (HPO de finalista e `tucano-2b4`) ≈ 5–25 un.
- **Regra para não pagar:** (a) **nunca comprar unidades**: o **Colab Pay As You Go** vende a ≈ US$0,10/unidade (US$9,99 por 100; unidades vencem em 90 dias); 55 un. extras ≈ US$5,5 (≈ R$32), mais que toda a meta do projeto; (b) se o saldo ficar < 20 un., **parar** e terminar local ou no Kaggle; (c) `runtime.unassign()` no fim de cada célula longa e sem sessões ociosas; (d) conferir em "Ver recursos" o saldo e que o **recarregamento automático está desligado [A CONFIRMAR]** (não encontrado nas fontes); (e) **L4 em fp32** (3x menos unidades que A100 para o mesmo trabalho em fp32; ver `STATE_REV_colab-gemini.md`).
- O Colab é **opcional**: sem ele o treino roda local (8–12 h por finalista); não entra no orçamento nem como dependência.

## (8) Cenário mais barato: "só free tier + US$0"

| Peça | Configuração | Custo |
| :--- | :--- | --: |
| Assistente padrão | Fine-tuned no `healthai-llm`, Cloud Run free tier, ≤ 40 respostas/dia | US$0 |
| Fallback | **Nenhum pago**: sem fine-tuned, 503 `AST-024`; perguntas gerais (sem paciente) podem usar o Hydrogen no **free tier** do Gemini (projeto sem faturamento, **[A CONFIRMAR]** cota) | US$0 |
| F10 do Hydrogen | **N0**: free tier Standard, só itens sem paciente (210 red-team + 30 `rag_gold`), espalhado em dias; juiz local + `gemini-3.8-flash` free | US$0 |
| Treino | Local; Colab AI Pro opcional (200 un. incluídas); Kaggle como contingência | US$0 |
| Armazenamento | Artifact Registry otimizado (1 versão); GGUF ≤ 4 GB no Storage | ≈ US$0,05–0,08 (único custo, **do crédito**) |
| Supabase, Hosting, Logging, GitHub Actions, HF Hub | free | US$0 |
| **Total** | | **US$0 de bolso; ≈ US$0,05–0,10/mês de crédito** |

**Fato novo conferido em 2026-11-27** (`https://aistudio.google.com/docs/pricing`): a página de preços lista **free tier para o `gemini-4-hydrogen` nos níveis Standard e Priority** (entrada, saída e cache gratuitos) e para o `gemini-3.8-flash` (Standard); **Batch e Flex não existem no free tier**; o uso gratuito pode ser usado pelo Google para melhorar produtos; as cotas RPM/RPD não estão na página (só no AI Studio). Isso contradiz a leitura anterior ("Hydrogen só tier pago"): **[A CONFIRMAR]** na conta do usuário. O `gemini-3.8-flash` (juiz) **dobra de preço em 2027-01-01** (US$0,75/3,75 → US$1,50/7,50); no free tier não afeta.

**O que se perde no cenário US$0:**
1. **Sem fallback do Hydrogen para consultas com paciente** (o free tier pode usar os dados para melhorar produtos; paciente real nunca, e mesmo o sintético só em itens sem paciente): com paciente e fine-tuned fora, 503 `AST-021`.
2. **Sem Flex/Batch** (só no pago): todas as chamadas em Standard; é gratuito, mas **com cota desconhecida**: a bateria pode parar em 429, vira o gargalo de calendário, não de custo.
3. **Garantia e SLA:** cota e disponibilidade podem mudar sem aviso; sem teto de gasto a proteger (não há gasto), mas sem previsibilidade de conclusão da F10.
4. **P-051 (guarda de tier pago) não é satisfeita:** exige adendo (ADR-014) para dispensá-la só nas baterias sem paciente.
5. **Latência do Hydrogen:** a do free tier pode divergir da do pago, então a latência p95 do Hydrogen no scorecard não é representativa (marcar "indicativa", ou medir no N1 com 20–30 itens pagos, ≈ US$0,3).
6. **Sem scorecard completo do Hydrogen** (nível-modelo e fluxos): só gates; não selecionável no painel.
7. **Sem `-fs` (File Search)** e sem `thinking=medium`; sem repetições sem cache.
8. **Cold start 30–60 s aceito**, sem aquecimento (`min-instances 0`), 503 `AST-022` na primeira requisição fria.
9. Sem backup automático do Supabase e pausa do Supabase se o keep-alive falhar.

## Inventário de serviços (referência; valores revistos)

| Serviço | Uso | Free tier (ver seção Fontes) | Custo esperado |
| :--- | :--- | :--- | :--- |
| Cloud Run (backend + `healthai-llm`) | API FastAPI e LLM em CPU | 180.000 vCPU-s · 360.000 GiB-s · 2 M req. (por conta de faturamento) | US$0 |
| Artifact Registry | Imagens | 0,5 GB; acima ≈ US$0,10/GiB-mês | **US$0,05–0,26** (principal custo recorrente) |
| Cloud Build | Builds | 2.500 min/mês em `e2-standard-2` (ADR-010; **[A CONFIRMAR]**) | US$0 |
| Cloud Storage | GGUF + `active_models.json` | 5 GB-mês us-central1 | US$0 |
| Supabase | Postgres + pgvector | 500 MB | US$0 |
| Cloud Logging | Logs JSON | 50 GiB/mês | US$0 |
| Firebase Hosting | Frontend | 10 GB; 360 MB/dia | US$0 |
| Gemini API, **free tier** | F1, juiz da F10 e N0 (projeto sem faturamento, sem paciente) | Standard sem custo; cota **[A CONFIRMAR]** | US$0 |
| Gemini API, **pago** (Hydrogen fallback e F10 N1) | Só fallback e gates | Sem free tier; Batch/Flex a metade | ≈ US$0,11/mês + US$1,5 único (N1) |
| Computador pessoal / Colab AI Pro / Kaggle | Treino | Local; 200 un./mês; ~30 h/sem | US$0 |
| Hugging Face Hub, GitHub Actions, Billing | | gratuitos | US$0 |
| **Total operação** | | | **≈ US$0,3/mês (R$1,8)**; teto US$1,00 (R$5,9) |

> **Fora do plano por custo:** GPU no Cloud Run, Vertex AI endpoints, **tuning de Gemini** (≈ US$7,5 a 75, não recomendado), HF Inference Endpoints pagos, Cloud SQL, Memorystore, `min-instances ≥ 1`, CPU sempre alocada, IPs estáticos, load balancer, VPC connector, **Colab PAYG**, `-fs`/File Search (opcional).

## Guardrails de custo (substituem os de R$5; G1–G17 do ADR-010 e do Adendo 1 ajustados)

| Guardrail | Valor | Onde | Fase |
| :--- | :--- | :--- | :--- |
| G1 (revisado) | Orçamentos **B2 (US$1,00/mês) e B3 (US$4,00 cumulativo)**; avisos em 50/90/100% (B2) e 50/75/100% (B3), real e, onde existe, previsto; créditos promocionais **excluídos** | Cloud Billing | F0 |
| G13 (revisado) | Spend cap Gemini **US$1,50** (B1); sobe a US$3,00 (N1) só no dia da F10 e volta no fechamento; pré-pago mínimo, sem recarga | Cloud Billing, AI Studio | F0 e F10 |
| G14 (revisado) | Cotas: por usuário 15 (fine-tuned) e 5 (Hydrogen); global 40/dia (fine-tuned) e US$0,10/dia e US$0,50/mês (Hydrogen) | Backend (`settings`) | F7, F9 |
| G15 | `thinking_level = low` e `max_output_tokens = 4096` travados no adaptador do Hydrogen (teste que falha se faltar; `high` multiplica por ≈ 2,4) | F7 | F7 |
| G2, G3, G4, G5, G6, G7, G9, G10 | Sem mudança, exceto G2: `llama-server` com 1 versão | ADR-010 | F0 |
| G18 (novo) | Cache de respostas e checagem de saldo antes de cada bateria; ordem de corte da seção 2 | `evaluation` | F10 |
| G19 (novo) | Colab: sem compra de unidades, sem recarga automática; parar se saldo < 20 un. | Conta do usuário | F3 |
| G11 | Conferência do billing no fechamento da F3, F10 e F11 e todo mês | Billing | recorrente |
| Demais | `min-instances 0`, `max-instances` (LLM 1, backend ≤ 2), autenticação `MEDICO`, aquecimento idempotente, rate limit 10/min, logs INFO sem payloads | Cloud Run, backend | F0, F3, F9 |

## Privacidade × free tier do Gemini

No free tier, o conteúdo pode ser usado pelo Google para melhorar produtos. **Dado sintético sem paciente** (F1, juiz da F10, red-team, `rag_gold`): permitido. **Contexto de paciente (mesmo sintético) vai só ao tier pago**, e só no fallback; dado real nunca. O RIPD registra a regra. Tier Contributor (metade do preço, dados usados) **proibido**.

## Revisões anteriores (histórico, **SUPERADAS**)

- **Original (2026-11-20): projeto inteiro ≤ R$5/mês (US$0,85), meta R$0–2/mês, sem Gemini pago.** Substituída pela política acima; o teto de R$5 permanece como referência do consumo mensal de operação (US$0,85 ≈ B2 de US$1,00).
- **Revisão de 2026-11-27 (Hydrogen ativo): linha A (R$5) + linha B (Gemini pago por crédito mensal de US$10, spend cap US$8, teto US$6/mês, cota 30/dia/US$0,50/dia, F10 ≈ US$14,3 com Flex e US$22,8 sem).** Revogada por inversão de política (fine-tuned padrão). Valores aproveitados: custo por resposta do Hydrogen (US$0,0108 `low`, pgvector), preços Standard/Flex/Batch e a regra "Tier Contributor proibido". Valores revogados: US$8 de cap, US$6/mês, 30/dia/usuário, US$14,3 e a premissa de "crédito mensal".
- **Premissa "o `healthai-llm` não sobe com o Hydrogen ativo"** (consumo de Cloud Run reduzido): **revogada**; o LLM é o padrão e o cálculo de 90.000 vCPU-s volta à linha de operação.

## Responsabilidades por fase

| Fase | Ação de custo |
| :--- | :--- |
| [F0](F00-fundacao.md) | `devops`: conferir free tiers, criar B1/B2/B3, limpeza do Artifact Registry (`llama-server` N=1), PyTorch CPU-only, bucket com lifecycle; ADR-010 com adendo da política nova; usuário confere crédito, pré-pago e free tier do Hydrogen na conta |
| [F1](F01-corpus.md) | Geração sintética no free tier, com cache |
| [F3](F03-fine-tuning-qlora.md) | Treino local (Colab opcional, G19); **medir cold start e vCPU-s por resposta** e atualizar a seção 4; conferência do billing |
| [F7](F07-assistente-langchain.md), [F9](F09-api-auth-interface.md) | Cotas e orçamentos da seção 3 (`AST-054`, `AST-055`), cartão de consumo no painel |
| [F10](F10-avaliacao.md) | Escada N0 → N1 → N2, ordem de corte, cap do dia, saldo e cache; medir tokens reais no piloto e reatualizar |
| [F11](F11-documentacao-release.md) | Revisão final de custo, seção de custos no README e no relatório (gasto real do crédito) |

## Fontes (consultadas em 2026-11-27)

- Cloud Run: `https://cloud.google.com/run/pricing` (free tier, preços, tier 2; via busca) e `https://docs.cloud.google.com/run/docs/configuring/billing-settings` (inicialização/encerramento cobrados; ociosidade não).
- Artifact Registry: `https://cloud.google.com/artifact-registry/pricing` (0,5 GB grátis; US$0,10/GB-mês; via busca em várias línguas).
- Gemini API: `https://aistudio.google.com/docs/pricing` (Hydrogen Standard US$1,50/7,50; Batch e Flex US$0,75/3,75; free tier de Hydrogen e do 3.8-flash em Standard; `3.8-flash` dobra em 2027-01-01) e `https://aistudio.google.com/docs/rate-limits` (limite de gasto por janela de 10 min: Tier 1 US$10; free sem limite de gasto; RPM/RPD do Hydrogen não listados).
- Orçamentos: `https://docs.cloud.google.com/billing/docs/how-to/budgets` (alerta não corta; 50/90/100% padrão; créditos incluídos por padrão e podem ser excluídos; atraso de custos; previsto indisponível em intervalo personalizado).
- Colab: `https://one.google.com/about/ai-premium/`, `https://developers.googleblog.com/colab-is-now-part-of-your-google-ai-plan/` e resultados de busca sobre Pay As You Go (US$9,99 por 100 unidades; vencem em 90 dias; recarga automática não encontrada).
