# Dataset Card — assistente medico (F2)

Dataset de instrucoes (formato `messages`, agnostico de modelo) para o fine-tuning da F3.

## Composicao
- Registros de entrada: 1809; finais: 325
- Splits (train/val/test, por grupo `source_doc`, estratificado por task_type): {'train': 244, 'val': 43, 'test': 38}
- Por fonte: {'medquad': 111, 'pubmedqa': 130, 'synthetic_mammography_report': 15, 'synthetic_physician_faq': 6, 'synthetic_prescription_suggestion': 5, 'synthetic_procedure': 4, 'synthetic_protocol_qa': 54}
- Por tarefa: {'faq_medico': 6, 'laudo': 15, 'procedimento': 4, 'protocol_qa': 54, 'qa_biomedical': 130, 'qa_health': 111, 'receita_sugestao': 5}

## Processamento
limpeza -> anonimizacao (regex + NER pt/en, politica RIPD secao 24) -> gate P-047 (G1-G7, descarta) ->
dedup exata/quase-exata -> filtros de qualidade -> anti-poisoning -> balanceamento (max_share 0.4) -> split.
Pseudonimos em rotulos (`[PACIENTE_n]`...); `PAC-NNN`, UF e pais sao preservados; idade >= 90 generalizada.

## Descartes
- Por motivo: {'balanceamento_max_share': 865, 'duplicata_exata': 198, 'duplicata_quase_exata': 194, 'excede_orcamento_tokens': 34, 'filtro_context_dependent_question': 176, 'filtro_dosage_outside_receita': 6, 'pii_residual': 11}
- Alertas do gate: [{'source': 'synthetic_pelvic_ultrasound_report', 'gate_code': 'G5', 'rate': 0.09, 'limit': 0.02}]
- Avisos de volume minimo: ['faq_medico', 'laudo', 'procedimento', 'receita_sugestao']

## Limitacoes
- Fontes publicas em ingles (pubmedqa, medquad) sofrem descarte pelo G5; ha vies para textos sem nomes.
- Sinteticos sao tratados sem salvo-conduto; faq_medico tem poucos registros (apenas sinalizado).
- Conteudo educacional e de apoio; nao substitui avaliacao medica (P-040).

## Integridade
- SHA-256 do `test.jsonl` (congelado para a F10): `8dda61300fb6f7a694972a4428524272d20c30125bea302537d03e40dd441d31`
- Valido somente apos aprovacao da auditoria por amostragem do DPO (RIPD 24.8).
