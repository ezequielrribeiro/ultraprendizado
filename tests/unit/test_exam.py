import random
from datetime import timedelta

import pytest

from tests.conftest import TODAY, exam_draft, make_course, skill_draft
from ultraprendizado.core.exam import ExamError, ExamService, objective_pool, select_questions
from ultraprendizado.core.models import (
    ItemType,
    ModuleMeta,
    Priority,
    StudyItem,
    StudyMode,
)
from ultraprendizado.core.study import StudyService

M1 = "01-fundamentos-e-arquitetura"
M2 = "02-seguranca"


@pytest.fixture
def exam_env(storage, clock):
    course_id = make_course(storage, clock, exam_draft(), mode="exam")
    study = StudyService(storage, now_fn=clock)
    service = ExamService(storage, study, now_fn=clock)
    return course_id, study, service


def item_lookup(storage, course_id):
    roadmap = storage.load_roadmap(course_id)
    lookup = {}
    for meta in roadmap.modules:
        for item in storage.load_items(course_id, meta.id):
            lookup[(meta.id, item.id)] = item
    return lookup


def test_select_questions_without_duplicates_respects_n_and_only_objective(exam_env, storage):
    course_id, _study, _service = exam_env
    roadmap = storage.load_roadmap(course_id)
    items = storage.load_all_items(course_id, roadmap)
    assert len(objective_pool(roadmap.modules, items)) == 8
    selected = select_questions(roadmap.modules, items, 5, random.Random(7))
    keys = [(meta.id, item.id) for meta, item in selected]
    assert len(keys) == 5 and len(set(keys)) == 5
    assert all(item.is_objective for _meta, item in selected)
    assert select_questions(roadmap.modules, items, 100, random.Random(7)).__len__() == 8


def test_weighted_sampling_favors_higher_priority_modules():
    modules = [
        ModuleMeta(id="01-a", title="A", priority=Priority.A),
        ModuleMeta(id="02-b", title="B", priority=Priority.B),
        ModuleMeta(id="03-c", title="C", priority=Priority.C),
    ]
    items = {
        meta.id: [
            StudyItem(
                id="q-001",
                type=ItemType.QUESTION,
                prompt=f"Pergunta {meta.id}",
                options=["A", "B"],
                correct_options=[0],
                answer_key="A",
            )
        ]
        for meta in modules
    }
    rng = random.Random(12345)
    counts = {"01-a": 0, "02-b": 0, "03-c": 0}
    for _ in range(900):
        chosen = select_questions(modules, items, 1, rng)
        counts[chosen[0][0].id] += 1
    assert counts["01-a"] > counts["02-b"] > counts["03-c"]
    assert counts["01-a"] > counts["03-c"] * 2


def test_start_defaults_and_clamping(exam_env, clock):
    course_id, _study, service = exam_env
    report = service.start(course_id, rng=random.Random(1))
    assert report.id == "2026-01-10-090000"
    assert report.status.value == "in_progress"
    assert len(report.questions) == 8 and report.duration_minutes == 16
    assert report.started_at == TODAY and report.finished_at is None and report.score is None
    assert storage_roundtrip(exam_env) == report.id

    custom = service.start(course_id, n=3, rng=random.Random(1), now=TODAY + timedelta(minutes=1))
    assert len(custom.questions) == 3 and custom.duration_minutes == 6
    assert custom.id == "2026-01-10-090100"

    clamped = service.start(
        course_id, n=999, duration_minutes=9999, rng=random.Random(1), now=TODAY + timedelta(minutes=2)
    )
    assert len(clamped.questions) == 8 and clamped.duration_minutes == 600
    tiny = service.start(course_id, n=0, duration_minutes=0, rng=random.Random(1), now=TODAY + timedelta(minutes=3))
    assert len(tiny.questions) == 1 and tiny.duration_minutes == 1


def storage_roundtrip(exam_env):
    course_id, _study, service = exam_env
    return service.get(course_id, "2026-01-10-090000").id


def test_start_rejects_skill_course_and_course_without_objective_questions(storage, clock):
    study = StudyService(storage, now_fn=clock)
    service = ExamService(storage, study, now_fn=clock)
    skill_course = make_course(storage, clock, skill_draft(), mode="skill")
    with pytest.raises(ExamError, match="modo exame"):
        service.start(skill_course)
    no_questions = make_course(storage, clock, skill_draft(), mode="exam", title="Sem Questões")
    with pytest.raises(ExamError, match="questões objetivas"):
        service.start(no_questions)
    assert service.pool_count(no_questions) == 0


def test_submit_score_srs_history_and_pending_classification(exam_env, storage, clock):
    course_id, study, service = exam_env
    report = service.start(course_id, n=4, rng=random.Random(5))
    lookup = item_lookup(storage, course_id)
    q = report.questions
    correct_1 = lookup[(q[0].module_id, q[0].item_id)]
    wrong_2 = lookup[(q[1].module_id, q[1].item_id)]
    correct_3 = lookup[(q[2].module_id, q[2].item_id)]
    wrong_index = next(i for i in range(len(wrong_2.options)) if i not in wrong_2.correct_options)
    answers = {
        (q[0].module_id, q[0].item_id): list(correct_1.correct_options),
        (q[1].module_id, q[1].item_id): [wrong_index],
        (q[2].module_id, q[2].item_id): list(correct_3.correct_options),
    }
    submitted_at = TODAY + timedelta(minutes=8)
    result = service.submit(course_id, report.id, answers, now=submitted_at)

    assert result.status.value == "finished" and result.finished_at == submitted_at
    assert result.time_exceeded is False
    assert result.score.model_dump() == {"total": 4, "answered": 3, "skipped": 1, "correct": 2, "pct": 50.0}
    assert sum(row.total for row in result.by_module) == 4
    assert sum(row.correct for row in result.by_module) == 2
    assert result.questions[0].correct is True and result.questions[0].answered is True
    assert result.questions[1].correct is False and result.questions[1].pending_classification is True
    assert result.questions[2].correct is True
    assert result.questions[3].answered is False and result.questions[3].pending_classification is False
    assert result.questions[3].selected == []

    # SRS atualizado apenas para respondidas
    item_correct = study.get_item(course_id, q[0].module_id, q[0].item_id)
    item_wrong = study.get_item(course_id, q[1].module_id, q[1].item_id)
    item_skipped = study.get_item(course_id, q[3].module_id, q[3].item_id)
    assert item_correct.srs.reps == 1 and item_correct.srs.interval_days == 1 and item_correct.srs.last_quality == 4
    assert item_wrong.srs.reps == 0 and item_wrong.srs.interval_days == 1 and item_wrong.srs.last_quality == 1
    assert item_skipped.attempts == 0 and item_skipped.srs.due_date is None
    assert item_wrong.last_error_type.value == "none"  # ainda não classificado
    assert storage.read_erros(course_id, q[1].module_id) is None

    events = [e for e in storage.read_history(course_id) if e["kind"] == "attempt"]
    assert len(events) == 3
    assert all(e["source"] == "simulado" and e["simulado_id"] == report.id for e in events)
    assert events[0]["error_type"] == "none" and events[1]["error_type"] is None and events[2]["correct"] is True
    assert result.questions[0].attempt_id == events[0]["attempt_id"]

    # reenviar não altera nada (idempotente)
    before = study.get_item(course_id, q[0].module_id, q[0].item_id).model_dump()
    again = service.submit(course_id, report.id, {})
    assert again.score.correct == 2
    assert len([e for e in storage.read_history(course_id) if e["kind"] == "attempt"]) == 3
    after = study.get_item(course_id, q[0].module_id, q[0].item_id).model_dump()
    assert after["srs"]["reps"] == before["srs"]["reps"] == 1
    assert after["attempts"] == before["attempts"] == 1

    # classificação em lote
    key = (q[1].module_id, q[1].item_id)
    classified = service.classify_errors(
        course_id, report.id, {key: "pegadinha"}, now=submitted_at + timedelta(minutes=1)
    )
    wrong_q = next(qq for qq in classified.questions if (qq.module_id, qq.item_id) == key)
    assert wrong_q.error_type.value == "pegadinha" and wrong_q.pending_classification is False
    item_wrong_after = study.get_item(course_id, q[1].module_id, q[1].item_id)
    assert item_wrong_after.last_error_type.value == "pegadinha"
    erros = storage.read_erros(course_id, q[1].module_id)
    assert f"{q[1].item_id} (pegadinha)" in erros
    kinds = [e["kind"] for e in storage.read_history(course_id)]
    assert kinds.count("error_classified") == 1
    # chamar de novo não duplica
    service.classify_errors(course_id, report.id, {key: "lacuna"})
    assert storage.read_erros(course_id, q[1].module_id).count(q[1].item_id) >= 1
    assert [e["kind"] for e in storage.read_history(course_id)].count("error_classified") == 1


def test_classify_defaults_to_gap_and_validates(exam_env, storage, clock):
    course_id, _study, service = exam_env
    report = service.start(course_id, n=1, rng=random.Random(2))
    question = report.questions[0]
    item = item_lookup(storage, course_id)[(question.module_id, question.item_id)]
    wrong_index = next(i for i in range(len(item.options)) if i not in item.correct_options)
    service.submit(course_id, report.id, {(question.module_id, question.item_id): [wrong_index]})
    with pytest.raises(ExamError):
        service.classify_errors(course_id, report.id, {(question.module_id, question.item_id): "none"})
    result = service.classify_errors(course_id, report.id, {})
    assert result.questions[0].error_type.value == "lacuna"
    assert "lacuna" in storage.read_erros(course_id, question.module_id)


def test_classify_before_submit_raises(exam_env):
    course_id, _study, service = exam_env
    report = service.start(course_id, n=1, rng=random.Random(2))
    with pytest.raises(ExamError, match="após entregar"):
        service.classify_errors(course_id, report.id, {})


def test_time_exceeded_flag(exam_env):
    course_id, _study, service = exam_env
    report = service.start(course_id, n=2, duration_minutes=1, rng=random.Random(3))
    late = service.submit(course_id, report.id, {}, now=TODAY + timedelta(seconds=120))
    assert late.time_exceeded is True and late.score.skipped == 2 and late.score.correct == 0 and late.score.pct == 0.0

    report2 = service.start(course_id, n=2, duration_minutes=1, rng=random.Random(3), now=TODAY + timedelta(minutes=10))
    on_time = service.submit(course_id, report2.id, {}, now=TODAY + timedelta(minutes=10, seconds=20))
    assert on_time.time_exceeded is False


def test_three_simulados_in_same_second_get_unique_ids(exam_env, clock):
    course_id, _study, service = exam_env
    ids = {service.start(course_id, n=1, rng=random.Random(1)).id for _ in range(3)}
    assert len(ids) == 3
    assert all(sid.startswith("2026-01-10-090000") for sid in ids)


def test_roundtrip_report_fields_and_aggregates(exam_env, storage, clock):
    course_id, _study, service = exam_env
    roadmap = storage.load_roadmap(course_id)
    assert isinstance(roadmap.mode, StudyMode)
    report = service.start(course_id, n=8, rng=random.Random(11))
    lookup = item_lookup(storage, course_id)
    answers = {
        (qq.module_id, qq.item_id): list(lookup[(qq.module_id, qq.item_id)].correct_options) for qq in report.questions
    }
    done = service.submit(course_id, report.id, answers)
    assert done.score.pct == 100.0 and done.score.correct == 8 and done.score.skipped == 0
    loaded = storage.load_simulado(course_id, report.id)
    assert loaded.model_dump() == done.model_dump()
    assert [r.id for r in storage.list_simulados(course_id)] == [report.id]


def test_classify_batch_validates_first_and_recovers_partial_writes(exam_env, storage, clock):
    course_id, study, service = exam_env
    report = service.start(course_id, n=2, rng=random.Random(2))
    lookup = item_lookup(storage, course_id)
    answers = {}
    for question in report.questions:
        item = lookup[(question.module_id, question.item_id)]
        wrong = next(i for i in range(len(item.options)) if i not in item.correct_options)
        answers[(question.module_id, question.item_id)] = [wrong]
    submitted = service.submit(course_id, report.id, answers)
    assert sum(1 for q in submitted.questions if q.pending_classification) == 2
    keys = [(q.module_id, q.item_id) for q in submitted.questions]

    with pytest.raises(ExamError):
        service.classify_errors(course_id, report.id, {keys[0]: "lacuna", keys[1]: "none"})
    kinds = [e["kind"] for e in storage.read_history(course_id)]
    assert kinds.count("error_classified") == 0
    assert all(q.pending_classification for q in service.get(course_id, report.id).questions)

    # classifica??o j? gravada (ex.: queda entre classify_error e salvar o relat?rio)
    first = service.get(course_id, report.id).questions[0]
    study.classify_error(
        course_id=course_id,
        module_id=first.module_id,
        item_id=first.item_id,
        attempt_id=first.attempt_id,
        error_type="pegadinha",
        ts=clock.now(),
    )
    result = service.classify_errors(course_id, report.id, {keys[0]: "lacuna", keys[1]: "atencao"})
    assert result.questions[0].error_type.value == "pegadinha"
    assert result.questions[1].error_type.value == "atencao"
    assert all(not q.pending_classification for q in result.questions)
    kinds = [e["kind"] for e in storage.read_history(course_id)]
    assert kinds.count("error_classified") == 2
