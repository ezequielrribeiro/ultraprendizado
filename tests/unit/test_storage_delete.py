"""Testes da exclusão definitiva de cursos e limpeza de tarefas órfãs."""

from __future__ import annotations

from datetime import datetime

import pytest

from tests.conftest import exam_draft, make_course, skill_draft
from ultraprendizado.core.models import Task, TaskKind
from ultraprendizado.core.storage import InvalidIdentifierError, NotFoundError


def _task(task_id: str, course_id: str | None, now: datetime) -> Task:
    return Task(
        id=task_id,
        kind=TaskKind.GUIDE,
        prompt="p",
        payload={"course_id": course_id} if course_id else {},
        course_id=course_id,
        created_at=now,
        source="manual",
    )


def test_delete_course_removes_only_target_directory(storage, clock):
    first = make_course(storage, clock, exam_draft("Curso Um"), mode="exam")
    second = make_course(storage, clock, skill_draft("Curso Dois"), mode="skill")
    assert storage.course_dir(first).exists() and storage.course_dir(second).exists()

    storage.delete_course(first)

    assert not storage.course_dir(first).exists()
    assert storage.course_dir(second).exists()
    assert storage.list_course_ids() == [second]


def test_delete_course_missing_and_invalid_identifiers(storage):
    with pytest.raises(NotFoundError):
        storage.delete_course("curso-que-nao-existe")
    with pytest.raises(InvalidIdentifierError):
        storage.delete_course("../fora")


def test_delete_tasks_for_course_removes_pending_tasks_only_for_that_course(storage, clock):
    now = clock.now()
    storage.save_task(_task("a" * 32, "curso-a", now))
    storage.save_task(_task("b" * 32, "curso-b", now))
    storage.save_task(_task("c" * 32, None, now))

    removed = storage.delete_tasks_for_course("curso-a")

    assert removed == 1
    remaining = {task.id for task in storage.list_tasks()}
    assert remaining == {"b" * 32, "c" * 32}
