"""Embeddings locais opcionais (``sentence-transformers``) com carregamento tardio.

O modo padrão do app é lexical (BM25). Para o modo híbrido, instale o extra
``embeddings`` (``pip install -e ".[embeddings]"`` ou ``uv sync --extra embeddings``)
e configure ``ULTRAPRENDIZADO_EMBEDDING_PROVIDER=local``.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from typing import Protocol, runtime_checkable

import numpy as np

from ...config import DEFAULT_EMBEDDING_MODEL, Settings

_MODEL_CACHE: dict[tuple[str, str], object] = {}
_MODEL_LOCK = threading.RLock()

INSTALL_HINT = (
    "embeddings locais indisponíveis: instale o extra com "
    '`uv sync --extra embeddings` (ou `pip install -e ".[embeddings]"`) '
    "ou use ULTRAPRENDIZADO_EMBEDDING_PROVIDER=none para o modo lexical"
)


class EmbeddingError(Exception):
    """Falha ao carregar o modelo ou codificar textos."""


@runtime_checkable
class EmbeddingProvider(Protocol):
    name: str
    model_name: str

    def encode(self, texts: list[str]) -> np.ndarray:  # pragma: no cover - protocolo
        ...


def normalize_rows(matrix: np.ndarray) -> np.ndarray:
    array = np.asarray(matrix, dtype=np.float32)
    if array.ndim == 1:
        array = array.reshape(1, -1)
    norms = np.linalg.norm(array, axis=1, keepdims=True)
    norms = np.where(norms == 0, 1.0, norms)
    return array / norms


class LocalSentenceTransformerProvider:
    """Provider local. O modelo só é importado/baixado no primeiro ``encode``."""

    name = "local"

    def __init__(self, model_name: str = DEFAULT_EMBEDDING_MODEL, device: str = "cpu"):
        self.model_name = (model_name or DEFAULT_EMBEDDING_MODEL).strip()
        self.device = device or "cpu"

    def _model(self):
        key = (self.model_name, self.device)
        with _MODEL_LOCK:
            cached = _MODEL_CACHE.get(key)
            if cached is not None:
                return cached
            try:
                from sentence_transformers import SentenceTransformer
            except ImportError as exc:
                raise EmbeddingError(INSTALL_HINT) from exc
            try:
                model = SentenceTransformer(self.model_name, device=self.device)
            except Exception as exc:  # download/cache/modelo inválido
                raise EmbeddingError(
                    f"não foi possível carregar o modelo de embeddings {self.model_name!r}: {exc}. "
                    f"Verifique rede/cache do HuggingFace ou ajuste ULTRAPRENDIZADO_EMBEDDING_MODEL. {INSTALL_HINT}"
                ) from exc
            _MODEL_CACHE[key] = model
            return model

    def encode(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        model = self._model()
        try:
            vectors = model.encode(texts, show_progress_bar=False, normalize_embeddings=True)
        except Exception as exc:  # pragma: no cover - erro do modelo
            raise EmbeddingError(f"falha ao gerar embeddings: {exc}") from exc
        return normalize_rows(np.asarray(vectors, dtype=np.float32))


def clear_model_cache() -> None:
    """Limpa o cache de modelos (usado em testes)."""
    with _MODEL_LOCK:
        _MODEL_CACHE.clear()


def build_embedding_provider(settings: Settings) -> EmbeddingProvider | None:
    """Devolve o provider configurado ou ``None`` no modo lexical."""
    if settings.embedding_provider == "none":
        return None
    if settings.embedding_provider == "local":
        return LocalSentenceTransformerProvider(settings.embedding_model, settings.embedding_device)
    return None  # pragma: no cover - Literal validado pelo Settings


def cosine_scores(query_vector: Iterable[float], matrix: np.ndarray) -> np.ndarray:
    """Similaridade de cosseno entre uma consulta e vetores já normalizados."""
    query = np.asarray(list(query_vector), dtype=np.float32)
    norm = float(np.linalg.norm(query))
    if norm == 0 or matrix.size == 0:
        return np.zeros((matrix.shape[0] if matrix.ndim == 2 else 0,), dtype=np.float32)
    return matrix @ (query / norm)
