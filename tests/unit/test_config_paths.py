"""Testes de resolução do .env, state dir e init."""

from __future__ import annotations

from ultraprendizado.config import (
    Settings,
    init_state,
    load_settings,
    resolve_env_file,
    state_dir,
)
from ultraprendizado.envfile import write_env_file


def test_resolve_env_file_precedence(tmp_path, monkeypatch):
    explicit = tmp_path / "explicito.env"
    assert resolve_env_file(explicit, cwd=tmp_path) == explicit

    monkeypatch.setenv("ULTRAPRENDIZADO_ENV_FILE", str(tmp_path / "override.env"))
    assert resolve_env_file(cwd=tmp_path) == tmp_path / "override.env"
    monkeypatch.delenv("ULTRAPRENDIZADO_ENV_FILE")

    home = tmp_path / "home"
    monkeypatch.setenv("ULTRAPRENDIZADO_HOME", str(home))
    assert resolve_env_file(cwd=tmp_path) == home / ".env"

    # compatibilidade: sem state dir inicializada, usa o .env do diretório atual
    (tmp_path / ".env").write_text("ULTRAPRENDIZADO_PORT=8123\n", encoding="utf-8")
    assert resolve_env_file(cwd=tmp_path) == tmp_path / ".env"

    # com state dir inicializada, diretório comum não sequestra o .env
    home.mkdir(parents=True)
    (home / ".env").write_text("ULTRAPRENDIZADO_PORT=9000\n", encoding="utf-8")
    assert resolve_env_file(cwd=tmp_path) == home / ".env"

    # checkout do próprio projeto continua usando o .env local (desenvolvimento)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "ultraprendizado"\n', encoding="utf-8")
    assert resolve_env_file(cwd=tmp_path) == tmp_path / ".env"


def test_state_dir_uses_home_override(tmp_path, monkeypatch):
    monkeypatch.setenv("ULTRAPRENDIZADO_HOME", str(tmp_path / "estado"))
    assert state_dir() == tmp_path / "estado"


def test_load_settings_reads_env_file_and_records_path(tmp_path, monkeypatch):
    monkeypatch.delenv("ULTRAPRENDIZADO_PORT", raising=False)
    monkeypatch.delenv("ULTRAPRENDIZADO_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("ULTRAPRENDIZADO_LLM_MODEL", raising=False)
    path = tmp_path / ".env"
    path.write_text(
        "ULTRAPRENDIZADO_PORT=8123\n"
        "ULTRAPRENDIZADO_LLM_PROVIDER=gemini\n"
        "ULTRAPRENDIZADO_LLM_MODEL='modelo de teste'\n",
        encoding="utf-8",
    )
    settings = load_settings(path)
    assert settings.port == 8123
    assert settings.llm_provider == "gemini"
    assert settings.llm_model == "modelo de teste"
    assert settings.env_file_path == path
    assert Settings(_env_file=None).env_file_path is None


def test_env_file_roundtrips_special_values_through_settings(tmp_path, monkeypatch):
    for key in list(__import__("os").environ):
        if key.startswith("ULTRAPRENDIZADO_"):
            monkeypatch.delenv(key, raising=False)
    path = tmp_path / ".env"
    write_env_file(
        path,
        {
            "ULTRAPRENDIZADO_LLM_MODEL": "modelo com $dollar # e espaco",
            "ULTRAPRENDIZADO_GEMINI_API_KEY": "abc$def#ghi",
            "ULTRAPRENDIZADO_PORT": "8111",
        },
    )
    settings = load_settings(path)
    assert settings.llm_model == "modelo com $dollar # e espaco"
    assert settings.gemini_api_key == "abc$def#ghi"
    assert settings.port == 8111


def test_init_state_creates_dirs_and_env_without_overwriting(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("ULTRAPRENDIZADO_HOME", str(home))
    monkeypatch.delenv("ULTRAPRENDIZADO_ENV_FILE", raising=False)
    env_path, created = init_state()
    assert created is True
    assert env_path == home / ".env"
    assert (home / "data" / "cursos").is_dir()
    assert (home / "data" / ".tarefas").is_dir()
    content = env_path.read_text(encoding="utf-8")
    assert str(home / "data") in content
    assert "ULTRAPRENDIZADO_LLM_PROVIDER=manual" in content
    env_path.write_text(content + "# personalizado\n", encoding="utf-8")

    env_path_again, created_again = init_state()
    assert created_again is False
    assert env_path_again == env_path
    assert "# personalizado" in env_path.read_text(encoding="utf-8")
