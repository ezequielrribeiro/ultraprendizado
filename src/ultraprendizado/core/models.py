"""Schemas Pydantic do ultraprendizado (arquivos de dados, rascunhos de LLM e relatórios)."""

from __future__ import annotations

import re
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

# ---------------------------------------------------------------------------
# Identificadores válidos (também usados contra path traversal)
# ---------------------------------------------------------------------------

COURSE_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MODULE_ID_RE = re.compile(r"^\d{2}-[a-z0-9]+(?:-[a-z0-9]+)*$")
ITEM_ID_RE = re.compile(r"^(?:c|f|fc|q)-\d{3,}$")
SIMULADO_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{6}(?:-\d+)?$")
TASK_ID_RE = re.compile(r"^[0-9a-f]{32}$")
ATTEMPT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
SOURCE_ID_RE = re.compile(r"^src-\d{4,}$")
NOTE_ID_RE = re.compile(r"^nt-\d{4,}$")
CONSULTA_ID_RE = re.compile(r"^[0-9a-f]{32}$")

MAX_ID_LENGTH = 80


def is_valid_course_id(value: str) -> bool:
    return bool(value) and len(value) <= MAX_ID_LENGTH and bool(COURSE_ID_RE.fullmatch(value))


def is_valid_module_id(value: str) -> bool:
    return bool(value) and len(value) <= MAX_ID_LENGTH and bool(MODULE_ID_RE.fullmatch(value))


def is_valid_item_id(value: str) -> bool:
    return bool(value) and bool(ITEM_ID_RE.fullmatch(value))


def is_valid_simulado_id(value: str) -> bool:
    return bool(value) and bool(SIMULADO_ID_RE.fullmatch(value))


def is_valid_task_id(value: str) -> bool:
    return bool(value) and bool(TASK_ID_RE.fullmatch(value))


def is_valid_attempt_id(value: str) -> bool:
    return bool(value) and bool(ATTEMPT_ID_RE.fullmatch(value))


def is_valid_source_id(value: str) -> bool:
    return bool(value) and bool(SOURCE_ID_RE.fullmatch(value))


def is_valid_note_id(value: str) -> bool:
    return bool(value) and bool(NOTE_ID_RE.fullmatch(value))


def is_valid_consulta_id(value: str) -> bool:
    return bool(value) and bool(CONSULTA_ID_RE.fullmatch(value))


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class StudyMode(StrEnum):
    SKILL = "skill"
    EXAM = "exam"


class Priority(StrEnum):
    A = "A"
    B = "B"
    C = "C"


class ModuleStatus(StrEnum):
    LOCKED = "locked"  # reservado para versões futuras; não usado na V1
    TODO = "todo"
    IN_PROGRESS = "in_progress"
    DONE = "done"


class ItemType(StrEnum):
    CHALLENGE = "challenge"
    FEYNMAN = "feynman"
    QUESTION = "question"
    FLASHCARD = "flashcard"


class ErrorType(StrEnum):
    NONE = "none"
    GAP = "lacuna"
    TRAP = "pegadinha"
    ATTENTION = "atencao"


ERROR_TYPE_LABELS: dict[ErrorType, str] = {
    ErrorType.GAP: "Lacuna de conteúdo",
    ErrorType.TRAP: "Pegadinha / interpretação",
    ErrorType.ATTENTION: "Falta de atenção / chute",
}

CLASSIFIABLE_ERRORS: tuple[ErrorType, ...] = (ErrorType.GAP, ErrorType.TRAP, ErrorType.ATTENTION)


class CourseStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class TaskKind(StrEnum):
    COURSE_DRAFT = "course_draft"
    GUIDE = "guide"
    EVALUATION = "evaluation"
    ASK = "ask"


class SourceKind(StrEnum):
    TRANSCRICAO = "transcricao"
    PDF = "pdf"
    TEXTO = "texto"
    MARKDOWN = "markdown"


class NoteKind(StrEnum):
    RESUMO = "resumo"
    CONCEITO = "conceito"
    DUVIDA = "duvida"
    MNEMONICO = "mnemonico"
    INSIGHT = "insight"
    REFERENCIA = "referencia"


class DocKind(StrEnum):
    FONTE = "fonte"
    NOTA = "nota"


SOURCE_KIND_LABELS: dict[SourceKind, str] = {
    SourceKind.TRANSCRICAO: "Transcrição",
    SourceKind.PDF: "PDF",
    SourceKind.TEXTO: "Texto",
    SourceKind.MARKDOWN: "Markdown",
}

NOTE_KIND_LABELS: dict[NoteKind, str] = {
    NoteKind.RESUMO: "Resumo",
    NoteKind.CONCEITO: "Conceito",
    NoteKind.DUVIDA: "Dúvida",
    NoteKind.MNEMONICO: "Mnemônico",
    NoteKind.INSIGHT: "Insight",
    NoteKind.REFERENCIA: "Referência",
}


class SimStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    FINISHED = "finished"


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------


class DomainModel(BaseModel):
    model_config = ConfigDict(extra="ignore", use_enum_values=False)


def format_validation_error(exc: ValidationError, *, limit: int = 4, empty_label: str = "raiz") -> str:
    """Resume erros de validação do Pydantic em uma linha amigável."""
    parts: list[str] = []
    for err in exc.errors()[:limit]:
        loc = ".".join(str(p) for p in err.get("loc", ())) or empty_label
        message = str(err.get("msg", "valor inválido")).removeprefix("Value error, ")
        parts.append(f"{loc}: {message}")
    if exc.error_count() > limit:
        parts.append(f"... e mais {exc.error_count() - limit} erro(s)")
    return "; ".join(parts)


def _strip_non_empty(value: Any, field_name: str) -> Any:
    if isinstance(value, str):
        value = value.strip()
        if not value:
            raise ValueError(f"{field_name} não pode ser vazio")
    return value


# ---------------------------------------------------------------------------
# SRS e itens
# ---------------------------------------------------------------------------


class SRSState(DomainModel):
    interval_days: int = Field(default=0, ge=0)
    ease_factor: float = Field(default=2.5, ge=1.3)
    reps: int = Field(default=0, ge=0)
    due_date: date | None = None
    last_reviewed_at: datetime | None = None
    last_quality: int | None = Field(default=None, ge=0, le=5)


class StudyItem(DomainModel):
    id: str
    type: ItemType
    prompt: str
    options: list[str] = Field(default_factory=list)
    correct_options: list[int] = Field(default_factory=list)
    answer_key: str
    explanation: str = ""
    tags: list[str] = Field(default_factory=list)
    srs: SRSState = Field(default_factory=SRSState)
    last_error_type: ErrorType = ErrorType.NONE
    avg_time_seconds: float | None = Field(default=None, ge=0)
    attempts: int = Field(default=0, ge=0)

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        if not is_valid_item_id(v):
            raise ValueError(f"id de item inválido: {v!r}")
        return v

    @field_validator("prompt", "answer_key")
    @classmethod
    def _non_empty(cls, v: str, info: Any) -> str:
        return _strip_non_empty(v, info.field_name)

    @model_validator(mode="after")
    def _check_objective_contract(self) -> StudyItem:
        if self.type == ItemType.QUESTION:
            if self.options:
                if len(self.options) < 2:
                    raise ValueError("questão objetiva precisa de pelo menos 2 alternativas em options")
                if not self.correct_options:
                    raise ValueError("questão objetiva precisa de correct_options")
                for idx in self.correct_options:
                    if idx < 0 or idx >= len(self.options):
                        raise ValueError(f"correct_options contém índice inválido: {idx}")
                if len(set(self.correct_options)) != len(self.correct_options):
                    raise ValueError("correct_options não pode conter duplicatas")
                self.correct_options = sorted(self.correct_options)
            elif self.correct_options:
                raise ValueError("questão aberta (sem options) não pode ter correct_options")
        else:
            if self.options or self.correct_options:
                raise ValueError("apenas itens do tipo question podem ter options/correct_options")
        return self

    @property
    def is_objective(self) -> bool:
        return self.type == ItemType.QUESTION and len(self.options) >= 2 and bool(self.correct_options)


class ItensFile(DomainModel):
    schema_version: int = 1
    items: list[StudyItem] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Roadmap
# ---------------------------------------------------------------------------


class ModuleMeta(DomainModel):
    id: str
    title: str
    priority: Priority = Priority.B

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        if not is_valid_module_id(v):
            raise ValueError(f"id de módulo inválido: {v!r}")
        return v

    @field_validator("title")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        return _strip_non_empty(v, "title")


class Roadmap(DomainModel):
    schema_version: int = 1
    id: str
    title: str
    mode: StudyMode
    status: CourseStatus = CourseStatus.ACTIVE
    anchor: str = ""
    target_date: date | None = None
    daily_minutes: int = Field(default=30, ge=1)
    created_at: datetime
    modules: list[ModuleMeta] = Field(min_length=1)

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        if not is_valid_course_id(v):
            raise ValueError(f"id de curso inválido: {v!r}")
        return v

    @field_validator("title")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        return _strip_non_empty(v, "title")

    @model_validator(mode="after")
    def _unique_modules(self) -> Roadmap:
        ids = [m.id for m in self.modules]
        if len(set(ids)) != len(ids):
            raise ValueError("modules contém ids duplicados")
        return self

    def module_meta(self, module_id: str) -> ModuleMeta | None:
        for module in self.modules:
            if module.id == module_id:
                return module
        return None


# ---------------------------------------------------------------------------
# Rascunhos e avaliação produzidos pelo LLM
# ---------------------------------------------------------------------------


class DraftItem(DomainModel):
    type: ItemType
    prompt: str
    options: list[str] = Field(default_factory=list)
    correct_options: list[int] = Field(default_factory=list)
    answer_key: str
    explanation: str = ""
    tags: list[str] = Field(default_factory=list)

    @field_validator("prompt", "answer_key")
    @classmethod
    def _non_empty(cls, v: str, info: Any) -> str:
        return _strip_non_empty(v, info.field_name)

    @field_validator("options")
    @classmethod
    def _clean_options(cls, v: list[str]) -> list[str]:
        return [str(o).strip() for o in v]

    @model_validator(mode="after")
    def _check_question(self) -> DraftItem:
        if self.type == ItemType.QUESTION:
            if self.options:
                if len(self.options) < 2 or any(not o for o in self.options):
                    raise ValueError("question exige ao menos 2 alternativas não vazias em options")
                if not self.correct_options:
                    raise ValueError("question exige correct_options (índices 0-based)")
                for idx in self.correct_options:
                    if isinstance(idx, bool) or not isinstance(idx, int) or idx < 0 or idx >= len(self.options):
                        raise ValueError(f"correct_options contém índice inválido: {idx!r}")
                self.correct_options = sorted(set(self.correct_options))
            else:
                if self.correct_options:
                    raise ValueError("question aberta (sem options) não pode ter correct_options")
                self.options = []
                self.correct_options = []
        return self


class DraftModule(DomainModel):
    title: str
    priority: Priority = Priority.B
    rationale: str = ""
    items: list[DraftItem] = Field(min_length=1)

    @field_validator("title")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        return _strip_non_empty(v, "title")


class CourseDraft(DomainModel):
    title: str
    anchor: str
    blueprint_markdown: str
    modules: list[DraftModule] = Field(min_length=1, max_length=30)

    @field_validator("title", "anchor", "blueprint_markdown")
    @classmethod
    def _non_empty(cls, v: str, info: Any) -> str:
        return _strip_non_empty(v, info.field_name)


class GuideDraft(DomainModel):
    guide_markdown: str

    @field_validator("guide_markdown")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        return _strip_non_empty(v, "guide_markdown")


class Evaluation(DomainModel):
    quality: int = Field(ge=0, le=5)
    error_type: ErrorType = ErrorType.NONE
    feedback_markdown: str = ""
    gaps: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _coherent(self) -> Evaluation:
        if self.quality >= 3 and self.error_type != ErrorType.NONE:
            raise ValueError("error_type deve ser 'none' quando quality >= 3")
        if self.quality < 3 and self.error_type in (ErrorType.NONE,):
            raise ValueError("error_type deve ser lacuna, pegadinha ou atencao quando quality < 3")
        return self

    @property
    def correct(self) -> bool:
        return self.quality >= 3


# ---------------------------------------------------------------------------
# Tarefas (Manual Bridge e execução via API)
# ---------------------------------------------------------------------------


class Task(DomainModel):
    id: str
    kind: TaskKind
    prompt: str
    payload: dict[str, Any] = Field(default_factory=dict)
    course_id: str | None = None
    module_id: str | None = None
    created_at: datetime
    source: Literal["manual", "api"] = "manual"
    error: str | None = None
    draft_response: str | None = None

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        if not is_valid_task_id(v):
            raise ValueError(f"id de tarefa inválido: {v!r}")
        return v


# ---------------------------------------------------------------------------
# Histórico (eventos append-only em historico.jsonl)
# ---------------------------------------------------------------------------


class AttemptEvent(DomainModel):
    kind: Literal["attempt"] = "attempt"
    attempt_id: str
    ts: datetime
    course_id: str
    module_id: str
    item_id: str
    source: Literal["sessao", "simulado"] = "sessao"
    answer: str = ""
    correct: bool
    quality: int = Field(ge=0, le=5)
    error_type: ErrorType | None = None
    elapsed_seconds: float | None = Field(default=None, ge=0)
    simulado_id: str | None = None
    feedback: str | None = None
    knowledge_refs: list[str] = Field(default_factory=list)


class ClassificationEvent(DomainModel):
    kind: Literal["error_classified"] = "error_classified"
    attempt_id: str
    ts: datetime
    course_id: str
    module_id: str
    item_id: str
    error_type: ErrorType


# ---------------------------------------------------------------------------
# Simulados
# ---------------------------------------------------------------------------


class SimQuestion(DomainModel):
    module_id: str
    item_id: str
    selected: list[int] = Field(default_factory=list)
    answered: bool = False
    correct: bool | None = None
    error_type: ErrorType | None = None
    attempt_id: str | None = None

    @property
    def pending_classification(self) -> bool:
        return bool(self.answered and self.correct is False and self.error_type is None)


class SimScore(DomainModel):
    total: int
    answered: int
    skipped: int
    correct: int
    pct: float


class ModuleScore(DomainModel):
    module_id: str
    total: int
    answered: int
    correct: int


class SimuladoReport(DomainModel):
    schema_version: int = 1
    id: str
    course_id: str
    status: SimStatus = SimStatus.IN_PROGRESS
    started_at: datetime
    finished_at: datetime | None = None
    duration_minutes: int = Field(ge=1)
    time_exceeded: bool = False
    score: SimScore | None = None
    by_module: list[ModuleScore] = Field(default_factory=list)
    questions: list[SimQuestion] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        if not is_valid_simulado_id(v):
            raise ValueError(f"id de simulado inválido: {v!r}")
        return v


def composite_key(module_id: str, item_id: str) -> str:
    """Chave usada em formulários de simulado: ``module_id::item_id``."""
    return f"{module_id}::{item_id}"


# ---------------------------------------------------------------------------
# Base de conhecimento (V2): fontes, caderno, índice e consultas
# ---------------------------------------------------------------------------


def _clean_tags(values: list[str] | None) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in values or []:
        tag = " ".join(str(raw).split())
        key = tag.casefold()
        if tag and key not in seen:
            seen.add(key)
            result.append(tag[:40])
    return result


class SourceMeta(DomainModel):
    id: str
    course_id: str
    title: str
    kind: SourceKind = SourceKind.TEXTO
    filename_original: str | None = None
    section: str | None = None
    module_id: str | None = None
    order: int = 0
    video_url: str | None = None
    tags: list[str] = Field(default_factory=list)
    char_count: int = Field(default=0, ge=0)
    hash: str = ""
    created_at: datetime
    updated_at: datetime

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        if not is_valid_source_id(v):
            raise ValueError(f"id de fonte inválido: {v!r}")
        return v

    @field_validator("course_id")
    @classmethod
    def _valid_course(cls, v: str) -> str:
        if not is_valid_course_id(v):
            raise ValueError(f"course_id inválido: {v!r}")
        return v

    @field_validator("title")
    @classmethod
    def _non_empty_title(cls, v: str) -> str:
        value = _strip_non_empty(v, "title")
        return value if len(value) <= 160 else value[:159].rstrip() + "…"

    @field_validator("module_id")
    @classmethod
    def _valid_module(cls, v: str | None) -> str | None:
        if v in (None, ""):
            return None
        if not is_valid_module_id(v):
            raise ValueError(f"module_id inválido: {v!r}")
        return v

    @field_validator("section")
    @classmethod
    def _clean_section(cls, v: str | None) -> str | None:
        if v is None:
            return None
        value = " ".join(v.split())
        return value[:120] if value else None

    @field_validator("video_url")
    @classmethod
    def _valid_url(cls, v: str | None) -> str | None:
        if v in (None, ""):
            return None
        value = str(v).strip()
        if not (value.startswith("http://") or value.startswith("https://")) or len(value) > 1000:
            raise ValueError("video_url deve começar com http:// ou https://")
        return value

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        return _clean_tags(v)

    @field_validator("filename_original")
    @classmethod
    def _clean_filename(cls, v: str | None) -> str | None:
        if v in (None, ""):
            return None
        return str(v).replace("\\", "/").split("/")[-1][:200]


class FontesFile(DomainModel):
    schema_version: int = 1
    fontes: list[SourceMeta] = Field(default_factory=list)


class Note(DomainModel):
    id: str
    title: str
    kind: NoteKind = NoteKind.CONCEITO
    tags: list[str] = Field(default_factory=list)
    related: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    body: str = ""

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        if not is_valid_note_id(v):
            raise ValueError(f"id de nota inválido: {v!r}")
        return v

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        value = _strip_non_empty(v, "title")
        return value if len(value) <= 160 else value[:159].rstrip() + "…"

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        return _clean_tags(v)

    @field_validator("related")
    @classmethod
    def _related(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for value in v:
            value = str(value).strip()
            if not is_valid_note_id(value):
                raise ValueError(f"related inválido: {value!r}")
            if value not in out:
                out.append(value)
        return out

    @field_validator("sources")
    @classmethod
    def _sources(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for value in v:
            value = str(value).strip()
            if not is_valid_source_id(value):
                raise ValueError(f"sources inválido: {value!r}")
            if value not in out:
                out.append(value)
        return out


class Chunk(DomainModel):
    id: str
    doc_id: str
    doc_kind: DocKind
    title: str
    text: str
    heading: str = ""
    page: int | None = Field(default=None, ge=1)
    module_id: str | None = None
    section: str | None = None
    index: int = Field(default=0, ge=0)


class DocIndexInfo(DomainModel):
    hash: str
    doc_kind: DocKind
    title: str
    chunk_count: int = Field(ge=0)
    indexed_at: datetime


class IndexManifest(DomainModel):
    schema_version: int = 1
    course_id: str
    built_at: datetime
    embedding_model: str | None = None
    embedding_dim: int | None = Field(default=None, ge=1)
    docs: dict[str, DocIndexInfo] = Field(default_factory=dict)
    total_chunks: int = Field(default=0, ge=0)


class AnswerDraft(DomainModel):
    answer_markdown: str
    cited_refs: list[str] = Field(default_factory=list)

    @field_validator("answer_markdown")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        return _strip_non_empty(v, "answer_markdown")

    @field_validator("cited_refs")
    @classmethod
    def _refs(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for value in v:
            value = str(value).strip()
            if value and value not in out:
                out.append(value)
        return out


class ConsultaRecord(DomainModel):
    id: str
    ts: datetime
    course_id: str
    question: str
    answer_markdown: str
    cited_refs: list[str] = Field(default_factory=list)
    refs: list[dict[str, Any]] = Field(default_factory=list)
    mode_used: str = "lexical"
    warning: str | None = None

    @field_validator("id")
    @classmethod
    def _valid_id(cls, v: str) -> str:
        if not is_valid_consulta_id(v):
            raise ValueError(f"id de consulta inválido: {v!r}")
        return v
