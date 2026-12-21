import pytest

from ultraprendizado.core.parser import (
    MaterialError,
    extract_from_bytes,
    extract_from_text,
    normalize_text,
    truncate_material,
)


def make_pdf(text: str) -> bytes:
    """Gera um PDF mínimo válido com uma linha de texto (Helvetica)."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode("ascii") + obj + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode("ascii")
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode("ascii")
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    return bytes(out)


def test_normalize_text_collapses_line_endings_and_blank_lines():
    assert normalize_text("\ufefflinha 1  \r\nlinha 2\r\n\r\n\r\n\r\nlinha 3\r") == "linha 1\nlinha 2\n\nlinha 3"


def test_extract_from_text_rejects_blank():
    assert extract_from_text("  olá  ") == "olá"
    with pytest.raises(MaterialError):
        extract_from_text("   \n\n ")


def test_extract_from_bytes_txt_and_markdown_with_encodings():
    assert extract_from_bytes("notas.md", "# Título\n\nConteúdo ç".encode()) == "# Título\n\nConteúdo ç"
    assert extract_from_bytes("notas.txt", "Ação cp1252".encode("cp1252")) == "Ação cp1252"
    assert extract_from_bytes("notas.txt", "\ufeffBOM".encode()) == "BOM"


def test_extract_from_bytes_validations():
    with pytest.raises(MaterialError, match="vazio"):
        extract_from_bytes("a.txt", b"")
    with pytest.raises(MaterialError, match="limite"):
        extract_from_bytes("a.txt", b"x" * 2048, max_upload_mb=0)
    with pytest.raises(MaterialError, match="formato não suportado"):
        extract_from_bytes("a.docx", b"conteudo")
    with pytest.raises(MaterialError, match="\\.pdf, \\.md ou \\.txt"):
        extract_from_bytes("arquivo", b"conteudo")


def test_extract_from_pdf_with_text_layer():
    pdf = make_pdf("Aprendizado ativo exige recuperacao pratica e revisao espacada constante.")
    text = extract_from_bytes("material.pdf", pdf)
    assert "Aprendizado ativo" in text and "revisao espacada" in text


def test_extract_from_scanned_like_pdf_raises_clear_error():
    pdf = make_pdf("")
    with pytest.raises(MaterialError, match="escaneado"):
        extract_from_bytes("escaneado.pdf", pdf)


def test_extract_from_corrupted_pdf_raises_material_error():
    with pytest.raises(MaterialError):
        extract_from_bytes("ruim.pdf", b"%PDF-1.4 isto nao e um pdf de verdade")


def test_truncate_material_reports_flag():
    assert truncate_material("abc", 10) == ("abc", False)
    assert truncate_material("abc", 3) == ("abc", False)
    assert truncate_material("abcdef", 4) == ("abcd", True)
    assert truncate_material("abc", 0) == ("", True)
