import io
import json
import zipfile
from datetime import datetime, timedelta

import pytest

from tests.conftest import FrozenClock, exam_draft, make_course, skill_draft
from ultraprendizado.core.models import Task, TaskKind
from ultraprendizado.core.storage import (
    DataCorruptionError,
    InvalidIdentifierError,
    NotFoundError,
    Storage,
    append_jsonl,
    atomic_write_json,
    slugify,
)


def test_slugify_handles_accents_symbols_reserved_and_length():
    assert slugify("Computação em Nuvem — AWS!") == "computacao-em-nuvem-aws"
    assert slugify("  Olá,   Mundo  ") == "ola-mundo"
    assert slugify("CON") == "con-curso"
    assert slugify("") == ""
    assert slugify("!!!") == ""
    long_slug = slugify("palavra " * 30, max_length=20)
    assert len(long_slug) <= 20 and not long_slug.endswith("-")


def test_atomic_write_leaves_no_temp_files(tmp_path):
    target = tmp_path / "sub" / "dados.json"
    atomic_write_json(target, {"a": 1, "texto": "ção"})
    assert json.loads(target.read_text(encoding="utf-8")) == {"a": 1, "texto": "ção"}
    leftovers = [p.name for p in target.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_slug_collision_gets_numeric_suffix(storage, clock):
    first = make_course(storage, clock, exam_draft("Curso Teste"), mode="exam")
    second = make_course(storage, clock, exam_draft("Curso Teste"), mode="exam")
    third = make_course(storage, clock, exam_draft("Curso Teste"), mode="exam")
    assert (first, second, third) == ("curso-teste", "curso-teste-2", "curso-teste-3")


def test_course_layout_ids_and_files(storage, clock):
    course_id = make_course(
        storage, clock, skill_draft(), mode="skill", title="Meu Curso", material_text="material de origem"
    )
    assert course_id == "meu-curso"
    base = storage.course_dir(course_id)
    assert (base / "roadmap.json").exists()
    assert (base / "00-blueprint.md").exists()
    assert (base / "fonte.md").read_text(encoding="utf-8") == "material de origem"
    roadmap = storage.load_roadmap(course_id)
    assert roadmap.mode.value == "skill"
    assert roadmap.title == "Meu Curso"
    assert [m.id for m in roadmap.modules] == ["01-fundamentos", "02-arquivos"]
    assert [m.priority.value for m in roadmap.modules] == ["A", "B"]

    first = storage.load_items(course_id, "01-fundamentos")
    assert [i.id for i in first] == ["c-001", "f-001", "fc-001", "fc-002"]
    assert [i.type.value for i in first] == ["challenge", "feynman", "flashcard", "flashcard"]
    assert first[0].answer_key.startswith("Usa slicing")
    assert first[0].srs.reps == 0 and first[0].srs.due_date is None and first[0].attempts == 0

    second = storage.load_items(course_id, "02-arquivos")
    assert [i.id for i in second] == ["c-001", "f-001", "fc-001"]


def test_exam_draft_creates_objective_questions_with_ids_per_module(storage, clock):
    course_id = make_course(storage, clock, exam_draft(), mode="exam")
    roadmap = storage.load_roadmap(course_id)
    assert [m.id for m in roadmap.modules] == ["01-fundamentos-e-arquitetura", "02-seguranca"]
    for module in roadmap.modules:
        items = storage.load_items(course_id, module.id)
        assert [i.id for i in items] == ["q-001", "q-002", "q-003", "q-004"]
        assert all(i.is_objective for i in items)


def test_source_material_is_saved_to_fonte_md(storage, clock):
    full_text = "conteúdo integral do material " * 20
    course_id = make_course(storage, clock, skill_draft(), mode="skill", material_text=full_text)
    assert storage.read_source(course_id) == full_text


def test_corrupted_json_and_schema_raise_data_corruption(storage, clock):
    course_id = make_course(storage, clock, exam_draft(), mode="exam")
    roadmap_path = storage.course_dir(course_id) / "roadmap.json"
    roadmap_path.write_text("{ isto não é json", encoding="utf-8")
    with pytest.raises(DataCorruptionError) as exc_info:
        storage.load_roadmap(course_id)
    assert "roadmap.json" in str(exc_info.value)

    roadmap_path.write_text(json.dumps({"id": course_id, "title": "X"}), encoding="utf-8")
    with pytest.raises(DataCorruptionError) as exc_info:
        storage.load_roadmap(course_id)
    assert "Dados inválidos" in str(exc_info.value)


def test_missing_course_raises_not_found(storage):
    with pytest.raises(NotFoundError):
        storage.load_roadmap("nao-existe")


@pytest.mark.parametrize(
    "bad_id",
    ["../fora", "..", "MAIUSCULO", "com espaço", "a/b", "a\\b", "", "-comeca", "termina-", "a" * 200, "a__b", "a.b"],
)
def test_invalid_identifiers_are_rejected_before_touching_the_filesystem(storage, bad_id):
    with pytest.raises(InvalidIdentifierError):
        storage.course_dir(bad_id)
    with pytest.raises(InvalidIdentifierError):
        storage.lock(bad_id)


def test_module_and_task_identifiers_are_validated(storage):
    make_course(storage, FrozenClock(), exam_draft(), mode="exam")
    with pytest.raises(InvalidIdentifierError):
        storage.module_dir("certificacao-exemplo", "../../fora")
    with pytest.raises(InvalidIdentifierError):
        storage.module_dir("certificacao-exemplo", "1-curto")
    with pytest.raises(InvalidIdentifierError):
        storage.load_task("../../etc/passwd")
    with pytest.raises(InvalidIdentifierError):
        storage.load_task("g" * 32)
    with pytest.raises(NotFoundError):
        storage.load_task("0" * 32)


def test_history_append_and_tolerant_read(storage, clock):
    course_id = make_course(storage, clock, exam_draft(), mode="exam")
    storage.append_history(course_id, {"kind": "attempt", "attempt_id": "a" * 32, "ts": clock.now().isoformat()})
    history_path = storage.course_dir(course_id) / "historico.jsonl"
    with history_path.open("a", encoding="utf-8") as handle:
        handle.write("linha corrompida\n\n")
    append_jsonl(history_path, {"kind": "error_classified", "attempt_id": "a" * 32})
    events = storage.read_history(course_id)
    assert [e["kind"] for e in events] == ["attempt", "error_classified"]


def test_read_history_returns_empty_when_file_absent(storage, clock):
    course_id = make_course(storage, clock, exam_draft(), mode="exam")
    assert storage.read_history(course_id) == []


def test_markdown_files_guide_erros_blueprint(storage, clock):
    course_id = make_course(storage, clock, exam_draft(), mode="exam")
    assert storage.read_blueprint(course_id).startswith("# Certificação Exemplo")
    assert storage.read_guide(course_id, "01-fundamentos-e-arquitetura") is None
    assert storage.list_guide_modules(course_id, storage.load_roadmap(course_id)) == set()
    storage.write_guide(course_id, "01-fundamentos-e-arquitetura", "## Guia\n\nConteúdo")
    assert storage.read_guide(course_id, "01-fundamentos-e-arquitetura").startswith("## Guia")
    assert storage.list_guide_modules(course_id, storage.load_roadmap(course_id)) == {"01-fundamentos-e-arquitetura"}

    assert storage.read_erros(course_id, "01-fundamentos-e-arquitetura") is None
    storage.append_erros(course_id, "01-fundamentos-e-arquitetura", "## 2026-01-10 09:00 — q-001 (lacuna)\n\n- bloco 1")
    storage.append_erros(
        course_id, "01-fundamentos-e-arquitetura", "## 2026-01-11 09:00 — q-002 (pegadinha)\n\n- bloco 2"
    )
    erros = storage.read_erros(course_id, "01-fundamentos-e-arquitetura")
    assert erros.count("# Caderno de erros") == 1
    assert "bloco 1" in erros and "bloco 2" in erros
    assert erros.index("bloco 1") < erros.index("bloco 2")


def test_task_persistence_and_ttl_cleanup(storage, clock):
    now = clock.now()

    def make_task(task_id: str, created_at: datetime) -> Task:
        return Task(
            id=task_id,
            kind=TaskKind.COURSE_DRAFT,
            prompt="p",
            payload={"x": 1},
            created_at=created_at,
        )

    old = make_task("a" * 32, now - timedelta(days=8))
    fresh = make_task("b" * 32, now - timedelta(days=1))
    storage.save_task(old)
    storage.save_task(fresh)
    assert {t.id for t in storage.list_tasks()} == {old.id, fresh.id}
    removed = storage.cleanup_expired_tasks(7, now)
    assert removed == 1
    assert [t.id for t in storage.list_tasks()] == [fresh.id]
    storage.delete_task(fresh.id)
    storage.delete_task(fresh.id)  # idempotente
    assert storage.list_tasks() == []


def test_task_payload_roundtrip(storage, clock):
    task = Task(
        id="c" * 32,
        kind=TaskKind.EVALUATION,
        prompt="avalie",
        payload={"course_id": "curso", "answer": "texto ç"},
        course_id="curso",
        module_id="01-mod",
        created_at=clock.now(),
    )
    storage.save_task(task)
    loaded = storage.load_task(task.id)
    assert loaded.payload["answer"] == "texto ç"
    assert loaded.kind == TaskKind.EVALUATION


def test_export_zip_contains_courses_and_can_be_restored(storage, clock, tmp_path):
    course_id = make_course(storage, clock, skill_draft(), mode="skill")
    storage.write_guide(course_id, "01-fundamentos", "# Guia")
    data = storage.export_zip()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = set(archive.namelist())
        assert f"cursos/{course_id}/roadmap.json" in names
        assert f"cursos/{course_id}/00-blueprint.md" in names
        assert f"cursos/{course_id}/modulos/01-fundamentos/itens.json" in names
        assert f"cursos/{course_id}/modulos/01-fundamentos/guia-enxuto.md" in names
        assert not any(name.endswith(".tmp") for name in names)
        archive.extractall(tmp_path / "restaurado")
    restored = Storage(tmp_path / "restaurado")
    assert restored.load_roadmap(course_id).title == "Python na prática"
    assert len(restored.load_items(course_id, "01-fundamentos")) == 4


def test_empty_data_zip_is_valid(storage):
    with zipfile.ZipFile(io.BytesIO(storage.export_zip())) as archive:
        assert archive.namelist() == ["cursos/"]


def test_list_simulados_ignores_corrupted_files(storage, clock):
    course_id = make_course(storage, clock, exam_draft(), mode="exam")
    sim_dir = storage.course_dir(course_id) / "simulados"
    sim_dir.mkdir(parents=True, exist_ok=True)
    (sim_dir / "2026-01-10-090000.json").write_text("{quebrado", encoding="utf-8")
    assert storage.list_simulados(course_id) == []


def test_iter_courses_survives_folder_without_roadmap(storage, clock):
    valid = make_course(storage, clock, exam_draft(), mode="exam")
    empty = storage.cursos_dir / "sem-roadmap"
    empty.mkdir(parents=True)
    items = list(storage.iter_courses())
    by_id = {cid: (roadmap, error) for cid, roadmap, error in items}
    assert set(by_id) == {valid, "sem-roadmap"}
    assert by_id[valid][0] is not None and by_id[valid][1] is None
    assert by_id["sem-roadmap"][0] is None and isinstance(by_id["sem-roadmap"][1], NotFoundError)
