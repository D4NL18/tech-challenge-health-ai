#!/bin/sh
# Ponto de entrada do healthai-llm: llama-server em modo router (F3, 3.10).
#  - porta: $PORT (injetada pelo Cloud Run; 8080 fora dele);
#  - --models-preset: um modelo por finalista, gerado por llm_service/render_config.py (ctx-size,
#    threads e parallel fixos por modelo; nenhuma chave de descarga por ociosidade);
#  - --models-max 1: só o modelo ativo fica em memória; pedir outro `model` descarrega o atual;
#  - --no-ui: sem interface web (o serviço é só API e fica atrás de IAM).
# Argumentos extras ("$@") entram no fim, para diagnóstico local (ex.: -lv 4).
set -eu

PORT="${PORT:-8080}"

exec /app/llama-server \
    --host 0.0.0.0 \
    --port "${PORT}" \
    --models-preset /app/models.ini \
    --models-max 1 \
    --no-ui \
    "$@"
