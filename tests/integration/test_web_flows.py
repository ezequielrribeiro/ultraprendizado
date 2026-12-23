import io
import json
import re
import zipfile
from datetime import timedelta

from fastapi.testclient import TestClient

from tests.conftest import (
    FakeProvider,
    attempt_id_from_location,
    create_course_via_bridge,
    exam_draft,
    skill_draft,
    wait_for_task_id,
)
from ultraprendizado.config import Settings
from ultraprendizado.core.models import ErrorType
from ultraprendizado.llm.base import ProviderError
from ultraprendizado.main import create_app

M1 = "01-fundamentos-e-arquitetura"
M2 = "02-seguranca"
SM1 = "01-fundamentos"


def form_base(cid, mid, item_id, intent, elapsed="10.0", **extra):
    data = {
        "course_id": cid,
        "module_id": mid,
        "item_id": item_id,
        "intent": intent,
        "elapsed_seconds": elapsed,
    }
    data.update(extra)
    return data


def answer_objective(client, cid, mid, item_id, selected, elapsed="10.0"):
    data = form_base(cid, mid, item_id, "objective", elapsed)
    data["selected"] = [str(index) for index in selected]
    return client.post("/sessao/responder", data=data, follow_redirects=False)


def answer_open_evaluate(client, cid, mid, item_id, text, elapsed="25.0"):
    return client.post(
        "/sessao/responder",
        data=form_base(cid, mid, item_id, "evaluate", elapsed, answer_text=text),
        follow_redirects=False,
    )


# ---------------------------------------------------------------------------
# Estado vazio, erros e export
# ---------------------------------------------------------------------------


def test_empty_state_errors_and_export(client):
    home = client.get("/")
    assert home.status_code == 200
    assert "Comece pelo seu primeiro curso" in home.text
    assert "Criar meu primeiro curso" in home.text

    courses = client.get("/cursos")
    assert courses.status_code == 200 and "Você ainda não tem cursos" in courses.text

    novo = client.get("/novo")
    assert novo.status_code == 200 and "Modo Manual Bridge" in novo.text

    for url in ("/nao-existe", "/cursos/nao-existe", "/cursos/nao-existe/modulos/01-x", "/tarefas/" + "0" * 32):
        response = client.get(url)
        assert response.status_code == 404, url
        assert "Não encontrado" in response.text

    for url in ("/tentativas/invalido", "/tentativas/" + "0" * 32):
        response = client.get(url)
        assert response.status_code == 404 and "tentativa não encontrada" in response.text.lower()

    export = client.get("/export")
    assert export.status_code == 200 and export.headers["content-type"] == "application/zip"
    assert "attachment" in export.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
        assert archive.namelist() == ["cursos/"]

    assert client.post("/cursos/inexistente/status", data={"status": "archived"}).status_code == 404


# ---------------------------------------------------------------------------
# Ingestão pelo Manual Bridge
# ---------------------------------------------------------------------------


def test_manual_bridge_creates_skill_course_and_generates_guide(client, app, storage):
    response = client.post(
        "/novo",
        data={
            "mode": "skill",
            "title": "Meu Curso Skill",
            "objective": "Aprender Python resolvendo problemas",
            "level": "iniciante",
            "daily_minutes": "45",
            "target_date": "2026-03-01",
            "material_text": "",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    task_id = wait_for_task_id(response.headers["location"])
    task = storage.load_task(task_id)
    assert task.kind.value == "course_draft" and task.source == "manual"
    assert task.payload["daily_minutes"] == 45 and task.payload["target_date"] == "2026-03-01"
    assert task.payload["material_text"] is None and task.payload["title"] == "Meu Curso Skill"

    page = client.get(f"/tarefas/{task_id}")
    assert page.status_code == 200
    assert "MODO SKILL" in page.text and "Aprender Python resolvendo problemas" in page.text
    assert 'id="prompt-text"' in page.text and "Copiar prompt" in page.text

    # erro de JSON: preserva o conteúdo colado
    pasted = "isto definitivamente não é json"
    invalid = client.post(f"/tarefas/{task_id}", data={"response_text": pasted})
    assert invalid.status_code == 400
    assert "não foi possível encontrar um objeto JSON válido" in invalid.text
    assert pasted in invalid.text

    # erro de schema
    wrong_schema = '{"title": "Curso", "modules": []}'
    invalid_schema = client.post(f"/tarefas/{task_id}", data={"response_text": wrong_schema})
    assert invalid_schema.status_code == 400
    assert "não segue o formato esperado" in invalid_schema.text
    assert "anchor" in invalid_schema.text

    # resposta vazia
    blank = client.post(f"/tarefas/{task_id}", data={"response_text": "   "})
    assert blank.status_code == 400 and "Cole a resposta da IA" in blank.text
    assert storage.load_task(task_id).id == task_id

    draft = skill_draft()
    applied = client.post(
        f"/tarefas/{task_id}",
        data={"response_text": "Claro! Segue o JSON:\n```json\n" + json.dumps(draft, ensure_ascii=False) + "\n```"},
        follow_redirects=False,
    )
    assert applied.status_code == 303
    assert applied.headers["location"].startswith("/cursos/meu-curso-skill")
    assert client.get(f"/tarefas/{task_id}").status_code == 404
    assert storage.list_tasks() == []

    roadmap = storage.load_roadmap("meu-curso-skill")
    assert roadmap.title == "Meu Curso Skill" and roadmap.mode.value == "skill"
    assert roadmap.daily_minutes == 45 and roadmap.target_date.isoformat() == "2026-03-01"
    assert [m.id for m in roadmap.modules] == ["01-fundamentos", "02-arquivos"]
    assert len(storage.load_items("meu-curso-skill", "01-fundamentos")) == 4

    course = client.get("/cursos/meu-curso-skill")
    assert course.status_code == 200
    assert "Meu Curso Skill" in course.text and "Habilidade prática" in course.text
    assert "Fundamentos" in course.text and "Arquivos" in course.text
    assert "Projeto âncora" in course.text

    module = client.get("/cursos/meu-curso-skill/modulos/01-fundamentos")
    assert module.status_code == 200
    assert "Itens de estudo" in module.text and "Guia enxuto" in module.text
    assert "Gerar prompt do guia" in module.text and "Caderno de erros" not in module.text
    assert "Escreva uma função que inverta uma string." in module.text

    # gerar guia pelo Manual Bridge
    guide_response = client.post("/cursos/meu-curso-skill/modulos/01-fundamentos/guia", follow_redirects=False)
    assert guide_response.status_code == 303
    guide_task_id = wait_for_task_id(guide_response.headers["location"])
    guide_task = storage.load_task(guide_task_id)
    assert guide_task.kind.value == "guide"
    assert "guide_markdown" in guide_task.prompt and "Fundamentos" in guide_task.prompt
    guide_page = client.get(f"/tarefas/{guide_task_id}")
    assert guide_page.status_code == 200 and "Gerar guia enxuto" in guide_page.text

    bad_guide = client.post(f"/tarefas/{guide_task_id}", data={"response_text": '{"guide_markdown": ""}'})
    assert bad_guide.status_code == 400
    good_guide = client.post(
        f"/tarefas/{guide_task_id}",
        data={"response_text": json.dumps({"guide_markdown": "# Guia de Fundamentos\n\nComece praticando slicing."})},
        follow_redirects=False,
    )
    assert good_guide.status_code == 303 and good_guide.headers["location"].startswith(
        "/cursos/meu-curso-skill/modulos/01-fundamentos"
    )
    module = client.get("/cursos/meu-curso-skill/modulos/01-fundamentos")
    assert "Guia de Fundamentos" in module.text and "Regerar guia enxuto" in module.text
    assert "Comece praticando slicing." in storage.read_guide("meu-curso-skill", "01-fundamentos")

    listing = client.get("/cursos")
    assert "Meu Curso Skill" in listing.text and "Cobertura" in listing.text


def test_novo_form_validation_and_escaping(client, storage):
    base = {"mode": "skill", "title": "", "objective": "", "daily_minutes": "30", "target_date": ""}
    missing = client.post("/novo", data=base)
    assert missing.status_code == 400 and "Descreva o objetivo" in missing.text

    bad_mode = client.post("/novo", data={**base, "mode": "outro", "objective": "Aprender algo"})
    assert bad_mode.status_code == 400 and "Escolha o modo" in bad_mode.text

    bad_minutes = client.post("/novo", data={**base, "objective": "Aprender algo", "daily_minutes": "2"})
    assert bad_minutes.status_code == 400 and "entre 5 e 480" in bad_minutes.text
    bad_minutes_text = client.post("/novo", data={**base, "objective": "Aprender algo", "daily_minutes": "muitos"})
    assert bad_minutes_text.status_code == 400

    bad_date = client.post("/novo", data={**base, "objective": "Aprender algo", "target_date": "31/12/2026"})
    assert bad_date.status_code == 400 and "Data-alvo inválida" in bad_date.text

    xss_title = "Curso <script>alert(1)</script>"
    escaped = client.post("/novo", data={**base, "title": xss_title})
    assert escaped.status_code == 400
    assert "<script>alert(1)</script>" not in escaped.text
    assert "Curso &lt;script&gt;alert(1)&lt;/script&gt;" in escaped.text

    bad_file = client.post(
        "/novo",
        data={**base, "objective": "Aprender algo"},
        files={"material_file": ("malicioso.exe", b"MZ", "application/octet-stream")},
    )
    assert bad_file.status_code == 400 and "Arquivo: formato não suportado" in bad_file.text
    assert storage.list_tasks() == []


def test_material_upload_truncation_notice_and_full_source_saved(tmp_path, clock):
    content = "PRIMEIRA PARTE " + ("x" * 60) + " PARTE FINAL EXCLUSIVA"
    settings = Settings(_env_file=None, data_dir=tmp_path / "data", llm_provider="manual", max_material_chars=40)
    app = create_app(settings, now_fn=clock)
    client = TestClient(app, base_url="http://127.0.0.1")
    response = client.post(
        "/novo",
        data={"mode": "exam", "objective": "Estudar o edital", "daily_minutes": "30"},
        files={"material_file": ("edital.txt", content.encode("utf-8"), "text/plain")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    task_id = wait_for_task_id(response.headers["location"])
    storage = app.state.storage
    task = storage.load_task(task_id)
    assert task.payload["material_truncated"] is True
    assert len(task.payload["material_text"]) == 40
    assert task.payload["source_text"] == content
    assert task.payload["source_name"] == "edital.txt"
    assert "PARTE FINAL EXCLUSIVA" not in task.prompt
    page = client.get(f"/tarefas/{task_id}")
    assert "Material extenso" in page.text and "fonte.md" in page.text

    applied = client.post(
        f"/tarefas/{task_id}",
        data={"response_text": json.dumps(exam_draft())},
        follow_redirects=False,
    )
    assert applied.status_code == 303
    assert storage.read_source("certificacao-exemplo") == content


def test_short_pasted_material_is_sent_in_full_and_stored(client, storage):
    material = "Edital resumido: tópicos de redes, segurança e banco de dados."
    response = client.post(
        "/novo",
        data={"mode": "exam", "objective": "Estudar edital", "daily_minutes": "30", "material_text": material},
        follow_redirects=False,
    )
    task_id = wait_for_task_id(response.headers["location"])
    task = storage.load_task(task_id)
    assert task.payload["material_truncated"] is False and task.payload["material_text"] == material
    assert material in task.prompt
    applied = client.post(
        f"/tarefas/{task_id}", data={"response_text": json.dumps(exam_draft())}, follow_redirects=False
    )
    assert applied.status_code == 303
    assert storage.read_source("certificacao-exemplo") == material


def test_discard_task_from_page_returns_to_context(client, storage):
    response = client.post(
        "/novo",
        data={"mode": "skill", "objective": "Aprender algo", "daily_minutes": "30"},
        follow_redirects=False,
    )
    task_id = wait_for_task_id(response.headers["location"])
    discarded = client.post(f"/tarefas/{task_id}/descartar", follow_redirects=False)
    assert discarded.status_code == 303 and discarded.headers["location"].startswith("/novo")
    assert storage.list_tasks() == []
    assert client.get(f"/tarefas/{task_id}").status_code == 404


# ---------------------------------------------------------------------------
# Sessão skill: Manual Bridge, autoavaliação e flashcard
# ---------------------------------------------------------------------------


def test_skill_session_bridge_evaluation_self_assessment_and_flashcard(client, storage, clock):
    cid = create_course_via_bridge(client, skill_draft(), mode="skill", title="Skill Sessão")

    session = client.get(f"/sessao/{cid}/{SM1}")
    assert session.status_code == 200
    assert "Escreva uma função que inverta uma string." in session.text
    assert "Gerar prompt de avaliação" in session.text and "Autoavaliar" in session.text
    assert 'id="timer"' in session.text and 'class="js-elapsed"' in session.text

    # 1) desafio avaliado via Manual Bridge
    answer = "Usaria texto[::-1] para inverter a string."
    to_task = answer_open_evaluate(client, cid, SM1, "c-001", answer)
    assert to_task.status_code == 303 and to_task.headers["location"].startswith("/tarefas/")
    task_id = wait_for_task_id(to_task.headers["location"])
    task = storage.load_task(task_id)
    assert task.kind.value == "evaluation" and answer in task.prompt and "RUBRICA DE QUALIDADE" in task.prompt
    task_page = client.get(f"/tarefas/{task_id}")
    assert task_page.status_code == 200 and "Avaliar resposta" in task_page.text

    invalid_eval = client.post(f"/tarefas/{task_id}", data={"response_text": '{"quality": 4, "error_type": "lacuna"}'})
    assert invalid_eval.status_code == 400 and "error_type" in invalid_eval.text

    evaluation = {
        "quality": 2,
        "error_type": "lacuna",
        "feedback_markdown": "Você citou o slicing, mas não explicou o passo -1.",
        "gaps": ["passo -1"],
    }
    applied = client.post(f"/tarefas/{task_id}", data={"response_text": json.dumps(evaluation)}, follow_redirects=False)
    assert applied.status_code == 303
    attempt_id = attempt_id_from_location(applied.headers["location"])
    event = storage.read_history(cid)[0]
    assert event["attempt_id"] == attempt_id and event["quality"] == 2 and event["error_type"] == "lacuna"
    assert event["answer"] == answer and event["feedback"] == evaluation["feedback_markdown"]

    feedback = client.get(f"/tentativas/{attempt_id}")
    assert feedback.status_code == 200
    assert "Resposta incorreta" in feedback.text and "Você citou o slicing" in feedback.text
    assert "Qualidade 2/5" in feedback.text and "Sua resposta" in feedback.text and "passo -1" in feedback.text
    item = storage.load_items(cid, SM1)[0]
    assert item.attempts == 1 and item.srs.reps == 0 and item.srs.due_date == clock.now().date() + timedelta(days=1)
    assert item.last_error_type is ErrorType.GAP
    assert f'href="/sessao/{cid}/{SM1}"' in feedback.text and "Próximo item" in feedback.text
    assert storage.read_erros(cid, SM1) is None  # skill não usa caderno de erros

    # 2) próximo item é o desafio Feynman; autoavaliação em duas etapas
    session = client.get(f"/sessao/{cid}/{SM1}")
    assert "Explique a diferença entre listas e tuplas" in session.text
    my_explanation = "Listas podem ser alteradas depois de criadas; tuplas não."
    reveal = client.post(
        "/sessao/responder",
        data=form_base(cid, SM1, "f-001", "self_assess", "33.0", answer_text=my_explanation),
    )
    assert reveal.status_code == 200
    assert "Autoavaliação" in reveal.text and "Resposta de referência" in reveal.text
    assert "Listas são mutáveis; tuplas são imutáveis" in reveal.text
    assert my_explanation in reveal.text
    assert "Registrar autoavaliação" in reveal.text
    assert storage.read_history(cid).__len__() == 1  # nada persistido ainda

    registered = client.post(
        "/sessao/responder",
        data=form_base(
            cid, SM1, "f-001", "self_result", "33.0", answer_text=my_explanation, quality="4", error_type="lacuna"
        ),
        follow_redirects=False,
    )
    assert registered.status_code == 303
    feynman_event = storage.read_history(cid)[-1]
    assert feynman_event["quality"] == 4 and feynman_event["error_type"] == "none" and feynman_event["correct"] is True
    assert feynman_event["answer"] == my_explanation and feynman_event["elapsed_seconds"] == 33.0
    feedback2 = client.get(registered.headers["location"])
    assert "Resposta correta" in feedback2.text
    item_f = storage.load_items(cid, SM1)[1]
    assert item_f.srs.reps == 1 and item_f.srs.interval_days == 1 and item_f.srs.ease_factor == 2.5

    # 3) flashcard: mostrar resposta e autoavaliar
    flash = client.get(f"/sessao/{cid}/{SM1}")
    assert "Qual palavra-chave define uma função em Python?" in flash.text
    assert "Mostrar resposta" in flash.text and "Resposta de referência" not in flash.text
    assert "Registrar revisão" not in flash.text
    revealed = client.get(f"/sessao/{cid}/{SM1}?item=fc-001&reveal=1")
    assert "Resposta de referência" in revealed.text and "def" in revealed.text
    assert "Registrar revisão" in revealed.text and "Fácil" in revealed.text
    flash_result = client.post(
        "/sessao/responder",
        data=form_base(cid, SM1, "fc-001", "self_result", "7.5", answer_text="", quality="5", error_type="lacuna"),
        follow_redirects=False,
    )
    assert flash_result.status_code == 303
    flash_feedback = client.get(flash_result.headers["location"])
    assert "Resposta correta" in flash_feedback.text and "Qualidade 5/5" in flash_feedback.text
    item_fc = storage.load_items(cid, SM1)[2]
    assert item_fc.srs.reps == 1 and item_fc.srs.ease_factor == 2.6 and item_fc.attempts == 1
    assert storage.read_history(cid)[-1]["answer"] == "(autoavaliação)"


def test_session_invalid_actions_keep_user_in_context(client, storage):
    cid = create_course_via_bridge(client, skill_draft(), mode="skill", title="Skill Erros")
    # texto vazio na avaliação
    empty = answer_open_evaluate(client, cid, SM1, "c-001", "   ")
    assert (
        empty.status_code == 303 and "error=" in empty.headers["location"] and "item=c-001" in empty.headers["location"]
    )
    # intenção inválida
    bad = client.post("/sessao/responder", data=form_base(cid, SM1, "c-001", "hackear"), follow_redirects=False)
    assert bad.status_code == 303 and "A%C3%A7%C3%A3o+inv%C3%A1lida" in bad.headers["location"]
    # item objetivo com intenção evaluate / item aberto com intenção objective
    wrong_kind = client.post(
        "/sessao/responder", data=form_base(cid, SM1, "c-001", "objective", selected=["0"]), follow_redirects=False
    )
    assert wrong_kind.status_code == 303 and "error=" in wrong_kind.headers["location"]
    wrong_kind2 = client.post(
        "/sessao/responder", data=form_base(cid, SM1, "fc-001", "evaluate", answer_text="x"), follow_redirects=False
    )
    assert wrong_kind2.status_code == 303 and "error=" in wrong_kind2.headers["location"]
    # qualidade inválida na autoavaliação
    bad_q = client.post(
        "/sessao/responder",
        data=form_base(cid, SM1, "fc-001", "self_result", "1", quality="2", answer_text=""),
        follow_redirects=False,
    )
    assert bad_q.status_code == 303 and "error=" in bad_q.headers["location"]
    # item objetivo com autoavaliação
    no_ref = client.post(
        "/sessao/responder",
        data=form_base(cid, SM1, "fc-001", "self_assess", "1", answer_text=""),
        follow_redirects=False,
    )
    assert no_ref.status_code == 303 and "error=" in no_ref.headers["location"]
    assert storage.read_history(cid) == []


# ---------------------------------------------------------------------------
# Sessão exam: erro, classificação e próximo item
# ---------------------------------------------------------------------------


def test_exam_wrong_answer_requires_classification_then_next_item(client, storage, clock):
    cid = create_course_via_bridge(client, exam_draft(), mode="exam", title="Exam Sessão")
    session = client.get(f"/sessao/{cid}/{M1}")
    assert session.status_code == 200
    assert "Qual serviço da AWS executa código sem provisionar servidores?" in session.text
    assert "Prioridade A" in session.text and "Confirmar resposta" in session.text
    assert 'data-option-key="1"' in session.text and "<kbd>1</kbd>–<kbd>9</kbd>" in session.text

    # resposta errada (correta = índice 1)
    wrong = answer_objective(client, cid, M1, "q-001", [0], elapsed="12.5")
    assert wrong.status_code == 303
    attempt_id = attempt_id_from_location(wrong.headers["location"])
    event = storage.read_history(cid)[0]
    assert event["correct"] is False and event["quality"] == 1 and event["error_type"] is None
    assert event["answer"] == "A) EC2" and event["elapsed_seconds"] == 12.5
    item = storage.load_items(cid, M1)[0]
    assert item.attempts == 1 and item.srs.reps == 0 and item.srs.due_date == clock.now().date() + timedelta(days=1)
    assert item.last_error_type is ErrorType.NONE
    assert storage.read_erros(cid, M1) is None

    feedback = client.get(f"/tentativas/{attempt_id}")
    assert feedback.status_code == 200
    assert "Resposta incorreta" in feedback.text and "Classifique o erro" in feedback.text
    assert "Classifique o erro para liberar o próximo item" in feedback.text
    assert f'href="/sessao/{cid}/{M1}"' not in feedback.text
    assert "B) Lambda" in feedback.text  # resposta esperada
    assert storage.read_erros(cid, M1) is None

    # classificação inválida não grava nada e mostra erro
    bad = client.post(
        "/sessao/classificar",
        data={"course_id": cid, "module_id": M1, "item_id": "q-001", "attempt_id": attempt_id, "error_type": "none"},
        follow_redirects=False,
    )
    assert bad.status_code == 303 and "error=" in bad.headers["location"]
    assert storage.read_erros(cid, M1) is None

    classified = client.post(
        "/sessao/classificar",
        data={"course_id": cid, "module_id": M1, "item_id": "q-001", "attempt_id": attempt_id, "error_type": "lacuna"},
        follow_redirects=False,
    )
    assert classified.status_code == 303 and classified.headers["location"].startswith(f"/tentativas/{attempt_id}")
    feedback = client.get(f"/tentativas/{attempt_id}")
    assert "Classifique o erro para liberar o próximo item" not in feedback.text
    assert f'href="/sessao/{cid}/{M1}"' in feedback.text and "Próximo item" in feedback.text
    assert "Lacuna de conteúdo" in feedback.text
    erros = storage.read_erros(cid, M1)
    assert erros.count("q-001 (lacuna)") == 1 and "Sua resposta:** A) EC2" in erros
    assert storage.load_items(cid, M1)[0].last_error_type is ErrorType.GAP

    # classificar de novo não duplica
    again = client.post(
        "/sessao/classificar",
        data={
            "course_id": cid,
            "module_id": M1,
            "item_id": "q-001",
            "attempt_id": attempt_id,
            "error_type": "pegadinha",
        },
        follow_redirects=False,
    )
    assert again.status_code == 303 and "error=" in again.headers["location"]
    assert storage.read_erros(cid, M1).count("q-001 (") == 1

    # próximo item não repete o erro de hoje
    nxt = client.get(f"/sessao/{cid}/{M1}")
    assert "Qual serviço armazena objetos" in nxt.text
    correct = answer_objective(client, cid, M1, "q-002", [0])
    assert correct.status_code == 303
    feedback_ok = client.get(correct.headers["location"])
    assert "Resposta correta" in feedback_ok.text and "Próximo item" in feedback_ok.text
    item2 = storage.load_items(cid, M1)[1]
    assert item2.srs.reps == 1 and item2.srs.interval_days == 1 and item2.attempts == 1
    assert feedback_ok.text.count("Próximo item") >= 1

    # completa o módulo respondendo q-003 (errado, auto-classificado) e q-004 (certo)
    r3 = answer_objective(client, cid, M1, "q-003", [0])
    assert r3.status_code == 303
    # q-003 errado -> pendente; não deve ser escolhido como próximo
    nxt2 = client.get(f"/sessao/{cid}/{M1}")
    assert "Certo ou errado: o Amazon S3" in nxt2.text
    r4 = answer_objective(client, cid, M1, "q-004", [0])
    assert r4.status_code == 303
    done = client.get(f"/sessao/{cid}/{M1}")
    assert "Módulo concluído por hoje" in done.text


def test_multi_select_and_open_question_validation(client, storage, clock):
    m1 = "01-fundamentos"  # módulo único deste curso

    def multi_draft():
        return {
            "title": "Multi",
            "anchor": "Objetivo",
            "blueprint_markdown": "# Multi",
            "modules": [
                {
                    "title": "Fundamentos",
                    "priority": "A",
                    "items": [
                        {
                            "type": "question",
                            "prompt": "Marque os números pares.",
                            "options": ["1", "2", "3", "4"],
                            "correct_options": [1, 3],
                            "answer_key": "B e D",
                            "explanation": "2 e 4 são pares.",
                        },
                        {
                            "type": "question",
                            "prompt": "Questão aberta: explique o que é um teste.",
                            "answer_key": "Verifica comportamento esperado.",
                            "explanation": "Teste automatizado.",
                        },
                    ],
                }
            ],
        }

    cid = create_course_via_bridge(client, multi_draft(), mode="exam", title="Multi Select")
    page = client.get(f"/sessao/{cid}/{m1}")
    assert "Marque <strong>todas</strong> as alternativas corretas" in page.text
    assert 'type="checkbox"' in page.text
    assert "pode haver mais de uma" not in page.text  # não é simulado

    partial = answer_objective(client, cid, m1, "q-001", [1])
    assert partial.status_code == 303
    ev = storage.read_history(cid)[-1]
    assert ev["correct"] is False and ev["answer"] == "B) 2"
    classified = client.post(
        "/sessao/classificar",
        data={
            "course_id": cid,
            "module_id": m1,
            "item_id": "q-001",
            "attempt_id": ev["attempt_id"],
            "error_type": "atencao",
        },
        follow_redirects=False,
    )
    assert classified.status_code == 303

    # questão aberta no modo exam, autoavaliação com erro -> classificação no mesmo passo
    open_page = client.get(f"/sessao/{cid}/{m1}")
    assert "Questão aberta: explique o que é um teste" in open_page.text
    reveal = client.post(
        "/sessao/responder",
        data=form_base(
            cid, m1, "q-002", "self_assess", "8", answer_text="É uma forma de garantir que o código funciona."
        ),
    )
    assert reveal.status_code == 200 and "Verifica comportamento esperado." in reveal.text
    failed = client.post(
        "/sessao/responder",
        data=form_base(
            cid,
            m1,
            "q-002",
            "self_result",
            "8",
            answer_text="É uma forma de garantir que o código funciona.",
            quality="1",
            error_type="pegadinha",
        ),
        follow_redirects=False,
    )
    assert failed.status_code == 303
    ev2 = storage.read_history(cid)[-1]
    assert ev2["correct"] is False and ev2["error_type"] == "pegadinha"
    erros = storage.read_erros(cid, m1)
    assert "q-002 (pegadinha)" in erros and "q-001 (atencao)" in erros

    fb = client.get(failed.headers["location"])
    assert "Resposta incorreta" in fb.text and "Pegadinha / interpretação" in fb.text
    assert "Classifique o erro" not in fb.text

    # agora com o item errado e q-001 errado (ambos vencem amanhã), não há mais itens hoje
    done = client.get(f"/sessao/{cid}/{m1}")
    assert "Módulo concluído por hoje" in done.text


# ---------------------------------------------------------------------------
# Provedor de IA inline e fallback
# ---------------------------------------------------------------------------


def test_api_provider_inline_course_and_evaluation(app, client, storage):
    app.state.tasks.provider = FakeProvider([json.dumps(skill_draft())], name="gemini")
    response = client.post(
        "/novo",
        data={"mode": "skill", "title": "Skill API", "objective": "Aprender via API", "daily_minutes": "30"},
        follow_redirects=False,
    )
    assert response.status_code == 303 and response.headers["location"].startswith("/cursos/skill-api")
    assert storage.list_tasks() == []
    assert storage.load_roadmap("skill-api").mode.value == "skill"

    page = client.get(f"/sessao/skill-api/{SM1}")
    assert "Avaliar com IA (gemini)" in page.text

    app.state.tasks.provider = FakeProvider(
        [json.dumps({"quality": 4, "error_type": "none", "feedback_markdown": "Boa explicação!", "gaps": []})],
        name="gemini",
    )
    inline = answer_open_evaluate(client, "skill-api", SM1, "c-001", "Uso slicing com passo -1.", elapsed="19")
    assert inline.status_code == 303 and inline.headers["location"].startswith("/tentativas/")
    attempt_id = attempt_id_from_location(inline.headers["location"])
    feedback = client.get(inline.headers["location"])
    assert feedback.status_code == 200 and "Resposta correta" in feedback.text and "Boa explicação!" in feedback.text
    event = storage.read_history("skill-api")[-1]
    assert event["attempt_id"] == attempt_id and event["quality"] == 4 and event["correct"] is True
    assert storage.list_tasks() == []


def test_api_failure_invalid_output_and_valid_fallback(app, client, storage):
    # falha de rede/API -> tarefa manual com aviso
    app.state.tasks.provider = FakeProvider([ProviderError("Gemini recusou a autenticação (HTTP 401).")], name="gemini")
    failed = client.post(
        "/novo",
        data={"mode": "skill", "title": "Fallback API", "objective": "Testar fallback", "daily_minutes": "30"},
        follow_redirects=False,
    )
    assert failed.status_code == 303
    task_id = wait_for_task_id(failed.headers["location"])
    task = storage.load_task(task_id)
    assert task.source == "api" and "Gemini recusou a autenticação" in (task.error or "")
    page = client.get(f"/tarefas/{task_id}")
    assert "A chamada à IA falhou" in page.text and "Gemini recusou a autenticação" in page.text
    assert "MODO SKILL" in page.text
    applied = client.post(
        f"/tarefas/{task_id}", data={"response_text": json.dumps(skill_draft())}, follow_redirects=False
    )
    assert applied.status_code == 303 and applied.headers["location"].startswith("/cursos/fallback-api")

    # resposta inválida -> pré-preenchida para correção manual
    app.state.tasks.provider = FakeProvider(["Me desculpe, mas não consigo produzir JSON."], name="gemini")
    invalid = client.post(
        "/novo",
        data={"mode": "skill", "title": "Saida Invalida", "objective": "Testar saída inválida", "daily_minutes": "30"},
        follow_redirects=False,
    )
    task_id = wait_for_task_id(invalid.headers["location"])
    task = storage.load_task(task_id)
    assert task.draft_response == "Me desculpe, mas não consigo produzir JSON."
    assert "não foi aceito" in (task.error or "")
    page = client.get(f"/tarefas/{task_id}")
    assert "não foi aceito" in page.text
    assert "Me desculpe, mas não consigo produzir JSON." in page.text
    fixed = client.post(
        f"/tarefas/{task_id}", data={"response_text": json.dumps(skill_draft())}, follow_redirects=False
    )
    assert fixed.status_code == 303
    assert storage.load_roadmap("saida-invalida").title == "Saida Invalida"


def test_misconfigured_provider_starts_in_manual_with_notice(tmp_path, clock):
    settings = Settings(
        _env_file=None, data_dir=tmp_path / "data", llm_provider="gemini", llm_model="gemini-x", gemini_api_key=None
    )
    app = create_app(settings, now_fn=clock)
    assert app.state.tasks.provider is None
    client = TestClient(app, base_url="http://127.0.0.1")
    home = client.get("/")
    assert home.status_code == 200 and ">manual<" in home.text

    response = client.post(
        "/novo",
        data={"mode": "skill", "objective": "Aprender sem chave configurada", "daily_minutes": "30"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    task_id = wait_for_task_id(response.headers["location"])
    page = client.get(f"/tarefas/{task_id}")
    assert "IA não configurada" in page.text and "GEMINI_API_KEY" in page.text
    assert "MODO SKILL" in page.text
    applied = client.post(
        f"/tarefas/{task_id}", data={"response_text": json.dumps(skill_draft())}, follow_redirects=False
    )
    assert applied.status_code == 303


# ---------------------------------------------------------------------------
# Simulado via HTTP
# ---------------------------------------------------------------------------


def test_simulado_http_flow_from_start_to_classification(app, client, storage, clock):
    cid = create_course_via_bridge(client, exam_draft(), mode="exam", title="Exam Simulado")

    config = client.get(f"/simulado/{cid}")
    assert config.status_code == 200
    assert "Novo simulado" in config.text and "8 questão(ões) objetiva(s) disponível(is)" in config.text
    assert 'value="8"' in config.text  # default_n = min(10, 8)
    assert 'value="16"' in config.text  # default_duration = 2 * 8

    bad = client.post(f"/simulado/{cid}/iniciar", data={"n": "0", "duration_minutes": "10"}, follow_redirects=False)
    assert (
        bad.status_code == 303
        and bad.headers["location"].startswith(f"/simulado/{cid}?")
        and "error=" in bad.headers["location"]
    )

    started = client.post(f"/simulado/{cid}/iniciar", data={"n": "4", "duration_minutes": "2"}, follow_redirects=False)
    assert started.status_code == 303
    run_url = started.headers["location"]
    match = re.match(rf"^/simulado/{cid}/prova/(\d{{4}}-\d{{2}}-\d{{2}}-\d{{6}})$", run_url)
    assert match, run_url
    sid = match.group(1)

    run_page = client.get(run_url)
    assert run_page.status_code == 200
    assert "Simulado em andamento" in run_page.text and "Entregar simulado" in run_page.text
    assert "exam-countdown" in run_page.text and 'data-remaining="120"' in run_page.text
    assert run_page.text.count("exam-question") == 4
    assert "Gabarito comentado" not in run_page.text

    report = storage.load_simulado(cid, sid)
    assert report.status.value == "in_progress" and len(report.questions) == 4
    roadmap = storage.load_roadmap(cid)
    lookup = {(meta.id, item.id): item for meta in roadmap.modules for item in storage.load_items(cid, meta.id)}
    answers_data: dict[str, str] = {}
    expected: list[tuple[str, str, bool]] = []
    for index, question in enumerate(report.questions):
        item = lookup[(question.module_id, question.item_id)]
        field = f"answer__{question.module_id}__{question.item_id}"
        if index == 0:
            answers_data[field] = str(item.correct_options[0])
            expected.append((question.module_id, question.item_id, True))
        elif index == 1:
            wrong = next(i for i in range(len(item.options)) if i not in item.correct_options)
            answers_data[field] = str(wrong)
            expected.append((question.module_id, question.item_id, False))
        elif index == 2:
            answers_data[field] = str(item.correct_options[0])
            expected.append((question.module_id, question.item_id, True))
        # index 3 fica em branco
    for question in report.questions:
        assert f"answer__{question.module_id}__{question.item_id}" in run_page.text

    submitted = client.post(f"/simulado/{cid}/submeter/{sid}", data=answers_data, follow_redirects=False)
    assert submitted.status_code == 303
    assert submitted.headers["location"].startswith(f"/simulado/{cid}/resultado/{sid}")
    result_page = client.get(submitted.headers["location"])
    assert result_page.status_code == 200
    assert "Resultado do simulado" in result_page.text
    assert "50.0%" in result_page.text and "2/4" in result_page.text
    assert "Classifique os erros (1)" in result_page.text
    assert "Em branco" in result_page.text and "Gabarito comentado" in result_page.text
    assert "Salvar classificações" in result_page.text

    finished = storage.load_simulado(cid, sid)
    assert finished.status.value == "finished" and finished.score.correct == 2 and finished.score.skipped == 1
    wrong_questions = [q for q in finished.questions if q.answered and q.correct is False]
    assert len(wrong_questions) == 1 and wrong_questions[0].pending_classification is True
    wrong_q = wrong_questions[0]
    # SRS dos respondidos atualizado; em branco intacto
    for module_id, item_id, correct in expected:
        item = storage.load_items(cid, module_id)[[i.id for i in storage.load_items(cid, module_id)].index(item_id)]
        if correct:
            assert item.attempts == 1 and item.srs.reps == 1 and item.last_error_type is ErrorType.NONE
        else:
            assert item.attempts == 1 and item.srs.reps == 0 and item.srs.interval_days == 1
    skipped_q = finished.questions[3]
    skipped_item = lookup[(skipped_q.module_id, skipped_q.item_id)]
    assert (
        storage.load_items(cid, skipped_q.module_id)[
            [i.id for i in storage.load_items(cid, skipped_q.module_id)].index(skipped_q.item_id)
        ].attempts
        == 0
    )
    assert skipped_item is not None
    assert storage.read_erros(cid, wrong_q.module_id) is None

    # reabrir a prova de um simulado entregue redireciona para o resultado
    reopen = client.get(run_url, follow_redirects=False)
    assert reopen.status_code == 303 and reopen.headers["location"].startswith(f"/simulado/{cid}/resultado/{sid}")

    # classificar em lote
    classified = client.post(
        f"/simulado/{cid}/resultado/{sid}/classificar",
        data={f"erro__{wrong_q.module_id}__{wrong_q.item_id}": "pegadinha"},
        follow_redirects=False,
    )
    assert classified.status_code == 303
    result_after = client.get(classified.headers["location"])
    assert "Classifique os erros (1)" not in result_after.text
    assert "Erro classificado como" in result_after.text and "Pegadinha / interpretação" in result_after.text
    assert "q-" + wrong_q.item_id.split("-")[1] + " (pegadinha)" in storage.read_erros(cid, wrong_q.module_id)
    final = storage.load_simulado(cid, sid)
    final_wrong = next(q for q in final.questions if (q.module_id, q.item_id) == (wrong_q.module_id, wrong_q.item_id))
    assert final_wrong.error_type is ErrorType.TRAP and final_wrong.pending_classification is False

    # listagem no curso e histórico
    course_page = client.get(f"/cursos/{cid}")
    assert "Simulados" in course_page.text and "50.0%" in course_page.text
    assert f"/simulado/{cid}/resultado/{sid}" in course_page.text

    # invalidar classificação em simulado não entregue / simulado em curso skill
    skill_cid = create_course_via_bridge(client, skill_draft(), mode="skill", title="Skill Sem Simulado")
    assert client.get(f"/simulado/{skill_cid}").status_code == 404
    assert client.post(f"/simulado/{skill_cid}/iniciar", data={"n": "1"}).status_code == 404

    # id inexistente
    assert client.get(f"/simulado/{cid}/prova/2026-01-01-000000").status_code == 404
    assert client.get(f"/simulado/{cid}/resultado/2026-01-01-000000").status_code == 404


def test_simulado_config_without_objective_questions(client, storage, clock):
    from tests.conftest import make_course

    cid = make_course(storage, clock, skill_draft(), mode="exam", title="Exam Sem Questoes")
    config = client.get(f"/simulado/{cid}")
    assert config.status_code == 200
    assert "ainda não tem questões objetivas" in config.text
    started = client.post(f"/simulado/{cid}/iniciar", data={"n": "4", "duration_minutes": "5"}, follow_redirects=False)
    assert started.status_code == 303 and "error=" in started.headers["location"]


# ---------------------------------------------------------------------------
# Hoje, arquivamento, corrupção e persistência
# ---------------------------------------------------------------------------


def test_today_due_flow_and_archive_reactivate(client, storage, clock):
    cid = create_course_via_bridge(client, exam_draft(), mode="exam", title="Exam Hoje")
    first = answer_objective(client, cid, M1, "q-001", [0])
    assert first.status_code == 303
    second = answer_objective(client, cid, M1, "q-002", [0])
    assert second.status_code == 303

    home = client.get("/")
    assert "Revisões vencidas" in home.text and "Nenhuma revisão vencida hoje" in home.text
    assert "Próximo bloco de estudo" in home.text and "Fundamentos e Arquitetura" in home.text
    assert f'href="/sessao/{cid}/{M1}"' in home.text

    clock.advance(days=1)
    home = client.get("/")
    assert "Qual serviço da AWS executa código sem provisionar servidores?" in home.text
    assert "Qual serviço armazena objetos de forma durável e escalável?" in home.text
    assert "q-001" in home.text and "q-002" in home.text
    assert f"/sessao/{cid}/{M1}?item=q-001" in home.text and f"/sessao/{cid}/{M1}?item=q-002" in home.text
    assert "Vence hoje" in home.text
    assert "2" in home.text  # estatística de vencidos/respondidos

    target = client.get(f"/sessao/{cid}/{M1}?item=q-001")
    assert target.status_code == 200 and "Qual serviço da AWS executa código sem provisionar servidores?" in target.text

    archived = client.post(f"/cursos/{cid}/status", data={"status": "archived"}, follow_redirects=False)
    assert archived.status_code == 303 and "/cursos" in archived.headers["location"]
    home = client.get("/")
    # zero vencidos e nenhum bloco ativo: itens arquivados não aparecem
    assert "Nenhuma revisão vencida hoje" in home.text
    assert "Qual serviço da AWS executa código sem provisionar servidores?" not in home.text
    assert "Todos os módulos dos cursos ativos" in home.text
    listing = client.get("/cursos")
    assert "Arquivado" in listing.text and "Reativar" in listing.text
    course_page = client.get(f"/cursos/{cid}")
    assert "Este curso está arquivado" in course_page.text

    reactivated = client.post(f"/cursos/{cid}/status", data={"status": "active"}, follow_redirects=False)
    assert reactivated.status_code == 303
    home = client.get("/")
    assert "Qual serviço da AWS executa código sem provisionar servidores?" in home.text

    invalid_status = client.post(f"/cursos/{cid}/status", data={"status": "qualquer"}, follow_redirects=False)
    assert invalid_status.status_code == 303 and "error=" in invalid_status.headers["location"]


def test_corrupted_course_shows_friendly_errors(client, storage, clock):
    from tests.conftest import make_course

    cid = make_course(storage, clock, exam_draft(), mode="exam", title="Exam Corrompido")
    good = make_course(storage, clock, exam_draft("Outro Curso"), mode="exam", title="Outro Curso")
    (storage.course_dir(cid) / "roadmap.json").write_text("{ corrompido", encoding="utf-8")

    listing = client.get("/cursos")
    assert listing.status_code == 200
    assert "Não foi possível ler este curso" in listing.text and "Outro Curso" in listing.text

    course = client.get(f"/cursos/{cid}")
    assert course.status_code == 422
    assert "Dados inválidos" in course.text and "roadmap.json" in course.text

    # módulo de outro curso continua acessível; curso com itens corrompidos mostra erro amigável
    assert client.get(f"/cursos/{good}").status_code == 200
    items_path = storage.module_dir(good, M1) / "itens.json"
    items_path.write_text(json.dumps({"schema_version": 1, "items": [{"id": "q-001"}]}), encoding="utf-8")
    module = client.get(f"/cursos/{good}/modulos/{M1}")
    assert module.status_code == 422 and "Dados inválidos" in module.text
    # a página Hoje continua funcionando (ignora o módulo corrompido)
    assert client.get("/").status_code == 200

    assert client.get("/cursos/..%2F..%2Fetc").status_code == 404
    assert client.get("/cursos/CURSO-INVALIDO").status_code == 404


def test_state_persists_across_restart(settings, clock):
    client1 = TestClient(create_app(settings, now_fn=clock), base_url="http://127.0.0.1")
    cid = create_course_via_bridge(client1, exam_draft(), mode="exam", title="Exam Persistente")
    wrong = answer_objective(client1, cid, M1, "q-001", [0])
    attempt_id = attempt_id_from_location(wrong.headers["location"])
    client1.close()

    client2 = TestClient(create_app(settings, now_fn=clock), base_url="http://127.0.0.1")
    assert "Exam Persistente" in client2.get("/cursos").text
    session = client2.get(f"/sessao/{cid}/{M1}")
    assert session.status_code == 200
    assert "Qual serviço armazena objetos" in session.text  # q-001 não repete hoje
    feedback = client2.get(f"/tentativas/{attempt_id}")
    assert feedback.status_code == 200 and "Classifique o erro" in feedback.text
    client2.close()


def test_export_zip_over_http_contains_created_course(client):
    cid = create_course_via_bridge(client, exam_draft(), mode="exam", title="Exam Backup")
    export = client.get("/export")
    assert export.status_code == 200
    with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
        names = set(archive.namelist())
        assert f"cursos/{cid}/roadmap.json" in names
        assert f"cursos/{cid}/modulos/{M1}/itens.json" in names
        assert not any(".tarefas" in name for name in names)


def test_stray_course_folder_does_not_break_home_and_courses(client, storage):
    (storage.cursos_dir / "sem-roadmap").mkdir(parents=True, exist_ok=True)
    assert client.get("/").status_code == 200
    courses = client.get("/cursos")
    assert courses.status_code == 200 and "sem-roadmap" in courses.text
