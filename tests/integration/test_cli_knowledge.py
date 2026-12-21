import json

from typer.testing import CliRunner

from tests.conftest import exam_draft, make_course
from ultraprendizado.cli import app
from ultraprendizado.core.knowledge.notes import note_filename
from ultraprendizado.core.knowledge.service import KnowledgeService
from ultraprendizado.core.storage import Storage

runner = CliRunner()

CID = "curso-cli-kb"
LAMBDA_SRC = (
    "O Amazon Lambda oferece computação sem servidor e executa funções sob demanda. "
    "Para segurança, use papéis do IAM com permissão mínima."
)
SEC_SRC = "O Security Group é stateful e o Network ACL é stateless. Use o AWS KMS para criptografia e MFA."


def seed(tmp_path, monkeypatch, clock):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("ULTRAPRENDIZADO_DATA_DIR", str(data_dir))
    storage = Storage(data_dir)
    cid = make_course(storage, clock, exam_draft(), mode="exam", title="Curso CLI KB")
    kb = KnowledgeService(storage, now_fn=clock, chunk_size=200, chunk_overlap=40)
    kb.add_source(
        cid, title="Aula 1 — Lambda", text=LAMBDA_SRC, module_id="01-fundamentos-e-arquitetura", section="Fundamentos"
    )
    kb.add_source(cid, title="Aula 3 — Segurança", text=SEC_SRC, module_id="02-seguranca", section="Segurança")
    kb.create_note(cid, title="Resumo de Lambda", kind="resumo", body="Lambda é serverless. Palavra única: xilofone.")
    return storage, kb, cid


def test_cli_conhecimento_help_lists_subcommands():
    result = runner.invoke(app, ["conhecimento", "--help"])
    assert result.exit_code == 0
    for command in ("status", "buscar", "reindexar", "verificar"):
        assert command in result.output
    assert "conhecimento" in runner.invoke(app, ["--help"]).output


def test_cli_conhecimento_status(tmp_path, monkeypatch, clock):
    _storage, _kb, cid = seed(tmp_path, monkeypatch, clock)
    result = runner.invoke(app, ["conhecimento", "status", "--curso", cid])
    assert result.exit_code == 0, result.output
    assert f"== {cid} ==" in result.output
    assert "fontes=2 notas=1 chunks=" in result.output
    assert "modo=lexical (BM25)" in result.output
    assert "desatualizado=nao" in result.output
    assert "modelo_configurado=-" in result.output

    all_courses = runner.invoke(app, ["conhecimento", "status"])
    assert all_courses.exit_code == 0 and f"== {cid} ==" in all_courses.output

    missing = runner.invoke(app, ["conhecimento", "status", "--curso", "nao-existe"])
    assert missing.exit_code == 0
    assert "erro:" in missing.output

    # conteúdo editado à mão -> status mostra desatualizado/alterados
    content = _storage.course_dir(cid) / "conhecimento" / "fontes" / "src-0001" / "conteudo.md"
    content.write_text(content.read_text(encoding="utf-8") + "\nPalavra nova: jabuticaba.", encoding="utf-8")
    stale = runner.invoke(app, ["conhecimento", "status", "--curso", cid])
    assert "desatualizado=sim" in stale.output and "alterados: src-0001" in stale.output


def test_cli_conhecimento_buscar_texto_e_json(tmp_path, monkeypatch, clock):
    _storage, _kb, cid = seed(tmp_path, monkeypatch, clock)
    text = runner.invoke(app, ["conhecimento", "buscar", "computação sem servidor", "--curso", cid])
    assert text.exit_code == 0, text.output
    assert "modo=lexical" in text.output
    assert "[F1] Aula 1 — Lambda" in text.output
    assert "Amazon Lambda oferece computação sem servidor" in text.output

    as_json = runner.invoke(app, ["conhecimento", "buscar", "xilofone", "--curso", cid, "--json"])
    assert as_json.exit_code == 0, as_json.output
    payload = json.loads(as_json.output)
    assert payload["mode_used"] == "lexical" and payload["query"] == "xilofone"
    assert len(payload["hits"]) == 1
    hit = payload["hits"][0]
    assert hit["ref"] == "N1" and hit["doc_kind"] == "nota" and hit["citation"].startswith("Nota: Resumo de Lambda")
    assert hit["lexical_rank"] == 0 and hit["semantic_rank"] is None

    only_notes = runner.invoke(app, ["conhecimento", "buscar", "lambda", "--curso", cid, "--tipo", "nota", "--json"])
    payload = json.loads(only_notes.output)
    assert payload["hits"] and all(item["doc_kind"] == "nota" for item in payload["hits"])

    with_module = runner.invoke(
        app,
        ["conhecimento", "buscar", "segurança", "--curso", cid, "--modulo", "02-seguranca", "--top-k", "1", "--json"],
    )
    payload = json.loads(with_module.output)
    assert len(payload["hits"]) <= 1 and payload["hits"][0]["doc_id"] == "src-0002"

    none = runner.invoke(app, ["conhecimento", "buscar", "palavraquenaoexiste", "--curso", cid])
    assert none.exit_code == 0 and "Nenhum trecho encontrado." in none.output

    bad_tipo = runner.invoke(app, ["conhecimento", "buscar", "lambda", "--curso", cid, "--tipo", "outro"])
    assert bad_tipo.exit_code != 0

    missing = runner.invoke(app, ["conhecimento", "buscar", "lambda", "--curso", "nao-existe"])
    assert missing.exit_code == 1 and "erro:" in missing.output


def test_cli_conhecimento_reindexar_e_verificar(tmp_path, monkeypatch, clock):
    storage, _kb, cid = seed(tmp_path, monkeypatch, clock)
    ok = runner.invoke(app, ["conhecimento", "verificar", "--curso", cid])
    assert ok.exit_code == 0, ok.output
    assert "base de conhecimento OK" in ok.output

    content = storage.course_dir(cid) / "conhecimento" / "fontes" / "src-0001" / "conteudo.md"
    content.write_text(content.read_text(encoding="utf-8") + "\nPalavra nova: jabuticaba.", encoding="utf-8")
    stale = runner.invoke(app, ["conhecimento", "verificar", "--curso", cid])
    assert stale.exit_code == 1
    assert "alterado após a indexação: src-0001" in stale.output

    reindex = runner.invoke(app, ["conhecimento", "reindexar", "--curso", cid])
    assert reindex.exit_code == 0, reindex.output
    assert "1 documento(s) indexado(s), 2 reaproveitado(s)" in reindex.output
    assert "modo lexical" in reindex.output
    found = runner.invoke(app, ["conhecimento", "buscar", "jabuticaba", "--curso", cid, "--json"])
    assert json.loads(found.output)["hits"][0]["doc_id"] == "src-0001"
    assert runner.invoke(app, ["conhecimento", "verificar", "--curso", cid]).exit_code == 0

    full = runner.invoke(app, ["conhecimento", "reindexar", "--curso", cid, "--full"])
    assert full.exit_code == 0
    assert "0 reaproveitado(s)" in full.output and "3 documento(s) indexado(s)" in full.output

    all_courses = runner.invoke(app, ["conhecimento", "reindexar"])
    assert all_courses.exit_code == 0 and f"{cid}:" in all_courses.output

    # nota quebrada -> verificar falha e lista o problema
    broken = storage.course_dir(cid) / "conhecimento" / "caderno" / "nt-0003-quebrada.md"
    broken.write_text("sem frontmatter", encoding="utf-8")
    bad = runner.invoke(app, ["conhecimento", "verificar", "--curso", cid])
    assert bad.exit_code == 1 and "nt-0003-quebrada.md" in bad.output

    missing = runner.invoke(app, ["conhecimento", "verificar", "--curso", "nao-existe"])
    assert missing.exit_code == 1 and "erro:" in missing.output

    # a nota válida continua no índice e o caderno é usado pelo comando de busca
    note_file = storage.course_dir(cid) / "conhecimento" / "caderno" / note_filename("nt-0001", "Resumo de Lambda")
    assert note_file.exists()
