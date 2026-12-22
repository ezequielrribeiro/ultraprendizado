"""Testes de CLI: --version, init, doctor e update (códigos de saída)."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from ultraprendizado import __version__
from ultraprendizado.cli import app
from ultraprendizado.envfile import parse_env_text

runner = CliRunner()


def _clear_env(monkeypatch):
    import os

    for key in list(os.environ):
        if key.startswith("ULTRAPRENDIZADO_") or key in ("GEMINI_API_KEY", "LLM_API_KEY"):
            monkeypatch.delenv(key, raising=False)


def test_cli_version_and_help():
    wide_env = {"COLUMNS": "140", "NO_COLOR": "1"}
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == f"ultraprendizado {__version__}"
    help_result = runner.invoke(app, ["--help"], env=wide_env)
    assert help_result.exit_code == 0
    for command in ("start", "list", "backup", "init", "doctor", "update", "conhecimento"):
        assert command in help_result.output
    update_help = runner.invoke(app, ["update", "--help"], env=wide_env)
    assert update_help.exit_code == 0
    for option in ("--check", "--dry-run", "--rollback", "--from", "--version"):
        assert option in update_help.output


def test_cli_init_is_idempotent_in_state_dir(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    home = tmp_path / "home"
    monkeypatch.setenv("ULTRAPRENDIZADO_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    first = runner.invoke(app, ["init"])
    assert first.exit_code == 0, first.output
    env_path = home / ".env"
    assert env_path.is_file()
    assert (home / "data" / "cursos").is_dir()
    assert "criado" in first.output
    stored = parse_env_text(env_path.read_text(encoding="utf-8"))
    assert stored["ULTRAPRENDIZADO_DATA_DIR"] == str(home / "data")
    env_path.write_text(env_path.read_text(encoding="utf-8") + "# marcador\n", encoding="utf-8")

    second = runner.invoke(app, ["init"])
    assert second.exit_code == 0
    assert "já existia" in second.output
    assert "# marcador" in env_path.read_text(encoding="utf-8")


def test_cli_doctor_ok_and_json(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    home = tmp_path / "home"
    monkeypatch.setenv("ULTRAPRENDIZADO_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["init"]).exit_code == 0

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert "Resultado: OK" in result.output
    assert "modo manual" in result.output

    as_json = runner.invoke(app, ["doctor", "--json"])
    assert as_json.exit_code == 0
    payload = json.loads(as_json.output)
    assert payload["schema"] == "ultraprendizado.doctor.v1"
    assert payload["ok"] is True
    assert payload["env_file"] == str(home / ".env")
    names = {item["name"] for item in payload["checks"]}
    assert {"python", "env_file", "config", "data_dir", "llm", "embeddings", "web"} <= names


def test_cli_doctor_reports_provider_and_embedding_errors(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    home = tmp_path / "home"
    home.mkdir()
    env_path = home / ".env"
    env_path.write_text(
        f"ULTRAPRENDIZADO_DATA_DIR={tmp_path / 'data'}\n"
        "ULTRAPRENDIZADO_LLM_PROVIDER=gemini\n"
        "ULTRAPRENDIZADO_EMBEDDING_PROVIDER=local\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ULTRAPRENDIZADO_HOME", str(home))
    monkeypatch.setattr("ultraprendizado.cli._has_module", lambda name: False)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["ok"] is False
    checks = {item["name"]: item for item in payload["checks"]}
    assert checks["llm"]["status"] == "error"
    assert checks["embeddings"]["status"] == "error"


def test_cli_update_check_exit_codes_with_local_bundle(tmp_path, monkeypatch):
    import hashlib

    _clear_env(monkeypatch)
    home = tmp_path / "home"
    monkeypatch.setenv("ULTRAPRENDIZADO_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    wheel = bundle / "ultraprendizado-9.9.9-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    installer = bundle / "install.ps1"
    installer.write_bytes(b"# script")
    manifest = {
        "schema": 1,
        "version": "9.9.9",
        "python": "3.12",
        "installer": "install.ps1",
        "installer_sha256": hashlib.sha256(b"# script").hexdigest(),
        "core": {"wheel": wheel.name, "sha256": hashlib.sha256(b"wheel").hexdigest()},
    }
    (bundle / "release.json").write_text(json.dumps(manifest), encoding="utf-8")

    check = runner.invoke(app, ["update", "--check", "--from", str(bundle)])
    assert check.exit_code == 2
    assert "atual:" in check.output and "9.9.9" in check.output

    mismatch = runner.invoke(app, ["update", "--version", "0.0.1", "--from", str(bundle)])
    assert mismatch.exit_code == 1
    assert "não corresponde" in mismatch.output or "aponta" in mismatch.output

    dry = runner.invoke(app, ["update", "--dry-run", "--from", str(bundle)])
    assert dry.exit_code == 0
    assert "atualizaria" in dry.output and "9.9.9" in dry.output
    assert not (home / "updates" / "9.9.9").exists()

    rollback = runner.invoke(app, ["update", "--rollback"])
    assert rollback.exit_code == 1
    assert "nenhuma versão anterior" in rollback.output
