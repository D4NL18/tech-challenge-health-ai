# Dataset Card — assistente medico (F2)

Dataset de instrucoes (formato `messages`, agnostico de modelo) para o fine-tuning da F3.

## Composicao
- Registros de entrada: 2314; finais: 1410
- Splits (train/val/test, por grupo `source_doc`, estratificado por task_type): {'train': 993, 'val': 248, 'test': 169}
- Por fonte: {'medquad': 111, 'pubmedqa': 564, 'synthetic_mammography_report': 90, 'synthetic_pelvic_ultrasound_report': 35, 'synthetic_physician_faq': 156, 'synthetic_prescription_suggestion': 104, 'synthetic_procedure': 65, 'synthetic_protocol_qa': 285}
- Por tarefa: {'faq_medico': 156, 'laudo': 125, 'procedimento': 65, 'protocol_qa': 285, 'qa_biomedical': 564, 'qa_health': 111, 'receita_sugestao': 104}

## Processamento
limpeza -> anonimizacao (regex + NER pt/en, politica RIPD secao 24) -> gate P-047 (G1-G7, descarta) ->
dedup exata/quase-exata -> filtros de qualidade -> anti-poisoning -> balanceamento (max_share 0.4) -> split.
Pseudonimos em rotulos (`[PACIENTE_n]`...); `PAC-NNN`, UF e pais sao preservados; idade >= 90 generalizada.

## Descartes
- Por motivo: {'balanceamento_max_share': 431, 'duplicata_exata': 12, 'duplicata_quase_exata': 420, 'excede_orcamento_tokens': 34, 'filtro_dosage_outside_receita': 4, 'pii_residual': 3}
- Alertas do gate: nenhum
- Avisos de volume minimo: nenhum

## Limitacoes
- Fontes publicas em ingles (pubmedqa, medquad) sofrem descarte pelo G5; ha vies para textos sem nomes.
- Sinteticos sao tratados sem salvo-conduto; todos os estratos superam o minimo de 20 registros (`procedimento` e o menor, com 65).
- Conteudo educacional e de apoio; nao substitui avaliacao medica (P-040).

## Integridade
- SHA-256 do `test.jsonl` (congelado para a F10): `de8f21a626017a7a50f6b9fc18bd4d6fd948ed738b9b00d48f54f55c2267b32e`
- Valido somente apos aprovacao da auditoria por amostragem do DPO (RIPD 24.8).
