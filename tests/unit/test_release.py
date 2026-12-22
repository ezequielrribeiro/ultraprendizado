"""Testes do script de montagem de release (scripts/release.py)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_release_module():
    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    spec = importlib.util.spec_from_file_location("release_script_under_test", ROOT / "scripts" / "release.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_manifest_and_checksums(tmp_path):
    release = _load_release_module()
    dest = tmp_path / "dist"
    dest.mkdir()
    wheel = dest / "ultraprendizado-9.9.9-py3-none-any.whl"
    wheel.write_bytes(b"wheel-content")
    manifest = release.build_manifest(dest, version="9.9.9")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["schema"] == 1
    assert data["version"] == "9.9.9"
    assert data["python"] == "3.12"
    assert data["installer"] == "install.ps1"
    assert data["core"]["wheel"] == wheel.name
    assert data["core"]["sha256"] == hashlib.sha256(b"wheel-content").hexdigest()
    installer = dest / "install.ps1"
    assert installer.is_file()
    assert data["installer_sha256"] == hashlib.sha256(installer.read_bytes()).hexdigest()

    sums = release.checksums(dest)
    lines = sums.read_text(encoding="utf-8").splitlines()
    assert any(line.endswith("release.json") for line in lines)
    assert any(line.endswith(wheel.name) for line in lines)
    assert not any(line.endswith("SHA256SUMS") for line in lines)


def test_build_manifest_fails_without_wheel(tmp_path):
    release = _load_release_module()
    dest = tmp_path / "dist"
    dest.mkdir()
    try:
        release.build_manifest(dest, version="9.9.9")
    except SystemExit as exc:
        assert "wheel" in str(exc)
    else:  # pragma: no cover - não deveria ocorrer
        raise AssertionError("esperava SystemExit")
