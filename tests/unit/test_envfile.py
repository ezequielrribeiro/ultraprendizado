"""Testes da leitura/gravação incremental do arquivo .env."""

from __future__ import annotations

from ultraprendizado.envfile import (
    format_env_value,
    parse_env_text,
    update_env_text,
    write_env_file,
)


def test_parse_env_text_handles_comments_quotes_and_escapes():
    text = (
        "# comentario\n"
        "A=simples\n"
        "B='com espacos # e $dollar'\n"
        'C="linha1\\nlinha2 \\"aspas\\""\n'
        "export D=valor\n"
        "E=valor # comentario inline\n"
        "VAZIO=\n"
    )
    values = parse_env_text(text)
    assert values["A"] == "simples"
    assert values["B"] == "com espacos # e $dollar"
    assert values["C"] == 'linha1\nlinha2 "aspas"'
    assert values["D"] == "valor"
    assert values["E"] == "valor"
    assert values["VAZIO"] == ""


def test_format_env_value_quotes_only_when_needed():
    assert format_env_value("127.0.0.1") == "127.0.0.1"
    assert format_env_value("https://api.openai.com/v1") == "https://api.openai.com/v1"
    assert format_env_value("") == ""
    assert format_env_value("com espaco").startswith("'")
    assert format_env_value("a#b").startswith("'")
    assert format_env_value("chave$com$dollar").startswith("'")
    assert format_env_value('com "aspas"') == "'com \"aspas\"'"
    assert format_env_value("linha1\nlinha2").startswith('"')


def test_update_env_text_preserves_comments_unknown_keys_and_order():
    original = (
        "# cabecalho\n"
        "DESCONHECIDA=manter\n"
        "\n"
        "ULTRAPRENDIZADO_PORT=8000\n"
        "# comentario no meio\n"
        "OUTRA=1\n"
        "ULTRAPRENDIZADO_LLM_MODEL=antigo\n"
    )
    updated = update_env_text(
        original,
        {
            "ULTRAPRENDIZADO_PORT": "9000",
            "ULTRAPRENDIZADO_LLM_MODEL": "novo modelo",
            "ULTRAPRENDIZADO_GEMINI_API_KEY": "segredo#123",
        },
    )
    assert "# cabecalho" in updated
    assert "DESCONHECIDA=manter" in updated
    assert "# comentario no meio" in updated
    assert "OUTRA=1" in updated
    lines = updated.splitlines()
    assert lines.index("ULTRAPRENDIZADO_PORT=9000") < lines.index("OUTRA=1")
    assert "ULTRAPRENDIZADO_LLM_MODEL='novo modelo'" in lines
    assert "ULTRAPRENDIZADO_GEMINI_API_KEY='segredo#123'" in lines
    assert lines[-1].startswith("ULTRAPRENDIZADO_GEMINI_API_KEY=")
    assert updated.endswith("\n")


def test_update_env_text_preserves_crlf_and_removes_when_asked():
    original = "A=1\r\nB=2\r\n"
    updated = update_env_text(original, {"A": "3"}, remove=["B"])
    assert updated == "A=3\r\n"


def test_write_env_file_is_atomic_and_reports_changes(tmp_path):
    path = tmp_path / ".env"
    assert not path.exists()
    changed = write_env_file(path, {"ULTRAPRENDIZADO_PORT": "8001", "ULTRAPRENDIZADO_HOST": "127.0.0.1"})
    assert changed is True
    assert parse_env_text(path.read_text(encoding="utf-8")) == {
        "ULTRAPRENDIZADO_PORT": "8001",
        "ULTRAPRENDIZADO_HOST": "127.0.0.1",
    }
    same = write_env_file(path, {"ULTRAPRENDIZADO_PORT": "8001", "ULTRAPRENDIZADO_HOST": "127.0.0.1"})
    assert same is False
    path.write_text("# comentario\nULTRAPRENDIZADO_PORT=8001\n", encoding="utf-8")
    write_env_file(path, {"ULTRAPRENDIZADO_PORT": "8002"})
    content = path.read_text(encoding="utf-8")
    assert "# comentario" in content and "ULTRAPRENDIZADO_PORT=8002" in content
    assert not list(tmp_path.glob(".env-*.tmp"))
