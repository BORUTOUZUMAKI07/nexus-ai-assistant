"""Router-style policy primitives for the custom LLM gateway.

LiteLLM's ``Router`` gives every model group a pool of deployments, spreads
traffic across them by weight, enforces per-deployment RPM/TPM budgets, and
retries transient provider failures. The custom gateway originally implemented
only the fallback chain, which meant selecting it silently dropped those
production controls. This module is the missing policy layer, kept separate
from the HTTP gateway so each part is testable without a provider key or an
event loop.

Design choices worth stating:

* Selection is a weighted random permutation (the same family as LiteLLM's
  default ``simple-shuffle`` strategy), not plain round-robin. The first
  deployment is the primary attempt; the rest are ordered fallbacks within the
  same group. A deployment with ``weight <= 0`` is only used after every
  positive-weight deployment has failed.
* Rate limits are sliding 60-second windows, disabled when the budget is ``0``.
  They are process-local, like LiteLLM's unless a shared backend is configured.
  Token budgets are admitted against an *estimated* prompt size and reconciled
  with provider-reported completion tokens afterwards, so a long completion
  cannot slip under a budget it never reserved room for.
* Retries are bounded, exponential, jittered, and capped. A provider's
  ``Retry-After`` header wins over the computed backoff but is still capped, so
  one provider cannot stall a fallback chain indefinitely.
"""

from __future__ import annotations

import random
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

# Transient provider statuses. 401/403/404 are deliberately absent: a bad key,
# a policy denial, or a retired model will fail again immediately, and retrying
# only burns the group's breaker budget.
RETRYABLE_STATUS_CODES = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 529})

_RATE_WINDOW_SECONDS = 60.0


@dataclass(frozen=True)
class Deployment:
    """One backend for a model group, with its Router policy knobs."""

    group: str
    model: str
    provider: str
    weight: float = 1.0
    rpm: int = 0
    tpm: int = 0
    timeout: float = 30.0
    deployment_id: str = ""

    @property
    def key(self) -> str:
        """Stable identity for per-deployment state (rate limits, logs)."""
        return self.deployment_id or f"{self.group}:{self.model}"


def _float_or(value: Any, default: float) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int_or(value: Any, default: int) -> int:
    if value is None:
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def load_deployments(
    router: Any,
    *,
    default_rpm: int = 0,
    default_tpm: int = 0,
    default_timeout: float = 30.0,
    provider_resolver: Callable[[str], str] | None = None,
) -> dict[str, list[Deployment]]:
    """Group ``router.model_list`` entries into per-model-group deployments.

    The Router's list is already a flat deployment table; grouping it by
    ``model_name`` is what turns one entry per group (today) into an ordered
    pool the moment a second deployment is added. ``default_rpm``/``default_tpm``
    let an operator apply a global budget to deployments that do not declare
    their own; ``0`` means unlimited, which is the default.
    """
    grouped: dict[str, list[Deployment]] = {}
    entries = getattr(router, "model_list", None) or []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        group = str(entry.get("model_name") or "").strip()
        params = entry.get("litellm_params") or {}
        model = str(params.get("model") or "").strip()
        if not group or not model:
            continue

        if provider_resolver is not None:
            provider = provider_resolver(model)
        else:
            provider = model.split("/", 1)[0] if "/" in model else model

        weight = max(0.0, _float_or(params.get("weight", entry.get("weight")), 1.0))
        rpm = _int_or(params.get("rpm", entry.get("rpm")), default_rpm)
        tpm = _int_or(params.get("tpm", entry.get("tpm")), default_tpm)
        timeout = max(0.001, _float_or(params.get("timeout", entry.get("timeout")), default_timeout))

        deployments = grouped.setdefault(group, [])
        deployments.append(
            Deployment(
                group=group,
                model=model,
                provider=provider,
                weight=weight,
                rpm=rpm,
                tpm=tpm,
                timeout=timeout,
                deployment_id=f"{group}#{len(deployments)}",
            )
        )
    return grouped


class WeightedDeploymentSelector:
    """Weighted random ordering of a group's deployments.

    Uses the Efraimidis-Spirakis key ``u ** (1 / weight)``: sorting those keys
    descending yields a weighted random permutation, so the first element is
    chosen with probability ``weight / total_weight`` and the rest form a
    sensible fallback order. This is statistically equivalent to repeated
    weighted sampling without replacement and, unlike smooth round-robin, needs
    no cross-request state -- which keeps benchmark runs from carrying routing
    bias between calls.
    """

    def __init__(self, rng: random.Random | None = None) -> None:
        # Non-crypto: used only for weighted load-balancing order, not secrets.
        self._rng = rng or random.Random()  # nosec B311

    def order(self, deployments: Sequence[Deployment]) -> list[Deployment]:
        if len(deployments) <= 1:
            return list(deployments)

        positive = [d for d in deployments if d.weight > 0.0]
        disabled = [d for d in deployments if d.weight <= 0.0]
        if not positive:
            return list(deployments)

        keyed: list[tuple[float, Deployment]] = []
        for deployment in positive:
            draw = self._rng.random()
            # random() can return 0.0; 0 ** (anything positive) is 0, which is
            # exactly the lowest priority we want, so no special case is needed.
            keyed.append((draw ** (1.0 / deployment.weight), deployment))
        keyed.sort(key=lambda item: item[0], reverse=True)
        return [deployment for _, deployment in keyed] + disabled


class DeploymentRateLimiter:
    """Sliding-window RPM/TPM admission per deployment.

    ``try_acquire`` admits (or rejects) one request and reserves the estimated
    prompt tokens. ``record_tokens`` adds the provider-reported completion
    tokens once a call succeeds. A budget of ``0`` disables that dimension and
    costs no bookkeeping; a deployment with both at ``0`` is never tracked.
    """

    def __init__(
        self,
        window_seconds: float = _RATE_WINDOW_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._window = max(0.001, float(window_seconds))
        self._clock = clock or time.monotonic
        self._requests: dict[str, deque[float]] = {}
        self._tokens: dict[str, deque[tuple[float, int]]] = {}

    def _prune(self, key: str, now: float) -> deque[float]:
        cutoff = now - self._window
        requests = self._requests.setdefault(key, deque())
        while requests and requests[0] <= cutoff:
            requests.popleft()
        tokens = self._tokens.setdefault(key, deque())
        while tokens and tokens[0][0] <= cutoff:
            tokens.popleft()
        return requests

    def _tokens_used(self, key: str) -> int:
        return sum(count for _, count in self._tokens.get(key, ()))

    def try_acquire(self, deployment: Deployment, prompt_tokens: int = 0) -> bool:
        rpm = max(0, deployment.rpm)
        tpm = max(0, deployment.tpm)
        if rpm == 0 and tpm == 0:
            return True

        now = self._clock()
        requests = self._prune(deployment.key, now)
        if rpm and len(requests) >= rpm:
            return False
        if tpm and self._tokens_used(deployment.key) + max(0, prompt_tokens) > tpm:
            return False

        requests.append(now)
        if prompt_tokens > 0:
            self._tokens.setdefault(deployment.key, deque()).append((now, int(prompt_tokens)))
        return True

    def record_tokens(self, deployment: Deployment, tokens: int) -> None:
        if max(0, deployment.tpm) == 0 or tokens <= 0:
            return
        now = self._clock()
        self._prune(deployment.key, now)
        self._tokens.setdefault(deployment.key, deque()).append((now, int(tokens)))

    def reset(self) -> None:
        """Clear all windows (test hook / operator reset)."""
        self._requests.clear()
        self._tokens.clear()


def estimate_prompt_tokens(messages: Sequence[Any]) -> int:
    """Cheap prompt-size estimate used for TPM admission.

    Deliberately the same chars/4 heuristic the gateway already applies to
    streaming output when a provider reports no usage: it is honest about being
    an estimate, and it is only used to reserve budget before the call. The
    provider's reported completion tokens are what get recorded afterwards.
    """
    chars = 0
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else getattr(message, "content", message)
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    chars += len(str(part.get("text") or part.get("image_url") or ""))
                else:
                    chars += len(str(part))
        else:
            chars += len(str(content))
    return max(1, (chars + 3) // 4)


def is_retryable(exc: Exception) -> bool:
    """True for failures that a second attempt could plausibly fix."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in RETRYABLE_STATUS_CODES
    # Timeouts, connection resets, and protocol errors are all transient at the
    # HTTP layer. Authentication/validation errors never reach this branch
    # because they arrive as HTTPStatusError above.
    return isinstance(exc, (httpx.TimeoutException, httpx.TransportError))


def _retry_after_seconds(exc: Exception | None) -> float | None:
    if exc is None:
        return None
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) if response is not None else None
    if not headers:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        # HTTP-date Retry-After values are legal but uncommon here; ignoring one
        # falls back to computed backoff instead of failing the call.
        return None


def retry_delay(
    attempt: int,
    exc: Exception | None = None,
    *,
    base: float = 0.2,
    cap: float = 2.0,
    jitter: float = 0.25,
    rng: random.Random | None = None,
) -> float:
    """Backoff for retry ``attempt`` (0-based), with jitter and a hard cap.

    A server-provided ``Retry-After`` is honored up to ``cap``; otherwise the
    delay doubles from ``base`` and adds up to ``jitter`` of itself in random
    noise so concurrent requests do not retry in lockstep.
    """
    max_delay = max(0.0, float(cap))
    retry_after = _retry_after_seconds(exc)
    if retry_after is not None:
        return min(max_delay, retry_after)

    delay = min(max_delay, max(0.0, float(base)) * (2 ** max(0, int(attempt))))
    if delay <= 0.0:
        return 0.0
    draw = (rng or random).random()
    return min(max_delay, delay + draw * max(0.0, float(jitter)) * delay)
