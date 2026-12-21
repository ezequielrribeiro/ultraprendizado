import json

import pytest

from tests.conftest import FakeProvider, exam_draft, make_course, skill_draft
from ultraprendizado.core.ingest import build_evaluation_payload
from ultraprendizado.core.knowledge.service import KnowledgeService
from ultraprendizado.core.models import AnswerDraft, GuideDraft, TaskKind, is_valid_consulta_id
from ultraprendizado.core.storage import NotFoundError, new_attempt_id
from ultraprendizado.core.study import StudyService
from ultraprendizado.llm.parsing import ResponseFormatError, validate_response
from ultraprendizado.llm.prompts import (
    answer_prompt,
    build_prompt,
    evaluation_prompt,
    guide_prompt,
)
from ultraprendizado.llm.tasks import TaskService, TaskValidationError

CID = "curso-kb"
M1 = "01-fundamentos-e-arquitetura"
M2 = "02-seguranca"
CONTEXT = "[F1] Aula 1 — Lambda\nO Amazon Lambda executa funções sem servidor.\n\n[N1] Nota: Resumo\nLambda é orientado a eventos."
REFS = [
    {
        "ref": "F1",
        "doc_id": "src-0001",
        "doc_kind": "fonte",
        "title": "Aula 1 — Lambda",
        "citation": "Aula 1 — Lambda",
        "chunk_id": "src-0001:0000",
        "page": None,
    },
    {
        "ref": "N1",
        "doc_id": "nt-0001",
        "doc_kind": "nota",
        "title": "Resumo",
        "citation": "Nota: Resumo",
        "chunk_id": "nt-0001:0000",
        "page": None,
    },
]


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------


def test_guide_prompt_without_knowledge_is_unchanged_and_with_knowledge_adds_block():
    base_payload = {"course_title": "Curso", "module_title": "Módulo", "items": [], "mode": "skill"}
    without = guide_prompt(base_payload)
    assert "BASE DE CONHECIMENTO" not in without
    assert "guide_markdown" in without

    with_kb = guide_prompt({**base_payload, "knowledge_context": CONTEXT, "knowledge_refs": REFS})
    assert "BASE DE CONHECIMENTO DO CURSO" in with_kb
    assert CONTEXT in with_kb
    assert "priorize estas informações" in with_kb
    assert "cite os títulos das fontes" in with_kb
    # o contexto não é duplicado no bloco de dados de entrada
    input_part = with_kb.split("DADOS DE ENTRADA (JSON):")[1]
    assert "knowledge_context" not in input_part and "knowledge_refs" not in input_part
    assert "Amazon Lambda executa funções" not in input_part


def test_evaluation_prompt_with_knowledge_adds_block_and_keeps_rubric():
    payload = {
        "mode": "skill",
        "item_type": "feynman",
        "prompt": "Explique Lambda.",
        "answer_key": "Serverless e orientado a eventos.",
        "student_answer": "É um servidor.",
        "options": [],
    }
    without = evaluation_prompt(payload)
    assert "BASE DE CONHECIMENTO" not in without
    with_kb = evaluation_prompt({**payload, "knowledge_context": CONTEXT})
    assert "BASE DE CONHECIMENTO DO CURSO" in with_kb and CONTEXT in with_kb
    assert "RUBRICA DE QUALIDADE" in with_kb and "REGRAS DE error_type" in with_kb
    assert "use-a para checar se a resposta está de acordo" in with_kb
    input_part = with_kb.split("DADOS DE ENTRADA (JSON):")[1]
    assert "knowledge_context" not in input_part
    assert "É um servidor." in input_part


def test_answer_prompt_structure_and_dispatch():
    prompt = answer_prompt(
        {
            "question": "O que é Lambda?",
            "knowledge_context": CONTEXT,
            "course_title": "Curso AWS",
            "refs": REFS,
            "return_url": "/cursos/x/conhecimento/busca",
            "knowledge_mode": "hibrido",
        }
    )
    assert prompt.startswith("Você é um tutor")
    assert "TRECHOS DA BASE DE CONHECIMENTO DO CURSO — Curso AWS" in prompt
    assert CONTEXT in prompt and "PERGUNTA:\nO que é Lambda?" in prompt
    assert '"answer_markdown"' in prompt and '"cited_refs"' in prompt
    assert "nunca invente rótulos" in prompt
    assert "/cursos/x/conhecimento/busca" not in prompt  # dados internos não vão para o modelo
    assert build_prompt(TaskKind.ASK, {"question": "P?", "knowledge_context": CONTEXT}).startswith("Você é um tutor")
    assert build_prompt("ask", {"question": "P", "knowledge_context": CONTEXT}) == answer_prompt(
        {"question": "P", "knowledge_context": CONTEXT}
    )


# ---------------------------------------------------------------------------
# Parsing / validação de AnswerDraft
# ---------------------------------------------------------------------------


def test_validate_ask_response_and_refs():
    valid = validate_response(
        "ask",
        '```json\n{"answer_markdown": "Lambda é serverless [F1].", "cited_refs": ["F1", "F1"]}\n```',
        allowed_refs={"F1", "N1"},
    )
    assert isinstance(valid, AnswerDraft)
    assert valid.answer_markdown == "Lambda é serverless [F1]." and valid.cited_refs == ["F1"]

    empty_refs = validate_response("ask", '{"answer_markdown": "Não sei.", "cited_refs": []}', allowed_refs={"F1"})
    assert empty_refs.cited_refs == []

    with pytest.raises(ResponseFormatError) as exc_info:
        validate_response(
            "ask",
            '{"answer_markdown": "Resposta [F9].", "cited_refs": ["F9", "F1"]}',
            allowed_refs={"F1", "N1"},
        )
    message = str(exc_info.value)
    assert "F9" in message and "F1, N1" in message and "não foram fornecidas" in message

    with pytest.raises(ResponseFormatError) as exc_info:
        validate_response("ask", '{"answer_markdown": "Resposta.", "cited_refs": ["F2"]}', allowed_refs=set())
    assert "nenhum" in str(exc_info.value)

    # sem allowed_refs (validação estrutural apenas) não checa os rótulos
    unchecked = validate_response("ask", '{"answer_markdown": "ok", "cited_refs": ["X1"]}')
    assert unchecked.cited_refs == ["X1"]

    with pytest.raises(ResponseFormatError):
        validate_response("ask", '{"answer_markdown": "   ", "cited_refs": []}')
    with pytest.raises(ResponseFormatError):
        validate_response("ask", '{"cited_refs": []}')
    with pytest.raises(ResponseFormatError):
        validate_response("ask", "isto não é json")


# ---------------------------------------------------------------------------
# TaskService: tarefas ASK, avaliação e guia com base de conhecimento
# ---------------------------------------------------------------------------


def make_env(storage, clock, provider=None):
    study = StudyService(storage, now_fn=clock)
    knowledge = KnowledgeService(storage, now_fn=clock, chunk_size=200, chunk_overlap=40)
    tasks = TaskService(storage, study, provider, None, now_fn=clock, knowledge=knowledge)
    return study, knowledge, tasks


def ask_payload(cid, *, refs=None, return_url=None):
    payload = {
        "course_id": cid,
        "module_id": None,
        "question": "O que é Lambda?",
        "course_title": "Curso KB",
        "knowledge_context": CONTEXT,
        "refs": REFS if refs is None else refs,
        "knowledge_mode": "lexical",
        "knowledge_warning": "aviso de teste",
    }
    if return_url is not None:
        payload["return_url"] = return_url
    return payload


def test_ask_task_manual_flow_validates_refs_and_saves_consulta(storage, clock):
    cid = make_course(storage, clock, exam_draft(), mode="exam", title="Curso KB")
    _study, knowledge, tasks = make_env(storage, clock)
    return_url = f"/cursos/{cid}/conhecimento/busca?q=O+que+%C3%A9+Lambda%3F"
    result = tasks.create_and_run(TaskKind.ASK, ask_payload(cid, return_url=return_url), course_id=cid)
    assert result.applied is False and result.task is not None
    task = result.task
    assert task.kind == TaskKind.ASK and task.source == "manual"
    assert "TRECHOS DA BASE DE CONHECIMENTO DO CURSO" in task.prompt and "O que é Lambda?" in task.prompt
    assert storage.load_task(task.id).id == task.id

    with pytest.raises(ResponseFormatError) as exc_info:
        tasks.submit_manual(task.id, json.dumps({"answer_markdown": "x [F9]", "cited_refs": ["F9"]}))
    assert "F9" in str(exc_info.value)
    assert storage.load_task(task.id).id == task.id  # permanece para correção
    with pytest.raises(ResponseFormatError):
        tasks.submit_manual(task.id, "não é json")
    assert knowledge.list_consultas(cid) == []

    url = tasks.submit_manual(
        task.id,
        "```json\n" + json.dumps({"answer_markdown": "Lambda é serverless [F1].", "cited_refs": ["F1"]}) + "\n```",
    )
    assert url.startswith(return_url + "&consulta=")
    consulta_id = url.split("consulta=")[1]
    assert is_valid_consulta_id(consulta_id)
    record = knowledge.get_consulta(cid, consulta_id)
    assert record.question == "O que é Lambda?" and record.answer_markdown == "Lambda é serverless [F1]."
    assert record.cited_refs == ["F1"] and record.refs == REFS
    assert record.mode_used == "lexical" and record.warning == "aviso de teste"
    assert record.ts == clock.now()
    assert storage.list_tasks() == []
    with pytest.raises(NotFoundError):
        storage.load_task(task.id)
    assert knowledge.get_consulta(cid, consulta_id).id == consulta_id


def test_ask_return_url_variants_and_discard(storage, clock):
    cid = make_course(storage, clock, exam_draft(), mode="exam", title="Curso KB")
    _study, knowledge, tasks = make_env(storage, clock)

    no_query = tasks.create_and_run(TaskKind.ASK, ask_payload(cid, return_url=f"/cursos/{cid}/conhecimento/busca")).task
    url = tasks.submit_manual(no_query.id, json.dumps({"answer_markdown": "ok", "cited_refs": []}))
    assert url.startswith(f"/cursos/{cid}/conhecimento/busca?consulta=")

    missing = tasks.create_and_run(TaskKind.ASK, ask_payload(cid)).task
    url2 = tasks.submit_manual(missing.id, json.dumps({"answer_markdown": "ok [N1]", "cited_refs": ["N1"]}))
    assert url2.startswith(f"/cursos/{cid}/conhecimento/busca?consulta=")
    assert knowledge.get_consulta(cid, url2.split("consulta=")[1]).cited_refs == ["N1"]

    # descartar: URL de retorno segura é preservada; externa cai para "/"
    discard_task = tasks.create_and_run(
        TaskKind.ASK, ask_payload(cid, return_url="/cursos/x/conhecimento/busca?q=a")
    ).task
    assert tasks.discard(discard_task.id) == "/cursos/x/conhecimento/busca?q=a"
    unsafe = tasks.create_and_run(TaskKind.ASK, ask_payload(cid, return_url="https://evil.example/x")).task
    assert tasks.discard(unsafe.id) == "/"
    assert storage.list_tasks() == []


def test_ask_inline_api_success_and_invalid_refs_fallback(storage, clock):
    cid = make_course(storage, clock, exam_draft(), mode="exam", title="Curso KB")
    provider = FakeProvider([json.dumps({"answer_markdown": "Lambda é serverless [F1].", "cited_refs": ["F1"]})])
    study = StudyService(storage, now_fn=clock)
    knowledge = KnowledgeService(storage, now_fn=clock)
    tasks = TaskService(storage, study, provider, None, now_fn=clock, knowledge=knowledge)
    result = tasks.create_and_run(
        TaskKind.ASK, ask_payload(cid, return_url=f"/cursos/{cid}/conhecimento/busca"), course_id=cid
    )
    assert result.applied is True and result.task is None
    assert result.redirect_url.startswith(f"/cursos/{cid}/conhecimento/busca?consulta=")
    assert knowledge.list_consultas(cid)[0].answer_markdown == "Lambda é serverless [F1]."
    assert "TRECHOS DA BASE DE CONHECIMENTO" in provider.prompts[0]

    bad_raw = json.dumps({"answer_markdown": "Inventado [F9].", "cited_refs": ["F9"]}, ensure_ascii=False)
    tasks.provider = FakeProvider([bad_raw])
    failed = tasks.create_and_run(TaskKind.ASK, ask_payload(cid), course_id=cid)
    assert failed.applied is False
    task = storage.load_task(failed.task.id)
    assert "não foi aceito" in task.error and "F9" in task.error
    assert task.draft_response == bad_raw
    assert len(knowledge.list_consultas(cid)) == 1
    fixed = tasks.submit_manual(task.id, json.dumps({"answer_markdown": "Corrigido [F1].", "cited_refs": ["F1"]}))
    assert "consulta=" in fixed and len(knowledge.list_consultas(cid)) == 2


def test_ask_apply_without_knowledge_service_falls_back_to_task(storage, clock):
    cid = make_course(storage, clock, exam_draft(), mode="exam", title="Curso KB")
    provider = FakeProvider([json.dumps({"answer_markdown": "ok", "cited_refs": []})])
    study = StudyService(storage, now_fn=clock)
    tasks = TaskService(storage, study, provider, None, now_fn=clock, knowledge=None)
    result = tasks.create_and_run(TaskKind.ASK, ask_payload(cid), course_id=cid)
    assert result.applied is False
    task = storage.load_task(result.task.id)
    assert "não foi possível aplicar" in task.error and "conhecimento indisponível" in task.error
    assert task.draft_response is not None
    with pytest.raises(TaskValidationError, match="conhecimento indisponível"):
        tasks.submit_manual(task.id, json.dumps({"answer_markdown": "ok", "cited_refs": []}))


def test_evaluation_apply_records_knowledge_refs_in_history(storage, clock):
    cid = make_course(storage, clock, skill_draft(), mode="skill", title="Skill KB")
    provider = FakeProvider(
        [json.dumps({"quality": 4, "error_type": "none", "feedback_markdown": "Bom (Aula 1).", "gaps": []})]
    )
    study = StudyService(storage, now_fn=clock)
    tasks = TaskService(storage, study, provider, None, now_fn=clock)
    item = study.get_item(cid, "01-fundamentos", "c-001")
    payload = build_evaluation_payload(
        mode=study.load_roadmap(cid).mode,
        item=item,
        student_answer="Usaria slicing.",
        course_id=cid,
        module_id="01-fundamentos",
        attempt_id=new_attempt_id(),
        elapsed_seconds=12.0,
    )
    payload.update(
        {
            "knowledge_context": CONTEXT,
            "knowledge_refs": REFS,
            "knowledge_mode": "lexical",
        }
    )
    result = tasks.create_and_run(TaskKind.EVALUATION, payload, course_id=cid, module_id="01-fundamentos")
    assert result.applied is True and result.redirect_url == f"/tentativas/{payload['attempt_id']}"
    prompt = provider.prompts[0]
    assert "BASE DE CONHECIMENTO DO CURSO" in prompt and CONTEXT in prompt
    event = study.find_attempt(cid, payload["attempt_id"])
    assert event["knowledge_refs"] == ["[F1] Aula 1 — Lambda", "[N1] Nota: Resumo"]
    assert event["feedback"] == "Bom (Aula 1)." and event["correct"] is True
    # entradas inválidas em knowledge_refs são ignoradas com segurança
    payload2 = build_evaluation_payload(
        mode=study.load_roadmap(cid).mode,
        item=item,
        student_answer="Outra resposta.",
        course_id=cid,
        module_id="01-fundamentos",
        attempt_id=new_attempt_id(),
        elapsed_seconds=5.0,
    )
    payload2["knowledge_refs"] = [
        "texto solto",
        {"ref": "F1"},
        {"citation": "sem ref"},
        {"ref": "F2", "citation": "Aula 2"},
    ]
    provider.responses.append(json.dumps({"quality": 3, "error_type": "none", "feedback_markdown": "Ok.", "gaps": []}))
    tasks.create_and_run(TaskKind.EVALUATION, payload2, course_id=cid, module_id="01-fundamentos")
    assert study.find_attempt(cid, payload2["attempt_id"])["knowledge_refs"] == ["[F2] Aula 2"]


def test_apply_attempt_without_knowledge_refs_defaults_to_empty_list(storage, clock):
    cid = make_course(storage, clock, exam_draft(), mode="exam", title="Curso KB")
    provider = FakeProvider(
        [json.dumps({"quality": 1, "error_type": "lacuna", "feedback_markdown": "Faltou.", "gaps": []})]
    )
    study = StudyService(storage, now_fn=clock)
    tasks = TaskService(storage, study, provider, None, now_fn=clock)
    item = study.get_item(cid, M1, "q-001")
    payload = build_evaluation_payload(
        mode=study.load_roadmap(cid).mode,
        item=item,
        student_answer="Resposta fraca.",
        course_id=cid,
        module_id=M1,
        attempt_id=new_attempt_id(),
        elapsed_seconds=9.0,
    )
    tasks.create_and_run(TaskKind.EVALUATION, payload, course_id=cid, module_id=M1)
    event = study.find_attempt(cid, payload["attempt_id"])
    assert event["knowledge_refs"] == [] and event["correct"] is False
    assert "BASE DE CONHECIMENTO" not in provider.prompts[0]


def test_guide_apply_writes_and_removes_provenance_file(storage, clock):
    cid = make_course(storage, clock, exam_draft(), mode="exam", title="Curso Guia")
    study = StudyService(storage, now_fn=clock)
    tasks = TaskService(storage, study, FakeProvider(), None, now_fn=clock)
    roadmap = storage.load_roadmap(cid)
    meta = roadmap.module_meta(M1)
    base_payload = {
        "course_title": roadmap.title,
        "mode": "exam",
        "blueprint_markdown": "x",
        "module_title": meta.title,
        "module_priority": meta.priority.value,
        "module_id": M1,
        "items": [],
        "course_id": cid,
    }
    provenance_path = storage.module_dir(cid, M1) / "guia-enxuto.fontes.json"
    tasks._apply(
        TaskKind.GUIDE,
        {**base_payload, "knowledge_refs": REFS, "knowledge_mode": "hibrido"},
        GuideDraft(guide_markdown="# Guia com KB"),
    )
    assert storage.read_guide(cid, M1).startswith("# Guia com KB")
    data = json.loads(provenance_path.read_text(encoding="utf-8"))
    assert data["fontes"] == REFS and data["modo"] == "hibrido" and data["gerado_em"] == clock.now().isoformat()

    tasks._apply(TaskKind.GUIDE, base_payload, GuideDraft(guide_markdown="# Guia sem KB"))
    assert not provenance_path.exists()
