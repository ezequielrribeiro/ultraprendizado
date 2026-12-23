"""Persistência local-first: JSON/Markdown/JSONL com escrita atômica e locks por curso."""

from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import unicodedata
import uuid
import zipfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .models import (
    ItemType,
    ItensFile,
    Roadmap,
    StudyItem,
    Task,
    TaskKind,
    is_valid_course_id,
    is_valid_module_id,
    is_valid_simulado_id,
    is_valid_task_id,
)

logger = logging.getLogger(__name__)

_WINDOWS_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}

ITEM_ID_PREFIX: dict[ItemType, str] = {
    ItemType.CHALLENGE: "c",
    ItemType.FEYNMAN: "f",
    ItemType.QUESTION: "q",
    ItemType.FLASHCARD: "fc",
}


# ---------------------------------------------------------------------------
# Exceções
# ---------------------------------------------------------------------------


class StorageError(Exception):
    """Erro base de persistência."""


class NotFoundError(StorageError):
    """Curso, módulo, item, tarefa ou simulado inexistente."""


class DataCorruptionError(StorageError):
    """Arquivo JSON ausente de campos obrigatórios ou com sintaxe inválida."""


class InvalidIdentifierError(StorageError):
    """Identificador fora do formato aceito (proteção contra path traversal)."""


# ---------------------------------------------------------------------------
# Helpers puros
# ---------------------------------------------------------------------------


def slugify(text: str, max_length: int = 50) -> str:
    normalized = unicodedata.normalize("NFKD", text or "")
    ascii_text = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if len(slug) > max_length:
        slug = slug[:max_length].rstrip("-")
    if slug in _WINDOWS_RESERVED:
        slug = f"{slug}-curso"
    return slug


def item_id_prefix(item_type: ItemType) -> str:
    return ITEM_ID_PREFIX[item_type]


def new_attempt_id() -> str:
    return uuid.uuid4().hex


def new_task_id() -> str:
    return uuid.uuid4().hex


def _atomic_write_text(path: Path, text: str) -> None:
    """Escreve em arquivo temporário no mesmo diretório e troca com ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_text(path, text)


def atomic_write_json(path: Path, data: Any) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(path, text)


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def _validate(flag: bool, kind: str, value: str) -> str:
    if not isinstance(value, str) or not flag:
        raise InvalidIdentifierError(f"{kind} inválido: {value!r}")
    return value


def ensure_within(path: Path, parent: Path) -> Path:
    resolved = path.resolve()
    parent_resolved = parent.resolve()
    try:
        resolved.relative_to(parent_resolved)
    except ValueError as exc:  # pragma: no cover - defesa adicional
        raise InvalidIdentifierError(f"caminho fora do diretório de dados: {path}") from exc
    return resolved


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


class Storage:
    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self.cursos_dir = self.data_dir / "cursos"
        self.tasks_dir = self.data_dir / ".tarefas"
        self._locks: dict[str, threading.RLock] = {}
        self._locks_guard = threading.Lock()
        self.ingest_lock = threading.RLock()
        self.ensure_dirs()

    # -- infraestrutura -----------------------------------------------------

    def ensure_dirs(self) -> None:
        self.cursos_dir.mkdir(parents=True, exist_ok=True)
        self.tasks_dir.mkdir(parents=True, exist_ok=True)

    def lock(self, course_id: str) -> threading.RLock:
        _validate(is_valid_course_id(course_id), "curso", course_id)
        with self._locks_guard:
            lock = self._locks.get(course_id)
            if lock is None:
                lock = threading.RLock()
                self._locks[course_id] = lock
            return lock

    # -- caminhos validados -------------------------------------------------

    def course_dir(self, course_id: str) -> Path:
        _validate(is_valid_course_id(course_id), "curso", course_id)
        return ensure_within(self.cursos_dir / course_id, self.cursos_dir)

    def module_dir(self, course_id: str, module_id: str) -> Path:
        _validate(is_valid_module_id(module_id), "módulo", module_id)
        base = self.course_dir(course_id)
        return ensure_within(base / "modulos" / module_id, base)

    def _module_file(self, course_id: str, module_id: str, filename: str) -> Path:
        return ensure_within(self.module_dir(course_id, module_id) / filename, self.module_dir(course_id, module_id))

    def _course_file(self, course_id: str, filename: str) -> Path:
        return ensure_within(self.course_dir(course_id) / filename, self.course_dir(course_id))

    def _simulado_path(self, course_id: str, simulado_id: str) -> Path:
        _validate(is_valid_simulado_id(simulado_id), "simulado", simulado_id)
        base = ensure_within(self.course_dir(course_id) / "simulados", self.course_dir(course_id))
        return ensure_within(base / f"{simulado_id}.json", base)

    def _task_path(self, task_id: str) -> Path:
        _validate(is_valid_task_id(task_id), "tarefa", task_id)
        return ensure_within(self.tasks_dir / f"{task_id}.json", self.tasks_dir)

    # -- leitura genérica ---------------------------------------------------

    def _read_json(self, path: Path) -> Any:
        if not path.exists():
            raise NotFoundError(f"arquivo não encontrado: {path.name}")
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            rel = self._rel(path)
            raise DataCorruptionError(f"JSON inválido em {rel}: {exc}") from exc

    def _load_model(self, path: Path, model: type[Any]) -> Any:
        data = self._read_json(path)
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            rel = self._rel(path)
            raise DataCorruptionError(f"Dados inválidos em {rel}: {self._format_validation(exc)}") from exc

    def _rel(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.data_dir.resolve()).as_posix()
        except ValueError:
            return str(path)

    @staticmethod
    def _format_validation(exc: ValidationError, limit: int = 4) -> str:
        parts = []
        for err in exc.errors()[:limit]:
            loc = ".".join(str(p) for p in err.get("loc", ())) or "raiz"
            parts.append(f"{loc}: {err.get('msg', 'valor inválido')}")
        if exc.error_count() > limit:
            parts.append(f"... e mais {exc.error_count() - limit} erro(s)")
        return "; ".join(parts)

    # -- cursos / roadmap ---------------------------------------------------

    def list_course_ids(self) -> list[str]:
        if not self.cursos_dir.exists():
            return []
        ids = []
        for entry in sorted(self.cursos_dir.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_dir() and is_valid_course_id(entry.name) and not entry.name.startswith("."):
                ids.append(entry.name)
        return ids

    def unique_course_id(self, title: str) -> str:
        base = slugify(title, max_length=50) or "curso"
        candidate = base
        suffix = 2
        while (self.cursos_dir / candidate).exists():
            candidate = f"{base}-{suffix}"
            suffix += 1
        return candidate

    def load_roadmap(self, course_id: str) -> Roadmap:
        return self._load_model(self._course_file(course_id, "roadmap.json"), Roadmap)

    def save_roadmap(self, roadmap: Roadmap) -> None:
        atomic_write_json(self._course_file(roadmap.id, "roadmap.json"), roadmap.model_dump(mode="json"))

    # -- blueprint / fonte / guia / erros -----------------------------------

    def read_blueprint(self, course_id: str) -> str | None:
        path = self._course_file(course_id, "00-blueprint.md")
        return path.read_text(encoding="utf-8") if path.exists() else None

    def write_blueprint(self, course_id: str, markdown: str) -> None:
        _atomic_write_text(self._course_file(course_id, "00-blueprint.md"), markdown.rstrip() + "\n")

    def read_source(self, course_id: str) -> str | None:
        path = self._course_file(course_id, "fonte.md")
        return path.read_text(encoding="utf-8") if path.exists() else None

    def write_source(self, course_id: str, text: str) -> None:
        _atomic_write_text(self._course_file(course_id, "fonte.md"), text)

    def read_guide(self, course_id: str, module_id: str) -> str | None:
        path = self._module_file(course_id, module_id, "guia-enxuto.md")
        return path.read_text(encoding="utf-8") if path.exists() else None

    def write_guide(self, course_id: str, module_id: str, markdown: str) -> None:
        _atomic_write_text(self._module_file(course_id, module_id, "guia-enxuto.md"), markdown.rstrip() + "\n")

    def list_guide_modules(self, course_id: str, roadmap: Roadmap) -> set[str]:
        return {m.id for m in roadmap.modules if self._module_file(course_id, m.id, "guia-enxuto.md").exists()}

    def read_erros(self, course_id: str, module_id: str) -> str | None:
        path = self._module_file(course_id, module_id, "erros.md")
        return path.read_text(encoding="utf-8") if path.exists() else None

    def append_erros(self, course_id: str, module_id: str, markdown_block: str) -> None:
        path = self._module_file(course_id, module_id, "erros.md")
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            header = "# Caderno de erros\n\nErros classificados deste módulo, em ordem cronológica.\n\n"
        else:
            header = ""
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(header + markdown_block.rstrip() + "\n\n")
            handle.flush()
            os.fsync(handle.fileno())

    # -- itens --------------------------------------------------------------

    def load_items_file(self, course_id: str, module_id: str) -> ItensFile:
        path = self._module_file(course_id, module_id, "itens.json")
        if not path.exists():
            return ItensFile()
        data_file: ItensFile = self._load_model(path, ItensFile)
        ids = [item.id for item in data_file.items]
        if len(set(ids)) != len(ids):
            raise DataCorruptionError(f"itens.json duplicado em {self._rel(path)}: ids repetidos")
        return data_file

    def save_items_file(self, course_id: str, module_id: str, items_file: ItensFile) -> None:
        atomic_write_json(self._module_file(course_id, module_id, "itens.json"), items_file.model_dump(mode="json"))

    def load_items(self, course_id: str, module_id: str) -> list[StudyItem]:
        return self.load_items_file(course_id, module_id).items

    def save_items(self, course_id: str, module_id: str, items: list[StudyItem]) -> None:
        self.save_items_file(course_id, module_id, ItensFile(items=items))

    def load_all_items(self, course_id: str, roadmap: Roadmap) -> dict[str, list[StudyItem]]:
        return {meta.id: self.load_items(course_id, meta.id) for meta in roadmap.modules}

    def iter_courses(self) -> Iterator[tuple[str, Roadmap | None, DataCorruptionError | NotFoundError | None]]:
        """Itera cursos sem explodir quando um roadmap está corrompido ou ausente."""
        for course_id in self.list_course_ids():
            try:
                yield course_id, self.load_roadmap(course_id), None
            except (DataCorruptionError, NotFoundError) as exc:
                yield course_id, None, exc

    # -- histórico ----------------------------------------------------------

    def append_history(self, course_id: str, event: dict[str, Any]) -> None:
        append_jsonl(self._course_file(course_id, "historico.jsonl"), event)

    def read_history(self, course_id: str) -> list[dict[str, Any]]:
        path = self._course_file(course_id, "historico.jsonl")
        if not path.exists():
            return []
        events: list[dict[str, Any]] = []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("falha ao ler histórico de %s: %s", course_id, exc)
            return []
        for number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                logger.warning("linha inválida ignorada em historico.jsonl de %s (linha %d)", course_id, number)
                continue
            if isinstance(event, dict):
                events.append(event)
        return events

    # -- simulados ----------------------------------------------------------

    def new_simulado_id(self, course_id: str, now: datetime) -> str:
        base = now.strftime("%Y-%m-%d-%H%M%S")
        candidate = base
        suffix = 2
        while self._simulado_path(course_id, candidate).exists():
            candidate = f"{base}-{suffix}"
            suffix += 1
        return candidate

    def save_simulado(self, report: Any) -> None:
        atomic_write_json(self._simulado_path(report.course_id, report.id), report.model_dump(mode="json"))

    def load_simulado(self, course_id: str, simulado_id: str) -> Any:
        from .models import SimuladoReport

        return self._load_model(self._simulado_path(course_id, simulado_id), SimuladoReport)

    def list_simulados(self, course_id: str) -> list[Any]:
        from .models import SimuladoReport

        directory = ensure_within(self.course_dir(course_id) / "simulados", self.course_dir(course_id))
        if not directory.exists():
            return []
        reports = []
        for path in sorted(directory.glob("*.json"), key=lambda p: p.name, reverse=True):
            try:
                reports.append(self._load_model(path, SimuladoReport))
            except DataCorruptionError as exc:
                logger.warning("simulado ignorado: %s", exc)
        return reports

    # -- tarefas ------------------------------------------------------------

    def save_task(self, task: Task) -> None:
        atomic_write_json(self._task_path(task.id), task.model_dump(mode="json"))

    def load_task(self, task_id: str) -> Task:
        path = self._task_path(task_id)
        if not path.exists():
            raise NotFoundError(f"tarefa não encontrada: {task_id}")
        return self._load_model(path, Task)

    def delete_task(self, task_id: str) -> None:
        path = self._task_path(task_id)
        try:
            path.unlink()
        except FileNotFoundError:
            return

    def list_tasks(self) -> list[Task]:
        if not self.tasks_dir.exists():
            return []
        tasks: list[Task] = []
        for path in sorted(self.tasks_dir.glob("*.json")):
            if not is_valid_task_id(path.stem):
                continue
            try:
                tasks.append(self._load_model(path, Task))
            except DataCorruptionError as exc:
                logger.warning("tarefa ignorada: %s", exc)
        return tasks

    def delete_tasks_for_course(self, course_id: str) -> int:
        """Remove tarefas pendentes associadas a um curso (payload ou campo course_id)."""
        _validate(is_valid_course_id(course_id), "curso", course_id)
        removed = 0
        for path in list(self.tasks_dir.glob("*.json")):
            if not is_valid_task_id(path.stem):
                continue
            try:
                task = self._load_model(path, Task)
            except DataCorruptionError:
                continue
            payload = task.payload if isinstance(task.payload, dict) else {}
            if task.course_id == course_id or payload.get("course_id") == course_id:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed

    def cleanup_expired_tasks(self, ttl_days: int, now: datetime, kinds: tuple[TaskKind, ...] | None = None) -> int:
        removed = 0
        for path in self.tasks_dir.glob("*.json"):
            if not is_valid_task_id(path.stem):
                continue
            try:
                task = self._load_model(path, Task)
            except DataCorruptionError:
                continue
            if kinds is not None and task.kind not in kinds:
                continue
            age = now - task.created_at
            if age.total_seconds() > ttl_days * 86400:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed

    # -- backup / remoção ---------------------------------------------------

    def export_zip(self) -> bytes:
        buffer = io.BytesIO()
        added = 0
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            if self.cursos_dir.exists():
                for path in sorted(self.cursos_dir.rglob("*")):
                    if path.is_file() and not path.name.endswith(".tmp"):
                        arcname = path.relative_to(self.data_dir).as_posix()
                        archive.write(path, arcname)
                        added += 1
            if added == 0:
                archive.writestr("cursos/", "")
        return buffer.getvalue()

    def remove_course_dir(self, course_id: str) -> None:
        directory = self.course_dir(course_id)
        if directory.exists():
            shutil.rmtree(directory)

    def delete_course(self, course_id: str) -> None:
        """Exclui definitivamente a pasta de um curso (irreversível)."""
        _validate(is_valid_course_id(course_id), "curso", course_id)
        directory = self.course_dir(course_id)
        if not directory.exists():
            raise NotFoundError(f"curso não encontrado: {course_id}")
        with self.lock(course_id):
            if not directory.exists():
                raise NotFoundError(f"curso não encontrado: {course_id}")
            shutil.rmtree(directory)


__all__ = [
    "DataCorruptionError",
    "InvalidIdentifierError",
    "NotFoundError",
    "Storage",
    "StorageError",
    "append_jsonl",
    "atomic_write_json",
    "atomic_write_text",
    "ensure_within",
    "item_id_prefix",
    "new_attempt_id",
    "new_task_id",
    "slugify",
]
