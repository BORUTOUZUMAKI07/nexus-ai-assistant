"""Unit tests for the custom OpenAI-compatible gateway.

These use a fake HTTP client and a stubbed edge-tts, so they need no provider key
and make no network calls. They cover the behaviors that matter for parity: a
successful completion returns the same shape as ``LiteLLMService.complete``, a
failed primary attempt falls through the shared chain, a fatal provider error
skips the rest of that provider's groups, the HTTP client is reused, the circuit
breaker is wired in, streaming reports provider usage when available, STT hits
Groq then Gemini, TTS uses the shared edge-tts helper, and the opt-in cache
short-circuits a repeated deterministic call.
"""

from __future__ import annotations

import io
from typing import Any

import httpx
import pytest
from backend.app.infrastructure.ai import custom_gateway as cg
from backend.app.infrastructure.ai.litellm_client import CHAT_FALLBACK_GROUPS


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
        self.requests: list[dict[str, Any]] = []
        self.urls: list[str] = []
        self.stream_kwargs: list[dict[str, Any]] = []

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *_args: Any) -> bool:
        return False

    async def post(self, url: Any, **kwargs: Any) -> _FakeResponse:
        self.calls += 1
        self.urls.append(str(url))
        self.requests.append(kwargs)
        self.payloads.append(kwargs.get("json") or {})
        response = self._responses[self.calls - 1]
        if isinstance(response, Exception):
            raise response
        return response

    def stream(self, method: str, url: Any, **kwargs: Any) -> _FakeStream:
        self.urls.append(str(url))
        self.stream_kwargs.append(kwargs)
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


def _audio(data: bytes = b"\x1aE\xdf\xa3payload", name: str = "recording.webm") -> io.BytesIO:
    buf = io.BytesIO(data)
    buf.name = name
    return buf


def _fast_chat_only(**kwargs: Any) -> cg.CustomGatewayService:
    """A service with a single ``fast_chat`` deployment.

    The live Router now declares two ``fast_chat`` deployments so weighted
    selection is active. These tests are about chain and retry ownership, so
    they pin one deployment instead of depending on which one selection picks.
    """
    return cg.CustomGatewayService(
        deployments={
            "fast_chat": [
                cg.Deployment(group="fast_chat", model="groq/qwen/qwen3.8-27b", provider="groq"),
            ]
        },
        **kwargs,
    )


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
async def test_complete_uses_the_router_per_group_timeout(monkeypatch):
    client = _FakeClient([_FakeResponse(_payload("qwen/qwen3.8-27b", "OK"))])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)

    await cg.CustomGatewayService().complete(
        messages=[{"role": "user", "content": "hi"}],
        model="fast_chat",
        max_tokens=8,
    )

    assert client.requests[0]["timeout"] == 12.0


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

    result = await _fast_chat_only().complete(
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
async def test_second_deployment_of_a_group_is_not_logged_as_a_cross_group_fallback(monkeypatch):
    """fast_chat's Gemini deployment shares gemini_free's slug; that is in-group.

    Weighted selection across two deployments must not look like a provider
    fallback just because the second slug also names another group.
    """
    events: list[tuple[str, dict]] = []

    class _Logger:
        def warning(self, event, **kwargs):
            events.append((event, kwargs))

        def info(self, event, **kwargs):
            events.append((event, kwargs))

    monkeypatch.setattr(cg, "logger", _Logger())
    client = _FakeClient([_FakeResponse(_payload("gemini-3.5-flash-lite", "in-group"))])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)
    service = cg.CustomGatewayService(
        deployments={
            "fast_chat": [
                _deployment("gemini/gemini-3.5-flash-lite", provider="gemini"),
            ]
        }
    )

    result = await service.complete(messages=[{"role": "user", "content": "hi"}], model="fast_chat", max_tokens=8)

    assert result["content"] == "in-group"
    assert not [kw for name, kw in events if name == "llm_provider_fallback"]


@pytest.mark.asyncio
async def test_fatal_provider_error_skips_rest_of_provider(monkeypatch):
    """A 401 on Groq must not burn the other Groq groups before Gemini."""
    client = _FakeClient([_unauthorized(), _FakeResponse(_payload("gemini-3.5-flash-lite", "from gemini"))])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)

    result = await _fast_chat_only().complete(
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

    await _fast_chat_only(circuit_breaker=breaker).complete(
        messages=[{"role": "user", "content": "hi"}],
        model="fast_chat",
        max_tokens=8,
    )

    # The shared chain is fast_chat -> large_context -> gemini_free -> ...
    assert breaker.allowed[:2] == ["fast_chat", "large_context"]
    assert breaker.failures == ["fast_chat"]
    assert breaker.successes == ["large_context"]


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


@pytest.mark.asyncio
async def test_astream_requests_and_records_provider_usage(monkeypatch):
    from backend.app.infrastructure.ai import litellm_client as lc

    monkeypatch.setattr(lc, "_supports_stream_options", lambda _group: True)
    recorded: dict[str, Any] = {}
    monkeypatch.setattr(cg, "record_provider_usage", lambda **kwargs: recorded.update(kwargs))

    lines = [
        'data: {"model": "qwen/qwen3.8-27b", "choices": [{"delta": {"content": "O"}}]}',
        'data: {"model": "qwen/qwen3.8-27b", "choices": [{"delta": {"content": "K"}}]}',
        'data: {"model": "qwen/qwen3.8-27b", "choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}}',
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
    assert client.stream_kwargs[0]["json"]["stream_options"] == {"include_usage": True}
    assert recorded == {"prompt_tokens": 7, "cached_tokens": 0}


@pytest.mark.asyncio
async def test_transcribe_audio_uses_the_groq_openai_endpoint(monkeypatch):
    client = _FakeClient([_FakeResponse({"text": "hello from groq"})])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)

    text = await cg.CustomGatewayService().transcribe_audio(_audio())

    assert text == "hello from groq"
    assert client.urls[0].endswith("/audio/transcriptions")
    assert client.requests[0]["data"]["model"] == "whisper-large-v3"
    assert client.requests[0]["files"]["file"][0] == "recording.webm"
    assert client.requests[0]["files"]["file"][2] == "audio/webm"


@pytest.mark.asyncio
async def test_transcribe_audio_falls_back_to_gemini_native(monkeypatch):
    client = _FakeClient(
        [
            RuntimeError("groq down"),
            _FakeResponse({"candidates": [{"content": {"parts": [{"text": "hello from gemini"}]}}]}),
        ]
    )
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)

    text = await cg.CustomGatewayService().transcribe_audio(_audio())

    assert text == "hello from gemini"
    assert client.urls[1].endswith(":generateContent")
    assert client.requests[1]["headers"]["x-goog-api-key"] == "test-key"
    assert "inline_data" in client.requests[1]["json"]["contents"][0]["parts"][1]


@pytest.mark.asyncio
async def test_transcribe_audio_disabled_fallback_reraises(monkeypatch):
    monkeypatch.setattr(cg.settings, "STT_FALLBACK_ENABLED", False)
    client = _FakeClient([RuntimeError("groq down")])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)

    with pytest.raises(RuntimeError, match="groq down"):
        await cg.CustomGatewayService().transcribe_audio(_audio())


@pytest.mark.asyncio
async def test_synthesize_speech_uses_the_shared_edge_tts_helper(monkeypatch):
    import edge_tts

    class FakeCommunicate:
        def __init__(self, text, voice):
            self.text = text
            self.voice = voice

        async def stream(self):
            yield {"type": "audio", "data": b"\x00a"}
            yield {"type": "audio", "data": b"\x00b"}

    monkeypatch.setattr(edge_tts, "Communicate", FakeCommunicate)

    audio = await cg.CustomGatewayService().synthesize_speech("hello")

    assert audio == b"\x00a\x00b"


def test_chat_fallback_chain_matches_litellm_and_has_no_duplicates():
    service = cg.CustomGatewayService()
    for group in CHAT_FALLBACK_GROUPS:
        attempts = service._attempt_groups(group)
        assert attempts[0] == group
        assert len(attempts) == len(set(attempts))
    # fast_chat is not itself in the fallback tuple, so its chain is the tuple
    # verbatim after the primary.
    assert service._attempt_groups("fast_chat")[1:] == list(CHAT_FALLBACK_GROUPS)


def test_single_owner_mode_tries_only_the_requested_group():
    """Hybrid hands off to LiteLLM, so this gateway must not also own a chain."""
    service = cg.CustomGatewayService(enable_fallback_chain=False)
    for group in CHAT_FALLBACK_GROUPS:
        assert service._attempt_groups(group) == [group]


def test_effective_max_retries_defaults_to_the_setting(monkeypatch):
    monkeypatch.setattr(cg.settings, "CUSTOM_GATEWAY_MAX_RETRIES", 1)
    assert cg.CustomGatewayService()._effective_max_retries() == 1


@pytest.mark.asyncio
async def test_single_owner_mode_raises_after_the_primary_group(monkeypatch):
    """No in-gateway chain and no retries means one group, one attempt."""
    client = _FakeClient([_status(503), _FakeResponse(_payload("openai/gpt-oss-120b", "should not run"))])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)
    breaker = _RecordingBreaker()
    service = cg.CustomGatewayService(
        deployments={"fast_chat": [_deployment("groq/qwen/qwen3.8-27b")]},
        circuit_breaker=breaker,
        enable_fallback_chain=False,
        max_retries=0,
    )

    with pytest.raises(httpx.HTTPStatusError):
        await service.complete(messages=[{"role": "user", "content": "hi"}], model="fast_chat", max_tokens=8)

    assert client.calls == 1
    assert breaker.allowed == ["fast_chat"]
    assert breaker.failures == ["fast_chat"]


@pytest.mark.asyncio
async def test_retry_override_zero_disables_retries_even_when_configured(monkeypatch):
    monkeypatch.setattr(cg.settings, "CUSTOM_GATEWAY_MAX_RETRIES", 2)
    client = _FakeClient([_status(503), _FakeResponse(_payload("qwen/qwen3.8-27b", "unused"))])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)
    service = cg.CustomGatewayService(
        deployments={"fast_chat": [_deployment("groq/qwen/qwen3.8-27b")]},
        enable_fallback_chain=False,
        max_retries=0,
    )

    with pytest.raises(httpx.HTTPStatusError):
        await service.complete(messages=[{"role": "user", "content": "hi"}], model="fast_chat", max_tokens=8)

    assert client.calls == 1, "the override must win over CUSTOM_GATEWAY_MAX_RETRIES"


def test_count_tokens_matches_the_litellm_service():
    from backend.app.infrastructure.ai.litellm_client import litellm_service

    text = "hello world, this is a token count parity check."
    assert cg.CustomGatewayService().count_tokens(text) == litellm_service.count_tokens(text)


# ── Router policy wiring ─────────────────────────────────────────────────────


def _status(code: int, headers: dict[str, str] | None = None) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    response = httpx.Response(code, request=request, headers=headers or {})
    return httpx.HTTPStatusError("provider error", request=request, response=response)


def _deployment(model: str, *, group: str = "fast_chat", provider: str = "groq", **kwargs: Any) -> Any:
    return cg.Deployment(group=group, model=model, provider=provider, **kwargs)


@pytest.mark.asyncio
async def test_complete_uses_the_weighted_selector_primary(monkeypatch):
    """The selector's first deployment is the one actually called."""

    chosen = _deployment("groq/model-a")
    other = _deployment("groq/model-b")

    class _Selector:
        def order(self, deployments):
            return [chosen, other]

    client = _FakeClient([_FakeResponse(_payload("model-a", "picked"))])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)
    service = cg.CustomGatewayService(
        deployments={"fast_chat": [other, chosen]},
        weight_selector=_Selector(),
    )

    result = await service.complete(messages=[{"role": "user", "content": "hi"}], model="fast_chat", max_tokens=8)

    assert result["content"] == "picked"
    assert client.payloads[0]["model"] == "model-a"


@pytest.mark.asyncio
async def test_transient_failure_is_retried_before_falling_back(monkeypatch):
    monkeypatch.setattr(cg.settings, "CUSTOM_GATEWAY_MAX_RETRIES", 2)
    slept: list[float] = []

    async def _sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(cg.asyncio, "sleep", _sleep)
    client = _FakeClient([_status(503), _FakeResponse(_payload("qwen/qwen3.8-27b", "eventual"))])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)
    breaker = _RecordingBreaker()

    result = await _fast_chat_only(circuit_breaker=breaker).complete(
        messages=[{"role": "user", "content": "hi"}],
        model="fast_chat",
        max_tokens=8,
    )

    assert result["content"] == "eventual"
    assert client.calls == 2
    assert len(slept) == 1
    assert breaker.failures == [], "a retried success is not a breaker failure"
    assert breaker.successes == ["fast_chat"]


@pytest.mark.asyncio
async def test_exhausted_retries_move_to_the_next_group(monkeypatch):
    monkeypatch.setattr(cg.settings, "CUSTOM_GATEWAY_MAX_RETRIES", 2)

    async def _sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(cg.asyncio, "sleep", _sleep)
    client = _FakeClient(
        [
            _status(503),
            _status(503),
            _status(429),
            _FakeResponse(_payload("openai/gpt-oss-120b", "fallback after retries")),
        ]
    )
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)
    breaker = _RecordingBreaker()

    result = await _fast_chat_only(circuit_breaker=breaker).complete(
        messages=[{"role": "user", "content": "hi"}],
        model="fast_chat",
        max_tokens=8,
    )

    assert result["content"] == "fallback after retries"
    assert client.calls == 4, "3 attempts on fast_chat, then one on large_context"
    assert breaker.failures == ["fast_chat"]
    assert breaker.successes == ["large_context"]


@pytest.mark.asyncio
async def test_non_retryable_client_error_fails_over_immediately(monkeypatch):
    monkeypatch.setattr(cg.settings, "CUSTOM_GATEWAY_MAX_RETRIES", 2)
    slept: list[float] = []

    async def _sleep(delay: float) -> None:
        slept.append(delay)

    monkeypatch.setattr(cg.asyncio, "sleep", _sleep)
    client = _FakeClient([_status(400), _FakeResponse(_payload("openai/gpt-oss-120b", "fallback"))])
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)
    breaker = _RecordingBreaker()

    result = await _fast_chat_only(circuit_breaker=breaker).complete(
        messages=[{"role": "user", "content": "hi"}],
        model="fast_chat",
        max_tokens=8,
    )

    assert result["content"] == "fallback"
    assert client.calls == 2
    assert slept == [], "a 400 is not retried"
    assert breaker.failures == ["fast_chat"]


@pytest.mark.asyncio
async def test_a_rate_limited_deployment_is_skipped(monkeypatch):
    client = _FakeClient(
        [
            _FakeResponse(_payload("qwen/qwen3.8-27b", "first")),
            _FakeResponse(_payload("gemini-3.5-flash-lite", "second")),
        ]
    )
    monkeypatch.setattr(cg.httpx, "AsyncClient", lambda **_kwargs: client)
    service = cg.CustomGatewayService(
        deployments={
            "fast_chat": [_deployment("groq/qwen/qwen3.8-27b", rpm=1)],
            "large_context": [_deployment("gemini/gemini-3.5-flash-lite", group="large_context", provider="gemini")],
        }
    )

    first = await service.complete(messages=[{"role": "user", "content": "hi"}], model="fast_chat", max_tokens=8)
    second = await service.complete(messages=[{"role": "user", "content": "hi"}], model="fast_chat", max_tokens=8)

    assert first["content"] == "first"
    assert second["content"] == "second"
    assert [p["model"] for p in client.payloads] == ["qwen/qwen3.8-27b", "gemini-3.5-flash-lite"]


def test_llm_gateway_defaults_to_hybrid():
    from backend.app.core.config import Settings

    assert Settings.model_fields["LLM_GATEWAY"].default == "hybrid"


def test_select_ai_client_returns_hybrid_when_configured(monkeypatch):
    from backend.app.infrastructure.ai import litellm_client as lc
    from backend.app.infrastructure.ai.hybrid_gateway import HybridGatewayService

    monkeypatch.setattr(lc.settings, "LLM_GATEWAY", "hybrid")

    assert isinstance(lc._select_ai_client(), HybridGatewayService)


def test_hybrid_primary_owns_no_fallback_chain_and_no_retries(monkeypatch):
    """LiteLLM is the single fallback owner in hybrid mode."""
    from backend.app.infrastructure.ai import litellm_client as lc

    monkeypatch.setattr(lc.settings, "LLM_GATEWAY", "hybrid")
    client = lc._select_ai_client()

    assert client._primary._fallback_chain_enabled is False
    assert client._primary._max_retries_override == 0


def test_gateway_retry_and_hedge_defaults():
    from backend.app.core.config import Settings

    assert Settings.model_fields["CUSTOM_GATEWAY_MAX_RETRIES"].default == 1
    assert Settings.model_fields["CUSTOM_GATEWAY_HEDGE_ENABLED"].default is False
    assert Settings.model_fields["CUSTOM_GATEWAY_HEDGE_DELAY_SECONDS"].default == 0.8
