"""Protocolo e erros da camada de IA."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


class ProviderError(Exception):
    """Falha ao obter resposta de um provedor de IA."""


class ProviderConfigError(ProviderError):
    """Configuração ausente ou inválida do provedor."""


class ProviderBlockedError(ProviderError):
    """Resposta bloqueada por segurança ou sem conteúdo utilizável."""


@runtime_checkable
class LLMProvider(Protocol):
    name: str

    def generate(self, prompt: str) -> str:  # pragma: no cover - protocolo
        ...
