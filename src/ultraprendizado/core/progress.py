"""Métricas derivadas (nunca persistidas) de itens, módulos e cursos."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .models import ModuleMeta, ModuleStatus, Priority, Roadmap, StudyItem, StudyMode

MASTERY_FULL_INTERVAL_DAYS = 21
PRIORITY_WEIGHT: dict[Priority, int] = {Priority.A: 3, Priority.B: 2, Priority.C: 1}


@dataclass
class ModuleProgress:
    module_id: str
    title: str
    priority: Priority
    status: ModuleStatus
    mastery: float
    coverage: float
    items_total: int
    items_attempted: int
    items_done: int
    due_count: int
    has_guide: bool = False


@dataclass
class CourseProgress:
    course_id: str
    title: str
    mode: StudyMode
    mastery: float
    coverage: float
    readiness: float
    readiness_label: str
    due_count: int
    items_total: int
    modules: list[ModuleProgress] = field(default_factory=list)


def is_due(item: StudyItem, today: date) -> bool:
    """Item já tentado (inclusive lapsos, ``reps == 0``) com vencimento até hoje."""
    if item.srs.due_date is None:
        return False
    if item.attempts == 0 and item.srs.reps == 0:
        return False
    return item.srs.due_date <= today


def is_unseen(item: StudyItem) -> bool:
    return item.attempts == 0


def item_mastery(item: StudyItem) -> float:
    if item.srs.reps == 0:
        return 0.0
    return min(1.0, item.srs.interval_days / MASTERY_FULL_INTERVAL_DAYS)


def module_progress(
    meta: ModuleMeta, items: list[StudyItem], today: date, *, has_guide: bool = False
) -> ModuleProgress:
    total = len(items)
    attempted = sum(1 for item in items if item.attempts > 0)
    done = sum(1 for item in items if item.srs.reps >= 1)
    mastery = sum(item_mastery(item) for item in items) / total if total else 0.0
    coverage = attempted / total if total else 0.0
    if attempted == 0:
        status = ModuleStatus.TODO
    elif done == total:
        status = ModuleStatus.DONE
    else:
        status = ModuleStatus.IN_PROGRESS
    return ModuleProgress(
        module_id=meta.id,
        title=meta.title,
        priority=meta.priority,
        status=status,
        mastery=mastery,
        coverage=coverage,
        items_total=total,
        items_attempted=attempted,
        items_done=done,
        due_count=sum(1 for item in items if is_due(item, today)),
        has_guide=has_guide,
    )


def course_progress(
    roadmap: Roadmap,
    items_by_module: dict[str, list[StudyItem]],
    today: date,
    guides: set[str] | None = None,
) -> CourseProgress:
    guides = guides or set()
    modules: list[ModuleProgress] = []
    for meta in roadmap.modules:
        prog = module_progress(meta, items_by_module.get(meta.id, []), today, has_guide=meta.id in guides)
        modules.append(prog)

    all_items = [item for items in items_by_module.values() for item in items]
    total = len(all_items)
    mastery = sum(item_mastery(item) for item in all_items) / total if total else 0.0
    coverage = (sum(1 for item in all_items if item.attempts > 0) / total) if total else 0.0

    if roadmap.mode == StudyMode.EXAM:
        weight_sum = sum(PRIORITY_WEIGHT[m.priority] for m in modules)
        readiness = sum(PRIORITY_WEIGHT[m.priority] * m.mastery for m in modules) / weight_sum if weight_sum else 0.0
        readiness_label = "Prontidão estimada"
    else:
        readiness = mastery
        readiness_label = "Domínio médio"

    return CourseProgress(
        course_id=roadmap.id,
        title=roadmap.title,
        mode=roadmap.mode,
        mastery=mastery,
        coverage=coverage,
        readiness=readiness,
        readiness_label=readiness_label,
        due_count=sum(m.due_count for m in modules),
        items_total=total,
        modules=modules,
    )
