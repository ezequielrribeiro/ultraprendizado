"""Testes do módulo de atualização (manifesto, hash, previous e delegação Windows)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from ultraprendizado import __version__, update


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_bundle(tmp_path: Path, version: str = "9.9.9", *, wheel_bytes: bytes = b"wheel"):
    bundle = tmp_path / f"bundle-{version}"
    bundle.mkdir()
    wheel_name = f"ultraprendizado-{version}-py3-none-any.whl"
    wheel = bundle / wheel_name
    wheel.write_bytes(wheel_bytes)
    installer_bytes = b"# installer"
    installer = bundle / "install.ps1"
    installer.write_bytes(installer_bytes)
    manifest = {
        "schema": 1,
        "version": version,
        "python": "3.12",
        "installer": "install.ps1",
        "installer_sha256": _sha(installer_bytes),
        "core": {"wheel": wheel_name, "sha256": _sha(wheel_bytes)},
    }
    (bundle / "release.json").write_text(json.dumps(manifest), encoding="utf-8")
    return bundle, manifest


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    import os

    for key in list(os.environ):
        if key.startswith("ULTRAPRENDIZADO_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ULTRAPRENDIZADO_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def test_load_manifest_local_and_validation(tmp_path):
    bundle, manifest = _make_bundle(tmp_path)
    data, base = update.load_manifest(str(bundle))
    assert data["version"] == "9.9.9"
    assert Path(base) == bundle
    data_from_file, base_from_file = update.load_manifest(str(bundle / "release.json"))
    assert data_from_file["version"] == "9.9.9"
    assert Path(base_from_file) == bundle

    with pytest.raises(update.UpdateError):
        update.load_manifest("http://example.com/release.json")
    with pytest.raises(update.UpdateError):
        update._validate_manifest({"version": "", "core": {"wheel": "a.whl", "sha256": "x"}})
    with pytest.raises(update.UpdateError):
        update._validate_manifest({"version": "1.0", "core": {"wheel": "../evil.whl", "sha256": "x"}})
    with pytest.raises(update.UpdateError):
        update._validate_manifest({"version": "1.0", "core": {"wheel": "ok.whl"}})


def test_download_bundle_copies_verifies_and_rejects_bad_hash(tmp_path, _home):
    bundle, manifest = _make_bundle(tmp_path)
    folder, wheel, installer = update.download_bundle(manifest, str(bundle))
    assert folder == _home / "updates" / "9.9.9"
    assert wheel.is_file() and wheel.read_bytes() == b"wheel"
    assert installer is not None and installer.is_file()
    assert (folder / "release.json").is_file()

    bad = dict(manifest)
    bad["core"] = {"wheel": manifest["core"]["wheel"], "sha256": "0" * 64}
    with pytest.raises(update.UpdateError, match="hash inválido"):
        update.download_bundle(bad, str(bundle))


def test_save_previous_copies_bundle_and_rollback_bundle(tmp_path, _home):
    current = _home / "updates" / __version__
    current.mkdir(parents=True)
    (current / "release.json").write_text(json.dumps({"version": __version__}), encoding="utf-8")
    (current / "ultraprendizado-x.whl").write_bytes(b"old")
    (current / "install.ps1").write_bytes(b"# old")
    assert update.save_previous(__version__) is True
    previous = _home / "updates" / "previous"
    assert (previous / "release.json").is_file()
    assert (previous / "ultraprendizado-x.whl").read_bytes() == b"old"
    assert (previous / "install.ps1").is_file()

    new_folder = _home / "updates" / "9.9.9"
    new_folder.mkdir(parents=True)
    assert update.save_previous(__version__, new_folder) is True
    assert update.save_previous(__version__, current) is False
    assert update.save_previous("inexistente") is False


def test_run_update_check_and_up_to_date(tmp_path, capsys):
    bundle, _manifest = _make_bundle(tmp_path, "9.9.9")
    assert update.run_update(check=True, source=str(bundle)) == 2
    assert "disponível: 9.9.9" in capsys.readouterr().out

    same, _ = _make_bundle(tmp_path, __version__)
    assert update.run_update(check=True, source=str(same)) == 0
    assert "atual:" in capsys.readouterr().out
    assert update.run_update(source=str(same)) == 0
    assert "já está atualizado" in capsys.readouterr().out


def test_run_update_mismatch_and_dry_run(tmp_path, capsys):
    bundle, _manifest = _make_bundle(tmp_path, "9.9.9")
    assert update.run_update(version="0.0.1", source=str(bundle)) == 1
    assert "aponta 9.9.9" in capsys.readouterr().out
    assert update.run_update(dry_run=True, source=str(bundle)) == 0
    assert "atualizaria" in capsys.readouterr().out
    assert not (_home_path() / "updates" / "9.9.9").exists()


def _home_path() -> Path:
    import os

    return Path(os.environ["ULTRAPRENDIZADO_HOME"])


def test_run_update_in_process_calls_install_and_doctor(tmp_path, monkeypatch, capsys):
    bundle, _manifest = _make_bundle(tmp_path, "9.9.9")
    calls: list[tuple] = []
    monkeypatch.setattr(update, "_needs_windows_delegate", lambda **kwargs: False)
    monkeypatch.setattr(update, "embeddings_installed", lambda: True)
    monkeypatch.setattr(
        update,
        "_run_uv_tool_install",
        lambda wheel, manifest, embeddings=False: calls.append(("install", wheel, embeddings)),
    )
    monkeypatch.setattr(update, "_run_doctor", lambda: calls.append(("doctor",)))
    assert update.run_update(source=str(bundle)) == 0
    out = capsys.readouterr().out
    assert "atualizado para 9.9.9" in out
    assert calls[0][0] == "install"
    assert calls[0][1].is_file() and calls[0][1].name.endswith(".whl")
    assert calls[0][2] is True
    assert calls[1] == ("doctor",)


def test_run_update_rollback_uses_previous_bundle(tmp_path, monkeypatch, capsys):
    previous = _home_path() / "updates" / "previous"
    previous.mkdir(parents=True)
    (previous / "release.json").write_text(json.dumps({"version": "0.1.0"}), encoding="utf-8")
    wheel = previous / "ultraprendizado-0.1.0-py3-none-any.whl"
    wheel.write_bytes(b"old")
    calls: list[tuple] = []
    monkeypatch.setattr(update, "_needs_windows_delegate", lambda **kwargs: False)
    monkeypatch.setattr(update, "embeddings_installed", lambda: False)
    monkeypatch.setattr(
        update,
        "_run_uv_tool_install",
        lambda w, manifest, embeddings=False: calls.append((w, embeddings)),
    )
    monkeypatch.setattr(update, "_run_doctor", lambda: None)
    assert update.run_update(rollback=True) == 0
    assert "rollback para 0.1.0" in capsys.readouterr().out
    assert calls == [(wheel, False)]


def test_delegate_command_includes_update_flags(tmp_path):
    installer = tmp_path / "install.ps1"
    folder = tmp_path / "bundle"
    command = update._delegate_command(installer, folder, version="9.9.9", embeddings=True)
    assert command[0] == "powershell"
    assert "-Update" in command and "-File" in command
    assert "-From" in command and str(folder) in command
    assert "-Version" in command and "9.9.9" in command
    assert "-Embeddings" in command


def test_windows_delegate_spawns_installer_and_reads_log(tmp_path, monkeypatch, capsys):
    bundle, manifest = _make_bundle(tmp_path, "9.9.9")
    installer = bundle / "install.ps1"
    spawned: list[dict] = []

    class FakeProcess:
        pid = 4242

        def __init__(self, command, **kwargs):
            spawned.append({"command": command, "kwargs": kwargs})
            handle = kwargs["stdout"]
            handle.write("instalador ok\n")
            handle.flush()

        def poll(self):
            return 0

    monkeypatch.setattr(update.subprocess, "Popen", FakeProcess)
    code = update._windows_delegate(manifest, bundle, installer, embeddings=False)
    assert code == 0
    out = capsys.readouterr().out
    assert "instalador iniciado" in out
    assert "instalador ok" in out
    command = spawned[0]["command"]
    assert "-Update" in command and "-From" in command and str(bundle) in command
    log = _home_path() / "updates" / "update-9.9.9.log"
    pid = _home_path() / "updates" / "update-9.9.9.pid"
    assert log.is_file() and "instalador ok" in log.read_text(encoding="utf-8")
    assert pid.read_text(encoding="utf-8") == "4242"


def test_windows_delegate_without_installer_fails(tmp_path):
    _bundle, manifest = _make_bundle(tmp_path, "9.9.9")
    with pytest.raises(update.UpdateError, match="install.ps1"):
        update._windows_delegate(manifest, tmp_path, None)
