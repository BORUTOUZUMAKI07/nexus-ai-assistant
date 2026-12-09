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

from collections.abc import AsyncGenerator
from typing import Any

from backend.app.core.logging import logger
from backend.app.services.observability.fallbacks import count_fallback


class HybridGatewayService:
    """Custom primary with a LiteLLM fallback for chat completions."""

    def __init__(self, primary: Any, fallback: Any):
        self._primary = primary
        self._fallback = fallback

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
        try:
            return await self._primary.complete(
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
        except Exception as exc:
            logger.warning(
                "hybrid_gateway_primary_failed",
                model=model,
                error_type=type(exc).__name__,
                gateway="hybrid",
            )
            count_fallback("hybrid_gateway_primary")
            return await self._fallback.complete(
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
        emitted = False
        try:
            async for chunk in self._primary.astream(
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                user_id=user_id,
            ):
                emitted = True
                yield chunk
            return
        except Exception as exc:
            if emitted:
                logger.warning(
                    "hybrid_gateway_stream_failed_midstream",
                    model=model,
                    error_type=type(exc).__name__,
                    gateway="hybrid",
                )
                raise
            logger.warning(
                "hybrid_gateway_stream_primary_failed",
                model=model,
                error_type=type(exc).__name__,
                gateway="hybrid",
            )
            count_fallback("hybrid_gateway_primary")
        async for chunk in self._fallback.astream(
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            user_id=user_id,
        ):
            yield chunk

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
