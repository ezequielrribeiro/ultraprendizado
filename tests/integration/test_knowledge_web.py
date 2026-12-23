import importlib.util
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from tests.conftest import FakeProvider, create_course_via_bridge, exam_draft, skill_draft, wait_for_task_id
from tests.unit.test_parser_material import make_pdf
from ultraprendizado.config import Settings
from ultraprendizado.core.knowledge.notes import note_filename
from ultraprendizado.main import create_app

CID = "curso-kb"
M1 = "01-fundamentos-e-arquitetura"
M2 = "02-seguranca"

LAMBDA_SRC = (
    "O Amazon Lambda oferece computação sem servidor e executa funções sob demanda. "
    "Funções Lambda podem ser disparadas por eventos do S3 e do API Gateway. "
    "Para segurança, use papéis do IAM com permissão mínima."
)
PYTHON_SRC = (
    "Em Python, listas são mutáveis e tuplas são imutáveis. "
    "Use tuplas como chaves de dicionário e listas para coleções que mudam."
)
SEC_SRC = (
    "O Security Group é stateful e o Network ACL é stateless. "
    "Use o AWS KMS para criptografia e exija MFA na autenticação."
)
SRT_BYTES = (
    "1\n00:00:00,000 --> 00:00:03,000\nNesta aula vamos configurar o ambiente\n\n"
    "2\n00:00:03,000 --> 00:00:06,000\nNesta aula vamos configurar o ambiente passo a passo\n\n"
    "3\n00:00:06,000 --> 00:00:09,000\nInstale o Python e o editor de código\n"
).encode()
VTT_BYTES = (
    "WEBVTT\n\n00:00:01.000 --> 00:00:04.000\n<v Instrutor>Bem-vindos ao módulo de segurança.\n\n"
    "00:00:04.000 --> 00:00:08.000\nHoje falamos de IAM, MFA e criptografia com KMS.\n"
).encode()


@pytest.fixture
def cid(client):
    return create_course_via_bridge(client, exam_draft(), mode="exam", title="Curso KB")


def kb_url(cid, suffix=""):
    return f"/cursos/{cid}/conhecimento{suffix}"


def add_text(
    client,
    cid,
    *,
    title="Aula 1 — Lambda",
    text=LAMBDA_SRC,
    section="",
    module_id="",
    order="",
    video_url="",
    tags="aws, serverless",
):
    return client.post(
        kb_url(cid, "/fontes"),
        data={
            "title": title,
            "text": text,
            "section": section,
            "module_id": module_id,
            "order": order,
            "video_url": video_url,
            "tags": tags,
        },
        follow_redirects=False,
    )


def add_files(client, cid, files, **data):
    payload = {"title": "", "text": "", "section": "", "module_id": "", "order": "", "video_url": "", "tags": ""}
    payload.update(data)
    return client.post(kb_url(cid, "/fontes"), data=payload, files=files, follow_redirects=False)


def status_of(app, cid):
    return app.state.knowledge.index_status(cid)


# ---------------------------------------------------------------------------
# Painel e navegação
# ---------------------------------------------------------------------------


def test_knowledge_dashboard_empty_state_and_links(client, app, cid):
    course = client.get(f"/cursos/{cid}")
    assert course.status_code == 200 and kb_url(cid) in course.text and ">Conhecimento<" in course.text

    page = client.get(kb_url(cid))
    assert page.status_code == 200
    assert "Base de conhecimento" in page.text and "Curso KB" in page.text
    assert "Nenhuma fonte adicionada ainda" in page.text
    assert "Nenhuma nota no caderno" in page.text
    assert "Busca lexical (BM25)" in page.text
    assert "Reindexar (incremental)" in page.text and "Reindexar tudo" in page.text
    assert "fontes/nova" in page.text and "caderno/nova" in page.text and "/busca" in page.text

    search_empty = client.get(kb_url(cid, "/busca"))
    assert search_empty.status_code == 200 and "Como funciona" in search_empty.text

    assert client.get("/cursos/nao-existe/conhecimento").status_code == 404
    assert client.get(kb_url(cid, "/fontes/src-0099")).status_code == 404
    assert client.get(kb_url(cid, "/fontes/../../etc")).status_code == 404


def test_add_text_and_file_sources_via_http(client, app, cid):
    added = add_text(
        client,
        cid,
        title="Aula 1 — Lambda",
        section="Módulo 1 — Fundamentos",
        module_id=M1,
        order="1",
        video_url="https://hotmart.com/curso/aula1",
        tags="aws, serverless, AWS",
    )
    assert added.status_code == 303
    location = added.headers["location"]
    assert location.startswith(kb_url(cid) + "?") and "notice=" in location
    page = client.get(location)
    assert page.status_code == 200
    assert "Aula 1 — Lambda" in page.text and "Fonte adicionada" in page.text
    assert "Módulo 1 — Fundamentos" in page.text and "1 documento(s) indexado(s)" in page.text
    assert "Fundamentos e Arquitetura" in page.text  # módulo do curso vinculado
    assert "vídeo da aula" in page.text

    source_page = client.get(kb_url(cid, "/fontes/src-0001"))
    assert source_page.status_code == 200
    assert "Conteúdo convertido" in source_page.text and "Salvar metadados" in source_page.text
    assert "Amazon Lambda oferece computação sem servidor" in source_page.text
    assert "Remover fonte" in source_page.text
    assert "https://hotmart.com/curso/aula1" in source_page.text

    # upload único de transcrição .srt com título explícito
    srt = add_files(
        client,
        cid,
        {"files": ("aula_02_ambiente.srt", SRT_BYTES, "text/plain")},
        title="Aula 2 — Ambiente",
        section="Módulo 1 — Fundamentos",
    )
    assert srt.status_code == 303
    srt_page = client.get(kb_url(cid, "/fontes/src-0002"))
    assert srt_page.status_code == 200
    assert "Aula 2 — Ambiente" in srt_page.text and "Transcrição" in srt_page.text
    assert "--&gt;" not in srt_page.text and "00:00" not in srt_page.text
    assert srt_page.text.count("Nesta aula vamos configurar o ambiente") == 1
    assert "Instale o Python e o editor de código" in srt_page.text
    assert "original.srt" in srt_page.text

    # upload múltiplo: cada arquivo vira uma fonte com título do nome do arquivo
    multi = add_files(
        client,
        cid,
        [
            ("files", ("modulo-seguranca.vtt", VTT_BYTES, "text/plain")),
            ("files", ("lembretes.txt", "Revisar Security Groups e KMS amanhã.".encode("cp1252"), "text/plain")),
        ],
        title="Título ignorado no lote",
        section="Módulo 2 — Segurança",
        order="10",
        tags="aula, vídeo",
    )
    assert multi.status_code == 303
    batch_page = client.get(multi.headers["location"])
    assert "2 fonte(s) adicionada(s)" in batch_page.text
    assert "modulo seguranca" in batch_page.text and "lembretes" in batch_page.text
    assert "Título ignorado no lote" not in batch_page.text
    vtt_page = client.get(kb_url(cid, "/fontes/src-0003"))
    assert "Instrutor: Bem-vindos ao módulo de segurança." in vtt_page.text
    assert ">#10<" in vtt_page.text
    lembretes_page = client.get(kb_url(cid, "/fontes/src-0004"))
    assert ">#11<" in lembretes_page.text and "Revisar Security Groups e KMS amanhã." in lembretes_page.text

    pdf_bytes = make_pdf("Apostila de apoio com conteudo sobre Lambda, S3 e seguranca na nuvem AWS.")
    pdf = add_files(
        client,
        cid,
        {"files": ("apoio.pdf", pdf_bytes, "application/pdf")},
        title="Apostila de Apoio",
        section="Módulo 2 — Segurança",
    )
    assert pdf.status_code == 303
    pdf_page = client.get(kb_url(cid, "/fontes/src-0005"))
    assert pdf_page.status_code == 200 and "PDF" in pdf_page.text
    assert "Página 1" in pdf_page.text and "Apostila de apoio" in pdf_page.text

    dashboard = client.get(kb_url(cid))
    assert ">5<" in dashboard.text.replace("\n", "").replace(" ", "")  # 5 fontes
    assert "Módulo 2 — Segurança" in dashboard.text and "Módulo 1 — Fundamentos" in dashboard.text
    assert "Índice desatualizado" not in dashboard.text
    status = status_of(app, cid)
    assert status.sources_count == 5 and not status.outdated and status.chunks > 0
    assert status_of(app, cid).mode_label == "lexical (BM25)"


def test_add_source_validation_errors(client, app, cid):
    def assert_no_sources():
        assert status_of(app, cid).sources_count == 0

    empty = client.post(
        kb_url(cid, "/fontes"),
        data={"title": "Meu título", "text": "   ", "section": "Seção X"},
    )
    assert empty.status_code == 400
    assert "Envie um ou mais arquivos ou cole um texto" in empty.text
    assert "Meu título" in empty.text and "Seção X" in empty.text
    assert_no_sources()

    bad_order = add_text(client, cid, order="-1")
    assert bad_order.status_code == 400 and "Ordem deve ser" in bad_order.text
    bad_order_text = add_text(client, cid, order="abc")
    assert bad_order_text.status_code == 400 and "Ordem deve ser" in bad_order_text.text

    bad_module = add_text(client, cid, module_id="99-nao-existe")
    assert bad_module.status_code == 400 and "módulo selecionado não existe" in bad_module.text

    bad_url = add_text(client, cid, video_url="javascript:alert(1)")
    assert bad_url.status_code == 400 and "video_url" in bad_url.text

    bad_ext = add_files(client, cid, {"files": ("video.mp4", b"0123456789", "video/mp4")})
    assert bad_ext.status_code == 400 and "formato não suportado" in bad_ext.text

    empty_file = add_files(client, cid, {"files": ("vazio.txt", b"", "text/plain")})
    assert empty_file.status_code == 400 and "vazio" in empty_file.text

    bad_transcript = add_files(client, cid, {"files": ("ruim.srt", b"isto nao e legenda", "text/plain")})
    assert bad_transcript.status_code == 400 and "legendas válidas" in bad_transcript.text

    scanned = add_files(client, cid, {"files": ("escaneado.pdf", make_pdf(""), "application/pdf")})
    assert scanned.status_code == 400 and "escaneado" in scanned.text

    assert_no_sources()
    assert client.post("/cursos/inexistente/conhecimento/fontes", data={"text": "oi"}).status_code == 404


def test_update_delete_and_download_source_via_http(client, app, cid):
    add_text(client, cid, title="Título antigo", text=LAMBDA_SRC, section="Seção A", order="1")
    url = kb_url(cid, "/fontes/src-0001")

    updated = client.post(
        url,
        data={
            "title": "Aula renomeada sobre Lambda",
            "section": "Módulo 2 — Segurança",
            "module_id": M2,
            "order": "4",
            "video_url": "https://example.com/v/4",
            "tags": "nova, aws",
        },
        follow_redirects=False,
    )
    assert updated.status_code == 303 and updated.headers["location"].startswith(url)
    page = client.get(updated.headers["location"])
    assert "Metadados atualizados" in page.text
    assert "Aula renomeada sobre Lambda" in page.text and "Segurança" in page.text
    assert "https://example.com/v/4" in page.text and "nova" in page.text
    assert status_of(app, cid).outdated is False
    hits = app.state.knowledge.search(cid, "computação sem servidor").hits
    assert hits and "Aula renomeada sobre Lambda" in hits[0].citation

    bad_update = client.post(url, data={"title": "X", "module_id": "99-x", "order": "1"}, follow_redirects=False)
    assert bad_update.status_code == 303 and "error=" in bad_update.headers["location"]
    bad_url = client.post(url, data={"title": "X", "video_url": "ftp://x", "order": "1"}, follow_redirects=False)
    assert bad_url.status_code == 303 and "error=" in bad_url.headers["location"]
    bad_order = client.post(url, data={"title": "X", "order": "-5"}, follow_redirects=False)
    assert bad_order.status_code == 303 and "error=" in bad_order.headers["location"]
    assert status_of(app, cid).outdated is False
    assert "Aula renomeada sobre Lambda" in client.get(kb_url(cid)).text

    download = client.get(url + "/download")
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("text/markdown")
    assert "attachment" in download.headers["content-disposition"]
    # o conteúdo convertido preserva o texto original (inclusive o H1 da conversão); metadados ficam em fontes.json
    assert "# Título antigo" in download.text and "Amazon Lambda" in download.text

    removed = client.post(url + "/remover", follow_redirects=False)
    assert removed.status_code == 303 and removed.headers["location"].startswith(kb_url(cid))
    dash = client.get(removed.headers["location"])
    assert "Fonte removida" in dash.text and "Nenhuma fonte adicionada ainda" in dash.text
    assert client.get(url).status_code == 404
    status = status_of(app, cid)
    assert status.sources_count == 0 and status.chunks == 0 and not status.outdated


# ---------------------------------------------------------------------------
# Caderno de notas
# ---------------------------------------------------------------------------


def test_notes_pages_crud_and_validation(client, app, cid, storage):
    add_text(client, cid, title="Aula 1 — Lambda", text=LAMBDA_SRC)

    empty = client.get(kb_url(cid, "/caderno"))
    assert empty.status_code == 200 and "Nenhuma nota ainda" in empty.text
    form = client.get(kb_url(cid, "/caderno/nova"))
    assert form.status_code == 200 and "Nova nota" in form.text and "src-0001" in form.text

    invalid = client.post(
        kb_url(cid, "/caderno/nova"),
        data={"title": "  ", "kind": "conceito", "body": "corpo preservado"},
    )
    assert invalid.status_code == 400 and "title" in invalid.text and "corpo preservado" in invalid.text

    bad_relation = client.post(
        kb_url(cid, "/caderno/nova"),
        data={"title": "Nota", "kind": "conceito", "related": "nt-0099", "body": "x"},
    )
    assert bad_relation.status_code == 400 and "nota relacionada não encontrada" in bad_relation.text

    bad_source = client.post(
        kb_url(cid, "/caderno/nova"),
        data={"title": "Nota", "kind": "conceito", "sources": "src-0099", "body": "x"},
    )
    assert bad_source.status_code == 400 and "fonte relacionada não encontrada" in bad_source.text

    bad_kind = client.post(kb_url(cid, "/caderno/nova"), data={"title": "Nota", "kind": "inventado", "body": "x"})
    assert bad_kind.status_code == 400 and "tipo de nota inválido" in bad_kind.text

    created = client.post(
        kb_url(cid, "/caderno/nova"),
        data={
            "title": 'Conceito: Lambda & eventos "serverless"',
            "kind": "conceito",
            "tags": "aws, serverless",
            "sources": "src-0001",
            "body": "Lambda executa código por eventos. Palavra marcadora: ornitorrinco.\n\n## Tabela\n\nConteúdo na seção.",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    note_url = created.headers["location"].split("?")[0]
    assert note_url.startswith(kb_url(cid, "/caderno/nt-0001"))
    page = client.get(created.headers["location"])
    assert page.status_code == 200
    assert "Nota criada" in page.text and "Salvar nota" in page.text and "Remover nota" in page.text
    assert "Conceito: Lambda &amp; eventos &#34;serverless&#34;" in page.text
    assert "ornitorrinco" in page.text
    note_file = storage.course_dir(cid) / "conhecimento" / "caderno" / note_filename("nt-0001", "x")
    files = list((storage.course_dir(cid) / "conhecimento" / "caderno").glob("nt-0001-*.md"))
    assert len(files) == 1
    assert files[0].read_text(encoding="utf-8").startswith('---\nid: "nt-0001"\n')
    assert note_file  # pasta correta

    second = client.post(
        kb_url(cid, "/caderno/nova"),
        data={
            "title": "Dúvida sobre IAM",
            "kind": "duvida",
            "related": "nt-0001",
            "body": "Como funcionam as policies?",
        },
        follow_redirects=False,
    )
    assert second.status_code == 303 and "/caderno/nt-0002" in second.headers["location"]

    listing = client.get(kb_url(cid, "/caderno"))
    assert "Conceito: Lambda" in listing.text and "Dúvida sobre IAM" in listing.text
    assert "Dúvida" in listing.text and "Conceito" in listing.text

    edited = client.post(
        note_url,
        data={
            "title": "Conceito atualizado: Lambda",
            "kind": "resumo",
            "tags": "aws",
            "related": "nt-0002",
            "sources": "",
            "body": "Texto novo com a palavra pitanga.\n\n---\n\nFim.",
        },
        follow_redirects=False,
    )
    assert edited.status_code == 303 and edited.headers["location"].startswith(note_url)
    page = client.get(edited.headers["location"])
    assert "Nota atualizada" in page.text and "pitanga" in page.text and "Conceito atualizado: Lambda" in page.text
    assert app.state.knowledge.search(cid, "ornitorrinco").hits == []
    hit = app.state.knowledge.search(cid, "pitanga").hits[0]
    assert hit.doc_id == "nt-0001" and hit.citation == "Nota: Conceito atualizado: Lambda"

    bad_edit = client.post(note_url, data={"title": "X", "sources": "src-0099", "body": "corpo digitado"})
    assert bad_edit.status_code == 400 and "fonte relacionada não encontrada" in bad_edit.text
    assert "corpo digitado" in bad_edit.text
    assert app.state.knowledge.get_note(cid, "nt-0001").title == "Conceito atualizado: Lambda"

    removed = client.post(note_url + "/remover", follow_redirects=False)
    assert removed.status_code == 303 and removed.headers["location"].startswith(kb_url(cid, "/caderno"))
    assert client.get(note_url).status_code == 404
    assert "nt-0001" not in "".join(n.id for n in app.state.knowledge.list_notes(cid)[0])


def test_manual_note_edit_stale_banner_and_broken_notes(client, app, cid, storage):
    add_text(client, cid, title="Aula 1 — Lambda", text=LAMBDA_SRC)
    client.post(
        kb_url(cid, "/caderno/nova"), data={"title": "Nota manual", "kind": "conceito", "body": "Conteúdo inicial."}
    )
    notes_dir = storage.course_dir(cid) / "conhecimento" / "caderno"
    path = notes_dir / note_filename("nt-0001", "Nota manual")
    path.write_text(
        path.read_text(encoding="utf-8").replace("Conteúdo inicial.", "Conteúdo editado à mão com jabuticaba."),
        encoding="utf-8",
    )

    dash = client.get(kb_url(cid))
    assert "Índice desatualizado" in dash.text and "Alterados: nt-0001" in dash.text
    search = client.get(kb_url(cid, "/busca?q=jabuticaba"))
    assert "O índice está desatualizado" in search.text and "Nenhum trecho encontrado" in search.text

    reindex = client.post(kb_url(cid, "/reindexar"), follow_redirects=False)
    assert reindex.status_code == 303 and "error=" not in reindex.headers["location"]
    page = client.get(reindex.headers["location"])
    assert "Reindexação incremental" in page.text and "Índice desatualizado" not in page.text
    assert "Nota manual" in client.get(kb_url(cid, "/busca?q=jabuticaba")).text

    full = client.post(kb_url(cid, "/reindexar"), data={"full": "1"}, follow_redirects=False)
    assert "Reindexação completa" in client.get(full.headers["location"]).text

    # nota quebrada aparece como aviso, sem derrubar as telas
    (notes_dir / "nt-0003-quebrada.md").write_text("sem frontmatter", encoding="utf-8")
    caderno = client.get(kb_url(cid, "/caderno"))
    assert caderno.status_code == 200 and "Algumas notas não puderam ser lidas" in caderno.text
    assert "nt-0003-quebrada.md" in caderno.text
    dash = client.get(kb_url(cid))
    assert dash.status_code == 200 and "Avisos:" in dash.text and "nt-0003-quebrada.md" in dash.text
    # abrir a nota quebrada mostra erro amigável (não 500 nem stack trace)
    broken_page = client.get(kb_url(cid, "/caderno/nt-0003"))
    assert broken_page.status_code == 400
    assert "frontmatter ausente" in broken_page.text
    assert client.get(kb_url(cid, "/caderno/nt-0099")).status_code == 404


# ---------------------------------------------------------------------------
# Busca e reindexação
# ---------------------------------------------------------------------------


def seed_sources(client, cid):
    add_text(client, cid, title="Aula 1 — Lambda", text=LAMBDA_SRC, section="Fundamentos", module_id=M1, order="1")
    add_text(client, cid, title="Aula 2 — Python", text=PYTHON_SRC, section="Fundamentos", module_id=M1, order="2")
    add_text(client, cid, title="Aula 3 — Segurança", text=SEC_SRC, section="Segurança", module_id=M2, order="3")
    client.post(
        kb_url(cid, "/caderno/nova"),
        data={"title": "Resumo de Lambda", "kind": "resumo", "body": "Lambda é serverless. Palavra única: xilofone."},
    )


def test_search_page_results_citations_filters_and_ask_form(client, app, cid):
    seed_sources(client, cid)
    page = client.get(kb_url(cid, "/busca?q=computa%C3%A7%C3%A3o+sem+servidor"))
    assert page.status_code == 200
    assert "Resultados para" in page.text and "Aula 1 — Lambda" in page.text
    assert "modo lexical (BM25)" in page.text and "F1" in page.text and "score " in page.text
    assert "Amazon Lambda oferece computação sem servidor" in page.text
    assert "Gerar prompt para responder com IA" in page.text  # provider manual
    assert 'value="computação sem servidor"' in page.text
    # o formulário de consulta envia a pergunta e os filtros atuais
    assert 'name="question" value="computação sem servidor"' in page.text

    only_notes = client.get(kb_url(cid, "/busca?q=xilofone&tipo=nota"))
    assert "Resumo de Lambda" in only_notes.text and "Nota:" in only_notes.text
    assert "Amazon Lambda oferece" not in only_notes.text

    by_module = client.get(kb_url(cid, f"/busca?q=seguran%C3%A7a&modulo={M2}"))
    assert "Aula 3 — Segurança" in by_module.text and "Aula 1 — Lambda" not in by_module.text

    none = client.get(kb_url(cid, "/busca?q=palavraquenaoexiste"))
    assert none.status_code == 200 and "Nenhum trecho encontrado" in none.text
    assert "Gerar prompt para responder com IA" not in none.text

    accent_insensitive = client.get(kb_url(cid, "/busca?q=seguranca+criptografia"))
    assert "Aula 3 — Segurança" in accent_insensitive.text

    no_query = client.get(kb_url(cid, "/busca"))
    assert "Como funciona" in no_query.text
    bad_tipo = client.get(kb_url(cid, "/busca?q=xilofone&tipo=invalido&modulo=99-x"))
    assert bad_tipo.status_code == 200 and "Resumo de Lambda" in bad_tipo.text


def test_search_page_corrupted_index_warning_and_repair(client, app, cid, storage):
    seed_sources(client, cid)
    index_dir = storage.course_dir(cid) / "conhecimento" / "indice"
    (index_dir / "chunks.json").write_text("{corrompido", encoding="utf-8")

    dash = client.get(kb_url(cid))
    assert dash.status_code == 200 and "Índice inválido" in dash.text and "Reindexar tudo" in dash.text
    search = client.get(kb_url(cid, "/busca?q=lambda"))
    assert search.status_code == 200 and "Índice inválido" in search.text
    assert "índice inválido" in search.text.lower()

    repaired = client.post(kb_url(cid, "/reindexar"), follow_redirects=False)
    page = client.get(repaired.headers["location"])
    assert "Índice inválido" not in page.text
    hits = client.get(kb_url(cid, "/busca?q=lambda"))
    assert "Aula 1 — Lambda" in hits.text and "Nenhum trecho encontrado" not in hits.text
    assert status_of(app, cid).outdated is False


# ---------------------------------------------------------------------------
# Consulta com IA (tutor) via Manual Bridge e API
# ---------------------------------------------------------------------------


def test_ask_ai_manual_bridge_flow_and_validation(client, app, cid, storage):
    seed_sources(client, cid)
    asked = client.post(
        kb_url(cid, "/busca/consultar"),
        data={"question": "O que é Lambda?", "tipo": "", "modulo": ""},
        follow_redirects=False,
    )
    assert asked.status_code == 303 and asked.headers["location"].startswith("/tarefas/")
    task_id = wait_for_task_id(asked.headers["location"])
    task = storage.load_task(task_id)
    assert task.kind.value == "ask"
    assert task.payload["question"] == "O que é Lambda?" and task.payload["refs"]
    top_ref = task.payload["refs"][0]
    assert top_ref["ref"] in ("F1", "N1") and "Lambda" in top_ref["citation"]
    assert any(ref["ref"] == "F1" and ref["citation"] == "Aula 1 — Lambda" for ref in task.payload["refs"])
    available_refs = sorted(ref["ref"] for ref in task.payload["refs"])
    assert available_refs == ["F1", "N1"]

    page = client.get(f"/tarefas/{task_id}")
    assert page.status_code == 200
    assert "Responder consulta com a base de conhecimento" in page.text
    assert "TRECHOS DA BASE DE CONHECIMENTO DO CURSO" in page.text
    assert "cited_refs" in page.text and "Amazon Lambda oferece computação sem servidor" in page.text
    assert "O que é Lambda?" in page.text

    bad_ref = client.post(
        f"/tarefas/{task_id}",
        data={"response_text": '{"answer_markdown": "Resposta [F9].", "cited_refs": ["F9"]}'},
    )
    assert bad_ref.status_code == 400
    assert "não foram fornecidas" in bad_ref.text and "F9" in bad_ref.text
    assert "Resposta [F9]." in bad_ref.text
    empty_answer = client.post(
        f"/tarefas/{task_id}", data={"response_text": '{"answer_markdown": " ", "cited_refs": []}'}
    )
    assert empty_answer.status_code == 400 and "answer_markdown" in empty_answer.text
    assert storage.load_task(task_id).id == task_id

    fonte_f1 = next(ref for ref in task.payload["refs"] if ref["ref"] == "F1")
    valid = client.post(
        f"/tarefas/{task_id}",
        data={"response_text": '```json\n{"answer_markdown": "Lambda é serverless [F1].", "cited_refs": ["F1"]}\n```'},
        follow_redirects=False,
    )
    assert valid.status_code == 303
    location = valid.headers["location"]
    assert location.startswith(kb_url(cid, "/busca?")) and "consulta=" in location
    assert storage.list_tasks() == []

    answer_page = client.get(location)
    assert answer_page.status_code == 200
    assert "Resposta da IA" in answer_page.text
    assert "Lambda é serverless [F1]." in answer_page.text
    assert "Fontes citadas" in answer_page.text and fonte_f1["citation"] in answer_page.text
    assert "Trechos fornecidos à IA" in answer_page.text
    assert "Consultas recentes" in answer_page.text

    lines = (storage.course_dir(cid) / "conhecimento" / "consultas.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = app.state.knowledge.list_consultas(cid, limit=5)[0]
    assert record.question == "O que é Lambda?" and record.cited_refs == ["F1"]
    assert next(ref for ref in record.refs if ref["ref"] == "F1")["doc_id"] == fonte_f1["doc_id"]
    assert any(ref["ref"] == "N1" for ref in record.refs)

    dash = client.get(kb_url(cid))
    assert "Consultas recentes" in dash.text and "O que é Lambda?" in dash.text
    direct = client.get(kb_url(cid, f"/busca?consulta={record.id}"))
    assert direct.status_code == 200 and "Resposta da IA" in direct.text
    bogus = client.get(kb_url(cid, "/busca?consulta=" + "0" * 32))
    assert bogus.status_code == 200 and "Resposta da IA" not in bogus.text


def test_ask_ai_edge_cases_and_discard(client, app, cid, storage):
    seed_sources(client, cid)
    empty_q = client.post(kb_url(cid, "/busca/consultar"), data={"question": "   "}, follow_redirects=False)
    assert empty_q.status_code == 303 and "error=" in empty_q.headers["location"]

    no_hits = client.post(
        kb_url(cid, "/busca/consultar"), data={"question": "zzzxxyyy inexistente"}, follow_redirects=False
    )
    assert no_hits.status_code == 303 and "error=" in no_hits.headers["location"]
    assert "Nenhum trecho relevante" in client.get(no_hits.headers["location"]).text

    # filtro por tipo nota
    asked = client.post(
        kb_url(cid, "/busca/consultar"), data={"question": "xilofone", "tipo": "nota"}, follow_redirects=False
    )
    task_id = wait_for_task_id(asked.headers["location"])
    task = storage.load_task(task_id)
    assert all(ref["doc_kind"] == "nota" for ref in task.payload["refs"])
    assert task.payload["refs"][0]["ref"] == "N1"
    # descartar volta para a busca com os parâmetros
    discarded = client.post(f"/tarefas/{task_id}/descartar", follow_redirects=False)
    assert discarded.status_code == 303
    assert discarded.headers["location"].startswith(kb_url(cid, "/busca") + "?")
    assert "q=xilofone" in discarded.headers["location"] and "tipo=nota" in discarded.headers["location"]
    assert storage.list_tasks() == []


def test_ask_ai_inline_api_and_invalid_refs_fallback(app, client, cid, storage):
    seed_sources(client, cid)
    app.state.tasks.provider = FakeProvider(
        [json.dumps({"answer_markdown": "O Lambda é serverless [F1].", "cited_refs": ["F1"]})], name="fake_api"
    )
    inline = client.post(
        kb_url(cid, "/busca/consultar"),
        data={"question": "O que é Lambda?", "tipo": "", "modulo": ""},
        follow_redirects=False,
    )
    assert inline.status_code == 303 and inline.headers["location"].startswith(kb_url(cid, "/busca") + "?")
    assert "consulta=" in inline.headers["location"]
    page = client.get(inline.headers["location"])
    assert "Resposta da IA" in page.text and "O Lambda é serverless [F1]." in page.text
    assert storage.list_tasks() == []
    prompt = app.state.tasks.provider.prompts[0]
    assert "TRECHOS DA BASE DE CONHECIMENTO DO CURSO" in prompt and "O que é Lambda?" in prompt

    # API devolve referência inexistente -> tarefa de correção com rascunho preservado
    raw_bad = json.dumps(
        {"answer_markdown": "Resposta com rótulo inventado [F9].", "cited_refs": ["F9"]}, ensure_ascii=False
    )
    app.state.tasks.provider = FakeProvider([raw_bad], name="fake_api")
    fallback = client.post(
        kb_url(cid, "/busca/consultar"),
        data={"question": "O que é Lambda?", "tipo": "", "modulo": ""},
        follow_redirects=False,
    )
    assert fallback.status_code == 303 and fallback.headers["location"].startswith("/tarefas/")
    task_id = wait_for_task_id(fallback.headers["location"])
    task_page = client.get(f"/tarefas/{task_id}")
    assert "não foi aceito" in task_page.text and "não foram fornecidas" in task_page.text
    assert "Resposta com rótulo inventado" in task_page.text
    fixed = client.post(
        f"/tarefas/{task_id}",
        data={"response_text": json.dumps({"answer_markdown": "Corrigido [F1].", "cited_refs": ["F1"]})},
        follow_redirects=False,
    )
    assert fixed.status_code == 303 and "consulta=" in fixed.headers["location"]
    assert "Corrigido [F1]." in client.get(fixed.headers["location"]).text


# ---------------------------------------------------------------------------
# Guia e avaliação com a base
# ---------------------------------------------------------------------------


def test_guide_uses_knowledge_base_records_provenance_and_can_be_disabled(client, app, storage, clock):
    cid = create_course_via_bridge(client, exam_draft(), mode="exam", title="Curso Guia")
    module_url = f"/cursos/{cid}/modulos/{M1}"
    no_kb = client.get(module_url)
    assert no_kb.status_code == 200
    assert "Usar base de conhecimento" not in no_kb.text
    assert "adicione fontes em" in no_kb.text.lower()

    add_text(
        client,
        cid,
        title="Aula 1 — Lambda",
        text=LAMBDA_SRC,
        module_id=M1,
        section="Fundamentos",
    )
    add_text(client, cid, title="Aula 3 — Segurança", text=SEC_SRC, module_id=M2, section="Segurança")
    module_page = client.get(module_url)
    assert "Usar base de conhecimento" in module_page.text and "checked" in module_page.text

    with_kb = client.post(module_url + "/guia", data={"usar_conhecimento": "1"}, follow_redirects=False)
    assert with_kb.status_code == 303 and with_kb.headers["location"].startswith("/tarefas/")
    task_id = wait_for_task_id(with_kb.headers["location"])
    task = storage.load_task(task_id)
    assert "knowledge_context" in task.payload and task.payload["knowledge_refs"]
    assert all(ref["doc_id"] == "src-0001" for ref in task.payload["knowledge_refs"])  # prioriza módulo M1
    assert "BASE DE CONHECIMENTO DO CURSO" in task.prompt
    assert "[F1] Aula 1 — Lambda" in task.prompt and "Amazon Lambda" in task.prompt
    assert "Aula 3 — Segurança" not in task.prompt.split("DADOS DE ENTRADA")[1]  # não duplica bloco interno no JSON

    applied = client.post(
        f"/tarefas/{task_id}",
        data={
            "response_text": json.dumps({"guide_markdown": "# Guia do Lambda\n\nSegundo a Aula 1 — Lambda, use IAM."})
        },
        follow_redirects=False,
    )
    assert applied.status_code == 303
    page = client.get(module_url)
    provenance = storage.module_dir(cid, M1) / "guia-enxuto.fontes.json"
    assert "Guia do Lambda" in page.text
    assert "Gerado com apoio da base de conhecimento" in page.text
    assert "<strong>[F1]</strong> Aula 1 — Lambda" in page.text
    assert provenance.exists()
    data = json.loads(provenance.read_text(encoding="utf-8"))
    assert data["fontes"][0]["citation"] == "Aula 1 — Lambda" and data["modo"] == "lexical"

    # regerar desmarcando a base remove a proveniência e não injeta contexto
    without = client.post(module_url + "/guia", follow_redirects=False)
    task2 = storage.load_task(wait_for_task_id(without.headers["location"]))
    assert "knowledge_context" not in task2.payload and "BASE DE CONHECIMENTO DO CURSO" not in task2.prompt
    applied2 = client.post(
        f"/tarefas/{task2.id}",
        data={"response_text": json.dumps({"guide_markdown": "# Guia sem base"})},
        follow_redirects=False,
    )
    assert applied2.status_code == 303
    page2 = client.get(module_url)
    assert "Guia sem base" in page2.text and "Gerado com apoio da base de conhecimento" not in page2.text
    assert not provenance.exists()


def test_knowledge_in_llm_disabled_skips_guide_and_evaluation_context(tmp_path, clock, storage):
    settings = Settings(_env_file=None, data_dir=tmp_path / "data", llm_provider="manual", knowledge_in_llm=False)
    app = create_app(settings, now_fn=clock)
    client = TestClient(app, base_url="http://127.0.0.1")
    cid = create_course_via_bridge(client, skill_draft(), mode="skill", title="Skill Sem KB no Prompt")
    client.post(
        f"/cursos/{cid}/conhecimento/fontes",
        data={
            "title": "Aula 1 — Python",
            "text": "Para inverter uma string use slicing texto[::-1].",
            "module_id": "01-fundamentos",
        },
        follow_redirects=False,
    )
    module = client.get(f"/cursos/{cid}/modulos/01-fundamentos")
    assert "Usar base de conhecimento" not in module.text
    guide = client.post(
        f"/cursos/{cid}/modulos/01-fundamentos/guia", data={"usar_conhecimento": "1"}, follow_redirects=False
    )
    task = app.state.storage.load_task(wait_for_task_id(guide.headers["location"]))
    assert "knowledge_context" not in task.payload

    evaluated = client.post(
        "/sessao/responder",
        data={
            "course_id": cid,
            "module_id": "01-fundamentos",
            "item_id": "c-001",
            "intent": "evaluate",
            "elapsed_seconds": "10",
            "answer_text": "Usaria slicing.",
        },
        follow_redirects=False,
    )
    task = app.state.storage.load_task(wait_for_task_id(evaluated.headers["location"]))
    assert "knowledge_context" not in task.payload and "BASE DE CONHECIMENTO DO CURSO" not in task.prompt
    # a busca/consulta com IA continua funcionando explicitamente
    page = client.get(f"/cursos/{cid}/conhecimento/busca?q=slicing")
    assert "Gerar prompt para responder com IA" in page.text


def test_evaluation_uses_knowledge_base_and_feedback_shows_refs(client, app, storage, clock):
    cid = create_course_via_bridge(client, skill_draft(), mode="skill", title="Skill KB")
    # fonte sem vínculo de módulo: o contexto deve cair para o curso inteiro
    add_text(
        client,
        cid,
        title="Aula 1 — Python",
        text="Para inverter uma string em Python use slicing com passo -1, por exemplo texto[::-1]. "
        "Isso funciona para qualquer string.",
    )
    evaluated = client.post(
        "/sessao/responder",
        data={
            "course_id": cid,
            "module_id": "01-fundamentos",
            "item_id": "c-001",
            "intent": "evaluate",
            "elapsed_seconds": "25",
            "answer_text": "Usaria texto[::-1] para inverter a string.",
        },
        follow_redirects=False,
    )
    assert evaluated.status_code == 303 and evaluated.headers["location"].startswith("/tarefas/")
    task_id = wait_for_task_id(evaluated.headers["location"])
    task = storage.load_task(task_id)
    assert task.kind.value == "evaluation"
    assert task.payload["knowledge_refs"][0]["citation"] == "Aula 1 — Python"
    assert "BASE DE CONHECIMENTO DO CURSO" in task.prompt and "texto[::-1]" in task.prompt
    assert "RUBRICA DE QUALIDADE" in task.prompt

    applied = client.post(
        f"/tarefas/{task_id}",
        data={
            "response_text": json.dumps(
                {
                    "quality": 5,
                    "error_type": "none",
                    "feedback_markdown": "Perfeito: usou slicing (Aula 1 — Python).",
                    "gaps": [],
                }
            )
        },
        follow_redirects=False,
    )
    assert applied.status_code == 303 and applied.headers["location"].startswith("/tentativas/")
    feedback = client.get(applied.headers["location"])
    assert feedback.status_code == 200
    assert "Resposta correta" in feedback.text and "Perfeito: usou slicing" in feedback.text
    assert "Trechos da base de conhecimento consultados na avaliação" in feedback.text
    assert "[F1] Aula 1 — Python" in feedback.text
    event = storage.read_history(cid)[-1]
    assert event["knowledge_refs"] == ["[F1] Aula 1 — Python"]

    # avaliação inline via API também registra refs
    app.state.tasks.provider = FakeProvider(
        [json.dumps({"quality": 4, "error_type": "none", "feedback_markdown": "Bom!", "gaps": []})], name="fake_api"
    )
    inline = client.post(
        "/sessao/responder",
        data={
            "course_id": cid,
            "module_id": "01-fundamentos",
            "item_id": "f-001",
            "intent": "evaluate",
            "elapsed_seconds": "30",
            "answer_text": "Listas são mutáveis; tuplas são imutáveis.",
        },
        follow_redirects=False,
    )
    assert inline.status_code == 303 and inline.headers["location"].startswith("/tentativas/")
    page = client.get(inline.headers["location"])
    assert "Bom!" in page.text and "Trechos da base de conhecimento consultados na avaliação" in page.text
    prompt = app.state.tasks.provider.prompts[0]
    assert "BASE DE CONHECIMENTO DO CURSO" in prompt and "texto[::-1]" in prompt
    assert storage.read_history(cid)[-1]["knowledge_refs"] == ["[F1] Aula 1 — Python"]


# ---------------------------------------------------------------------------
# Fallbacks de embeddings, backup e persistência
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    importlib.util.find_spec("sentence_transformers") is not None,
    reason="extra de embeddings instalado neste ambiente; o fallback não se aplica",
)
def test_local_embeddings_unavailable_falls_back_to_lexical_in_web(tmp_path, clock):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        llm_provider="manual",
        embedding_provider="local",
        embedding_model="modelo-inexistente/para-teste",
    )
    app = create_app(settings, now_fn=clock)
    client = TestClient(app, base_url="http://127.0.0.1")
    cid = create_course_via_bridge(client, exam_draft(), mode="exam", title="Curso Embed")
    added = add_text(client, cid, title="Aula Lambda", text=LAMBDA_SRC)
    assert added.status_code == 303
    page = client.get(added.headers["location"])
    assert page.status_code == 200
    assert "Busca em modo lexical" in page.text and "modelo-inexistente/para-teste" in page.text
    assert "índice sem embeddings" in page.text.lower() or "embeddings locais indisponíveis" in page.text.lower()

    status = app.state.knowledge.index_status(cid)
    assert status.has_index and status.chunks > 0 and not status.hybrid_ready
    assert status.embedding_model is None and status.configured_model == "modelo-inexistente/para-teste"
    search = client.get(kb_url(cid, "/busca?q=computa%C3%A7%C3%A3o"))
    assert search.status_code == 200 and "Aula Lambda" in search.text
    assert "modo lexical (BM25)" in search.text and "índice sem embeddings" in search.text


def test_knowledge_backup_zip_and_restart_persistence(client, app, settings, clock, storage, cid):
    add_text(client, cid, title="Aula 1 — Lambda", text=LAMBDA_SRC, section="Módulo 1")
    client.post(kb_url(cid, "/caderno/nova"), data={"title": "Nota 1", "kind": "resumo", "body": "Conteúdo da nota."})

    export = client.get("/export")
    assert export.status_code == 200
    with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
        names = set(archive.namelist())
    assert f"cursos/{cid}/conhecimento/fontes.json" in names
    assert f"cursos/{cid}/conhecimento/fontes/src-0001/conteudo.md" in names
    assert f"cursos/{cid}/conhecimento/indice/chunks.json" in names
    assert f"cursos/{cid}/conhecimento/indice/manifesto.json" in names
    assert any(name.endswith("/conhecimento/caderno/nt-0001-nota-1.md") for name in names)

    # "reiniciar" o app com o mesmo DATA_DIR mantém fontes, notas, índice e busca
    fresh = TestClient(create_app(settings, now_fn=clock), base_url="http://127.0.0.1")
    dash = fresh.get(kb_url(cid))
    assert dash.status_code == 200 and "Aula 1 — Lambda" in dash.text and "Nota 1" in dash.text
    search = fresh.get(kb_url(cid, "/busca?q=jabuticaba"))
    assert "Nenhum trecho encontrado" in search.text
    search2 = fresh.get(kb_url(cid, "/busca?q=computa%C3%A7%C3%A3o"))
    assert "Aula 1 — Lambda" in search2.text
    assert client.get("/cursos").text.count("Curso KB") >= 1


def test_multi_upload_reindexes_course_once(client, app, cid, monkeypatch):
    kb = app.state.knowledge
    calls = []
    original = kb.reindex

    def counted(course_id, *args, **kwargs):
        calls.append(course_id)
        return original(course_id, *args, **kwargs)

    monkeypatch.setattr(kb, "reindex", counted)
    files = [
        ("files", ("aula-a.txt", b"Texto sobre Lambda e S3.", "text/plain")),
        ("files", ("aula-b.txt", b"Texto sobre KMS e MFA.", "text/plain")),
    ]
    response = add_files(client, cid, files)
    assert response.status_code == 303
    assert calls == [cid]
    assert len(kb.list_sources(cid)) == 2
    assert kb.search(cid, "KMS").hits
