"""
==================================================================================================
MÓDULO: app/assistant/bootstrap.py — Ponto único de ligação do assistente no backend
==================================================================================================
Objetivo:
    Expor as DUAS únicas funções que o `app/main.py` conhece (ARCHITECTURE.md, seção 5):

      - `register_assistant(app)`: chamada na importação do `main.py`, depois dos `include_router`
        legados. Registra routers e handlers do assistente conforme as flags. Na F0: router stub
        `/api/v1/assistant/*` que responde 501 (`AST-050`).
      - `init_assistant_resources()`: PRIMEIRA instrução do `lifespan`, antes de
        `inference_service.load_all_models()`. Na F0 não inicializa nada.

    Dali em diante cada fase liga o que produz AQUI, sem tocar no `main.py`.

Regras (ARCHITECTURE.md 5.3 e decisão A1 do checkpoint F0):
    1. Falha isolada: erro do assistente nunca derruba o backend; as Fases 1 e 2 continuam no ar.
    2. Sem trabalho pesado nem bloqueio no startup: a inicialização (e, na F7, o aquecimento do
       LLM, P-052) roda numa thread própria e daemon, disparada e NÃO esperada. Assim nunca
       bloqueia o event loop nem atrasa a carga dos modelos legados.
    3. Idempotência: chamar as funções mais de uma vez não duplica routers nem recursos.
==================================================================================================
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Final

from fastapi import APIRouter, FastAPI
from pydantic import ValidationError

from app.api.envelope import ApiCacheControlMiddleware
from app.api.routers import admin as legacy_admin_router
from app.api.routers import admin_audit, admin_models, assistant as assistant_router, auth as auth_router
from app.assistant.errors import AssistantDisabledError
from app.core.exception_handlers import register_exception_handlers
from app.core.logging_config import TraceIdMiddleware, configure_logging
from app.core.settings import AssistantSettings, get_settings
from app.db.session import init_records_db

logger = logging.getLogger(__name__)

ASSISTANT_API_PREFIX: Final[str] = "/api/v1/assistant"
STUB_HTTP_METHODS: Final[list[str]] = ["GET", "POST", "PUT", "PATCH", "DELETE"]
INIT_THREAD_NAME: Final[str] = "assistant-init"
# Marcadores em `app.state` que tornam o registro idempotente por instância de app.
REGISTERED_STATE_FLAG: Final[str] = "assistant_registered"
SECURITY_REGISTERED_STATE_FLAG: Final[str] = "assistant_security_registered"

# Passos de inicialização em segundo plano, em ordem. Cada fase acrescenta o seu
# (F4 `init_records_db`, F6 `init_retriever`, F7 `init_assistant_service` + aquecimento...).
InitStep = Callable[[AssistantSettings], None]

records_db_ready: bool = False
retriever_ready: bool = False
_embedding_model: object | None = None
_init_lock = threading.Lock()
_init_thread: threading.Thread | None = None


def is_records_db_ready() -> bool:
    """Indica se o banco de prontuários respondeu ao `SELECT 1` no startup."""
    return records_db_ready


def is_retriever_ready() -> bool:
    """Indica se o modelo de embeddings do retriever foi inicializado com sucesso no startup."""
    return retriever_ready


def init_retriever(settings: AssistantSettings | None = None) -> bool:
    """
    Inicializa o singleton de embeddings do `ProtocolRetriever` uma única vez (F6, 6.10).

    Fail-safe: se `DATABASE_URL` estiver ausente, não baixa nem carrega o modelo; qualquer erro
    é isolado, logado apenas por `error_type` e retorna `False` sem derrubar o backend.
    """
    global _embedding_model
    resolved_settings = settings if settings is not None else _load_settings_safely()
    if resolved_settings is None or resolved_settings.database_url is None:
        logger.warning("retriever_unconfigured database_url_missing=true")
        return False

    try:
        from app.assistant.retrieval.embeddings import (
            DEFAULT_EMBEDDING_MODEL,
            EmbeddingModel,
        )

        if _embedding_model is None:
            model_name = resolved_settings.embedding_model or DEFAULT_EMBEDDING_MODEL
            _embedding_model = EmbeddingModel(model_name=model_name)
        return True
    except Exception as error:  # noqa: BLE001 - falha isolada exigida pela ARCHITECTURE 5.3
        logger.warning(
            "retriever_init_failed error_type=%s",
            type(error).__name__,
        )
        return False


def _init_records_db_step(settings: AssistantSettings) -> None:
    """
    Valida conectividade com o banco de prontuários (`SELECT 1`) sem derrubar o startup.
    Nunca loga `DATABASE_URL` nem credenciais (RIPD V6).
    """
    global records_db_ready
    try:
        records_db_ready = bool(init_records_db(settings))
    except Exception as error:  # noqa: BLE001 - falha isolada exigida pela ARCHITECTURE 5.3
        records_db_ready = False
        logger.warning(
            "records_db_init_unexpected_error error_type=%s",
            type(error).__name__,
        )
        return
    logger.info("records_db_status ready=%s", records_db_ready)


def _init_retriever_step(settings: AssistantSettings) -> None:
    """Executa a inicialização fail-safe do retriever no startup e atualiza `retriever_ready`."""
    global retriever_ready
    try:
        retriever_ready = bool(init_retriever(settings))
    except Exception as error:  # noqa: BLE001 - falha isolada exigida pela ARCHITECTURE 5.3
        retriever_ready = False
        logger.warning(
            "retriever_init_unexpected_error error_type=%s",
            type(error).__name__,
        )
        return
    logger.info("retriever_status ready=%s", retriever_ready)


_INIT_STEPS: Final[list[InitStep]] = [_init_records_db_step, _init_retriever_step]


def _load_settings_safely() -> AssistantSettings | None:
    """
    Lê as configurações sem derrubar o backend. Configuração inválida (ex.: `doctor_username`
    fora do formato do RIPD 5.4) desativa o assistente; o log traz só os campos com erro,
    nunca os valores informados.
    """
    try:
        return get_settings()
    except ValidationError as error:
        invalid_fields = [".".join(str(part) for part in item["loc"]) for item in error.errors()]
        logger.error("assistant_settings_invalid fields=%s; assistente desativado", invalid_fields)
        return None


def _is_assistant_enabled() -> bool:
    settings = _load_settings_safely()
    return settings is not None and settings.assistant_enabled


def _build_stub_router() -> APIRouter:
    """Router F0: qualquer rota `/api/v1/assistant/*` responde 501 `AST-050` (sai na F9)."""
    router = APIRouter(prefix=ASSISTANT_API_PREFIX, tags=["Assistente Médico"])

    @router.api_route("", methods=STUB_HTTP_METHODS, include_in_schema=False)
    @router.api_route("/{path:path}", methods=STUB_HTTP_METHODS, include_in_schema=False)
    async def assistant_not_available(path: str = "") -> None:
        raise AssistantDisabledError()

    return router


def register_security(app: FastAPI) -> None:
    """
    Registra os componentes transversais de segurança e observabilidade (F5 5.8 + F9 9.3):
    logging JSON estruturado, `TraceIdMiddleware`, `ApiCacheControlMiddleware` e handlers globais.
    Idempotente por instância de `app`.
    """
    if getattr(app.state, SECURITY_REGISTERED_STATE_FLAG, False):
        return
    configure_logging()
    app.add_middleware(ApiCacheControlMiddleware)
    app.add_middleware(TraceIdMiddleware)
    register_exception_handlers(app)
    setattr(app.state, SECURITY_REGISTERED_STATE_FLAG, True)


def register_assistant(app: FastAPI) -> None:
    """
    Liga o assistente ao app conforme as flags (F9 9.6):
      - Sempre registra segurança transversal (`register_security`) e `auth.router` (`/api/auth/*`);
      - Com `assistant_enabled=True`: registra `assistant`, `admin_audit`, `admin_models` e
        o alias `/api/admin/*` do router legado;
      - Com `assistant_enabled=False` (ou config inválida): mantém o router stub 501 `AST-050`.
    Idempotente: a segunda chamada no mesmo app não registra nada.
    """
    if getattr(app.state, REGISTERED_STATE_FLAG, False):
        return
    register_security(app)
    app.include_router(auth_router.router)

    enabled = _is_assistant_enabled()
    if enabled:
        app.include_router(assistant_router.router)
        app.include_router(admin_audit.router)
        app.include_router(admin_models.router)
        app.include_router(legacy_admin_router.router, prefix="/api")
        mode = "live"
    else:
        app.include_router(_build_stub_router())
        mode = "stub"

    setattr(app.state, REGISTERED_STATE_FLAG, True)
    logger.info("assistant_registered enabled=%s mode=%s", enabled, mode)


def _run_init_steps(settings: AssistantSettings) -> None:
    """Executa os passos em sequência; falha de um passo é logada e não derruba o processo."""
    for step in _INIT_STEPS:
        try:
            step(settings)
        except Exception as error:  # noqa: BLE001 - falha isolada exigida pela ARCHITECTURE 5.3
            logger.error(
                "assistant_init_step_failed step=%s error_type=%s",
                getattr(step, "__name__", "unknown"),
                type(error).__name__,
            )


def init_assistant_resources() -> None:
    """
    Dispara a inicialização dos recursos do assistente numa thread daemon e retorna na hora.
    Flag desligada (ou configuração inválida): não faz nada. Idempotente: não cria uma segunda
    thread enquanto a primeira existir. Na F4, valida conectividade com o banco (`SELECT 1`)
    em segundo plano e registra `records_db_ready` sem derrubar o backend.
    """
    global _init_thread, records_db_ready, retriever_ready
    settings = _load_settings_safely()
    if settings is None or not settings.assistant_enabled:
        records_db_ready = False
        retriever_ready = False
        return
    with _init_lock:
        if _init_thread is not None:
            return
        _init_thread = threading.Thread(
            target=_run_init_steps, args=(settings,), name=INIT_THREAD_NAME, daemon=True
        )
        _init_thread.start()
