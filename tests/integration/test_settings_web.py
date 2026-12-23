"""Testes de integração da tela /configuracoes."""

from __future__ import annotations

from fastapi.testclient import TestClient

from ultraprendizado.config import load_settings
from ultraprendizado.envfile import parse_env_text
from ultraprendizado.main import create_app
from ultraprendizado.settings_form import display_values, has_secret


def _clear_env(monkeypatch):
    import os

    for key in list(os.environ):
        if key.startswith("ULTRAPRENDIZADO_") or key in ("GEMINI_API_KEY", "LLM_API_KEY"):
            monkeypatch.delenv(key, raising=False)


def _client(tmp_path, clock, monkeypatch, env_content: str | None = None):
    _clear_env(monkeypatch)
    env_path = tmp_path / ".env"
    if env_content is not None:
        env_path.write_text(env_content, encoding="utf-8")
    settings = load_settings(env_path)
    app = create_app(settings, now_fn=clock, env_file=env_path)
    return TestClient(app, base_url="http://127.0.0.1"), app, env_path


def _form_data(settings, **overrides):
    data = display_values(settings)
    data.pop("gemini_api_key", None)
    data.pop("llm_api_key", None)
    if settings.knowledge_in_llm:
        data["knowledge_in_llm"] = "true"
    else:
        data.pop("knowledge_in_llm", None)
    data.update(overrides)
    return data


def test_settings_page_renders_fields_and_masks_secrets(tmp_path, clock, monkeypatch):
    data_dir = tmp_path / "data"
    secret = "SEGREDO-GEMINI-NAO-EXPOR-123"
    content = (
        "# comentario preservado\n"
        f"ULTRAPRENDIZADO_DATA_DIR={data_dir}\n"
        "ULTRAPRENDIZADO_LLM_PROVIDER=gemini\n"
        "ULTRAPRENDIZADO_LLM_MODEL=gemini-2.5-flash\n"
        f"ULTRAPRENDIZADO_GEMINI_API_KEY={secret}\n"
    )
    client, app, env_path = _client(tmp_path, clock, monkeypatch, content)
    response = client.get("/configuracoes")
    assert response.status_code == 200
    assert "Configurações" in response.text
    assert str(env_path) in response.text
    assert secret not in response.text
    assert "configurada" in response.text
    for field in ("host", "port", "data_dir", "llm_provider", "knowledge_top_k", "embedding_provider"):
        assert f'name="{field}"' in response.text
    assert 'href="/configuracoes"' in client.get("/").text


def test_save_settings_writes_env_preserves_content_and_applies_live(tmp_path, clock, monkeypatch):
    data_dir = tmp_path / "data"
    content = (
        "# comentario preservado\n"
        "OUTRA_CHAVE=manter\n"
        f"ULTRAPRENDIZADO_DATA_DIR={data_dir}\n"
        "ULTRAPRENDIZADO_LLM_PROVIDER=manual\n"
        "ULTRAPRENDIZADO_KNOWLEDGE_TOP_K=6\n"
    )
    client, app, env_path = _client(tmp_path, clock, monkeypatch, content)
    settings = app.state.settings
    data = _form_data(
        settings,
        llm_provider="gemini",
        llm_model="gemini-2.5-flash",
        gemini_api_key="NOVA-CHAVE-123",
        knowledge_top_k="9",
        knowledge_chunk_size="1000",
        knowledge_chunk_overlap="200",
        task_ttl_days="10",
        max_upload_mb="25",
    )
    data.pop("knowledge_in_llm", None)
    response = client.post("/configuracoes", data=data, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/configuracoes?notice=")

    text = env_path.read_text(encoding="utf-8")
    assert "# comentario preservado" in text
    assert "OUTRA_CHAVE=manter" in text
    stored = parse_env_text(text)
    assert stored["ULTRAPRENDIZADO_LLM_PROVIDER"] == "gemini"
    assert stored["ULTRAPRENDIZADO_LLM_MODEL"] == "gemini-2.5-flash"
    assert stored["ULTRAPRENDIZADO_GEMINI_API_KEY"] == "NOVA-CHAVE-123"
    assert stored["ULTRAPRENDIZADO_KNOWLEDGE_TOP_K"] == "9"
    assert stored["ULTRAPRENDIZADO_KNOWLEDGE_IN_LLM"] == "false"

    assert app.state.settings.llm_provider == "gemini"
    assert app.state.settings.knowledge_top_k == 9
    assert app.state.tasks.provider is not None
    assert app.state.tasks.provider.name == "gemini"
    assert app.state.tasks.ttl_days == 10
    assert app.state.knowledge.top_k == 9
    assert app.state.knowledge.chunk_size == 1000
    assert app.state.knowledge.chunk_overlap == 200
    assert app.state.knowledge.max_upload_mb == 25

    page = client.get(response.headers["location"])
    assert page.status_code == 200
    assert "Configurações salvas." in page.text
    assert "NOVA-CHAVE-123" not in page.text


def test_blank_secret_keeps_existing_and_remove_clears_it(tmp_path, clock, monkeypatch):
    data_dir = tmp_path / "data"
    content = (
        f"ULTRAPRENDIZADO_DATA_DIR={data_dir}\n"
        "ULTRAPRENDIZADO_LLM_PROVIDER=gemini\n"
        "ULTRAPRENDIZADO_LLM_MODEL=gemini-2.5-flash\n"
        "ULTRAPRENDIZADO_GEMINI_API_KEY=MANTER-CHAVE\n"
    )
    client, app, env_path = _client(tmp_path, clock, monkeypatch, content)
    settings = app.state.settings
    data = _form_data(settings, llm_provider="gemini", llm_model="gemini-2.5-flash", max_upload_mb="20")
    data.pop("knowledge_in_llm", None)
    response = client.post("/configuracoes", data=data, follow_redirects=False)
    assert response.status_code == 303
    stored = parse_env_text(env_path.read_text(encoding="utf-8"))
    assert stored["ULTRAPRENDIZADO_GEMINI_API_KEY"] == "MANTER-CHAVE"
    assert stored["ULTRAPRENDIZADO_MAX_UPLOAD_MB"] == "20"

    settings = app.state.settings
    data = _form_data(
        settings,
        llm_provider="manual",
        gemini_api_key="",
        remove_gemini_api_key="true",
    )
    data.pop("knowledge_in_llm", None)
    response = client.post("/configuracoes", data=data, follow_redirects=False)
    assert response.status_code == 303
    stored = parse_env_text(env_path.read_text(encoding="utf-8"))
    assert stored["ULTRAPRENDIZADO_GEMINI_API_KEY"] == ""
    assert not has_secret(app.state.settings, "gemini_api_key")
    assert app.state.tasks.provider is None or app.state.tasks.provider.name == "manual"


def test_invalid_settings_return_400_and_do_not_write_file(tmp_path, clock, monkeypatch):
    data_dir = tmp_path / "data"
    content = f"ULTRAPRENDIZADO_DATA_DIR={data_dir}\n"
    client, app, env_path = _client(tmp_path, clock, monkeypatch, content)
    before = env_path.read_text(encoding="utf-8")
    settings = app.state.settings
    data = _form_data(settings, port="99999", host="0.0.0.0")
    response = client.post("/configuracoes", data=data)
    assert response.status_code == 400
    assert "Porta" in response.text
    assert env_path.read_text(encoding="utf-8") == before

    data = _form_data(app.state.settings, llm_provider="invalido")
    response = client.post("/configuracoes", data=data)
    assert response.status_code == 400
    assert "Provedor de IA" in response.text
    assert env_path.read_text(encoding="utf-8") == before

    data = _form_data(app.state.settings, knowledge_chunk_size="800", knowledge_chunk_overlap="500")
    response = client.post("/configuracoes", data=data)
    assert response.status_code == 400
    assert "Sobreposição do chunk" in response.text


def test_restart_required_fields_show_notice_and_keep_running_storage(tmp_path, clock, monkeypatch):
    data_dir = tmp_path / "data"
    content = f"ULTRAPRENDIZADO_DATA_DIR={data_dir}\nULTRAPRENDIZADO_PORT=8000\n"
    client, app, env_path = _client(tmp_path, clock, monkeypatch, content)
    storage_before = app.state.storage
    settings = app.state.settings
    new_dir = tmp_path / "outra-data"
    data = _form_data(settings, port="9001", host="0.0.0.0", data_dir=str(new_dir))
    response = client.post("/configuracoes", data=data, follow_redirects=False)
    assert response.status_code == 303
    stored = parse_env_text(env_path.read_text(encoding="utf-8"))
    assert stored["ULTRAPRENDIZADO_PORT"] == "9001"
    assert stored["ULTRAPRENDIZADO_HOST"] == "0.0.0.0"
    assert stored["ULTRAPRENDIZADO_DATA_DIR"] == str(new_dir)
    assert app.state.storage is storage_before
    page = client.get(response.headers["location"])
    assert "Reinicie o servidor para aplicar" in page.text
    assert "Porta" in page.text and "Host" in page.text


def test_embedding_change_warns_reindex(tmp_path, clock, monkeypatch):
    data_dir = tmp_path / "data"
    client, app, env_path = _client(
        tmp_path, clock, monkeypatch, f"ULTRAPRENDIZADO_DATA_DIR={data_dir}\n"
    )
    settings = app.state.settings
    data = _form_data(
        settings,
        embedding_provider="local",
        embedding_model="BAAI/bge-m3",
        embedding_device="cpu",
    )
    response = client.post("/configuracoes", data=data, follow_redirects=False)
    assert response.status_code == 303
    page = client.get(response.headers["location"])
    assert "reindexe a base de conhecimento" in page.text
    assert app.state.knowledge.embedder is not None
    assert app.state.knowledge.embedder.name == "local"
    assert parse_env_text(env_path.read_text(encoding="utf-8"))["ULTRAPRENDIZADO_EMBEDDING_PROVIDER"] == "local"


def test_os_env_override_is_reported_in_page(tmp_path, clock, monkeypatch):
    data_dir = tmp_path / "data"
    client, app, env_path = _client(
        tmp_path, clock, monkeypatch, f"ULTRAPRENDIZADO_DATA_DIR={data_dir}\nULTRAPRENDIZADO_PORT=8000\n"
    )
    monkeypatch.setenv("ULTRAPRENDIZADO_PORT", "9999")
    client.close()
    refreshed = TestClient(
        create_app(load_settings(env_path), now_fn=clock, env_file=env_path), base_url="http://127.0.0.1"
    )
    page = refreshed.get("/configuracoes")
    assert page.status_code == 200
    assert "têm precedência sobre o" in page.text
    assert "Porta" in page.text
    assert 'value="9999"' in page.text


def test_settings_locked_without_env_file(settings, clock):
    app = create_app(settings, now_fn=clock)
    client = TestClient(app, base_url="http://127.0.0.1")
    page = client.get("/configuracoes")
    assert page.status_code == 200
    assert "não está associada" in page.text
    response = client.post("/configuracoes", data={}, follow_redirects=False)
    assert response.status_code == 400
    assert "não é possível salvar" in response.text
