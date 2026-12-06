"""
Abstract Cache Service Interface.
Enforces Interface Segregation, Open/Closed, and Dependency Inversion principles for cache and state backends.
"""

from abc import ABC, abstractmethod
from typing import Any


class ICacheService(ABC):
    """
    Abstract contract for distributed/in-memory cache providers (Redis, Memcached, MemoryCache).
    """

    @abstractmethod
    async def get(self, key: str) -> str | None:
        """Retrieve a cached string value."""
        pass

    @abstractmethod
    async def set(self, key: str, value: str, ttl_seconds: int | None = None) -> bool:
        """Store a key-value pair with optional time-to-live."""
        pass

    @abstractmethod
    async def set_if_absent(self, key: str, value: str, ttl_seconds: int) -> bool:
        """Atomically write ``key`` only when it does not already exist.

        Returns True when the write won the race, False when the key was
        already present. This is the primitive behind every "exactly once"
        decision in the app — single-use refresh tokens (AuthService.refresh)
        and the resilience circuit-breaker / rate-limit guards
        (infrastructure.resilience.guards) — all call it through the
        ``ICacheService`` seam, so it must be part of the interface rather than
        an implementation detail of ``RedisService``.
        """
        pass

    @abstractmethod
    async def delete(self, key: str) -> int:
        """Delete a key from cache."""
        pass

    @abstractmethod
    async def scan(self, prefix: str, limit: int = 1000) -> list[str]:
        """Return at most ``limit`` keys starting with ``prefix``.

        Used for the bounded session inventory. Implementations must use a
        server-side incremental scan (Redis SCAN), never KEYS: KEYS blocks the
        whole Redis instance on large databases.
        """
        pass

    @abstractmethod
    async def is_token_blacklisted(self, jti: str) -> bool:
        """Check if a JWT ID is blacklisted."""
        pass

    @abstractmethod
    async def blacklist_token(self, jti: str, ttl_seconds: int) -> None:
        """Blacklist a JWT ID until its expiry."""
        pass

    @abstractmethod
    async def check_rate_limit(
        self,
        identifier: str,
        limit: int = 100,
        window_seconds: int = 60,
        cost: int = 1,
    ) -> tuple[bool, int]:
        """Check and consume rate limit budget. Returns (is_allowed, remaining).

        Implementations may provide two storage tiers: an O(1) token bucket for
        large API/tool/image budgets, and an exact sliding log for the tiny
        auth/OTP/reset windows. The decision must be atomic and must use the
        data store's own clock.
        """
        pass

    @abstractmethod
    async def rotate_refresh_token(
        self,
        jti: str,
        ttl_seconds: int,
        grace_window_seconds: int,
        race_response: str | None = None,
    ) -> dict[str, Any]:
        """Atomically rotate a single-use refresh token via Lua script.

        Returns {"action": "first_use"} when the jti was absent and claimed,
        {"action": "race_replay", "data": str} when already used but a race
        response is cached, or {"action": "theft"} when already used with no
        cached response (stolen token).

        Implementations must expire the used marker after ``ttl_seconds`` and
        the cached race response after ``grace_window_seconds``: an entry that
        never expires turns the grace window into a permanent replay allowance.
        """
        pass
