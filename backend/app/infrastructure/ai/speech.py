"""Provider-agnostic speech helpers shared by every gateway.

TTS is Microsoft Edge neural voices via ``edge-tts``: free, key-less, and not an
LLM-provider call at all, so routing it "through LiteLLM" never made sense. Both
the LiteLLM service and the custom gateway call these helpers directly, which is
what makes the two implementations genuinely equivalent for speech instead of
one delegating to the other.

STT is deliberately *not* here: the LiteLLM path uses ``litellm.atranscription``
while the custom gateway speaks the provider's OpenAI-compatible HTTP API
directly, so they are different clients by design. Both still share the prompt
and MIME mapping from ``litellm_client`` so the transcript contract matches.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator

import edge_tts
from backend.app.core.config import settings
from backend.app.core.logging import logger
from backend.app.infrastructure.resilience.guards import InFlightLimiter

# The only TTS engine this codebase ships, and the only container edge-tts can
# emit. Both were declared as settings (TTS_MODEL, TTS_FORMAT) and read by
# nothing, so pointing them at anything else was silently a no-op.
_TTS_ENGINES = {"edge-tts"}
_TTS_MEDIA_TYPES = {"mp3": "audio/mpeg"}

# TTS edge-tts opens a websocket to Microsoft; bound concurrent calls and
# per-call duration so a hung websocket cannot occupy a worker indefinitely.
# One limiter for the whole process, shared by every gateway, so the cap is a
# real concurrency ceiling rather than a per-gateway one.
_tts_in_flight = InFlightLimiter(max_in_flight=settings.TTS_MAX_CONCURRENT)


def tts_media_type() -> str:
    """Validate the configured TTS engine/format and return the HTTP media type.

    edge-tts streams a single fixed encoding (24 kHz, 48 kbit/s, mono MP3) and
    offers no model selection, so these two settings cannot in fact steer the
    output. What they can do is be checked: rather than accept a value and
    quietly ignore it, an unsupported engine or format is rejected with a
    message naming the supported ones. That is the difference between a
    misconfiguration that is visible and one that is not.
    """
    engine = (settings.TTS_MODEL or "").strip().lower()
    fmt = (settings.TTS_FORMAT or "").strip().lower().lstrip(".")

    if engine not in _TTS_ENGINES:
        raise ValueError(
            f"TTS_MODEL={settings.TTS_MODEL!r} is not a supported TTS engine. "
            f"Supported: {', '.join(sorted(_TTS_ENGINES))}."
        )
    if fmt not in _TTS_MEDIA_TYPES:
        raise ValueError(
            f"TTS_FORMAT={settings.TTS_FORMAT!r} is not a format edge-tts can "
            f"produce. Supported: {', '.join(sorted(_TTS_MEDIA_TYPES))}."
        )
    return _TTS_MEDIA_TYPES[fmt]


async def synthesize_speech(text: str, voice: str | None = None) -> bytes:
    """Synthesize speech to raw MP3 bytes with Microsoft Edge neural voices.

    ``voice`` is an edge-tts voice id (default ``settings.TTS_VOICE``). No
    provider key or billing is ever required. The configured engine/format is
    validated first so a bad TTS_MODEL/TTS_FORMAT fails here rather than
    producing an empty or surprising body.
    """
    tts_media_type()
    voice_id = voice or settings.TTS_VOICE
    async with _tts_in_flight.acquire("tts"):
        try:
            async with asyncio.timeout(settings.TTS_TIMEOUT_SECONDS):
                communicate = edge_tts.Communicate(text, voice=voice_id)
                chunks: list[bytes] = []
                async for chunk in communicate.stream():
                    if chunk.get("type") == "audio":
                        chunks.append(chunk["data"])
                audio = b"".join(chunks)
                if not audio:
                    raise RuntimeError("Edge TTS returned no audio data")
                return audio
        except Exception as exc:
            logger.error("tts_synthesis_failed", error=str(exc))
            raise


async def stream_speech(text: str, voice: str | None = None) -> AsyncGenerator[bytes, None]:
    """Stream speech audio chunks as edge-tts generates them.

    The chunked path is what keeps time-to-first-byte low (<200 ms on a warm
    connection) for sentence-level or progressive playback.
    """
    tts_media_type()
    voice_id = voice or settings.TTS_VOICE
    async with _tts_in_flight.acquire("tts"):
        try:
            async with asyncio.timeout(settings.TTS_TIMEOUT_SECONDS):
                communicate = edge_tts.Communicate(text, voice=voice_id)
                async for chunk in communicate.stream():
                    if chunk.get("type") == "audio" and chunk.get("data"):
                        yield chunk["data"]
        except Exception as exc:
            logger.error("tts_streaming_failed", error=str(exc))
            raise
