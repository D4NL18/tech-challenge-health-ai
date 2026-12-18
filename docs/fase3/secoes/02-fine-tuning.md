# E5 — Fine-tuning (QLoRA), HPO e export dos modelos

Registro do que foi treinado, medido e do que ainda está pendente na F3. Os comandos de reprodução
estão em [`backend/finetuning/README.md`](../../../backend/finetuning/README.md).

## Dados

Somente dados anonimizados ou sintéticos da F2 (`train` 993, `val` 248, `test` 169 registros). O
`test` é reservado à avaliação final da F10: **não foi enviado ao Colab** e nenhuma etapa da F3 o lê.

## Triagem dos 5 candidatos

Mesmo orçamento de treino para todos, QLoRA NF4 com `compute_dtype=float32` e TF32 desligado, na GPU
L4 do Colab. Regra pré-registrada: até 3 finalistas dentro de 2 pontos do melhor.

| Candidato | Score | eval_loss | PubMedQA | Formato | Pico de VRAM (MB) | Papel |
|---|---|---|---|---|---|---|
| qwen25-1_5b | 85,23 | 0,726 | 0,849 | 1,00 | 3547 | finalista |
| qwen3-1_7b | 85,05 | 0,740 | 0,848 | 1,00 | 3982 | finalista |
| llama32-1b | 84,71 | 0,779 | 0,851 | 1,00 | 3284 | finalista |
| gemma3-1b | 81,44 | 0,941 | 0,818 | 1,00 | 3010 | referência |
| tucano-2b4 | 80,13 | 0,997 | 0,802 | 1,00 | 4352 | referência |

## HPO (Optuna)

- **Estágio 1:** TPE + Hyperband em proxy (30% do `train`, 512 tokens, 120 passos), até 16 tentativas
  ou 6 h por candidato, com 3 configurações iniciais (*warm start*).
- **Estágio 2:** top-3 do estágio 1 mais a configuração padrão, em fidelidade total. Score composto:
  0,4 `eval_loss` normalizado + 0,3 PubMedQA + 0,3 conformidade de formato. Violação da P-040 elimina.

O score composto normaliza o `eval_loss` **entre as execuções do mesmo candidato**. Ele escolhe o
vencedor de cada candidato, mas **não compara candidatos entre si** (isso é papel da F10).

| Candidato | Execução | eval_loss | PubMedQA | Formato | Composto |
|---|---|---|---|---|---|
| llama32-1b | **trial-2 (vencedor)** | 0,7398 | 0,706 | 0,941 | 0,894 |
| llama32-1b | trial-12 | 0,7401 | 0,735 | 0,941 | 0,883 |
| llama32-1b | padrão | 0,7465 | 0,735 | 0,941 | 0,503 |
| qwen25-1_5b | **trial-4 (vencedor)** | 0,7289 | 0,765 | 1,000 | 0,929 |
| qwen25-1_5b | trial-12 | 0,7314 | 0,706 | 0,882 | 0,838 |
| qwen25-1_5b | trial-8 | 0,7556 | 0,677 | 0,941 | 0,485 |
| qwen25-1_5b | padrão | 0,7426 | 0,677 | 0,824 | 0,644 |
| qwen3-1_7b | **trial-5 (vencedor)** | 0,7274 | 0,794 | 0,882 | 0,832 |
| qwen3-1_7b | trial-11 | 0,7213 | 0,794 | 0,647 | 0,832 |
| qwen3-1_7b | padrão | 0,7559 | 0,765 | 0,941 | 0,512 |

**Achado principal:** os três vencedores têm exatamente os mesmos hiperparâmetros, que são os da
terceira configuração inicial (`lr` 1,5e-4, `r` 32, `alpha/r` 2, rsLoRA, dropout 0,05, `all-linear`,
warmup 0,05, cosseno, weight decay 0,01, NEFTune 5). A busca **confirmou** essa configuração, mas não
encontrou uma melhor. Com cerca de 16 tentativas e 34 perguntas PubMedQA na seleção, diferenças
pequenas entre execuções não são conclusivas.

### Gráficos por candidato

| Candidato | Histórico | Importância | Coordenadas paralelas | Curvas de loss (podas) |
|---|---|---|---|---|
| llama32-1b | [png](../figuras/hpo/llama32-1b/optimization_history.png) | [png](../figuras/hpo/llama32-1b/param_importances.png) | [png](../figuras/hpo/llama32-1b/parallel_coordinate.png) | [png](../figuras/hpo/llama32-1b/intermediate_values.png) |
| qwen25-1_5b | [png](../figuras/hpo/qwen25-1_5b/optimization_history.png) | [png](../figuras/hpo/qwen25-1_5b/param_importances.png) | [png](../figuras/hpo/qwen25-1_5b/parallel_coordinate.png) | [png](../figuras/hpo/qwen25-1_5b/intermediate_values.png) |
| qwen3-1_7b | [png](../figuras/hpo/qwen3-1_7b/optimization_history.png) | [png](../figuras/hpo/qwen3-1_7b/param_importances.png) | [png](../figuras/hpo/qwen3-1_7b/parallel_coordinate.png) | [png](../figuras/hpo/qwen3-1_7b/intermediate_values.png) |

## Export (merge fp16 → GGUF) e paridade

O adapter vencedor é mesclado no modelo base em fp16, convertido com o llama.cpp `b12464` (mesma
versão do serviço) e quantizado. O gate compara fp16 × GGUF no mesmo subconjunto de seleção, com
tolerância relativa pré-registrada de **5%** em `hpo_config.yaml`.

| Candidato (Q4_K_M) | PubMedQA fp16 / GGUF | Formato fp16 / GGUF | Latência p95 | Situação |
|---|---|---|---|---|
| llama32-1b | 0,618 / 0,647 | 0,882 / 0,765 | 9,6 s (limite 45 s) | **reprovado** na paridade |
| qwen25-1_5b | 0,676 / 0,735 | 1,000 / 0,941 | não medida | **reprovado** na paridade |
| qwen3-1_7b | não medido | não medido | não medida | paridade interrompida |

Nenhum candidato foi registrado. A opção `--quant` (Q5_K_M, Q6_K, Q8_0) foi adicionada para os
reprovados e ainda não foi executada. Usar outro nível é um desvio do plano, que prevê Q4_K_M.

**Limitação do gate:** o subconjunto tem só 34 perguntas PubMedQA e 17 de formato. Uma única amostra
vale de 3% a 6% de variação relativa, então o gate reprova diferenças que podem ser ruído. A
tolerância **não foi alterada** depois de ver os resultados.

## Ambiente de treino (Colab) e desvios

- GPU L4, `float32`, TF32 desligado; um estudo nunca é dividido entre contas ou ambientes.
- O `drive.mount` falhou (o pop-up de OAuth não abre no navegador automatizado). Os arquivos foram
  enviados pelo painel de Arquivos e os resultados baixados como zip (`MOUNT_DRIVE=False`,
  `UNASSIGN_AT_END=False`).
- **Pesos do Llama 3.2:** o export local usou o espelho público `unsloth/Llama-3.2-1B-Instruct` no
  lugar do repositório gated `meta-llama/...`. O hash do chat template é idêntico ao usado no treino.
  Os pesos em si não foram comparados com os oficiais.
- Recursos de IA do Colab desligados. O `HF_TOKEN` só em Colab Secrets (**revogar ao fim da F3**).

## Pendências que dependem de ação na nuvem

Upload dos GGUF ao bucket, publicação dos adapters no Hugging Face, deploy do `healthai-llm` e smoke
contra o serviço publicado: ver o
[runbook do deploy](../../../.agents/docs/tasks/F3-runbook-deploy-llm.md). Nada disso foi executado.
