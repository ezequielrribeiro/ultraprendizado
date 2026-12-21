"""Índice de conhecimento: chunks + BM25 + embeddings híbridos (RRF).

Inspirado no índice híbrido do ``automate-rag``: os chunks ficam em
``chunks.json``, os vetores em ``vetores.npy`` (float32, sem pickle) e o
manifesto registra hashes por documento para reindexação incremental.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from pydantic import ValidationError

from ..models import Chunk, DocKind, IndexManifest
from .bm25 import BM25
from .chunking import chunk_markdown
from .embeddings import EmbeddingError, EmbeddingProvider, cosine_scores, normalize_rows

RRF_K = 60
DENSE_WEIGHT = 0.6
LEXICAL_WEIGHT = 0.4


class KnowledgeIndexError(Exception):
    """Índice ausente/inconsistente/corrompido."""


@dataclass
class KnowledgeDoc:
    doc_id: str
    doc_kind: DocKind
    title: str
    markdown: str
    module_id: str | None = None
    section: str | None = None
    hash: str = ""


@dataclass
class SearchHit:
    ref: str
    chunk_id: str
    doc_id: str
    doc_kind: DocKind
    title: str
    text: str
    heading: str = ""
    page: int | None = None
    citation: str = ""
    score: float = 0.0
    lexical_rank: int | None = None
    semantic_rank: int | None = None
    module_id: str | None = None
    section: str | None = None


@dataclass
class SearchResult:
    query: str
    hits: list[SearchHit] = field(default_factory=list)
    mode_used: str = "lexical"
    warning: str | None = None
    total_chunks: int = 0


# ---------------------------------------------------------------------------
# Documentos e chunks
# ---------------------------------------------------------------------------


def content_hash(*parts: str) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update((part or "").encode("utf-8"))
        digest.update(b"\x1f")
    return digest.hexdigest()


def clean_heading(heading: str, title: str) -> str:
    """Remove o segmento inicial igual ao título (ex.: H1 ``# Título``)."""
    parts = [part.strip() for part in (heading or "").split("›") if part.strip()]
    while parts and parts[0].casefold() == (title or "").strip().casefold():
        parts.pop(0)
    return " › ".join(parts)


def chunk_document(doc: KnowledgeDoc, *, max_chars: int = 800, overlap: int = 120) -> list[Chunk]:
    text_chunks = chunk_markdown(doc.markdown, max_chars=max_chars, overlap=overlap)
    chunks: list[Chunk] = []
    if not text_chunks and doc.title.strip():
        # Nota só com título (corpo vazio) continua pesquisável pelo título.
        chunks.append(Chunk(id="", doc_id=doc.doc_id, doc_kind=doc.doc_kind, title=doc.title, text=doc.title))
    for index, piece in enumerate(text_chunks):
        chunks.append(
            Chunk(
                id="",
                doc_id=doc.doc_id,
                doc_kind=doc.doc_kind,
                title=doc.title,
                text=piece.text,
                heading=clean_heading(piece.heading, doc.title),
                page=piece.page,
                module_id=doc.module_id,
                section=doc.section,
                index=index,
            )
        )
    return [chunk.model_copy(update={"id": f"{doc.doc_id}:{index:04d}"}) for index, chunk in enumerate(chunks)]


def embedding_text(chunk: Chunk) -> str:
    prefix = f"{chunk.title} › {chunk.heading}" if chunk.heading else chunk.title
    return f"{prefix}\n{chunk.text}"


def format_citation(doc_kind: DocKind, title: str, heading: str = "", page: int | None = None) -> str:
    if doc_kind == DocKind.NOTA:
        base = f"Nota: {title}"
        return f"{base} › {heading}" if heading else base
    label = title
    if heading and heading.casefold() != title.casefold():
        label = f"{label} › {heading}"
    if page:
        label = f"{label} (p. {page})"
    return label


# ---------------------------------------------------------------------------
# Persistência do índice
# ---------------------------------------------------------------------------


def _atomic_write_vectors(path: Path, matrix: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            np.save(handle, np.asarray(matrix, dtype=np.float32))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _rel(path: Path, index_dir: Path) -> str:
    try:
        return path.relative_to(index_dir).as_posix()
    except ValueError:  # pragma: no cover
        return path.name


def load_index(index_dir: Path) -> tuple[list[Chunk], IndexManifest | None, np.ndarray | None]:
    """Carrega o índice. Ausência total retorna ``([], None, None)``; corrupção levanta erro."""
    chunks_path = index_dir / "chunks.json"
    manifest_path = index_dir / "manifesto.json"
    vectors_path = index_dir / "vetores.npy"
    if not chunks_path.exists() and not manifest_path.exists():
        return [], None, None
    if not chunks_path.exists() or not manifest_path.exists():
        raise KnowledgeIndexError("índice incompleto (chunks.json/manifesto.json ausente); reindexe o curso")
    try:
        manifest = IndexManifest.model_validate(json.loads(manifest_path.read_text(encoding="utf-8")))
    except (OSError, ValueError, ValidationError) as exc:
        raise KnowledgeIndexError(f"manifesto do índice inválido: {exc}") from exc
    try:
        raw_chunks = json.loads(chunks_path.read_text(encoding="utf-8"))
        if not isinstance(raw_chunks, list):
            raise ValueError("chunks.json deve conter uma lista")
        chunks = [Chunk.model_validate(item) for item in raw_chunks]
    except (OSError, ValueError, ValidationError) as exc:
        raise KnowledgeIndexError(f"chunks do índice inválidos: {exc}") from exc
    if manifest.total_chunks != len(chunks):
        raise KnowledgeIndexError(
            f"índice inconsistente: manifesto tem {manifest.total_chunks} chunk(s), chunks.json tem {len(chunks)}"
        )
    vectors: np.ndarray | None = None
    if vectors_path.exists():
        try:
            vectors = np.load(vectors_path, allow_pickle=False)
        except (OSError, ValueError) as exc:
            raise KnowledgeIndexError(f"vetores do índice inválidos: {exc}") from exc
        vectors = np.asarray(vectors, dtype=np.float32)
        if vectors.ndim != 2 or vectors.shape[0] != len(chunks):
            raise KnowledgeIndexError("vetores inconsistentes com a quantidade de chunks; reindexe o curso")
    elif manifest.embedding_model is not None and chunks:
        raise KnowledgeIndexError("vetores ausentes para um índice com embeddings; reindexe o curso")
    return chunks, manifest, vectors


def write_index(
    index_dir: Path,
    chunks: list[Chunk],
    manifest: IndexManifest,
    vectors: np.ndarray | None,
) -> None:
    from ..storage import atomic_write_json

    index_dir.mkdir(parents=True, exist_ok=True)
    manifest = manifest.model_copy(update={"total_chunks": len(chunks)})
    atomic_write_json(index_dir / "chunks.json", [chunk.model_dump(mode="json") for chunk in chunks])
    vectors_path = index_dir / "vetores.npy"
    if vectors is not None and len(chunks):
        _atomic_write_vectors(vectors_path, normalize_rows(vectors))
    else:
        try:
            vectors_path.unlink()
        except FileNotFoundError:
            pass
    # manifesto por último: sua presença/atualização marca o índice como válido
    atomic_write_json(index_dir / "manifesto.json", manifest.model_dump(mode="json"))


# ---------------------------------------------------------------------------
# Busca
# ---------------------------------------------------------------------------


def _filter_eligible(
    chunks: list[Chunk],
    *,
    doc_kind: str | DocKind | None,
    module_id: str | None,
    section: str | None,
    doc_ids: set[str] | None,
) -> list[int]:
    kind_value = doc_kind.value if isinstance(doc_kind, DocKind) else doc_kind
    eligible: list[int] = []
    for index, chunk in enumerate(chunks):
        if kind_value and chunk.doc_kind.value != kind_value:
            continue
        if module_id and chunk.module_id != module_id:
            continue
        if section is not None and chunk.section != section:
            continue
        if doc_ids is not None and chunk.doc_id not in doc_ids:
            continue
        eligible.append(index)
    return eligible


def search_index(
    chunks: list[Chunk],
    vectors: np.ndarray | None,
    manifest: IndexManifest | None,
    query: str,
    *,
    embedder: EmbeddingProvider | None = None,
    top_k: int = 6,
    doc_kind: str | DocKind | None = None,
    module_id: str | None = None,
    section: str | None = None,
    doc_ids: set[str] | None = None,
) -> SearchResult:
    """Busca lexical (BM25) ou híbrida (BM25 + embeddings, fusão RRF)."""
    query = (query or "").strip()
    if not chunks:
        return SearchResult(
            query=query,
            hits=[],
            mode_used="lexical",
            warning="índice vazio; adicione fontes ou notas e reindexe",
            total_chunks=0,
        )
    if not query:
        return SearchResult(
            query=query, hits=[], mode_used="lexical", warning="digite uma consulta", total_chunks=len(chunks)
        )
    top_k = max(1, min(int(top_k), 50))
    eligible = _filter_eligible(chunks, doc_kind=doc_kind, module_id=module_id, section=section, doc_ids=doc_ids)
    if not eligible:
        return SearchResult(
            query=query,
            hits=[],
            mode_used="lexical",
            warning="nenhum trecho corresponde aos filtros",
            total_chunks=len(chunks),
        )

    # --- BM25 (lexical) ---
    bm25 = BM25([embedding_text(chunks[index]) for index in eligible])
    raw_scores = bm25.scores(query)
    lexical_pairs = sorted(
        [(eligible[pos], float(score)) for pos, score in enumerate(raw_scores) if score > 0.0],
        key=lambda pair: (-pair[1], pair[0]),
    )
    lexical_rank = {index: rank for rank, (index, _score) in enumerate(lexical_pairs)}
    lexical_score = {index: score for index, score in lexical_pairs}

    # --- denso (embeddings) ---
    warning: str | None = None
    dense_rank: dict[int, int] = {}
    if embedder is None:
        if vectors is not None:
            warning = "embeddings estão desativados na configuração; usando busca lexical"
    elif vectors is None or manifest is None or manifest.embedding_model is None:
        warning = "índice sem embeddings; usando busca lexical"
    elif manifest.embedding_model != embedder.model_name:
        warning = (
            f"índice gerado com o modelo de embeddings {manifest.embedding_model!r}, mas o configurado é "
            f"{embedder.model_name!r}; reindexe tudo. Usando busca lexical"
        )
    elif vectors.shape[0] != len(chunks):
        warning = "vetores inconsistentes com os chunks; reindexe o curso. Usando busca lexical"
    else:
        try:
            query_vectors = np.asarray(embedder.encode([query]), dtype=np.float32)
            if query_vectors.ndim != 2 or query_vectors.shape[0] == 0 or query_vectors.shape[1] != vectors.shape[1]:
                warning = (
                    "dimensão dos embeddings da consulta não confere com o índice; reindexe tudo. Usando busca lexical"
                )
            else:
                similarities = cosine_scores(query_vectors[0], vectors)
                dense_order = sorted(eligible, key=lambda index: (-float(similarities[index]), index))
                dense_rank = {index: rank for rank, index in enumerate(dense_order)}
        except EmbeddingError as exc:
            warning = f"{exc}. Usando busca lexical"

    # --- fusão ---
    if dense_rank:
        candidates = set(lexical_rank) | set(dense_rank)
        fused: dict[int, float] = {}
        for index in candidates:
            score = 0.0
            if index in dense_rank:
                score += DENSE_WEIGHT / (RRF_K + dense_rank[index] + 1)
            if index in lexical_rank:
                score += LEXICAL_WEIGHT / (RRF_K + lexical_rank[index] + 1)
            fused[index] = score
        ordered = sorted(candidates, key=lambda index: (-fused[index], -lexical_score.get(index, 0.0), index))[:top_k]
        mode_used = "hibrido"
    else:
        fused = {}
        ordered = [index for index, _score in lexical_pairs[:top_k]]
        mode_used = "lexical"

    # --- montagem dos hits com referências citáveis ---
    counters = {"F": 0, "N": 0}
    ref_by_doc: dict[str, str] = {}
    hits: list[SearchHit] = []
    for index in ordered:
        chunk = chunks[index]
        if chunk.doc_id not in ref_by_doc:
            prefix = "N" if chunk.doc_kind == DocKind.NOTA else "F"
            counters[prefix] += 1
            ref_by_doc[chunk.doc_id] = f"{prefix}{counters[prefix]}"
        if mode_used == "hibrido":
            score = fused[index]
        else:
            score = lexical_score.get(index, 0.0)
        hits.append(
            SearchHit(
                ref=ref_by_doc[chunk.doc_id],
                chunk_id=chunk.id,
                doc_id=chunk.doc_id,
                doc_kind=chunk.doc_kind,
                title=chunk.title,
                text=chunk.text,
                heading=chunk.heading,
                page=chunk.page,
                citation=format_citation(chunk.doc_kind, chunk.title, chunk.heading, chunk.page),
                score=round(float(score), 6),
                lexical_rank=lexical_rank.get(index),
                semantic_rank=dense_rank.get(index),
                module_id=chunk.module_id,
                section=chunk.section,
            )
        )
    return SearchResult(query=query, hits=hits, mode_used=mode_used, warning=warning, total_chunks=len(chunks))
