"""Aplicação web local do ultraprendizado (FastAPI + Jinja2)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import Settings, load_settings, resolve_env_file
from .core.exam import ExamService
from .core.knowledge.embeddings import build_embedding_provider
from .core.knowledge.service import KnowledgeError, KnowledgeService
from .core.storage import (
    DataCorruptionError,
    InvalidIdentifierError,
    NotFoundError,
    Storage,
    StorageError,
)
from .core.study import StudyService
from .i18n import LOCALE_COOKIE, reset_locale, resolve_locale, set_locale, t
from .llm.base import ProviderConfigError
from .llm.providers import build_provider
from .llm.tasks import TaskService
from .web.helpers import (
    LOOPBACK_HOSTS,
    STATIC_DIR,
    WILDCARD_HOSTS,
    _clock,
    _duration,
    _make_templates,
    _markdown,
    _pct,
    _redirect,
    _request_hostname,
)
from .web.routes.common import register_common_routes
from .web.routes.exam import register_exam_routes
from .web.routes.knowledge import register_knowledge_routes
from .web.routes.settings import register_settings_routes
from .web.routes.study import register_study_routes
from .web.services import AppServices

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    now_fn: Callable[[], datetime] | None = None,
    env_file: Path | str | None = None,
) -> FastAPI:
    if settings is None:
        settings = load_settings(env_file)
        env_path: Path | None = settings.env_file_path or resolve_env_file(env_file)
    else:
        env_path = Path(env_file).expanduser() if env_file is not None else settings.env_file_path
    storage = Storage(settings.data_dir)
    study = StudyService(storage, now_fn=now_fn)
    exam_service = ExamService(storage, study, now_fn=now_fn)

    provider_error: str | None = None
    try:
        provider = build_provider(settings)
    except ProviderConfigError as exc:
        provider = None
        provider_error = t("IA não configurada ({error}). Use o modo manual: copie o prompt e cole a resposta.", error=exc)

    knowledge = KnowledgeService(
        storage,
        embedder=build_embedding_provider(settings),
        now_fn=now_fn,
        chunk_size=settings.knowledge_chunk_size,
        chunk_overlap=settings.knowledge_chunk_overlap,
        top_k=settings.knowledge_top_k,
        max_context_chars=settings.knowledge_max_context_chars,
        max_upload_mb=settings.max_upload_mb,
    )
    task_service = TaskService(
        storage,
        study,
        provider,
        provider_error,
        now_fn=now_fn,
        ttl_days=settings.task_ttl_days,
        knowledge=knowledge,
    )
    try:
        task_service.cleanup_expired()
    except OSError:  # pragma: no cover - limpeza é best-effort
        logger.warning("não foi possível limpar tarefas expiradas", exc_info=True)

    app = FastAPI(title="ultraprendizado", docs_url=None, redoc_url=None, openapi_url=None)

    configured_host = settings.host.strip().lower()
    allow_any_host = configured_host in WILDCARD_HOSTS
    allowed_hosts = LOOPBACK_HOSTS | {configured_host}

    @app.middleware("http")
    async def _same_origin_middleware(request: Request, call_next):
        request_host = _request_hostname(request.headers.get("host"))
        if not allow_any_host and request_host not in allowed_hosts:
            return Response("Host não permitido.", status_code=400, media_type="text/plain")
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
                return Response("Origem não permitida.", status_code=403, media_type="text/plain")
            origin = (request.headers.get("origin") or "").strip()
            if origin:
                origin_host = (urlsplit(origin).hostname or "").lower()
                if origin_host != request_host:
                    return Response("Origem não permitida.", status_code=403, media_type="text/plain")
        return await call_next(request)

    @app.middleware("http")
    async def _locale_middleware(request: Request, call_next):
        locale = resolve_locale(request.cookies.get(LOCALE_COOKIE), request.headers.get("accept-language"))
        token = set_locale(locale)
        try:
            response = await call_next(request)
            if request.url.path.startswith("/static/"):
                response.headers["Cache-Control"] = "no-cache"
            return response
        finally:
            reset_locale(token)

    app.state.settings = settings
    app.state.env_file = env_path
    app.state.storage = storage
    app.state.study = study
    app.state.exam = exam_service
    app.state.tasks = task_service
    app.state.knowledge = knowledge
    app.state.templates = _make_templates()

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    services = AppServices(
        settings=settings,
        env_path=env_path,
        storage=storage,
        study=study,
        exam=exam_service,
        knowledge=knowledge,
        tasks=task_service,
        templates=app.state.templates,
    )
    app.state.services = services

    register_common_routes(app, services)
    register_study_routes(app, services)
    register_exam_routes(app, services)
    register_knowledge_routes(app, services)
    register_settings_routes(app, services)

    # -- tratamento de erros ------------------------------------------------

    @app.exception_handler(KnowledgeError)
    async def _handle_knowledge_error(request: Request, exc: KnowledgeError):
        return services.error_page(request, str(exc), 400, t("Não foi possível concluir"))

    @app.exception_handler(NotFoundError)
    async def _handle_not_found(request: Request, exc: NotFoundError):
        return services.error_page(request, str(exc), 404, t("Não encontrado"))

    @app.exception_handler(InvalidIdentifierError)
    async def _handle_invalid_identifier(request: Request, exc: InvalidIdentifierError):
        return services.error_page(request, str(exc), 404, t("Não encontrado"))

    @app.exception_handler(DataCorruptionError)
    async def _handle_corruption(request: Request, exc: DataCorruptionError):
        return services.error_page(
            request,
            t("{error} Corrija o arquivo manualmente ou restaure um backup.", error=exc),
            422,
            t("Dados inválidos"),
        )

    @app.exception_handler(StorageError)
    async def _handle_storage(request: Request, exc: StorageError):
        return services.error_page(request, str(exc), 400, t("Erro ao acessar os dados"))

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 404:
            return services.error_page(request, t("Página não encontrada."), 404, t("Não encontrado"))
        return services.error_page(request, str(exc.detail), exc.status_code, t("Erro"))

    @app.exception_handler(RequestValidationError)
    async def _handle_validation(request: Request, exc: RequestValidationError):
        errors = exc.errors()
        detail = "; ".join(
            f"{'.'.join(str(p) for p in err.get('loc', ()) if p != 'body')}: {err.get('msg', t('inválido'))}"
            for err in errors[:3]
        )
        return services.error_page(
            request,
            t("Dados do formulário inválidos ({detail}).", detail=detail),
            400,
            t("Formulário inválido"),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception):
        logger.exception("erro inesperado em %s", request.url.path)
        return services.error_page(
            request,
            t("Ocorreu um erro inesperado. Consulte o terminal do servidor para detalhes."),
            500,
            t("Erro inesperado"),
        )

    return app


__all__ = [
    "create_app",
    "_clock",
    "_duration",
    "_markdown",
    "_pct",
    "_redirect",
]
