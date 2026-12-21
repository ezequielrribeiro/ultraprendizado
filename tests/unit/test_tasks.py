import json
from datetime import timedelta

import pytest

from tests.conftest import FakeProvider, exam_draft, make_course, skill_draft
from ultraprendizado.core.ingest import build_evaluation_payload, build_guide_payload
from ultraprendizado.core.models import ErrorType, GuideDraft, TaskKind
from ultraprendizado.core.storage import NotFoundError, new_attempt_id
from ultraprendizado.core.study import StudyService
from ultraprendizado.llm.base import ProviderError
from ultraprendizado.llm.parsing import ResponseFormatError
from ultraprendizado.llm.prompts import evaluation_prompt
from ultraprendizado.llm.tasks import TaskService, TaskValidationError

M1 = "01-fundamentos-e-arquitetura"


def make_service(storage, clock, provider=None, provider_error=None, ttl_days=7):
    study = StudyService(storage, now_fn=clock)
    return TaskService(storage, study, provider, provider_error, now_fn=clock, ttl_days=ttl_days), study


def draft_payload(**overrides):
    payload = {
        "mode": "exam",
        "title": "Curso API",
        "objective": "Passar",
        "level": "intermediario",
        "daily_minutes": 30,
        "target_date": None,
        "material_text": None,
        "material_truncated": False,
    }
    payload.update(overrides)
    return payload


def test_manual_course_draft_creates_task_and_applies_on_submit(storage, clock):
    service, _study = make_service(storage, clock, provider=None, provider_error="IA não configurada: teste.")
    result = service.create_and_run(TaskKind.COURSE_DRAFT, draft_payload())
    assert result.applied is False and result.task is not None
    task = result.task
    assert task.source == "manual" and task.error == "IA não configurada: teste."
    assert "MODO EXAM" in task.prompt and "Curso API" in task.prompt
    assert storage.load_task(task.id).id == task.id

    with pytest.raises(ResponseFormatError):
        service.submit_manual(task.id, "isto não é json")
    assert storage.load_task(task.id).id == task.id  # tarefa permanece

    url = service.submit_manual(task.id, "```json\n" + json.dumps(exam_draft()) + "\n```")
    assert url == "/cursos/curso-api"
    assert storage.load_roadmap("curso-api").title == "Curso API"
    assert storage.list_tasks() == []
    with pytest.raises(NotFoundError):
        storage.load_task(task.id)


def test_provider_success_runs_inline_without_creating_task(storage, clock):
    provider = FakeProvider([json.dumps(skill_draft())])
    service, _study = make_service(storage, clock, provider=provider)
    result = service.create_and_run(TaskKind.COURSE_DRAFT, draft_payload(mode="skill", title="Skill API"))
    assert result.applied is True and result.task is None
    assert result.redirect_url == "/cursos/skill-api"
    assert storage.load_roadmap("skill-api").mode.value == "skill"
    assert storage.list_tasks() == []
    assert len(provider.prompts) == 1 and "MODO SKILL" in provider.prompts[0]


def test_provider_failure_falls_back_to_manual_task_with_same_payload(storage, clock):
    provider = FakeProvider([ProviderError("Gemini recusou a autenticação (HTTP 401)")])
    service, _study = make_service(storage, clock, provider=provider)
    result = service.create_and_run(TaskKind.COURSE_DRAFT, draft_payload())
    assert result.applied is False and result.task is not None
    assert result.task.source == "api"
    assert "Gemini recusou a autenticação" in result.task.error
    assert storage.list_tasks()[0].id == result.task.id
    url = service.submit_manual(result.task.id, json.dumps(exam_draft()))
    assert url == "/cursos/curso-api"


def test_provider_invalid_json_keeps_draft_response_for_editing(storage, clock):
    provider = FakeProvider(["Desculpe, não consigo gerar JSON agora."])
    service, _study = make_service(storage, clock, provider=provider)
    result = service.create_and_run(TaskKind.COURSE_DRAFT, draft_payload())
    assert result.applied is False
    task = storage.load_task(result.task.id)
    assert task.source == "api" and "não foi aceito" in task.error
    assert task.draft_response == "Desculpe, não consigo gerar JSON agora."
    assert storage.list_course_ids() == []
    url = service.submit_manual(task.id, json.dumps(exam_draft()))
    assert url == "/cursos/curso-api"


def test_provider_response_that_cannot_be_applied_falls_back_to_task(storage, clock):
    provider = FakeProvider([json.dumps(skill_draft())])
    service, _study = make_service(storage, clock, provider=provider)
    result = service.create_and_run(TaskKind.COURSE_DRAFT, draft_payload(mode="modo-invalido"))
    assert result.applied is False
    task = storage.load_task(result.task.id)
    assert "não foi possível aplicar" in task.error
    assert task.draft_response is not None
    assert storage.list_course_ids() == []


def test_guide_task_inline_and_manual(storage, clock):
    course_id = make_course(storage, clock, exam_draft(), mode="exam")
    roadmap = storage.load_roadmap(course_id)
    meta = roadmap.module_meta(M1)
    payload = build_guide_payload(roadmap, meta, storage.read_blueprint(course_id), storage.load_items(course_id, M1))
    payload.update({"course_id": course_id, "module_id": M1})
    assert payload["course_id"] == course_id and len(payload["items"]) == 4

    provider = FakeProvider([json.dumps({"guide_markdown": "# Guia API\n\nEssencial."})])
    service, _study = make_service(storage, clock, provider=provider)
    result = service.create_and_run(TaskKind.GUIDE, payload, course_id=course_id, module_id=M1)
    assert result.applied is True and result.redirect_url == f"/cursos/{course_id}/modulos/{M1}"
    assert "Guia API" in storage.read_guide(course_id, M1)

    service.provider = None
    result = service.create_and_run(TaskKind.GUIDE, payload, course_id=course_id, module_id=M1)
    assert result.applied is False and "guide_markdown" in result.task.prompt
    url = service.submit_manual(result.task.id, json.dumps({"guide_markdown": "## Guia Manual"}))
    assert url == f"/cursos/{course_id}/modulos/{M1}"
    assert "Guia Manual" in storage.read_guide(course_id, M1)


def test_guide_apply_fails_when_course_or_module_does_not_exist(storage, clock):
    service, _study = make_service(storage, clock, provider=None)
    payload = {"course_id": "curso-que-nao-existe", "module_id": M1}
    result = service.create_and_run(TaskKind.GUIDE, payload)
    with pytest.raises(NotFoundError):
        service.submit_manual(result.task.id, json.dumps({"guide_markdown": "# Guia"}))
    assert storage.load_task(result.task.id).id == result.task.id  # tarefa permanece

    course_id = make_course(storage, clock, exam_draft(), mode="exam")
    missing_module = {"course_id": course_id, "module_id": "99-nao-existe"}
    with pytest.raises(TaskValidationError, match="não existe mais"):
        service._apply(TaskKind.GUIDE, missing_module, GuideDraft(guide_markdown="# G"))


def evaluation_payload(study, course_id, module_id, item_id, answer="minha resposta", elapsed=12.0):
    item = study.get_item(course_id, module_id, item_id)
    return build_evaluation_payload(
        mode=study.load_roadmap(course_id).mode,
        item=item,
        student_answer=answer,
        course_id=course_id,
        module_id=module_id,
        attempt_id=new_attempt_id(),
        elapsed_seconds=elapsed,
    )


def test_manual_evaluation_applies_attempt_with_feedback(storage, clock):
    course_id = make_course(storage, clock, exam_draft(), mode="exam")
    service, study = make_service(storage, clock, provider=None)
    payload = evaluation_payload(study, course_id, M1, "q-001", answer="Porque sim")
    assert "RUBRICA DE QUALIDADE" in evaluation_prompt(payload)
    result = service.create_and_run(TaskKind.EVALUATION, payload, course_id=course_id, module_id=M1)
    assert result.applied is False

    with pytest.raises(ResponseFormatError):
        service.submit_manual(result.task.id, json.dumps({"quality": 4, "error_type": "lacuna"}))
    assert storage.list_tasks() != []

    evaluation = {
        "quality": 1,
        "error_type": "pegadinha",
        "feedback_markdown": "Você confundiu X com Y.",
        "gaps": ["X"],
    }
    url = service.submit_manual(result.task.id, json.dumps(evaluation))
    assert url == f"/tentativas/{payload['attempt_id']}"
    item = study.get_item(course_id, M1, "q-001")
    assert item.attempts == 1 and item.srs.reps == 0 and item.srs.due_date == clock.now().date() + timedelta(days=1)
    assert item.last_error_type is ErrorType.TRAP
    assert item.avg_time_seconds == pytest.approx(12.0)
    erros = storage.read_erros(course_id, M1)
    assert "Feedback:** Você confundiu X com Y." in erros and "(pegadinha)" in erros
    event = study.find_attempt(course_id, payload["attempt_id"])
    assert event["answer"] == "Porque sim" and event["feedback"] == "Você confundiu X com Y."
    assert event["error_type"] == "pegadinha" and event["quality"] == 1
    assert storage.list_tasks() == []


def test_inline_evaluation_success(storage, clock):
    course_id = make_course(storage, clock, skill_draft(), mode="skill", title="Skill Eval")
    provider = FakeProvider(
        [json.dumps({"quality": 5, "error_type": "none", "feedback_markdown": "Excelente!", "gaps": []})]
    )
    service, study = make_service(storage, clock, provider=provider)
    payload = evaluation_payload(study, course_id, "01-fundamentos", "f-001", answer="Listas mudam, tuplas não.")
    result = service.create_and_run(TaskKind.EVALUATION, payload, course_id=course_id, module_id="01-fundamentos")
    assert result.applied is True and result.redirect_url == f"/tentativas/{payload['attempt_id']}"
    item = study.get_item(course_id, "01-fundamentos", "f-001")
    assert item.srs.reps == 1 and item.srs.interval_days == 1 and item.srs.ease_factor == 2.6
    event = study.find_attempt(course_id, payload["attempt_id"])
    assert event["correct"] is True and event["feedback"] == "Excelente!" and event["quality"] == 5
    assert storage.list_tasks() == []


def test_discard_removes_task_and_returns_contextual_url(storage, clock):
    course_id = make_course(storage, clock, exam_draft(), mode="exam")
    service, study = make_service(storage, clock, provider=None)
    draft_task = service.create_and_run(TaskKind.COURSE_DRAFT, draft_payload()).task
    assert service.discard(draft_task.id) == "/novo"
    guide_payload = {"course_id": course_id, "module_id": M1}
    guide_task = service.create_and_run(TaskKind.GUIDE, guide_payload, course_id=course_id, module_id=M1).task
    assert service.discard(guide_task.id) == f"/cursos/{course_id}/modulos/{M1}"
    eval_payload = evaluation_payload(study, course_id, M1, "q-001")
    eval_task = service.create_and_run(TaskKind.EVALUATION, eval_payload, course_id=course_id, module_id=M1).task
    assert service.discard(eval_task.id) == f"/sessao/{course_id}/{M1}"
    assert storage.list_tasks() == []


def test_cleanup_expired_uses_ttl_and_clock(storage, clock):
    service, _study = make_service(storage, clock, provider=None, ttl_days=7)
    task = service.create_and_run(TaskKind.COURSE_DRAFT, draft_payload()).task
    clock.advance(days=6)
    assert service.cleanup_expired() == 0
    clock.advance(days=2)
    assert service.cleanup_expired() == 1
    assert storage.list_tasks() == []
    assert task is not None
