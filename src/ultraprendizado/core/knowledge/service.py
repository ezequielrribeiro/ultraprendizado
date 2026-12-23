"""Serviço da Base de Conhecimento: fontes, caderno, índice, busca, contexto e consultas."""

from __future__ import annotations

import logging
import re
import shutil
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import ValidationError

from ..models import (
    AnswerDraft,
    Chunk,
    ConsultaRecord,
    DocIndexInfo,
    DocKind,
    FontesFile,
    IndexManifest,
    Note,
    NoteKind,
    SourceKind,
    SourceMeta,
)
from ..parser import MaterialError, normalize_text
from ..storage import (
    DataCorruptionError,
    InvalidIdentifierError,
    NotFoundError,
    Storage,
    append_jsonl,
    atomic_write_text,
    ensure_within,
)
from ..study import default_now
from .chunking import pdf_to_markdown, plain_to_markdown
from .embeddings import EmbeddingError, EmbeddingProvider, normalize_rows
from .index import (
    KnowledgeDoc,
    KnowledgeIndexError,
    SearchHit,
    SearchResult,
    chunk_document,
    content_hash,
    embedding_text,
    load_index,
    search_index,
    write_index,
)
from .notes import NOTE_FILE_RE, NoteFormatError, note_filename, parse_note_markdown, scan_notes, serialize_note
from .transcripts import convert_transcript

logger = logging.getLogger(__name__)

_TEXT_EXTENSIONS = {".md", ".markdown", ".txt"}
_TRANSCRIPT_EXTENSIONS = {".srt", ".vtt"}
_ORIGINAL_EXTENSIONS = {".srt", ".vtt", ".pdf", ".md", ".txt"}


# ---------------------------------------------------------------------------
# Exceções e resultados
# ---------------------------------------------------------------------------


class KnowledgeError(Exception):
    """Regra de negócio violada em operações da base de conhecimento."""


@dataclass
class ReindexReport:
    course_id: str
    built_at: datetime
    full: bool
    docs_indexed: int
    docs_reused: int
    docs_removed: int
    chunks: int
    embedded_chunks: int
    mode_used: str
    warning: str | None = None
    duration_seconds: float = 0.0
    warnings: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        text = (
            f"{self.docs_indexed} documento(s) indexado(s), {self.docs_reused} reaproveitado(s), "
            f"{self.docs_removed} removido(s), {self.chunks} chunk(s) · modo {self.mode_used}"
        )
        if self.embedded_chunks:
            text += f" · {self.embedded_chunks} chunk(s) com embeddings"
        return text

    @property
    def all_warnings(self) -> list[str]:
        items = list(self.warnings)
        if self.warning:
            items.insert(0, self.warning)
        return items


@dataclass
class SourceOperationResult:
    meta: SourceMeta
    report: ReindexReport | None = None


@dataclass
class NoteOperationResult:
    note: Note
    report: ReindexReport | None = None


@dataclass
class KnowledgeContext:
    text: str = ""
    refs: list[dict[str, Any]] = field(default_factory=list)
    hits: list[SearchHit] = field(default_factory=list)
    mode_used: str = "lexical"
    warning: str | None = None
    query: str = ""

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()

    def refs_line(self) -> str:
        return "; ".join(f"[{item['ref']}] {item['citation']}" for item in self.refs)


@dataclass
class KnowledgeStatus:
    course_id: str
    has_index: bool
    built_at: datetime | None
    chunks: int
    indexed_docs: int
    sources_count: int
    notes_count: int
    embedding_model: str | None
    configured_model: str | None
    hybrid_ready: bool
    needs_full_reindex: bool
    outdated: bool
    stale_docs: list[str]
    unindexed_docs: list[str]
    removed_docs: list[str]
    index_error: str | None
    warnings: list[str]

    @property
    def mode_label(self) -> str:
        if self.index_error:
            return "índice inválido"
        if self.chunks == 0:
            return "vazio"
        return "híbrido (BM25 + embeddings)" if self.hybrid_ready else "lexical (BM25)"


@dataclass
class KnowledgeVerifyReport:
    course_id: str
    issues: list[str]

    @property
    def ok(self) -> bool:
        return not self.issues


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _validation_message(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors()[:4]:
        loc = ".".join(str(p) for p in err.get("loc", ())) or "campo"
        message = str(err.get("msg", "valor inválido")).removeprefix("Value error, ")
        parts.append(f"{loc}: {message}")
    return "; ".join(parts)


def _source_sort_key(source: SourceMeta) -> tuple:
    return (source.section is None, (source.section or "").casefold(), source.order, source.id)


class KnowledgeService:
    def __init__(
        self,
        storage: Storage,
        *,
        embedder: EmbeddingProvider | None = None,
        now_fn: Callable[[], datetime] | None = None,
        chunk_size: int = 800,
        chunk_overlap: int = 120,
        top_k: int = 6,
        max_context_chars: int = 6000,
        max_upload_mb: int = 15,
        auto_reindex: bool = True,
    ):
        self.storage = storage
        self.embedder = embedder
        self._now_fn = now_fn or default_now
        self.chunk_size = max(80, int(chunk_size))
        self.chunk_overlap = max(0, min(int(chunk_overlap), self.chunk_size // 2))
        self.top_k = max(1, int(top_k))
        self.max_context_chars = max(500, int(max_context_chars))
        self.max_upload_mb = max(1, int(max_upload_mb))
        self.auto_reindex = auto_reindex

    def now(self) -> datetime:
        return self._now_fn()

    # -- caminhos -----------------------------------------------------------

    def _kbase(self, course_id: str, *, create: bool = False) -> Path:
        base = ensure_within(self.storage.course_dir(course_id) / "conhecimento", self.storage.course_dir(course_id))
        if create:
            base.mkdir(parents=True, exist_ok=True)
        return base

    def _fontes_dir(self, course_id: str, *, create: bool = False) -> Path:
        path = ensure_within(self._kbase(course_id, create=create) / "fontes", self.storage.course_dir(course_id))
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def _caderno_dir(self, course_id: str, *, create: bool = False) -> Path:
        path = ensure_within(self._kbase(course_id, create=create) / "caderno", self.storage.course_dir(course_id))
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def _index_dir(self, course_id: str, *, create: bool = False) -> Path:
        path = ensure_within(self._kbase(course_id, create=create) / "indice", self.storage.course_dir(course_id))
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def _source_dir(self, course_id: str, source_id: str) -> Path:
        return ensure_within(self._fontes_dir(course_id) / source_id, self.storage.course_dir(course_id))

    def _consultas_path(self, course_id: str, *, create: bool = False) -> Path:
        base = self._kbase(course_id, create=create)
        return ensure_within(base / "consultas.jsonl", self.storage.course_dir(course_id))

    def _fontes_file_path(self, course_id: str) -> Path:
        return ensure_within(self._kbase(course_id) / "fontes.json", self.storage.course_dir(course_id))

    # -- fontes: leitura/escrita -------------------------------------------

    def _read_fontes(self, course_id: str) -> FontesFile:
        path = self._fontes_file_path(course_id)
        if not path.exists():
            return FontesFile()
        try:
            return FontesFile.model_validate_json(path.read_text(encoding="utf-8"))
        except (ValueError, ValidationError, OSError) as exc:
            raise DataCorruptionError(f"fontes.json inválido em cursos/{course_id}/conhecimento: {exc}") from exc

    def _write_fontes(self, course_id: str, fontes: FontesFile) -> None:
        self._kbase(course_id, create=True)
        from ..storage import atomic_write_json

        atomic_write_json(self._fontes_file_path(course_id), fontes.model_dump(mode="json"))

    def _source_index(self, fontes: FontesFile, source_id: str) -> int:
        for index, source in enumerate(fontes.fontes):
            if source.id == source_id:
                return index
        raise NotFoundError(f"fonte não encontrada: {source_id}")

    def list_sources(self, course_id: str) -> list[SourceMeta]:
        self.storage.course_dir(course_id)
        with self.storage.lock(course_id):
            fontes = self._read_fontes(course_id)
        return sorted(fontes.fontes, key=_source_sort_key)

    def grouped_sources(self, course_id: str) -> list[tuple[str, list[SourceMeta]]]:
        groups: list[tuple[str, list[SourceMeta]]] = []
        for source in self.list_sources(course_id):
            label = source.section or "Sem seção"
            if groups and groups[-1][0] == label:
                groups[-1][1].append(source)
            else:
                groups.append((label, [source]))
        return groups

    def get_source(self, course_id: str, source_id: str) -> SourceMeta:
        if not re.fullmatch(r"src-\d{4,}", source_id or ""):
            raise InvalidIdentifierError(f"id de fonte inválido: {source_id!r}")
        with self.storage.lock(course_id):
            fontes = self._read_fontes(course_id)
            return fontes.fontes[self._source_index(fontes, source_id)]

    def read_source_content(self, course_id: str, source_id: str) -> str:
        self.get_source(course_id, source_id)
        path = self._source_dir(course_id, source_id) / "conteudo.md"
        if not path.exists():
            raise NotFoundError(f"conteúdo da fonte ausente: {source_id}")
        return path.read_text(encoding="utf-8")

    def source_original_path(self, course_id: str, source_id: str) -> Path | None:
        self.get_source(course_id, source_id)
        directory = self._source_dir(course_id, source_id)
        if not directory.exists():
            return None
        for path in sorted(directory.glob("original.*")):
            if path.is_file():
                return path
        return None

    # -- fontes: conversão e operações ------------------------------------

    def _convert_upload(self, data: bytes, filename: str, title: str) -> tuple[SourceKind, str]:
        if not data:
            raise MaterialError("o arquivo enviado está vazio")
        if len(data) > self.max_upload_mb * 1024 * 1024:
            raise MaterialError(f"arquivo maior que o limite de {self.max_upload_mb} MB")
        extension = Path(filename or "").suffix.lower()
        if extension in _TRANSCRIPT_EXTENSIONS:
            return SourceKind.TRANSCRICAO, convert_transcript(_decode_text(data), title=title)
        if extension == ".pdf":
            return SourceKind.PDF, pdf_to_markdown(data, title=title)
        if extension in (".md", ".markdown"):
            markdown = normalize_text(_decode_text(data))
            if not markdown:
                raise MaterialError("o arquivo Markdown está vazio")
            return SourceKind.MARKDOWN, markdown + "\n"
        if extension == ".txt":
            return SourceKind.TEXTO, plain_to_markdown(_decode_text(data), title=title)
        shown = extension or "sem extensão"
        raise MaterialError(f"formato não suportado: {shown}. Envie .srt, .vtt, .pdf, .md ou .txt (ou cole o texto)")

    def add_source(
        self,
        course_id: str,
        *,
        title: str = "",
        filename: str | None = None,
        data: bytes | None = None,
        text: str | None = None,
        section: str | None = None,
        module_id: str | None = None,
        order: int | None = None,
        video_url: str | None = None,
        tags: list[str] | None = None,
        auto_reindex: bool | None = None,
    ) -> SourceOperationResult:
        reindex_now = self.auto_reindex if auto_reindex is None else auto_reindex
        with self.storage.lock(course_id):
            roadmap = self.storage.load_roadmap(course_id)
            if module_id and roadmap.module_meta(module_id) is None:
                raise KnowledgeError(f"módulo não encontrado no curso: {module_id}")
            fontes = self._read_fontes(course_id)
            next_number = max((int(source.id.split("-")[1]) for source in fontes.fontes), default=0) + 1
            fontes_dir = self._fontes_dir(course_id)
            while (fontes_dir / f"src-{next_number:04d}").exists():
                next_number += 1
            source_id = f"src-{next_number:04d}"
            title = " ".join((title or "").split())[:160]
            if not title:
                if filename:
                    title = Path(filename).stem.replace("_", " ").replace("-", " ").strip()[:160]
                if not title:
                    title = f"Anotação {next_number:02d}" if text is not None else f"Fonte {next_number:02d}"

            if data is not None:
                if not filename:
                    raise MaterialError("envie o arquivo com nome/extensão")
                kind, markdown = self._convert_upload(data, filename, title)
            elif text is not None:
                if not normalize_text(text):
                    raise MaterialError("cole algum texto antes de adicionar")
                kind = SourceKind.TEXTO
                markdown = plain_to_markdown(text, title=title)
            else:
                raise MaterialError("envie um arquivo ou cole um texto")

            if order is None:
                order = max((source.order for source in fontes.fontes), default=0) + 1
            now = self.now()
            try:
                meta = SourceMeta(
                    id=source_id,
                    course_id=course_id,
                    title=title,
                    kind=kind,
                    filename_original=filename,
                    section=section,
                    module_id=module_id or None,
                    order=int(order),
                    video_url=video_url or None,
                    tags=list(tags or []),
                    char_count=len(markdown),
                    hash=content_hash(markdown, title, module_id or "", section or ""),
                    created_at=now,
                    updated_at=now,
                )
            except ValidationError as exc:
                raise KnowledgeError(_validation_message(exc)) from exc

            self._kbase(course_id, create=True)
            directory = self._source_dir(course_id, source_id)
            try:
                directory.mkdir(parents=True, exist_ok=False)
                atomic_write_text(directory / "conteudo.md", markdown)
                if data is not None and filename:
                    extension = Path(filename).suffix.lower()
                    if extension in _ORIGINAL_EXTENSIONS:
                        (directory / f"original{extension}").write_bytes(data)
                fontes.fontes.append(meta)
                self._write_fontes(course_id, fontes)
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise
            report = self.reindex(course_id) if reindex_now else None
            return SourceOperationResult(meta=meta, report=report)

    def update_source(
        self,
        course_id: str,
        source_id: str,
        *,
        title: str,
        section: str | None = None,
        module_id: str | None = None,
        order: int = 0,
        video_url: str | None = None,
        tags: list[str] | None = None,
    ) -> SourceOperationResult:
        if not re.fullmatch(r"src-\d{4,}", source_id or ""):
            raise InvalidIdentifierError(f"id de fonte inválido: {source_id!r}")
        with self.storage.lock(course_id):
            roadmap = self.storage.load_roadmap(course_id)
            if module_id and roadmap.module_meta(module_id) is None:
                raise KnowledgeError(f"módulo não encontrado no curso: {module_id}")
            fontes = self._read_fontes(course_id)
            index = self._source_index(fontes, source_id)
            existing = fontes.fontes[index]
            data = existing.model_dump()
            data.update(
                {
                    "title": title,
                    "section": section,
                    "module_id": module_id or None,
                    "order": int(order),
                    "video_url": video_url or None,
                    "tags": list(tags or []),
                    "updated_at": self.now(),
                }
            )
            try:
                updated = SourceMeta.model_validate(data)
            except ValidationError as exc:
                raise KnowledgeError(_validation_message(exc)) from exc
            content_path = self._source_dir(course_id, source_id) / "conteudo.md"
            markdown = content_path.read_text(encoding="utf-8") if content_path.exists() else ""
            updated = updated.model_copy(
                update={"hash": content_hash(markdown, updated.title, updated.module_id or "", updated.section or "")}
            )
            fontes.fontes[index] = updated
            self._write_fontes(course_id, fontes)
            report = self.reindex(course_id) if self.auto_reindex else None
            return SourceOperationResult(meta=updated, report=report)

    def delete_source(self, course_id: str, source_id: str) -> ReindexReport | None:
        if not re.fullmatch(r"src-\d{4,}", source_id or ""):
            raise InvalidIdentifierError(f"id de fonte inválido: {source_id!r}")
        with self.storage.lock(course_id):
            self.storage.load_roadmap(course_id)
            fontes = self._read_fontes(course_id)
            index = self._source_index(fontes, source_id)
            directory = self._source_dir(course_id, source_id)
            if directory.exists():
                try:
                    shutil.rmtree(directory)
                except OSError as exc:
                    raise KnowledgeError(f"não foi possível remover os arquivos da fonte {source_id}: {exc}") from exc
            del fontes.fontes[index]
            self._write_fontes(course_id, fontes)
            return self.reindex(course_id) if self.auto_reindex else None

    # -- caderno de notas ---------------------------------------------------

    def list_notes(self, course_id: str) -> tuple[list[Note], list[str]]:
        self.storage.course_dir(course_id)
        return scan_notes(self._caderno_dir(course_id))

    def _note_path(self, course_id: str, note_id: str) -> Path:
        if not re.fullmatch(r"nt-\d{4,}", note_id or ""):
            raise InvalidIdentifierError(f"id de nota inválido: {note_id!r}")
        directory = self._caderno_dir(course_id)
        if directory.exists():
            matches = sorted(
                path
                for path in directory.glob("*.md")
                if (match := NOTE_FILE_RE.match(path.name)) and match.group(1).lower() == note_id
            )
            if matches:
                return matches[0]
        raise NotFoundError(f"nota não encontrada: {note_id}")

    def get_note(self, course_id: str, note_id: str) -> Note:
        path = self._note_path(course_id, note_id)
        try:
            return parse_note_markdown(path.read_text(encoding="utf-8"), filename=path.name)
        except NoteFormatError as exc:
            raise KnowledgeError(str(exc)) from exc

    def _next_note_id(self, course_id: str) -> str:
        directory = self._caderno_dir(course_id)
        highest = 0
        if directory.exists():
            for path in directory.glob("*.md"):
                match = NOTE_FILE_RE.match(path.name)
                if match:
                    highest = max(highest, int(match.group(1).split("-")[1]))
        return f"nt-{highest + 1:04d}"

    def _validate_note_relations(
        self, course_id: str, note_id: str | None, related: list[str], sources: list[str]
    ) -> None:
        notes, _errors = self.list_notes(course_id)
        note_ids = {note.id for note in notes if note.id != note_id}
        for rel in related:
            if rel not in note_ids:
                raise KnowledgeError(f"nota relacionada não encontrada: {rel}")
        fontes = self._read_fontes(course_id)
        source_ids = {source.id for source in fontes.fontes}
        for source in sources:
            if source not in source_ids:
                raise KnowledgeError(f"fonte relacionada não encontrada: {source}")

    def create_note(
        self,
        course_id: str,
        *,
        title: str,
        kind: str | NoteKind = NoteKind.CONCEITO,
        tags: list[str] | None = None,
        related: list[str] | None = None,
        sources: list[str] | None = None,
        body: str = "",
    ) -> NoteOperationResult:
        with self.storage.lock(course_id):
            self.storage.load_roadmap(course_id)
            related = [item for item in (related or []) if item]
            sources = [item for item in (sources or []) if item]
            self._validate_note_relations(course_id, None, related, sources)
            try:
                note_kind = kind if isinstance(kind, NoteKind) else NoteKind(kind)
            except ValueError as exc:
                raise KnowledgeError(f"tipo de nota inválido: {kind!r}") from exc
            now = self.now()
            try:
                note = Note(
                    id=self._next_note_id(course_id),
                    title=title,
                    kind=note_kind,
                    tags=list(tags or []),
                    related=related,
                    sources=sources,
                    created_at=now,
                    updated_at=now,
                    body=body,
                )
            except ValidationError as exc:
                raise KnowledgeError(_validation_message(exc)) from exc
            directory = self._caderno_dir(course_id, create=True)
            path = ensure_within(directory / note_filename(note.id, note.title), directory)
            atomic_write_text(path, serialize_note(note))
            report = self.reindex(course_id) if self.auto_reindex else None
            return NoteOperationResult(note=note, report=report)

    def update_note(
        self,
        course_id: str,
        note_id: str,
        *,
        title: str,
        kind: str | NoteKind = NoteKind.CONCEITO,
        tags: list[str] | None = None,
        related: list[str] | None = None,
        sources: list[str] | None = None,
        body: str = "",
    ) -> NoteOperationResult:
        with self.storage.lock(course_id):
            self.storage.load_roadmap(course_id)
            path = self._note_path(course_id, note_id)
            existing = self.get_note(course_id, note_id)
            related = [item for item in (related or []) if item and item != note_id]
            sources = [item for item in (sources or []) if item]
            self._validate_note_relations(course_id, note_id, related, sources)
            try:
                note_kind = kind if isinstance(kind, NoteKind) else NoteKind(kind)
            except ValueError as exc:
                raise KnowledgeError(f"tipo de nota inválido: {kind!r}") from exc
            data = existing.model_dump()
            data.update(
                {
                    "title": title,
                    "kind": note_kind,
                    "tags": list(tags or []),
                    "related": related,
                    "sources": sources,
                    "updated_at": self.now(),
                    "body": body,
                }
            )
            try:
                updated = Note.model_validate(data)
            except ValidationError as exc:
                raise KnowledgeError(_validation_message(exc)) from exc
            atomic_write_text(path, serialize_note(updated))
            report = self.reindex(course_id) if self.auto_reindex else None
            return NoteOperationResult(note=updated, report=report)

    def delete_note(self, course_id: str, note_id: str) -> ReindexReport | None:
        with self.storage.lock(course_id):
            self.storage.load_roadmap(course_id)
            path = self._note_path(course_id, note_id)
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return self.reindex(course_id) if self.auto_reindex else None

    # -- coleta de documentos ----------------------------------------------

    def _collect_documents(
        self, course_id: str, fontes: FontesFile | None = None
    ) -> tuple[list[KnowledgeDoc], list[str], FontesFile, list[Note], list[str]]:
        fontes = fontes if fontes is not None else self._read_fontes(course_id)
        docs: list[KnowledgeDoc] = []
        warnings: list[str] = []
        for source in sorted(fontes.fontes, key=_source_sort_key):
            path = self._source_dir(course_id, source.id) / "conteudo.md"
            if not path.exists():
                warnings.append(f"fonte {source.id} ({source.title}): conteúdo ausente (conteudo.md)")
                continue
            try:
                markdown = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                warnings.append(f"fonte {source.id} ({source.title}): não foi possível ler o conteúdo ({exc})")
                continue
            digest = content_hash(markdown, source.title, source.module_id or "", source.section or "")
            docs.append(
                KnowledgeDoc(
                    doc_id=source.id,
                    doc_kind=DocKind.FONTE,
                    title=source.title,
                    markdown=markdown,
                    module_id=source.module_id,
                    section=source.section,
                    hash=digest,
                )
            )
        notes, note_errors = scan_notes(self._caderno_dir(course_id))
        for note in notes:
            docs.append(
                KnowledgeDoc(
                    doc_id=note.id,
                    doc_kind=DocKind.NOTA,
                    title=note.title,
                    markdown=note.body,
                    hash=content_hash(note.body, note.title),
                )
            )
        return docs, warnings, fontes, notes, note_errors

    # -- indexação ----------------------------------------------------------

    def reindex(self, course_id: str, *, full: bool = False, now: datetime | None = None) -> ReindexReport:
        started = time.perf_counter()
        now = now or self.now()
        with self.storage.lock(course_id):
            self.storage.load_roadmap(course_id)
            docs, warnings, _fontes, _notes, note_errors = self._collect_documents(course_id)
            warnings.extend(note_errors)
            index_dir = self._index_dir(course_id, create=True)
            try:
                old_chunks, old_manifest, old_vectors = load_index(index_dir)
            except KnowledgeIndexError as exc:
                warnings.append(f"índice anterior inválido ({exc}); reconstruindo tudo")
                old_chunks, old_manifest, old_vectors = [], None, None
                full = True

            old_by_doc: dict[str, tuple[list[Chunk], list[int]]] = {}
            for position, chunk in enumerate(old_chunks):
                entry = old_by_doc.setdefault(chunk.doc_id, ([], []))
                entry[0].append(chunk)
                entry[1].append(position)

            embedder = self.embedder
            reuse_vectors = bool(
                not full
                and embedder is not None
                and old_manifest is not None
                and old_vectors is not None
                and old_manifest.embedding_model == embedder.model_name
                and old_vectors.ndim == 2
                and old_vectors.shape[0] == len(old_chunks)
                and (old_manifest.embedding_dim is None or old_manifest.embedding_dim == old_vectors.shape[1])
            )

            new_chunks: list[Chunk] = []
            reused_vector_rows: dict[int, int] = {}
            doc_info: dict[str, DocIndexInfo] = {}
            docs_indexed = 0
            docs_reused = 0
            for doc in docs:
                old_info = old_manifest.docs.get(doc.doc_id) if old_manifest else None
                if not full and old_info is not None and old_info.hash == doc.hash and doc.doc_id in old_by_doc:
                    chunks = old_by_doc[doc.doc_id][0]
                    old_positions = old_by_doc[doc.doc_id][1]
                    docs_reused += 1
                    indexed_at = old_info.indexed_at
                    if reuse_vectors:
                        base_position = len(new_chunks)
                        for offset, old_position in enumerate(old_positions):
                            reused_vector_rows[base_position + offset] = old_position
                else:
                    chunks = chunk_document(doc, max_chars=self.chunk_size, overlap=self.chunk_overlap)
                    docs_indexed += 1
                    indexed_at = now
                new_chunks.extend(chunks)
                doc_info[doc.doc_id] = DocIndexInfo(
                    hash=doc.hash,
                    doc_kind=doc.doc_kind,
                    title=doc.title,
                    chunk_count=len(chunks),
                    indexed_at=indexed_at,
                )

            old_ids = set(old_manifest.docs) if old_manifest else set()
            removed_docs = len(old_ids - set(doc_info))

            matrix: np.ndarray | None = None
            embedded_count = 0
            mode_used = "lexical"
            warning: str | None = None
            embedding_model: str | None = None
            embedding_dim: int | None = None
            if embedder is not None and new_chunks:
                try:
                    if reuse_vectors and old_vectors is not None:
                        dim = int(old_vectors.shape[1])
                        matrix = np.zeros((len(new_chunks), dim), dtype=np.float32)
                        for new_position, old_position in reused_vector_rows.items():
                            matrix[new_position] = old_vectors[old_position]
                        to_encode = [
                            position for position in range(len(new_chunks)) if position not in reused_vector_rows
                        ]
                        if to_encode:
                            encoded = np.asarray(
                                embedder.encode([embedding_text(new_chunks[position]) for position in to_encode]),
                                dtype=np.float32,
                            )
                            if encoded.ndim != 2 or encoded.shape[0] != len(to_encode) or encoded.shape[1] != dim:
                                raise EmbeddingError(
                                    f"dimensão inesperada dos embeddings ({encoded.shape}); esperado (*, {dim}). Reindexe tudo"
                                )
                            matrix[to_encode] = encoded
                        embedded_count = len(to_encode)
                    else:
                        encoded = np.asarray(
                            embedder.encode([embedding_text(chunk) for chunk in new_chunks]), dtype=np.float32
                        )
                        if encoded.ndim != 2 or encoded.shape[0] != len(new_chunks):
                            raise EmbeddingError("resposta inválida do provedor de embeddings")
                        matrix = encoded
                        embedded_count = len(new_chunks)
                    matrix = normalize_rows(matrix)
                    embedding_model = embedder.model_name
                    embedding_dim = int(matrix.shape[1])
                    mode_used = "hibrido"
                except EmbeddingError as exc:
                    warning = str(exc)
                    matrix = None
                    embedded_count = 0
                    mode_used = "lexical"
                    embedding_model = None
                    embedding_dim = None

            manifest = IndexManifest(
                course_id=course_id,
                built_at=now,
                embedding_model=embedding_model,
                embedding_dim=embedding_dim,
                docs=doc_info,
                total_chunks=len(new_chunks),
            )
            write_index(index_dir, new_chunks, manifest, matrix)
            return ReindexReport(
                course_id=course_id,
                built_at=now,
                full=full,
                docs_indexed=docs_indexed,
                docs_reused=docs_reused,
                docs_removed=removed_docs,
                chunks=len(new_chunks),
                embedded_chunks=embedded_count,
                mode_used=mode_used,
                warning=warning,
                duration_seconds=round(time.perf_counter() - started, 3),
                warnings=warnings,
            )

    # -- status / verificação ----------------------------------------------

    def index_status(self, course_id: str) -> KnowledgeStatus:
        with self.storage.lock(course_id):
            self.storage.load_roadmap(course_id)
            fontes = self._read_fontes(course_id)
            docs, source_warnings, _fontes, notes, note_errors = self._collect_documents(course_id, fontes)
            index_dir = self._index_dir(course_id)
            chunks: list[Chunk] = []
            manifest: IndexManifest | None = None
            vectors: np.ndarray | None = None
            index_error: str | None = None
            try:
                chunks, manifest, vectors = load_index(index_dir)
            except KnowledgeIndexError as exc:
                index_error = str(exc)

            disk_hashes = {doc.doc_id: doc.hash for doc in docs}
            if manifest is None:
                stale: list[str] = []
                unindexed = sorted(disk_hashes)
                removed: list[str] = []
            else:
                indexed = manifest.docs
                stale = sorted(
                    doc_id
                    for doc_id, digest in disk_hashes.items()
                    if doc_id in indexed and indexed[doc_id].hash != digest
                )
                unindexed = sorted(doc_id for doc_id in disk_hashes if doc_id not in indexed)
                removed = sorted(doc_id for doc_id in indexed if doc_id not in disk_hashes)

            warnings = source_warnings + note_errors
            embedder = self.embedder
            configured_model = embedder.model_name if embedder is not None else None
            has_index = manifest is not None
            if manifest is not None and manifest.embedding_model and embedder is None:
                warnings.append(
                    f"o índice tem embeddings de {manifest.embedding_model!r}, mas os embeddings estão desativados; usando busca lexical"
                )
            hybrid_ready = bool(
                manifest is not None
                and embedder is not None
                and manifest.embedding_model == embedder.model_name
                and manifest.embedding_dim is not None
                and vectors is not None
                and len(chunks) > 0
            )
            needs_full_reindex = bool(
                manifest is not None
                and embedder is not None
                and manifest.embedding_model is not None
                and manifest.embedding_model != embedder.model_name
            )
            outdated = bool(
                index_error is not None or stale or unindexed or removed or (manifest is None and bool(disk_hashes))
            )
            return KnowledgeStatus(
                course_id=course_id,
                has_index=has_index,
                built_at=manifest.built_at if manifest else None,
                chunks=len(chunks),
                indexed_docs=len(manifest.docs) if manifest else 0,
                sources_count=len(fontes.fontes),
                notes_count=len(notes),
                embedding_model=manifest.embedding_model if manifest else None,
                configured_model=configured_model,
                hybrid_ready=hybrid_ready,
                needs_full_reindex=needs_full_reindex,
                outdated=outdated,
                stale_docs=stale,
                unindexed_docs=unindexed,
                removed_docs=removed,
                index_error=index_error,
                warnings=warnings,
            )

    def has_indexed_content(self, course_id: str) -> bool:
        """Checagem barata: lê só o manifesto do índice, sem varrer fontes/notas."""
        self.storage.course_dir(course_id)
        with self.storage.lock(course_id):
            index_dir = self._index_dir(course_id)
            manifest_path = index_dir / "manifesto.json"
            if not manifest_path.is_file():
                return False
            try:
                manifest = IndexManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, ValidationError):
                return False
            if manifest.total_chunks <= 0 or not (index_dir / "chunks.json").is_file():
                return False
            if manifest.embedding_model is not None and not (index_dir / "vetores.npy").is_file():
                return False
            return True

    def verify_knowledge(self, course_id: str) -> KnowledgeVerifyReport:
        issues: list[str] = []
        with self.storage.lock(course_id):
            self.storage.load_roadmap(course_id)
            fontes = self._read_fontes(course_id)
            source_ids = {source.id for source in fontes.fontes}
            for source in fontes.fontes:
                try:
                    self.get_source(course_id, source.id)
                except (NotFoundError, KnowledgeError) as exc:  # pragma: no cover - defensivo
                    issues.append(str(exc))
                directory = self._source_dir(course_id, source.id)
                if not (directory / "conteudo.md").exists():
                    issues.append(f"fonte {source.id}: conteudo.md ausente")
            fontes_dir = self._fontes_dir(course_id)
            if fontes_dir.exists():
                for child in sorted(fontes_dir.iterdir()):
                    if child.is_dir() and re.fullmatch(r"src-\d{4,}", child.name) and child.name not in source_ids:
                        issues.append(f"pasta órfã de fonte sem registro em fontes.json: {child.name}")
            notes, note_errors = scan_notes(self._caderno_dir(course_id))
            issues.extend(note_errors)
            note_ids = {note.id for note in notes}
            for note in notes:
                for rel in note.related:
                    if rel not in note_ids:
                        issues.append(f"nota {note.id}: related aponta para nota inexistente ({rel})")
                for src in note.sources:
                    if src not in source_ids:
                        issues.append(f"nota {note.id}: sources aponta para fonte inexistente ({src})")

            docs, source_warnings, _fontes, _notes, _errors = self._collect_documents(course_id, fontes)
            issues.extend(source_warnings)
            disk_hashes = {doc.doc_id: doc.hash for doc in docs}
            try:
                _chunks, manifest, _vectors = load_index(self._index_dir(course_id))
            except KnowledgeIndexError as exc:
                issues.append(f"índice inválido: {exc}")
                manifest = None
            if manifest is not None:
                for doc_id, digest in disk_hashes.items():
                    if doc_id not in manifest.docs:
                        issues.append(f"documento não indexado: {doc_id} (reindexe)")
                    elif manifest.docs[doc_id].hash != digest:
                        issues.append(f"documento alterado após a indexação: {doc_id} (reindexe)")
                for doc_id in manifest.docs:
                    if doc_id not in disk_hashes:
                        issues.append(f"documento indexado que não existe mais: {doc_id} (reindexe)")
            elif disk_hashes:
                issues.append("índice ausente; reindexe o curso")
        return KnowledgeVerifyReport(course_id=course_id, issues=issues)

    # -- busca e contexto ---------------------------------------------------

    def search(
        self,
        course_id: str,
        query: str,
        *,
        top_k: int | None = None,
        doc_kind: str | DocKind | None = None,
        module_id: str | None = None,
        section: str | None = None,
        doc_ids: set[str] | None = None,
    ) -> SearchResult:
        with self.storage.lock(course_id):
            self.storage.load_roadmap(course_id)
            try:
                chunks, manifest, vectors = load_index(self._index_dir(course_id))
            except KnowledgeIndexError as exc:
                return SearchResult(
                    query=query or "",
                    hits=[],
                    mode_used="lexical",
                    warning=f"índice inválido ({exc}); reindexe o curso",
                    total_chunks=0,
                )
        return search_index(
            chunks,
            vectors,
            manifest,
            query,
            embedder=self.embedder,
            top_k=top_k or self.top_k,
            doc_kind=doc_kind,
            module_id=module_id,
            section=section,
            doc_ids=doc_ids,
        )

    def context_for(
        self,
        course_id: str,
        query: str,
        *,
        top_k: int | None = None,
        max_chars: int | None = None,
        doc_kind: str | DocKind | None = None,
        module_id: str | None = None,
        prefer_module: bool = True,
    ) -> KnowledgeContext:
        """Recupera trechos e monta o bloco de contexto citável para os prompts."""
        limit = max_chars or self.max_context_chars
        result = self.search(course_id, query, top_k=top_k, doc_kind=doc_kind, module_id=module_id)
        if prefer_module and module_id and not result.hits:
            # não havia trechos vinculados àquele módulo: tenta o curso inteiro
            result = self.search(course_id, query, top_k=top_k, doc_kind=doc_kind, module_id=None)
        parts: list[str] = []
        refs: list[dict[str, Any]] = []
        chosen: list[SearchHit] = []
        used = 0
        for hit in result.hits:
            header = f"[{hit.ref}] {hit.citation}"
            block = f"{header}\n{hit.text.strip()}"
            remaining = limit - used - (2 if parts else 0)
            if remaining <= len(header) + 24:
                break
            if len(block) > remaining:
                block = block[:remaining].rstrip()
            parts.append(block)
            used += len(block) + 2
            chosen.append(hit)
            refs.append(
                {
                    "ref": hit.ref,
                    "doc_id": hit.doc_id,
                    "doc_kind": hit.doc_kind.value,
                    "title": hit.title,
                    "citation": hit.citation,
                    "chunk_id": hit.chunk_id,
                    "page": hit.page,
                }
            )
        return KnowledgeContext(
            text="\n\n".join(parts),
            refs=refs,
            hits=chosen,
            mode_used=result.mode_used,
            warning=result.warning,
            query=query,
        )

    # -- consultas (tutor) --------------------------------------------------

    def append_consulta(
        self,
        course_id: str,
        *,
        question: str,
        answer: AnswerDraft,
        refs: list[dict[str, Any]],
        mode_used: str,
        warning: str | None = None,
        consulta_id: str | None = None,
        now: datetime | None = None,
    ) -> ConsultaRecord:
        with self.storage.lock(course_id):
            self.storage.load_roadmap(course_id)
            record = ConsultaRecord(
                id=consulta_id or uuid.uuid4().hex,
                ts=now or self.now(),
                course_id=course_id,
                question=question,
                answer_markdown=answer.answer_markdown,
                cited_refs=answer.cited_refs,
                refs=refs,
                mode_used=mode_used,
                warning=warning,
            )
            path = self._consultas_path(course_id, create=True)
            append_jsonl(path, record.model_dump(mode="json"))
            return record

    def _read_consultas(self, course_id: str) -> list[ConsultaRecord]:
        path = self._consultas_path(course_id)
        if not path.exists():
            return []
        records: list[ConsultaRecord] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                records.append(ConsultaRecord.model_validate_json(line))
            except (ValueError, ValidationError):
                logger.warning("linha inválida ignorada em consultas.jsonl do curso %s", course_id)
        return records

    def list_consultas(self, course_id: str, limit: int = 5) -> list[ConsultaRecord]:
        records = self._read_consultas(course_id)
        return list(reversed(records[-limit:])) if limit > 0 else []

    def get_consulta(self, course_id: str, consulta_id: str) -> ConsultaRecord:
        for record in self._read_consultas(course_id):
            if record.id == consulta_id:
                return record
        raise NotFoundError(f"consulta não encontrada: {consulta_id}")


__all__ = [
    "KnowledgeContext",
    "KnowledgeError",
    "KnowledgeService",
    "KnowledgeStatus",
    "KnowledgeVerifyReport",
    "NoteOperationResult",
    "ReindexReport",
    "SourceOperationResult",
]
