import json

import numpy as np
import pytest

from tests.conftest import FakeEmbedder, exam_draft, make_course
from tests.unit.test_parser_material import make_pdf
from ultraprendizado.core.knowledge.notes import note_filename, serialize_note
from ultraprendizado.core.knowledge.service import (
    KnowledgeError,
    KnowledgeService,
    ReindexReport,
)
from ultraprendizado.core.models import (
    AnswerDraft,
    DocKind,
    Note,
    NoteKind,
    SourceKind,
)
from ultraprendizado.core.parser import MaterialError
from ultraprendizado.core.storage import DataCorruptionError, InvalidIdentifierError, NotFoundError

CID = "curso-kb"
M1 = "01-fundamentos-e-arquitetura"
M2 = "02-seguranca"

LAMBDA_TEXT = (
    "O Amazon Lambda é um serviço de computação sem servidor. Ele executa funções sob demanda e escala "
    "automaticamente. Com Lambda você paga apenas pelo tempo de execução. Funções Lambda podem ser disparadas "
    "por eventos do S3, API Gateway e filas. Para segurança, use papéis do IAM com permissão mínima. "
    "O código roda em contêineres gerenciados e não exige administração de servidores."
)
PYTHON_TEXT = (
    "Em Python, listas são mutáveis e permitem alterar seus elementos. Tuplas são imutáveis e podem ser usadas "
    "como chaves de dicionário. Use listas quando precisar modificar a coleção ao longo do tempo. "
    "Use tuplas para dados fixos e para retornar múltiplos valores de uma função."
)
SEC_TEXT = (
    "Na AWS, o Security Group é stateful e controla o tráfego de rede das instâncias. O Network ACL é stateless. "
    "Use o AWS KMS para gerenciar chaves de criptografia e exigir MFA para ações sensíveis."
)

SRT_BYTES = """1
00:00:00,000 --> 00:00:03,000
Nesta aula vamos configurar o ambiente

2
00:00:03,000 --> 00:00:06,000
Nesta aula vamos configurar o ambiente passo a passo

3
00:00:06,000 --> 00:00:09,000
Instale o Python e o editor de código
""".encode()

VTT_BYTES = """WEBVTT

00:00:01.000 --> 00:00:04.000
<v Instrutor>Bem-vindos ao módulo de segurança.

00:00:04.000 --> 00:00:08.000
Hoje falamos de IAM, MFA e criptografia com KMS.
""".encode()


@pytest.fixture
def cid(storage, clock):
    return make_course(storage, clock, exam_draft(), mode="exam", title="Curso KB")


def make_kb(storage, clock, embedder=None, **overrides) -> KnowledgeService:
    options = {
        "now_fn": clock,
        "chunk_size": 200,
        "chunk_overlap": 40,
        "top_k": 5,
        "max_context_chars": 700,
    }
    options.update(overrides)
    return KnowledgeService(storage, embedder=embedder, **options)


# ---------------------------------------------------------------------------
# Fontes: adicionar / converter / metadados
# ---------------------------------------------------------------------------


def test_add_text_source_creates_files_and_index(storage, clock, cid):
    kb = make_kb(storage, clock)
    result = kb.add_source(
        cid,
        title="Aula 1 — Fundamentos do Lambda",
        text=LAMBDA_TEXT,
        section="Módulo 1 — Fundamentos",
        module_id=M1,
        order=1,
        video_url="https://hotmart.com/curso/aula1",
        tags=["aws", "serverless", "AWS"],
    )
    meta = result.meta
    assert meta.id == "src-0001" and meta.kind == SourceKind.TEXTO
    assert meta.title == "Aula 1 — Fundamentos do Lambda"
    assert meta.section == "Módulo 1 — Fundamentos" and meta.module_id == M1 and meta.order == 1
    assert meta.video_url == "https://hotmart.com/curso/aula1"
    assert meta.tags == ["aws", "serverless"]
    assert meta.char_count > 300 and len(meta.hash) == 64
    assert meta.created_at == clock.now() and meta.updated_at == clock.now()

    base = storage.course_dir(cid) / "conhecimento"
    assert (base / "fontes.json").exists()
    content = (base / "fontes" / "src-0001" / "conteudo.md").read_text(encoding="utf-8")
    assert content.startswith("# Aula 1 — Fundamentos do Lambda\n\n")
    assert "Amazon Lambda" in content
    assert (base / "indice" / "chunks.json").exists() and (base / "indice" / "manifesto.json").exists()
    assert not (base / "indice" / "vetores.npy").exists()

    report = result.report
    assert isinstance(report, ReindexReport)
    assert report.docs_indexed == 1 and report.docs_reused == 0 and report.chunks >= 2
    assert report.mode_used == "lexical" and report.embedded_chunks == 0
    assert "1 documento(s) indexado(s)" in report.summary
    status = kb.index_status(cid)
    assert status.has_index and not status.outdated and status.chunks == report.chunks
    assert status.sources_count == 1 and status.notes_count == 0
    assert status.mode_label == "lexical (BM25)" and status.hybrid_ready is False
    assert status.embedding_model is None and status.configured_model is None
    assert kb.read_source_content(cid, "src-0001") == content


def test_add_transcript_and_pdf_sources_with_auto_titles(storage, clock, cid):
    kb = make_kb(storage, clock)
    first = kb.add_source(cid, filename="aula_01_ambiente.srt", data=SRT_BYTES)
    meta = first.meta
    assert meta.id == "src-0001" and meta.title == "aula 01 ambiente"
    assert meta.kind == SourceKind.TRANSCRICAO and meta.filename_original == "aula_01_ambiente.srt"
    assert meta.order == 1
    content = kb.read_source_content(cid, "src-0001")
    assert content.startswith("# aula 01 ambiente\n\n")
    assert "-->" not in content and "00:00" not in content
    assert content.count("Nesta aula vamos configurar o ambiente") == 1
    original = kb.source_original_path(cid, "src-0001")
    assert original is not None and original.suffix == ".srt" and original.read_bytes() == SRT_BYTES

    second = kb.add_source(cid, filename="modulo-seguranca.vtt", data=VTT_BYTES, section="Módulo 2")
    assert second.meta.kind == SourceKind.TRANSCRICAO and second.meta.id == "src-0002"
    assert second.meta.order == 2
    vtt_content = kb.read_source_content(cid, "src-0002")
    assert "Instrutor: Bem-vindos ao módulo de segurança." in vtt_content

    pdf_bytes = make_pdf("Apostila de apoio com conteudo sobre computacao em nuvem, Lambda e seguranca.")
    third = kb.add_source(cid, filename="apoio.pdf", data=pdf_bytes, title="Apostila de Apoio")
    assert third.meta.kind == SourceKind.PDF and third.meta.id == "src-0003"
    pdf_content = kb.read_source_content(cid, "src-0003")
    assert pdf_content.startswith("# Apostila de Apoio\n\n## Página 1\n\n")
    assert kb.source_original_path(cid, "src-0003").suffix == ".pdf"
    assert third.report.docs_indexed == 1 and third.report.docs_reused == 2

    md = kb.add_source(cid, filename="notas.md", data=b"# Minhas notas\n\n## IAM\n\nUse MFA sempre.")
    assert md.meta.kind == SourceKind.MARKDOWN and "# Minhas notas" in kb.read_source_content(cid, md.meta.id)
    txt = kb.add_source(cid, filename="lembretes.txt", data="Revisar Security Groups amanhã.".encode("cp1252"))
    assert txt.meta.kind == SourceKind.TEXTO and "Revisar Security Groups amanhã." in kb.read_source_content(
        cid, txt.meta.id
    )
    # ordenação por seção (com "Sem seção" por último), depois por ordem/id
    assert [s.id for s in kb.list_sources(cid)] == ["src-0002", "src-0001", "src-0003", "src-0004", "src-0005"]
    groups = kb.grouped_sources(cid)
    assert groups[0][0] == "Módulo 2" and [s.id for s in groups[0][1]] == ["src-0002"]
    assert groups[-1][0] == "Sem seção"
    assert [s.id for s in groups[-1][1]] == ["src-0001", "src-0003", "src-0004", "src-0005"]


def test_add_source_conversion_and_validation_errors(storage, clock, cid):
    kb = make_kb(storage, clock)
    with pytest.raises(MaterialError, match="formato não suportado"):
        kb.add_source(cid, filename="video.mp4", data=b"0123456789")
    with pytest.raises(MaterialError, match="legendas válidas"):
        kb.add_source(cid, filename="vazio.srt", data=b"1\n00:00:01,000 --> 00:00:02,000\n[Music]\n")
    with pytest.raises(MaterialError, match="escaneado"):
        kb.add_source(cid, filename="escaneado.pdf", data=make_pdf(""))
    with pytest.raises(MaterialError, match="cole algum texto"):
        kb.add_source(cid, text="   \n  ")
    with pytest.raises(MaterialError, match="envie um arquivo ou cole um texto"):
        kb.add_source(cid, title="Sem nada")
    with pytest.raises(KnowledgeError, match="video_url"):
        kb.add_source(cid, text="conteúdo", video_url="javascript:alert(1)")
    with pytest.raises(KnowledgeError, match="módulo não encontrado"):
        kb.add_source(cid, text="conteúdo", module_id="99-nao-existe")
    with pytest.raises(MaterialError, match="vazio"):
        kb.add_source(cid, filename="vazio.txt", data=b"")
    assert kb.list_sources(cid) == []
    fontes_dir = storage.course_dir(cid) / "conhecimento" / "fontes"
    assert not fontes_dir.exists() or list(fontes_dir.iterdir()) == []
    assert not (storage.course_dir(cid) / "conhecimento" / "indice" / "chunks.json").exists()


def test_upload_size_limit(storage, clock, cid):
    kb = make_kb(storage, clock, max_upload_mb=1)
    with pytest.raises(MaterialError, match="limite de 1 MB"):
        kb.add_source(cid, filename="grande.txt", data=b"a" * (1024 * 1024 + 1))
    assert kb.list_sources(cid) == []


def test_unknown_course_or_source_raises(storage, clock, cid):
    kb = make_kb(storage, clock)
    with pytest.raises(NotFoundError):
        kb.add_source("curso-inexistente", text="oi")
    with pytest.raises(InvalidIdentifierError):
        kb.get_source(cid, "../../etc")
    with pytest.raises(NotFoundError):
        kb.get_source(cid, "src-0099")
    with pytest.raises(NotFoundError):
        kb.read_source_content(cid, "src-0099")
    assert kb.list_sources("curso-inexistente") == []
    kb.add_source(cid, text="x")
    with pytest.raises(InvalidIdentifierError):
        kb.get_source(cid, "src-1")


def test_update_and_delete_source(storage, clock, cid):
    kb = make_kb(storage, clock)
    added = kb.add_source(cid, title="Aula antiga", text=LAMBDA_TEXT, section="Módulo 1", order=1).meta
    clock.advance(minutes=5)
    updated = kb.update_source(
        cid,
        added.id,
        title="Aula nova sobre Lambda",
        section="Módulo 2 — Segurança",
        module_id=M2,
        order=7,
        video_url="https://example.com/video",
        tags=["nova"],
    )
    meta = updated.meta
    assert meta.id == "src-0001" and meta.title == "Aula nova sobre Lambda"
    assert meta.section == "Módulo 2 — Segurança" and meta.module_id == M2 and meta.order == 7
    assert meta.video_url == "https://example.com/video" and meta.tags == ["nova"]
    assert meta.created_at == added.created_at and meta.updated_at > added.updated_at
    assert updated.report.docs_indexed == 1
    # o título novo aparece na busca e nas citações
    result = kb.search(cid, "computação sem servidor")
    assert result.hits and "Aula nova sobre Lambda" in result.hits[0].citation
    assert kb.index_status(cid).outdated is False

    with pytest.raises(KnowledgeError, match="módulo não encontrado"):
        kb.update_source(cid, added.id, title="X", module_id="99-nao-existe")
    with pytest.raises(KnowledgeError, match="video_url"):
        kb.update_source(cid, added.id, title="X", video_url="ftp://invalido")
    with pytest.raises(NotFoundError):
        kb.update_source(cid, "src-0099", title="X")

    deleted_report = kb.delete_source(cid, added.id)
    assert deleted_report.docs_removed == 1 and deleted_report.chunks == 0
    assert kb.list_sources(cid) == []
    assert not (storage.course_dir(cid) / "conhecimento" / "fontes" / "src-0001").exists()
    status = kb.index_status(cid)
    assert status.has_index and status.chunks == 0 and status.outdated is False
    with pytest.raises(NotFoundError):
        kb.delete_source(cid, added.id)


# ---------------------------------------------------------------------------
# Busca lexical, citações e filtros
# ---------------------------------------------------------------------------


def seed_corpus(kb, cid):
    kb.add_source(cid, title="Aula 1 — Lambda", text=LAMBDA_TEXT, section="Fundamentos", module_id=M1, order=1)
    kb.add_source(cid, title="Aula 2 — Python", text=PYTHON_TEXT, section="Fundamentos", module_id=M1, order=2)
    kb.add_source(cid, title="Aula 3 — Segurança", text=SEC_TEXT, section="Segurança", module_id=M2, order=3)
    kb.create_note(
        cid,
        title="Resumo de Lambda",
        kind=NoteKind.RESUMO,
        sources=["src-0001"],
        body="Lambda é serverless e orientado a eventos. Palavra-chave única: xilofone.\n",
    )


def test_lexical_search_returns_ranked_hits_with_citations(storage, clock, cid):
    kb = make_kb(storage, clock)
    seed_corpus(kb, cid)

    result = kb.search(cid, "computação sem servidor")
    assert result.mode_used == "lexical" and result.warning is None
    top = result.hits[0]
    assert top.doc_id == "src-0001" and top.title == "Aula 1 — Lambda"
    assert top.ref == "F1" and top.citation == "Aula 1 — Lambda"
    assert top.lexical_rank == 0 and top.semantic_rank is None
    assert "computação sem servidor" in top.text
    assert result.total_chunks >= len(result.hits) > 0
    assert all(h.doc_id == "src-0001" for h in result.hits[:2])

    # acentos: consulta sem acento encontra texto acentuado e vice-versa
    assert kb.search(cid, "seguranca criptografia").hits[0].doc_id == "src-0003"
    assert kb.search(cid, "segurança criptografia").hits[0].doc_id == "src-0003"

    note_hits = kb.search(cid, "xilofone")
    assert len(note_hits.hits) == 1
    note_hit = note_hits.hits[0]
    assert note_hit.doc_kind == DocKind.NOTA and note_hit.ref == "N1"
    assert note_hit.citation.startswith("Nota: Resumo de Lambda")


def test_search_filters_top_k_and_empty_cases(storage, clock, cid):
    kb = make_kb(storage, clock)
    seed_corpus(kb, cid)

    only_notes = kb.search(cid, "lambda", doc_kind="nota")
    assert {h.doc_id for h in only_notes.hits} == {"nt-0001"}
    only_sources = kb.search(cid, "lambda", doc_kind=DocKind.FONTE)
    assert all(h.doc_kind == DocKind.FONTE for h in only_sources.hits) and only_sources.hits

    module_two = kb.search(cid, "segurança", module_id=M2)
    assert module_two.hits and all(h.doc_id == "src-0003" for h in module_two.hits)
    none_for_filter = kb.search(cid, "criptografia", module_id=M1)
    assert none_for_filter.hits == []
    only_m1 = kb.search(cid, "criptografia", module_id=M2)
    assert only_m1.hits and all(h.doc_id == "src-0003" for h in only_m1.hits)

    limited = kb.search(cid, "lambda", top_k=1)
    assert len(limited.hits) <= 1

    no_match = kb.search(cid, "palavraquenaoexiste")
    assert no_match.hits == [] and no_match.warning is None
    assert kb.search(cid, "   ").hits == [] and "digite uma consulta" in kb.search(cid, "").warning
    assert kb.search(cid, "lambda", doc_ids={"nt-0001"}).hits[0].doc_id == "nt-0001"


def test_search_on_empty_or_corrupted_index_is_friendly(storage, clock, cid):
    kb = make_kb(storage, clock)
    empty = kb.search(cid, "qualquer coisa")
    assert empty.hits == [] and "índice vazio" in empty.warning
    seed_corpus(kb, cid)
    (storage.course_dir(cid) / "conhecimento" / "indice" / "chunks.json").write_text("{corrompido", encoding="utf-8")
    broken = kb.search(cid, "lambda")
    assert broken.hits == [] and "índice inválido" in broken.warning
    status = kb.index_status(cid)
    assert status.index_error is not None and status.outdated is True and status.has_index is False
    # reindex reparaciona (reconstrução completa automática)
    report = kb.reindex(cid)
    assert report.mode_used == "lexical" and report.chunks > 0
    assert kb.index_status(cid).outdated is False
    assert kb.search(cid, "lambda").hits


# ---------------------------------------------------------------------------
# Caderno de notas
# ---------------------------------------------------------------------------


def test_notes_crud_and_indexing(storage, clock, cid):
    kb = make_kb(storage, clock)
    kb.add_source(cid, title="Aula 1", text=LAMBDA_TEXT)
    created = kb.create_note(
        cid,
        title="Conceito: Lambda & eventos",
        kind="conceito",
        tags=["aws", "serverless"],
        sources=["src-0001"],
        body="Lambda executa código por eventos. Palavra marcadora: ornitorrinco.\n",
    )
    note = created.note
    assert note.id == "nt-0001" and note.kind == NoteKind.CONCEITO
    assert created.report.docs_indexed == 1 and created.report.docs_reused == 1
    path = storage.course_dir(cid) / "conhecimento" / "caderno" / note_filename("nt-0001", note.title)
    assert path.exists()
    raw = path.read_text(encoding="utf-8")
    assert raw.startswith('---\nid: "nt-0001"\n') and "ornitorrinco" in raw

    second = kb.create_note(cid, title="Segunda nota", kind=NoteKind.DUVIDA, body="Dúvida sobre IAM.")
    assert second.note.id == "nt-0002"
    with pytest.raises(KnowledgeError, match="fonte relacionada não encontrada"):
        kb.create_note(cid, title="X", sources=["src-0099"])
    with pytest.raises(KnowledgeError, match="nota relacionada não encontrada"):
        kb.create_note(cid, title="X", related=["nt-0099"])
    with pytest.raises(KnowledgeError, match="tipo de nota inválido"):
        kb.create_note(cid, title="X", kind="inventado")
    with pytest.raises(KnowledgeError, match="title"):
        kb.create_note(cid, title="   ")

    notes, errors = kb.list_notes(cid)
    assert [n.id for n in notes] == ["nt-0001", "nt-0002"] and errors == []
    found = kb.search(cid, "ornitorrinco")
    assert len(found.hits) == 1 and found.hits[0].doc_kind == DocKind.NOTA
    assert found.hits[0].citation == "Nota: Conceito: Lambda & eventos"

    clock.advance(minutes=10)
    updated = kb.update_note(
        cid,
        "nt-0001",
        title="Conceito atualizado: Lambda",
        kind=NoteKind.RESUMO,
        tags=["aws"],
        related=["nt-0002"],
        sources=["src-0001"],
        body="Texto novo com a palavra pitanga.\n\n---\n\nFim da nota.\n",
    )
    assert updated.note.id == "nt-0001" and updated.note.created_at == note.created_at
    assert updated.note.updated_at > note.updated_at and updated.note.kind == NoteKind.RESUMO
    assert updated.note.related == ["nt-0002"]
    loaded = kb.get_note(cid, "nt-0001")
    assert loaded.title == "Conceito atualizado: Lambda" and "pitanga" in loaded.body and "---" in loaded.body
    assert kb.search(cid, "ornitorrinco").hits == []
    assert kb.search(cid, "pitanga").hits[0].doc_kind == DocKind.NOTA
    assert kb.update_note(cid, "nt-0001", title="Auto relação", related=["nt-0001"], body="x").note.related == []

    with pytest.raises(InvalidIdentifierError):
        kb.get_note(cid, "../nt-0001")
    with pytest.raises(NotFoundError):
        kb.get_note(cid, "nt-0099")
    with pytest.raises(NotFoundError):
        kb.update_note(cid, "nt-0099", title="X")

    removed = kb.delete_note(cid, "nt-0001")
    assert removed.docs_removed == 1 and removed.chunks > 0
    with pytest.raises(NotFoundError):
        kb.get_note(cid, "nt-0001")
    assert kb.search(cid, "pitanga").hits == []
    assert [n.id for n in kb.list_notes(cid)[0]] == ["nt-0002"]


def test_note_only_with_title_is_searchable_and_notes_highlight_sections(storage, clock, cid):
    kb = make_kb(storage, clock)
    note = kb.create_note(cid, title="Palavra rara: zircônio", body="").note
    hits = kb.search(cid, "zircônio")
    assert len(hits.hits) == 1 and hits.hits[0].doc_id == note.id
    assert hits.hits[0].title == "Palavra rara: zircônio"

    kb2 = kb.create_note(
        cid,
        title="Nota com seções",
        body="## Tabela\n\nConteúdo sobre mercúrio.\n\n## Outra\n\nNada relevante.\n",
    ).note
    hits2 = kb.search(cid, "mercúrio")
    assert hits2.hits[0].doc_id == kb2.id
    assert hits2.hits[0].heading == "Tabela"
    assert hits2.hits[0].citation == "Nota: Nota com seções › Tabela"


def test_manual_note_edit_is_detected_and_incorporated_on_reindex(storage, clock, cid):
    kb = make_kb(storage, clock)
    note = kb.create_note(cid, title="Nota manual", body="Conteúdo inicial.").note
    path = storage.course_dir(cid) / "conhecimento" / "caderno" / note_filename(note.id, note.title)
    manual = path.read_text(encoding="utf-8").replace("Conteúdo inicial.", "Conteúdo editado à mão com jabuticaba.")
    path.write_text(manual, encoding="utf-8")
    status = kb.index_status(cid)
    assert status.outdated is True and status.stale_docs == ["nt-0001"]
    report = kb.reindex(cid)
    assert report.docs_indexed == 1 and report.docs_reused == 0
    assert kb.index_status(cid).outdated is False
    assert kb.search(cid, "jabuticaba").hits[0].doc_id == "nt-0001"

    # arquivo inválido não derruba o app: aparece nos avisos e fica fora do índice
    (path.parent / "nt-0003-quebrada.md").write_text("sem frontmatter", encoding="utf-8")
    notes, errors = kb.list_notes(cid)
    assert any("frontmatter ausente" in e for e in errors)
    report2 = kb.reindex(cid)
    assert any("nt-0003-quebrada.md" in w for w in report2.all_warnings)
    status2 = kb.index_status(cid)
    assert any("nt-0003-quebrada.md" in w for w in status2.warnings)


# ---------------------------------------------------------------------------
# Incremental / full / corrupção
# ---------------------------------------------------------------------------


def read_manifest(storage, cid) -> dict:
    path = storage.course_dir(cid) / "conhecimento" / "indice" / "manifesto.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_incremental_reindex_reuses_unchanged_docs_and_prunes_removed(storage, clock, cid):
    kb = make_kb(storage, clock)
    kb.add_source(cid, title="A", text=LAMBDA_TEXT)
    manifest1 = read_manifest(storage, cid)
    assert list(manifest1["docs"]) == ["src-0001"] and manifest1["total_chunks"] >= 2

    clock.advance(minutes=1)
    report2 = kb.add_source(cid, title="B", text=PYTHON_TEXT).report
    assert report2.docs_indexed == 1 and report2.docs_reused == 1 and report2.docs_removed == 0
    manifest2 = read_manifest(storage, cid)
    assert manifest2["docs"]["src-0001"]["indexed_at"] == manifest1["docs"]["src-0001"]["indexed_at"]
    assert manifest2["docs"]["src-0002"]["indexed_at"] != manifest1["docs"]["src-0001"]["indexed_at"]

    # edição manual do conteudo.md -> stale -> reindex incremental reindexa só ele
    path = storage.course_dir(cid) / "conhecimento" / "fontes" / "src-0001" / "conteudo.md"
    path.write_text(
        path.read_text(encoding="utf-8") + "\n\nParágrafo adicionado com a palavra tamarindo.\n", encoding="utf-8"
    )
    status = kb.index_status(cid)
    assert (
        status.outdated
        and status.stale_docs == ["src-0001"]
        and status.unindexed_docs == []
        and status.removed_docs == []
    )
    report3 = kb.reindex(cid)
    assert report3.full is False and report3.docs_indexed == 1 and report3.docs_reused == 1
    assert kb.search(cid, "tamarindo").hits[0].doc_id == "src-0001"
    assert kb.index_status(cid).outdated is False

    # documento novo no disco ainda não indexado
    clock.advance(minutes=2)
    kb.create_note(cid, title="Nota nova", body="Texto com a palavra caju.")
    # criação via serviço já reindexa; simulamos um arquivo copiado à mão:
    stray = storage.course_dir(cid) / "conhecimento" / "fontes" / "src-0009"
    stray.mkdir()
    (stray / "conteudo.md").write_text("# Fora do registro\n\nnão deve entrar no índice\n", encoding="utf-8")
    report4 = kb.reindex(cid)
    assert report4.docs_reused == 3 and report4.docs_indexed == 0
    assert "src-0009" not in read_manifest(storage, cid)["docs"]

    report5 = kb.reindex(cid, full=True)
    assert report5.full is True and report5.docs_indexed == 3 and report5.docs_reused == 0
    assert report5.chunks == len(kb.search(cid, "lambda").hits) or report5.chunks > 0

    # remover uma nota pelo serviço tira do manifesto
    clock.advance(minutes=1)
    kb.delete_note(cid, "nt-0001")
    manifest_after = read_manifest(storage, cid)
    assert "nt-0001" not in manifest_after["docs"] and manifest_after["total_chunks"] > 0


def test_reindex_missing_content_source_is_reported_not_fatal(storage, clock, cid):
    kb = make_kb(storage, clock)
    kb.add_source(cid, title="Some", text="conteúdo qualquer sobre lambda")
    (storage.course_dir(cid) / "conhecimento" / "fontes" / "src-0001" / "conteudo.md").unlink()
    status = kb.index_status(cid)
    assert any("conteúdo ausente" in w for w in status.warnings)
    assert status.outdated is True and status.removed_docs == ["src-0001"]
    report = kb.reindex(cid)
    assert report.docs_removed == 1 and any("conteúdo ausente" in w for w in report.all_warnings)
    assert kb.index_status(cid).chunks == 0


def test_corrupt_fontes_json_raises_data_corruption(storage, clock, cid):
    kb = make_kb(storage, clock)
    kb.add_source(cid, title="A", text="algum texto")
    (storage.course_dir(cid) / "conhecimento" / "fontes.json").write_text("{quebrado", encoding="utf-8")
    with pytest.raises(DataCorruptionError):
        kb.list_sources(cid)
    with pytest.raises(DataCorruptionError):
        kb.reindex(cid)


# ---------------------------------------------------------------------------
# Híbrido (embeddings) e fallbacks
# ---------------------------------------------------------------------------


def test_hybrid_search_finds_semantic_match_absent_from_lexical(storage, clock, cid):
    embedder = FakeEmbedder()
    kb = make_kb(storage, clock, embedder=embedder)
    added = kb.add_source(cid, title="Aula Lambda", text="Amazon Lambda executa funções sob demanda e escala sozinho.")
    assert added.report.mode_used == "hibrido" and added.report.embedded_chunks == added.report.chunks
    status = kb.index_status(cid)
    assert status.hybrid_ready and status.embedding_model == "fake-embedder"
    assert status.configured_model == "fake-embedder" and not status.needs_full_reindex
    assert status.mode_label == "híbrido (BM25 + embeddings)"
    assert (storage.course_dir(cid) / "conhecimento" / "indice" / "vetores.npy").exists()

    # "serverless" não aparece no texto, mas o FakeEmbedder mapeia para a mesma dimensão de "lambda"
    result = kb.search(cid, "serverless")
    assert result.mode_used == "hibrido" and result.warning is None
    assert result.hits and result.hits[0].doc_id == "src-0001"
    assert result.hits[0].semantic_rank == 0 and result.hits[0].lexical_rank is None

    # termo lexical continua funcionando e recebe contribuição das duas pernas
    lexical = kb.search(cid, "funções")
    assert lexical.mode_used == "hibrido" and lexical.hits[0].doc_id == "src-0001"
    assert lexical.hits[0].lexical_rank == 0


def test_hybrid_incremental_encodes_only_new_chunks_and_full_encodes_all(storage, clock, cid):
    embedder = FakeEmbedder()
    kb = make_kb(storage, clock, embedder=embedder)
    kb.add_source(cid, title="Aula 1", text=LAMBDA_TEXT)
    first_total = kb.index_status(cid).chunks
    assert len(embedder.calls) == 1 and len(embedder.calls[-1]) == first_total

    clock.advance(minutes=1)
    report = kb.add_source(cid, title="Aula 2", text=PYTHON_TEXT).report
    assert report.mode_used == "hibrido" and report.docs_reused == 1 and report.docs_indexed == 1
    assert report.embedded_chunks == report.chunks - first_total
    assert len(embedder.calls[-1]) == report.embedded_chunks

    # reindex incremental sem mudanças não chama o modelo
    calls_before = len(embedder.calls)
    rerun = kb.reindex(cid)
    assert rerun.embedded_chunks == 0 and rerun.docs_reused == 2 and len(embedder.calls) == calls_before

    # full reindex re-codifica todos os chunks
    total = kb.index_status(cid).chunks
    full = kb.reindex(cid, full=True)
    assert full.embedded_chunks == total and len(embedder.calls) == calls_before + 1
    assert len(embedder.calls[-1]) == total
    vectors = np.load(storage.course_dir(cid) / "conhecimento" / "indice" / "vetores.npy")
    assert vectors.shape == (total, FakeEmbedder.DIM) and vectors.dtype == np.float32
    norms = np.linalg.norm(vectors, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-4)


def test_model_change_requires_full_reindex_and_search_falls_back(storage, clock, cid):
    kb = make_kb(storage, clock, embedder=FakeEmbedder("modelo-a"))
    kb.add_source(cid, title="Aula Lambda", text=LAMBDA_TEXT)
    kb.add_source(cid, title="Aula Segurança", text=SEC_TEXT)
    other = make_kb(storage, clock, embedder=FakeEmbedder("modelo-b"))
    status = other.index_status(cid)
    assert status.needs_full_reindex is True and status.hybrid_ready is False
    assert status.embedding_model == "modelo-a" and status.configured_model == "modelo-b"
    result = other.search(cid, "servidor")
    assert result.mode_used == "lexical"
    assert result.warning and "reindexe tudo" in result.warning and "modelo-a" in result.warning
    assert result.hits and result.hits[0].doc_id == "src-0001"
    # reindex incremental já re-codifica tudo porque o modelo mudou
    report = other.reindex(cid)
    assert report.mode_used == "hibrido" and report.embedded_chunks == report.chunks
    assert report.docs_reused == 2  # chunks reaproveitados, vetores refeitos
    status2 = other.index_status(cid)
    assert status2.hybrid_ready and not status2.needs_full_reindex
    hybrid = other.search(cid, "serverless")
    assert hybrid.mode_used == "hibrido" and hybrid.warning is None
    assert hybrid.hits[0].doc_id == "src-0001"


def test_embeddings_disabled_after_enable_and_embeddings_unavailable_fallback(storage, clock, cid):
    kb = make_kb(storage, clock, embedder=FakeEmbedder())
    kb.add_source(cid, title="Aula Lambda", text=LAMBDA_TEXT)
    lexical_kb = make_kb(storage, clock, embedder=None)
    result = lexical_kb.search(cid, "servidor")
    assert result.mode_used == "lexical" and result.warning and "desativados" in result.warning
    assert result.hits
    report = lexical_kb.reindex(cid)
    assert report.mode_used == "lexical" and report.warning is None
    assert not (storage.course_dir(cid) / "conhecimento" / "indice" / "vetores.npy").exists()
    assert lexical_kb.index_status(cid).embedding_model is None

    failing = make_kb(storage, clock, embedder=FakeEmbedder(fail=True))
    report_fail = failing.reindex(cid)
    assert report_fail.mode_used == "lexical" and "falha simulada" in (report_fail.warning or "")
    assert "modo lexical" in report_fail.summary
    status = failing.index_status(cid)
    assert status.has_index and not status.hybrid_ready and status.embedding_model is None
    assert status.configured_model == "fake-embedder" and status.chunks > 0
    search_fail = failing.search(cid, "servidor")
    assert search_fail.mode_used == "lexical" and "sem embeddings" in (search_fail.warning or "")
    assert search_fail.hits

    # quando o modelo volta a funcionar, o incremental codifica todos os chunks (não havia vetores)
    working = make_kb(storage, clock, embedder=FakeEmbedder())
    report_ok = working.reindex(cid)
    assert report_ok.mode_used == "hibrido" and report_ok.embedded_chunks == report_ok.chunks
    assert working.index_status(cid).hybrid_ready


def test_vector_model_mismatch_with_numpy_dimension(storage, clock, cid):
    kb = make_kb(storage, clock, embedder=FakeEmbedder())
    kb.add_source(cid, title="Aula Lambda", text=LAMBDA_TEXT)
    # troca o arquivo de vetores por um com dimensão errada
    vectors_path = storage.course_dir(cid) / "conhecimento" / "indice" / "vetores.npy"
    np.save(vectors_path, np.ones((1, 3), dtype=np.float32))
    assert kb.index_status(cid).index_error is not None
    result = kb.search(cid, "lambda")
    assert result.hits == [] and "índice inválido" in (result.warning or "")
    report = kb.reindex(cid)
    assert report.mode_used == "hibrido" and kb.index_status(cid).hybrid_ready


# ---------------------------------------------------------------------------
# Contexto para IA e consultas
# ---------------------------------------------------------------------------


def test_context_for_formats_refs_and_respects_budget(storage, clock, cid):
    kb = make_kb(storage, clock, embedder=FakeEmbedder())
    seed_corpus(kb, cid)
    ctx = kb.context_for(cid, "computação sem servidor", top_k=3, max_chars=700)
    assert ctx.is_empty is False and ctx.mode_used == "hibrido"
    assert ctx.text.startswith("[F1] Aula 1 — Lambda\n")
    assert "Amazon Lambda" in ctx.text
    assert ctx.refs and ctx.refs[0]["ref"] == "F1" and ctx.refs[0]["doc_id"] == "src-0001"
    assert ctx.refs[0]["doc_kind"] == "fonte" and ctx.refs[0]["citation"] == "Aula 1 — Lambda"
    assert ctx.refs_line().startswith("[F1] Aula 1 — Lambda")
    assert len(ctx.text) <= 700
    # orçamento pequeno trunca o bloco
    tiny = kb.context_for(cid, "computação sem servidor", top_k=3, max_chars=260)
    assert 0 < len(tiny.text) <= 260 and tiny.refs
    # referências de notas usam N#
    only_notes = kb.context_for(cid, "xilofone", doc_kind="nota")
    assert only_notes.text.startswith("[N1] Nota: Resumo de Lambda")


def test_context_for_prefers_module_sources_and_falls_back_to_whole_course(storage, clock, cid):
    kb = make_kb(storage, clock)
    kb.add_source(cid, title="Aula 1 — Lambda", text=LAMBDA_TEXT, module_id=M1)
    kb.add_source(cid, title="Aula 3 — Segurança", text=SEC_TEXT, module_id=M2)
    # módulo 2 tem fonte própria: só ela é usada
    ctx_m2 = kb.context_for(cid, "segurança criptografia lambda", module_id=M2)
    assert ctx_m2.hits and all(hit.doc_id == "src-0002" for hit in ctx_m2.hits)
    # módulo sem fonte vinculada (M1 consultando termo só da M2) cai para o curso inteiro
    ctx_fallback = kb.context_for(cid, "criptografia kms", module_id=M1)
    assert ctx_fallback.hits and ctx_fallback.hits[0].doc_id == "src-0002"
    # com módulo e resultado local existente, não usa outras fontes
    ctx_local = kb.context_for(cid, "lambda servidor", module_id=M1)
    assert ctx_local.hits and all(hit.doc_id == "src-0001" for hit in ctx_local.hits)


def test_context_for_empty_index_returns_empty_with_warning(storage, clock, cid):
    kb = make_kb(storage, clock)
    ctx = kb.context_for(cid, "qualquer pergunta")
    assert ctx.is_empty and ctx.refs == [] and ctx.hits == []
    assert ctx.warning and "índice vazio" in ctx.warning


def test_consultas_append_list_get(storage, clock, cid):
    kb = make_kb(storage, clock, embedder=FakeEmbedder())
    seed_corpus(kb, cid)
    clock.advance(minutes=1)
    record = kb.append_consulta(
        cid,
        question="O que é Lambda?",
        answer=AnswerDraft(answer_markdown="Lambda é serverless [F1].", cited_refs=["F1"]),
        refs=[{"ref": "F1", "doc_id": "src-0001", "citation": "Aula 1 — Lambda"}],
        mode_used="hibrido",
    )
    assert len(record.id) == 32 and record.ts == clock.now() and record.cited_refs == ["F1"]
    clock.advance(minutes=1)
    second = kb.append_consulta(
        cid,
        question="O que são tuplas?",
        answer=AnswerDraft(answer_markdown="Tuplas são imutáveis.", cited_refs=[]),
        refs=[],
        mode_used="lexical",
        warning="aviso de teste",
    )
    assert kb.get_consulta(cid, record.id).answer_markdown.startswith("Lambda é serverless")
    listed = kb.list_consultas(cid, limit=5)
    assert [item.id for item in listed] == [second.id, record.id]
    assert len(kb.list_consultas(cid, limit=1)) == 1
    with pytest.raises(NotFoundError):
        kb.get_consulta(cid, "0" * 32)
    # linha corrompida no jsonl é ignorada
    path = storage.course_dir(cid) / "conhecimento" / "consultas.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write("{linha corrompida\n")
    assert len(kb.list_consultas(cid, limit=10)) == 2


# ---------------------------------------------------------------------------
# Verificação
# ---------------------------------------------------------------------------


def test_verify_knowledge_reports_issues(storage, clock, cid):
    kb = make_kb(storage, clock)
    kb.add_source(cid, title="Aula 1", text=LAMBDA_TEXT)
    note = kb.create_note(cid, title="Nota 1", body="Conteúdo", sources=["src-0001"]).note
    assert kb.verify_knowledge(cid).ok is True
    issues = kb.verify_knowledge(cid).issues
    assert issues == []

    # conteúdo alterado à mão fica pendente de reindexação
    content_path = storage.course_dir(cid) / "conhecimento" / "fontes" / "src-0001" / "conteudo.md"
    content_path.write_text(content_path.read_text(encoding="utf-8") + "\nAlteração manual.", encoding="utf-8")
    issues = kb.verify_knowledge(cid).issues
    assert any("alterado após a indexação: src-0001" in issue for issue in issues)

    # pasta órfã
    orphan = storage.course_dir(cid) / "conhecimento" / "fontes" / "src-0042"
    orphan.mkdir()
    (orphan / "conteudo.md").write_text("órfã", encoding="utf-8")
    issues = kb.verify_knowledge(cid).issues
    assert any("pasta órfã" in issue and "src-0042" in issue for issue in issues)

    # nota manual com relação quebrada e nota inválida
    caderno = storage.course_dir(cid) / "conhecimento" / "caderno"
    bad_rel = Note(
        id="nt-0002",
        title="Relação quebrada",
        kind=NoteKind.CONCEITO,
        related=["nt-0099"],
        sources=["src-0099"],
        created_at=clock.now(),
        updated_at=clock.now(),
        body="x",
    )
    (caderno / note_filename("nt-0002", "Relação quebrada")).write_text(serialize_note(bad_rel), encoding="utf-8")
    (caderno / "nt-0003-invalida.md").write_text("sem frontmatter", encoding="utf-8")
    issues = kb.verify_knowledge(cid).issues
    assert any("related aponta para nota inexistente (nt-0099)" in issue for issue in issues)
    assert any("sources aponta para fonte inexistente (src-0099)" in issue for issue in issues)
    assert any("nt-0003-invalida.md" in issue for issue in issues)
    assert note.id == "nt-0001"

    # índice corrompido
    (storage.course_dir(cid) / "conhecimento" / "indice" / "manifesto.json").unlink()
    issues = kb.verify_knowledge(cid).issues
    assert any("índice" in issue for issue in issues)


def test_auto_reindex_disabled_marks_unindexed(storage, clock, cid):
    kb = make_kb(storage, clock, auto_reindex=False)
    result = kb.add_source(cid, title="Sem auto", text="texto com palavra gengibre")
    assert result.report is None
    status = kb.index_status(cid)
    assert status.has_index is False and status.outdated is True and status.unindexed_docs == ["src-0001"]
    notes = kb.create_note(cid, title="Nota", body="texto com gengibre também")
    assert notes.report is None
    assert kb.search(cid, "gengibre").hits == []
    report = kb.reindex(cid)
    assert report.docs_indexed == 2 and kb.search(cid, "gengibre").hits


def test_export_zip_includes_knowledge_files(storage, clock, cid):
    import io
    import zipfile

    kb = make_kb(storage, clock)
    kb.add_source(cid, title="Aula 1", text=LAMBDA_TEXT)
    kb.create_note(cid, title="Nota 1", body="Conteúdo")
    with zipfile.ZipFile(io.BytesIO(storage.export_zip())) as archive:
        names = set(archive.namelist())
    assert f"cursos/{cid}/conhecimento/fontes.json" in names
    assert f"cursos/{cid}/conhecimento/fontes/src-0001/conteudo.md" in names
    assert f"cursos/{cid}/conhecimento/indice/chunks.json" in names
    assert f"cursos/{cid}/conhecimento/indice/manifesto.json" in names
    assert any(name.endswith("/conhecimento/caderno/nt-0001-nota-1.md") for name in names)


def test_add_source_skips_orphan_folder_without_registry_entry(storage, clock, cid):
    kb = make_kb(storage, clock)
    orphan = storage.course_dir(cid) / "conhecimento" / "fontes" / "src-0001"
    orphan.mkdir(parents=True)
    (orphan / "conteudo.md").write_text("?rf?", encoding="utf-8")

    result = kb.add_source(cid, title="Nova", text=LAMBDA_TEXT)
    assert result.meta.id == "src-0002"
    assert (orphan / "conteudo.md").read_text(encoding="utf-8") == "?rf?"
    assert kb.search(cid, "Lambda").hits


def test_add_source_can_defer_reindex(storage, clock, cid):
    kb = make_kb(storage, clock)
    first = kb.add_source(cid, title="A", text=LAMBDA_TEXT, auto_reindex=False)
    second = kb.add_source(cid, title="B", text=PYTHON_TEXT, auto_reindex=False)
    assert first.report is None and second.report is None
    report = kb.reindex(cid)
    assert report.docs_indexed == 2
    assert kb.search(cid, "Lambda").hits and kb.search(cid, "tuplas").hits


def test_has_indexed_content_reads_only_the_manifest(storage, clock, cid):
    kb = make_kb(storage, clock)
    assert kb.has_indexed_content(cid) is False
    kb.add_source(cid, title="Lambda", text=LAMBDA_TEXT)
    assert kb.has_indexed_content(cid) is True
    content = storage.course_dir(cid) / "conhecimento" / "fontes" / "src-0001" / "conteudo.md"
    content.unlink()
    assert kb.has_indexed_content(cid) is True
    assert kb.index_status(cid).outdated is True
