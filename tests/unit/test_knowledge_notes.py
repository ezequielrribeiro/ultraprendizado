from datetime import datetime

import pytest
from pydantic import ValidationError

from ultraprendizado.core.knowledge.notes import (
    NoteFormatError,
    note_filename,
    parse_note_markdown,
    scan_notes,
    serialize_note,
)
from ultraprendizado.core.models import Note, NoteKind

NOW = datetime(2026, 1, 10, 9, 0)


def make_note(**overrides) -> Note:
    data = {
        "id": "nt-0001",
        "title": 'Listas: "mutáveis" & tuplas?',
        "kind": NoteKind.CONCEITO,
        "tags": ["Python", "tipos", "python"],
        "related": ["nt-0002"],
        "sources": ["src-0001"],
        "created_at": NOW,
        "updated_at": NOW,
        "body": "Listas são mutáveis.\n\n---\n\nTuplas são imutáveis.\n",
    }
    data.update(overrides)
    return Note.model_validate(data)


def test_serialize_and_parse_roundtrip_with_tricky_title_and_body():
    note = make_note()
    text = serialize_note(note)
    assert text.startswith('---\nid: "nt-0001"\n')
    assert 'kind: "conceito"' in text
    assert text.rstrip().endswith("Tuplas são imutáveis.")
    parsed = parse_note_markdown(text, filename="nt-0001.md")
    assert parsed.id == note.id
    assert parsed.title == note.title
    assert parsed.kind == NoteKind.CONCEITO
    assert parsed.tags == ["Python", "tipos"]
    assert parsed.related == ["nt-0002"] and parsed.sources == ["src-0001"]
    assert parsed.created_at == NOW and parsed.updated_at == NOW
    assert parsed.body.strip() == note.body.strip()
    assert "---" in parsed.body  # separador dentro do corpo não quebra o frontmatter


def test_parse_manual_note_with_block_list_and_single_quotes():
    text = """---
id: 'nt-0007'
title: 'Teste manual'
kind: resumo
tags:
  - revisão
  - srs
related:
  - nt-0001
created: 2026-01-05T08:00:00
updated: 2026-01-06T08:00:00
---
Corpo escrito à mão.
"""
    note = parse_note_markdown(text, filename="nt-0007-teste.md")
    assert note.id == "nt-0007" and note.title == "Teste manual"
    assert note.kind == NoteKind.RESUMO
    assert note.tags == ["revisão", "srs"]
    assert note.related == ["nt-0001"] and note.sources == []
    assert note.created_at == datetime(2026, 1, 5, 8, 0)
    assert note.body.strip() == "Corpo escrito à mão."


def test_parse_uses_fallback_when_kind_missing():
    text = "---\nid: nt-0001\ntitle: Nota\ncreated: 2026-01-05T08:00:00\nupdated: 2026-01-05T08:00:00\n---\nOi\n"
    note = parse_note_markdown(text)
    assert note.kind == NoteKind.CONCEITO


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("sem frontmatter", "frontmatter ausente"),
        ("---\nid: nt-0001\ntitle: X\n", "sem delimitador final"),
        (
            "---\nid: nt-0001\ntitle: X\nkind: inventado\ncreated: 2026-01-01T00:00:00\nupdated: 2026-01-01T00:00:00\n---\n",
            "kind inválido",
        ),
        ("---\nid: nt-0001\ntitle: X\ncreated: 2026-01-01T00:00:00\n---\n", "updated"),
        ("---\nid: nt-0001\ntitle: X\ncreated: nao-e-data\nupdated: 2026-01-01T00:00:00\n---\n", "data inválida"),
        (
            '---\nid: nt-0001\ntitle: X\ncreated: 2026-01-01T00:00:00\nupdated: 2026-01-01T00:00:00\nrelated: ["src-0001"]\n---\n',
            "related",
        ),
        ("---\nid: nt-0001\nsem dois pontos\n---\n", "linha de frontmatter inválida"),
        ('---\nid: nt-0001\ntitle: "  "\ncreated: 2026-01-01T00:00:00\nupdated: 2026-01-01T00:00:00\n---\n', "title"),
        ("---\ntitle: Sem id\ncreated: 2026-01-01T00:00:00\nupdated: 2026-01-01T00:00:00\n---\n", "id"),
    ],
)
def test_parse_invalid_notes_raise_format_error(text, fragment):
    with pytest.raises(NoteFormatError) as exc_info:
        parse_note_markdown(text, filename="nota.md")
    assert fragment in str(exc_info.value)


def test_note_model_validation():
    with pytest.raises(ValidationError):
        make_note(id="bad-id")
    with pytest.raises(ValidationError):
        make_note(related=["src-0001"])
    with pytest.raises(ValidationError):
        make_note(sources=["nt-0001"])
    with pytest.raises(ValidationError):
        make_note(title="   ")
    note = make_note(title="T" * 300)
    assert len(note.title) == 160 and note.title.endswith("…")


def test_scan_notes_collects_valid_notes_and_reports_errors(tmp_path):
    notes_dir = tmp_path / "caderno"
    notes_dir.mkdir()
    (notes_dir / note_filename("nt-0001", "Primeira nota")).write_text(serialize_note(make_note()), encoding="utf-8")
    (notes_dir / "nt-0002-segunda.md").write_text(
        serialize_note(make_note(id="nt-0002", title="Segunda", related=[], sources=[])), encoding="utf-8"
    )
    (notes_dir / "nt-0002-duplicada.md").write_text(
        serialize_note(make_note(id="nt-0002", title="Duplicada", related=[], sources=[])), encoding="utf-8"
    )
    (notes_dir / "quebrada.md").write_text("sem frontmatter", encoding="utf-8")
    (notes_dir / "ignorar.txt").write_text("não é md", encoding="utf-8")
    notes, errors = scan_notes(notes_dir)
    assert [note.id for note in notes] == ["nt-0001", "nt-0002"]
    assert any("quebrada.md" in error for error in errors)
    assert any("id duplicado nt-0002" in error for error in errors)
    assert scan_notes(tmp_path / "nao-existe") == ([], [])


def test_note_filename_slugifies_accented_titles():
    assert note_filename("nt-0003", "Configuração de Redes: Aula 2!") == "nt-0003-configuracao-de-redes-aula-2.md"
    assert note_filename("nt-0004", "!!!") == "nt-0004-nota.md"
