"""Extração e normalização de material de estudo (texto colado, TXT/MD, PDF)."""

from __future__ import annotations

import io
import re
from pathlib import PurePath

from pypdf import PdfReader

SUPPORTED_TEXT_EXTENSIONS = {".txt", ".md", ".markdown"}
SUPPORTED_EXTENSIONS = SUPPORTED_TEXT_EXTENSIONS | {".pdf"}
MIN_PDF_TEXT_CHARS = 50


class MaterialError(Exception):
    """Material inválido, grande demais ou sem texto extraível."""


def normalize_text(text: str) -> str:
    text = (text or "").replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def extract_pdf_pages(data: bytes) -> list[str]:
    """Extrai o texto normalizado de cada página de um PDF (texto vazio é omitido)."""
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
    if sum(len(page) for page in pages) < MIN_PDF_TEXT_CHARS:
        raise MaterialError(
            "o PDF parece ser escaneado (sem camada de texto). OCR não é suportado na V1; "
            "cole o texto ou use um PDF com texto selecionável."
        )
    return pages


def _extract_pdf(data: bytes) -> str:
    return normalize_text("\n\n".join(extract_pdf_pages(data)))


def extract_from_bytes(filename: str, data: bytes, max_upload_mb: int = 15) -> str:
    """Extrai texto de um upload. ``filename`` define o formato pela extensão."""
    if not data:
        raise MaterialError("o arquivo enviado está vazio")
    max_bytes = max_upload_mb * 1024 * 1024
    if len(data) > max_bytes:
        raise MaterialError(f"arquivo maior que o limite de {max_upload_mb} MB")
    extension = PurePath(filename or "").suffix.lower()
    if extension == ".pdf":
        return _extract_pdf(data)
    if extension in SUPPORTED_TEXT_EXTENSIONS:
        text = normalize_text(decode_text(data))
        if not text:
            raise MaterialError("o arquivo enviado não contém texto")
        return text
    if not extension:
        raise MaterialError("envie um arquivo .pdf, .md ou .txt")
    raise MaterialError(f"formato não suportado: {extension}. Use .pdf, .md ou .txt")


def extract_from_text(text: str) -> str:
    normalized = normalize_text(text)
    if not normalized:
        raise MaterialError("cole algum texto ou envie um arquivo")
    return normalized


def truncate_material(text: str, max_chars: int) -> tuple[str, bool]:
    """Usa no máximo ``max_chars`` caracteres; devolve (texto, foi_truncado)."""
    if max_chars <= 0:
        return "", bool(text)
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars].rstrip(), True
