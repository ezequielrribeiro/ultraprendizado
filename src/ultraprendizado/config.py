"""Configuração da aplicação (variáveis de ambiente / arquivo .env)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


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

    def gemini_key(self) -> str | None:
        """Chave do Gemini: ``GEMINI_API_KEY`` tem prioridade sobre ``LLM_API_KEY``."""
        return self.gemini_api_key or self.llm_api_key


def ensure_dirs(data_dir: Path) -> None:
    """Garante a existência da estrutura mínima de dados."""
    data_dir = Path(data_dir)
    (data_dir / "cursos").mkdir(parents=True, exist_ok=True)
    (data_dir / ".tarefas").mkdir(parents=True, exist_ok=True)
