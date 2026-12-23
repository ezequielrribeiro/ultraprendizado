"""Knowledge base routes: sources, notes, search, ask."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, Response

from ...core.knowledge.service import KnowledgeError
from ...core.models import (
    DocKind,
    NoteKind,
    TaskKind,
)
from ...core.parser import MaterialError
from ...core.storage import (
    InvalidIdentifierError,
    NotFoundError,
    StorageError,
)
from ...i18n import (
    t,
)
from ..helpers import (
    _knowledge_search_url,
    _parse_id_list,
    _parse_int,
    _parse_tags,
    _redirect,
)
from ..services import AppServices


def register_knowledge_routes(app: FastAPI, s: AppServices) -> None:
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
        roadmap = s.storage.load_roadmap(course_id)
        status = s.knowledge.index_status(course_id)
        groups = s.knowledge.grouped_sources(course_id)
        notes, _note_errors = s.knowledge.list_notes(course_id)
        try:
            consultas = s.knowledge.list_consultas(course_id, limit=3)
        except StorageError:
            consultas = []
        return s.templates.TemplateResponse(
            request,
            "knowledge.html",
            s.ctx(
                request,
                roadmap=roadmap,
                status=status,
                groups=groups,
                notes=list(reversed(notes[-4:])),
                consultas=consultas,
                knowledge_in_llm=s.settings.knowledge_in_llm,
            ),
        )

    @app.get("/cursos/{course_id}/conhecimento/fontes/nova", response_class=HTMLResponse)
    def knowledge_source_new(request: Request, course_id: str):
        roadmap = s.storage.load_roadmap(course_id)
        return s.templates.TemplateResponse(
            request,
            "knowledge_source_new.html",
            s.ctx(
                request,
                roadmap=roadmap,
                form=_source_form(),
                form_error=None,
                modules=roadmap.modules,
                max_upload_mb=s.settings.max_upload_mb,
            ),
        )

    @app.post("/cursos/{course_id}/conhecimento/fontes", response_class=HTMLResponse)
    def knowledge_source_create(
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
        roadmap = s.storage.load_roadmap(course_id)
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
            return s.templates.TemplateResponse(
                request,
                "knowledge_source_new.html",
                s.ctx(
                    request,
                    roadmap=roadmap,
                    form=form,
                    form_error=message,
                    modules=roadmap.modules,
                    max_upload_mb=s.settings.max_upload_mb,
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
                    upload.file.seek(0)
                    data = upload.file.read()
                    item_title = title.strip() if (not multi and title.strip()) else ""
                    result = s.knowledge.add_source(
                        course_id,
                        title=item_title,
                        filename=upload.filename,
                        data=data,
                        section=section.strip() or None,
                        module_id=module_value,
                        order=(order_value + index) if order_value is not None else None,
                        video_url=video_url.strip() or None,
                        tags=tags_list,
                        auto_reindex=False,
                    )
                    results.append(result)
                report = s.knowledge.reindex(course_id)
                results[-1].report = report
                warnings.extend(report.all_warnings)
            elif text.strip():
                result = s.knowledge.add_source(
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
            if results:
                try:
                    s.knowledge.reindex(course_id)
                except (KnowledgeError, StorageError):
                    pass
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
        roadmap = s.storage.load_roadmap(course_id)
        meta = s.knowledge.get_source(course_id, source_id)
        content = s.knowledge.read_source_content(course_id, source_id)
        original = s.knowledge.source_original_path(course_id, source_id)
        return s.templates.TemplateResponse(
            request,
            "knowledge_source.html",
            s.ctx(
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
            result = s.knowledge.update_source(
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
            report = s.knowledge.delete_source(course_id, source_id)
        except (KnowledgeError, StorageError, MaterialError) as exc:
            return _redirect(f"{base}/fontes/{source_id}", error=str(exc))
        return _redirect(base, notice=_knowledge_notice(t("Fonte removida."), report))

    @app.get("/cursos/{course_id}/conhecimento/fontes/{source_id}/download")
    def knowledge_source_download(course_id: str, source_id: str):
        content = s.knowledge.read_source_content(course_id, source_id)
        return Response(
            content=content,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{source_id}.md"'},
        )

    @app.get("/cursos/{course_id}/conhecimento/caderno", response_class=HTMLResponse)
    def knowledge_notes_page(request: Request, course_id: str):
        roadmap = s.storage.load_roadmap(course_id)
        notes, errors = s.knowledge.list_notes(course_id)
        return s.templates.TemplateResponse(
            request,
            "knowledge_notes.html",
            s.ctx(request, roadmap=roadmap, notes=notes, note_errors=errors),
        )

    @app.get("/cursos/{course_id}/conhecimento/caderno/nova", response_class=HTMLResponse)
    def knowledge_note_new(request: Request, course_id: str):
        roadmap = s.storage.load_roadmap(course_id)
        notes, _errors = s.knowledge.list_notes(course_id)
        return s.templates.TemplateResponse(
            request,
            "knowledge_note_form.html",
            s.ctx(
                request,
                roadmap=roadmap,
                note_id=None,
                form=_note_form(),
                form_error=None,
                sources=s.knowledge.list_sources(course_id),
                all_notes=notes,
            ),
        )

    @app.post("/cursos/{course_id}/conhecimento/caderno/nova", response_class=HTMLResponse)
    def knowledge_note_create(
        request: Request,
        course_id: str,
        title: str = Form(""),
        kind: str = Form(NoteKind.CONCEITO.value),
        tags: str = Form(""),
        related: str = Form(""),
        sources: str = Form(""),
        body: str = Form(""),
    ):
        roadmap = s.storage.load_roadmap(course_id)
        form = _note_form(
            title=title,
            kind=kind,
            tags=tags,
            related=related,
            sources=sources,
            body=body,
        )
        try:
            result = s.knowledge.create_note(
                course_id,
                title=title,
                kind=kind,
                tags=_parse_tags(tags),
                related=_parse_id_list(related),
                sources=_parse_id_list(sources),
                body=body,
            )
        except (KnowledgeError, StorageError, ValueError) as exc:
            notes, _errors = s.knowledge.list_notes(course_id)
            return s.templates.TemplateResponse(
                request,
                "knowledge_note_form.html",
                s.ctx(
                    request,
                    roadmap=roadmap,
                    note_id=None,
                    form=form,
                    form_error=str(exc),
                    sources=s.knowledge.list_sources(course_id),
                    all_notes=notes,
                ),
                status_code=400,
            )
        url = f"/cursos/{course_id}/conhecimento/caderno/{result.note.id}"
        return _redirect(url, notice=_knowledge_notice(t("Nota criada."), result.report))

    @app.get("/cursos/{course_id}/conhecimento/caderno/{note_id}", response_class=HTMLResponse)
    def knowledge_note_page(request: Request, course_id: str, note_id: str):
        roadmap = s.storage.load_roadmap(course_id)
        note = s.knowledge.get_note(course_id, note_id)
        notes, _errors = s.knowledge.list_notes(course_id)
        return s.templates.TemplateResponse(
            request,
            "knowledge_note_form.html",
            s.ctx(
                request,
                roadmap=roadmap,
                note_id=note.id,
                form=_note_form_from_note(note),
                form_error=None,
                sources=s.knowledge.list_sources(course_id),
                all_notes=[item for item in notes if item.id != note.id],
                note=note,
            ),
        )

    @app.post("/cursos/{course_id}/conhecimento/caderno/{note_id}", response_class=HTMLResponse)
    def knowledge_note_update(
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
        roadmap = s.storage.load_roadmap(course_id)
        form = _note_form(
            title=title,
            kind=kind,
            tags=tags,
            related=related,
            sources=sources,
            body=body,
        )
        try:
            result = s.knowledge.update_note(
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
            notes, _errors = s.knowledge.list_notes(course_id)
            return s.templates.TemplateResponse(
                request,
                "knowledge_note_form.html",
                s.ctx(
                    request,
                    roadmap=roadmap,
                    note_id=note_id,
                    form=form,
                    form_error=str(exc),
                    sources=s.knowledge.list_sources(course_id),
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
            report = s.knowledge.delete_note(course_id, note_id)
        except (KnowledgeError, StorageError) as exc:
            return _redirect(f"{base}/{note_id}", error=str(exc))
        return _redirect(base, notice=_knowledge_notice(t("Nota removida."), report))

    @app.get("/cursos/{course_id}/conhecimento/busca", response_class=HTMLResponse)
    def knowledge_search_page(request: Request, course_id: str):
        roadmap = s.storage.load_roadmap(course_id)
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
            status = s.knowledge.index_status(course_id)
        except StorageError as exc:
            status_error = str(exc)
        result = None
        if q:
            result = s.knowledge.search(
                course_id,
                q,
                top_k=s.settings.knowledge_top_k,
                doc_kind=tipo or None,
                module_id=modulo or None,
            )
        consulta = None
        if consulta_id:
            try:
                consulta = s.knowledge.get_consulta(course_id, consulta_id)
            except (NotFoundError, InvalidIdentifierError):
                consulta = None
        try:
            recentes = s.knowledge.list_consultas(course_id, limit=5)
        except StorageError:
            recentes = []
        ref_map: dict[str, dict[str, Any]] = {}
        if consulta is not None:
            ref_map = {str(item.get("ref")): item for item in consulta.refs if isinstance(item, dict)}
        return s.templates.TemplateResponse(
            request,
            "knowledge_search.html",
            s.ctx(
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
        roadmap = s.storage.load_roadmap(course_id)
        question = " ".join(question.split())
        if tipo not in (DocKind.FONTE.value, DocKind.NOTA.value):
            tipo = ""
        if modulo and roadmap.module_meta(modulo) is None:
            modulo = ""
        return_url = _knowledge_search_url(course_id, question, tipo=tipo, modulo=modulo)
        if not question:
            return _redirect(return_url, error=t("Digite uma pergunta para consultar a base de conhecimento."))
        kctx = s.knowledge.context_for(
            course_id,
            question,
            top_k=s.settings.knowledge_top_k,
            max_chars=s.settings.knowledge_max_context_chars,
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
        result = s.tasks.create_and_run(TaskKind.ASK, payload, course_id=course_id, module_id=modulo or None)
        if result.applied and result.redirect_url:
            return _redirect(
                result.redirect_url, notice=t("Consulta respondida com a base de conhecimento.")
            )
        return _redirect(f"/tarefas/{result.task.id}")

    @app.post("/cursos/{course_id}/conhecimento/reindexar")
    def knowledge_reindex(course_id: str, full: str | None = Form(None)):
        base = f"/cursos/{course_id}/conhecimento"
        try:
            report = s.knowledge.reindex(course_id, full=bool(full))
        except StorageError as exc:
            return _redirect(base, error=str(exc))
        prefix = t("Reindexação completa:") if report.full else t("Reindexação incremental:")
        return _redirect(base, notice=_knowledge_notice(prefix, report))
