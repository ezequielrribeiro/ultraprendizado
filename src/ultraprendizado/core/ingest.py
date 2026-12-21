"""Casos de uso de ingestão: aplicar um CourseDraft ao disco e montar payloads de IA."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from .models import (
    CourseDraft,
    ItemType,
    ModuleMeta,
    Priority,
    Roadmap,
    SRSState,
    StudyItem,
    StudyMode,
)
from .storage import Storage, item_id_prefix, slugify


def _parse_date(value: Any) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return date.fromisoformat(str(value))


def _truncate_title(title: str, limit: int = 120) -> str:
    title = " ".join((title or "").split())
    return title if len(title) <= limit else title[: limit - 1].rstrip() + "…"


def _unique_module_ids(titles: list[str]) -> list[str]:
    used: set[str] = set()
    ids: list[str] = []
    for index, title in enumerate(titles, start=1):
        base = f"{index:02d}-{slugify(title, max_length=40) or 'modulo'}"
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base}-{suffix}"
            suffix += 1
        used.add(candidate)
        ids.append(candidate)
    return ids


def apply_course_draft(
    storage: Storage,
    payload: dict[str, Any],
    draft: CourseDraft,
    *,
    now: datetime,
) -> str:
    """Cria a pasta do curso no layout local-first e devolve o ``course_id``."""
    mode = StudyMode(payload.get("mode", "skill"))
    title = _truncate_title(str(payload.get("title") or "").strip() or draft.title)
    anchor = (draft.anchor or "").strip() or str(payload.get("objective") or "").strip()
    daily_minutes = max(1, min(int(payload.get("daily_minutes") or 30), 480))
    target_date = _parse_date(payload.get("target_date"))

    module_ids = _unique_module_ids([module.title for module in draft.modules])
    modules_meta: list[ModuleMeta] = []
    modules_items: list[list[StudyItem]] = []

    for meta_id, draft_module in zip(module_ids, draft.modules, strict=True):
        modules_meta.append(
            ModuleMeta(
                id=meta_id, title=_truncate_title(draft_module.title, 100), priority=Priority(draft_module.priority)
            )
        )
        counters: dict[str, int] = {}
        items: list[StudyItem] = []
        for draft_item in draft_module.items:
            item_type = ItemType(draft_item.type)
            prefix = item_id_prefix(item_type)
            counters[prefix] = counters.get(prefix, 0) + 1
            item_id = f"{prefix}-{counters[prefix]:03d}"
            options = list(draft_item.options) if item_type == ItemType.QUESTION else []
            correct = list(draft_item.correct_options) if item_type == ItemType.QUESTION else []
            explanation = draft_item.explanation if isinstance(draft_item.explanation, str) else ""
            tags = [str(tag).strip() for tag in draft_item.tags if str(tag).strip()]
            items.append(
                StudyItem(
                    id=item_id,
                    type=item_type,
                    prompt=draft_item.prompt,
                    options=options,
                    correct_options=correct,
                    answer_key=draft_item.answer_key,
                    explanation=explanation,
                    tags=tags,
                    srs=SRSState(),
                    attempts=0,
                )
            )
        modules_items.append(items)

    with storage.ingest_lock:
        course_id = storage.unique_course_id(title)
        roadmap = Roadmap(
            id=course_id,
            title=title,
            mode=mode,
            anchor=anchor,
            target_date=target_date,
            daily_minutes=daily_minutes,
            created_at=now,
            modules=modules_meta,
        )
        created_dir = storage.course_dir(course_id)
        try:
            created_dir.mkdir(parents=True, exist_ok=False)
            storage.save_roadmap(roadmap)
            storage.write_blueprint(course_id, draft.blueprint_markdown)
            full_source = payload.get("source_text") or payload.get("material_text")
            if full_source:
                storage.write_source(course_id, str(full_source))
            for meta, items in zip(modules_meta, modules_items, strict=True):
                storage.save_items(course_id, meta.id, items)
        except BaseException:
            storage.remove_course_dir(course_id)
            raise
        return course_id


def build_guide_payload(
    roadmap: Roadmap, meta: ModuleMeta, blueprint: str | None, items: list[StudyItem]
) -> dict[str, Any]:
    return {
        "course_title": roadmap.title,
        "mode": roadmap.mode.value,
        "blueprint_markdown": blueprint or "",
        "module_title": meta.title,
        "module_priority": meta.priority.value,
        "module_id": meta.id,
        "items": [
            {
                "id": item.id,
                "type": item.type.value,
                "prompt": item.prompt,
                "answer_key": item.answer_key,
                "explanation": item.explanation,
            }
            for item in items
        ],
    }


def build_evaluation_payload(
    *,
    mode: StudyMode,
    item: StudyItem,
    student_answer: str,
    course_id: str,
    module_id: str,
    attempt_id: str,
    elapsed_seconds: float | None,
) -> dict[str, Any]:
    return {
        "course_id": course_id,
        "module_id": module_id,
        "item_id": item.id,
        "attempt_id": attempt_id,
        "answer": student_answer,
        "elapsed_seconds": elapsed_seconds,
        "mode": mode.value,
        "item_type": item.type.value,
        "prompt": item.prompt,
        "options": item.options,
        "answer_key": item.answer_key,
        "explanation": item.explanation,
        "student_answer": student_answer,
    }
