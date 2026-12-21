"""Provedores de IA: Manual Bridge, Gemini nativo, OpenAI-compatible e Ollama."""

from __future__ import annotations

import httpx

from ..config import Settings
from .base import LLMProvider, ProviderBlockedError, ProviderConfigError, ProviderError

DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"

GEMINI_BLOCKED_FINISH_REASONS = {
    "SAFETY",
    "RECITATION",
    "PROHIBITED_CONTENT",
    "BLOCKLIST",
    "SPII",
    "IMAGE_SAFETY",
}


def _snippet(text: str, limit: int = 200) -> str:
    collapsed = " ".join((text or "").split())
    return collapsed[:limit]


def _describe_http_error(resp: httpx.Response, label: str) -> ProviderError:
    status = resp.status_code
    body = _snippet(resp.text)
    detail = f" Detalhe: {body}" if body else ""
    if status in (401, 403):
        return ProviderError(f"{label} recusou a autenticação (HTTP {status}). Verifique a chave de API.{detail}")
    if status == 404:
        return ProviderError(
            f"{label} retornou HTTP 404: modelo ou endpoint não encontrado. Verifique LLM_MODEL e LLM_BASE_URL.{detail}"
        )
    if status == 429:
        return ProviderError(
            f"{label} retornou HTTP 429: limite de uso/cota excedido. Tente novamente mais tarde.{detail}"
        )
    if status == 408 or status == 504:
        return ProviderError(f"{label} retornou HTTP {status}: tempo esgotado.{detail}")
    if status >= 500:
        return ProviderError(
            f"{label} está indisponível (HTTP {status}). Tente novamente ou use o modo manual.{detail}"
        )
    if status == 400:
        return ProviderError(
            f"{label} recusou a requisição (HTTP 400). Verifique chave/modelo ou o tamanho do material.{detail}"
        )
    return ProviderError(f"{label} retornou HTTP {status}.{detail}")


def _post_json(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict,
    timeout: float,
    client: httpx.Client | None,
    label: str,
) -> dict:
    try:
        if client is not None:
            resp = client.post(url, headers=headers, json=payload)
        else:
            with httpx.Client(timeout=timeout) as local_client:
                resp = local_client.post(url, headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        raise ProviderError(f"{label} não respondeu em {timeout:.0f}s. Tente novamente ou use o modo manual.") from exc
    except httpx.HTTPError as exc:
        raise ProviderError(f"falha de rede ao chamar {label}: {exc}") from exc
    if resp.status_code >= 400:
        raise _describe_http_error(resp, label)
    try:
        data = resp.json()
    except ValueError as exc:
        raise ProviderError(f"{label} retornou uma resposta que não é JSON.") from exc
    if not isinstance(data, dict):
        raise ProviderError(f"{label} retornou um JSON inesperado.")
    return data


class ManualBridgeProvider:
    """Não chama nenhuma API: o prompt é exibido para copiar/colar em qualquer LLM."""

    name = "manual"

    def generate(self, prompt: str) -> str:  # pragma: no cover - nunca chamado pelo serviço
        raise ProviderError("o provedor manual não executa chamadas; use a página da tarefa para colar a resposta")


class GeminiProvider:
    name = "gemini"

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str | None = None,
        timeout: float = 120.0,
        client: httpx.Client | None = None,
    ):
        if not model or not model.strip():
            raise ProviderConfigError("LLM_MODEL é obrigatório para o provedor gemini")
        if not api_key or not api_key.strip():
            raise ProviderConfigError("GEMINI_API_KEY (ou LLM_API_KEY) é obrigatória para o provedor gemini")
        self.model = model.strip().removeprefix("models/")
        self.api_key = api_key.strip()
        self.base_url = (base_url or DEFAULT_GEMINI_BASE_URL).rstrip("/")
        self.timeout = timeout
        self._client = client

    def build_request(self, prompt: str) -> tuple[str, dict[str, str], dict]:
        url = f"{self.base_url}/v1beta/models/{self.model}:generateContent"
        headers = {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4},
        }
        return url, headers, payload

    def generate(self, prompt: str) -> str:
        url, headers, payload = self.build_request(prompt)
        data = _post_json(
            url, headers=headers, payload=payload, timeout=self.timeout, client=self._client, label="Gemini"
        )
        feedback = data.get("promptFeedback") or {}
        block_reason = feedback.get("blockReason") if isinstance(feedback, dict) else None
        if block_reason:
            raise ProviderBlockedError(
                f"o Gemini bloqueou o prompt (motivo: {block_reason}). Ajuste o conteúdo ou use o modo manual."
            )
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise ProviderBlockedError(
                "o Gemini não retornou candidatos (possível bloqueio de segurança). Tente reformular ou use o modo manual."
            )
        candidate = candidates[0] if isinstance(candidates[0], dict) else {}
        finish = candidate.get("finishReason")
        if finish in GEMINI_BLOCKED_FINISH_REASONS:
            raise ProviderBlockedError(
                f"a resposta do Gemini foi bloqueada (finishReason={finish}). Tente reformular ou use o modo manual."
            )
        content = candidate.get("content") or {}
        parts = content.get("parts") if isinstance(content, dict) else None
        texts: list[str] = []
        if isinstance(parts, list):
            for part in parts:
                if isinstance(part, dict) and not part.get("thought") and isinstance(part.get("text"), str):
                    texts.append(part["text"])
        text = "".join(texts).strip()
        if not text:
            suffix = f" (finishReason={finish})" if finish else ""
            raise ProviderError(f"o Gemini retornou uma resposta vazia{suffix}. Tente novamente ou use o modo manual.")
        return text


class OpenAICompatProvider:
    name = "openai_compat"

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout: float = 120.0,
        client: httpx.Client | None = None,
    ):
        if not base_url or not base_url.strip():
            raise ProviderConfigError("LLM_BASE_URL é obrigatório para o provedor openai_compat")
        if not model or not model.strip():
            raise ProviderConfigError("LLM_MODEL é obrigatório para o provedor openai_compat")
        self.base_url = base_url.strip().rstrip("/")
        self.model = model.strip()
        self.api_key = (api_key or "").strip()
        self.timeout = timeout
        self._client = client

    def build_request(self, prompt: str) -> tuple[str, dict[str, str], dict]:
        url = f"{self.base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.4,
        }
        return url, headers, payload

    def generate(self, prompt: str) -> str:
        url, headers, payload = self.build_request(prompt)
        data = _post_json(
            url, headers=headers, payload=payload, timeout=self.timeout, client=self._client, label="OpenAI-compatible"
        )
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderError("o provedor OpenAI-compatible não retornou escolhas.")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("o provedor OpenAI-compatible retornou uma resposta vazia.")
        return content.strip()


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        *,
        model: str,
        base_url: str | None = None,
        timeout: float = 120.0,
        client: httpx.Client | None = None,
    ):
        if not model or not model.strip():
            raise ProviderConfigError("LLM_MODEL é obrigatório para o provedor ollama")
        self.model = model.strip()
        self.base_url = (base_url or DEFAULT_OLLAMA_BASE_URL).rstrip("/")
        self.timeout = timeout
        self._client = client

    def build_request(self, prompt: str) -> tuple[str, dict[str, str], dict]:
        url = f"{self.base_url}/api/chat"
        headers = {"Content-Type": "application/json"}
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.4},
        }
        return url, headers, payload

    def generate(self, prompt: str) -> str:
        url, headers, payload = self.build_request(prompt)
        data = _post_json(
            url, headers=headers, payload=payload, timeout=self.timeout, client=self._client, label="Ollama"
        )
        message = data.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("o Ollama retornou uma resposta vazia.")
        return content.strip()


def build_provider(settings: Settings) -> LLMProvider:
    """Cria o provedor configurado ou levanta ``ProviderConfigError``."""
    provider = settings.llm_provider
    timeout = settings.llm_timeout_seconds
    if provider == "manual":
        return ManualBridgeProvider()
    if provider == "gemini":
        return GeminiProvider(
            model=settings.llm_model or "",
            api_key=settings.gemini_key() or "",
            base_url=settings.llm_base_url,
            timeout=timeout,
        )
    if provider == "openai_compat":
        return OpenAICompatProvider(
            base_url=settings.llm_base_url or "",
            model=settings.llm_model or "",
            api_key=settings.llm_api_key,
            timeout=timeout,
        )
    if provider == "ollama":
        return OllamaProvider(model=settings.llm_model or "", base_url=settings.llm_base_url, timeout=timeout)
    raise ProviderConfigError(f"provedor desconhecido: {provider!r}")
