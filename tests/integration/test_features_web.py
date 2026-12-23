"""Testes de integração das melhorias: exclusão, i18n, configurações, ingestão e progresso."""

from __future__ import annotations

import unicodedata

from fastapi.testclient import TestClient

from tests.conftest import FakeProvider, create_course_via_bridge, exam_draft, skill_draft
from ultraprendizado import __version__
from ultraprendizado.config import load_settings
from ultraprendizado.envfile import parse_env_text
from ultraprendizado.main import create_app


def _env_client(tmp_path, clock, monkeypatch, content: str = ""):
    for key in list(__import__("os").environ):
        if key.startswith("ULTRAPRENDIZADO_") or key in ("GEMINI_API_KEY", "LLM_API_KEY"):
            monkeypatch.delenv(key, raising=False)
    env_path = tmp_path / ".env"
    env_path.write_text(f"ULTRAPRENDIZADO_DATA_DIR={tmp_path / 'data'}\n{content}", encoding="utf-8")
    app = create_app(load_settings(env_path), now_fn=clock, env_file=env_path)
    return TestClient(app, base_url="http://127.0.0.1"), app, env_path


# ---------------------------------------------------------------------------
# Exclusão definitiva de cursos
# ---------------------------------------------------------------------------


def test_delete_course_page_requires_exact_title_and_removes_everything(client, app, storage, clock):
    cid = create_course_via_bridge(client, exam_draft(), mode="exam", title="Curso Excluir")
    roadmap = storage.load_roadmap(cid)
    mid = roadmap.modules[0].id

    # cria uma tarefa pendente ligada ao curso (modo manual)
    pending = client.post(f"/cursos/{cid}/modulos/{mid}/guia", follow_redirects=False)
    assert pending.status_code == 303 and pending.headers["location"].startswith("/tarefas/")
    assert len(storage.list_tasks()) == 1

    page = client.get(f"/cursos/{cid}/excluir")
    assert page.status_code == 200
    for fragment in (
        "Excluir curso",
        "irreversível",
        "Curso Excluir",
        'data-course-title="Curso Excluir"',
        "Excluir definitivamente",
        "Excluir curso",
        'data-delete-status aria-live="polite"',
        "O botão de exclusão é habilitado somente quando o título coincide.",
        'data-msg-mismatch="O título digitado não coincide com o título do curso."',
        'data-msg-match="Título confere. Você pode excluir."',
    ):
        assert fragment in page.text
    # o botão não nasce desabilitado no HTML: sem JS (ou com JS em cache antigo) o servidor ainda valida
    assert "data-delete-submit disabled" not in page.text
    assert "data-delete-submit" in page.text
    assert f"app.js?v={__version__}" in page.text
    assert f"style.css?v={__version__}" in page.text
    assert client.get("/static/app.js").headers["cache-control"] == "no-cache"
    assert "Curso Excluir" in client.get(f"/cursos/{cid}").text
    assert f'href="/cursos/{cid}/excluir"' in client.get("/cursos").text

    wrong = client.post(
        f"/cursos/{cid}/excluir",
        data={"confirm_title": "titulo errado"},
        follow_redirects=False,
    )
    assert wrong.status_code == 303
    assert f"/cursos/{cid}/excluir?error=" in wrong.headers["location"]
    assert storage.course_dir(cid).exists()
    assert len(storage.list_tasks()) == 1

    empty = client.post(f"/cursos/{cid}/excluir", data={"confirm_title": "  "}, follow_redirects=False)
    assert empty.status_code == 303 and storage.course_dir(cid).exists()

    deleted = client.post(
        f"/cursos/{cid}/excluir",
        data={"confirm_title": "  Curso   Excluir "},
        follow_redirects=False,
    )
    assert deleted.status_code == 303
    assert deleted.headers["location"].startswith("/cursos?notice=")
    assert not storage.course_dir(cid).exists()
    assert storage.list_course_ids() == []
    assert storage.list_tasks() == []
    assert client.get(f"/cursos/{cid}").status_code == 404
    assert client.get("/cursos").status_code == 200


def test_delete_course_not_found_returns_404(client):
    assert client.get("/cursos/nao-existe/excluir").status_code == 404
    assert client.post("/cursos/nao-existe/excluir", data={"confirm_title": "x"}).status_code == 404


def test_delete_course_server_comparison_normalizes_unicode_and_case(client, storage):
    title = "Programação Única"
    cid = create_course_via_bridge(client, skill_draft(), mode="skill", title=title)
    decomposed = unicodedata.normalize("NFD", title.upper())
    response = client.post(
        f"/cursos/{cid}/excluir",
        data={"confirm_title": f"  {decomposed}  "},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/cursos?notice=")
    assert not storage.course_dir(cid).exists()


# ---------------------------------------------------------------------------
# Tela de configurações: básica x avançadas e campos por provedor
# ---------------------------------------------------------------------------


def test_settings_page_has_basic_advanced_sections_and_provider_help(tmp_path, clock, monkeypatch):
    client, _app, _env = _env_client(tmp_path, clock, monkeypatch, "ULTRAPRENDIZADO_LLM_PROVIDER=gemini\n")
    page = client.get("/configuracoes")
    assert page.status_code == 200
    html = page.text
    for fragment in (
        "Configuração básica",
        "Configurações avançadas",
        "data-provider-select",
        'data-provider-panel="manual"',
        'data-provider-panel="gemini"',
        'data-provider-panel="openai_compat"',
        'data-provider-panel="ollama"',
        'data-provider-group="gemini openai_compat ollama"',
        'data-provider-group="gemini"',
        'data-provider-group="openai_compat"',
        'data-required-for="openai_compat"',
        "Manual Bridge (manual):",
        "Gemini nativo (gemini):",
        "OpenAI-compatible (openai_compat):",
        "Ollama local (ollama):",
        "Nome exato do modelo aceito pelo provedor",
        "Chave de API do Google AI Studio",
        "Enviada como Bearer token",
        "Tempo máximo de espera de cada chamada",
        "Sobrescreve o endpoint padrão do provedor",
        "<details",
        'id="advanced-settings"',
    ):
        assert fragment in html, fragment
    # básica traz só o provedor; demais seções vêm depois das avançadas
    assert html.index("Configuração básica") < html.index("Provedor de IA") < html.index("Configurações avançadas")
    assert html.index("Configurações avançadas") < html.index("Servidor")
    assert html.index("Configurações avançadas") < html.index("Ingestão de material e tarefas")
    assert html.index("Configurações avançadas") < html.index("Base de conhecimento")
    # todos os campos seguem presentes no DOM para o JS alternar
    for field in ("host", "port", "data_dir", "llm_provider", "llm_model", "llm_base_url", "knowledge_top_k"):
        assert f'name="{field}"' in html
    assert "<script" in html and "app.js" in html


def test_settings_hidden_provider_fields_are_preserved_when_omitted(tmp_path, clock, monkeypatch):
    content = (
        "ULTRAPRENDIZADO_LLM_PROVIDER=openai_compat\n"
        "ULTRAPRENDIZADO_LLM_MODEL=gpt-4o-mini\n"
        "ULTRAPRENDIZADO_LLM_BASE_URL=https://api.exemplo.com/v1\n"
        "ULTRAPRENDIZADO_LLM_API_KEY=SEGREDO-PRESERVAR\n"
    )
    client, app, env_path = _env_client(tmp_path, clock, monkeypatch, content)
    # simula o formulário com os campos do provedor ocultos/desabilitados (não enviados)
    response = client.post(
        "/configuracoes",
        data={"llm_provider": "manual"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    stored = parse_env_text(env_path.read_text(encoding="utf-8"))
    assert stored["ULTRAPRENDIZADO_LLM_PROVIDER"] == "manual"
    assert stored["ULTRAPRENDIZADO_LLM_MODEL"] == "gpt-4o-mini"
    assert stored["ULTRAPRENDIZADO_LLM_BASE_URL"] == "https://api.exemplo.com/v1"
    assert stored["ULTRAPRENDIZADO_LLM_API_KEY"] == "SEGREDO-PRESERVAR"
    assert app.state.settings.llm_api_key == "SEGREDO-PRESERVAR"


# ---------------------------------------------------------------------------
# Orientação no novo curso
# ---------------------------------------------------------------------------


def test_new_course_guidance_about_summarized_material(client):
    page = client.get("/novo")
    assert page.status_code == 200
    html = page.text
    for fragment in (
        "Use um documento resumido.",
        "ementa de matéria",
        "programa/cronograma de curso",
        "edital resumido",
        "consomem mais tokens",
        "materiais complementares",
        "seção &#34;Conhecimento&#34;",
        "depois de criar o curso",
    ):
        assert fragment in html, fragment


# ---------------------------------------------------------------------------
# Internacionalização na interface
# ---------------------------------------------------------------------------


def test_language_switch_cookie_and_english_pages(app, client, storage, clock):
    switched = client.post("/idioma", data={"lang": "en-US", "next": "/cursos"}, follow_redirects=False)
    assert switched.status_code == 303 and switched.headers["location"] == "/cursos"
    assert "ultraprendizado_lang=en-US" in switched.headers["set-cookie"]

    courses = client.get("/cursos")
    assert courses.status_code == 200
    assert '<html lang="en-US">' in courses.text
    assert "Courses" in courses.text and "New course" in courses.text
    assert "You have no courses yet." in courses.text

    home = client.get("/")
    assert "Today" in home.text and "Start with your first course" in home.text

    client.post("/idioma", data={"lang": "pt-BR", "next": "/cursos"}, follow_redirects=False)
    assert "Configurações" in client.get("/configuracoes").text

    # idioma inválido cai no padrão e não redireciona para fora
    bad = client.post("/idioma", data={"lang": "xx", "next": "https://evil.example"}, follow_redirects=False)
    assert bad.status_code == 303 and bad.headers["location"] == "/"
    assert "ultraprendizado_lang=pt-BR" in bad.headers["set-cookie"]


def test_accept_language_negotiation_and_english_flow(app, storage, clock):
    client = TestClient(app, headers={"accept-language": "en-US,en;q=0.9"}, base_url="http://127.0.0.1")
    home = client.get("/")
    assert '<html lang="en-US">' in home.text and "What is your next study action?" in home.text
    assert "Configurações" not in home.text

    page = client.get("/novo")
    assert "New course" in page.text and "Use a summarized document." in page.text
    assert "Geração do blueprint" not in page.text

    cid = create_course_via_bridge(client, skill_draft(), mode="skill", title="English Course")
    roadmap = storage.load_roadmap(cid)
    mid = roadmap.modules[0].id
    course = client.get(f"/cursos/{cid}")
    assert course.status_code == 200 and "Meta-learning blueprint" in course.text and "Modules" in course.text
    module = client.get(f"/cursos/{cid}/modulos/{mid}")
    assert module.status_code == 200 and "Study items" in module.text and "Concise guide" in module.text
    session = client.get(f"/sessao/{cid}/{mid}")
    assert session.status_code == 200 and "How it works" in session.text
    knowledge = client.get(f"/cursos/{cid}/conhecimento")
    assert knowledge.status_code == 200
    assert "Knowledge base" in knowledge.text and "Sources" in knowledge.text and "Notebook" in knowledge.text
    search = client.get(f"/cursos/{cid}/conhecimento/busca")
    assert search.status_code == 200 and "Search the knowledge base" in search.text
    settings_page = client.get("/configuracoes")
    assert settings_page.status_code == 200 and "Basic settings" in settings_page.text
    delete_page = client.get(f"/cursos/{cid}/excluir")
    assert delete_page.status_code == 200 and "Delete permanently" in delete_page.text


def test_manual_prompt_is_generated_in_selected_language(app, storage, clock):
    client = TestClient(app, headers={"accept-language": "en-US"}, base_url="http://127.0.0.1")
    response = client.post(
        "/novo",
        data={"mode": "exam", "title": "Exame EN", "objective": "Pass the exam", "daily_minutes": "30"},
        follow_redirects=False,
    )
    assert response.status_code == 303 and response.headers["location"].startswith("/tarefas/")
    task = storage.list_tasks()[0]
    assert "Respond ONLY with a single valid JSON object" in task.prompt
    assert "EXAM MODE" in task.prompt
    assert "MODO EXAM" not in task.prompt


# ---------------------------------------------------------------------------
# Mensagens de andamento nas chamadas ao modelo
# ---------------------------------------------------------------------------


def test_progress_messages_only_when_ai_is_active(app, client, storage):
    fresh = client.get("/novo")
    assert "Geração do blueprint em andamento" not in fresh.text
    assert 'id="progress-overlay"' in fresh.text

    provider = FakeProvider([], name="gemini")
    app.state.tasks.provider = provider
    page = client.get("/novo")
    assert 'data-progress="Geração do blueprint em andamento, aguarde..."' in page.text

    app.state.tasks.provider = None
    cid = create_course_via_bridge(client, skill_draft(), mode="skill", title="Curso Progresso")
    roadmap = storage.load_roadmap(cid)
    mid = roadmap.modules[0].id
    app.state.tasks.provider = provider

    module = client.get(f"/cursos/{cid}/modulos/{mid}")
    assert "Geração do guia enxuto em andamento, aguarde..." in module.text

    items = storage.load_items(cid, mid)
    open_item = next(item for item in items if not item.is_objective)
    session = client.get(f"/sessao/{cid}/{mid}?item={open_item.id}")
    assert "Avaliação da resposta em andamento, aguarde..." in session.text
    assert "data-progress=" in session.text

    app.state.knowledge.add_source(
        cid,
        title="Aula 1",
        text="Lambda é um serviço serverless que escala automaticamente sob demanda.",
    )
    search = client.get(f"/cursos/{cid}/conhecimento/busca?q=Lambda")
    assert search.status_code == 200
    assert "Respondendo à consulta com a base de conhecimento, aguarde..." in search.text

    # em modo manual, nenhum overlay de chamada ao modelo é marcado
    app.state.tasks.provider = None
    manual_session = client.get(f"/sessao/{cid}/{mid}?item={open_item.id}")
    assert "Avaliação da resposta em andamento" not in manual_session.text
    manual_search = client.get(f"/cursos/{cid}/conhecimento/busca?q=Lambda")
    assert "Respondendo à consulta com a base de conhecimento" not in manual_search.text
