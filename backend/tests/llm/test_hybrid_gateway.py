"""Unit tests for the hybrid gateway (custom primary, LiteLLM fallback)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from backend.app.infrastructure.ai import hybrid_gateway as hg


class _FakeGateway:
    def __init__(
        self,
        *,
        result: dict[str, Any] | None = None,
        error: Exception | None = None,
        delay: float = 0.0,
        stream_delay: float = 0.0,
    ):
        self.result = result or {"content": "ok", "model": "fake"}
        self.error = error
        self.delay = delay
        self.stream_delay = stream_delay
        self.complete_calls = 0
        self.stream_calls = 0
        self.transcribe_calls = 0
        self.synthesize_calls = 0
        self.stream_speech_calls = 0
        self.chunks: list[str] = ["a", "b"]
        self.audio_text = "transcript"
        self.audio_bytes = b"audio"

    async def complete(self, **_kwargs: Any) -> dict[str, Any]:
        self.complete_calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.result

    async def completion(self, **_kwargs: Any) -> str:
        self.complete_calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return str(self.result.get("content", ""))

    async def astream(self, **_kwargs: Any) -> AsyncGenerator[str, None]:
        self.stream_calls += 1
        if self.stream_delay:
            await asyncio.sleep(self.stream_delay)
        if self.error is not None:
            raise self.error
        for chunk in self.chunks:
            yield chunk

    async def transcribe_audio(self, **_kwargs: Any) -> str:
        self.transcribe_calls += 1
        if self.error is not None:
            raise self.error
        return self.audio_text

    async def synthesize_speech(self, **_kwargs: Any) -> bytes:
        self.synthesize_calls += 1
        if self.error is not None:
            raise self.error
        return self.audio_bytes

    async def stream_speech(self, **_kwargs: Any) -> AsyncGenerator[bytes, None]:
        self.stream_speech_calls += 1
        if self.error is not None:
            raise self.error
        yield b"a"
        yield b"b"

    def count_tokens(self, text: str, model: str = "x") -> int:
        return len(text)


class _PartialGateway(_FakeGateway):
    async def astream(self, **_kwargs: Any) -> AsyncGenerator[str, None]:
        self.stream_calls += 1
        yield "first"
        raise RuntimeError("mid-stream failure")


class _PartialSpeechGateway(_FakeGateway):
    async def stream_speech(self, **_kwargs: Any) -> AsyncGenerator[bytes, None]:
        self.stream_speech_calls += 1
        yield b"first"
        raise RuntimeError("mid-stream speech failure")


@pytest.fixture(autouse=True)
def _no_metrics(monkeypatch):
    monkeypatch.setattr(hg, "count_fallback", lambda _name: None)


@pytest.mark.asyncio
async def test_complete_uses_primary_when_it_succeeds():
    primary = _FakeGateway(result={"content": "primary", "model": "custom"})
    fallback = _FakeGateway(result={"content": "fallback", "model": "litellm"})
    gateway = hg.HybridGatewayService(primary=primary, fallback=fallback)

    result = await gateway.complete(messages=[{"role": "user", "content": "hi"}])

    assert result["content"] == "primary"
    assert primary.complete_calls == 1
    assert fallback.complete_calls == 0


@pytest.mark.asyncio
async def test_complete_falls_back_to_litellm_on_error():
    primary = _FakeGateway(error=RuntimeError("custom down"))
    fallback = _FakeGateway(result={"content": "fallback", "model": "litellm"})
    gateway = hg.HybridGatewayService(primary=primary, fallback=fallback)

    result = await gateway.complete(messages=[{"role": "user", "content": "hi"}])

    assert result["content"] == "fallback"
    assert primary.complete_calls == 1
    assert fallback.complete_calls == 1


@pytest.mark.asyncio
async def test_stream_falls_back_only_before_first_chunk():
    primary = _FakeGateway(error=RuntimeError("custom down"))
    fallback = _FakeGateway()
    gateway = hg.HybridGatewayService(primary=primary, fallback=fallback)

    chunks = [chunk async for chunk in gateway.astream(messages=[{"role": "user", "content": "hi"}])]

    assert chunks == ["a", "b"]
    assert primary.stream_calls == 1
    assert fallback.stream_calls == 1


@pytest.mark.asyncio
async def test_stream_does_not_replay_after_partial_output():
    primary = _PartialGateway()
    fallback = _FakeGateway()
    gateway = hg.HybridGatewayService(primary=primary, fallback=fallback)

    received: list[str] = []
    with pytest.raises(RuntimeError, match="mid-stream"):
        async for chunk in gateway.astream(messages=[{"role": "user", "content": "hi"}]):
            received.append(chunk)

    assert received == ["first"]
    assert fallback.stream_calls == 0


@pytest.mark.asyncio
async def test_transcribe_audio_uses_primary_and_falls_back():
    primary = _FakeGateway(error=RuntimeError("groq down"))
    primary.audio_text = "primary transcript"
    fallback = _FakeGateway()
    fallback.audio_text = "fallback transcript"
    gateway = hg.HybridGatewayService(primary=primary, fallback=fallback)

    text = await gateway.transcribe_audio(audio_file=object())

    assert text == "fallback transcript"
    assert primary.transcribe_calls == 1
    assert fallback.transcribe_calls == 1


@pytest.mark.asyncio
async def test_synthesize_speech_falls_back_on_error():
    primary = _FakeGateway(error=RuntimeError("tts down"))
    primary.audio_bytes = b"primary audio"
    fallback = _FakeGateway()
    fallback.audio_bytes = b"fallback audio"
    gateway = hg.HybridGatewayService(primary=primary, fallback=fallback)

    audio = await gateway.synthesize_speech(text="hello")

    assert audio == b"fallback audio"
    assert primary.synthesize_calls == 1
    assert fallback.synthesize_calls == 1


@pytest.mark.asyncio
async def test_stream_speech_does_not_replay_after_partial_output():
    primary = _PartialSpeechGateway()
    fallback = _FakeGateway()
    gateway = hg.HybridGatewayService(primary=primary, fallback=fallback)

    received: list[bytes] = []
    with pytest.raises(RuntimeError, match="mid-stream speech"):
        async for chunk in gateway.stream_speech(text="hello"):
            received.append(chunk)

    assert received == [b"first"]
    assert fallback.stream_speech_calls == 0


def test_count_tokens_delegates_to_fallback():
    primary = _FakeGateway()
    fallback = _FakeGateway()
    gateway = hg.HybridGatewayService(primary=primary, fallback=fallback)

    assert gateway.count_tokens("abcd") == 4


# ── Opt-in hedging ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_hedging_is_off_by_default_and_never_starts_the_fallback_early():
    primary = _FakeGateway(result={"content": "primary"}, delay=0.02)
    fallback = _FakeGateway(result={"content": "fallback"})
    gateway = hg.HybridGatewayService(primary=primary, fallback=fallback, hedge_enabled=False)

    result = await gateway.complete(messages=[{"role": "user", "content": "hi"}])

    assert result["content"] == "primary"
    assert fallback.complete_calls == 0


@pytest.mark.asyncio
async def test_hedge_returns_the_primary_when_it_finishes_first():
    primary = _FakeGateway(result={"content": "primary"})
    fallback = _FakeGateway(result={"content": "fallback"}, delay=0.05)
    gateway = hg.HybridGatewayService(
        primary=primary,
        fallback=fallback,
        hedge_enabled=True,
        hedge_delay_seconds=0.5,
    )

    result = await gateway.complete(messages=[{"role": "user", "content": "hi"}])

    assert result["content"] == "primary"
    assert fallback.complete_calls == 0, "the hedge should not fire for a fast primary"


@pytest.mark.asyncio
async def test_hedge_starts_the_fallback_when_the_primary_is_slow():
    primary = _FakeGateway(result={"content": "primary"}, delay=0.2)
    fallback = _FakeGateway(result={"content": "fallback"})
    gateway = hg.HybridGatewayService(
        primary=primary,
        fallback=fallback,
        hedge_enabled=True,
        hedge_delay_seconds=0.01,
    )

    result = await gateway.complete(messages=[{"role": "user", "content": "hi"}])

    assert result["content"] == "fallback"
    assert primary.complete_calls == 1
    assert fallback.complete_calls == 1


@pytest.mark.asyncio
async def test_hedge_falls_back_when_the_primary_fails_after_the_delay():
    primary = _FakeGateway(error=RuntimeError("custom slow down"), delay=0.05)
    fallback = _FakeGateway(result={"content": "fallback"})
    gateway = hg.HybridGatewayService(
        primary=primary,
        fallback=fallback,
        hedge_enabled=True,
        hedge_delay_seconds=0.01,
    )

    result = await gateway.complete(messages=[{"role": "user", "content": "hi"}])

    assert result["content"] == "fallback"
    assert fallback.complete_calls == 1


@pytest.mark.asyncio
async def test_hedged_stream_uses_the_primary_when_its_first_chunk_is_fast():
    primary = _FakeGateway()
    primary.chunks = ["p1", "p2"]
    fallback = _FakeGateway(stream_delay=0.05)
    gateway = hg.HybridGatewayService(
        primary=primary,
        fallback=fallback,
        hedge_enabled=True,
        hedge_delay_seconds=0.5,
    )

    chunks = [chunk async for chunk in gateway.astream(messages=[{"role": "user", "content": "hi"}])]

    assert chunks == ["p1", "p2"]
    assert fallback.stream_calls == 0


@pytest.mark.asyncio
async def test_hedged_stream_switches_to_the_fallback_after_a_slow_first_chunk():
    primary = _FakeGateway(stream_delay=0.2)
    primary.chunks = ["p1", "p2"]
    fallback = _FakeGateway()
    fallback.chunks = ["f1", "f2"]
    gateway = hg.HybridGatewayService(
        primary=primary,
        fallback=fallback,
        hedge_enabled=True,
        hedge_delay_seconds=0.01,
    )

    chunks = [chunk async for chunk in gateway.astream(messages=[{"role": "user", "content": "hi"}])]

    assert chunks == ["f1", "f2"]
    assert primary.stream_calls == 1
    assert fallback.stream_calls == 1


@pytest.mark.asyncio
async def test_hedged_stream_does_not_replay_after_partial_output():
    primary = _PartialGateway()
    fallback = _FakeGateway()
    gateway = hg.HybridGatewayService(
        primary=primary,
        fallback=fallback,
        hedge_enabled=True,
        hedge_delay_seconds=0.5,
    )

    received: list[str] = []
    with pytest.raises(RuntimeError, match="mid-stream"):
        async for chunk in gateway.astream(messages=[{"role": "user", "content": "hi"}]):
            received.append(chunk)

    assert received == ["first"]
    assert fallback.stream_calls == 0
