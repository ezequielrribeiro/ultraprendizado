"""Study routes: today, courses, ingest, tasks, session, feedback."""

from __future__ import annotations

import unicodedata
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from ...core.ingest import build_evaluation_payload, build_guide_payload
from ...core.models import (
    CLASSIFIABLE_ERRORS,
    AttemptEvent,
    CourseStatus,
    ErrorType,
    ItemType,
    SimStatus,
    StudyMode,
    TaskKind,
    is_valid_attempt_id,
)
from ...core.parser import MaterialError, extract_from_bytes, extract_from_text, truncate_material
from ...core.progress import module_progress
from ...core.srs import quality_for_objective
from ...core.storage import (
    InvalidIdentifierError,
    NotFoundError,
    StorageError,
    new_attempt_id,
)
from ...core.study import StudyError, format_objective_answer
from ...i18n import (
    t,
)
from ...llm.parsing import ResponseFormatError
from ...llm.tasks import TaskValidationError
from ..helpers import (
    _parse_float,
    _parse_int,
    _read_guide_provenance,
    _redirect,
    _session_item_state,
)
from ..services import AppServices


def register_study_routes(app: FastAPI, s: AppServices) -> None:
    @app.get("/", response_class=HTMLResponse)
    def today_page(request: Request):
        today = s.study.today()
        due, total_due = s.study.due_overview(today, limit=10)
        blocks = s.study.next_blocks(today)
        stats = s.study.stats_today(today)
        has_courses = bool(s.storage.list_course_ids())
        return s.templates.TemplateResponse(
            request,
            "today.html",
            s.ctx(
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
        for course_id, roadmap, corrupt in s.storage.iter_courses():
            if roadmap is None:
                entries.append({"course_id": course_id, "roadmap": None, "progress": None, "error": str(corrupt)})
                continue
            try:
                progress = s.study.course_progress(roadmap)
            except StorageError as exc:
                entries.append({"course_id": course_id, "roadmap": roadmap, "progress": None, "error": str(exc)})
                continue
            entries.append({"course_id": course_id, "roadmap": roadmap, "progress": progress, "error": None})
        return s.templates.TemplateResponse(request, "courses.html", s.ctx(request, entries=entries))

    @app.post("/cursos/{course_id}/status")
    def course_status(course_id: str, status: str = Form(...)):
        if status not in (CourseStatus.ACTIVE.value, CourseStatus.ARCHIVED.value):
            return _redirect("/cursos", error=t("Status inválido."))
        with s.storage.lock(course_id):
            roadmap = s.storage.load_roadmap(course_id)
            updated = roadmap.model_copy(update={"status": CourseStatus(status)})
            s.storage.save_roadmap(updated)
        message = t("Curso reativado.") if status == CourseStatus.ACTIVE.value else t("Curso arquivado.")
        return _redirect("/cursos", notice=message)

    @app.get("/cursos/{course_id}/excluir", response_class=HTMLResponse)
    def course_delete_page(request: Request, course_id: str):
        roadmap = s.storage.load_roadmap(course_id)
        try:
            items_by_module = s.storage.load_all_items(course_id, roadmap)
            item_count = sum(len(items) for items in items_by_module.values())
        except StorageError:
            item_count = 0
        try:
            attempts_count = len(s.storage.read_history(course_id))
        except OSError:  # pragma: no cover - leitura best-effort do resumo
            attempts_count = 0
        try:
            simulados_count = len(s.storage.list_simulados(course_id))
        except StorageError:
            simulados_count = 0
        return s.templates.TemplateResponse(
            request,
            "delete_course.html",
            s.ctx(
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
        roadmap = s.storage.load_roadmap(course_id)
        expected = " ".join(unicodedata.normalize("NFC", roadmap.title).split())
        provided = " ".join(unicodedata.normalize("NFC", confirm_title).split())
        if not provided or provided.casefold() != expected.casefold():
            return _redirect(
                f"/cursos/{course_id}/excluir",
                error=t("Digite o título exato do curso para confirmar a exclusão."),
            )
        s.storage.delete_course(course_id)
        s.storage.delete_tasks_for_course(course_id)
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
        return s.templates.TemplateResponse(
            request,
            "ingest.html",
            s.ctx(
                request,
                form=_ingest_form(),
                form_error=None,
                max_material_chars=s.settings.max_material_chars,
                max_upload_mb=s.settings.max_upload_mb,
            ),
        )

    @app.post("/novo", response_class=HTMLResponse)
    def new_course_submit(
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
            return s.templates.TemplateResponse(
                request,
                "ingest.html",
                s.ctx(
                    request,
                    form=form,
                    form_error=message,
                    max_material_chars=s.settings.max_material_chars,
                    max_upload_mb=s.settings.max_upload_mb,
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
            max_bytes = s.settings.max_upload_mb * 1024 * 1024
            declared_size = getattr(material_file, "size", None)
            if isinstance(declared_size, int) and declared_size > max_bytes:
                return fail(t("Arquivo: arquivo maior que o limite de {max_mb} MB", max_mb=s.settings.max_upload_mb))
            material_file.file.seek(0)
            data = material_file.file.read()
            try:
                material = extract_from_bytes(material_file.filename, data, s.settings.max_upload_mb)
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
            used_material, truncated = truncate_material(material, s.settings.max_material_chars)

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

        result = s.tasks.create_and_run(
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
        task = s.tasks.load_task(task_id)
        return s.templates.TemplateResponse(request, "task.html", s.task_context(request, task))

    @app.post("/tarefas/{task_id}", response_class=HTMLResponse)
    def task_submit(request: Request, task_id: str, response_text: str = Form("")):
        task = s.tasks.load_task(task_id)
        if not response_text.strip():
            return s.templates.TemplateResponse(
                request,
                "task.html",
                s.task_context(
                    request,
                    task,
                    response_text=response_text,
                    form_error=t("Cole a resposta da IA antes de enviar."),
                ),
                status_code=400,
            )
        try:
            url = s.tasks.submit_manual(task_id, response_text)
        except (ResponseFormatError, TaskValidationError, StudyError, StorageError) as exc:
            return s.templates.TemplateResponse(
                request,
                "task.html",
                s.task_context(request, task, response_text=response_text, form_error=str(exc)),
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
        url = s.tasks.discard(task_id)
        return _redirect(url, notice=t("Tarefa descartada."))

    # -- Curso / módulo -----------------------------------------------------

    @app.get("/cursos/{course_id}", response_class=HTMLResponse)
    def course_page(request: Request, course_id: str):
        roadmap = s.storage.load_roadmap(course_id)
        progress = s.study.course_progress(roadmap)
        blueprint = s.storage.read_blueprint(course_id)
        reports = [r for r in s.storage.list_simulados(course_id) if r.status == SimStatus.FINISHED]
        return s.templates.TemplateResponse(
            request,
            "course.html",
            s.ctx(request, roadmap=roadmap, progress=progress, blueprint=blueprint, reports=reports),
        )

    @app.get("/cursos/{course_id}/modulos/{module_id}", response_class=HTMLResponse)
    def module_page(request: Request, course_id: str, module_id: str):
        roadmap = s.storage.load_roadmap(course_id)
        meta = roadmap.module_meta(module_id)
        if meta is None:
            raise NotFoundError(f"módulo não encontrado: {module_id}")
        today = s.study.today()
        items = s.storage.load_items(course_id, module_id)
        guide = s.storage.read_guide(course_id, module_id)
        erros = s.storage.read_erros(course_id, module_id)
        prog = module_progress(meta, items, today, has_guide=guide is not None)
        item_views = [{"item": item, "state": _session_item_state(item, today)} for item in items]
        return s.templates.TemplateResponse(
            request,
            "module.html",
            s.ctx(
                request,
                roadmap=roadmap,
                meta=meta,
                progress=prog,
                guide=guide,
                guide_sources=_read_guide_provenance(s.storage, course_id, module_id),
                erros=erros,
                item_views=item_views,
                kb_available=s.kb_available(course_id),
                knowledge_in_llm=s.settings.knowledge_in_llm,
            ),
        )

    @app.post("/cursos/{course_id}/modulos/{module_id}/guia")
    def module_guide(request: Request, course_id: str, module_id: str, usar_conhecimento: str | None = Form(None)):
        roadmap = s.storage.load_roadmap(course_id)
        meta = roadmap.module_meta(module_id)
        if meta is None:
            raise NotFoundError(f"módulo não encontrado: {module_id}")
        items = s.storage.load_items(course_id, module_id)
        blueprint = s.storage.read_blueprint(course_id)
        payload = build_guide_payload(roadmap, meta, blueprint, items)
        payload["course_id"] = course_id
        payload["module_id"] = module_id
        if usar_conhecimento and s.settings.knowledge_in_llm and s.kb_available(course_id):
            query = "\n".join(
                [
                    meta.title,
                    " ".join(item.prompt for item in items),
                    " ".join(tag for item in items for tag in item.tags),
                ]
            )[:2000]
            kctx = s.knowledge.context_for(
                course_id,
                query,
                module_id=module_id,
                top_k=s.settings.knowledge_top_k,
                max_chars=s.settings.knowledge_max_context_chars,
            )
            if not kctx.is_empty:
                payload["knowledge_context"] = kctx.text
                payload["knowledge_refs"] = kctx.refs
                payload["knowledge_mode"] = kctx.mode_used
        result = s.tasks.create_and_run(TaskKind.GUIDE, payload, course_id=course_id, module_id=module_id)
        if result.applied:
            return _redirect(f"/cursos/{course_id}/modulos/{module_id}", notice=t("Guia enxuto gerado."))
        return _redirect(f"/tarefas/{result.task.id}")

    # -- Sessão ativa -------------------------------------------------------

    @app.get("/sessao/{course_id}/{module_id}", response_class=HTMLResponse)
    def session_page(request: Request, course_id: str, module_id: str):
        roadmap = s.storage.load_roadmap(course_id)
        meta = roadmap.module_meta(module_id)
        if meta is None:
            raise NotFoundError(f"módulo não encontrado: {module_id}")
        item_id = request.query_params.get("item") or None
        reveal = request.query_params.get("reveal") == "1"
        item = s.study.get_next_item(course_id, module_id, item_id=item_id)
        items = s.storage.load_items(course_id, module_id)
        prog = module_progress(
            meta, items, s.study.today(), has_guide=s.storage.read_guide(course_id, module_id) is not None
        )
        is_objective = bool(item and item.is_objective)
        is_multi = bool(item and is_objective and len(item.correct_options) > 1)
        return s.templates.TemplateResponse(
            request,
            "session.html",
            s.ctx(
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
    def session_answer(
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
        roadmap = s.storage.load_roadmap(course_id)
        meta = roadmap.module_meta(module_id)
        if meta is None:
            raise NotFoundError(f"módulo não encontrado: {module_id}")
        item = s.study.get_item(course_id, module_id, item_id)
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
                correct = s.study.grade_objective(item, parsed)
            except StudyError as exc:
                return _redirect(session_url, error=t("{error}. Selecione ao menos uma alternativa.", error=exc))
            q = quality_for_objective(correct)
            outcome = s.study.apply_attempt(
                course_id,
                module_id,
                item_id,
                answer_text=format_objective_answer(item, parsed),
                correct=correct,
                quality=q,
                error_type=ErrorType.NONE if correct else None,
                elapsed_seconds=elapsed,
                source="sessao",
                ts=s.study.now(),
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
            if s.settings.knowledge_in_llm and s.kb_available(course_id):
                query = f"{item.prompt} {' '.join(item.tags)}".strip()[:1500]
                kctx = s.knowledge.context_for(
                    course_id,
                    query,
                    module_id=module_id,
                    top_k=4,
                    max_chars=min(4000, s.settings.knowledge_max_context_chars),
                )
                if not kctx.is_empty:
                    payload["knowledge_context"] = kctx.text
                    payload["knowledge_refs"] = kctx.refs
                    payload["knowledge_mode"] = kctx.mode_used
            result = s.tasks.create_and_run(TaskKind.EVALUATION, payload, course_id=course_id, module_id=module_id)
            if result.applied and result.redirect_url:
                return _redirect(result.redirect_url)
            return _redirect(f"/tarefas/{result.task.id}")

        if intent == "self_assess":
            if item.is_objective:
                return _redirect(f"{session_url}?item={item.id}", error=t("Responda selecionando as alternativas."))
            answer = answer_text.strip()
            if not answer:
                return _redirect(f"{session_url}?item={item.id}", error=t("Escreva sua resposta antes de enviar."))
            return s.templates.TemplateResponse(
                request,
                "self_assess.html",
                s.ctx(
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
            outcome = s.study.apply_attempt(
                course_id,
                module_id,
                item_id,
                answer_text=answer,
                correct=correct,
                quality=q,
                error_type=error,
                elapsed_seconds=elapsed,
                source="sessao",
                ts=s.study.now(),
            )
            return _redirect(f"/tentativas/{outcome.attempt_id}")

        return _redirect(session_url, error=t("Ação inválida."))

    # -- Feedback / classificação de erros ---------------------------------

    @app.get("/tentativas/{attempt_id}", response_class=HTMLResponse)
    def attempt_feedback(request: Request, attempt_id: str):
        if not is_valid_attempt_id(attempt_id):
            raise NotFoundError("tentativa não encontrada")
        found = s.study.find_attempt_globally(attempt_id)
        if found is None:
            raise NotFoundError("tentativa não encontrada")
        course_id, event = found
        roadmap = s.storage.load_roadmap(course_id)
        module_id = str(event.get("module_id", ""))
        item_id = str(event.get("item_id", ""))
        meta = roadmap.module_meta(module_id)
        if meta is None:
            raise NotFoundError("módulo da tentativa não existe mais")
        item = s.study.get_item(course_id, module_id, item_id)
        source = event.get("source", "sessao")
        pending = bool(
            event.get("correct") is False
            and event.get("error_type") is None
            and source == "sessao"
            and roadmap.mode == StudyMode.EXAM
            and not s.study.has_classification(course_id, attempt_id)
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
            error_value = s.study.classification_for(course_id, attempt_id)
        raw_knowledge_refs = event.get("knowledge_refs")
        knowledge_refs = [str(ref) for ref in raw_knowledge_refs] if isinstance(raw_knowledge_refs, list) else []
        return s.templates.TemplateResponse(
            request,
            "feedback.html",
            s.ctx(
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
            s.study.classify_error(
                course_id=course_id,
                module_id=module_id,
                item_id=item_id,
                attempt_id=attempt_id,
                error_type=error_type,
                ts=s.study.now(),
            )
        except (StudyError, NotFoundError, InvalidIdentifierError) as exc:
            return _redirect(feedback_url, error=str(exc))
        return _redirect(feedback_url, notice=t("Erro classificado e registrado no caderno de erros."))
