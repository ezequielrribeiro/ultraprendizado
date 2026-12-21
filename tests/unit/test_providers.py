import json

import httpx
import pytest

from ultraprendizado.config import Settings
from ultraprendizado.llm.base import ProviderBlockedError, ProviderConfigError, ProviderError
from ultraprendizado.llm.providers import (
    DEFAULT_GEMINI_BASE_URL,
    DEFAULT_OLLAMA_BASE_URL,
    GeminiProvider,
    ManualBridgeProvider,
    OllamaProvider,
    OpenAICompatProvider,
    build_provider,
)


def mock_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def gemini_ok(text: str = '{"ok": true}') -> dict:
    return {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]}


# ---------------------------------------------------------------------------
# Gemini nativo
# ---------------------------------------------------------------------------


def test_gemini_request_shape_and_successful_parse():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json=gemini_ok('```json\n{"title": "Curso"}\n```'))

    provider = GeminiProvider(
        model="models/gemini-teste",
        api_key="chave-secreta",
        base_url="https://gemini.exemplo",
        timeout=30,
        client=mock_client(handler),
    )
    result = provider.generate("faça algo")
    assert result == '```json\n{"title": "Curso"}\n```'
    assert captured["method"] == "POST"
    assert captured["url"] == "https://gemini.exemplo/v1beta/models/gemini-teste:generateContent"
    assert captured["headers"]["x-goog-api-key"] == "chave-secreta"
    assert captured["headers"]["content-type"] == "application/json"
    assert captured["body"]["contents"] == [{"role": "user", "parts": [{"text": "faça algo"}]}]
    assert captured["body"]["generationConfig"]["responseMimeType"] == "application/json"
    assert provider.model == "gemini-teste"


def test_gemini_default_base_url_and_model_prefix():
    provider = GeminiProvider(model="gemini-x", api_key="k")
    url, headers, _payload = provider.build_request("p")
    assert url == f"{DEFAULT_GEMINI_BASE_URL}/v1beta/models/gemini-x:generateContent"
    assert headers["x-goog-api-key"] == "k"


def test_gemini_joins_text_parts_and_skips_thoughts():
    data = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"text": "rascunho interno", "thought": True},
                        {"text": '{"a": '},
                        {"text": "1}"},
                    ]
                },
                "finishReason": "STOP",
            }
        ]
    }
    provider = GeminiProvider(model="m", api_key="k", client=mock_client(lambda r: httpx.Response(200, json=data)))
    assert provider.generate("p") == '{"a": 1}'


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, "HTTP 400"),
        (401, "autenticação"),
        (403, "autenticação"),
        (404, "modelo ou endpoint não encontrado"),
        (429, "limite de uso"),
        (500, "indisponível"),
        (503, "indisponível"),
    ],
)
def test_gemini_http_errors_become_friendly_provider_errors(status, expected):
    provider = GeminiProvider(
        model="m",
        api_key="chave-secreta-nao-vaze",
        client=mock_client(lambda r: httpx.Response(status, text="erro do servidor")),
    )
    with pytest.raises(ProviderError) as exc_info:
        provider.generate("p")
    message = str(exc_info.value)
    assert expected in message
    assert "Gemini" in message
    assert "chave-secreta-nao-vaze" not in message


def test_gemini_prompt_blocked_by_feedback():
    provider = GeminiProvider(
        model="m",
        api_key="k",
        client=mock_client(lambda r: httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})),
    )
    with pytest.raises(ProviderBlockedError) as exc_info:
        provider.generate("p")
    assert "SAFETY" in str(exc_info.value)


def test_gemini_blocked_finish_reason_and_empty_candidates():
    blocked = {"candidates": [{"content": {"parts": [{"text": "algo"}]}, "finishReason": "PROHIBITED_CONTENT"}]}
    provider = GeminiProvider(model="m", api_key="k", client=mock_client(lambda r: httpx.Response(200, json=blocked)))
    with pytest.raises(ProviderBlockedError) as exc_info:
        provider.generate("p")
    assert "PROHIBITED_CONTENT" in str(exc_info.value)

    empty = GeminiProvider(
        model="m", api_key="k", client=mock_client(lambda r: httpx.Response(200, json={"candidates": []}))
    )
    with pytest.raises(ProviderBlockedError):
        empty.generate("p")

    no_text = GeminiProvider(
        model="m",
        api_key="k",
        client=mock_client(
            lambda r: httpx.Response(
                200, json={"candidates": [{"content": {"parts": []}, "finishReason": "MAX_TOKENS"}]}
            )
        ),
    )
    with pytest.raises(ProviderError) as exc_info:
        no_text.generate("p")
    assert "MAX_TOKENS" in str(exc_info.value)


def test_gemini_timeout_network_and_non_json_errors():
    def timeout_handler(request):
        raise httpx.ReadTimeout("demorou", request=request)

    provider = GeminiProvider(model="m", api_key="k", timeout=5, client=mock_client(timeout_handler))
    with pytest.raises(ProviderError) as exc_info:
        provider.generate("p")
    assert "5s" in str(exc_info.value) and "modo manual" in str(exc_info.value)

    def network_handler(request):
        raise httpx.ConnectError("sem rede", request=request)

    offline = GeminiProvider(model="m", api_key="k", client=mock_client(network_handler))
    with pytest.raises(ProviderError) as exc_info:
        offline.generate("p")
    assert "falha de rede" in str(exc_info.value)

    bad_json = GeminiProvider(model="m", api_key="k", client=mock_client(lambda r: httpx.Response(200, text="<html>")))
    with pytest.raises(ProviderError) as exc_info:
        bad_json.generate("p")
    assert "não é JSON" in str(exc_info.value)


def test_gemini_requires_model_and_key():
    with pytest.raises(ProviderConfigError):
        GeminiProvider(model="", api_key="k")
    with pytest.raises(ProviderConfigError):
        GeminiProvider(model="m", api_key="")


# ---------------------------------------------------------------------------
# OpenAI-compatible e Ollama
# ---------------------------------------------------------------------------


def test_openai_compat_request_and_response():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": 1}'}}]})

    provider = OpenAICompatProvider(
        base_url="https://api.exemplo/v1/",
        model="modelo-x",
        api_key="sk-teste",
        client=mock_client(handler),
    )
    assert provider.generate("olá") == '{"ok": 1}'
    assert captured["url"] == "https://api.exemplo/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-teste"
    assert captured["body"]["model"] == "modelo-x"
    assert captured["body"]["messages"] == [{"role": "user", "content": "olá"}]


def test_openai_compat_without_key_and_list_content_and_errors():
    def ok_list(request):
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}}]
            },
        )

    provider = OpenAICompatProvider(base_url="http://localhost:1234/v1", model="m", client=mock_client(ok_list))
    url, headers, _ = provider.build_request("p")
    assert "authorization" not in headers
    assert provider.generate("p") == "ab"

    empty = OpenAICompatProvider(
        base_url="http://x/v1", model="m", client=mock_client(lambda r: httpx.Response(200, json={"choices": []}))
    )
    with pytest.raises(ProviderError):
        empty.generate("p")
    with pytest.raises(ProviderConfigError):
        OpenAICompatProvider(base_url="", model="m")
    with pytest.raises(ProviderConfigError):
        OpenAICompatProvider(base_url="http://x", model=" ")


def test_ollama_request_and_response():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"message": {"role": "assistant", "content": '{"ok": true}'}, "done": True})

    provider = OllamaProvider(model="llama3.1", client=mock_client(handler))
    assert provider.generate("olá") == '{"ok": true}'
    assert captured["url"] == f"{DEFAULT_OLLAMA_BASE_URL}/api/chat"
    assert captured["body"]["stream"] is False
    assert captured["body"]["format"] == "json"
    assert captured["body"]["messages"] == [{"role": "user", "content": "olá"}]

    empty = OllamaProvider(model="m", client=mock_client(lambda r: httpx.Response(200, json={})))
    with pytest.raises(ProviderError):
        empty.generate("p")
    with pytest.raises(ProviderConfigError):
        OllamaProvider(model="")


def test_manual_bridge_never_calls_network():
    provider = ManualBridgeProvider()
    assert provider.name == "manual"
    with pytest.raises(ProviderError):
        provider.generate("p")


# ---------------------------------------------------------------------------
# Factory e settings
# ---------------------------------------------------------------------------


def make_settings(**overrides) -> Settings:
    values = {"llm_provider": "manual"}
    values.update(overrides)
    return Settings(_env_file=None, **values)


def test_build_provider_manual_is_default():
    provider = build_provider(make_settings())
    assert isinstance(provider, ManualBridgeProvider)


def test_build_provider_gemini_requires_key_and_model():
    with pytest.raises(ProviderConfigError) as exc_info:
        build_provider(make_settings(llm_provider="gemini", llm_model="gemini-x"))
    assert "GEMINI_API_KEY" in str(exc_info.value)
    with pytest.raises(ProviderConfigError) as exc_info:
        build_provider(make_settings(llm_provider="gemini", gemini_api_key="k"))
    assert "LLM_MODEL" in str(exc_info.value)

    provider = build_provider(
        make_settings(llm_provider="gemini", llm_model="gemini-x", gemini_api_key="k", llm_base_url="https://proxy")
    )
    assert isinstance(provider, GeminiProvider)
    assert provider.base_url == "https://proxy"
    assert provider.model == "gemini-x"


def test_build_provider_gemini_falls_back_to_llm_api_key():
    provider = build_provider(make_settings(llm_provider="gemini", llm_model="gemini-x", llm_api_key="k2"))
    assert isinstance(provider, GeminiProvider) and provider.api_key == "k2"


def test_build_provider_openai_and_ollama_configuration():
    with pytest.raises(ProviderConfigError):
        build_provider(make_settings(llm_provider="openai_compat", llm_model="m"))
    with pytest.raises(ProviderConfigError):
        build_provider(make_settings(llm_provider="openai_compat", llm_base_url="http://x/v1"))
    openai = build_provider(
        make_settings(llm_provider="openai_compat", llm_base_url="http://x/v1", llm_model="m", llm_api_key="k")
    )
    assert isinstance(openai, OpenAICompatProvider) and openai.api_key == "k"

    with pytest.raises(ProviderConfigError):
        build_provider(make_settings(llm_provider="ollama"))
    ollama = build_provider(make_settings(llm_provider="ollama", llm_model="llama"))
    assert isinstance(ollama, OllamaProvider) and ollama.base_url == DEFAULT_OLLAMA_BASE_URL


def test_settings_reads_prefixed_and_unprefixed_keys(monkeypatch, tmp_path):
    for name in (
        "ULTRAPRENDIZADO_GEMINI_API_KEY",
        "GEMINI_API_KEY",
        "ULTRAPRENDIZADO_LLM_API_KEY",
        "LLM_API_KEY",
        "ULTRAPRENDIZADO_LLM_MODEL",
        "ULTRAPRENDIZADO_LLM_PROVIDER",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "de-ambiente")
    settings = Settings(_env_file=None)
    assert settings.gemini_key() == "de-ambiente"

    monkeypatch.setenv("ULTRAPRENDIZADO_GEMINI_API_KEY", "prefixada")
    monkeypatch.setenv("ULTRAPRENDIZADO_LLM_MODEL", "gemini-modelo")
    monkeypatch.setenv("ULTRAPRENDIZADO_LLM_PROVIDER", "gemini")
    settings = Settings(_env_file=None)
    assert settings.gemini_key() == "prefixada"
    assert settings.llm_provider == "gemini" and settings.llm_model == "gemini-modelo"

    monkeypatch.delenv("ULTRAPRENDIZADO_GEMINI_API_KEY")
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.setenv("LLM_API_KEY", "fallback")
    assert Settings(_env_file=None).gemini_key() == "fallback"
