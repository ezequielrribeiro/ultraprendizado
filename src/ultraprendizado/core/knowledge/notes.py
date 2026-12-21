"""Caderno de notas em Markdown + frontmatter (inspirado no ``/brain`` do Auto-Mate).

Cada nota é um arquivo ``caderno/nt-0001-<slug>.md`` legível e editável à mão.
O parser/serializador usa só a stdlib e aceita um subconjunto de YAML: escalares
com aspas JSON e listas inline ``["a", "b"]`` (também aceita lista em bloco
simples, uma por linha, para edição manual).
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from ..models import NOTE_KIND_LABELS, Note, NoteKind
from ..storage import slugify

NOTE_FILE_RE = re.compile(r"^(nt-\d{4,})(?:-.+)?\.md$", re.IGNORECASE)


class NoteFormatError(Exception):
    """Frontmatter ausente, inválido ou nota fora do contrato."""


def note_filename(note_id: str, title: str) -> str:
    slug = slugify(title, max_length=48) or "nota"
    return f"{note_id}-{slug}.md"


def _dump_value(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def serialize_note(note: Note) -> str:
    lines = [
        "---",
        f"id: {_dump_value(note.id)}",
        f"title: {_dump_value(note.title)}",
        f"kind: {_dump_value(note.kind.value)}",
        f"tags: {_dump_value(note.tags)}",
        f"related: {_dump_value(note.related)}",
        f"sources: {_dump_value(note.sources)}",
        f"created: {_dump_value(note.created_at.isoformat())}",
        f"updated: {_dump_value(note.updated_at.isoformat())}",
        "---",
        "",
        note.body.rstrip() + "\n",
    ]
    return "\n".join(lines)


def _parse_scalar(raw: str) -> object:
    raw = raw.strip()
    if not raw:
        return ""
    if raw[0] in ('"', "[", "{"):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            if raw[0] == '"':
                return raw.strip('"')
    if raw.startswith("'") and raw.endswith("'") and len(raw) >= 2:
        return raw[1:-1].replace("''", "'")
    return raw


def _parse_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    if not text:
        return []
    if text.startswith("["):
        inner = text.strip("[]")
        return [item.strip().strip('"').strip("'") for item in inner.split(",") if item.strip().strip('"').strip("'")]
    return [part.strip() for part in text.split(",") if part.strip()]


def parse_note_markdown(text: str, *, filename: str = "nota") -> Note:
    """Lê ``---`` ... ``---`` do topo do arquivo e valida com Pydantic."""
    cleaned = (text or "").replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n")
    if not cleaned.lstrip().startswith("---"):
        raise NoteFormatError(f"{filename}: frontmatter ausente (o arquivo deve começar com ---)")
    stripped = cleaned.lstrip()
    lines = stripped.split("\n")
    closing = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            closing = index
            break
    if closing is None:
        raise NoteFormatError(f"{filename}: frontmatter sem delimitador final ---")
    raw_meta: dict[str, str] = {}
    current_list_key: str | None = None
    for line in lines[1:closing]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.lstrip().startswith("- ") and current_list_key is not None:
            raw_meta[current_list_key] = raw_meta.get(current_list_key, "") + ", " + line.lstrip()[2:].strip()
            continue
        if ":" not in line:
            raise NoteFormatError(f"{filename}: linha de frontmatter inválida: {line!r}")
        key, raw_value = line.split(":", 1)
        key = key.strip().lower()
        raw_meta[key] = raw_value.strip()
        current_list_key = key if raw_value.strip() == "" else None
    body = "\n".join(lines[closing + 1 :]).lstrip("\n").rstrip() + "\n"

    data: dict[str, object] = {"body": body}
    try:
        if "id" in raw_meta:
            data["id"] = _parse_scalar(raw_meta["id"])
        data["title"] = _parse_scalar(raw_meta.get("title", ""))
        kind_raw = _parse_scalar(raw_meta.get("kind", NoteKind.CONCEITO.value))
        kind_value = str(kind_raw).strip().lower() or NoteKind.CONCEITO.value
        if kind_value not in {kind.value for kind in NoteKind}:
            raise NoteFormatError(f"{filename}: kind inválido {kind_value!r}; use um de: {', '.join(NOTE_KIND_LABELS)}")
        data["kind"] = kind_value
        data["tags"] = _parse_list(raw_meta.get("tags"))
        data["related"] = _parse_list(raw_meta.get("related"))
        data["sources"] = _parse_list(raw_meta.get("sources"))
        for key, target in (("created", "created_at"), ("updated", "updated_at")):
            raw_value = _parse_scalar(raw_meta.get(key, ""))
            if not raw_value:
                raise NoteFormatError(f"{filename}: campo obrigatório ausente no frontmatter: {key}")
            try:
                data[target] = datetime.fromisoformat(str(raw_value))
            except ValueError as exc:
                raise NoteFormatError(f"{filename}: data inválida em {key}: {raw_value!r}") from exc
    except NoteFormatError:
        raise
    try:
        return Note.model_validate(data)
    except ValidationError as exc:
        detail = "; ".join(
            f"{'.'.join(str(p) for p in err.get('loc', ()))}: {str(err.get('msg', 'inválido')).removeprefix('Value error, ')}"
            for err in exc.errors()[:4]
        )
        raise NoteFormatError(f"{filename}: {detail}") from exc


def scan_notes(notes_dir: Path) -> tuple[list[Note], list[str]]:
    """Lê todas as notas do diretório. Devolve (notas válidas, erros)."""
    notes: list[Note] = []
    errors: list[str] = []
    if not notes_dir.exists():
        return notes, errors
    seen_ids: set[str] = set()
    for path in sorted(notes_dir.glob("*.md"), key=lambda p: p.name.lower()):
        try:
            note = parse_note_markdown(path.read_text(encoding="utf-8"), filename=path.name)
        except (NoteFormatError, OSError, UnicodeDecodeError) as exc:
            errors.append(str(exc))
            continue
        if note.id in seen_ids:
            errors.append(f"{path.name}: id duplicado {note.id} (ignorada)")
            continue
        seen_ids.add(note.id)
        notes.append(note)
    notes.sort(key=lambda n: (n.created_at, n.id))
    return notes, errors
