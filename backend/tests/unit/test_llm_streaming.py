import json

import httpx
import pytest

from app.providers.llm import (
    AnthropicProvider,
    GoogleGeminiProvider,
    LLMProviderError,
    OllamaProvider,
    OpenAICompatibleProvider,
    OpenAIProvider,
)


class _SSEBody(httpx.AsyncByteStream):
    def __init__(self, body: str):
        self.body = body.encode()

    async def __aiter__(self):
        for offset in range(0, len(self.body), 19):
            yield self.body[offset : offset + 19]

    async def aclose(self):
        return None


@pytest.mark.asyncio
async def test_openai_stream_yields_text_deltas():
    async def upstream(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.read())["stream"] is True
        return httpx.Response(
            200,
            stream=_SSEBody(
                'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n'
                'data: {"choices":[{"delta":{"content":" world"}}]}\n\n'
                "data: [DONE]\n\n"
            ),
        )

    provider = OpenAIProvider("test-model", "test-key")
    await provider.client.aclose()
    provider.client = httpx.AsyncClient(
        base_url="https://provider.test/v1",
        transport=httpx.MockTransport(upstream),
    )
    try:
        chunks = [
            chunk
            async for chunk in provider.stream(
                prompt="Say hello",
                temperature=0,
                max_tokens=20,
            )
        ]
    finally:
        await provider.close()

    assert chunks == ["Hello", " world"]


@pytest.mark.asyncio
async def test_anthropic_stream_yields_content_block_deltas():
    async def upstream(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=_SSEBody(
                'event: content_block_delta\n'
                'data: {"type":"content_block_delta","delta":{"text":"Hello"}}\n\n'
                'event: message_stop\n'
                'data: {"type":"message_stop"}\n\n'
            ),
        )

    provider = AnthropicProvider("test-model", "test-key")
    await provider.client.aclose()
    provider.client = httpx.AsyncClient(
        base_url="https://provider.test/v1",
        transport=httpx.MockTransport(upstream),
    )
    try:
        chunks = [chunk async for chunk in provider.stream("Say hello")]
    finally:
        await provider.close()

    assert chunks == ["Hello"]


@pytest.mark.asyncio
async def test_google_gemini_complete_parses_usage_and_json_mode():
    captured = {}

    async def upstream(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["key"] = request.headers.get("x-goog-api-key")
        captured["payload"] = json.loads(request.read())
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": '{"ok":'}, {"text": "true}"}]}}],
                "usageMetadata": {
                    "totalTokenCount": 17,
                    "promptTokenCount": 10,
                    "candidatesTokenCount": 7,
                },
                "modelVersion": "gemini-test",
            },
        )

    class _PassThroughCircuitBreaker:
        async def call(self, operation):
            return await operation()

    provider = GoogleGeminiProvider("models/gemini-test", "test-key")
    await provider.client.aclose()
    provider.client = httpx.AsyncClient(
        base_url="https://provider.test/v1beta",
        headers={"x-goog-api-key": "test-key"},
        transport=httpx.MockTransport(upstream),
    )

    async def get_breaker():
        return _PassThroughCircuitBreaker()

    provider._get_circuit_breaker = get_breaker
    try:
        result = await provider.complete(
            "Return JSON",
            response_format={"type": "json_object"},
        )
    finally:
        await provider.close()

    assert captured["path"].endswith("/models/gemini-test:generateContent")
    assert captured["key"] == "test-key"
    assert captured["payload"]["generationConfig"]["responseMimeType"] == "application/json"
    assert result == {
        "text": '{"ok":true}',
        "tokens_used": 17,
        "input_tokens": 10,
        "output_tokens": 7,
        "estimated_cost": None,
        "raw_model": "gemini-test",
    }


@pytest.mark.asyncio
async def test_ollama_provider_uses_local_openai_compatible_endpoint_without_key():
    provider = OllamaProvider("llama3")
    try:
        assert provider.base_url == "http://localhost:11434/v1"
        assert "authorization" not in provider.client.headers
        assert provider._estimate_cost({"total_tokens": 10}) is None
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_openai_compatible_provider_requires_operator_configured_base_url():
    with pytest.raises(LLMProviderError, match="base URL is required"):
        OpenAICompatibleProvider("custom-model")
