"""Monta a release do ultraprendizado: wheel/sdist, instalador e release.json."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ultraprendizado import __version__  # noqa: E402

PYTHON_PIN = "3.12"
REPO = "ezequielrribeiro/ultraprendizado"


def _run(command: list[str], cwd: Path) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=str(cwd), check=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_dist(python: str, dest: Path) -> None:
    uv = shutil.which("uv")
    if uv:
        _run([uv, "build", "--out-dir", str(dest)], ROOT)
    else:
        _run([python, "-m", "build", "--outdir", str(dest)], ROOT)


def build_manifest(dest: Path, *, version: str | None = None) -> Path:
    active_version = version or __version__
    wheel = dest / f"ultraprendizado-{active_version}-py3-none-any.whl"
    if not wheel.is_file():
        candidates = sorted(dest.glob(f"ultraprendizado-{active_version}-*.whl")) or sorted(
            dest.glob("ultraprendizado-*.whl")
        )
        if not candidates:
            raise SystemExit(f"wheel não encontrado em {dest}")
        wheel = candidates[-1]
    installer = dest / "install.ps1"
    source_installer = ROOT / "install.ps1"
    if source_installer.is_file():
        installer_src_full = source_installer.resolve()
        installer_dest_full = installer.resolve()
        if installer_src_full != installer_dest_full:
            shutil.copy2(source_installer, installer)
    manifest = {
        "schema": 1,
        "version": active_version,
        "python": PYTHON_PIN,
        "installer": "install.ps1",
        "installer_sha256": _sha256(installer) if installer.is_file() else "",
        "core": {
            "wheel": wheel.name,
            "sha256": _sha256(wheel),
        },
        "notes": "",
    }
    target = dest / "release.json"
    target.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"release.json: {target.name}", flush=True)
    return target


def checksums(dest: Path) -> Path:
    lines = []
    for path in sorted(dest.iterdir()):
        if path.is_file() and path.name != "SHA256SUMS" and not path.name.startswith("."):
            digest = _sha256(path)
            lines.append(f"{digest}  {path.name}")
    target = dest / "SHA256SUMS"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/release.py")
    parser.add_argument("--python", default=sys.executable, help="interpretador do build")
    parser.add_argument("--out", default="dist", help="diretório de artefatos")
    parser.add_argument("--clean", action="store_true", help="limpa o destino antes")
    parser.add_argument("--skip-build", action="store_true", help="não reconstrói wheel/sdist")
    args = parser.parse_args(argv)

    dest = (ROOT / args.out).resolve()
    if args.clean and dest.is_dir():
        for item in dest.iterdir():
            shutil.rmtree(item) if item.is_dir() else item.unlink()
    dest.mkdir(parents=True, exist_ok=True)

    print(f"ultraprendizado {__version__} -> {dest}", flush=True)
    if not args.skip_build:
        build_dist(args.python, dest)
    build_manifest(dest)
    sums = checksums(dest)
    print(f"checksums: {sums}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
