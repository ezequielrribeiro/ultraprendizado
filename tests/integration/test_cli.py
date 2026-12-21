import zipfile
from pathlib import Path

from typer.testing import CliRunner

from tests.conftest import exam_draft, make_course, skill_draft
from ultraprendizado.cli import app
from ultraprendizado.core.storage import Storage

runner = CliRunner()


def test_cli_help_lists_commands():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("start", "list", "backup"):
        assert command in result.output


def test_cli_list_empty_and_with_courses(tmp_path, monkeypatch, clock):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("ULTRAPRENDIZADO_DATA_DIR", str(data_dir))

    empty = runner.invoke(app, ["list"])
    assert empty.exit_code == 0
    assert "Nenhum curso encontrado" in empty.output

    storage = Storage(data_dir)
    exam_course = make_course(storage, clock, exam_draft(), mode="exam", title="Exam CLI")
    skill_course = make_course(storage, clock, skill_draft(), mode="skill", title="Skill CLI")

    listed = runner.invoke(app, ["list"])
    assert listed.exit_code == 0
    assert exam_course in listed.output and "Exam CLI" in listed.output
    assert skill_course in listed.output and "Skill CLI" in listed.output
    assert "exam" in listed.output and "skill" in listed.output
    assert "0 vencido(s)" in listed.output


def test_cli_backup_writes_zip(tmp_path, monkeypatch, clock):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("ULTRAPRENDIZADO_DATA_DIR", str(data_dir))
    storage = Storage(data_dir)
    course_id = make_course(storage, clock, exam_draft(), mode="exam", title="Exam CLI Backup")

    destination = tmp_path / "backups" / "meu-backup.zip"
    result = runner.invoke(app, ["backup", str(destination)])
    assert result.exit_code == 0, result.output
    assert "Backup salvo em" in result.output
    assert destination.exists()
    with zipfile.ZipFile(destination) as archive:
        assert f"cursos/{course_id}/roadmap.json" in archive.namelist()

    # destino é um diretório -> cria arquivo com timestamp dentro dele
    directory = tmp_path / "pasta-backup"
    directory.mkdir()
    result = runner.invoke(app, ["backup", str(directory)])
    assert result.exit_code == 0
    files = list(directory.glob("ultraprendizado-backup-*.zip"))
    assert len(files) == 1


def test_cli_list_handles_corrupted_course_gracefully(tmp_path, monkeypatch, clock):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("ULTRAPRENDIZADO_DATA_DIR", str(data_dir))
    storage = Storage(data_dir)
    course_id = make_course(storage, clock, exam_draft(), mode="exam", title="Exam Quebrado")
    (storage.course_dir(course_id) / "roadmap.json").write_text("{quebrado", encoding="utf-8")
    result = runner.invoke(app, ["list"])
    assert result.exit_code == 0
    assert course_id in result.output and "dados inválidos" in result.output


def test_cli_backup_rejects_unwritable_destination(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("ULTRAPRENDIZADO_DATA_DIR", str(data_dir))
    Storage(data_dir)
    blocker = tmp_path / "arquivo"
    blocker.write_text("não sou diretório", encoding="utf-8")
    result = runner.invoke(app, ["backup", str(blocker / "sub" / "b.zip")])
    assert result.exit_code != 0
    assert isinstance(Path(blocker).read_text(encoding="utf-8"), str)
