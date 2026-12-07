"""
Rate-limit dependency — industry-standard 429 semantics (RFC 6585) plus
standard rate-limit response headers.

This is the API-surface half of rate limiting (the tool gateway applies its own
per-user ceiling internally). It:

* enforces a per-(scope, key) budget using Redis' atomic Lua script
  (``RedisService.check_rate_limit``): an O(1) token bucket for general API
  traffic, or an exact sliding-window log for tiny auth windows,
* emits both the IETF ``RateLimit-*`` fields and the legacy ``X-RateLimit-*``
  aliases for one release, so clients can self-throttle during the transition,
* answers 429 with a ``Retry-After`` header (seconds) when the limit is hit,
* DEGRADES to a bounded in-process limiter when Redis is unreachable. A cache
  outage does not switch throttling off; it falls back to per-instance capacity
  (roughly N x the budget across N instances) and counts the event. Authenticated
  general traffic, unauthenticated auth traffic and expensive tool/image paths
  all use that fallback rather than failing open.

Two flavors:
  ``rate_limit(scope, ...)``        — authenticated endpoints, keyed per user
                                      (optionally per-org via ``key_builder``).
  ``rate_limit_anon(scope, ...)``   — unauthenticated endpoints (login/register),
                                      keyed by the trusted-proxy-resolved client IP.

Usage::

    @router.get("/search")
    async def search(..., _rl: None = Depends(rate_limit("search", limit=60))):
        ...
"""

from __future__ import annotations

import time
from typing import Any, Callable
from uuid import UUID

import structlog
from backend.app.api.deps import get_current_user, get_db
from backend.app.core.client_ip import resolve_client_ip
from backend.app.core.config import settings
from backend.app.domain.user.models import User
from backend.app.infrastructure.cache.redis_client import redis_service, resolve_rate_limit_algorithm
from backend.app.infrastructure.resilience.inprocess import in_process_rate_limit
from backend.app.services.observability.metrics import metrics_collector
from fastapi import Depends, Request, Response, status
from fastapi.responses import JSONResponse
from sqlmodel.ext.asyncio.session import AsyncSession

logger = structlog.get_logger(__name__)

# IETF RateLimit fields, plus the legacy X- aliases dual-emitted for one
# release. Keeping both means an existing client that reads X- does not break
# while new clients move to the standard names.
RATE_LIMIT_HEADER_LIMIT = "RateLimit-Limit"
RATE_LIMIT_HEADER_REMAINING = "RateLimit-Remaining"
RATE_LIMIT_HEADER_RESET = "RateLimit-Reset"
LEGACY_RATE_LIMIT_HEADER_LIMIT = "X-RateLimit-Limit"
LEGACY_RATE_LIMIT_HEADER_REMAINING = "X-RateLimit-Remaining"
LEGACY_RATE_LIMIT_HEADER_RESET = "X-RateLimit-Reset"
RETRY_AFTER_HEADER = "Retry-After"


class RateLimitError(Exception):
    """Internal sentinel converted to a 429 JSON response with Retry-After.

    Carries the full standard header payload (``Retry-After`` plus
    ``X-RateLimit-*``) so the exception handler emits them on the 429. The
    injected response's headers are discarded the moment an exception handler
    returns a fresh response, so the payload must travel with the exception.
    """

    def __init__(
        self,
        retry_after_seconds: int,
        limit: int = 0,
        remaining: int = 0,
        window_seconds: int | None = None,
    ):
        super().__init__(f"Rate limit exceeded. Retry after {retry_after_seconds}s.")
        self.retry_after_seconds = retry_after_seconds
        window = window_seconds or retry_after_seconds
        self.headers = {
            RETRY_AFTER_HEADER: str(retry_after_seconds),
            **_build_header_payload(limit, remaining, window),
        }


def _validate_log_budget(limit: int, algorithm: str) -> None:
    """Reject a route-level configuration that would make the log an OOM risk.

    ``check_rate_limit`` repeats this at call time; failing at dependency
    construction means a misconfigured route fails at startup instead of on the
    first request.
    """
    if algorithm == "sliding_log" and limit > settings.RATE_LIMIT_LOG_MAX_ENTRIES:
        raise ValueError(
            f"{algorithm} is unsafe above {settings.RATE_LIMIT_LOG_MAX_ENTRIES} entries; "
            "use algorithm='token_bucket' for large budgets"
        )


def _build_header_payload(limit: int, remaining: int, window_seconds: int) -> dict[str, str]:
    remaining_value = str(max(0, remaining))
    limit_value = str(limit)
    reset_value = str(window_seconds)
    return {
        RATE_LIMIT_HEADER_LIMIT: limit_value,
        RATE_LIMIT_HEADER_REMAINING: remaining_value,
        # Seconds until budget is available again. Both tiers refill/reset
        # continuously, so the window itself is the honest bound.
        RATE_LIMIT_HEADER_RESET: reset_value,
        LEGACY_RATE_LIMIT_HEADER_LIMIT: limit_value,
        LEGACY_RATE_LIMIT_HEADER_REMAINING: remaining_value,
        LEGACY_RATE_LIMIT_HEADER_RESET: reset_value,
    }


async def _check_and_enforce(
    request: Request,
    response: Response,
    identifier: str,
    limit: int,
    window_seconds: int,
    *,
    scope: str,
    algorithm: str,
) -> None:
    started = time.perf_counter()
    fallback = False
    tier = resolve_rate_limit_algorithm(algorithm, limit, window_seconds)
    try:
        allowed, remaining = await redis_service.check_rate_limit(
            identifier,
            limit=limit,
            window_seconds=window_seconds,
            algorithm=tier,
        )
    except Exception as exc:
        # Degrade, do not fail open. The local limiter preserves the ceiling for
        # this process; N instances admit roughly N x the shared budget during
        # the outage. Both counters fire so a Redis outage is visible and
        # pageable rather than silently turning throttling off.
        fallback = True
        metrics_collector.increment("redis_fail_open")
        metrics_collector.increment(
            "rate_limit_fallback",
            attributes={"scope": scope, "algorithm": tier},
        )
        logger.warning(
            "rate_limit_check_failed_in_process_fallback",
            identifier=identifier,
            scope=scope,
            error=str(exc),
        )
        allowed, remaining = in_process_rate_limit(
            identifier,
            limit=limit,
            window_seconds=window_seconds,
            algorithm=tier,
        )

    metrics_collector.record_latency(
        "rate_limit_check",
        (time.perf_counter() - started) * 1000.0,
        {"scope": scope, "algorithm": tier, "fallback": fallback},
    )
    outcome = "rate_limit_allowed" if allowed else "rate_limit_denied"
    metrics_collector.increment(
        outcome,
        attributes={"scope": scope, "algorithm": tier, "fallback": fallback},
    )

    payload = _build_header_payload(limit, remaining, window_seconds)
    # Stash on request.state as well: an exception handler returns a fresh
    # response that discards the injected Response's headers, so the main app's
    # HTTPException handler re-emits these from request.state.
    request.state.rate_limit_headers = payload
    for name, value in payload.items():
        response.headers[name] = value

    if not allowed:
        raise RateLimitError(
            retry_after_seconds=window_seconds,
            limit=limit,
            remaining=remaining,
            window_seconds=window_seconds,
        )


def org_scoped_key(scope: str, user_id: UUID, org_id: UUID | None) -> str:
    """Per-org rate-limit bucket, with a per-user fallback for non-org users.

    Multi-tenant isolation: all members of an org share a single bucket, so a
    busy tenant burns only its own budget and cannot starve other tenants.
    Users without an org are their own tenant and keep a per-user bucket.
    """
    if org_id is not None:
        return f"{scope}:org:{org_id}"
    return f"{scope}:user:{user_id}"


async def _resolve_org_id_for_user(session: AsyncSession, user_id: UUID) -> UUID | None:
    from backend.app.services.orgs.service import OrganizationService

    return await OrganizationService(session).resolve_org_id(user_id)


# Module-level hook so tests can substitute a fake org resolver (mirrors the
# ``redis_service`` seam below).
resolve_org_id_for_user = _resolve_org_id_for_user


def rate_limit(
    scope: str,
    limit: int | None = None,
    window_seconds: int = 60,
    key_builder: Callable[[Request, User], str] | None = None,
    org_scope: bool = False,
    algorithm: str = "token_bucket",
) -> Any:
    """FastAPI dependency for authenticated endpoints, keyed per user by default.

    ``key_builder`` can fold in extra key material, e.g.
    ``lambda req, u: f"{scope}:{u.id}:{org_id}"`` for custom per-org keys.

    ``org_scope`` switches to the standard per-org bucket (see
    :func:`org_scoped_key`): members of an organization share one bucket and
    users without an org keep a per-user bucket. This is the multi-tenant
    isolation default for high-volume endpoints (tools/files).
    """
    bucket_limit = limit or settings.RATE_LIMIT_PER_MINUTE
    _validate_log_budget(bucket_limit, algorithm)

    def _default_key(request: Request, current_user: User) -> str:
        return f"{scope}:{current_user.id}"

    async def dependency(
        request: Request,
        response: Response,
        current_user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ) -> None:
        if org_scope:
            org_id = await resolve_org_id_for_user(session, current_user.id)
            key = org_scoped_key(scope, current_user.id, org_id)
        else:
            builder = key_builder or _default_key
            key = builder(request, current_user)
        await _check_and_enforce(
            request,
            response,
            key,
            bucket_limit,
            window_seconds,
            scope=scope,
            algorithm=algorithm,
        )

    return Depends(dependency)


def rate_limit_anon(
    scope: str,
    limit: int,
    window_seconds: int = 60,
    algorithm: str = "token_bucket",
) -> Any:
    """FastAPI dependency for unauthenticated endpoints, keyed by client IP.

    Used on login/register so brute-forcing is throttled before any user lookup.
    The client address is resolved through :func:`resolve_client_ip`, which
    honours a forwarded header only from a configured trusted proxy. Reading
    ``request.client.host`` directly (as this did) collapses every visitor onto
    the proxy's address behind a reverse proxy, which is a self-DoS, and reading
    X-Forwarded-For directly lets a caller mint a fresh bucket per request.
    """
    _validate_log_budget(limit, algorithm)

    async def dependency(request: Request, response: Response) -> None:
        client_ip = resolve_client_ip(request, settings.TRUSTED_PROXY_IPS)
        await _check_and_enforce(
            request,
            response,
            f"{scope}:ip:{client_ip}",
            limit,
            window_seconds,
            scope=scope,
            algorithm=algorithm,
        )

    return Depends(dependency)


def rate_limit_error_handler(request: Request, exc: RateLimitError) -> JSONResponse:
    """Starlette exception handler converting RateLimitError into RFC 6585 429."""
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={
            "type": "https://nexus-assistant.ai/errors/rate-limit-exceeded",
            "title": "RATE_LIMIT_EXCEEDED",
            "status": status.HTTP_429_TOO_MANY_REQUESTS,
            "detail": str(exc),
        },
        headers=exc.headers,
    )
