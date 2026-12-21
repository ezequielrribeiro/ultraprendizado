from datetime import date, datetime, timedelta

import pytest

from ultraprendizado.core.models import (
    ItemType,
    ModuleMeta,
    ModuleStatus,
    Priority,
    Roadmap,
    SRSState,
    StudyItem,
    StudyMode,
)
from ultraprendizado.core.progress import (
    course_progress,
    is_due,
    item_mastery,
    module_progress,
)

TODAY = date(2026, 1, 10)


def make_item(item_id="q-001", **overrides) -> StudyItem:
    data = {
        "id": item_id,
        "type": ItemType.FLASHCARD,
        "prompt": "Pergunta?",
        "answer_key": "Resposta.",
    }
    data.update(overrides)
    return StudyItem(**data)


def meta(module_id="01-mod", priority=Priority.A) -> ModuleMeta:
    return ModuleMeta(id=module_id, title="Módulo", priority=priority)


def test_is_due_only_for_reviewed_items_due_until_today():
    assert not is_due(make_item(), TODAY)
    assert not is_due(
        make_item(srs=SRSState(reps=1, interval_days=3, due_date=TODAY + timedelta(days=1)), attempts=1), TODAY
    )
    assert is_due(make_item(srs=SRSState(reps=1, interval_days=1, due_date=TODAY), attempts=1), TODAY)
    assert is_due(
        make_item(srs=SRSState(reps=2, interval_days=6, due_date=TODAY - timedelta(days=2)), attempts=2), TODAY
    )
    # failed today: reps = 0, due tomorrow -> not due; tomorrow it becomes due again
    assert not is_due(
        make_item(srs=SRSState(reps=0, interval_days=1, due_date=TODAY + timedelta(days=1)), attempts=1), TODAY
    )
    assert is_due(make_item(srs=SRSState(reps=0, interval_days=1, due_date=TODAY), attempts=1), TODAY)
    # never attempted items are "new", not "due", even if a hand-edited file has a due_date
    assert not is_due(make_item(srs=SRSState(reps=0, interval_days=1, due_date=TODAY), attempts=0), TODAY)


def test_item_mastery_is_derived_from_interval():
    assert item_mastery(make_item()) == 0.0
    assert item_mastery(make_item(srs=SRSState(reps=0, interval_days=1, due_date=TODAY))) == 0.0
    assert item_mastery(make_item(srs=SRSState(reps=2, interval_days=6, due_date=TODAY))) == pytest.approx(6 / 21)
    assert item_mastery(make_item(srs=SRSState(reps=5, interval_days=60, due_date=TODAY))) == 1.0


def test_module_status_todo_in_progress_done():
    items = [make_item(), make_item("q-002")]
    assert module_progress(meta(), items, TODAY).status == ModuleStatus.TODO

    items[0] = items[0].model_copy(
        update={"attempts": 1, "srs": SRSState(reps=1, interval_days=1, due_date=TODAY + timedelta(days=1))}
    )
    prog = module_progress(meta(), items, TODAY)
    assert prog.status == ModuleStatus.IN_PROGRESS
    assert prog.coverage == 0.5 and prog.items_attempted == 1 and prog.items_done == 1

    items[1] = items[1].model_copy(
        update={"attempts": 1, "srs": SRSState(reps=1, interval_days=1, due_date=TODAY + timedelta(days=1))}
    )
    prog = module_progress(meta(), items, TODAY)
    assert prog.status == ModuleStatus.DONE
    assert prog.coverage == 1.0 and prog.items_done == 2


def test_module_with_attempted_but_failed_items_is_not_done():
    failed = make_item(srs=SRSState(reps=0, interval_days=1, due_date=TODAY + timedelta(days=1)), attempts=1)
    prog = module_progress(meta(), [failed], TODAY)
    assert prog.status == ModuleStatus.IN_PROGRESS
    assert prog.mastery == 0.0
    assert prog.due_count == 0


def test_module_due_count_and_guide_flag():
    due_item = make_item(srs=SRSState(reps=1, interval_days=1, due_date=TODAY - timedelta(days=3)), attempts=1)
    future_item = make_item(
        "q-002", srs=SRSState(reps=2, interval_days=6, due_date=TODAY + timedelta(days=2)), attempts=2
    )
    prog = module_progress(meta(), [due_item, future_item], TODAY, has_guide=True)
    assert prog.due_count == 1
    assert prog.has_guide is True


def test_empty_module_metrics_are_safe():
    prog = module_progress(meta(), [], TODAY)
    assert prog.status == ModuleStatus.TODO
    assert prog.mastery == 0.0 and prog.coverage == 0.0 and prog.due_count == 0


def make_roadmap(mode=StudyMode.EXAM, modules=None) -> Roadmap:
    modules = modules or [meta("01-a", Priority.A), meta("02-b", Priority.B), meta("03-c", Priority.C)]
    return Roadmap(id="curso-teste", title="Curso", mode=mode, created_at=datetime(2026, 1, 1, 9, 0), modules=modules)


def test_exam_readiness_is_weighted_by_priority():
    roadmap = make_roadmap()
    mastered = {"attempts": 5, "srs": SRSState(reps=5, interval_days=60, due_date=TODAY + timedelta(days=50))}
    items = {
        "01-a": [make_item(**mastered)],
        "02-b": [make_item()],
        "03-c": [make_item()],
    }
    progress = course_progress(roadmap, items, TODAY)
    # (3*1.0 + 2*0 + 1*0) / (3+2+1) = 0.5
    assert progress.readiness == pytest.approx(0.5)
    assert progress.readiness_label == "Prontidão estimada"
    assert progress.mastery == pytest.approx(1 / 3)
    assert progress.coverage == pytest.approx(1 / 3)


def test_skill_readiness_is_plain_mean_mastery():
    roadmap = make_roadmap(StudyMode.SKILL, [meta("01-a", Priority.A), meta("02-b", Priority.B)])
    mastered = {"attempts": 2, "srs": SRSState(reps=3, interval_days=60, due_date=TODAY + timedelta(days=50))}
    items = {"01-a": [make_item(**mastered)], "02-b": [make_item()]}
    progress = course_progress(roadmap, items, TODAY)
    assert progress.readiness == pytest.approx(0.5)
    assert progress.readiness_label == "Domínio médio"


def test_guides_are_flagged_per_module():
    roadmap = make_roadmap()
    items = {m.id: [make_item()] for m in roadmap.modules}
    progress = course_progress(roadmap, items, TODAY, guides={"02-b"})
    assert [m.has_guide for m in progress.modules] == [False, True, False]
