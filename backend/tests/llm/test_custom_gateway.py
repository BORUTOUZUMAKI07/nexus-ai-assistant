"""Unit tests for the custom OpenAI-compatible gateway PoC.

These use a fake HTTP client, so they need no provider key and make no network
calls. They cover the two behaviors that matter for the PoC: a successful
completion returns the same shape as ``LiteLLMService.complete``, and a failed
primary attempt falls through to the next group.
"""

from __future__ import annotations

import json
from typing import Any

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

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *_args: Any) -> bool:
        return False

    async def post(self, *_args: Any, **_kwargs: Any) -> _FakeResponse:
        response = self._responses[self.calls]
        self.calls += 1
        if isinstance(response, Exception):
            raise response
        return response

    def stream(self, *_args: Any, **_kwargs: Any) -> _FakeStream:
        return _FakeStream(self._lines)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(cg, "_provider_api_key", lambda _provider: "test-key")
    monkeypatch.setattr(cg, "_cost_usd", lambda *_args, **_kwargs: 0.0)
    monkeypatch.setattr(cg, "charge_tokens", lambda _n: None)
    monkeypatch.setattr(cg, "record_provider_usage", lambda **_kwargs: None)
    monkeypatch.setattr(cg, "count_fallback", lambda _name: None)


@pytest.mark.asyncio
async def test_complete_returns_litellm_compatible_shape(monkeypatch):
    payload = {
        "model": "qwen/qwen3.8-27b",
        "choices": [{"message": {"content": "OK"}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 1},
    }
    client = _FakeClient([_FakeResponse(payload)])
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
    assert result["logprobs"] is None


@pytest.mark.asyncio
async def test_complete_falls_back_after_primary_failure(monkeypatch):
    fallback_payload = {
        "model": "openai/gpt-oss-120b",
        "choices": [{"message": {"content": "fallback answer"}}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 2},
    }
    client = _FakeClient([RuntimeError("primary down"), _FakeResponse(fallback_payload)])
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
