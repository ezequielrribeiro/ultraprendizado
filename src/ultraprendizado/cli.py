"""CLI do ultraprendizado: start, list, backup, init, doctor, update e conhecimento."""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import sys
import threading
import webbrowser
from pathlib import Path

import typer
import uvicorn

from . import __version__
from .config import Settings, init_state, load_settings, resolve_env_file
from .core.knowledge.embeddings import build_embedding_provider
from .core.knowledge.service import KnowledgeError, KnowledgeService
from .core.models import DocKind
from .core.storage import Storage, StorageError
from .core.study import StudyService
from .llm.base import ProviderConfigError
from .llm.providers import build_provider
from .main import create_app

app = typer.Typer(
    name="ultraprendizado",
    help="Motor de estudo ativo e ultralearning local-first (skill e exam).",
    no_args_is_help=True,
    add_completion=False,
)


def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"ultraprendizado {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_show_version,
        is_eager=True,
        help="Mostra a versão e sai.",
    ),
) -> None:
    """Motor de estudo ativo e ultralearning local-first (skill e exam)."""


@app.command()
def start(
    host: str | None = typer.Option(None, "--host", help="Endereço de escuta (padrão: configuração ou 127.0.0.1)."),
    port: int | None = typer.Option(None, "--port", help="Porta (padrão: configuração ou 8000)."),
    reload: bool = typer.Option(False, "--reload", help="Recarrega o servidor ao alterar arquivos (desenvolvimento)."),
    open_browser: bool = typer.Option(False, "--open", help="Abre o navegador quando o servidor iniciar."),
) -> None:
    """Inicia o servidor web local."""
    settings = load_settings()
    host = host or settings.host
    port = port or settings.port
    url = f"http://{host}:{port}"
    env_path = settings.env_file_path or resolve_env_file()
    typer.echo(f"ultraprendizado {__version__} em {url}")
    typer.echo(f"Config: {env_path}")
    typer.echo(f"Dados: {Path(settings.data_dir).resolve()}")
    typer.echo(f"IA: {settings.llm_provider}  (Ctrl+C para encerrar)")
    if host not in ("127.0.0.1", "localhost", "::1"):
        typer.echo("Aviso: o servidor não tem autenticação; não exponha em rede pública ou compartilhada.")
    if open_browser:

        def _open() -> None:
            try:
                webbrowser.open(url)
            except Exception:  # pragma: no cover - best effort
                pass

        threading.Timer(1.0, _open).start()
    if reload:
        uvicorn.run("ultraprendizado.main:create_app", factory=True, host=host, port=port, reload=True)
    else:
        uvicorn.run(create_app(settings), host=host, port=port)


@app.command()
def init() -> None:
    """Cria a configuração padrão (.env) e a pasta de dados na state dir."""
    env_path, created = init_state()
    settings = load_settings(env_path)
    typer.echo(f"Config: {env_path} ({'criado' if created else 'já existia'})")
    typer.echo(f"Dados: {Path(settings.data_dir).resolve()}")


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _check_writable(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    probe = directory / f".doctor-write-test-{os.getpid()}"
    try:
        probe.write_text("ok", encoding="utf-8")
    finally:
        probe.unlink(missing_ok=True)


@app.command()
def doctor(
    as_json: bool = typer.Option(False, "--json", help="Imprime o diagnóstico em JSON."),
) -> None:
    """Verifica instalação, configuração, dados e dependências opcionais."""
    checks: list[dict[str, str]] = []

    def add(name: str, status: str, detail: str) -> None:
        checks.append({"name": name, "status": status, "detail": detail})

    python_ok = sys.version_info >= (3, 11)
    add(
        "python",
        "ok" if python_ok else "error",
        f"Python {platform.python_version()} ({sys.executable})",
    )
    env_path = resolve_env_file()
    if env_path.exists():
        add("env_file", "ok", f"{env_path} (presente)")
    else:
        add("env_file", "warning", f"{env_path} (ausente; usando padrões)")
    settings: Settings | None = None
    try:
        settings = load_settings(env_path)
        add("config", "ok", "configuração carregada")
    except Exception as exc:  # noqa: BLE001 - diagnóstico amigável
        add("config", "error", f"falha ao carregar configuração: {exc}")
    data_dir_str = ""
    if settings is not None:
        data_path = Path(settings.data_dir).expanduser()
        try:
            data_dir_str = str(data_path.resolve())
        except OSError:  # pragma: no cover - caminho inválido
            data_dir_str = str(data_path)
        try:
            _check_writable(data_path)
            add("data_dir", "ok", f"{data_dir_str} (gravável)")
        except OSError as exc:
            add("data_dir", "error", f"{data_dir_str} não é gravável: {exc}")
        try:
            provider = build_provider(settings)
            if settings.llm_provider == "manual":
                add("llm", "ok", "modo manual (Manual Bridge)")
            else:
                add("llm", "ok", f"provedor {provider.name} configurado")
        except ProviderConfigError as exc:
            add("llm", "error", f"IA não configurada: {exc}")
        if settings.embedding_provider == "local":
            if _has_module("sentence_transformers"):
                add("embeddings", "ok", f"embeddings locais ({settings.embedding_model})")
            else:
                add("embeddings", "error", "sentence-transformers ausente; instale o extra embeddings")
        else:
            add("embeddings", "ok", "busca lexical (embeddings desativados)")
    web_dir = Path(__file__).resolve().parent / "web"
    web_ok = (web_dir / "templates" / "base.html").is_file() and (web_dir / "static" / "style.css").is_file()
    add("web", "ok" if web_ok else "error", "templates e assets web")
    ok = all(item["status"] != "error" for item in checks)
    payload = {
        "schema": "ultraprendizado.doctor.v1",
        "ok": ok,
        "version": __version__,
        "python": platform.python_version(),
        "env_file": str(env_path),
        "data_dir": data_dir_str,
        "checks": checks,
    }
    if as_json:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        typer.echo(f"ultraprendizado {__version__} · Python {platform.python_version()}")
        typer.echo(f"Config: {env_path}")
        if data_dir_str:
            typer.echo(f"Dados: {data_dir_str}")
        for item in checks:
            typer.echo(f"[{item['status']}] {item['name']}: {item['detail']}")
        typer.echo("Resultado: OK" if ok else "Resultado: problemas encontrados")
    if not ok:
        raise typer.Exit(code=1)


@app.command("update")
def update_command(
    check: bool = typer.Option(False, "--check", help="Só compara a versão instalada com a última release."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Mostra o que seria feito, sem baixar/instalar."),
    version: str | None = typer.Option(
        None, "--version", help="Exige que o manifesto apontado seja exatamente esta versão."
    ),
    source: str | None = typer.Option(
        None, "--from", help="Bundle local (diretório) ou URL HTTPS do manifesto release.json."
    ),
    rollback: bool = typer.Option(
        False, "--rollback", help="Reinstala a versão anterior guardada em updates/previous."
    ),
) -> None:
    """Atualiza o ultraprendizado para a última release publicada no GitHub."""
    from .update import run_update

    code = run_update(check=check, dry_run=dry_run, version=version, source=source, rollback=rollback)
    if code:
        raise typer.Exit(code=code)


@app.command("list")
def list_courses() -> None:
    """Lista os cursos com progresso resumido."""
    settings = load_settings()
    storage = Storage(settings.data_dir)
    study = StudyService(storage)
    entries = []
    for course_id, roadmap, corrupt in storage.iter_courses():
        if roadmap is None:
            entries.append((course_id, "ERRO", "—", "—", f"dados inválidos: {corrupt}"))
            continue
        try:
            progress = study.course_progress(roadmap)
        except StorageError as exc:
            entries.append((course_id, roadmap.mode.value, "—", "—", f"erro nos itens: {exc}"))
            continue
        entries.append(
            (
                course_id,
                roadmap.mode.value,
                roadmap.status.value,
                f"{progress.readiness * 100:.0f}%",
                f"{roadmap.title} · {progress.due_count} vencido(s)",
            )
        )
    if not entries:
        typer.echo("Nenhum curso encontrado. Use `ultraprendizado start` e crie o primeiro em /novo.")
        return
    typer.echo(f"{'ID':<32} {'MODO':<6} {'STATUS':<9} {'PROGRESSO':<9} DETALHES")
    for row in entries:
        typer.echo(f"{row[0]:<32} {row[1]:<6} {row[2]:<9} {row[3]:<9} {row[4]}")


@app.command()
def backup(
    out: Path | None = typer.Argument(
        None, help="Arquivo .zip de saída (padrão: ./ultraprendizado-backup-<data>.zip)."
    ),
) -> None:
    """Compacta a pasta de cursos em um arquivo .zip."""
    settings = load_settings()
    storage = Storage(settings.data_dir)
    study = StudyService(storage)
    destination = out or Path(f"ultraprendizado-backup-{study.now().strftime('%Y%m%d-%H%M%S')}.zip")
    destination = destination.expanduser()
    if destination.exists() and destination.is_dir():
        destination = destination / f"ultraprendizado-backup-{study.now().strftime('%Y%m%d-%H%M%S')}.zip"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(storage.export_zip())
    typer.echo(f"Backup salvo em {destination.resolve()}")


conhecimento_app = typer.Typer(
    help="Base de conhecimento: status, busca, reindexação e verificação.",
    no_args_is_help=True,
    add_completion=False,
)
app.add_typer(conhecimento_app, name="conhecimento")


def _knowledge_service(settings: Settings) -> KnowledgeService:
    return KnowledgeService(
        Storage(settings.data_dir),
        embedder=build_embedding_provider(settings),
        chunk_size=settings.knowledge_chunk_size,
        chunk_overlap=settings.knowledge_chunk_overlap,
        top_k=settings.knowledge_top_k,
        max_context_chars=settings.knowledge_max_context_chars,
        max_upload_mb=settings.max_upload_mb,
    )


@conhecimento_app.command("status")
def conhecimento_status(
    curso: str | None = typer.Option(None, "--curso", help="ID do curso (padrão: todos os cursos)."),
) -> None:
    """Mostra o estado do índice de conhecimento (fontes, notas, chunks, modo, pendências)."""
    service = _knowledge_service(load_settings())
    storage = service.storage
    course_ids = [curso] if curso else storage.list_course_ids()
    if not course_ids:
        typer.echo("Nenhum curso encontrado.")
        return
    for course_id in course_ids:
        try:
            status = service.index_status(course_id)
        except (StorageError, KnowledgeError) as exc:
            typer.echo(f"== {course_id} ==")
            typer.echo(f"  erro: {exc}")
            continue
        typer.echo(f"== {course_id} ==")
        typer.echo(
            f"  fontes={status.sources_count} notas={status.notes_count} chunks={status.chunks} "
            f"docs_indexados={status.indexed_docs} modo={status.mode_label}"
        )
        typer.echo(
            f"  indice={'presente' if status.has_index else 'ausente'} "
            f"desatualizado={'sim' if status.outdated else 'nao'} "
            f"modelo_configurado={status.configured_model or '-'} modelo_indice={status.embedding_model or '-'}"
        )
        if status.index_error:
            typer.echo(f"  ERRO: {status.index_error}")
        lists = [
            ("alterados", status.stale_docs),
            ("nao_indexados", status.unindexed_docs),
            ("removidos", status.removed_docs),
        ]
        for label, values in lists:
            if values:
                typer.echo(f"  {label}: {', '.join(values)}")
        for warning in status.warnings:
            typer.echo(f"  aviso: {warning}")


@conhecimento_app.command("buscar")
def conhecimento_buscar(
    consulta: str = typer.Argument(..., help="Pergunta ou palavras-chave."),
    curso: str = typer.Option(..., "--curso", help="ID do curso."),
    top_k: int | None = typer.Option(None, "--top-k", help="Quantidade de trechos (padrão: configuração)."),
    tipo: str | None = typer.Option(None, "--tipo", help="fonte ou nota."),
    modulo: str | None = typer.Option(None, "--modulo", help="ID do módulo do curso."),
    as_json: bool = typer.Option(False, "--json", help="Imprime JSON puro."),
) -> None:
    """Busca trechos na base de conhecimento de um curso (local, sem chamar LLM)."""
    service = _knowledge_service(load_settings())
    doc_kind = None
    if tipo:
        if tipo not in (DocKind.FONTE.value, DocKind.NOTA.value):
            raise typer.BadParameter("use 'fonte' ou 'nota' em --tipo")
        doc_kind = tipo
    try:
        result = service.search(curso, consulta, top_k=top_k, doc_kind=doc_kind, module_id=modulo or None)
    except (StorageError, KnowledgeError) as exc:
        typer.echo(f"erro: {exc}")
        raise typer.Exit(code=1) from exc
    if as_json:
        payload = {
            "query": result.query,
            "mode_used": result.mode_used,
            "warning": result.warning,
            "total_chunks": result.total_chunks,
            "hits": [
                {
                    "ref": hit.ref,
                    "citation": hit.citation,
                    "doc_id": hit.doc_id,
                    "doc_kind": hit.doc_kind.value,
                    "chunk_id": hit.chunk_id,
                    "score": hit.score,
                    "lexical_rank": hit.lexical_rank,
                    "semantic_rank": hit.semantic_rank,
                    "text": hit.text,
                }
                for hit in result.hits
            ],
        }
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    typer.echo(f"Busca: {result.query!r} · modo={result.mode_used} · chunks={result.total_chunks}")
    if result.warning:
        typer.echo(f"aviso: {result.warning}")
    if not result.hits:
        typer.echo("Nenhum trecho encontrado.")
        return
    for hit in result.hits:
        typer.echo(f"\n[{hit.ref}] {hit.citation}  (score {hit.score:.4f})")
        typer.echo(hit.text)


@conhecimento_app.command("reindexar")
def conhecimento_reindexar(
    curso: str | None = typer.Option(None, "--curso", help="ID do curso (padrão: todos os cursos)."),
    full: bool = typer.Option(False, "--full", help="Reconstrói o índice do zero (rechunka e recodifica tudo)."),
) -> None:
    """Reindexa a base de conhecimento (incremental por hash por padrão)."""
    service = _knowledge_service(load_settings())
    course_ids = [curso] if curso else service.storage.list_course_ids()
    if not course_ids:
        typer.echo("Nenhum curso encontrado.")
        return
    for course_id in course_ids:
        try:
            report = service.reindex(course_id, full=full)
        except (StorageError, KnowledgeError) as exc:
            typer.echo(f"{course_id}: erro: {exc}")
            continue
        typer.echo(f"{course_id}: {report.summary} ({report.duration_seconds:.2f}s)")
        for warning in report.all_warnings:
            typer.echo(f"  aviso: {warning}")


@conhecimento_app.command("verificar")
def conhecimento_verificar(
    curso: str = typer.Option(..., "--curso", help="ID do curso."),
) -> None:
    """Verifica a integridade da base (fontes, notas, relações e índice)."""
    service = _knowledge_service(load_settings())
    try:
        report = service.verify_knowledge(curso)
    except (StorageError, KnowledgeError) as exc:
        typer.echo(f"erro: {exc}")
        raise typer.Exit(code=1) from exc
    if report.ok:
        typer.echo(f"{curso}: base de conhecimento OK (nenhum problema encontrado).")
        return
    typer.echo(f"{curso}: {len(report.issues)} problema(s) encontrado(s):")
    for issue in report.issues:
        typer.echo(f"  - {issue}")
    raise typer.Exit(code=1)


if __name__ == "__main__":  # pragma: no cover
    app()
