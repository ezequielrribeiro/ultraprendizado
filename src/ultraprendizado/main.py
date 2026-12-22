"""Aplicação web local do ultraprendizado (FastAPI + Jinja2 + HTMX local)."""

from __future__ import annotations

import json
import logging
import unicodedata
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from markupsafe import Markup
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .config import Settings, load_settings, resolve_env_file
from .core.exam import ExamError, ExamService
from .core.ingest import build_evaluation_payload, build_guide_payload
from .core.knowledge.embeddings import build_embedding_provider
from .core.knowledge.service import KnowledgeError, KnowledgeService
from .core.models import (
    CLASSIFIABLE_ERRORS,
    ERROR_TYPE_LABELS,
    NOTE_KIND_LABELS,
    SOURCE_KIND_LABELS,
    AttemptEvent,
    CourseStatus,
    DocKind,
    ErrorType,
    ItemType,
    ModuleStatus,
    NoteKind,
    Roadmap,
    SimStatus,
    StudyItem,
    StudyMode,
    Task,
    TaskKind,
    is_valid_attempt_id,
    is_valid_course_id,
    is_valid_module_id,
)
from .core.parser import MaterialError, extract_from_bytes, extract_from_text, truncate_material
from .core.progress import is_due, module_progress
from .core.srs import quality_for_objective
from .core.storage import (
    DataCorruptionError,
    InvalidIdentifierError,
    NotFoundError,
    Storage,
    StorageError,
    new_attempt_id,
)
from .core.study import (
    StudyError,
    StudyService,
    format_objective_answer,
)
from .envfile import write_env_file
from .i18n import (
    DEFAULT_LOCALE,
    LOCALE_COOKIE,
    SUPPORTED_LOCALES,
    current_locale,
    normalize_locale,
    reset_locale,
    resolve_locale,
    set_locale,
    t,
    translate,
)
from .llm.base import ProviderConfigError
from .llm.parsing import ResponseFormatError
from .llm.providers import build_provider
from .llm.tasks import TaskService, TaskValidationError
from .settings_form import (
    FIELD_LABELS,
    SECRET_FIELDS,
    SETTINGS_FIELD_NAMES,
    SettingsFormError,
    display_values,
    has_secret,
    overridden_fields,
    parse_settings_form,
)

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "web" / "templates"
STATIC_DIR = BASE_DIR / "web" / "static"

MODE_LABELS = {StudyMode.SKILL: "Habilidade prática", StudyMode.EXAM: "Exame / concurso"}
MODE_SHORT = {StudyMode.SKILL: "Skill", StudyMode.EXAM: "Exam"}
ITEM_TYPE_LABELS = {
    ItemType.CHALLENGE: "Desafio prático",
    ItemType.FEYNMAN: "Feynman",
    ItemType.QUESTION: "Questão",
    ItemType.FLASHCARD: "Flashcard",
}
MODULE_STATUS_LABELS = {
    ModuleStatus.LOCKED: "Bloqueado",
    ModuleStatus.TODO: "A fazer",
    ModuleStatus.IN_PROGRESS: "Em andamento",
    ModuleStatus.DONE: "Concluído",
}
ERROR_LABELS = {key.value: label for key, label in ERROR_TYPE_LABELS.items()}
ERROR_LABELS[ErrorType.NONE.value] = "Sem erro"
COURSE_STATUS_LABELS = {CourseStatus.ACTIVE: "Ativo", CourseStatus.ARCHIVED: "Arquivado"}
TASK_KIND_TITLES = {
    TaskKind.COURSE_DRAFT: "Gerar curso (tema ou material)",
    TaskKind.GUIDE: "Gerar guia enxuto",
    TaskKind.EVALUATION: "Avaliar resposta",
    TaskKind.ASK: "Responder consulta com a base de conhecimento",
}
TASK_KIND_LABELS = {
    TaskKind.COURSE_DRAFT: "curso",
    TaskKind.GUIDE: "guia",
    TaskKind.EVALUATION: "avaliação",
    TaskKind.ASK: "consulta",
}
DOC_KIND_LABELS = {DocKind.FONTE: "Fontes", DocKind.NOTA: "Notas"}

# ---------------------------------------------------------------------------
# Filtros e helpers de template
# ---------------------------------------------------------------------------


def _markdown(text: str | None) -> Markup:
    md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False}).enable("table")
    return Markup(md.render(text or ""))


def _fmt_dt(value: Any, fmt: str | None = None) -> str:
    if value in (None, ""):
        return "—"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return value
    english = current_locale() == "en-US"
    if fmt is None:
        fmt = "%m/%d/%Y %H:%M" if english else "%d/%m/%Y %H:%M"
    if isinstance(value, datetime):
        return value.strftime(fmt)
    if isinstance(value, date):
        return value.strftime("%m/%d/%Y" if english else "%d/%m/%Y")
    return str(value)


def _fmt_date(value: Any) -> str:
    return _fmt_dt(value)


def _pct(value: Any) -> str:
    try:
        return f"{float(value) * 100:.0f}%"
    except (TypeError, ValueError):
        return "0%"


def _clock(seconds: Any) -> str:
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return "00:00"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _duration(seconds: Any) -> str:
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return "—"
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def _make_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    env = templates.env
    env.filters["markdown"] = _markdown
    env.filters["dt"] = _fmt_dt
    env.filters["datebr"] = _fmt_date
    env.filters["pct"] = _pct
    env.filters["clock"] = _clock
    env.filters["duration"] = _duration
    env.globals.update(
        mode_labels=MODE_LABELS,
        mode_short=MODE_SHORT,
        item_type_labels=ITEM_TYPE_LABELS,
        module_status_labels=MODULE_STATUS_LABELS,
        error_labels=ERROR_LABELS,
        course_status_labels=COURSE_STATUS_LABELS,
        classifiable_errors=CLASSIFIABLE_ERRORS,
        source_kind_labels=SOURCE_KIND_LABELS,
        note_kind_labels=NOTE_KIND_LABELS,
        note_kinds=list(NoteKind),
        doc_kind_labels=DOC_KIND_LABELS,
        app_name="ultraprendizado",
        app_version=__version__,
        t=translate,
        available_locales=list(SUPPORTED_LOCALES.items()),
    )
    return templates


def _redirect(url: str, *, notice: str | None = None, error: str | None = None) -> RedirectResponse:
    params = {key: value for key, value in (("notice", notice), ("error", error)) if value}
    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urlencode(params)}"
    return RedirectResponse(url=url, status_code=303)


def _session_item_state(item: StudyItem, today: date) -> tuple[str, str]:
    """Rótulo e classe CSS do estado de um item na lista do módulo."""
    if item.attempts == 0:
        return t("Novo"), "new"
    if is_due(item, today):
        overdue = (today - item.srs.due_date).days if item.srs.due_date else 0
        return (t("Vencido") if overdue > 0 else t("Vence hoje")), "due"
    if item.srs.reps >= 1 and item.srs.due_date is not None:
        date_fmt = "%m/%d" if current_locale() == "en-US" else "%d/%m"
        return t("Em dia · revisa em {date}", date=item.srs.due_date.strftime(date_fmt)), "ok"
    return t("Errou recentemente · revisa amanhã"), "warn"


def _parse_int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _parse_tags(raw: str | None) -> list[str]:
    parts = [part.strip() for part in (raw or "").replace("\n", ",").replace(";", ",").split(",")]
    seen: set[str] = set()
    tags: list[str] = []
    for part in parts:
        key = part.casefold()
        if part and key not in seen:
            seen.add(key)
            tags.append(part)
    return tags


def _parse_id_list(raw: str | None) -> list[str]:
    return [part.strip() for part in (raw or "").replace("\n", ",").split(",") if part.strip()]


def _knowledge_search_url(course_id: str, q: str = "", *, tipo: str = "", modulo: str = "", consulta: str = "") -> str:
    params = {
        key: value for key, value in (("q", q), ("tipo", tipo), ("modulo", modulo), ("consulta", consulta)) if value
    }
    base = f"/cursos/{course_id}/conhecimento/busca"
    return f"{base}?{urlencode(params)}" if params else base


def _read_guide_provenance(storage: Storage, course_id: str, module_id: str) -> list[dict[str, Any]]:
    path = storage.module_dir(course_id, module_id) / "guia-enxuto.fontes.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        fontes = data.get("fontes") if isinstance(data, dict) else None
        return [item for item in fontes if isinstance(item, dict)] if isinstance(fontes, list) else []
    except (OSError, ValueError):
        return []


# ---------------------------------------------------------------------------
# Fábrica da aplicação
# ---------------------------------------------------------------------------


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

    templates: Jinja2Templates = app.state.templates
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # -- helpers internos ---------------------------------------------------

    def ctx(request: Request, **extra: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            "request": request,
            "notice": request.query_params.get("notice"),
            "error": request.query_params.get("error"),
            "provider_name": getattr(task_service.provider, "name", "manual"),
            "ai_available": task_service.provider is not None and task_service.provider.name != "manual",
            "lang": current_locale(),
        }
        data.update(extra)
        roadmap = data.get("roadmap")
        if roadmap is not None and "module_titles" not in data:
            data["module_titles"] = {module.id: module.title for module in roadmap.modules}
        return data

    def error_page(request: Request, message: str, status_code: int = 400, title: str | None = None):
        if title is None:
            title = t("Não foi possível concluir")
        return templates.TemplateResponse(
            request, "error.html", ctx(request, title=title, message=message), status_code=status_code
        )

    @app.post("/idioma")
    def set_language(lang: str = Form(DEFAULT_LOCALE), next: str = Form("/")):
        locale = normalize_locale(lang) or DEFAULT_LOCALE
        target = next if next.startswith("/") and not next.startswith("//") else "/"
        response = RedirectResponse(url=target, status_code=303)
        response.set_cookie(
            LOCALE_COOKIE,
            locale,
            max_age=365 * 24 * 60 * 60,
            path="/",
            httponly=True,
            samesite="lax",
        )
        return response

    def _kb_available(course_id: str) -> bool:
        try:
            return knowledge.has_indexed_content(course_id)
        except (StorageError, KnowledgeError):
            return False

    def task_context(
        request: Request,
        task: Task,
        *,
        response_text: str | None = None,
        form_error: str | None = None,
    ) -> dict[str, Any]:
        payload = task.payload or {}
        cid = payload.get("course_id") if is_valid_course_id(str(payload.get("course_id", ""))) else None
        mid = payload.get("module_id") if is_valid_module_id(str(payload.get("module_id", ""))) else None
        if task.kind == TaskKind.EVALUATION and cid and mid:
            back_url = f"/sessao/{cid}/{mid}"
        elif cid and mid:
            back_url = f"/cursos/{cid}/modulos/{mid}"
        elif task.kind == TaskKind.COURSE_DRAFT:
            back_url = "/novo"
        else:
            back_url = "/"
        truncated = bool(payload.get("material_truncated"))
        material_chars = len(payload.get("material_text") or "") if task.kind == TaskKind.COURSE_DRAFT else 0
        return ctx(
            request,
            task=task,
            kind_title=t(TASK_KIND_TITLES[task.kind]),
            kind_label=t(TASK_KIND_LABELS[task.kind]),
            response_text=response_text if response_text is not None else (task.draft_response or ""),
            form_error=form_error,
            back_url=back_url,
            material_truncated=truncated,
            material_chars=material_chars,
            max_material_chars=settings.max_material_chars,
        )

    # -- Hoje ---------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def today_page(request: Request):
        today = study.today()
        due, total_due = study.due_overview(today, limit=10)
        blocks = study.next_blocks(today)
        stats = study.stats_today(today)
        has_courses = bool(storage.list_course_ids())
        return templates.TemplateResponse(
            request,
            "today.html",
            ctx(
                request,
                today=today,
                due=due,
                total_due=total_due,
                blocks=blocks,
                stats=stats,
                has_courses=has_courses,
            ),
        )

    # -- Cursos -------------------------------------------------------------

    @app.get("/cursos", response_class=HTMLResponse)
    def courses_page(request: Request):
        entries: list[dict[str, Any]] = []
        for course_id, roadmap, corrupt in storage.iter_courses():
            if roadmap is None:
                entries.append({"course_id": course_id, "roadmap": None, "progress": None, "error": str(corrupt)})
                continue
            try:
                progress = study.course_progress(roadmap)
            except StorageError as exc:
                entries.append({"course_id": course_id, "roadmap": roadmap, "progress": None, "error": str(exc)})
                continue
            entries.append({"course_id": course_id, "roadmap": roadmap, "progress": progress, "error": None})
        return templates.TemplateResponse(request, "courses.html", ctx(request, entries=entries))

    @app.post("/cursos/{course_id}/status")
    def course_status(course_id: str, status: str = Form(...)):
        if status not in (CourseStatus.ACTIVE.value, CourseStatus.ARCHIVED.value):
            return _redirect("/cursos", error=t("Status inválido."))
        with storage.lock(course_id):
            roadmap = storage.load_roadmap(course_id)
            updated = roadmap.model_copy(update={"status": CourseStatus(status)})
            storage.save_roadmap(updated)
        message = t("Curso reativado.") if status == CourseStatus.ACTIVE.value else t("Curso arquivado.")
        return _redirect("/cursos", notice=message)

    @app.get("/cursos/{course_id}/excluir", response_class=HTMLResponse)
    def course_delete_page(request: Request, course_id: str):
        roadmap = storage.load_roadmap(course_id)
        try:
            items_by_module = storage.load_all_items(course_id, roadmap)
            item_count = sum(len(items) for items in items_by_module.values())
        except StorageError:
            item_count = 0
        try:
            attempts_count = len(storage.read_history(course_id))
        except OSError:  # pragma: no cover - leitura best-effort do resumo
            attempts_count = 0
        try:
            simulados_count = len(storage.list_simulados(course_id))
        except StorageError:
            simulados_count = 0
        return templates.TemplateResponse(
            request,
            "delete_course.html",
            ctx(
                request,
                roadmap=roadmap,
                module_count=len(roadmap.modules),
                item_count=item_count,
                attempts_count=attempts_count,
                simulados_count=simulados_count,
            ),
        )

    @app.post("/cursos/{course_id}/excluir")
    def course_delete(request: Request, course_id: str, confirm_title: str = Form("")):
        roadmap = storage.load_roadmap(course_id)
        expected = " ".join(unicodedata.normalize("NFC", roadmap.title).split())
        provided = " ".join(unicodedata.normalize("NFC", confirm_title).split())
        if not provided or provided.casefold() != expected.casefold():
            return _redirect(
                f"/cursos/{course_id}/excluir",
                error=t("Digite o título exato do curso para confirmar a exclusão."),
            )
        storage.delete_course(course_id)
        storage.delete_tasks_for_course(course_id)
        return _redirect("/cursos", notice=t("Curso excluído definitivamente."))

    # -- Novo curso ---------------------------------------------------------

    def _ingest_form(**overrides: Any) -> dict[str, Any]:
        form = {
            "mode": "skill",
            "title": "",
            "objective": "",
            "level": "intermediario",
            "daily_minutes": 30,
            "target_date": "",
            "material_text": "",
        }
        form.update(overrides)
        return form

    @app.get("/novo", response_class=HTMLResponse)
    def new_course_page(request: Request):
        return templates.TemplateResponse(
            request,
            "ingest.html",
            ctx(
                request,
                form=_ingest_form(),
                form_error=None,
                max_material_chars=settings.max_material_chars,
                max_upload_mb=settings.max_upload_mb,
            ),
        )

    @app.post("/novo", response_class=HTMLResponse)
    async def new_course_submit(
        request: Request,
        mode: str = Form("skill"),
        title: str = Form(""),
        objective: str = Form(""),
        level: str = Form("intermediario"),
        daily_minutes: str = Form("30"),
        target_date: str = Form(""),
        material_text: str = Form(""),
        material_file: UploadFile | None = File(None),
    ):
        form = _ingest_form(
            mode=mode,
            title=title,
            objective=objective,
            level=level,
            daily_minutes=daily_minutes,
            target_date=target_date,
            material_text=material_text,
        )

        def fail(message: str):
            return templates.TemplateResponse(
                request,
                "ingest.html",
                ctx(
                    request,
                    form=form,
                    form_error=message,
                    max_material_chars=settings.max_material_chars,
                    max_upload_mb=settings.max_upload_mb,
                ),
                status_code=400,
            )

        if mode not in (StudyMode.SKILL.value, StudyMode.EXAM.value):
            return fail(t("Escolha o modo Habilidade prática ou Exame."))
        if level not in ("iniciante", "intermediario", "avancado"):
            level = "intermediario"
        minutes = _parse_int(daily_minutes)
        if minutes is None or not 5 <= minutes <= 480:
            return fail(t("Minutos por dia deve ser um número entre 5 e 480."))
        parsed_target: date | None = None
        if target_date.strip():
            try:
                parsed_target = date.fromisoformat(target_date.strip())
            except ValueError:
                return fail(t("Data-alvo inválida; use o formato AAAA-MM-DD."))
        title = " ".join(title.split())[:120]
        objective = " ".join(objective.split())

        material = ""
        source_name: str | None = None
        if material_file is not None and material_file.filename:
            max_bytes = settings.max_upload_mb * 1024 * 1024
            declared_size = getattr(material_file, "size", None)
            if isinstance(declared_size, int) and declared_size > max_bytes:
                return fail(t("Arquivo: arquivo maior que o limite de {max_mb} MB", max_mb=settings.max_upload_mb))
            data = await material_file.read()
            try:
                material = extract_from_bytes(material_file.filename, data, settings.max_upload_mb)
            except MaterialError as exc:
                return fail(t("Arquivo: {error}", error=exc))
            source_name = Path(material_file.filename).name[:120]
        elif material_text.strip():
            try:
                material = extract_from_text(material_text)
            except MaterialError as exc:
                return fail(str(exc))

        if not objective:
            if material:
                objective = "Estudar e dominar o material fornecido"
            else:
                return fail(t("Descreva o objetivo de aprendizagem ou envie um material."))

        used_material: str | None = None
        truncated = False
        if material:
            used_material, truncated = truncate_material(material, settings.max_material_chars)

        payload: dict[str, Any] = {
            "mode": mode,
            "title": title or None,
            "objective": objective,
            "level": level,
            "daily_minutes": minutes,
            "target_date": parsed_target.isoformat() if parsed_target else None,
            "material_text": used_material,
            "material_truncated": truncated,
            "source_name": source_name,
        }
        if truncated:
            payload["source_text"] = material

        result = task_service.create_and_run(
            TaskKind.COURSE_DRAFT,
            payload,
            course_id=None,
            module_id=None,
        )
        if result.applied and result.redirect_url:
            return _redirect(result.redirect_url, notice=t("Curso criado com sucesso!"))
        return _redirect(f"/tarefas/{result.task.id}")

    # -- Tarefas (Manual Bridge) -------------------------------------------

    @app.get("/tarefas/{task_id}", response_class=HTMLResponse)
    def task_page(request: Request, task_id: str):
        task = task_service.load_task(task_id)
        return templates.TemplateResponse(request, "task.html", task_context(request, task))

    @app.post("/tarefas/{task_id}", response_class=HTMLResponse)
    async def task_submit(request: Request, task_id: str, response_text: str = Form("")):
        task = task_service.load_task(task_id)
        if not response_text.strip():
            return templates.TemplateResponse(
                request,
                "task.html",
                task_context(
                    request,
                    task,
                    response_text=response_text,
                    form_error=t("Cole a resposta da IA antes de enviar."),
                ),
                status_code=400,
            )
        try:
            url = task_service.submit_manual(task_id, response_text)
        except (ResponseFormatError, TaskValidationError, StudyError, StorageError) as exc:
            return templates.TemplateResponse(
                request,
                "task.html",
                task_context(request, task, response_text=response_text, form_error=str(exc)),
                status_code=400,
            )
        notices = {
            TaskKind.COURSE_DRAFT: t("Curso criado com sucesso!"),
            TaskKind.GUIDE: t("Guia enxuto salvo."),
            TaskKind.EVALUATION: t("Resposta avaliada."),
            TaskKind.ASK: t("Consulta respondida com a base de conhecimento."),
        }
        return _redirect(url, notice=notices.get(task.kind, t("Tarefa aplicada.")))

    @app.post("/tarefas/{task_id}/descartar")
    def task_discard(task_id: str):
        url = task_service.discard(task_id)
        return _redirect(url, notice=t("Tarefa descartada."))

    # -- Curso / módulo -----------------------------------------------------

    @app.get("/cursos/{course_id}", response_class=HTMLResponse)
    def course_page(request: Request, course_id: str):
        roadmap = storage.load_roadmap(course_id)
        progress = study.course_progress(roadmap)
        blueprint = storage.read_blueprint(course_id)
        reports = [r for r in storage.list_simulados(course_id) if r.status == SimStatus.FINISHED]
        return templates.TemplateResponse(
            request,
            "course.html",
            ctx(request, roadmap=roadmap, progress=progress, blueprint=blueprint, reports=reports),
        )

    @app.get("/cursos/{course_id}/modulos/{module_id}", response_class=HTMLResponse)
    def module_page(request: Request, course_id: str, module_id: str):
        roadmap = storage.load_roadmap(course_id)
        meta = roadmap.module_meta(module_id)
        if meta is None:
            raise NotFoundError(f"módulo não encontrado: {module_id}")
        today = study.today()
        items = storage.load_items(course_id, module_id)
        guide = storage.read_guide(course_id, module_id)
        erros = storage.read_erros(course_id, module_id)
        prog = module_progress(meta, items, today, has_guide=guide is not None)
        item_views = [{"item": item, "state": _session_item_state(item, today)} for item in items]
        return templates.TemplateResponse(
            request,
            "module.html",
            ctx(
                request,
                roadmap=roadmap,
                meta=meta,
                progress=prog,
                guide=guide,
                guide_sources=_read_guide_provenance(storage, course_id, module_id),
                erros=erros,
                item_views=item_views,
                kb_available=_kb_available(course_id),
                knowledge_in_llm=settings.knowledge_in_llm,
            ),
        )

    @app.post("/cursos/{course_id}/modulos/{module_id}/guia")
    def module_guide(request: Request, course_id: str, module_id: str, usar_conhecimento: str | None = Form(None)):
        roadmap = storage.load_roadmap(course_id)
        meta = roadmap.module_meta(module_id)
        if meta is None:
            raise NotFoundError(f"módulo não encontrado: {module_id}")
        items = storage.load_items(course_id, module_id)
        blueprint = storage.read_blueprint(course_id)
        payload = build_guide_payload(roadmap, meta, blueprint, items)
        payload["course_id"] = course_id
        payload["module_id"] = module_id
        if usar_conhecimento and settings.knowledge_in_llm and _kb_available(course_id):
            query = "\n".join(
                [
                    meta.title,
                    " ".join(item.prompt for item in items),
                    " ".join(tag for item in items for tag in item.tags),
                ]
            )[:2000]
            kctx = knowledge.context_for(
                course_id,
                query,
                module_id=module_id,
                top_k=settings.knowledge_top_k,
                max_chars=settings.knowledge_max_context_chars,
            )
            if not kctx.is_empty:
                payload["knowledge_context"] = kctx.text
                payload["knowledge_refs"] = kctx.refs
                payload["knowledge_mode"] = kctx.mode_used
        result = task_service.create_and_run(TaskKind.GUIDE, payload, course_id=course_id, module_id=module_id)
        if result.applied:
            return _redirect(f"/cursos/{course_id}/modulos/{module_id}", notice=t("Guia enxuto gerado."))
        return _redirect(f"/tarefas/{result.task.id}")

    # -- Sessão ativa -------------------------------------------------------

    @app.get("/sessao/{course_id}/{module_id}", response_class=HTMLResponse)
    def session_page(request: Request, course_id: str, module_id: str):
        roadmap = storage.load_roadmap(course_id)
        meta = roadmap.module_meta(module_id)
        if meta is None:
            raise NotFoundError(f"módulo não encontrado: {module_id}")
        item_id = request.query_params.get("item") or None
        reveal = request.query_params.get("reveal") == "1"
        item = study.get_next_item(course_id, module_id, item_id=item_id)
        items = storage.load_items(course_id, module_id)
        prog = module_progress(
            meta, items, study.today(), has_guide=storage.read_guide(course_id, module_id) is not None
        )
        is_objective = bool(item and item.is_objective)
        is_multi = bool(item and is_objective and len(item.correct_options) > 1)
        return templates.TemplateResponse(
            request,
            "session.html",
            ctx(
                request,
                roadmap=roadmap,
                meta=meta,
                progress=prog,
                item=item,
                reveal=reveal,
                is_objective=is_objective,
                is_multi=is_multi,
                self_qualities=[
                    (1, t("Não consegui")),
                    (3, t("Difícil")),
                    (4, t("Bom")),
                    (5, t("Fácil")),
                ],
            ),
        )

    @app.post("/sessao/responder")
    async def session_answer(
        request: Request,
        course_id: str = Form(...),
        module_id: str = Form(...),
        item_id: str = Form(...),
        intent: str = Form("objective"),
        elapsed_seconds: str = Form("0"),
        answer_text: str = Form(""),
        selected: list[str] = Form(default=[]),  # noqa: B006 - exigido pelo FastAPI
        quality: str = Form(""),
        error_type: str = Form("lacuna"),
    ):
        elapsed = float(elapsed_seconds) if _parse_float(elapsed_seconds) is not None else 0.0
        elapsed = max(0.0, elapsed)
        roadmap = storage.load_roadmap(course_id)
        meta = roadmap.module_meta(module_id)
        if meta is None:
            raise NotFoundError(f"módulo não encontrado: {module_id}")
        item = study.get_item(course_id, module_id, item_id)
        session_url = f"/sessao/{course_id}/{module_id}"

        def back_to_item(message: str, *, keep_item: bool = True, anchor: str = "reveal") -> RedirectResponse:
            target = f"{session_url}?item={item.id}" if keep_item else session_url
            return _redirect(target, error=message)

        if intent == "objective":
            if not item.is_objective:
                return back_to_item(t("Este item não é uma questão objetiva."))
            parsed: list[int] = []
            for raw in selected:
                value = _parse_int(raw)
                if value is None or not 0 <= value < len(item.options):
                    return _redirect(session_url, error=t("Seleção de alternativas inválida."))
                parsed.append(value)
            try:
                correct = study.grade_objective(item, parsed)
            except StudyError as exc:
                return _redirect(session_url, error=t("{error}. Selecione ao menos uma alternativa.", error=exc))
            q = quality_for_objective(correct)
            outcome = study.apply_attempt(
                course_id,
                module_id,
                item_id,
                answer_text=format_objective_answer(item, parsed),
                correct=correct,
                quality=q,
                error_type=ErrorType.NONE if correct else None,
                elapsed_seconds=elapsed,
                source="sessao",
                ts=study.now(),
            )
            return _redirect(f"/tentativas/{outcome.attempt_id}")

        if intent == "evaluate":
            if item.is_objective or item.type == ItemType.FLASHCARD:
                return back_to_item(t("Use as alternativas ou a autoavaliação para este item."))
            answer = answer_text.strip()
            if not answer:
                return _redirect(f"{session_url}?item={item.id}", error=t("Escreva sua resposta antes de enviar."))
            attempt_id = new_attempt_id()
            payload = build_evaluation_payload(
                mode=roadmap.mode,
                item=item,
                student_answer=answer,
                course_id=course_id,
                module_id=module_id,
                attempt_id=attempt_id,
                elapsed_seconds=round(elapsed, 2),
            )
            if settings.knowledge_in_llm and _kb_available(course_id):
                query = f"{item.prompt} {' '.join(item.tags)}".strip()[:1500]
                kctx = knowledge.context_for(
                    course_id,
                    query,
                    module_id=module_id,
                    top_k=4,
                    max_chars=min(4000, settings.knowledge_max_context_chars),
                )
                if not kctx.is_empty:
                    payload["knowledge_context"] = kctx.text
                    payload["knowledge_refs"] = kctx.refs
                    payload["knowledge_mode"] = kctx.mode_used
            result = task_service.create_and_run(TaskKind.EVALUATION, payload, course_id=course_id, module_id=module_id)
            if result.applied and result.redirect_url:
                return _redirect(result.redirect_url)
            return _redirect(f"/tarefas/{result.task.id}")

        if intent == "self_assess":
            if item.is_objective:
                return _redirect(f"{session_url}?item={item.id}", error=t("Responda selecionando as alternativas."))
            answer = answer_text.strip()
            if not answer:
                return _redirect(f"{session_url}?item={item.id}", error=t("Escreva sua resposta antes de enviar."))
            return templates.TemplateResponse(
                request,
                "self_assess.html",
                ctx(
                    request,
                    roadmap=roadmap,
                    meta=meta,
                    item=item,
                    answer_text=answer,
                    elapsed_seconds=round(elapsed, 2),
                    self_qualities=[
                        (1, t("Não consegui")),
                        (3, t("Difícil")),
                        (4, t("Bom")),
                        (5, t("Fácil")),
                    ],
                ),
            )

        if intent == "self_result":
            q = _parse_int(quality)
            if q not in (1, 3, 4, 5):
                return back_to_item(t("Escolha uma das opções de autoavaliação."), keep_item=False)
            correct = q >= 3
            if correct:
                error: ErrorType | None = ErrorType.NONE
            else:
                try:
                    error = ErrorType(error_type)
                except ValueError:
                    error = ErrorType.GAP
                if error not in CLASSIFIABLE_ERRORS:
                    error = ErrorType.GAP
            answer = answer_text.strip() or "(autoavaliação)"
            outcome = study.apply_attempt(
                course_id,
                module_id,
                item_id,
                answer_text=answer,
                correct=correct,
                quality=q,
                error_type=error,
                elapsed_seconds=elapsed,
                source="sessao",
                ts=study.now(),
            )
            return _redirect(f"/tentativas/{outcome.attempt_id}")

        return _redirect(session_url, error=t("Ação inválida."))

    # -- Feedback / classificação de erros ---------------------------------

    @app.get("/tentativas/{attempt_id}", response_class=HTMLResponse)
    def attempt_feedback(request: Request, attempt_id: str):
        if not is_valid_attempt_id(attempt_id):
            raise NotFoundError("tentativa não encontrada")
        found = study.find_attempt_globally(attempt_id)
        if found is None:
            raise NotFoundError("tentativa não encontrada")
        course_id, event = found
        roadmap = storage.load_roadmap(course_id)
        module_id = str(event.get("module_id", ""))
        item_id = str(event.get("item_id", ""))
        meta = roadmap.module_meta(module_id)
        if meta is None:
            raise NotFoundError("módulo da tentativa não existe mais")
        item = study.get_item(course_id, module_id, item_id)
        source = event.get("source", "sessao")
        pending = bool(
            event.get("correct") is False
            and event.get("error_type") is None
            and source == "sessao"
            and roadmap.mode == StudyMode.EXAM
            and not study.has_classification(course_id, attempt_id)
        )
        if source == "simulado" and event.get("simulado_id"):
            next_url = f"/simulado/{course_id}/resultado/{event['simulado_id']}"
            next_label = t("Ver relatório do simulado")
        else:
            next_url = f"/sessao/{course_id}/{module_id}"
            next_label = t("Próximo item")
        try:
            attempt_event = AttemptEvent.model_validate(event)
            error_value = attempt_event.error_type.value if attempt_event.error_type is not None else None
        except Exception:  # pragma: no cover - histórico editado à mão
            error_value = event.get("error_type")
        if error_value is None:
            # erros objective em exam são classificados em um segundo POST (evento error_classified)
            error_value = study.classification_for(course_id, attempt_id)
        raw_knowledge_refs = event.get("knowledge_refs")
        knowledge_refs = [str(ref) for ref in raw_knowledge_refs] if isinstance(raw_knowledge_refs, list) else []
        return templates.TemplateResponse(
            request,
            "feedback.html",
            ctx(
                request,
                roadmap=roadmap,
                meta=meta,
                item=item,
                event=event,
                error_value=error_value,
                pending=pending,
                next_url=next_url,
                next_label=next_label,
                source=source,
                module_url=f"/cursos/{course_id}/modulos/{module_id}",
                knowledge_refs=knowledge_refs,
            ),
        )

    @app.post("/sessao/classificar")
    def session_classify(
        course_id: str = Form(...),
        module_id: str = Form(...),
        item_id: str = Form(...),
        attempt_id: str = Form(...),
        error_type: str = Form("lacuna"),
    ):
        feedback_url = f"/tentativas/{attempt_id}"
        try:
            study.classify_error(
                course_id=course_id,
                module_id=module_id,
                item_id=item_id,
                attempt_id=attempt_id,
                error_type=error_type,
                ts=study.now(),
            )
        except (StudyError, NotFoundError, InvalidIdentifierError) as exc:
            return _redirect(feedback_url, error=str(exc))
        return _redirect(feedback_url, notice=t("Erro classificado e registrado no caderno de erros."))

    # -- Simulados ----------------------------------------------------------

    @app.get("/simulado/{course_id}", response_class=HTMLResponse)
    def simulado_config(request: Request, course_id: str):
        roadmap = storage.load_roadmap(course_id)
        if roadmap.mode != StudyMode.EXAM:
            return error_page(
                request,
                t("Simulados estão disponíveis apenas para cursos do modo exame."),
                404,
                t("Não encontrado"),
            )
        pool = exam_service.pool_count(course_id)
        default_n = min(10, pool) if pool else 0
        default_duration = 2 * default_n if default_n else 20
        return templates.TemplateResponse(
            request,
            "simulado_config.html",
            ctx(
                request,
                roadmap=roadmap,
                pool=pool,
                default_n=default_n,
                default_duration=default_duration,
            ),
        )

    @app.post("/simulado/{course_id}/iniciar")
    def simulado_start(course_id: str, n: str = Form(""), duration_minutes: str = Form("")):
        requested_n = _parse_int(n) if n.strip() else None
        requested_duration = _parse_int(duration_minutes) if duration_minutes.strip() else None
        if n.strip() and (requested_n is None or requested_n < 1):
            return _redirect(f"/simulado/{course_id}", error=t("Quantidade de questões inválida."))
        if duration_minutes.strip() and (requested_duration is None or requested_duration < 1):
            return _redirect(f"/simulado/{course_id}", error=t("Duração inválida."))
        try:
            report = exam_service.start(course_id, n=requested_n, duration_minutes=requested_duration)
        except ExamError as exc:
            return _redirect(f"/simulado/{course_id}", error=str(exc))
        return _redirect(f"/simulado/{course_id}/prova/{report.id}")

    def _simulado_question_views(roadmap: Roadmap, report: Any) -> list[dict[str, Any]]:
        items_by_module = storage.load_all_items(roadmap.id, roadmap)
        item_lookup = {
            (meta.id, item.id): item for meta in roadmap.modules for item in items_by_module.get(meta.id, [])
        }
        views: list[dict[str, Any]] = []
        for index, question in enumerate(report.questions, start=1):
            meta = roadmap.module_meta(question.module_id)
            item = item_lookup.get((question.module_id, question.item_id))
            views.append(
                {
                    "number": index,
                    "question": question,
                    "meta": meta,
                    "item": item,
                    "multi": bool(item and len(item.correct_options) > 1),
                }
            )
        return views

    @app.get("/simulado/{course_id}/prova/{simulado_id}", response_class=HTMLResponse)
    def simulado_run(request: Request, course_id: str, simulado_id: str):
        roadmap = storage.load_roadmap(course_id)
        report = storage.load_simulado(course_id, simulado_id)
        if report.status == SimStatus.FINISHED:
            return _redirect(
                f"/simulado/{course_id}/resultado/{simulado_id}",
                notice=t("Este simulado já foi entregue."),
            )
        views = _simulado_question_views(roadmap, report)
        elapsed = max(0.0, (study.now() - report.started_at).total_seconds())
        remaining = max(0, int(round(report.duration_minutes * 60 - elapsed)))
        return templates.TemplateResponse(
            request,
            "simulado_run.html",
            ctx(
                request,
                roadmap=roadmap,
                report=report,
                views=views,
                remaining_seconds=remaining,
                total_seconds=report.duration_minutes * 60,
            ),
        )

    @app.post("/simulado/{course_id}/submeter/{simulado_id}")
    async def simulado_submit(request: Request, course_id: str, simulado_id: str):
        form = await request.form()
        answers: dict[tuple[str, str], list[int]] = {}
        for key, value in form.multi_items():
            if not key.startswith("answer__"):
                continue
            rest = key[len("answer__") :]
            parts = rest.split("__", 1)
            if len(parts) != 2:
                continue
            module_id, item_id = parts
            index = _parse_int(value)
            if index is None:
                continue
            answers.setdefault((module_id, item_id), []).append(index)
        try:
            report = exam_service.submit(course_id, simulado_id, answers)
        except ExamError as exc:
            return _redirect(f"/simulado/{course_id}/prova/{simulado_id}", error=str(exc))
        pending = sum(1 for q in report.questions if q.pending_classification)
        notice = t("Simulado entregue!")
        if pending:
            notice += " " + t("Classifique os erros abaixo para alimentar o caderno de erros.")
        return _redirect(f"/simulado/{course_id}/resultado/{simulado_id}", notice=notice)

    @app.get("/simulado/{course_id}/resultado/{simulado_id}", response_class=HTMLResponse)
    def simulado_result(request: Request, course_id: str, simulado_id: str):
        roadmap = storage.load_roadmap(course_id)
        report = storage.load_simulado(course_id, simulado_id)
        if report.status != SimStatus.FINISHED:
            return _redirect(f"/simulado/{course_id}/prova/{simulado_id}")
        views = _simulado_question_views(roadmap, report)
        module_titles = {meta.id: meta.title for meta in roadmap.modules}
        for view in views:
            item = view["item"]
            question = view["question"]
            if item is None:
                view["your_answer"] = t("(item removido)")
                view["expected_answer"] = "—"
            else:
                view["your_answer"] = (
                    format_objective_answer(item, question.selected) if question.answered else t("Em branco")
                )
                view["expected_answer"] = format_objective_answer(item, item.correct_options)
        pending_count = sum(1 for q in report.questions if q.pending_classification)
        elapsed = None
        if report.finished_at is not None:
            elapsed = max(0.0, (report.finished_at - report.started_at).total_seconds())
        return templates.TemplateResponse(
            request,
            "simulado_report.html",
            ctx(
                request,
                roadmap=roadmap,
                report=report,
                views=views,
                module_titles=module_titles,
                pending_count=pending_count,
                elapsed_seconds=elapsed,
            ),
        )

    @app.post("/simulado/{course_id}/resultado/{simulado_id}/classificar")
    async def simulado_classify(request: Request, course_id: str, simulado_id: str):
        form = await request.form()
        mapping: dict[tuple[str, str], str] = {}
        for key, value in form.multi_items():
            if not key.startswith("erro__"):
                continue
            parts = key[len("erro__") :].split("__", 1)
            if len(parts) == 2:
                mapping[(parts[0], parts[1])] = str(value)
        result_url = f"/simulado/{course_id}/resultado/{simulado_id}"
        try:
            exam_service.classify_errors(course_id, simulado_id, mapping)
        except (ExamError, StudyError, StorageError) as exc:
            return _redirect(result_url, error=str(exc))
        return _redirect(result_url, notice=t("Classificações salvas no caderno de erros."))

    # -- Base de conhecimento ----------------------------------------------

    def _source_form(**overrides: Any) -> dict[str, Any]:
        form = {"title": "", "section": "", "module_id": "", "order": "", "video_url": "", "tags": "", "text": ""}
        form.update(overrides)
        return form

    def _note_form(**overrides: Any) -> dict[str, Any]:
        form = {"title": "", "kind": NoteKind.CONCEITO.value, "tags": "", "related": "", "sources": "", "body": ""}
        form.update(overrides)
        return form

    def _note_form_from_note(note: Any) -> dict[str, Any]:
        return _note_form(
            title=note.title,
            kind=note.kind.value,
            tags=", ".join(note.tags),
            related=", ".join(note.related),
            sources=", ".join(note.sources),
            body=note.body,
        )

    def _knowledge_notice(prefix: str, report: Any | None) -> str:
        if report is None:
            return prefix
        text = f"{prefix} {report.summary}."
        warnings = list(dict.fromkeys(report.all_warnings))
        if warnings:
            text += " " + t("Avisos:") + " " + "; ".join(warnings)[:400]
        return text

    @app.get("/cursos/{course_id}/conhecimento", response_class=HTMLResponse)
    def knowledge_page(request: Request, course_id: str):
        roadmap = storage.load_roadmap(course_id)
        status = knowledge.index_status(course_id)
        groups = knowledge.grouped_sources(course_id)
        notes, _note_errors = knowledge.list_notes(course_id)
        try:
            consultas = knowledge.list_consultas(course_id, limit=3)
        except StorageError:
            consultas = []
        return templates.TemplateResponse(
            request,
            "knowledge.html",
            ctx(
                request,
                roadmap=roadmap,
                status=status,
                groups=groups,
                notes=list(reversed(notes[-4:])),
                consultas=consultas,
                knowledge_in_llm=settings.knowledge_in_llm,
            ),
        )

    @app.get("/cursos/{course_id}/conhecimento/fontes/nova", response_class=HTMLResponse)
    def knowledge_source_new(request: Request, course_id: str):
        roadmap = storage.load_roadmap(course_id)
        return templates.TemplateResponse(
            request,
            "knowledge_source_new.html",
            ctx(
                request,
                roadmap=roadmap,
                form=_source_form(),
                form_error=None,
                modules=roadmap.modules,
                max_upload_mb=settings.max_upload_mb,
            ),
        )

    @app.post("/cursos/{course_id}/conhecimento/fontes", response_class=HTMLResponse)
    async def knowledge_source_create(
        request: Request,
        course_id: str,
        title: str = Form(""),
        section: str = Form(""),
        module_id: str = Form(""),
        order: str = Form(""),
        video_url: str = Form(""),
        tags: str = Form(""),
        text: str = Form(""),
        files: list[UploadFile] | None = File(default=None),
    ):
        roadmap = storage.load_roadmap(course_id)
        form = _source_form(
            title=title,
            section=section,
            module_id=module_id,
            order=order,
            video_url=video_url,
            tags=tags,
            text=text,
        )

        def fail(message: str, status_code: int = 400):
            return templates.TemplateResponse(
                request,
                "knowledge_source_new.html",
                ctx(
                    request,
                    roadmap=roadmap,
                    form=form,
                    form_error=message,
                    modules=roadmap.modules,
                    max_upload_mb=settings.max_upload_mb,
                ),
                status_code=status_code,
            )

        order_value: int | None = None
        if order.strip():
            parsed_order = _parse_int(order)
            if parsed_order is None or parsed_order < 0:
                return fail(t("Ordem deve ser um número inteiro maior ou igual a zero."))
            order_value = parsed_order
        module_value = module_id.strip() or None
        if module_value and roadmap.module_meta(module_value) is None:
            return fail(t("O módulo selecionado não existe neste curso."))
        tags_list = _parse_tags(tags)
        uploaded = [upload for upload in (files or []) if upload is not None and upload.filename]

        results: list[Any] = []
        warnings: list[str] = []
        try:
            if uploaded:
                multi = len(uploaded) > 1
                for index, upload in enumerate(uploaded):
                    data = await upload.read()
                    item_title = title.strip() if (not multi and title.strip()) else ""
                    result = knowledge.add_source(
                        course_id,
                        title=item_title,
                        filename=upload.filename,
                        data=data,
                        section=section.strip() or None,
                        module_id=module_value,
                        order=(order_value + index) if order_value is not None else None,
                        video_url=video_url.strip() or None,
                        tags=tags_list,
                    )
                    results.append(result)
                    if result.report is not None:
                        warnings.extend(result.report.all_warnings)
            elif text.strip():
                result = knowledge.add_source(
                    course_id,
                    title=title.strip(),
                    text=text,
                    section=section.strip() or None,
                    module_id=module_value,
                    order=order_value,
                    video_url=video_url.strip() or None,
                    tags=tags_list,
                )
                results.append(result)
                if result.report is not None:
                    warnings.extend(result.report.all_warnings)
            else:
                return fail(t("Envie um ou mais arquivos ou cole um texto para adicionar à base."))
        except (MaterialError, KnowledgeError, StorageError) as exc:
            message = (
                f"{exc}"
                if not results
                else t("{error} ({count} fonte(s) já adicionada(s)).", error=exc, count=len(results))
            )
            return fail(message)
        last_report = results[-1].report if results else None
        prefix = (
            t("{count} fonte(s) adicionada(s).", count=len(results)) if len(results) > 1 else t("Fonte adicionada.")
        )
        notice = _knowledge_notice(prefix, last_report)
        if warnings:
            notice += " " + t("Avisos:") + " " + "; ".join(dict.fromkeys(warnings))[:400]
        return _redirect(f"/cursos/{course_id}/conhecimento", notice=notice)

    @app.get("/cursos/{course_id}/conhecimento/fontes/{source_id}", response_class=HTMLResponse)
    def knowledge_source_page(request: Request, course_id: str, source_id: str):
        roadmap = storage.load_roadmap(course_id)
        meta = knowledge.get_source(course_id, source_id)
        content = knowledge.read_source_content(course_id, source_id)
        original = knowledge.source_original_path(course_id, source_id)
        return templates.TemplateResponse(
            request,
            "knowledge_source.html",
            ctx(
                request,
                roadmap=roadmap,
                meta=meta,
                content=content,
                has_original=original is not None,
                original_name=original.name if original is not None else None,
                modules=roadmap.modules,
            ),
        )

    @app.post("/cursos/{course_id}/conhecimento/fontes/{source_id}")
    def knowledge_source_update(
        request: Request,
        course_id: str,
        source_id: str,
        title: str = Form(""),
        section: str = Form(""),
        module_id: str = Form(""),
        order: str = Form("0"),
        video_url: str = Form(""),
        tags: str = Form(""),
    ):
        source_url = f"/cursos/{course_id}/conhecimento/fontes/{source_id}"
        order_value = _parse_int(order)
        if order_value is None or order_value < 0:
            return _redirect(source_url, error=t("Ordem deve ser um número inteiro maior ou igual a zero."))
        try:
            result = knowledge.update_source(
                course_id,
                source_id,
                title=title,
                section=section.strip() or None,
                module_id=module_id.strip() or None,
                order=order_value,
                video_url=video_url.strip() or None,
                tags=_parse_tags(tags),
            )
        except (KnowledgeError, StorageError, MaterialError) as exc:
            return _redirect(source_url, error=str(exc))
        return _redirect(source_url, notice=_knowledge_notice(t("Metadados atualizados."), result.report))

    @app.post("/cursos/{course_id}/conhecimento/fontes/{source_id}/remover")
    def knowledge_source_delete(course_id: str, source_id: str):
        base = f"/cursos/{course_id}/conhecimento"
        try:
            report = knowledge.delete_source(course_id, source_id)
        except (KnowledgeError, StorageError, MaterialError) as exc:
            return _redirect(f"{base}/fontes/{source_id}", error=str(exc))
        return _redirect(base, notice=_knowledge_notice(t("Fonte removida."), report))

    @app.get("/cursos/{course_id}/conhecimento/fontes/{source_id}/download")
    def knowledge_source_download(course_id: str, source_id: str):
        content = knowledge.read_source_content(course_id, source_id)
        return Response(
            content=content,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{source_id}.md"'},
        )

    @app.get("/cursos/{course_id}/conhecimento/caderno", response_class=HTMLResponse)
    def knowledge_notes_page(request: Request, course_id: str):
        roadmap = storage.load_roadmap(course_id)
        notes, errors = knowledge.list_notes(course_id)
        return templates.TemplateResponse(
            request,
            "knowledge_notes.html",
            ctx(request, roadmap=roadmap, notes=notes, note_errors=errors),
        )

    @app.get("/cursos/{course_id}/conhecimento/caderno/nova", response_class=HTMLResponse)
    def knowledge_note_new(request: Request, course_id: str):
        roadmap = storage.load_roadmap(course_id)
        notes, _errors = knowledge.list_notes(course_id)
        return templates.TemplateResponse(
            request,
            "knowledge_note_form.html",
            ctx(
                request,
                roadmap=roadmap,
                note_id=None,
                form=_note_form(),
                form_error=None,
                sources=knowledge.list_sources(course_id),
                all_notes=notes,
            ),
        )

    @app.post("/cursos/{course_id}/conhecimento/caderno/nova", response_class=HTMLResponse)
    async def knowledge_note_create(
        request: Request,
        course_id: str,
        title: str = Form(""),
        kind: str = Form(NoteKind.CONCEITO.value),
        tags: str = Form(""),
        related: str = Form(""),
        sources: str = Form(""),
        body: str = Form(""),
    ):
        roadmap = storage.load_roadmap(course_id)
        form = _note_form(
            title=title,
            kind=kind,
            tags=tags,
            related=related,
            sources=sources,
            body=body,
        )
        try:
            result = knowledge.create_note(
                course_id,
                title=title,
                kind=kind,
                tags=_parse_tags(tags),
                related=_parse_id_list(related),
                sources=_parse_id_list(sources),
                body=body,
            )
        except (KnowledgeError, StorageError, ValueError) as exc:
            notes, _errors = knowledge.list_notes(course_id)
            return templates.TemplateResponse(
                request,
                "knowledge_note_form.html",
                ctx(
                    request,
                    roadmap=roadmap,
                    note_id=None,
                    form=form,
                    form_error=str(exc),
                    sources=knowledge.list_sources(course_id),
                    all_notes=notes,
                ),
                status_code=400,
            )
        url = f"/cursos/{course_id}/conhecimento/caderno/{result.note.id}"
        return _redirect(url, notice=_knowledge_notice(t("Nota criada."), result.report))

    @app.get("/cursos/{course_id}/conhecimento/caderno/{note_id}", response_class=HTMLResponse)
    def knowledge_note_page(request: Request, course_id: str, note_id: str):
        roadmap = storage.load_roadmap(course_id)
        note = knowledge.get_note(course_id, note_id)
        notes, _errors = knowledge.list_notes(course_id)
        return templates.TemplateResponse(
            request,
            "knowledge_note_form.html",
            ctx(
                request,
                roadmap=roadmap,
                note_id=note.id,
                form=_note_form_from_note(note),
                form_error=None,
                sources=knowledge.list_sources(course_id),
                all_notes=[item for item in notes if item.id != note.id],
                note=note,
            ),
        )

    @app.post("/cursos/{course_id}/conhecimento/caderno/{note_id}", response_class=HTMLResponse)
    async def knowledge_note_update(
        request: Request,
        course_id: str,
        note_id: str,
        title: str = Form(""),
        kind: str = Form(NoteKind.CONCEITO.value),
        tags: str = Form(""),
        related: str = Form(""),
        sources: str = Form(""),
        body: str = Form(""),
    ):
        roadmap = storage.load_roadmap(course_id)
        form = _note_form(
            title=title,
            kind=kind,
            tags=tags,
            related=related,
            sources=sources,
            body=body,
        )
        try:
            result = knowledge.update_note(
                course_id,
                note_id,
                title=title,
                kind=kind,
                tags=_parse_tags(tags),
                related=_parse_id_list(related),
                sources=_parse_id_list(sources),
                body=body,
            )
        except (KnowledgeError, StorageError, ValueError) as exc:
            notes, _errors = knowledge.list_notes(course_id)
            return templates.TemplateResponse(
                request,
                "knowledge_note_form.html",
                ctx(
                    request,
                    roadmap=roadmap,
                    note_id=note_id,
                    form=form,
                    form_error=str(exc),
                    sources=knowledge.list_sources(course_id),
                    all_notes=[item for item in notes if item.id != note_id],
                ),
                status_code=400,
            )
        url = f"/cursos/{course_id}/conhecimento/caderno/{result.note.id}"
        return _redirect(url, notice=_knowledge_notice(t("Nota atualizada."), result.report))

    @app.post("/cursos/{course_id}/conhecimento/caderno/{note_id}/remover")
    def knowledge_note_delete(course_id: str, note_id: str):
        base = f"/cursos/{course_id}/conhecimento/caderno"
        try:
            report = knowledge.delete_note(course_id, note_id)
        except (KnowledgeError, StorageError) as exc:
            return _redirect(f"{base}/{note_id}", error=str(exc))
        return _redirect(base, notice=_knowledge_notice(t("Nota removida."), report))

    @app.get("/cursos/{course_id}/conhecimento/busca", response_class=HTMLResponse)
    def knowledge_search_page(request: Request, course_id: str):
        roadmap = storage.load_roadmap(course_id)
        q = (request.query_params.get("q") or "").strip()
        tipo = request.query_params.get("tipo") or ""
        if tipo not in (DocKind.FONTE.value, DocKind.NOTA.value):
            tipo = ""
        modulo = request.query_params.get("modulo") or ""
        if modulo and roadmap.module_meta(modulo) is None:
            modulo = ""
        consulta_id = request.query_params.get("consulta") or ""

        status = None
        status_error = None
        try:
            status = knowledge.index_status(course_id)
        except StorageError as exc:
            status_error = str(exc)
        result = None
        if q:
            result = knowledge.search(
                course_id,
                q,
                top_k=settings.knowledge_top_k,
                doc_kind=tipo or None,
                module_id=modulo or None,
            )
        consulta = None
        if consulta_id:
            try:
                consulta = knowledge.get_consulta(course_id, consulta_id)
            except (NotFoundError, InvalidIdentifierError):
                consulta = None
        try:
            recentes = knowledge.list_consultas(course_id, limit=5)
        except StorageError:
            recentes = []
        ref_map: dict[str, dict[str, Any]] = {}
        if consulta is not None:
            ref_map = {str(item.get("ref")): item for item in consulta.refs if isinstance(item, dict)}
        return templates.TemplateResponse(
            request,
            "knowledge_search.html",
            ctx(
                request,
                roadmap=roadmap,
                q=q,
                tipo=tipo,
                modulo=modulo,
                result=result,
                status=status,
                status_error=status_error,
                consulta=consulta,
                recentes=recentes,
                ref_map=ref_map,
                do_ask=bool(q) and result is not None and bool(result.hits),
            ),
        )

    @app.post("/cursos/{course_id}/conhecimento/busca/consultar")
    def knowledge_consultar(
        course_id: str,
        question: str = Form(""),
        tipo: str = Form(""),
        modulo: str = Form(""),
    ):
        roadmap = storage.load_roadmap(course_id)
        question = " ".join(question.split())
        if tipo not in (DocKind.FONTE.value, DocKind.NOTA.value):
            tipo = ""
        if modulo and roadmap.module_meta(modulo) is None:
            modulo = ""
        return_url = _knowledge_search_url(course_id, question, tipo=tipo, modulo=modulo)
        if not question:
            return _redirect(return_url, error=t("Digite uma pergunta para consultar a base de conhecimento."))
        kctx = knowledge.context_for(
            course_id,
            question,
            top_k=settings.knowledge_top_k,
            max_chars=settings.knowledge_max_context_chars,
            doc_kind=tipo or None,
            module_id=modulo or None,
            prefer_module=False,
        )
        if kctx.is_empty:
            message = kctx.warning or t(
                "Nenhum trecho relevante encontrado na base de conhecimento para essa pergunta."
            )
            return _redirect(
                return_url,
                error=t("{message}. Adicione fontes/notas ou reformule a pergunta.", message=message),
            )
        payload: dict[str, Any] = {
            "course_id": course_id,
            "module_id": modulo or None,
            "question": question,
            "course_title": roadmap.title,
            "knowledge_context": kctx.text,
            "refs": kctx.refs,
            "knowledge_mode": kctx.mode_used,
            "knowledge_warning": kctx.warning,
            "return_url": return_url,
        }
        result = task_service.create_and_run(TaskKind.ASK, payload, course_id=course_id, module_id=modulo or None)
        if result.applied and result.redirect_url:
            return _redirect(
                result.redirect_url, notice=t("Consulta respondida com a base de conhecimento.")
            )
        return _redirect(f"/tarefas/{result.task.id}")

    @app.post("/cursos/{course_id}/conhecimento/reindexar")
    def knowledge_reindex(course_id: str, full: str | None = Form(None)):
        base = f"/cursos/{course_id}/conhecimento"
        try:
            report = knowledge.reindex(course_id, full=bool(full))
        except StorageError as exc:
            return _redirect(base, error=str(exc))
        prefix = t("Reindexação completa:") if report.full else t("Reindexação incremental:")
        return _redirect(base, notice=_knowledge_notice(prefix, report))

    # -- Configurações (.env) ----------------------------------------------

    def _data_dir_key(value: Any) -> str:
        try:
            return str(Path(value).expanduser().resolve())
        except OSError:  # pragma: no cover - caminho inválido
            return str(value)

    def _settings_context(
        request: Request,
        *,
        values: dict[str, str] | None = None,
        form_error: str | None = None,
    ) -> dict[str, Any]:
        overrides = overridden_fields()
        data_dir_display = _data_dir_key(settings.data_dir)
        return ctx(
            request,
            env_file=str(env_path) if env_path is not None else None,
            env_file_exists=bool(env_path is not None and env_path.exists()),
            config_locked=env_path is None,
            values=values if values is not None else display_values(settings),
            env_override_labels=[t(FIELD_LABELS.get(field, field)) for field in overrides],
            has_gemini_key=has_secret(settings, "gemini_api_key"),
            has_llm_key=has_secret(settings, "llm_api_key"),
            data_dir_display=data_dir_display,
            provider_error=task_service.provider_error,
            form_error=form_error,
        )

    @app.get("/configuracoes", response_class=HTMLResponse)
    def settings_page(request: Request):
        return templates.TemplateResponse(request, "settings.html", _settings_context(request))

    @app.post("/configuracoes", response_class=HTMLResponse)
    async def settings_save(request: Request):
        nonlocal settings
        if env_path is None:
            message = t("Esta instância não está associada a um arquivo .env; não é possível salvar.")
            return templates.TemplateResponse(
                request,
                "settings.html",
                _settings_context(request, form_error=message),
                status_code=400,
            )
        form = await request.form()
        try:
            _candidate, updates = parse_settings_form(form, settings)
        except SettingsFormError as exc:
            submitted = display_values(settings)
            for field in SETTINGS_FIELD_NAMES:
                if field in SECRET_FIELDS:
                    submitted[field] = ""
                elif field in form:
                    submitted[field] = str(form[field])
                elif field == "knowledge_in_llm":
                    submitted[field] = "false"
            return templates.TemplateResponse(
                request,
                "settings.html",
                _settings_context(request, values=submitted, form_error=str(exc)),
                status_code=400,
            )
        try:
            write_env_file(env_path, updates)
        except OSError as exc:
            message = t("Não foi possível gravar {path}: {error}", path=env_path, error=exc)
            return templates.TemplateResponse(
                request,
                "settings.html",
                _settings_context(request, form_error=message),
                status_code=400,
            )
        old_settings = settings
        new_settings = load_settings(env_path)
        settings = new_settings
        app.state.settings = new_settings

        restart_labels: list[str] = []
        if old_settings.host != new_settings.host:
            restart_labels.append(t(FIELD_LABELS.get("host", "host")))
        if old_settings.port != new_settings.port:
            restart_labels.append(t(FIELD_LABELS.get("port", "porta")))
        if _data_dir_key(old_settings.data_dir) != _data_dir_key(new_settings.data_dir):
            restart_labels.append(t(FIELD_LABELS.get("data_dir", "pasta de dados")))

        try:
            new_provider = build_provider(new_settings)
            provider_error_message = None
        except ProviderConfigError as exc:
            new_provider = None
            provider_error_message = t(
                "IA não configurada ({error}). Use o modo manual: copie o prompt e cole a resposta.", error=exc
            )
        task_service.provider = new_provider
        task_service.provider_error = provider_error_message
        task_service.ttl_days = new_settings.task_ttl_days

        knowledge.embedder = build_embedding_provider(new_settings)
        knowledge.chunk_size = max(80, int(new_settings.knowledge_chunk_size))
        knowledge.chunk_overlap = max(
            0, min(int(new_settings.knowledge_chunk_overlap), knowledge.chunk_size // 2)
        )
        knowledge.top_k = max(1, int(new_settings.knowledge_top_k))
        knowledge.max_context_chars = max(500, int(new_settings.knowledge_max_context_chars))
        knowledge.max_upload_mb = max(1, int(new_settings.max_upload_mb))

        notices = [t("Configurações salvas.")]
        if restart_labels:
            notices.append(
                t("Reinicie o servidor para aplicar: {labels}.", labels=", ".join(restart_labels))
            )
        embeddings_changed = (
            old_settings.embedding_provider != new_settings.embedding_provider
            or old_settings.embedding_model != new_settings.embedding_model
            or old_settings.embedding_device != new_settings.embedding_device
        )
        if embeddings_changed:
            notices.append(t("Se o modelo de embeddings mudou, reindexe a base de conhecimento dos cursos."))
        return _redirect("/configuracoes", notice=" ".join(notices))

    # -- Backup -------------------------------------------------------------

    @app.get("/export")
    def export_backup():
        data = storage.export_zip()
        filename = f"ultraprendizado-backup-{study.now().strftime('%Y%m%d-%H%M%S')}.zip"
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # -- tratamento de erros ------------------------------------------------

    @app.exception_handler(KnowledgeError)
    async def _handle_knowledge_error(request: Request, exc: KnowledgeError):
        return error_page(request, str(exc), 400, t("Não foi possível concluir"))

    @app.exception_handler(NotFoundError)
    async def _handle_not_found(request: Request, exc: NotFoundError):
        return error_page(request, str(exc), 404, t("Não encontrado"))

    @app.exception_handler(InvalidIdentifierError)
    async def _handle_invalid_identifier(request: Request, exc: InvalidIdentifierError):
        return error_page(request, str(exc), 404, t("Não encontrado"))

    @app.exception_handler(DataCorruptionError)
    async def _handle_corruption(request: Request, exc: DataCorruptionError):
        return error_page(
            request,
            t("{error} Corrija o arquivo manualmente ou restaure um backup.", error=exc),
            422,
            t("Dados inválidos"),
        )

    @app.exception_handler(StorageError)
    async def _handle_storage(request: Request, exc: StorageError):
        return error_page(request, str(exc), 400, t("Erro ao acessar os dados"))

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 404:
            return error_page(request, t("Página não encontrada."), 404, t("Não encontrado"))
        return error_page(request, str(exc.detail), exc.status_code, t("Erro"))

    @app.exception_handler(RequestValidationError)
    async def _handle_validation(request: Request, exc: RequestValidationError):
        errors = exc.errors()
        detail = "; ".join(
            f"{'.'.join(str(p) for p in err.get('loc', ()) if p != 'body')}: {err.get('msg', t('inválido'))}"
            for err in errors[:3]
        )
        return error_page(
            request,
            t("Dados do formulário inválidos ({detail}).", detail=detail),
            400,
            t("Formulário inválido"),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception):
        logger.exception("erro inesperado em %s", request.url.path)
        return error_page(
            request,
            t("Ocorreu um erro inesperado. Consulte o terminal do servidor para detalhes."),
            500,
            t("Erro inesperado"),
        )

    return app


def _parse_float(value: Any) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


__all__ = ["create_app"]
