"""Exam mock routes."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse

from ...core.exam import ExamError
from ...core.models import (
    Roadmap,
    SimStatus,
    StudyMode,
)
from ...core.storage import (
    StorageError,
)
from ...core.study import StudyError, format_objective_answer
from ...i18n import (
    t,
)
from ..helpers import (
    _parse_int,
    _redirect,
)
from ..services import AppServices


def register_exam_routes(app: FastAPI, s: AppServices) -> None:
    # -- Simulados ----------------------------------------------------------

    @app.get("/simulado/{course_id}", response_class=HTMLResponse)
    def simulado_config(request: Request, course_id: str):
        roadmap = s.storage.load_roadmap(course_id)
        if roadmap.mode != StudyMode.EXAM:
            return s.error_page(
                request,
                t("Simulados estão disponíveis apenas para cursos do modo exame."),
                404,
                t("Não encontrado"),
            )
        pool = s.exam.pool_count(course_id)
        default_n = min(10, pool) if pool else 0
        default_duration = 2 * default_n if default_n else 20
        return s.templates.TemplateResponse(
            request,
            "simulado_config.html",
            s.ctx(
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
            report = s.exam.start(course_id, n=requested_n, duration_minutes=requested_duration)
        except ExamError as exc:
            return _redirect(f"/simulado/{course_id}", error=str(exc))
        return _redirect(f"/simulado/{course_id}/prova/{report.id}")

    def _simulado_question_views(roadmap: Roadmap, report: Any) -> list[dict[str, Any]]:
        items_by_module = s.storage.load_all_items(roadmap.id, roadmap)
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
        roadmap = s.storage.load_roadmap(course_id)
        report = s.storage.load_simulado(course_id, simulado_id)
        if report.status == SimStatus.FINISHED:
            return _redirect(
                f"/simulado/{course_id}/resultado/{simulado_id}",
                notice=t("Este simulado já foi entregue."),
            )
        views = _simulado_question_views(roadmap, report)
        elapsed = max(0.0, (s.study.now() - report.started_at).total_seconds())
        remaining = max(0, int(round(report.duration_minutes * 60 - elapsed)))
        return s.templates.TemplateResponse(
            request,
            "simulado_run.html",
            s.ctx(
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
            report = s.exam.submit(course_id, simulado_id, answers)
        except ExamError as exc:
            return _redirect(f"/simulado/{course_id}/prova/{simulado_id}", error=str(exc))
        pending = sum(1 for q in report.questions if q.pending_classification)
        notice = t("Simulado entregue!")
        if pending:
            notice += " " + t("Classifique os erros abaixo para alimentar o caderno de erros.")
        return _redirect(f"/simulado/{course_id}/resultado/{simulado_id}", notice=notice)

    @app.get("/simulado/{course_id}/resultado/{simulado_id}", response_class=HTMLResponse)
    def simulado_result(request: Request, course_id: str, simulado_id: str):
        roadmap = s.storage.load_roadmap(course_id)
        report = s.storage.load_simulado(course_id, simulado_id)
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
        return s.templates.TemplateResponse(
            request,
            "simulado_report.html",
            s.ctx(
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
            s.exam.classify_errors(course_id, simulado_id, mapping)
        except (ExamError, StudyError, StorageError) as exc:
            return _redirect(result_url, error=str(exc))
        return _redirect(result_url, notice=t("Classificações salvas no caderno de erros."))
