import pytest

from tests.unit.test_parser_material import make_pdf
from ultraprendizado.core.knowledge.bm25 import BM25, fold, tokenize
from ultraprendizado.core.knowledge.chunking import (
    chunk_markdown,
    pdf_to_markdown,
    plain_to_markdown,
    split_text,
)
from ultraprendizado.core.knowledge.index import clean_heading, format_citation
from ultraprendizado.core.models import DocKind
from ultraprendizado.core.parser import MaterialError

# ---------------------------------------------------------------------------
# split_text / chunk_markdown
# ---------------------------------------------------------------------------


def test_split_text_short_and_empty():
    assert split_text("", max_chars=100) == []
    assert split_text("texto curto", max_chars=100) == ["texto curto"]


def test_split_text_respects_limit_and_overlap():
    paragraph = " ".join(f"palavra{i:03d}" for i in range(120))
    chunks = split_text(paragraph, max_chars=200, overlap=50)
    assert len(chunks) > 3
    assert all(0 < len(chunk) <= 200 for chunk in chunks)
    # o início do próximo chunk reaproveita palavras inteiras do final do anterior
    first_words = chunks[1].split()
    assert first_words[0].startswith("palavra")
    assert first_words[0] in chunks[0].split()[-8:]
    assert all(any(not w.startswith("palavra") or w.isalnum() for w in chunk.split()) for chunk in chunks)
    # nenhum conteúdo se perde
    assert "palavra000" in chunks[0] and "palavra119" in chunks[-1]


def test_split_text_keeps_paragraphs_and_splits_giant_sentences():
    text = "Parágrafo um curto.\n\n" + ("x" * 500 + " ") * 2
    chunks = split_text(text, max_chars=180, overlap=30)
    assert chunks[0].startswith("Parágrafo um curto.")
    assert all(len(chunk) <= 180 for chunk in chunks)
    giant_word = "a" * 450
    pieces = split_text(giant_word, max_chars=100, overlap=10)
    assert [len(piece) for piece in pieces] == [100, 100, 100, 100, 50]
    assert all(set(piece) == {"a"} for piece in pieces)


def test_chunk_markdown_uses_heading_hierarchy_and_pages():
    markdown = (
        "# Doc Principal\n\nIntrodução geral.\n\n"
        "## Seção A\n\nConteúdo A.\n\n"
        "### Sub A1\n\nConteúdo A1.\n\n"
        "## Seção B\n\nConteúdo B.\n\n"
        "## Página 4\n\nTexto da página quatro.\n"
    )
    chunks = chunk_markdown(markdown, max_chars=500, overlap=50)
    assert [c.heading for c in chunks] == [
        "Doc Principal",
        "Doc Principal › Seção A",
        "Doc Principal › Seção A › Sub A1",
        "Doc Principal › Seção B",
        "Doc Principal",
    ]
    assert [c.page for c in chunks] == [None, None, None, None, 4]
    assert chunks[-1].text == "Texto da página quatro."
    assert clean_heading("Doc Principal › Seção B", "Doc Principal") == "Seção B"
    assert clean_heading("Outro › Título", "Doc Principal") == "Outro › Título"


def test_chunk_markdown_splits_long_sections_with_overlap():
    body = " ".join(f"termo{i}" for i in range(150))
    chunks = chunk_markdown(f"# T\n\n## Longa\n\n{body}", max_chars=220, overlap=40)
    assert len(chunks) > 2
    assert all(c.heading == "T › Longa" for c in chunks)
    assert all(len(c.text) <= 220 for c in chunks)


def test_chunk_markdown_empty_document():
    assert chunk_markdown("", max_chars=100) == []
    assert chunk_markdown("   \n\n ", max_chars=100) == []


# ---------------------------------------------------------------------------
# PDF e texto
# ---------------------------------------------------------------------------


def test_pdf_to_markdown_preserves_page_headings():
    pdf = make_pdf("Conteudo da pagina um sobre computacao em nuvem e servidores.")
    markdown = pdf_to_markdown(pdf, title="Apostila")
    assert markdown.startswith("# Apostila\n\n## Página 1\n\n")
    assert "Conteudo da pagina um" in markdown
    chunks = chunk_markdown(markdown, max_chars=500, overlap=50)
    assert len(chunks) == 1 and chunks[0].page == 1
    assert clean_heading(chunks[0].heading, "Apostila") == ""


def test_pdf_scanned_or_corrupted_raises_material_error():
    with pytest.raises(MaterialError, match="escaneado"):
        pdf_to_markdown(make_pdf(""), title="X")
    with pytest.raises(MaterialError):
        pdf_to_markdown(b"%PDF-1.4 nao e pdf", title="X")


def test_plain_to_markdown_and_empty():
    assert plain_to_markdown("  Olá  mundo  ", title="Notas") == "# Notas\n\nOlá  mundo\n"
    with pytest.raises(MaterialError):
        plain_to_markdown("   ", title="Notas")


# ---------------------------------------------------------------------------
# BM25 e citações
# ---------------------------------------------------------------------------


def test_fold_and_tokenize_handle_accents_stopwords_and_fallback():
    assert fold("Configuração de Rede") == "configuracao de rede"
    assert tokenize("Configuração de Rede") == ["configuracao", "rede"]
    assert tokenize("O lambda é um serviço de nuvem") == ["lambda", "servico", "nuvem"]
    # consulta só com stopwords cai para os tokens originais (não fica vazia)
    assert tokenize("O que é isto?") == ["o", "que", "e", "isto"]
    assert tokenize("o que é") == ["o", "que", "e"]
    assert tokenize("") == []


def test_bm25_ranks_relevant_documents_first():
    docs = [
        "O Amazon Lambda executa código sem servidor e escala automaticamente.",
        "Listas são mutáveis; tuplas são imutáveis em Python.",
        "Configuração de rede e Security Groups na AWS.",
    ]
    bm25 = BM25(docs)
    scores = bm25.scores("computação sem servidor")
    assert scores[0] > scores[1] and scores[0] > scores[2]
    assert scores[1] == 0.0
    # acento não atrapalha
    assert bm25.scores("configuracao")[2] > 0
    assert bm25.scores("configuração")[2] == bm25.scores("configuracao")[2]
    assert bm25.scores("palavra inexistente") == [0.0, 0.0, 0.0]
    assert BM25([]).scores("qualquer") == []


def test_format_citation_variants():
    assert format_citation(DocKind.FONTE, "Aula 3", "Instalação", 4) == "Aula 3 › Instalação (p. 4)"
    assert format_citation(DocKind.FONTE, "Aula 3", "", None) == "Aula 3"
    assert format_citation(DocKind.FONTE, "Aula 3", "aula 3", 2) == "Aula 3 (p. 2)"
    assert format_citation(DocKind.NOTA, "Listas vs tuplas", "Tabela") == "Nota: Listas vs tuplas › Tabela"
    assert format_citation(DocKind.NOTA, "Listas vs tuplas") == "Nota: Listas vs tuplas"
