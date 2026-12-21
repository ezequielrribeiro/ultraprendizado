"""Chunkers determinísticos de Markdown e PDF, inspirados no ``/rag`` do Auto-Mate.

- Markdown: seções por headings H1–H3; seções longas são divididas com
  sobreposição. Headings ``Página N`` (gerados a partir de PDFs) viram o
  metadado ``page`` do chunk.
- PDF: extração por página pelo pypdf, gerando Markdown com ``## Página N``.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass

from pypdf import PdfReader

from ..parser import MaterialError, normalize_text

_HEADER_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
_PAGE_HEADING_RE = re.compile(r"^Página\s+(\d+)$", re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+|\n+")
_MIN_PDF_TEXT_CHARS = 50


@dataclass
class TextChunk:
    text: str
    heading: str = ""
    page: int | None = None


# ---------------------------------------------------------------------------
# Split com sobreposição
# ---------------------------------------------------------------------------


def _split_long_unit(text: str, max_chars: int) -> list[str]:
    """Quebra uma unidade (parágrafo/frase) maior que ``max_chars`` em unidades menores.

    Palavras normais viram unidades individuais (o empacotamento com overlap é
    feito por ``split_text``); palavras maiores que o limite são fatiadas.
    """
    pieces: list[str] = []
    for word in text.split():
        if len(word) <= max_chars:
            pieces.append(word)
        else:
            pieces.extend(word[start : start + max_chars] for start in range(0, len(word), max_chars))
    return pieces


def _overlap_tail(text: str, overlap: int) -> str:
    """Sufixo do chunk anterior (até ``overlap`` chars) começando em palavra inteira."""
    if overlap <= 0 or not text:
        return ""
    tail = text[-overlap:]
    space = tail.find(" ")
    if space == -1:
        # sem espaço no recorte: não há como alinhar a uma palavra inteira
        return "" if len(text) > overlap else tail.strip()
    return tail[space + 1 :].strip()


def _limit_tail(tail: str, limit: int) -> str:
    """Limita o tamanho do overlap sem cortar palavras no meio."""
    if limit <= 0 or not tail:
        return ""
    if len(tail) <= limit:
        return tail
    cut = tail[:limit]
    space = cut.rfind(" ")
    return cut[:space].strip() if space != -1 else ""


def split_text(text: str, *, max_chars: int = 800, overlap: int = 120) -> list[str]:
    """Divide texto preservando parágrafos/frases, com sobreposição entre chunks."""
    max_chars = max(80, int(max_chars))
    overlap = max(0, min(int(overlap), max_chars // 2))
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    units: list[str] = []
    for paragraph in re.split(r"\n{2,}", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if len(paragraph) <= max_chars:
            units.append(paragraph)
            continue
        for sentence in _SENTENCE_SPLIT_RE.split(paragraph):
            sentence = sentence.strip()
            if not sentence:
                continue
            if len(sentence) <= max_chars:
                units.append(sentence)
            else:
                units.extend(_split_long_unit(sentence, max_chars))

    chunks: list[str] = []
    current = ""
    for unit in units:
        if not current:
            current = unit
            continue
        candidate = f"{current} {unit}"
        if len(candidate) <= max_chars:
            current = candidate
            continue
        chunks.append(current)
        tail = _overlap_tail(current, overlap)
        tail = _limit_tail(tail, max_chars - len(unit) - 1)
        current = f"{tail} {unit}".strip() if tail else unit
    if current:
        chunks.append(current)
    return chunks


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------


def _clean_heading_path(titles: list[str], page: int | None) -> str:
    parts = [title for title in titles if not _PAGE_HEADING_RE.match(title)]
    return " › ".join(parts)


def chunk_markdown(markdown: str, *, max_chars: int = 800, overlap: int = 120) -> list[TextChunk]:
    """Chunks de um documento Markdown por seções H1–H3 (com metadados de heading/página)."""
    text = (markdown or "").replace("\r\n", "\n").replace("\r", "\n")
    sections: list[tuple[list[str], int | None, str]] = []
    active: list[tuple[int, str]] = []
    buffer: list[str] = []

    def flush() -> None:
        content = "\n".join(buffer).strip()
        buffer.clear()
        if not content:
            return
        titles = [title for _level, title in active]
        page: int | None = None
        for title in reversed(titles):
            match = _PAGE_HEADING_RE.match(title)
            if match:
                page = int(match.group(1))
                break
        sections.append((titles, page, content))

    for line in text.split("\n"):
        match = _HEADER_RE.match(line)
        if match:
            flush()
            level = len(match.group(1))
            title = match.group(2).strip()
            active = [(lvl, old) for lvl, old in active if lvl < level]
            active.append((level, title))
        else:
            buffer.append(line)
    flush()

    chunks: list[TextChunk] = []
    for titles, page, content in sections:
        heading = _clean_heading_path(titles, page)
        for piece in split_text(content, max_chars=max_chars, overlap=overlap):
            chunks.append(TextChunk(text=piece, heading=heading, page=page))
    return chunks


# ---------------------------------------------------------------------------
# PDF e texto simples
# ---------------------------------------------------------------------------


def extract_pdf_pages(data: bytes) -> list[str]:
    """Extrai o texto de cada página de um PDF (texto vazio é omitido)."""
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:  # pypdf levanta exceções variadas
        raise MaterialError("não foi possível ler o PDF enviado; o arquivo pode estar corrompido ou protegido") from exc
    if getattr(reader, "is_encrypted", False):
        try:
            unlocked = reader.decrypt("")
        except Exception as exc:
            raise MaterialError("o PDF enviado está protegido por senha") from exc
        if not unlocked:
            raise MaterialError("o PDF enviado está protegido por senha")
    pages: list[str] = []
    try:
        for page in reader.pages:
            pages.append(normalize_text(page.extract_text() or ""))
    except Exception as exc:
        raise MaterialError("falha ao extrair texto do PDF enviado") from exc
    if sum(len(page) for page in pages) < _MIN_PDF_TEXT_CHARS:
        raise MaterialError(
            "o PDF parece ser escaneado (sem camada de texto). OCR não é suportado; "
            "cole o texto ou use um PDF com texto selecionável."
        )
    return pages


def pdf_to_markdown(data: bytes, *, title: str) -> str:
    """Converte um PDF em Markdown com headings ``## Página N`` para citar páginas."""
    pages = extract_pdf_pages(data)
    heading = (title or "Documento").strip() or "Documento"
    parts = [f"# {heading}"]
    for number, page_text in enumerate(pages, start=1):
        if page_text:
            parts.append(f"## Página {number}\n\n{page_text}")
    return "\n\n".join(parts) + "\n"


def plain_to_markdown(text: str, *, title: str) -> str:
    normalized = normalize_text(text)
    if not normalized:
        raise MaterialError("o conteúdo está vazio")
    heading = (title or "Documento").strip() or "Documento"
    return f"# {heading}\n\n{normalized}\n"
