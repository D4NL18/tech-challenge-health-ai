# syntax=docker/dockerfile:1
# ==============================================================================================
# healthai-llm — llama-server (llama.cpp) em modo router, CPU portátil (F3, passo 3.10)
# ==============================================================================================
# Contexto de build: backend/llm_service/  (docker build -f backend/llm_service/Dockerfile backend/llm_service)
#
# O que a imagem leva: o `llama-server`, as bibliotecas do ggml (uma variante de CPU por conjunto de
# instruções, escolhida em TEMPO DE EXECUÇÃO) e o preset `models.ini` gerado por `render_config.py`.
# O que ela NÃO leva: pesos (o bucket healthai-llm-models é montado em /models, somente leitura),
# finetuning/, data/, datasets, requirements-training.txt, Python, testes. O contexto de build é só
# esta pasta e o `.dockerignore` ao lado é uma lista de permissão (entrypoint.sh e models.ini).
#
# Versão do llama.cpp FIXA por ARG. b12464 é exatamente o build validado na F0 (A9 do runbook):
# `llama-server 1.0.0-dev (build 12464, commit d3c3e242c)`, com modo router, `--models-preset`
# e `--models-max 1`. O commit é conferido no build: se a tag for movida, o build falha.
# Para atualizar: trocar os DOIS ARGs juntos, regerar/reconverter os GGUF com a mesma versão
# (merge_and_export usa o llama.cpp do servidor) e repetir o smoke da R8.
#
# CPU portátil: o Cloud Run pode alocar processadores diferentes do da máquina de build. Por isso
# GGML_NATIVE=OFF (nada de -march=native) e GGML_CPU_ALL_VARIANTS + GGML_BACKEND_DL: o ggml compila
# todas as variantes (sse42, haswell, skylakex, zen4, ...) como .so e escolhe a melhor ao iniciar.
# ==============================================================================================

ARG UBUNTU_VERSION=24.04
ARG LLAMA_CPP_REF=b12464
ARG LLAMA_CPP_COMMIT=d3c3e242c16b8cbf51400fad410cd69b22d64f35

# ---------------------------------------------------------------------------------------------
# Estágio 1: compila só o `llama-server` e as bibliotecas dele
# ---------------------------------------------------------------------------------------------
FROM ubuntu:${UBUNTU_VERSION} AS build

ARG LLAMA_CPP_REF
ARG LLAMA_CPP_COMMIT

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential cmake git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src

# Busca exatamente o commit fixado (imutável), sem histórico, e confere o hash.
RUN git init --quiet . \
    && git remote add origin https://github.com/ggml-org/llama.cpp.git \
    && git fetch --quiet --depth 1 origin "${LLAMA_CPP_COMMIT}" \
    && git checkout --quiet FETCH_HEAD \
    && test "$(git rev-parse HEAD)" = "${LLAMA_CPP_COMMIT}"

# Flags:
#  - GGML_NATIVE=OFF + GGML_CPU_ALL_VARIANTS=ON + GGML_BACKEND_DL=ON: binário portátil (ver cabeçalho);
#  - LLAMA_BUILD_UI=OFF e LLAMA_USE_PREBUILT_UI=OFF: sem interface web embutida (o servidor roda
#    com --no-ui) e sem baixar assets do Hugging Face durante o build;
#  - LLAMA_OPENSSL=OFF / LLAMA_CURL=OFF: o servidor não baixa modelos nem fala HTTPS (pesos vêm do volume);
#  - LLAMA_BUILD_NUMBER/COMMIT: o clone raso não tem histórico, então o número do build é informado
#    para `llama-server --version` bater com a tag fixada.
RUN cmake -S . -B build \
        -DCMAKE_BUILD_TYPE=Release \
        -DGGML_NATIVE=OFF \
        -DGGML_BACKEND_DL=ON \
        -DGGML_CPU_ALL_VARIANTS=ON \
        -DBUILD_SHARED_LIBS=ON \
        -DLLAMA_BUILD_TESTS=OFF \
        -DLLAMA_BUILD_EXAMPLES=OFF \
        -DLLAMA_BUILD_UI=OFF \
        -DLLAMA_USE_PREBUILT_UI=OFF \
        -DLLAMA_OPENSSL=OFF \
        -DLLAMA_CURL=OFF \
        -DLLAMA_BUILD_NUMBER="${LLAMA_CPP_REF#b}" \
        -DLLAMA_BUILD_COMMIT="${LLAMA_CPP_COMMIT}" \
    && cmake --build build --config Release --target llama-server -j "$(nproc)"

# Reúne o executável e todas as bibliotecas (.so, incluindo as variantes de CPU) numa pasta só.
RUN mkdir -p /out \
    && cp build/bin/llama-server /out/ \
    && find build -name "*.so*" -exec cp -P {} /out/ \; \
    && (strip --strip-unneeded /out/llama-server /out/*.so* 2>/dev/null || true)

# ---------------------------------------------------------------------------------------------
# Estágio 2: runtime mínimo, usuário não-root
# ---------------------------------------------------------------------------------------------
FROM ubuntu:${UBUNTU_VERSION} AS runtime

ARG LLAMA_CPP_REF
ARG LLAMA_CPP_COMMIT

LABEL org.opencontainers.image.title="healthai-llm" \
      org.opencontainers.image.description="llama-server (llama.cpp ${LLAMA_CPP_REF}) em modo router, CPU portatil, sem pesos" \
      org.opencontainers.image.source="https://github.com/ggml-org/llama.cpp" \
      org.opencontainers.image.revision="${LLAMA_CPP_COMMIT}" \
      org.opencontainers.image.version="${LLAMA_CPP_REF}"

# libgomp1: OpenMP usado pelo ggml-cpu. Nada de curl/openssl/Python.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin healthai \
    && mkdir -p /app /models \
    && chown -R healthai:healthai /app

COPY --from=build --chown=healthai:healthai /out/ /app/
COPY --chown=healthai:healthai entrypoint.sh /app/entrypoint.sh
# Preset do router gerado a partir do registro (python -m llm_service.render_config ...). Sem ele o build falha.
COPY --chown=healthai:healthai models.ini /app/models.ini
RUN chmod 0555 /app/entrypoint.sh

# Os .so ficam ao lado do executável; o ggml procura as variantes de CPU nesse diretório.
ENV LD_LIBRARY_PATH=/app \
    HOME=/tmp \
    LLAMA_CACHE=/tmp/llama.cpp \
    LLAMA_LOG_COLORS=off

USER healthai
WORKDIR /app

# Cloud Run injeta PORT (padrão 8080). Em modo router o /health responde assim que o processo sobe,
# antes de qualquer modelo ser carregado (é o probe de startup do deploy). Sem curl: probe em bash puro.
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["/bin/bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/${PORT:-8080} && printf 'GET /health HTTP/1.0\\r\\n\\r\\n' >&3 && grep -q ' 200 ' <&3"]

ENTRYPOINT ["/app/entrypoint.sh"]
