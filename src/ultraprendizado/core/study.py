"""Serviço de estudo: filas, seleção de itens, correção, tentativas e caderno de erros."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from .models import (
    CLASSIFIABLE_ERRORS,
    ERROR_TYPE_LABELS,
    AttemptEvent,
    ClassificationEvent,
    ErrorType,
    ItemType,
    Priority,
    Roadmap,
    StudyItem,
    StudyMode,
    is_valid_attempt_id,
)
from .progress import CourseProgress, ModuleProgress, course_progress, is_due
from .srs import review
from .storage import DataCorruptionError, InvalidIdentifierError, NotFoundError, Storage, new_attempt_id

logger = logging.getLogger(__name__)

PRIORITY_RANK: dict[Priority, int] = {Priority.A: 0, Priority.B: 1, Priority.C: 2}


def default_now() -> datetime:
    return datetime.now().astimezone()


class StudyError(Exception):
    """Regra de negócio violada em uma operação de estudo."""


@dataclass
class DueEntry:
    course_id: str
    course_title: str
    module_id: str
    module_title: str
    priority: Priority
    item_id: str
    item_prompt: str
    item_type: ItemType
    due_date: date
    overdue_days: int


@dataclass
class NextBlock:
    course_id: str
    course_title: str
    mode: StudyMode
    module_id: str
    module_title: str
    priority: Priority
    progress: ModuleProgress


@dataclass
class TodayStats:
    attempts: int
    correct: int
    errors_classified: int


@dataclass
class AttemptOutcome:
    attempt_id: str
    course_id: str
    module_id: str
    item_id: str
    correct: bool
    quality: int
    error_type: ErrorType | None
    interval_days: int
    ease_factor: float
    reps: int
    due_date: date | None
    feedback: str | None = None
    source: str = "sessao"


# ---------------------------------------------------------------------------
# Helpers de formatação
# ---------------------------------------------------------------------------


def option_letter(index: int) -> str:
    if 0 <= index < 26:
        return chr(ord("A") + index)
    return str(index + 1)


def format_objective_answer(item: StudyItem, selected: list[int]) -> str:
    valid = sorted({idx for idx in selected if 0 <= idx < len(item.options)})
    if not valid:
        return "(sem resposta)"
    return "; ".join(f"{option_letter(idx)}) {item.options[idx]}" for idx in valid)


def _inline(text: str | None, limit: int = 600) -> str:
    collapsed = " ".join((text or "").split())
    if len(collapsed) > limit:
        collapsed = collapsed[: limit - 1].rstrip() + "…"
    return collapsed


def format_error_block(
    item: StudyItem,
    answer: str,
    error_type: ErrorType,
    ts: datetime,
    feedback: str | None = None,
) -> str:
    lines = [
        f"## {ts.strftime('%Y-%m-%d %H:%M')} — {item.id} ({error_type.value})",
        "",
        f"- **Enunciado:** {_inline(item.prompt)}",
        f"- **Sua resposta:** {_inline(answer) or '(sem resposta)'}",
        f"- **Resposta esperada:** {_inline(item.answer_key)}",
        f"- **Tipo de erro:** {ERROR_TYPE_LABELS.get(error_type, error_type.value)}",
    ]
    if feedback and feedback.strip():
        lines.append(f"- **Feedback:** {_inline(feedback, limit=1200)}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Serviço
# ---------------------------------------------------------------------------


class StudyService:
    def __init__(self, storage: Storage, now_fn: Callable[[], datetime] | None = None):
        self.storage = storage
        self._now_fn = now_fn or default_now

    # -- tempo --------------------------------------------------------------

    def now(self) -> datetime:
        return self._now_fn()

    def today(self) -> date:
        return self.now().date()

    # -- leitura de curso ---------------------------------------------------

    def _require_module(self, roadmap: Roadmap, module_id: str) -> None:
        if roadmap.module_meta(module_id) is None:
            raise NotFoundError(f"módulo não encontrado: {module_id}")

    def load_roadmap(self, course_id: str) -> Roadmap:
        return self.storage.load_roadmap(course_id)

    def get_item(self, course_id: str, module_id: str, item_id: str) -> StudyItem:
        with self.storage.lock(course_id):
            roadmap = self.storage.load_roadmap(course_id)
            self._require_module(roadmap, module_id)
            items = self.storage.load_items(course_id, module_id)
            for item in items:
                if item.id == item_id:
                    return item
        raise NotFoundError(f"item não encontrado: {item_id}")

    def course_progress(self, roadmap: Roadmap, today: date | None = None) -> CourseProgress:
        today = _as_date(today) or self.today()
        items = self.storage.load_all_items(roadmap.id, roadmap)
        guides = self.storage.list_guide_modules(roadmap.id, roadmap)
        return course_progress(roadmap, items, today, guides)

    # -- filas --------------------------------------------------------------

    def get_next_item(self, course_id: str, module_id: str, item_id: str | None = None) -> StudyItem | None:
        """Próximo item: vencido mais atrasado, depois inédito; ou item explícito."""
        with self.storage.lock(course_id):
            roadmap = self.storage.load_roadmap(course_id)
            self._require_module(roadmap, module_id)
            items = self.storage.load_items(course_id, module_id)
            if item_id is not None:
                for item in items:
                    if item.id == item_id:
                        return item
                raise NotFoundError(f"item não encontrado: {item_id}")
            today = self.today()
            due = [(item.srs.due_date or today, idx, item) for idx, item in enumerate(items) if is_due(item, today)]
            if due:
                due.sort(key=lambda entry: (entry[0], entry[1]))
                return due[0][2]
            for item in items:
                if item.attempts == 0:
                    return item
            return None

    def due_overview(self, today: date | None = None, limit: int = 10) -> tuple[list[DueEntry], int]:
        today = _as_date(today) or self.today()
        entries: list[tuple[tuple, DueEntry]] = []
        for course_id, roadmap, _error in self.storage.iter_courses():
            if roadmap is None or roadmap.status.value != "active":
                continue
            for module_index, meta in enumerate(roadmap.modules):
                try:
                    items = self.storage.load_items(course_id, meta.id)
                except DataCorruptionError as exc:
                    logger.warning("módulo ignorado na fila de vencidos: %s", exc)
                    continue
                for item_index, item in enumerate(items):
                    if is_due(item, today):
                        due_date = item.srs.due_date or today
                        entry = DueEntry(
                            course_id=course_id,
                            course_title=roadmap.title,
                            module_id=meta.id,
                            module_title=meta.title,
                            priority=meta.priority,
                            item_id=item.id,
                            item_prompt=_inline(item.prompt, limit=160),
                            item_type=item.type,
                            due_date=due_date,
                            overdue_days=max(0, (today - due_date).days),
                        )
                        key = (due_date, PRIORITY_RANK[meta.priority], course_id, module_index, item_index)
                        entries.append((key, entry))
        entries.sort(key=lambda pair: pair[0])
        total = len(entries)
        return [entry for _, entry in entries[:limit]], total

    def next_blocks(self, today: date | None = None) -> list[NextBlock]:
        today = _as_date(today) or self.today()
        blocks: list[NextBlock] = []
        for course_id, roadmap, _error in self.storage.iter_courses():
            if roadmap is None or roadmap.status.value != "active":
                continue
            try:
                progress = self.course_progress(roadmap, today)
            except DataCorruptionError as exc:
                logger.warning("curso ignorado em próximo bloco: %s", exc)
                continue
            for meta, module_progress in zip(roadmap.modules, progress.modules, strict=True):
                if module_progress.status.value != "done":
                    blocks.append(
                        NextBlock(
                            course_id=course_id,
                            course_title=roadmap.title,
                            mode=roadmap.mode,
                            module_id=meta.id,
                            module_title=meta.title,
                            priority=meta.priority,
                            progress=module_progress,
                        )
                    )
                    break
        return blocks

    def stats_today(self, today: date | None = None) -> TodayStats:
        today = _as_date(today) or self.today()
        attempts = correct = classified = 0
        for course_id in self.storage.list_course_ids():
            try:
                events = self.storage.read_history(course_id)
            except (DataCorruptionError, InvalidIdentifierError):
                continue
            for event in events:
                raw_ts = event.get("ts")
                if not isinstance(raw_ts, str):
                    continue
                try:
                    event_day = datetime.fromisoformat(raw_ts).date()
                except ValueError:
                    continue
                if event_day != today:
                    continue
                kind = event.get("kind", "attempt")
                if kind == "attempt":
                    attempts += 1
                    if event.get("correct") is True:
                        correct += 1
                elif kind == "error_classified":
                    classified += 1
        return TodayStats(attempts=attempts, correct=correct, errors_classified=classified)

    # -- histórico ----------------------------------------------------------

    def find_attempt(self, course_id: str, attempt_id: str) -> dict | None:
        if not is_valid_attempt_id(attempt_id):
            return None
        for event in reversed(self.storage.read_history(course_id)):
            if event.get("kind", "attempt") == "attempt" and event.get("attempt_id") == attempt_id:
                return event
        return None

    def find_attempt_globally(self, attempt_id: str) -> tuple[str, dict] | None:
        if not is_valid_attempt_id(attempt_id):
            return None
        for course_id in self.storage.list_course_ids():
            try:
                event = self.find_attempt(course_id, attempt_id)
            except (DataCorruptionError, InvalidIdentifierError):
                continue
            if event is not None:
                return course_id, event
        return None

    def classification_for(self, course_id: str, attempt_id: str) -> str | None:
        """Tipo de erro do evento ``error_classified`` de uma tentativa, se existir."""
        for event in reversed(self.storage.read_history(course_id)):
            if event.get("kind") == "error_classified" and event.get("attempt_id") == attempt_id:
                value = event.get("error_type")
                return value if isinstance(value, str) else None
        return None

    def has_classification(self, course_id: str, attempt_id: str) -> bool:
        return self.classification_for(course_id, attempt_id) is not None

    # -- correção -----------------------------------------------------------

    @staticmethod
    def grade_objective(item: StudyItem, selected: list[int]) -> bool:
        if not item.is_objective:
            raise StudyError("item não é uma questão objetiva")
        if not selected or len(selected) != len(set(selected)):
            raise StudyError("seleção de alternativas inválida")
        for idx in selected:
            if isinstance(idx, bool) or not isinstance(idx, int) or idx < 0 or idx >= len(item.options):
                raise StudyError("seleção de alternativas inválida")
        return set(selected) == set(item.correct_options)

    # -- aplicação de tentativas -------------------------------------------

    def apply_attempt(
        self,
        course_id: str,
        module_id: str,
        item_id: str,
        *,
        answer_text: str,
        correct: bool,
        quality: int,
        error_type: ErrorType | None = None,
        feedback: str | None = None,
        elapsed_seconds: float | None = None,
        source: str = "sessao",
        attempt_id: str | None = None,
        simulado_id: str | None = None,
        ts: datetime | None = None,
        knowledge_refs: list[str] | None = None,
    ) -> AttemptOutcome:
        """Aplica uma tentativa: SM-2, agregados, histórico e (exam) caderno de erros."""
        if source not in ("sessao", "simulado"):
            raise StudyError("origem de tentativa inválida")
        if not 0 <= quality <= 5:
            raise StudyError("qualidade deve estar entre 0 e 5")
        if correct != (quality >= 3):
            raise StudyError("resultado incoerente com a qualidade informada")
        if correct and error_type not in (None, ErrorType.NONE):
            raise StudyError("acerto não pode ter tipo de erro")
        if error_type is not None and error_type != ErrorType.NONE and error_type not in CLASSIFIABLE_ERRORS:
            raise StudyError("tipo de erro inválido")
        if error_type == ErrorType.NONE and quality < 3:
            error_type = None
        if correct:
            error_type = ErrorType.NONE
        if attempt_id is not None and not is_valid_attempt_id(attempt_id):
            raise StudyError("attempt_id inválido")
        if elapsed_seconds is not None:
            elapsed_seconds = max(0.0, min(float(elapsed_seconds), 24 * 3600.0))
        ts = ts or self.now()
        provided_attempt_id = attempt_id
        attempt_id = attempt_id or new_attempt_id()

        with self.storage.lock(course_id):
            roadmap = self.storage.load_roadmap(course_id)
            self._require_module(roadmap, module_id)
            items = self.storage.load_items(course_id, module_id)
            index = _item_index(items, item_id)
            item = items[index]

            if provided_attempt_id is not None:
                existing = self.find_attempt(course_id, provided_attempt_id)
                if existing is not None:
                    if existing.get("module_id") != module_id or existing.get("item_id") != item_id:
                        raise StudyError("attempt_id já utilizado em outro item")
                    raw_error = existing.get("error_type")
                    try:
                        existing_error = ErrorType(raw_error) if raw_error else None
                    except ValueError:
                        existing_error = None
                    raw_feedback = existing.get("feedback")
                    return AttemptOutcome(
                        attempt_id=provided_attempt_id,
                        course_id=course_id,
                        module_id=module_id,
                        item_id=item_id,
                        correct=bool(existing.get("correct")),
                        quality=int(existing.get("quality", 0)),
                        error_type=existing_error,
                        interval_days=item.srs.interval_days,
                        ease_factor=item.srs.ease_factor,
                        reps=item.srs.reps,
                        due_date=item.srs.due_date,
                        feedback=raw_feedback if isinstance(raw_feedback, str) else feedback,
                        source=str(existing.get("source", source)),
                    )

            new_srs = review(item.srs, quality, ts)
            attempts = item.attempts + 1
            avg_time = item.avg_time_seconds
            if elapsed_seconds is not None:
                if avg_time is None or item.attempts == 0:
                    avg_time = round(elapsed_seconds, 2)
                else:
                    avg_time = round((avg_time * item.attempts + elapsed_seconds) / attempts, 2)

            last_error = item.last_error_type
            if quality < 3 and error_type not in (None, ErrorType.NONE):
                last_error = error_type  # type: ignore[assignment]

            updated = item.model_copy(
                update={
                    "srs": new_srs,
                    "attempts": attempts,
                    "avg_time_seconds": avg_time,
                    "last_error_type": last_error,
                }
            )
            items[index] = updated
            self.storage.save_items(course_id, module_id, items)

            event = AttemptEvent(
                attempt_id=attempt_id,
                ts=ts,
                course_id=course_id,
                module_id=module_id,
                item_id=item_id,
                source=source,  # type: ignore[arg-type]
                answer=answer_text,
                correct=correct,
                quality=quality,
                error_type=error_type,
                elapsed_seconds=elapsed_seconds,
                simulado_id=simulado_id,
                feedback=feedback,
                knowledge_refs=[str(ref) for ref in (knowledge_refs or []) if str(ref).strip()],
            )
            self.storage.append_history(course_id, event.model_dump(mode="json"))

            if (
                roadmap.mode == StudyMode.EXAM
                and source == "sessao"
                and quality < 3
                and error_type not in (None, ErrorType.NONE)
            ):
                block = format_error_block(item, answer_text, error_type, ts, feedback)  # type: ignore[arg-type]
                self.storage.append_erros(course_id, module_id, block)

            return AttemptOutcome(
                attempt_id=attempt_id,
                course_id=course_id,
                module_id=module_id,
                item_id=item_id,
                correct=correct,
                quality=quality,
                error_type=error_type,
                interval_days=new_srs.interval_days,
                ease_factor=new_srs.ease_factor,
                reps=new_srs.reps,
                due_date=new_srs.due_date,
                feedback=feedback,
                source=source,
            )

    # -- classificação de erros --------------------------------------------

    def classify_error(
        self,
        *,
        course_id: str,
        module_id: str,
        item_id: str,
        attempt_id: str,
        error_type: ErrorType | str,
        ts: datetime | None = None,
    ) -> ClassificationEvent:
        try:
            error = ErrorType(error_type)
        except ValueError as exc:
            raise StudyError("tipo de erro inválido") from exc
        if error not in CLASSIFIABLE_ERRORS:
            raise StudyError("escolha entre lacuna, pegadinha ou atencao")
        if not is_valid_attempt_id(attempt_id):
            raise StudyError("attempt_id inválido")
        ts = ts or self.now()
        with self.storage.lock(course_id):
            roadmap = self.storage.load_roadmap(course_id)
            self._require_module(roadmap, module_id)
            items = self.storage.load_items(course_id, module_id)
            index = _item_index(items, item_id)
            item = items[index]
            attempt = self.find_attempt(course_id, attempt_id)
            if attempt is None:
                raise NotFoundError(f"tentativa não encontrada: {attempt_id}")
            if attempt.get("module_id") != module_id or attempt.get("item_id") != item_id:
                raise StudyError("tentativa não corresponde ao item informado")
            if attempt.get("correct") is True:
                raise StudyError("não é possível classificar erro em um acerto")
            if attempt.get("error_type") is not None or self.has_classification(course_id, attempt_id):
                raise StudyError("esta tentativa já foi classificada")

            updated = item.model_copy(update={"last_error_type": error})
            items[index] = updated
            self.storage.save_items(course_id, module_id, items)

            event = ClassificationEvent(
                attempt_id=attempt_id,
                ts=ts,
                course_id=course_id,
                module_id=module_id,
                item_id=item_id,
                error_type=error,
            )
            self.storage.append_history(course_id, event.model_dump(mode="json"))

            if roadmap.mode == StudyMode.EXAM:
                block = format_error_block(
                    item,
                    str(attempt.get("answer", "")),
                    error,
                    ts,
                    attempt.get("feedback"),
                )
                self.storage.append_erros(course_id, module_id, block)
            return event


def _item_index(items: list[StudyItem], item_id: str) -> int:
    for idx, item in enumerate(items):
        if item.id == item_id:
            return idx
    raise NotFoundError(f"item não encontrado: {item_id}")


def _as_date(value: date | datetime | None) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    return value
