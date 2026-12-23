"""Simulados cronometrados do modo exam (questões objetivas, correção local)."""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import datetime

from .models import (
    CLASSIFIABLE_ERRORS,
    ErrorType,
    ItemType,
    ModuleMeta,
    ModuleScore,
    SimQuestion,
    SimScore,
    SimStatus,
    SimuladoReport,
    StudyItem,
    StudyMode,
)
from .progress import PRIORITY_WEIGHT
from .storage import NotFoundError, Storage
from .study import StudyError, StudyService, default_now, format_objective_answer


class ExamError(Exception):
    """Regra de negócio violada em simulados."""


def objective_pool(
    roadmap: list[ModuleMeta], items_by_module: dict[str, list[StudyItem]]
) -> list[tuple[ModuleMeta, StudyItem]]:
    pool: list[tuple[ModuleMeta, StudyItem]] = []
    for meta in roadmap:
        for item in items_by_module.get(meta.id, []):
            if item.type == ItemType.QUESTION and item.is_objective:
                pool.append((meta, item))
    return pool


def select_questions(
    modules: list[ModuleMeta],
    items_by_module: dict[str, list[StudyItem]],
    n: int,
    rng: random.Random,
) -> list[tuple[ModuleMeta, StudyItem]]:
    """Sorteio ponderado sem reposição (peso por prioridade do módulo: A=3, B=2, C=1)."""
    pool: list[tuple[float, ModuleMeta, StudyItem]] = [
        (float(PRIORITY_WEIGHT[meta.priority]), meta, item) for meta, item in objective_pool(modules, items_by_module)
    ]
    selected: list[tuple[ModuleMeta, StudyItem]] = []
    while pool and len(selected) < n:
        total = sum(entry[0] for entry in pool)
        threshold = rng.uniform(0, total)
        acc = 0.0
        chosen_index = len(pool) - 1
        for index, (weight, _meta, _item) in enumerate(pool):
            acc += weight
            if threshold <= acc:
                chosen_index = index
                break
        _weight, meta, item = pool.pop(chosen_index)
        selected.append((meta, item))
    rng.shuffle(selected)
    return selected


class ExamService:
    def __init__(self, storage: Storage, study: StudyService, now_fn: Callable[[], datetime] | None = None):
        self.storage = storage
        self.study = study
        self._now_fn = now_fn or study._now_fn or default_now

    def now(self) -> datetime:
        return self._now_fn()

    def pool_count(self, course_id: str) -> int:
        roadmap = self.storage.load_roadmap(course_id)
        items = self.storage.load_all_items(course_id, roadmap)
        return len(objective_pool(roadmap.modules, items))

    def start(
        self,
        course_id: str,
        *,
        n: int | None = None,
        duration_minutes: int | None = None,
        rng: random.Random | None = None,
        now: datetime | None = None,
    ) -> SimuladoReport:
        now = now or self.now()
        rng = rng or random.Random()
        with self.storage.lock(course_id):
            roadmap = self.storage.load_roadmap(course_id)
            if roadmap.mode != StudyMode.EXAM:
                raise ExamError("simulado está disponível apenas para cursos do modo exame")
            items_by_module = self.storage.load_all_items(course_id, roadmap)
            pool_size = len(objective_pool(roadmap.modules, items_by_module))
            if pool_size == 0:
                raise ExamError("o curso ainda não tem questões objetivas para montar um simulado")
            if n is None:
                n = min(10, pool_size)
            n = max(1, min(int(n), pool_size))
            if duration_minutes is None:
                duration_minutes = 2 * n
            duration_minutes = max(1, min(int(duration_minutes), 600))
            selected = select_questions(roadmap.modules, items_by_module, n, rng)
            report = SimuladoReport(
                id=self.storage.new_simulado_id(course_id, now),
                course_id=course_id,
                started_at=now,
                duration_minutes=duration_minutes,
                questions=[SimQuestion(module_id=meta.id, item_id=item.id) for meta, item in selected],
            )
            self.storage.save_simulado(report)
            return report

    def submit(
        self,
        course_id: str,
        simulado_id: str,
        answers: dict[tuple[str, str], list[int]],
        *,
        now: datetime | None = None,
    ) -> SimuladoReport:
        now = now or self.now()
        with self.storage.lock(course_id):
            report = self.storage.load_simulado(course_id, simulado_id)
            if report.status == SimStatus.FINISHED:
                return report
            roadmap = self.storage.load_roadmap(course_id)
            items_by_module = self.storage.load_all_items(course_id, roadmap)
            elapsed = max(0.0, (now - report.started_at).total_seconds())
            report.time_exceeded = elapsed > report.duration_minutes * 60 + 30
            report.finished_at = now

            for question in report.questions:
                items = items_by_module.get(question.module_id, [])
                item = next((candidate for candidate in items if candidate.id == question.item_id), None)
                if item is None:
                    question.selected = []
                    question.answered = False
                    question.correct = False
                    continue
                raw_selected = answers.get((question.module_id, question.item_id), [])
                selected = sorted(
                    {idx for idx in raw_selected if isinstance(idx, int) and 0 <= idx < len(item.options)}
                )
                question.selected = selected
                question.answered = bool(selected)
                question.correct = bool(selected) and set(selected) == set(item.correct_options)
                if not question.answered:
                    continue
                correct = bool(question.correct)
                outcome = self.study.apply_attempt(
                    course_id,
                    question.module_id,
                    question.item_id,
                    answer_text=format_objective_answer(item, selected),
                    correct=correct,
                    quality=4 if correct else 1,
                    error_type=ErrorType.NONE if correct else None,
                    feedback=None,
                    elapsed_seconds=None,
                    source="simulado",
                    simulado_id=report.id,
                    ts=now,
                )
                question.attempt_id = outcome.attempt_id

            total = len(report.questions)
            answered = sum(1 for q in report.questions if q.answered)
            correct_count = sum(1 for q in report.questions if q.correct)
            report.score = SimScore(
                total=total,
                answered=answered,
                skipped=total - answered,
                correct=correct_count,
                pct=round(100.0 * correct_count / total, 1) if total else 0.0,
            )
            by_module: list[ModuleScore] = []
            for meta in roadmap.modules:
                module_questions = [q for q in report.questions if q.module_id == meta.id]
                if not module_questions:
                    continue
                by_module.append(
                    ModuleScore(
                        module_id=meta.id,
                        total=len(module_questions),
                        answered=sum(1 for q in module_questions if q.answered),
                        correct=sum(1 for q in module_questions if q.correct),
                    )
                )
            report.by_module = by_module
            report.status = SimStatus.FINISHED
            self.storage.save_simulado(report)
            return report

    def classify_errors(
        self,
        course_id: str,
        simulado_id: str,
        mapping: dict[tuple[str, str], ErrorType | str],
        *,
        now: datetime | None = None,
    ) -> SimuladoReport:
        now = now or self.now()
        with self.storage.lock(course_id):
            report = self.storage.load_simulado(course_id, simulado_id)
            if report.status != SimStatus.FINISHED:
                raise ExamError("classifique os erros somente após entregar o simulado")
            pending = [question for question in report.questions if question.pending_classification]
            if not pending:
                return report
            roadmap = self.storage.load_roadmap(course_id)
            items_by_module = self.storage.load_all_items(course_id, roadmap)
            planned: list[tuple[SimQuestion, ErrorType, bool]] = []
            for question in pending:
                key = (question.module_id, question.item_id)
                raw = mapping.get(key, ErrorType.GAP)
                try:
                    error = ErrorType(raw)
                except ValueError as exc:
                    raise ExamError(f"tipo de erro inválido: {raw!r}") from exc
                if error not in CLASSIFIABLE_ERRORS:
                    raise ExamError("escolha entre lacuna, pegadinha ou atencao")
                if question.attempt_id is None:
                    raise ExamError("tentativa do simulado sem identificador; reabra o relatório")
                items = items_by_module.get(question.module_id, [])
                if not any(item.id == question.item_id for item in items):
                    raise ExamError(f"item da questão não existe mais: {question.item_id}")
                already = self.study.classification_for(course_id, question.attempt_id)
                if already is not None:
                    planned.append((question, ErrorType(already), True))
                else:
                    planned.append((question, error, False))
            for question, error, already in planned:
                if not already:
                    try:
                        self.study.classify_error(
                            course_id=course_id,
                            module_id=question.module_id,
                            item_id=question.item_id,
                            attempt_id=question.attempt_id,
                            error_type=error,
                            ts=now,
                        )
                    except StudyError as exc:
                        raise ExamError(str(exc)) from exc
                question.error_type = error
                self.storage.save_simulado(report)
            return report

    def get(self, course_id: str, simulado_id: str) -> SimuladoReport:
        try:
            return self.storage.load_simulado(course_id, simulado_id)
        except NotFoundError:
            raise
