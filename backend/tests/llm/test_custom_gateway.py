"""Unit tests for the custom OpenAI-compatible gateway PoC.

These use a fake HTTP client, so they need no provider key and make no network
calls. They cover the behaviors that matter for the PoC: a successful completion
returns the same shape as ``LiteLLMService.complete``, a failed primary attempt
falls through to the next group, a fatal provider error skips the rest of that
provider's groups, the HTTP client is reused across calls, the circuit breaker is
wired in, and the opt-in cache short-circuits a repeated deterministic call.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from backend.app.infrastructure.ai import custom_gateway as cg


class _FakeResponse:
    def __init__(self, payload: dict[str, Any]):
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeStream:
    def __init__(self, lines: list[str]):
        self._lines = lines

    def raise_for_status(self) -> None:
        return None

    async def __aenter__(self) -> "_FakeStream":
        return self

    async def __aexit__(self, *_args: Any) -> bool:
        return False

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class _FakeClient:
    def __init__(self, responses: list[Any], lines: list[str] | None = None):
        self._responses = responses
        self._lines = lines or []
        self.calls = 0
        self.payloads: list[dict[str, Any]] = []

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *_args: Any) -> bool:
        return False

    async def post(self, *_args: Any, **_kwargs: Any) -> _FakeResponse:
        self.payloads.append(_kwargs.get("json") or {})
        response = self._responses[self.calls]
        self.calls += 1
        if isinstance(response, Exception):
            raise response
        return response

    def stream(self, *_args: Any, **_kwargs: Any) -> _FakeStream:
        return _FakeStream(self._lines)


class _RecordingBreaker:
    def __init__(self) -> None:
        self.allowed: list[str] = []
        self.failures: list[str] = []
        self.successes: list[str] = []

    async def allow(self, name: str) -> bool:
        self.allowed.append(name)
        return True

    async def record_failure(self, name: str) -> None:
        self.failures.append(name)

    async def record_success(self, name: str) -> None:
        self.successes.append(name)


def _payload(model: str, content: str = "OK") -> dict[str, Any]:
    return {
        "model": model,
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 1},
    }


def _unauthorized() -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    response = httpx.Response(401, request=request)
    return httpx.HTTPStatusError("unauthorized", request=request, response=response)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(cg, "_provider_api_key", lambda _provider: "test-key")
    monkeypatch.setattr(cg, "_cost_usd", lambda *_args, **_kwargs: (0.0, True))
    monkeypatch.setattr(cg, "charge_tokens", lambda _n: None)
    monkeypatch.setattr(cg, "record_provider_usage", lambda **_kwargs: None)
    monkeypatch.setattr(cg, "count_fallback", lambda _name: None)


@pytest.mark.asyncio
async def test_complete_returns_litellm_compatible_shape(monkeypatch):
    client = _FakeClient([_FakeResponse(_payload("qwen/qwen3.8-27b", "OK"))])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)

    result = await cg.CustomGatewayService().complete(
        messages=[{"role": "user", "content": "hi"}],
        model="fast_chat",
        max_tokens=8,
    )

    assert result["content"] == "OK"
    assert result["model"] == "qwen/qwen3.8-27b"
    assert result["tokens_input"] == 5
    assert result["tokens_output"] == 1
    assert result["cost_usd"] == 0.0
    assert result["pricing_known"] is True
    assert result["logprobs"] is None


@pytest.mark.asyncio
async def test_http_client_is_reused_across_calls(monkeypatch):
    client = _FakeClient(
        [
            _FakeResponse(_payload("qwen/qwen3.8-27b", "one")),
            _FakeResponse(_payload("qwen/qwen3.8-27b", "two")),
        ]
    )
    created = 0

    def _factory(**_kwargs: Any) -> _FakeClient:
        nonlocal created
        created += 1
        return client

    monkeypatch.setattr(cg.httpx, "AsyncClient", _factory)
    service = cg.CustomGatewayService()

    first = await service.complete(messages=[{"role": "user", "content": "hi"}], model="fast_chat", max_tokens=8)
    second = await service.complete(messages=[{"role": "user", "content": "hi"}], model="fast_chat", max_tokens=8)

    assert first["content"] == "one"
    assert second["content"] == "two"
    assert created == 1, "the pooled client should be created once per service"
    assert client.calls == 2


@pytest.mark.asyncio
async def test_complete_falls_back_after_primary_failure(monkeypatch):
    client = _FakeClient(
        [
            RuntimeError("primary down"),
            _FakeResponse(_payload("openai/gpt-oss-120b", "fallback answer")),
        ]
    )
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)

    events: list[tuple[str, dict]] = []

    class _Logger:
        def warning(self, event, **kwargs):
            events.append((event, kwargs))

        def info(self, event, **kwargs):
            events.append((event, kwargs))

    monkeypatch.setattr(cg, "logger", _Logger())

    result = await cg.CustomGatewayService().complete(
        messages=[{"role": "user", "content": "hi"}],
        model="fast_chat",
        max_tokens=8,
    )

    assert result["content"] == "fallback answer"
    assert result["model"] == "openai/gpt-oss-120b"
    assert client.calls == 2
    fallback_events = [kw for name, kw in events if name == "llm_provider_fallback"]
    assert fallback_events
    assert fallback_events[0]["resolved_group"] == "complex_reasoning"


@pytest.mark.asyncio
async def test_fatal_provider_error_skips_rest_of_provider(monkeypatch):
    """A 401 on Groq must not burn the other Groq groups before Gemini."""
    client = _FakeClient([_unauthorized(), _FakeResponse(_payload("gemini-3.5-flash-lite", "from gemini"))])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)

    result = await cg.CustomGatewayService().complete(
        messages=[{"role": "user", "content": "hi"}],
        model="fast_chat",
        max_tokens=8,
    )

    assert result["content"] == "from gemini"
    posted = [p["model"] for p in client.payloads]
    assert posted == ["qwen/qwen3.8-27b", "gemini-3.5-flash-lite"], posted


@pytest.mark.asyncio
async def test_complete_records_breaker_outcomes(monkeypatch):
    client = _FakeClient(
        [
            RuntimeError("primary down"),
            _FakeResponse(_payload("openai/gpt-oss-120b", "fallback answer")),
        ]
    )
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)
    breaker = _RecordingBreaker()

    await cg.CustomGatewayService(circuit_breaker=breaker).complete(
        messages=[{"role": "user", "content": "hi"}],
        model="fast_chat",
        max_tokens=8,
    )

    assert breaker.allowed[:2] == ["fast_chat", "complex_reasoning"]
    assert breaker.failures == ["fast_chat"]
    assert breaker.successes == ["complex_reasoning"]


@pytest.mark.asyncio
async def test_cache_short_circuits_repeated_deterministic_call(monkeypatch):
    client = _FakeClient([_FakeResponse(_payload("qwen/qwen3.8-27b", "cached"))])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)
    monkeypatch.setattr(cg.settings, "LLM_GATEWAY_CACHE_ENABLED", True)
    service = cg.CustomGatewayService()

    first = await service.complete(
        messages=[{"role": "user", "content": "hi"}],
        model="fast_chat",
        temperature=0.0,
        max_tokens=8,
    )
    second = await service.complete(
        messages=[{"role": "user", "content": "hi"}],
        model="fast_chat",
        temperature=0.0,
        max_tokens=8,
    )

    assert first["content"] == "cached"
    assert second["content"] == "cached"
    assert second["cached"] is True
    assert second["cost_usd"] == 0.0
    assert client.calls == 1, "the second call should be served from the cache"


@pytest.mark.asyncio
async def test_astream_yields_delta_content(monkeypatch):
    lines = [
        'data: {"choices": [{"delta": {"content": "O"}}]}',
        'data: {"choices": [{"delta": {"content": "K"}}]}',
        "data: [DONE]",
    ]
    client = _FakeClient([], lines=lines)
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)

    chunks = [
        chunk
        async for chunk in cg.CustomGatewayService().astream(
            messages=[{"role": "user", "content": "hi"}],
            model="fast_chat",
            max_tokens=8,
        )
    ]

    assert chunks == ["O", "K"]


def test_fallback_chain_has_no_duplicate_primary():
    service = cg.CustomGatewayService()
    for group in cg._FALLBACKS:
        attempts = service._attempt_groups(group)
        assert attempts[0] == group
        assert len(attempts) == len(set(attempts))
