from datetime import datetime, timedelta

import pytest

from tests.conftest import TODAY, exam_draft, make_course, skill_draft
from ultraprendizado.core.models import CourseStatus, ErrorType, ItemType, StudyItem, StudyMode
from ultraprendizado.core.storage import NotFoundError, new_attempt_id
from ultraprendizado.core.study import StudyError, StudyService, format_objective_answer

M1 = "01-fundamentos-e-arquitetura"
M2 = "02-seguranca"


@pytest.fixture
def exam_course(storage, clock):
    return make_course(storage, clock, exam_draft(), mode="exam")


def attempt(study, cid, mid, item_id, *, quality=4, error_type=None, elapsed=None, ts=None, answer="resposta"):
    return study.apply_attempt(
        cid,
        mid,
        item_id,
        answer_text=answer,
        correct=quality >= 3,
        quality=quality,
        error_type=error_type,
        elapsed_seconds=elapsed,
        ts=ts,
    )


# ---------------------------------------------------------------------------
# Seleção de itens
# ---------------------------------------------------------------------------


def test_next_item_goes_due_first_then_unseen(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    assert study.get_next_item(exam_course, M1).id == "q-001"
    attempt(study, exam_course, M1, "q-001", quality=1)  # errou hoje, sem classificação (pendente)
    assert study.get_next_item(exam_course, M1).id == "q-002"
    attempt(study, exam_course, M1, "q-002", quality=4)
    assert study.get_next_item(exam_course, M1).id == "q-003"
    attempt(study, exam_course, M1, "q-003", quality=1, error_type=ErrorType.GAP)
    assert study.get_next_item(exam_course, M1).id == "q-004"
    attempt(study, exam_course, M1, "q-004", quality=4)
    # todos respondidos hoje: errados voltam amanhã, acertados também (1 dia) -> nada agora
    assert study.get_next_item(exam_course, M1) is None

    clock.advance(days=1)
    # amanhã os itens errados voltam a ser vencidos (reps == 0, due_date <= hoje)
    nxt = study.get_next_item(exam_course, M1)
    assert nxt.id == "q-001"
    attempt(study, exam_course, M1, "q-001", quality=4)

    clock.advance(days=1)
    # q-002/q-004 venceram no dia 11 (1 dia); q-003 (errado dia 10, vence dia 11) e q-001 (acertou dia 11, vence dia 12)
    due_ids = []
    for _ in range(4):
        item = study.get_next_item(exam_course, M1)
        if item is None:
            break
        due_ids.append(item.id)
        attempt(study, exam_course, M1, item.id, quality=1, error_type=ErrorType.ATTENTION)
    assert "q-002" in due_ids and "q-003" in due_ids and "q-004" in due_ids


def test_explicit_item_is_returned_even_when_not_scheduled(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    item = study.get_next_item(exam_course, M1, item_id="q-003")
    assert item.id == "q-003"
    attempt(study, exam_course, M1, "q-003", quality=4)
    # continua acessível explicitamente mesmo estando em dia
    assert study.get_next_item(exam_course, M1, item_id="q-003").id == "q-003"
    with pytest.raises(NotFoundError):
        study.get_next_item(exam_course, M1, item_id="q-999")
    with pytest.raises(NotFoundError):
        study.get_next_item(exam_course, "99-nao-existe")


def test_get_item_and_missing_ids(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    assert study.get_item(exam_course, M1, "q-002").id == "q-002"
    with pytest.raises(NotFoundError):
        study.get_item(exam_course, M1, "q-999")
    with pytest.raises(NotFoundError):
        study.get_item("curso-inexistente", M1, "q-001")


# ---------------------------------------------------------------------------
# Fila de vencidos e próximo bloco
# ---------------------------------------------------------------------------


def test_due_overview_orders_by_due_date_and_filters_archived(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    skill_course = make_course(storage, clock, skill_draft(), mode="skill", title="Skill Teste")
    # q-001 errado em 05/01 -> due 06/01 (4 dias de atraso), prioridade A
    attempt(study, exam_course, M1, "q-001", quality=4, ts=datetime(2026, 1, 5, 9, 0))
    # q-001 do módulo 2 acertado em 03/01 -> due 04/01 (6 dias), prioridade B
    attempt(study, exam_course, M2, "q-001", quality=4, ts=datetime(2026, 1, 3, 9, 0))
    # q-002 do módulo 1 acertado em 09/01 -> due 10/01 (hoje), prioridade A
    attempt(study, exam_course, M1, "q-002", quality=4, ts=datetime(2026, 1, 9, 9, 0))
    # curso skill: c-001 acertado em 09/01 -> due hoje
    attempt(study, skill_course, "01-fundamentos", "c-001", quality=4, ts=datetime(2026, 1, 9, 9, 0))

    due, total = study.due_overview(TODAY)
    assert total == 4
    assert [(d.course_id, d.module_id, d.item_id, d.overdue_days) for d in due] == [
        (exam_course, M2, "q-001", 6),
        (exam_course, M1, "q-001", 4),
        (exam_course, M1, "q-002", 0),
        (skill_course, "01-fundamentos", "c-001", 0),
    ]
    limited, total = study.due_overview(TODAY, limit=2)
    assert total == 4 and len(limited) == 2

    # arquivar o curso exam o remove da fila e dos próximos blocos
    with storage.lock(exam_course):
        roadmap = storage.load_roadmap(exam_course)
        storage.save_roadmap(roadmap.model_copy(update={"status": CourseStatus.ARCHIVED}))
    due, total = study.due_overview(TODAY)
    assert total == 1 and due[0].course_id == skill_course
    assert [b.course_id for b in study.next_blocks(TODAY)] == [skill_course]


def test_next_blocks_advances_when_module_is_done(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    blocks = study.next_blocks(TODAY)
    assert [(b.course_id, b.module_id, b.priority.value) for b in blocks] == [(exam_course, M1, "A")]
    for item_id in ("q-001", "q-002", "q-003", "q-004"):
        attempt(study, exam_course, M1, item_id, quality=4)
    blocks = study.next_blocks(TODAY)
    assert [(b.module_id, b.priority.value) for b in blocks] == [(M2, "B")]
    for item_id in ("q-001", "q-002", "q-003", "q-004"):
        attempt(study, exam_course, M2, item_id, quality=4)
    assert study.next_blocks(TODAY) == []


# ---------------------------------------------------------------------------
# Correção objetiva
# ---------------------------------------------------------------------------


def test_grade_objective_single_and_multiple_choice(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    item = study.get_item(exam_course, M1, "q-001")  # correta: índice 1
    assert study.grade_objective(item, [1]) is True
    assert study.grade_objective(item, [0]) is False
    with pytest.raises(StudyError):
        study.grade_objective(item, [])
    with pytest.raises(StudyError):
        study.grade_objective(item, [1, 1])
    with pytest.raises(StudyError):
        study.grade_objective(item, [99])

    multi = StudyItem(
        id="q-010",
        type=ItemType.QUESTION,
        prompt="Marque as pares",
        options=["A", "B", "C", "D"],
        correct_options=[0, 2],
        answer_key="A e C",
    )
    assert study.grade_objective(multi, [2, 0]) is True
    assert study.grade_objective(multi, [0]) is False
    assert study.grade_objective(multi, [0, 1, 2]) is False
    flashcard = StudyItem(id="fc-001", type=ItemType.FLASHCARD, prompt="P", answer_key="R")
    with pytest.raises(StudyError):
        study.grade_objective(flashcard, [0])


def test_format_objective_answer():
    item = StudyItem(
        id="q-001",
        type=ItemType.QUESTION,
        prompt="P",
        options=["Zero", "Um", "Dois"],
        correct_options=[1],
        answer_key="Um",
    )
    assert format_objective_answer(item, [1]) == "B) Um"
    assert format_objective_answer(item, [2, 0]) == "A) Zero; C) Dois"
    assert format_objective_answer(item, []) == "(sem resposta)"
    assert format_objective_answer(item, [99]) == "(sem resposta)"


# ---------------------------------------------------------------------------
# Aplicação de tentativas
# ---------------------------------------------------------------------------


def test_apply_attempt_updates_srs_history_and_average_time(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    first = attempt(study, exam_course, M1, "q-001", quality=4, elapsed=10.0, answer="B) Lambda")
    assert (
        first.correct is True
        and first.reps == 1
        and first.interval_days == 1
        and first.due_date == TODAY.date() + timedelta(days=1)
    )
    assert first.error_type is ErrorType.NONE

    clock.advance(days=1)
    second = attempt(study, exam_course, M1, "q-001", quality=4, elapsed=30.0, answer="B) Lambda")
    assert second.reps == 2 and second.interval_days == 6
    item = study.get_item(exam_course, M1, "q-001")
    assert item.attempts == 2
    assert item.avg_time_seconds == pytest.approx(20.0)
    assert item.srs.last_quality == 4 and item.srs.last_reviewed_at == clock.now()
    assert [e["kind"] for e in storage.read_history(exam_course)] == ["attempt", "attempt"]
    assert storage.read_erros(exam_course, M1) is None


def test_apply_attempt_without_elapsed_keeps_average(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    attempt(study, exam_course, M1, "q-001", quality=4, elapsed=12.0)
    attempt(study, exam_course, M1, "q-001", quality=1, elapsed=None, error_type=ErrorType.GAP)
    item = study.get_item(exam_course, M1, "q-001")
    assert item.attempts == 2
    assert item.avg_time_seconds == pytest.approx(12.0)
    assert item.srs.reps == 0 and item.srs.interval_days == 1
    assert item.last_error_type is ErrorType.GAP
    assert item.srs.due_date == TODAY.date() + timedelta(days=1)


def test_apply_attempt_validation_errors(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    with pytest.raises(StudyError):
        attempt(study, exam_course, M1, "q-001", quality=4, error_type=ErrorType.GAP)
    with pytest.raises(NotFoundError):
        attempt(study, exam_course, M1, "q-999", quality=4)
    with pytest.raises(StudyError):
        study.apply_attempt(exam_course, M1, "q-001", answer_text="x", correct=True, quality=1)
    with pytest.raises(StudyError):
        study.apply_attempt(exam_course, M1, "q-001", answer_text="x", correct=False, quality=4)
    with pytest.raises(StudyError):
        study.apply_attempt(exam_course, M1, "q-001", answer_text="x", correct=True, quality=4, source="outro")
    with pytest.raises(StudyError):
        study.apply_attempt(exam_course, M1, "q-001", answer_text="x", correct=True, quality=4, attempt_id="invalido")
    with pytest.raises(StudyError):
        attempt(study, exam_course, M1, "q-001", quality=7)


def test_apply_attempt_with_quality_below_three_and_none_error_does_not_persist_none_label(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    outcome = attempt(study, exam_course, M1, "q-001", quality=1, error_type=ErrorType.NONE)
    assert outcome.error_type is None
    item = study.get_item(exam_course, M1, "q-001")
    assert item.last_error_type is ErrorType.NONE


# ---------------------------------------------------------------------------
# Caderno de erros e classificação
# ---------------------------------------------------------------------------


def test_pending_classification_then_classify_appends_error_notebook(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    outcome = attempt(study, exam_course, M1, "q-001", quality=1, answer="A) EC2")
    assert outcome.error_type is None
    assert storage.read_erros(exam_course, M1) is None
    event = study.find_attempt(exam_course, outcome.attempt_id)
    assert event["error_type"] is None and event["correct"] is False

    classification = study.classify_error(
        course_id=exam_course,
        module_id=M1,
        item_id="q-001",
        attempt_id=outcome.attempt_id,
        error_type="pegadinha",
    )
    assert classification.error_type is ErrorType.TRAP
    item = study.get_item(exam_course, M1, "q-001")
    assert item.last_error_type is ErrorType.TRAP
    erros = storage.read_erros(exam_course, M1)
    assert erros.startswith("# Caderno de erros")
    assert "q-001 (pegadinha)" in erros
    assert "Enunciado:** Qual serviço da AWS executa código" in erros
    assert "Sua resposta:** A) EC2" in erros
    assert "Resposta esperada:** B) Lambda" in erros
    assert "Pegadinha / interpretação" in erros
    kinds = [e["kind"] for e in storage.read_history(exam_course)]
    assert kinds == ["attempt", "error_classified"]
    assert all(e["error_type"] == "pegadinha" for e in storage.read_history(exam_course)[1:])

    # idempotência/erro: já classificado
    with pytest.raises(StudyError, match="já foi classificada"):
        study.classify_error(
            course_id=exam_course, module_id=M1, item_id="q-001", attempt_id=outcome.attempt_id, error_type="lacuna"
        )
    assert storage.read_erros(exam_course, M1).count("## 2026-01-10") == 1


def test_failure_with_error_type_from_llm_or_self_assessment_goes_straight_to_notebook(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    outcome = attempt(study, exam_course, M1, "q-002", quality=1, error_type=ErrorType.ATTENTION, answer="B) EBS")
    assert outcome.error_type is ErrorType.ATTENTION
    erros = storage.read_erros(exam_course, M1)
    assert "q-002 (atencao)" in erros and "Falta de atenção" in erros
    assert study.find_attempt(exam_course, outcome.attempt_id)["error_type"] == "atencao"


def test_skill_mode_does_not_use_error_notebook(storage, clock):
    study = StudyService(storage, now_fn=clock)
    cid = make_course(storage, clock, skill_draft(), mode="skill")
    attempt(study, cid, "01-fundamentos", "f-001", quality=1, error_type=ErrorType.GAP, answer="minha explicação")
    assert storage.read_erros(cid, "01-fundamentos") is None
    event = storage.read_history(cid)[0]
    assert event["error_type"] == "lacuna"
    assert study.get_item(cid, "01-fundamentos", "f-001").last_error_type is ErrorType.GAP


def test_classify_errors_validation(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    wrong = attempt(study, exam_course, M1, "q-001", quality=1)
    correct = attempt(study, exam_course, M1, "q-002", quality=4)
    with pytest.raises(StudyError):
        study.classify_error(
            course_id=exam_course, module_id=M1, item_id="q-001", attempt_id=wrong.attempt_id, error_type="none"
        )
    with pytest.raises(StudyError):
        study.classify_error(
            course_id=exam_course, module_id=M1, item_id="q-001", attempt_id=wrong.attempt_id, error_type="inventado"
        )
    with pytest.raises(StudyError, match="acerto"):
        study.classify_error(
            course_id=exam_course, module_id=M1, item_id="q-002", attempt_id=correct.attempt_id, error_type="lacuna"
        )
    with pytest.raises(StudyError, match="não corresponde"):
        study.classify_error(
            course_id=exam_course, module_id=M1, item_id="q-002", attempt_id=wrong.attempt_id, error_type="lacuna"
        )
    with pytest.raises(NotFoundError):
        study.classify_error(
            course_id=exam_course, module_id=M1, item_id="q-001", attempt_id="f" * 32, error_type="lacuna"
        )
    with pytest.raises(StudyError):
        study.classify_error(
            course_id=exam_course, module_id=M1, item_id="q-001", attempt_id="curto", error_type="lacuna"
        )


def test_find_attempt_globally_and_stats_today(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    skill_course = make_course(storage, clock, skill_draft(), mode="skill", title="Skill Teste")
    a = attempt(study, exam_course, M1, "q-001", quality=1)
    study.classify_error(
        course_id=exam_course, module_id=M1, item_id="q-001", attempt_id=a.attempt_id, error_type="lacuna"
    )
    attempt(study, exam_course, M1, "q-002", quality=4)
    b = attempt(study, skill_course, "01-fundamentos", "c-001", quality=4)
    attempt(study, exam_course, M2, "q-001", quality=4, ts=datetime(2026, 1, 9, 9, 0))  # ontem

    assert study.find_attempt_globally(a.attempt_id) == (exam_course, study.find_attempt(exam_course, a.attempt_id))
    assert study.find_attempt_globally(b.attempt_id)[0] == skill_course
    assert study.find_attempt_globally("0" * 32) is None
    assert study.find_attempt_globally("invalido") is None

    stats = study.stats_today(TODAY)
    assert (stats.attempts, stats.correct, stats.errors_classified) == (3, 2, 1)
    stats_tomorrow = study.stats_today(TODAY + timedelta(days=1))
    assert (stats_tomorrow.attempts, stats_tomorrow.correct, stats_tomorrow.errors_classified) == (0, 0, 0)


def test_course_progress_helper_reads_guides_and_items(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    storage.write_guide(exam_course, M1, "# Guia")
    progress = study.course_progress(storage.load_roadmap(exam_course))
    assert isinstance(progress.mode, StudyMode)
    assert [m.has_guide for m in progress.modules] == [True, False]
    assert progress.items_total == 8 and progress.due_count == 0


def test_apply_attempt_is_idempotent_for_same_attempt_id(storage, clock, exam_course):
    study = StudyService(storage, now_fn=clock)
    aid = new_attempt_id()
    first = study.apply_attempt(
        exam_course, M1, "q-001", answer_text="B", correct=True, quality=4, attempt_id=aid
    )
    second = study.apply_attempt(
        exam_course, M1, "q-001", answer_text="B", correct=True, quality=4, attempt_id=aid
    )
    assert first.attempt_id == second.attempt_id == aid
    assert second.reps == first.reps and second.due_date == first.due_date
    item = study.get_item(exam_course, M1, "q-001")
    assert item.attempts == 1
    events = [e for e in storage.read_history(exam_course) if e["kind"] == "attempt"]
    assert len(events) == 1

    other_item = study.get_item(exam_course, M1, "q-002")
    assert other_item.attempts == 0
    with pytest.raises(StudyError):
        study.apply_attempt(
            exam_course, M1, "q-002", answer_text="x", correct=True, quality=4, attempt_id=aid
        )
