"""Configuração da aplicação (variáveis de ambiente / arquivo .env)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, PrivateAttr
from pydantic_settings import BaseSettings, SettingsConfigDict

from .envfile import format_env_value

DEFAULT_EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
ENV_FILE_VAR = "ULTRAPRENDIZADO_ENV_FILE"
HOME_VAR = "ULTRAPRENDIZADO_HOME"
SECRET_ENV_ALIASES: dict[str, tuple[str, ...]] = {
    "gemini_api_key": ("ULTRAPRENDIZADO_GEMINI_API_KEY", "GEMINI_API_KEY"),
    "llm_api_key": ("ULTRAPRENDIZADO_LLM_API_KEY", "LLM_API_KEY"),
}


class Settings(BaseSettings):
    """Configurações com prefixo ``ULTRAPRENDIZADO_``.

    As chaves de API também aceitam os nomes sem prefixo ``GEMINI_API_KEY`` e
    ``LLM_API_KEY`` para conveniência.
    """

    model_config = SettingsConfigDict(
        env_prefix="ULTRAPRENDIZADO_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    data_dir: Path = Path("./data")
    host: str = "127.0.0.1"
    port: int = 8000

    llm_provider: Literal["manual", "gemini", "openai_compat", "ollama"] = "manual"
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ULTRAPRENDIZADO_LLM_API_KEY", "LLM_API_KEY", "llm_api_key"),
    )
    gemini_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ULTRAPRENDIZADO_GEMINI_API_KEY", "GEMINI_API_KEY", "gemini_api_key"),
    )
    llm_timeout_seconds: float = 120.0

    max_material_chars: int = 60000
    max_upload_mb: int = 15
    task_ttl_days: int = 7

    # --- Base de conhecimento (V2) ---
    embedding_provider: Literal["none", "local"] = "none"
    embedding_model: str = DEFAULT_EMBEDDING_MODEL
    embedding_device: str = "cpu"
    knowledge_chunk_size: int = 800
    knowledge_chunk_overlap: int = 120
    knowledge_top_k: int = 6
    knowledge_max_context_chars: int = 6000
    knowledge_in_llm: bool = True

    _env_file_path: Path | None = PrivateAttr(default=None)

    @property
    def env_file_path(self) -> Path | None:
        """Caminho do ``.env`` associado (quando carregado por ``load_settings``)."""
        return self._env_file_path

    def env_key(self, field: str) -> str:
        """Nome canônico da variável de ambiente para um campo do Settings."""
        return f"ULTRAPRENDIZADO_{field.upper()}"

    def gemini_key(self) -> str | None:
        """Chave do Gemini: ``GEMINI_API_KEY`` tem prioridade sobre ``LLM_API_KEY``."""
        return self.gemini_api_key or self.llm_api_key


def state_dir() -> Path:
    """Diretório de estado/configuração da instalação (``%LOCALAPPDATA%`` no Windows)."""
    override = os.environ.get(HOME_VAR)
    if override and override.strip():
        return Path(override.strip()).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / "ultraprendizado"
    else:
        base = os.environ.get("XDG_DATA_HOME")
        if base:
            return Path(base) / "ultraprendizado"
    return Path.home() / ".local" / "share" / "ultraprendizado"


def _is_project_checkout(base: Path) -> bool:
    try:
        text = (base / "pyproject.toml").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return 'name = "ultraprendizado"' in text or "name = 'ultraprendizado'" in text


def resolve_env_file(explicit: Path | str | None = None, *, cwd: Path | None = None) -> Path:
    """Resolve o ``.env`` usado pela aplicação.

    Precedência: caminho explícito → ``ULTRAPRENDIZADO_ENV_FILE`` → ``.env`` do
    checkout de desenvolvimento → ``<state_dir>/.env`` → ``.env`` do diretório
    atual (compatibilidade quando a state dir ainda não foi inicializada).
    """
    if explicit is not None:
        return Path(explicit).expanduser()
    override = os.environ.get(ENV_FILE_VAR)
    if override and override.strip():
        return Path(override.strip()).expanduser()
    base = Path(cwd) if cwd is not None else Path.cwd()
    local = base / ".env"
    home_env = state_dir() / ".env"
    if local.exists() and _is_project_checkout(base):
        return local
    if home_env.exists():
        return home_env
    if local.exists():
        return local
    return home_env


def load_settings(env_file: Path | str | None = None) -> Settings:
    """Instancia ``Settings`` a partir do ``.env`` resolvido e registra o caminho."""
    path = resolve_env_file(env_file)
    settings = Settings(_env_file=path)
    settings._env_file_path = path
    return settings


def render_env_template(data_dir: Path) -> str:
    """Template inicial do ``.env`` criado por ``ultraprendizado init``."""
    defaults: list[tuple[str, object]] = [
        ("ULTRAPRENDIZADO_DATA_DIR", str(data_dir)),
        ("ULTRAPRENDIZADO_HOST", "127.0.0.1"),
        ("ULTRAPRENDIZADO_PORT", "8000"),
        ("ULTRAPRENDIZADO_LLM_PROVIDER", "manual"),
        ("ULTRAPRENDIZADO_LLM_MODEL", ""),
        ("ULTRAPRENDIZADO_LLM_BASE_URL", ""),
        ("ULTRAPRENDIZADO_LLM_API_KEY", ""),
        ("ULTRAPRENDIZADO_GEMINI_API_KEY", ""),
        ("ULTRAPRENDIZADO_LLM_TIMEOUT_SECONDS", "120"),
        ("ULTRAPRENDIZADO_MAX_MATERIAL_CHARS", "60000"),
        ("ULTRAPRENDIZADO_MAX_UPLOAD_MB", "15"),
        ("ULTRAPRENDIZADO_TASK_TTL_DAYS", "7"),
        ("ULTRAPRENDIZADO_EMBEDDING_PROVIDER", "none"),
        ("ULTRAPRENDIZADO_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL),
        ("ULTRAPRENDIZADO_EMBEDDING_DEVICE", "cpu"),
        ("ULTRAPRENDIZADO_KNOWLEDGE_CHUNK_SIZE", "800"),
        ("ULTRAPRENDIZADO_KNOWLEDGE_CHUNK_OVERLAP", "120"),
        ("ULTRAPRENDIZADO_KNOWLEDGE_TOP_K", "6"),
        ("ULTRAPRENDIZADO_KNOWLEDGE_MAX_CONTEXT_CHARS", "6000"),
        ("ULTRAPRENDIZADO_KNOWLEDGE_IN_LLM", "true"),
    ]
    lines = [
        "# Configuração do ultraprendizado (gerada por `ultraprendizado init`).",
        "# Edite pela tela /configuracoes ou diretamente neste arquivo.",
        "",
    ]
    lines.extend(f"{key}={format_env_value(value)}" for key, value in defaults)
    return "\n".join(lines) + "\n"


def init_state(*, env_file: Path | str | None = None) -> tuple[Path, bool]:
    """Cria state dir, pasta de dados e ``.env`` padrão sem sobrescrever existentes."""
    home = state_dir()
    home.mkdir(parents=True, exist_ok=True)
    data_dir = home / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    if env_file is not None:
        env_path = Path(env_file).expanduser()
    else:
        override = os.environ.get(ENV_FILE_VAR)
        env_path = Path(override.strip()).expanduser() if override and override.strip() else home / ".env"
    env_path.parent.mkdir(parents=True, exist_ok=True)
    created = False
    if not env_path.exists():
        env_path.write_text(render_env_template(data_dir), encoding="utf-8", newline="\n")
        created = True
    ensure_dirs(data_dir)
    return env_path, created


def ensure_dirs(data_dir: Path) -> None:
    """Garante a existência da estrutura mínima de dados."""
    data_dir = Path(data_dir)
    (data_dir / "cursos").mkdir(parents=True, exist_ok=True)
    (data_dir / ".tarefas").mkdir(parents=True, exist_ok=True)
