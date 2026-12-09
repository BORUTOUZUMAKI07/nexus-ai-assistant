"""Small custom LLM gateway PoC (OpenAI-compatible).

This is an intentionally small, benchmarkable alternative to the in-process
LiteLLM Router. It keeps the same `ai_client` interface used by Nexus code:
`complete`, `completion`, `astream`, `stream_completion`, `synthesize_speech`,
`stream_speech`, and `transcribe_audio`.

What it does (PoC scope):
- routes model/group names using the same group->model mapping as litellm_client
- calls OpenAI-compatible chat-completions endpoints (Groq/OpenRouter/Gemini)
- applies simple fallback chains on error/empty output
- logs latency, token usage, estimated cost, and fallback events
- respects BYOK keys via the existing ContextVar bridge

What it does NOT do (LiteLLM still does more):
- full provider-specific feature parity, retries/cooldowns, caching, budgets UI,
  or the full Router policy surface. Use `LLM_GATEWAY=litellm` for production.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncGenerator
from typing import Any

import httpx
import litellm
from backend.app.core.config import settings
from backend.app.core.logging import logger
from backend.app.core.spend import BudgetExhaustedError, budget_exhausted, charge_tokens, record_provider_usage
from backend.app.services.llm.byok import get_byok_key
from backend.app.services.llm.text_cleanup import strip_model_artifacts
from backend.app.services.observability.fallbacks import count_fallback

# NOTE: helpers are imported lazily from litellm_client inside methods where
# needed to avoid a circular import (litellm_client selects this gateway).

# OpenAI-compatible chat-completions endpoints (official docs patterns).
_PROVIDER_BASE_URLS: dict[str, str] = {
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    # Gemini's OpenAI-compatible endpoint (Google AI docs).
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
}

# Keep fallback behavior explicit and small; mirrors the intent of router.fallbacks.
_FALLBACKS: dict[str, list[str]] = {
    "fast_chat": ["complex_reasoning", "large_context", "gemini_free", "vision_analysis", "liquid_fallback"],
    "complex_reasoning": ["fast_chat", "large_context", "gemini_free", "vision_analysis", "liquid_fallback"],
    "large_context": ["complex_reasoning", "fast_chat", "gemini_free", "vision_analysis", "liquid_fallback"],
    "vision_analysis": ["gemini_free", "vision_fallback", "fast_chat", "complex_reasoning"],
    "vision_fallback": ["gemini_free", "fast_chat", "complex_reasoning"],
    "gemini_free": ["fast_chat", "complex_reasoning", "large_context"],
    "liquid_fallback": ["fast_chat", "complex_reasoning"],
}


def _provider_api_key(provider: str) -> str | None:
    byok = get_byok_key(provider)
    if byok:
        return byok
    return {
        "groq": settings.GROQ_API_KEY,
        "openrouter": settings.OPENROUTER_API_KEY,
        "gemini": settings.GEMINI_API_KEY,
    }.get(provider)


def _cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    # All configured models are free-tier in this PoC; keep cost calculation honest
    # and cheap. If a paid model is configured, use LiteLLM's cost map.
    try:
        prompt_cost, completion_cost = litellm.cost_per_token(
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        return float(prompt_cost or 0.0) + float(completion_cost or 0.0)
    except Exception:
        return 0.0


def _cached_tokens(usage: Any) -> int:
    """Cached prompt tokens from a plain OpenAI-compatible usage dict."""
    if not isinstance(usage, dict):
        return 0
    details = usage.get("prompt_tokens_details")
    candidates = [
        details.get("cached_tokens") if isinstance(details, dict) else None,
        usage.get("cache_read_input_tokens"),
        usage.get("prompt_cache_hit_tokens"),
    ]
    for value in candidates:
        try:
            if value:
                return int(value)
        except (TypeError, ValueError):
            continue
    return 0


class CustomGatewayService:
    """Minimal OpenAI-compatible gateway with routing/fallback/observability."""

    def __init__(self, timeout_seconds: float = 30.0):
        self.timeout_seconds = timeout_seconds

    def _attempt_groups(self, group: str) -> list[str]:
        fallbacks = _FALLBACKS.get(group, [])
        return [group] + [g for g in fallbacks if g != group]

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
        from .litellm_client import (
            _extract_logprobs,
            _last_resolved_model,
            _normalize_messages,
            resolve_model_group,
            resolve_provider,
            resolve_provider_model,
        )

        blocked, reason = budget_exhausted()
        if blocked:
            logger.warning("llm_call_refused_budget", model=model, reason=reason, gateway="custom")
            raise BudgetExhaustedError(reason)

        group = resolve_model_group(model)
        attempts = self._attempt_groups(group)
        start = time.perf_counter()
        last_exc: Exception | None = None
        discarded_tokens = 0

        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            for attempt_group in attempts:
                provider_model = resolve_provider_model(attempt_group)
                provider = resolve_provider(attempt_group)
                base_url = _PROVIDER_BASE_URLS.get(provider)
                api_key = _provider_api_key(provider)
                if not base_url or not api_key:
                    last_exc = RuntimeError(f"Missing base URL or API key for provider '{provider}'")
                    logger.warning("custom_gateway_missing_provider", model=attempt_group, provider=provider)
                    continue

                payload: dict[str, Any] = {
                    "model": provider_model.split("/", 1)[-1]
                    if provider != "openrouter"
                    else provider_model.removeprefix("openrouter/"),
                    "messages": _normalize_messages(messages),
                    "temperature": temperature,
                    "max_tokens": min(max(max_tokens, 1), 1000)
                    if attempt_group in ("fast_chat", "complex_reasoning")
                    else max_tokens,
                }
                if response_format:
                    payload["response_format"] = response_format
                if logprobs:
                    payload["logprobs"] = True
                    payload["top_logprobs"] = top_logprobs or 20

                headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
                try:
                    resp = await client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                except Exception as exc:
                    last_exc = exc
                    logger.warning(
                        "custom_gateway_call_failed",
                        model=attempt_group,
                        provider=provider,
                        duration_ms=int((time.perf_counter() - start) * 1000),
                        error_type=type(exc).__name__,
                    )
                    continue

                choices = data.get("choices") or []
                message = (choices[0] or {}).get("message") if choices else {}
                content = strip_model_artifacts((message or {}).get("content") or "")
                tool_calls = (message or {}).get("tool_calls")
                usage = data.get("usage") or {}
                prompt_tokens = int(usage.get("prompt_tokens") or 0)
                completion_tokens = int(usage.get("completion_tokens") or 0)
                total_tokens = prompt_tokens + completion_tokens
                cached_tokens = _cached_tokens(usage)
                cost = _cost_usd(provider_model, prompt_tokens, completion_tokens)

                if not content and not tool_calls:
                    discarded_tokens += total_tokens
                    logger.warning("custom_gateway_empty_output_retrying", model=attempt_group, provider=provider)
                    last_exc = RuntimeError("Empty model output")
                    continue

                charge_tokens(discarded_tokens + total_tokens)
                record_provider_usage(prompt_tokens=prompt_tokens, cached_tokens=cached_tokens)

                resolved_name = str(data.get("model") or provider_model)
                resolved_group = resolve_model_group(resolved_name)
                if resolved_group != group:
                    logger.warning(
                        "llm_provider_fallback",
                        model=group,
                        resolved=resolved_name,
                        resolved_group=resolved_group,
                        gateway="custom",
                    )
                    count_fallback("llm_provider_fallback")

                duration_ms = int((time.perf_counter() - start) * 1000)
                logger.info(
                    "llm_completion_ok",
                    gateway="custom",
                    model=group,
                    resolved=resolved_name,
                    provider=provider,
                    duration_ms=duration_ms,
                    tokens_input=prompt_tokens,
                    tokens_output=completion_tokens,
                    cached_tokens=cached_tokens,
                    cost_usd=cost,
                )
                _last_resolved_model.set(resolved_name)

                # Build a minimal response object for logprob extraction compatibility.
                response_obj = type("Resp", (), {})()
                response_obj.choices = choices
                response_obj.usage = usage
                response_obj.model = resolved_name
                # Convert dict choices to attribute-friendly objects for extractor.
                try:
                    normalized_choices = []
                    for c in choices:
                        msg = c.get("message", {})
                        msg_obj = type("Msg", (), msg)()
                        c_obj = type("Choice", (), {**c, "message": msg_obj})()
                        lp = c.get("logprobs")
                        if isinstance(lp, dict):
                            c_obj.logprobs = type("LP", (), lp)()
                        normalized_choices.append(c_obj)
                    response_obj.choices = normalized_choices
                except Exception:
                    pass

                return {
                    "content": content,
                    "model": resolved_name,
                    "tokens_input": prompt_tokens,
                    "tokens_output": completion_tokens,
                    "cached_tokens": cached_tokens,
                    "cost_usd": cost,
                    "logprobs": _extract_logprobs(response_obj) if logprobs else None,
                }

        if last_exc:
            raise last_exc
        raise RuntimeError("All model groups failed in custom gateway.")

    async def completion(
        self,
        messages: list[dict[str, Any]],
        model: str = "complex_reasoning",
        temperature: float = 0.7,
        max_tokens: int = 4096,
        response_format: dict | None = None,
    ) -> str:
        res = await self.complete(
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
        )
        return res.get("content", "")

    async def astream(
        self,
        messages: list[dict[str, str]],
        model: str = "complex_reasoning",
        temperature: float = 0.7,
        max_tokens: int = 4096,
        user_id: str | None = None,
    ) -> AsyncGenerator[str, None]:
        from .litellm_client import (
            _last_resolved_model,
            _normalize_messages,
            resolve_model_group,
            resolve_provider,
            resolve_provider_model,
        )

        blocked, reason = budget_exhausted()
        if blocked:
            logger.warning("llm_stream_refused_budget", model=model, reason=reason, gateway="custom")
            raise BudgetExhaustedError(reason)

        group = resolve_model_group(model)
        attempts = self._attempt_groups(group)
        start = time.perf_counter()
        last_exc: Exception | None = None

        for attempt_group in attempts:
            provider_model = resolve_provider_model(attempt_group)
            provider = resolve_provider(attempt_group)
            base_url = _PROVIDER_BASE_URLS.get(provider)
            api_key = _provider_api_key(provider)
            if not base_url or not api_key:
                continue
            payload = {
                "model": provider_model.split("/", 1)[-1]
                if provider != "openrouter"
                else provider_model.removeprefix("openrouter/"),
                "messages": _normalize_messages(messages),
                "temperature": temperature,
                "max_tokens": min(max(max_tokens, 1), 1000)
                if attempt_group in ("fast_chat", "complex_reasoning")
                else max_tokens,
                "stream": True,
            }
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            streamed = 0
            try:
                async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                    async with client.stream(
                        "POST", f"{base_url}/chat/completions", headers=headers, json=payload
                    ) as resp:
                        resp.raise_for_status()
                        async for line in resp.aiter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            data = line[len("data:") :].strip()
                            if data == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data)
                            except Exception:
                                continue
                            delta = (((chunk.get("choices") or [{}])[0]).get("delta") or {}).get("content") or ""
                            if delta:
                                streamed += len(delta)
                                yield delta
                if streamed == 0:
                    last_exc = RuntimeError("Empty stream")
                    continue
                charge_tokens((streamed + 3) // 4)
                _last_resolved_model.set(provider_model)
                logger.info(
                    "llm_stream_ok",
                    gateway="custom",
                    model=group,
                    resolved=provider_model,
                    provider=provider,
                    duration_ms=int((time.perf_counter() - start) * 1000),
                    chars=streamed,
                )
                return
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "custom_gateway_stream_failed",
                    model=attempt_group,
                    provider=provider,
                    error_type=type(exc).__name__,
                )
                continue
        if last_exc:
            raise last_exc
        raise RuntimeError("All model groups failed to stream in custom gateway.")

    async def stream_completion(
        self,
        messages: list[dict[str, str]],
        model: str = "complex_reasoning",
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> AsyncGenerator[str, None]:
        async for chunk in self.astream(messages=messages, model=model, temperature=temperature, max_tokens=max_tokens):
            yield chunk

    async def transcribe_audio(self, audio_file: Any, model: str | None = None) -> str:
        # Reuse the existing LiteLLM-based STT path for now (small PoC scope).
        from .litellm_client import litellm_service

        return await litellm_service.transcribe_audio(audio_file=audio_file, model=model)

    async def synthesize_speech(self, text: str, voice: str | None = None, model: str | None = None) -> bytes:
        from .litellm_client import litellm_service

        return await litellm_service.synthesize_speech(text=text, voice=voice, model=model)

    async def stream_speech(self, text: str, voice: str | None = None, model: str | None = None):
        from .litellm_client import litellm_service

        async for chunk in litellm_service.stream_speech(text=text, voice=voice, model=model):
            yield chunk

    def count_tokens(self, text: str, model: str = "complex_reasoning") -> int:
        from .litellm_client import resolve_provider_model

        try:
            provider_model = resolve_provider_model(model)
            return len(litellm.encode(model=provider_model, text=text))
        except Exception:
            return max(1, len(text.split()))


custom_gateway_service = CustomGatewayService()
