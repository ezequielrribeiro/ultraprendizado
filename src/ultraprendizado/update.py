"""Atualização do ultraprendizado via ``release.json`` publicado no GitHub.

No Windows a troca do pacote instalado pelo ``uv tool install`` pode esbarrar em
arquivos abertos pelo próprio executável/servidor. Por isso o update delega ao
``install.ps1 -Update`` em um processo separado, acompanhando log/exit code —
mesmo padrão usado pelo Auto-Mate.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__
from .config import state_dir

DEFAULT_MANIFEST = "https://github.com/ezequielrribeiro/ultraprendizado/releases/latest/download/release.json"
ENV_MANIFEST = "ULTRAPRENDIZADO_RELEASE_URL"
ENV_TIMEOUT = "ULTRAPRENDIZADO_UPDATE_TIMEOUT"


class UpdateError(RuntimeError):
    """Falha de atualização/rollback."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_url(value: str) -> bool:
    return value.startswith(("http://", "https://"))


def _safe_name(name: object) -> str:
    text = str(name or "")
    if (
        not text
        or text in (".", "..")
        or len(text) > 160
        or any(ch in text for ch in ("/", "\\", ":", "\x00"))
        or text != text.strip()
    ):
        raise UpdateError(f"nome de artefato inválido no manifesto: {name!r}")
    return text


def _safe_component(value: object, fallback: str = "latest") -> str:
    text = re.sub(r"[^0-9A-Za-z._-]+", "_", str(value or "")).strip("._-")
    return text or fallback


def _require_https(url: str, *, label: str) -> None:
    if _is_url(url) and not url.lower().startswith("https://"):
        raise UpdateError(f"{label} precisa usar HTTPS: {url}")


def _manifest_base(source: str) -> str:
    if _is_url(source):
        return source.rsplit("/", 1)[0]
    path = Path(source).expanduser()
    if path.is_file():
        return str(path.parent)
    return str(path)


def _read_manifest(source: str) -> tuple[dict, str]:
    _require_https(source, label="manifesto de release")
    base = _manifest_base(source)
    if _is_url(source):
        try:
            with urllib.request.urlopen(source, timeout=30) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - mensagem amigável
            raise UpdateError(f"falha ao ler o manifesto {source}: {exc}") from exc
    else:
        path = Path(source).expanduser()
        if path.is_dir():
            path = path / "release.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise UpdateError(f"manifesto inválido ({path}): {exc}") from exc
    if not isinstance(data, dict):
        raise UpdateError("manifesto inválido: esperado um objeto JSON")
    return data, base


def _validate_manifest(data: dict) -> dict:
    version = str(data.get("version") or "").strip()
    if not version:
        raise UpdateError("manifesto sem 'version'")
    core = data.get("core")
    if not isinstance(core, dict):
        raise UpdateError("manifesto sem 'core'")
    _safe_name(core.get("wheel"))
    if not core.get("wheel") or not core.get("sha256"):
        raise UpdateError("manifesto sem wheel/sha256 do núcleo")
    installer = str(data.get("installer") or "").strip()
    if installer:
        _safe_name(installer)
    return data


def load_manifest(source: str | None = None) -> tuple[dict, str]:
    """Lê e valida o ``release.json`` (local ou HTTPS)."""
    source = source or os.environ.get(ENV_MANIFEST) or DEFAULT_MANIFEST
    data, base = _read_manifest(source)
    return _validate_manifest(data), base


def updates_dir() -> Path:
    return state_dir() / "updates"


def _update_folder(version_name: object) -> Path:
    folder = updates_dir() / _safe_component(version_name)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _download(name: object, base: str, dest: Path) -> Path:
    safe = _safe_name(name)
    _require_https(base, label="origem dos artefatos")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if _is_url(base):
        url = base.rstrip("/") + "/" + urllib.parse.quote(safe)
        try:
            with urllib.request.urlopen(url, timeout=120) as response:
                dest.write_bytes(response.read())
        except Exception as exc:  # noqa: BLE001 - mensagem amigável
            raise UpdateError(f"falha ao baixar {url}: {exc}") from exc
    else:
        source = Path(base) / safe
        if not source.is_file():
            raise UpdateError(f"artefato ausente: {source}")
        source_full = source.resolve()
        dest_full = dest.resolve()
        if source_full != dest_full:
            shutil.copy2(source, dest)
    return dest


def _verify(path: Path, expected: str) -> None:
    if not expected:
        raise UpdateError(f"manifesto sem sha256 para {path.name}")
    actual = _sha256(path)
    if actual.lower() != expected.lower():
        raise UpdateError(f"hash inválido para {path.name}: {actual}")


def download_bundle(manifest: dict, base: str) -> tuple[Path, Path, Path | None]:
    """Baixa wheel (+ instalador) para ``updates/<versão>`` e confere os hashes."""
    folder = _update_folder(manifest["version"])
    core = manifest.get("core") or {}
    wheel = _download(core["wheel"], base, folder / _safe_name(core["wheel"]))
    _verify(wheel, str(core.get("sha256") or ""))
    installer: Path | None = None
    installer_name = str(manifest.get("installer") or "").strip()
    if installer_name:
        installer = _download(installer_name, base, folder / _safe_name(installer_name))
        expected = str(manifest.get("installer_sha256") or "")
        if expected:
            _verify(installer, expected)
        elif _is_url(base):
            raise UpdateError("manifesto sem installer_sha256 para o instalador")
    (folder / "release.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return folder, wheel, installer


def save_previous(current_version: str, new_folder: Path | None = None) -> bool:
    """Guarda o bundle da versão instalada em ``updates/previous`` para rollback."""
    previous = updates_dir() / "previous"
    current = updates_dir() / _safe_component(current_version)
    if not current.is_dir():
        return False
    if new_folder is not None:
        try:
            if current.resolve() == new_folder.resolve():
                return False
        except OSError:  # pragma: no cover - caminho inválido
            pass
    shutil.rmtree(previous, ignore_errors=True)
    previous.mkdir(parents=True, exist_ok=True)
    copied = False
    for item in current.iterdir():
        if item.is_file() and item.suffix in (".whl", ".ps1", ".json"):
            shutil.copy2(item, previous / item.name)
            copied = True
    return copied


def embeddings_installed() -> bool:
    """Indica se o ambiente atual tem o extra opcional de embeddings."""
    return importlib.util.find_spec("sentence_transformers") is not None


def _run_uv_tool_install(wheel: Path, manifest: dict, *, embeddings: bool = False) -> None:
    uv = shutil.which("uv")
    if not uv:
        raise UpdateError("uv não encontrado no PATH; instale o uv e tente novamente")
    python = str(manifest.get("python") or "3.12")
    command = [uv, "tool", "install", "--python", python, "--force", str(wheel)]
    if embeddings:
        command += ["--with", "sentence-transformers"]
    try:
        process = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise UpdateError(f"não foi possível executar o uv: {exc}") from exc
    if process.returncode != 0:
        detail = (process.stderr or process.stdout or "").strip()[-800:]
        raise UpdateError(f"uv tool install falhou (exit {process.returncode}): {detail}")


def _run_doctor() -> None:
    try:
        process = subprocess.run(
            [sys.executable, "-m", "ultraprendizado", "doctor"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise UpdateError(f"não foi possível executar o doctor: {exc}") from exc
    if process.returncode != 0:
        detail = (process.stdout or process.stderr or "").strip()[-800:]
        raise UpdateError(f"doctor falhou após a atualização: {detail or process.returncode}")


def _spawn_flags() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _needs_windows_delegate(*, dry_run: bool, nt: bool | None = None) -> bool:
    if nt is None:
        nt = os.name == "nt"
    return bool(nt and not dry_run)


def _delegate_command(
    installer: Path,
    folder: Path,
    *,
    version: str | None = None,
    embeddings: bool = False,
) -> list[str]:
    command = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(installer),
        "-Update",
        "-From",
        str(folder),
    ]
    if version:
        command += ["-Version", str(version)]
    if embeddings:
        command.append("-Embeddings")
    return command


def _log_tail(path: Path, limit: int = 1200) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    return text[-limit:]


def _update_timeout() -> float:
    try:
        timeout = float(os.environ.get(ENV_TIMEOUT) or 900)
    except ValueError:
        timeout = 900.0
    return max(timeout, 5.0)


def _windows_delegate(
    manifest: dict,
    folder: Path,
    installer: Path | None,
    *,
    embeddings: bool = False,
) -> int:
    if installer is None or not installer.is_file():
        raise UpdateError("instalador install.ps1 ausente no bundle de atualização")
    version_name = _safe_component(str(manifest.get("version") or "latest"))
    updates = updates_dir()
    updates.mkdir(parents=True, exist_ok=True)
    log = updates / f"update-{version_name}.log"
    pid_file = updates / f"update-{version_name}.pid"
    command = _delegate_command(
        installer,
        folder,
        version=str(manifest.get("version") or "") or None,
        embeddings=embeddings,
    )
    try:
        with log.open("a", encoding="utf-8") as handle:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=handle,
                stderr=subprocess.STDOUT,
                creationflags=_spawn_flags(),
                close_fds=True,
            )
    except OSError as exc:
        raise UpdateError(f"não foi possível iniciar o instalador: {exc}") from exc
    pid_file.write_text(str(process.pid), encoding="utf-8")
    print(f"instalador iniciado (PID {process.pid}); log: {log}")
    timeout = _update_timeout()
    deadline = time.monotonic() + timeout
    code: int | None = None
    while time.monotonic() < deadline:
        time.sleep(0.1)
        code = process.poll()
        if code is not None:
            break
    if code is None:
        print(f"falha: o instalador ainda está em execução após {timeout:g}s; acompanhe o log em {log}")
        return 1
    detail = _log_tail(log)
    if code != 0 or not detail:
        print(f"falha: o instalador terminou com código {code} sem concluir ({detail or 'log vazio'})")
        return code if isinstance(code, int) and code > 0 else 1
    print(detail)
    return 0


def _apply(
    manifest: dict,
    base: str,
    *,
    dry_run: bool,
    embeddings: bool,
) -> int:
    version = str(manifest.get("version"))
    if dry_run:
        print(f"atualizaria de {__version__} para {version}")
        return 0
    folder, wheel, installer = download_bundle(manifest, base)
    save_previous(__version__, folder)
    if _needs_windows_delegate(dry_run=dry_run):
        return _windows_delegate(manifest, folder, installer, embeddings=embeddings)
    _run_uv_tool_install(wheel, manifest, embeddings=embeddings)
    _run_doctor()
    print(f"ultraprendizado atualizado para {version} ({folder})")
    return 0


def _rollback(*, dry_run: bool, embeddings: bool) -> int:
    previous = updates_dir() / "previous"
    manifest_path = previous / "release.json"
    if not manifest_path.is_file():
        raise UpdateError("nenhuma versão anterior guardada em updates/previous")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UpdateError(f"release.json anterior inválido: {exc}") from exc
    if not isinstance(manifest, dict):
        raise UpdateError("release.json anterior inválido: esperado um objeto JSON")
    version = str(manifest.get("version") or "").strip()
    if not version:
        raise UpdateError("release.json anterior sem 'version'")
    if dry_run:
        print(f"reverteria para {version}")
        return 0
    wheel = next(previous.glob("*.whl"), None)
    if wheel is None:
        raise UpdateError("wheel da versão anterior ausente")
    installer = next(previous.glob("*.ps1"), None)
    if _needs_windows_delegate(dry_run=dry_run):
        return _windows_delegate(manifest, previous, installer, embeddings=embeddings)
    _run_uv_tool_install(wheel, manifest, embeddings=embeddings)
    _run_doctor()
    print(f"rollback para {version} concluído")
    return 0


def run_update(
    *,
    check: bool = False,
    dry_run: bool = False,
    version: str | None = None,
    source: str | None = None,
    rollback: bool = False,
) -> int:
    """Executa o fluxo de ``ultraprendizado update`` e devolve o exit code."""
    try:
        embeddings = embeddings_installed()
        if rollback:
            return _rollback(dry_run=dry_run, embeddings=embeddings)
        manifest, base = load_manifest(source)
        latest = str(manifest.get("version"))
        if version and latest != version:
            raise UpdateError(f"manifesto aponta {latest}, mas --version pediu {version}")
        if check:
            same = latest == __version__
            print(f"atual: {__version__}; disponível: {latest}")
            return 0 if same else 2
        if latest == __version__:
            print(f"já está atualizado (versão {__version__})")
            return 0
        return _apply(manifest, base, dry_run=dry_run, embeddings=embeddings)
    except UpdateError as exc:
        print(f"erro: {exc}")
        return 1


__all__ = [
    "DEFAULT_MANIFEST",
    "ENV_MANIFEST",
    "UpdateError",
    "download_bundle",
    "embeddings_installed",
    "load_manifest",
    "run_update",
    "save_previous",
    "updates_dir",
]
