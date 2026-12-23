"""Testes de proteção contra CSRF, DNS rebinding e Host forjado na interface web."""

from __future__ import annotations

from fastapi.testclient import TestClient

from ultraprendizado.config import load_settings
from ultraprendizado.envfile import parse_env_text
from ultraprendizado.main import create_app


def _clear_env(monkeypatch):
    import os

    for key in list(os.environ):
        if key.startswith("ULTRAPRENDIZADO_") or key in ("GEMINI_API_KEY", "LLM_API_KEY"):
            monkeypatch.delenv(key, raising=False)


def _client(tmp_path, clock, monkeypatch):
    _clear_env(monkeypatch)
    env_path = tmp_path / ".env"
    env_path.write_text("ULTRAPRENDIZADO_LLM_PROVIDER=manual\n", encoding="utf-8")
    settings = load_settings(env_path)
    app = create_app(settings, now_fn=clock, env_file=env_path)
    return TestClient(app, base_url="http://127.0.0.1"), env_path


def test_cross_site_post_cannot_change_settings(tmp_path, clock, monkeypatch):
    client, env_path = _client(tmp_path, clock, monkeypatch)
    payload = {
        "llm_provider": "openai_compat",
        "llm_base_url": "https://evil.example/v1",
        "llm_model": "capture",
    }

    by_origin = client.post("/configuracoes", data=payload, headers={"origin": "https://evil.example"})
    assert by_origin.status_code == 403
    by_fetch = client.post("/configuracoes", data=payload, headers={"sec-fetch-site": "cross-site"})
    assert by_fetch.status_code == 403
    by_null_origin = client.post("/configuracoes", data=payload, headers={"origin": "null"})
    assert by_null_origin.status_code == 403
    assert parse_env_text(env_path.read_text(encoding="utf-8"))["ULTRAPRENDIZADO_LLM_PROVIDER"] == "manual"

    allowed = client.post(
        "/configuracoes",
        data=payload,
        headers={"origin": "http://127.0.0.1", "sec-fetch-site": "same-origin"},
        follow_redirects=False,
    )
    assert allowed.status_code == 303
    assert parse_env_text(env_path.read_text(encoding="utf-8"))["ULTRAPRENDIZADO_LLM_PROVIDER"] == "openai_compat"


def test_foreign_host_header_is_rejected(tmp_path, clock, monkeypatch):
    client, _env_path = _client(tmp_path, clock, monkeypatch)
    assert client.get("/", headers={"host": "evil.example:8000"}).status_code == 400
    assert client.get("/", headers={"host": "localhost:8000"}).status_code == 200
    assert client.get("/", headers={"host": "127.0.0.1:8000"}).status_code == 200
    rejected_post = client.post(
        "/idioma",
        data={"lang": "en-US", "next": "/"},
        headers={"host": "evil.example:8000"},
        follow_redirects=False,
    )
    assert rejected_post.status_code == 400


def test_cross_site_post_cannot_trigger_state_changes(tmp_path, clock, monkeypatch):
    client, _env_path = _client(tmp_path, clock, monkeypatch)
    response = client.post(
        "/idioma",
        data={"lang": "en-US", "next": "/"},
        headers={"origin": "https://evil.example"},
        follow_redirects=False,
    )
    assert response.status_code == 403
