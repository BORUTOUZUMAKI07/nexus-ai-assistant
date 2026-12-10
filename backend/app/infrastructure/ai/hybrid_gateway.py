"""Hybrid LLM gateway: custom gateway first, LiteLLM as the safety net.

This is the default gateway. ``LLM_GATEWAY=hybrid`` routes chat completions
through the custom OpenAI-compatible gateway and falls back to the in-process
LiteLLM Router only when the custom path raises. Both sides now share the same
policy surface: ordered fallbacks, weighted deployments, per-deployment RPM/TPM
budgets, and bounded retry/backoff. ``LLM_GATEWAY=custom`` or ``=litellm``
selects one implementation on its own.

Streaming fallback is deliberately conservative. Once the custom gateway has
yielded a chunk, a mid-stream failure is re-raised instead of restarting on
LiteLLM, because replaying the request would duplicate already-delivered text.
The same rule applies to streamed speech.

Speech is not delegated to LiteLLM any more: the custom gateway implements STT
(Groq Whisper + Gemini fallback) and TTS (shared edge-tts helper) itself. This
wrapper tries the primary first for both, and falls back to LiteLLM on failure.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

from backend.app.core.logging import logger
from backend.app.services.observability.fallbacks import count_fallback


def _task_ok(task: asyncio.Future) -> bool:
    """True when a completed task produced a value instead of raising."""
    return not task.cancelled() and task.exception() is None


def _first_chunk_result(task: asyncio.Future) -> tuple[bool, Any, BaseException | None]:
    """Classify a completed ``__anext__`` task as (ok, value, error).

    ``StopAsyncIteration`` means the generator ended without yielding a chunk,
    which is not an error -- it is an empty stream -- so it is reported as
    ``(False, None, None)`` rather than surfaced to the caller.
    """
    if task.cancelled():
        return (False, None, None)
    exc = task.exception()
    if isinstance(exc, StopAsyncIteration):
        return (False, None, None)
    if exc is not None:
        return (False, None, exc)
    return (True, task.result(), None)


async def _race_complete(
    primary_factory: Any,
    fallback_factory: Any,
    *,
    delay: float,
    on_primary_failure: Any,
) -> Any:
    """Return the first successful completion, hedging after ``delay`` seconds.

    The primary is started immediately. If it has not settled within ``delay``,
    the fallback is started too and the first success wins; the loser is
    cancelled. A failure on either side does not abort the race while the other
    is still running, so a slow primary that eventually fails still lets the
    fallback answer.
    """
    primary_task = asyncio.ensure_future(primary_factory())
    fallback_task: asyncio.Future | None = None
    try:
        done, _ = await asyncio.wait({primary_task}, timeout=delay)
        if primary_task in done:
            try:
                return primary_task.result()
            except Exception as exc:
                on_primary_failure(exc)
                return await fallback_factory()

        fallback_task = asyncio.ensure_future(fallback_factory())
        tasks = {primary_task, fallback_task}
        last_exc: Exception | None = None
        while tasks:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                tasks.discard(task)
                try:
                    result = task.result()
                except Exception as exc:
                    if task is primary_task:
                        on_primary_failure(exc)
                    last_exc = exc
                    continue
                losers = list(tasks)
                for loser in losers:
                    loser.cancel()
                if losers:
                    await asyncio.gather(*losers, return_exceptions=True)
                return result
        if last_exc is None:
            raise RuntimeError("hedged completion produced no result")
        raise last_exc
    finally:
        pending = [t for t in (primary_task, fallback_task) if t is not None and not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


class HybridGatewayService:
    """Custom primary with a LiteLLM fallback for chat completions.

    With hedging enabled (off by default), the primary gets
    ``CUSTOM_GATEWAY_HEDGE_DELAY_SECONDS`` to produce a result. If it has not,
    the LiteLLM fallback is started in parallel and the first success wins; the
    loser is cancelled. That caps tail latency at the cost of an extra provider
    call on slow requests.
    """

    def __init__(
        self,
        primary: Any,
        fallback: Any,
        *,
        hedge_enabled: bool | None = None,
        hedge_delay_seconds: float | None = None,
    ):
        self._primary = primary
        self._fallback = fallback
        if hedge_enabled is None or hedge_delay_seconds is None:
            from backend.app.core.config import settings

            if hedge_enabled is None:
                hedge_enabled = bool(settings.CUSTOM_GATEWAY_HEDGE_ENABLED)
            if hedge_delay_seconds is None:
                hedge_delay_seconds = float(settings.CUSTOM_GATEWAY_HEDGE_DELAY_SECONDS)
        self._hedge_enabled = bool(hedge_enabled)
        self._hedge_delay = max(0.0, float(hedge_delay_seconds))

    def _log_primary_failure(self, exc: Exception, model: str, *, stream: bool) -> None:
        logger.warning(
            "hybrid_gateway_stream_primary_failed" if stream else "hybrid_gateway_primary_failed",
            model=model,
            error_type=type(exc).__name__,
            gateway="hybrid",
        )
        count_fallback("hybrid_gateway_primary")

    async def complete(
        self,
        messages: list[dict[str, Any]],
        model: str = "complex_reasoning",
        temperature: float = 0.7,
        max_tokens: int = 4096,
        user_id: str | None = None,
        conversation_id: str | None = None,
        session_name: str | None = None,
        response_format: dict | None = None,
        logprobs: bool = False,
        top_logprobs: int = 0,
    ) -> dict[str, Any]:
        def call_primary() -> Any:
            return self._primary.complete(
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                user_id=user_id,
                conversation_id=conversation_id,
                session_name=session_name,
                response_format=response_format,
                logprobs=logprobs,
                top_logprobs=top_logprobs,
            )

        def call_fallback() -> Any:
            return self._fallback.complete(
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                user_id=user_id,
                conversation_id=conversation_id,
                session_name=session_name,
                response_format=response_format,
                logprobs=logprobs,
                top_logprobs=top_logprobs,
            )

        if self._hedge_enabled:
            return await _race_complete(
                call_primary,
                call_fallback,
                delay=self._hedge_delay,
                on_primary_failure=lambda exc: self._log_primary_failure(exc, model, stream=False),
            )

        try:
            return await call_primary()
        except Exception as exc:
            self._log_primary_failure(exc, model, stream=False)
            return await call_fallback()

    async def completion(
        self,
        messages: list[dict[str, Any]],
        model: str = "complex_reasoning",
        temperature: float = 0.7,
        max_tokens: int = 4096,
        response_format: dict | None = None,
    ) -> str:
        try:
            return await self._primary.completion(
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
            )
        except Exception as exc:
            logger.warning(
                "hybrid_gateway_primary_failed",
                model=model,
                error_type=type(exc).__name__,
                gateway="hybrid",
            )
            count_fallback("hybrid_gateway_primary")
            return await self._fallback.completion(
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
            )

    async def astream(
        self,
        messages: list[dict[str, str]],
        model: str = "complex_reasoning",
        temperature: float = 0.7,
        max_tokens: int = 4096,
        user_id: str | None = None,
    ) -> AsyncGenerator[str, None]:
        def primary_stream() -> AsyncGenerator[str, None]:
            return self._primary.astream(
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                user_id=user_id,
            )

        def fallback_stream() -> AsyncGenerator[str, None]:
            return self._fallback.astream(
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                user_id=user_id,
            )

        async def drain(gen: AsyncGenerator[str, None]) -> AsyncGenerator[str, None]:
            try:
                async for chunk in gen:
                    yield chunk
            except Exception as exc:
                logger.warning(
                    "hybrid_gateway_stream_failed_midstream",
                    model=model,
                    error_type=type(exc).__name__,
                    gateway="hybrid",
                )
                raise

        primary_gen = primary_stream()
        fallback_gen: AsyncGenerator[str, None] | None = None
        primary_first: asyncio.Future | None = None
        fallback_first: asyncio.Future | None = None
        try:
            primary_first = asyncio.ensure_future(primary_gen.__anext__())

            if self._hedge_enabled:
                done, _ = await asyncio.wait({primary_first}, timeout=self._hedge_delay)
            else:
                await asyncio.wait({primary_first})
                done = {primary_first}

            if primary_first in done:
                ok, value, err = _first_chunk_result(primary_first)
                if ok:
                    yield value
                    async for chunk in drain(primary_gen):
                        yield chunk
                    return
                if err is not None:
                    self._log_primary_failure(err, model, stream=True)
                # Empty or failed before the first chunk: hand off sequentially.
                fallback_gen = fallback_stream()
                async for chunk in drain(fallback_gen):
                    yield chunk
                return

            # Hedging: the primary has not produced a first chunk in time.
            logger.info(
                "hybrid_gateway_hedge_started",
                model=model,
                delay=self._hedge_delay,
                gateway="hybrid",
            )
            fallback_gen = fallback_stream()
            fallback_first = asyncio.ensure_future(fallback_gen.__anext__())
            tasks = {primary_first, fallback_first}
            winner: asyncio.Future | None = None
            winner_value: Any = None
            last_exc: Exception | None = None
            while tasks:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    tasks.discard(task)
                    ok, value, err = _first_chunk_result(task)
                    if ok:
                        winner, winner_value = task, value
                        break
                    if err is not None:
                        if task is primary_first:
                            self._log_primary_failure(err, model, stream=True)
                        last_exc = err
                if winner is not None:
                    break
            if winner is None:
                if last_exc is not None:
                    raise last_exc
                return

            # Stop the loser before streaming the winner's remaining chunks.
            if winner is primary_first:
                winner_gen, loser_gen, loser_first = primary_gen, fallback_gen, fallback_first
            else:
                winner_gen, loser_gen, loser_first = fallback_gen, primary_gen, primary_first
            if not loser_first.done():
                loser_first.cancel()
            await asyncio.gather(loser_first, return_exceptions=True)
            try:
                await loser_gen.aclose()
            # Best-effort cleanup: the losing stream may already be closed/cancelling.
            except Exception:  # nosec B110
                pass

            yield winner_value
            async for chunk in drain(winner_gen):
                yield chunk
        finally:
            for task in (primary_first, fallback_first):
                if task is not None and not task.done():
                    task.cancel()
            pending = [t for t in (primary_first, fallback_first) if t is not None]
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            for gen in (primary_gen, fallback_gen):
                if gen is not None:
                    try:
                        await gen.aclose()
                    # Best-effort cleanup during stream teardown.
                    except Exception:  # nosec B110
                        pass

    async def stream_completion(
        self,
        messages: list[dict[str, str]],
        model: str = "complex_reasoning",
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> AsyncGenerator[str, None]:
        async for chunk in self.astream(
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
        ):
            yield chunk

    async def transcribe_audio(self, audio_file: Any, model: str | None = None) -> str:
        try:
            return await self._primary.transcribe_audio(audio_file=audio_file, model=model)
        except Exception as exc:
            logger.warning(
                "hybrid_gateway_audio_primary_failed",
                operation="stt",
                error_type=type(exc).__name__,
                gateway="hybrid",
            )
            count_fallback("hybrid_gateway_primary")
            # The primary may have consumed the upload before failing; rewind so
            # the LiteLLM path transcribes the same bytes instead of nothing.
            if hasattr(audio_file, "seek"):
                audio_file.seek(0)
            return await self._fallback.transcribe_audio(audio_file=audio_file, model=model)

    async def synthesize_speech(self, text: str, voice: str | None = None, model: str | None = None) -> bytes:
        try:
            return await self._primary.synthesize_speech(text=text, voice=voice, model=model)
        except Exception as exc:
            logger.warning(
                "hybrid_gateway_audio_primary_failed",
                operation="tts",
                error_type=type(exc).__name__,
                gateway="hybrid",
            )
            count_fallback("hybrid_gateway_primary")
            return await self._fallback.synthesize_speech(text=text, voice=voice, model=model)

    async def stream_speech(self, text: str, voice: str | None = None, model: str | None = None):
        emitted = False
        try:
            async for chunk in self._primary.stream_speech(text=text, voice=voice, model=model):
                emitted = True
                yield chunk
            return
        except Exception as exc:
            if emitted:
                logger.warning(
                    "hybrid_gateway_stream_failed_midstream",
                    operation="tts",
                    error_type=type(exc).__name__,
                    gateway="hybrid",
                )
                raise
            logger.warning(
                "hybrid_gateway_audio_primary_failed",
                operation="tts_stream",
                error_type=type(exc).__name__,
                gateway="hybrid",
            )
            count_fallback("hybrid_gateway_primary")
        async for chunk in self._fallback.stream_speech(text=text, voice=voice, model=model):
            yield chunk

    def count_tokens(self, text: str, model: str = "complex_reasoning") -> int:
        return self._fallback.count_tokens(text=text, model=model)
