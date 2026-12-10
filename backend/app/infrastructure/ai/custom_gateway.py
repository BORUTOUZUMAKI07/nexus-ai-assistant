"""Custom OpenAI-compatible LLM gateway with full parity to the LiteLLM path.

This is a benchmarkable alternative to the in-process LiteLLM Router, not a
thin wrapper around it. It implements the same ``ai_client`` surface Nexus
actually calls -- ``complete``, ``completion``, ``astream``,
``stream_completion``, ``transcribe_audio``, ``synthesize_speech``,
``stream_speech`` and ``count_tokens`` -- without importing LiteLLM for any of
the runtime behaviour (LiteLLM is only consulted for the tokenizer/cost table).

What it does:
- routes model/group names with the same group->model mapping as litellm_client
- calls the providers' OpenAI-compatible chat-completions endpoints
  (Groq/OpenRouter/Gemini) through one pooled ``httpx.AsyncClient``
- executes the *same* ordered fallback chain as ``LiteLLMService``
  (``CHAT_FALLBACK_GROUPS``), and skips the rest of a provider's groups once that
  provider fails fatally (bad key / unreachable)
- respects the same circuit breaker + in-flight bulkhead as LiteLLM, and uses
  the per-group timeouts declared in the Router's model list
- reports provider usage on streaming calls when the provider advertises
  ``stream_options``, falling back to the chars/4 estimate otherwise
- transcribes audio directly: Groq Whisper through the OpenAI-compatible
  ``/audio/transcriptions`` endpoint, then Gemini's native ``generateContent``
  for the same free fallback the LiteLLM path uses
- synthesizes/streams speech through the shared edge-tts helper
  (``infrastructure/ai/speech.py``) -- edge-tts is provider-agnostic and
  key-less, so this is the same engine LiteLLM uses, not a delegation to it
- optional bounded in-process cache for deterministic (temperature 0) calls,
  gated by ``LLM_GATEWAY_CACHE_ENABLED`` (off by default)
- the Router policy surface the app relies on: weighted deployment selection,
  per-deployment RPM/TPM budgets (sliding 60s windows), and bounded
  retry/backoff with jitter that honors ``Retry-After``
- two fallback modes: standalone (this gateway owns the multi-group chain) and
  single-owner (hybrid disables the chain so it can hand off to LiteLLM after
  one group instead of stacking two fallback layers)
- logs latency, token usage, estimated cost with provenance, and fallback events
- respects BYOK keys via the existing ContextVar bridge

Policy state lives in ``gateway_policy.py``; this module owns the HTTP call and
the ordered fallback chain. Selection is live: ``fast_chat`` now has a second
deployment (Gemini flash-lite) alongside Groq, so the weighted permutation
actually spreads and fails over inside the group. The opt-in cache remains
process-local; the API-layer ResponseCache already covers chat for both gateways.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import AsyncGenerator
from typing import Any

import httpx
import litellm
from backend.app.core.config import settings
from backend.app.core.logging import logger
from backend.app.core.spend import BudgetExhaustedError, budget_exhausted, charge_tokens, record_provider_usage
from backend.app.infrastructure.ai.gateway_policy import (
    Deployment,
    DeploymentRateLimiter,
    WeightedDeploymentSelector,
    estimate_prompt_tokens,
    is_retryable,
    load_deployments,
    retry_delay,
)
from backend.app.infrastructure.ai.speech import (
    stream_speech as _tts_stream,
)
from backend.app.infrastructure.ai.speech import (
    synthesize_speech as _tts_synthesize,
)
from backend.app.infrastructure.resilience.guards import CircuitBreaker, InFlightLimiter
from backend.app.services.llm.byok import get_byok_key
from backend.app.services.llm.text_cleanup import strip_model_artifacts
from backend.app.services.observability.fallbacks import count_fallback

# NOTE: routing helpers are imported lazily from litellm_client inside methods
# where needed to avoid a circular import (litellm_client selects this gateway).

# OpenAI-compatible chat-completions endpoints (official docs patterns).
_PROVIDER_BASE_URLS: dict[str, str] = {
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    # Gemini's OpenAI-compatible endpoint (Google AI docs).
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
}

# Gemini's native REST host, used only for the STT fallback: the
# OpenAI-compatibility layer is chat-shaped and does not take audio uploads,
# while `generateContent` accepts inline audio bytes.
_GEMINI_NATIVE_BASE = "https://generativelanguage.googleapis.com/v1beta"

# Per-group request timeouts, mirroring the `timeout` values in the Router's
# model_list. Keeping these in sync matters: a fallback group with a tighter
# quota must not inherit the primary's longer budget and stall the chain.
_GROUP_TIMEOUTS: dict[str, float] = {
    "fast_chat": 12.0,
    "complex_reasoning": 30.0,
    "large_context": 30.0,
    "vision_analysis": 30.0,
    "vision_fallback": 25.0,
    "liquid_fallback": 20.0,
    "gemini_free": 30.0,
}

# Cache bounds for the opt-in deterministic-response cache. Deliberately small:
# this is a process-local cache, not a replacement for the Redis ResponseCache
# the API layer already runs above the gateway for both implementations.
_CACHE_MAX_ENTRIES = 256
_CACHE_TTL_SECONDS = 300.0


def _provider_api_key(provider: str) -> str | None:
    byok = get_byok_key(provider)
    if byok:
        return byok
    return {
        "groq": settings.GROQ_API_KEY,
        "openrouter": settings.OPENROUTER_API_KEY,
        "gemini": settings.GEMINI_API_KEY,
    }.get(provider)


def _cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> tuple[float, bool]:
    """Return (cost_usd, pricing_known) for one call.

    The router registers every deployed slug at its real price in
    ``_DEPLOYED_MODEL_COSTS`` -- currently all ``$0`` because the deployments are
    free-tier. Reading that same table keeps the custom gateway's cost identical
    to the LiteLLM path instead of consulting LiteLLM's global cost map, which
    would invent a nonzero price for a free deployment. ``pricing_known`` is
    ``False`` only when neither source can price the model, so a caller can tell
    "really free" apart from "price unknown".
    """
    from .litellm_client import _DEPLOYED_MODEL_COSTS

    costs = _DEPLOYED_MODEL_COSTS.get(model)
    if costs is None and "/" in model:
        costs = _DEPLOYED_MODEL_COSTS.get(model.split("/", 1)[-1])
    if costs is not None:
        input_cost, output_cost = costs
        return (prompt_tokens * input_cost + completion_tokens * output_cost, True)
    try:
        prompt_cost, completion_cost = litellm.cost_per_token(
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        return (float(prompt_cost or 0.0) + float(completion_cost or 0.0), True)
    except Exception:
        return (0.0, False)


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


def _usage_tokens(usage: Any) -> tuple[int, int]:
    """(prompt_tokens, completion_tokens) from a plain usage dict."""
    if not isinstance(usage, dict):
        return (0, 0)
    return (int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0))


def _provider_fatal(exc: Exception) -> bool:
    """True when the provider, not just this model group, is unusable.

    A 401/403 (bad or revoked key) or a connection failure will fail every group
    on that provider, so retrying the rest of its groups only adds latency. A
    404 (model retired), 429 (rate limit), 5xx, or timeout can be model-specific
    and still lets another group on the same provider answer -- so those do not
    short-circuit the provider.
    """
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (401, 403)
    return False


def _cache_key(
    group: str,
    messages: list[dict[str, Any]],
    temperature: float,
    max_tokens: int,
) -> str:
    payload = json.dumps(
        {
            "group": group,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        },
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _request_model(provider: str, provider_model: str) -> str:
    """Strip the router's provider prefix to the slug the provider expects."""
    if provider == "openrouter":
        return provider_model.removeprefix("openrouter/")
    return provider_model.split("/", 1)[-1] if "/" in provider_model else provider_model


class _CompletionCache:
    """Bounded, TTL'd exact-match cache for deterministic completions."""

    def __init__(self, max_entries: int = _CACHE_MAX_ENTRIES, ttl_seconds: float = _CACHE_TTL_SECONDS) -> None:
        self._max_entries = max(1, int(max_entries))
        self._ttl = max(0.001, float(ttl_seconds))
        self._store: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

    def get(self, key: str) -> dict[str, Any] | None:
        item = self._store.get(key)
        if item is None:
            return None
        expires_at, value = item
        if time.monotonic() >= expires_at:
            self._store.pop(key, None)
            return None
        self._store.move_to_end(key)
        return value

    def set(self, key: str, value: dict[str, Any]) -> None:
        self._store[key] = (time.monotonic() + self._ttl, value)
        self._store.move_to_end(key)
        while len(self._store) > self._max_entries:
            self._store.popitem(last=False)

    def clear(self) -> None:
        self._store.clear()


class CustomGatewayService:
    """OpenAI-compatible gateway with routing/fallback/speech parity."""

    def __init__(
        self,
        timeout_seconds: float = 30.0,
        circuit_breaker: CircuitBreaker | None = None,
        in_flight_limiter: InFlightLimiter | None = None,
        cache: _CompletionCache | None = None,
        deployments: dict[str, list[Deployment]] | None = None,
        weight_selector: WeightedDeploymentSelector | None = None,
        rate_limiter: DeploymentRateLimiter | None = None,
        enable_fallback_chain: bool = True,
        max_retries: int | None = None,
    ):
        self.timeout_seconds = timeout_seconds
        # Hybrid delegates the fallback chain to LiteLLM. Running this
        # gateway's own multi-group chain first would stack two fallback layers
        # and spend the retry/timeout budget twice before the safety net is even
        # tried, so hybrid disables the chain and hands off on the primary
        # group's failure.
        self._fallback_chain_enabled = bool(enable_fallback_chain)
        # ``None`` defers to ``CUSTOM_GATEWAY_MAX_RETRIES``. Hybrid passes 0
        # because the LiteLLM safety net already retries, so retrying here only
        # adds dead backoff before the hand-off.
        self._max_retries_override = max_retries
        # Per-instance by default so tests are isolated; the process-wide
        # singleton keeps one breaker for the life of the app, which is the
        # cooldown behaviour we want.
        self._breaker = (
            circuit_breaker
            if circuit_breaker is not None
            else CircuitBreaker(failure_threshold=5, open_timeout_seconds=60.0)
        )
        self._in_flight = in_flight_limiter if in_flight_limiter is not None else InFlightLimiter(max_in_flight=8)
        self._cache = cache if cache is not None else _CompletionCache()
        # None means "load lazily from the Router's model_list on first use",
        # which keeps importing this module free of a circular litellm_client
        # import and lets tests inject a deployment pool directly.
        self._deployments = deployments
        self._selector = weight_selector if weight_selector is not None else WeightedDeploymentSelector()
        self._limiter = rate_limiter if rate_limiter is not None else DeploymentRateLimiter()
        self._http_client: httpx.AsyncClient | None = None

    def _client(self) -> httpx.AsyncClient:
        """Return the pooled client, creating it once per service instance."""
        client = self._http_client
        if client is None or getattr(client, "is_closed", False):
            client = httpx.AsyncClient(
                timeout=self.timeout_seconds,
                limits=httpx.Limits(max_connections=64, max_keepalive_connections=16),
            )
            self._http_client = client
        return client

    async def aclose(self) -> None:
        """Close the pooled client (app shutdown / test cleanup)."""
        client = self._http_client
        self._http_client = None
        if client is not None:
            try:
                await client.aclose()
            # Best-effort cleanup: the client may already be closed or mid-teardown.
            except Exception:  # nosec B110
                pass

    def _attempt_groups(self, group: str) -> list[str]:
        # Single-owner fallback: hybrid already has LiteLLM as its safety net,
        # so this gateway must not also walk its own multi-group chain.
        if not self._fallback_chain_enabled:
            return [group]
        from .litellm_client import CHAT_FALLBACK_GROUPS

        return [group] + [g for g in CHAT_FALLBACK_GROUPS if g != group]

    def _effective_max_retries(self) -> int:
        if self._max_retries_override is not None:
            return max(0, int(self._max_retries_override))
        return max(0, int(settings.CUSTOM_GATEWAY_MAX_RETRIES))

    def _group_timeout(self, group: str) -> float:
        return _GROUP_TIMEOUTS.get(group, self.timeout_seconds)

    def _deployments_for(self, group: str) -> list[Deployment]:
        """The deployment pool for ``group``, loaded from the Router once.

        The Router's ``model_list`` is the single source of truth for models,
        timeouts, weights, and budgets, so the custom gateway reads it instead
        of keeping a second copy that can drift. A group with no entry (or a
        caller-supplied alias) still gets one synthetic deployment from the
        routing helpers, which preserves the previous single-model behaviour.
        """
        if self._deployments is None:
            from .litellm_client import router

            self._deployments = load_deployments(
                router,
                default_rpm=settings.CUSTOM_GATEWAY_DEFAULT_RPM,
                default_tpm=settings.CUSTOM_GATEWAY_DEFAULT_TPM,
                default_timeout=self.timeout_seconds,
            )
        deployments = self._deployments.get(group)
        if deployments:
            return deployments

        from .litellm_client import resolve_provider, resolve_provider_model

        return [
            Deployment(
                group=group,
                model=resolve_provider_model(group),
                provider=resolve_provider(group),
                timeout=self._group_timeout(group),
            )
        ]

    def _ordered_deployments(self, group: str) -> list[Deployment]:
        return self._selector.order(self._deployments_for(group))

    @staticmethod
    def _same_model(first: str, second: str) -> bool:
        return first == second or first.split("/", 1)[-1] == second.split("/", 1)[-1]

    def _is_own_deployment(self, group: str, resolved_name: str) -> bool:
        """True when ``resolved_name`` is one of ``group``'s own deployments.

        Weighted routing across two deployments of one group can report a model
        whose slug also belongs to another group (``fast_chat``'s Gemini
        fallback shares ``gemini_free``'s model). That is in-group routing, not
        a cross-group fallback, and must not inflate the fallback metric.
        """
        return any(self._same_model(resolved_name, deployment.model) for deployment in self._deployments_for(group))

    async def _sleep_before_retry(self, attempt: int, exc: Exception, group: str, deployment: Deployment) -> None:
        delay = retry_delay(
            attempt,
            exc,
            base=settings.CUSTOM_GATEWAY_RETRY_BASE_SECONDS,
            cap=settings.CUSTOM_GATEWAY_RETRY_MAX_SECONDS,
            jitter=settings.CUSTOM_GATEWAY_RETRY_JITTER,
        )
        logger.warning(
            "custom_gateway_retrying",
            model=group,
            deployment=deployment.model,
            attempt=attempt + 1,
            delay_ms=int(delay * 1000),
            error_type=type(exc).__name__,
            gateway="custom",
        )
        await asyncio.sleep(delay)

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
            _GROUP_NAMES,
            _extract_logprobs,
            _last_resolved_model,
            _normalize_messages,
            resolve_model_group,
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

        use_cache = (
            settings.LLM_GATEWAY_CACHE_ENABLED and float(temperature) <= 0.0 and not logprobs and not response_format
        )
        cache_key = _cache_key(group, messages, temperature, max_tokens) if use_cache else None
        if cache_key is not None:
            cached = self._cache.get(cache_key)
            if cached is not None:
                logger.info("custom_gateway_cache_hit", model=group, gateway="custom")
                return {**cached, "cached": True, "tokens_input": 0, "tokens_output": 0, "cost_usd": 0.0}

        client = self._client()
        exhausted_providers: set[str] = set()
        max_retries = self._effective_max_retries()
        prompt_estimate = estimate_prompt_tokens(messages)

        for attempt_group in attempts:
            # The breaker is per model group, not per deployment: the whole
            # group's pool shares one cooldown, which is how the Router treats it.
            if not await self._breaker.allow(attempt_group):
                logger.warning("llm_circuit_open_skip", model=attempt_group, gateway="custom")
                last_exc = last_exc or RuntimeError(f"Provider circuit open for model group '{attempt_group}'")
                continue

            # Weighted selection picks the primary deployment; the rest of the
            # group's pool is the in-group fallback order.
            for deployment in self._ordered_deployments(attempt_group):
                provider = deployment.provider
                if provider in exhausted_providers:
                    logger.warning(
                        "custom_gateway_provider_skipped",
                        model=attempt_group,
                        provider=provider,
                        gateway="custom",
                    )
                    last_exc = last_exc or RuntimeError(f"Provider '{provider}' already failed in this call")
                    continue

                base_url = _PROVIDER_BASE_URLS.get(provider)
                api_key = _provider_api_key(provider)
                if not base_url or not api_key:
                    last_exc = RuntimeError(f"Missing base URL or API key for provider '{provider}'")
                    exhausted_providers.add(provider)
                    logger.warning("custom_gateway_missing_provider", model=attempt_group, provider=provider)
                    continue

                if not self._limiter.try_acquire(deployment, prompt_estimate):
                    logger.warning(
                        "custom_gateway_deployment_rate_limited",
                        model=attempt_group,
                        deployment=deployment.model,
                        rpm=deployment.rpm,
                        tpm=deployment.tpm,
                        gateway="custom",
                    )
                    last_exc = last_exc or RuntimeError(f"Deployment '{deployment.key}' is over its RPM/TPM budget")
                    continue

                provider_model = deployment.model
                payload: dict[str, Any] = {
                    "model": _request_model(provider, provider_model),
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
                data: dict[str, Any] | None = None
                for retry_attempt in range(max_retries + 1):
                    try:
                        async with self._in_flight.acquire(attempt_group):
                            resp = await client.post(
                                f"{base_url}/chat/completions",
                                headers=headers,
                                json=payload,
                                timeout=deployment.timeout,
                            )
                            resp.raise_for_status()
                            data = resp.json()
                        break
                    except Exception as exc:
                        fatal = _provider_fatal(exc)
                        if fatal:
                            exhausted_providers.add(provider)
                        last_exc = exc
                        # A fatal provider error (bad key / unreachable host)
                        # will fail again immediately, so it skips retries and
                        # the rest of that provider's groups.
                        retryable = is_retryable(exc) and not fatal and retry_attempt < max_retries
                        logger.warning(
                            "custom_gateway_call_failed",
                            model=attempt_group,
                            provider=provider,
                            deployment=deployment.model,
                            duration_ms=int((time.perf_counter() - start) * 1000),
                            error_type=type(exc).__name__,
                            retry=retry_attempt,
                            retryable=retryable,
                            provider_exhausted=provider in exhausted_providers,
                        )
                        if retryable:
                            await self._sleep_before_retry(retry_attempt, exc, attempt_group, deployment)
                            continue
                        await self._breaker.record_failure(attempt_group)
                        break

                if data is None:
                    continue

                choices = data.get("choices") or []
                message = (choices[0] or {}).get("message") if choices else {}
                content = strip_model_artifacts((message or {}).get("content") or "")
                tool_calls = (message or {}).get("tool_calls")
                usage = data.get("usage") or {}
                prompt_tokens, completion_tokens = _usage_tokens(usage)
                total_tokens = prompt_tokens + completion_tokens
                cached_tokens = _cached_tokens(usage)
                cost, pricing_known = _cost_usd(provider_model, prompt_tokens, completion_tokens)
                # Reconcile the TPM budget with what the provider actually
                # generated. The prompt was reserved at admission time.
                self._limiter.record_tokens(deployment, completion_tokens)

                if not content and not tool_calls:
                    # Empty output is billable; count it, then try the next
                    # deployment or group.
                    await self._breaker.record_failure(attempt_group)
                    discarded_tokens += total_tokens
                    logger.warning("custom_gateway_empty_output_retrying", model=attempt_group, provider=provider)
                    last_exc = RuntimeError("Empty model output")
                    continue

                await self._breaker.record_success(attempt_group)
                charge_tokens(discarded_tokens + total_tokens)
                record_provider_usage(prompt_tokens=prompt_tokens, cached_tokens=cached_tokens)

                resolved_name = str(data.get("model") or provider_model)
                resolved_group = resolve_model_group(resolved_name)
                if (
                    resolved_group in _GROUP_NAMES
                    and resolved_group != group
                    and not self._is_own_deployment(group, resolved_name)
                ):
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
                    pricing_known=pricing_known,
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
                # Defensive: keep raw dict choices if shaping fails; payload is still valid.
                except Exception:  # nosec B110
                    pass

                result = {
                    "content": content,
                    "model": resolved_name,
                    "tokens_input": prompt_tokens,
                    "tokens_output": completion_tokens,
                    "cached_tokens": cached_tokens,
                    "cost_usd": cost,
                    "pricing_known": pricing_known,
                    "logprobs": _extract_logprobs(response_obj) if logprobs else None,
                }
                if cache_key is not None:
                    self._cache.set(cache_key, dict(result))
                return result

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
            _GROUP_NAMES,
            _last_resolved_model,
            _normalize_messages,
            _supports_stream_options,
            resolve_model_group,
        )

        blocked, reason = budget_exhausted()
        if blocked:
            logger.warning("llm_stream_refused_budget", model=model, reason=reason, gateway="custom")
            raise BudgetExhaustedError(reason)

        group = resolve_model_group(model)
        attempts = self._attempt_groups(group)
        start = time.perf_counter()
        last_exc: Exception | None = None
        exhausted_providers: set[str] = set()
        max_retries = self._effective_max_retries()
        prompt_estimate = estimate_prompt_tokens(messages)

        for attempt_group in attempts:
            if not await self._breaker.allow(attempt_group):
                logger.warning("llm_circuit_open_skip", model=attempt_group, gateway="custom")
                last_exc = last_exc or RuntimeError(f"Provider circuit open for model group '{attempt_group}'")
                continue

            for deployment in self._ordered_deployments(attempt_group):
                provider = deployment.provider
                if provider in exhausted_providers:
                    logger.warning(
                        "custom_gateway_provider_skipped",
                        model=attempt_group,
                        provider=provider,
                        gateway="custom",
                    )
                    continue

                base_url = _PROVIDER_BASE_URLS.get(provider)
                api_key = _provider_api_key(provider)
                if not base_url or not api_key:
                    exhausted_providers.add(provider)
                    continue

                if not self._limiter.try_acquire(deployment, prompt_estimate):
                    logger.warning(
                        "custom_gateway_deployment_rate_limited",
                        model=attempt_group,
                        deployment=deployment.model,
                        rpm=deployment.rpm,
                        tpm=deployment.tpm,
                        gateway="custom",
                    )
                    last_exc = last_exc or RuntimeError(f"Deployment '{deployment.key}' is over its RPM/TPM budget")
                    continue

                provider_model = deployment.model
                payload: dict[str, Any] = {
                    "model": _request_model(provider, provider_model),
                    "messages": _normalize_messages(messages),
                    "temperature": temperature,
                    "max_tokens": min(max(max_tokens, 1), 1000)
                    if attempt_group in ("fast_chat", "complex_reasoning")
                    else max_tokens,
                    "stream": True,
                }
                # Ask for provider-reported usage when this deployment
                # advertises the parameter; otherwise the honest chars/4
                # estimate stands.
                if _supports_stream_options(deployment.model):
                    payload["stream_options"] = {"include_usage": True}

                headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
                streamed = 0
                streamed_usage: dict[str, Any] | None = None
                resolved_name = provider_model
                failed = False

                for retry_attempt in range(max_retries + 1):
                    streamed_usage = None
                    try:
                        async with self._in_flight.acquire(attempt_group):
                            async with self._client().stream(
                                "POST",
                                f"{base_url}/chat/completions",
                                headers=headers,
                                json=payload,
                                timeout=deployment.timeout,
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
                                    # Malformed/truncated SSE frame; keep reading the stream.
                                    except Exception:  # nosec B112
                                        continue
                                    if chunk.get("model"):
                                        resolved_name = str(chunk["model"])
                                    usage = chunk.get("usage")
                                    if isinstance(usage, dict):
                                        streamed_usage = usage
                                    delta = (((chunk.get("choices") or [{}])[0]).get("delta") or {}).get(
                                        "content"
                                    ) or ""
                                    if delta:
                                        streamed += len(delta)
                                        yield delta
                        break
                    except Exception as exc:
                        # Once bytes reached the caller, a retry would duplicate
                        # them. Surface the failure instead of silently
                        # restarting on the next deployment or group.
                        if streamed > 0:
                            await self._breaker.record_failure(attempt_group)
                            logger.warning(
                                "custom_gateway_stream_failed_midstream",
                                model=attempt_group,
                                provider=provider,
                                deployment=deployment.model,
                                error_type=type(exc).__name__,
                                gateway="custom",
                            )
                            raise

                        fatal = _provider_fatal(exc)
                        if fatal:
                            exhausted_providers.add(provider)
                        last_exc = exc
                        retryable = is_retryable(exc) and not fatal and retry_attempt < max_retries
                        logger.warning(
                            "custom_gateway_stream_failed",
                            model=attempt_group,
                            provider=provider,
                            deployment=deployment.model,
                            error_type=type(exc).__name__,
                            retry=retry_attempt,
                            retryable=retryable,
                        )
                        if retryable:
                            await self._sleep_before_retry(retry_attempt, exc, attempt_group, deployment)
                            continue
                        await self._breaker.record_failure(attempt_group)
                        failed = True
                        break

                if streamed == 0:
                    if not failed:
                        await self._breaker.record_failure(attempt_group)
                        last_exc = RuntimeError("Empty stream")
                    continue

                await self._breaker.record_success(attempt_group)

                if streamed_usage:
                    prompt_tokens, completion_tokens = _usage_tokens(streamed_usage)
                    self._limiter.record_tokens(deployment, completion_tokens)
                    record_provider_usage(
                        prompt_tokens=prompt_tokens,
                        cached_tokens=_cached_tokens(streamed_usage),
                    )
                    charge_tokens(prompt_tokens + completion_tokens)
                else:
                    self._limiter.record_tokens(deployment, (streamed + 3) // 4)
                    charge_tokens((streamed + 3) // 4)

                resolved_group = resolve_model_group(resolved_name)
                if (
                    resolved_group in _GROUP_NAMES
                    and resolved_group != group
                    and not self._is_own_deployment(group, resolved_name)
                ):
                    logger.warning(
                        "llm_provider_fallback",
                        model=group,
                        resolved=resolved_name,
                        resolved_group=resolved_group,
                        gateway="custom",
                    )
                    count_fallback("llm_provider_fallback")
                _last_resolved_model.set(resolved_name)
                logger.info(
                    "llm_stream_ok",
                    gateway="custom",
                    model=group,
                    resolved=resolved_name,
                    provider=provider,
                    duration_ms=int((time.perf_counter() - start) * 1000),
                    chars=streamed,
                )
                return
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

    # ── Speech-to-text ───────────────────────────────────────────────────────
    async def transcribe_audio(self, audio_file: Any, model: str | None = None) -> str:
        """Transcribe audio with Groq Whisper, falling back to Gemini.

        Mirrors ``LiteLLMService.transcribe_audio``: Groq is the primary free
        provider, and when it fails the same bytes are retried on Gemini's
        multimodal path so a Groq egress/rate failure cannot take STT down on
        its own. The file is read once up front, so the fallback sees the same
        bytes even after the primary consumed the stream.
        """
        raw, filename, mime = self._read_audio(audio_file)
        primary = model or settings.STT_PRIMARY_MODEL
        try:
            return await asyncio.wait_for(
                self._transcribe_groq(raw, filename, mime, primary),
                settings.STT_PRIMARY_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            logger.warning(
                "custom_gateway_transcription_primary_failed",
                provider="groq",
                model=primary,
                error_type=type(exc).__name__,
                gateway="custom",
            )
            if not settings.STT_FALLBACK_ENABLED:
                raise
            return await self._transcribe_via_gemini(raw, mime)

    @staticmethod
    def _read_audio(audio_file: Any) -> tuple[bytes, str, str]:
        """Read the upload once and derive its filename + MIME type."""
        from .litellm_client import _audio_mime_type

        filename = getattr(audio_file, "name", None) or "recording.webm"
        if hasattr(audio_file, "seek"):
            audio_file.seek(0)
        raw = audio_file.read() if hasattr(audio_file, "read") else audio_file
        if isinstance(raw, str):  # pragma: no cover - defensive
            raw = raw.encode("utf-8")
        if not raw:
            raise RuntimeError("Empty audio recording received")
        return raw, filename, _audio_mime_type(filename)

    async def _transcribe_groq(self, raw: bytes, filename: str, mime: str, model: str) -> str:
        """Groq Whisper via its OpenAI-compatible ``/audio/transcriptions``."""
        api_key = _provider_api_key("groq")
        if not api_key:
            raise RuntimeError("GROQ_API_KEY is not configured for speech-to-text")
        provider_model = model.split("/", 1)[-1] if "/" in model else model
        resp = await self._client().post(
            f"{_PROVIDER_BASE_URLS['groq']}/audio/transcriptions",
            headers={"Authorization": f"Bearer {api_key}"},
            files={"file": (filename, raw, mime)},
            data={"model": provider_model, "response_format": "json"},
            timeout=settings.STT_PRIMARY_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        payload = resp.json()
        text = payload.get("text") if isinstance(payload, dict) else None
        return str(text or "").strip()

    async def _transcribe_via_gemini(self, raw: bytes, mime: str) -> str:
        """Gemini native ``generateContent`` fallback with audio inline.

        The OpenAI-compatibility endpoint is chat-shaped and does not accept an
        audio upload, so the fallback speaks the native REST API directly. This
        is the same model the LiteLLM path falls back to.
        """
        from .litellm_client import _TRANSCRIBE_PROMPT

        api_key = _provider_api_key("gemini")
        if not api_key:
            raise RuntimeError("audio transcription failed and no GEMINI_API_KEY is configured for the fallback")
        model = settings.STT_FALLBACK_MODEL
        model_id = model.split("/", 1)[-1] if "/" in model else model
        body = {
            "contents": [
                {
                    "parts": [
                        {"text": _TRANSCRIBE_PROMPT},
                        {
                            "inline_data": {
                                "mime_type": mime,
                                "data": base64.b64encode(raw).decode("ascii"),
                            }
                        },
                    ]
                }
            ]
        }
        try:
            resp = await self._client().post(
                f"{_GEMINI_NATIVE_BASE}/models/{model_id}:generateContent",
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=body,
                timeout=settings.STT_FALLBACK_TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            logger.error(
                "custom_gateway_transcription_fallback_failed",
                error_type=type(exc).__name__,
                gateway="custom",
            )
            raise
        candidates = payload.get("candidates") if isinstance(payload, dict) else None
        if not candidates:
            return ""
        parts = ((candidates[0] or {}).get("content") or {}).get("parts") or []
        return "".join(str(part.get("text") or "") for part in parts if isinstance(part, dict)).strip()

    # ── Text-to-speech (shared edge-tts helper, not a LiteLLM delegation) ────
    async def synthesize_speech(self, text: str, voice: str | None = None, model: str | None = None) -> bytes:
        return await _tts_synthesize(text, voice=voice)

    async def stream_speech(self, text: str, voice: str | None = None, model: str | None = None):
        async for chunk in _tts_stream(text, voice=voice):
            yield chunk

    def count_tokens(self, text: str, model: str = "complex_reasoning") -> int:
        from .litellm_client import resolve_provider_model

        try:
            provider_model = resolve_provider_model(model)
            return len(litellm.encode(model=provider_model, text=text))
        except Exception:
            return max(1, len(text.split()))


custom_gateway_service = CustomGatewayService()
