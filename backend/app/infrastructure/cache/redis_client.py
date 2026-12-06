import hashlib
import uuid
from typing import Any, Literal, cast

import redis.asyncio as redis
from backend.app.core.config import settings
from backend.app.infrastructure.cache.base import ICacheService
from redis.exceptions import NoScriptError

# Kept local rather than imported from resilience.inprocess: that package's
# __init__ imports the guards, which import this module (circular at import).
RateLimitAlgorithm = Literal["token_bucket", "sliding_log"]

# Async Redis client instance. ``protocol=2`` keeps redis-py on RESP2: the
# library's default RESP3 handshake tries ``CLIENT MAINT_NOTIFICATIONS``, which
# Upstash does not implement (logs a noisy 'Command is not available' line on
# every pooled connection).
#
# redis-py is a hard dependency. A previous version installed a dict-backed
# `_InMemoryRedis` when the import failed: it ignored TTLs and raised on Lua
# scripts, so a missing package silently removed rate limiting and caching from
# production. Let the ImportError surface at boot instead.
redis_client: redis.Redis = redis.from_url(
    settings.REDIS_URL,
    encoding="utf-8",
    decode_responses=True,
    max_connections=settings.REDIS_MAX_CONNECTIONS,
    protocol=2,
    socket_connect_timeout=2.0,
    socket_timeout=2.0,
)


#: O(1) token bucket. Capacity is ``limit``; tokens refill at
#: ``limit / window_seconds``. Redis' own clock supplies ``now`` so instances
#: with skewed app clocks cannot disagree about the decision.
_BUCKET_SCRIPT = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])

local clock = redis.call('TIME')
local now = tonumber(clock[1]) + tonumber(clock[2]) / 1000000

local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1])
local last = tonumber(data[2])
if tokens == nil then
  tokens = capacity
  last = now
end

local refill = capacity / window
tokens = math.min(capacity, tokens + math.max(0, now - last) * refill)

local allowed = 0
local retry = 0
if tokens >= cost then
  tokens = tokens - cost
  allowed = 1
else
  retry = math.ceil((cost - tokens) / refill)
end

redis.call('HSET', key, 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('PEXPIRE', key, math.ceil(window * 1000) + 1000)
return {allowed, math.floor(tokens), retry}
"""

#: Exact sliding-window log, reserved for the tiny auth/OTP/reset windows where
#: "no more than N in any window" matters. One member per unit of cost; the
#: request token makes members unique even when two requests read the same
#: Redis clock value.
_SLIDING_LOG_SCRIPT = """
local key = KEYS[1]
local window = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
local cost = tonumber(ARGV[3])
local request_token = ARGV[4]

local clock = redis.call('TIME')
local now = tonumber(clock[1]) + tonumber(clock[2]) / 1000000

redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
local current = redis.call('ZCARD', key)
if (current + cost) > limit then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  local retry = 0
  if oldest[2] ~= nil then
    retry = math.ceil(tonumber(oldest[2]) + window - now)
  end
  return {0, math.max(0, limit - current), retry}
end

for i = 1, cost do
  redis.call('ZADD', key, now + (i - 1) / 1000000, request_token .. ':' .. i)
end
redis.call('PEXPIRE', key, math.ceil(window * 1000))
return {1, limit - (current + cost), 0}
"""


def resolve_rate_limit_algorithm(algorithm: str, limit: int, window_seconds: int) -> RateLimitAlgorithm:
    """Pick the storage tier, or validate an explicit one.

    ``auto`` keeps the old small-window behaviour (exact log) and sends every
    larger budget to the O(1) bucket. Production call sites name their tier
    explicitly so a future edit to a limit cannot silently change the algorithm.
    """
    if algorithm == "auto":
        return "sliding_log" if limit <= 20 and window_seconds <= 3600 else "token_bucket"
    if algorithm not in ("token_bucket", "sliding_log"):
        raise ValueError("algorithm must be 'auto', 'token_bucket' or 'sliding_log'")
    return cast(RateLimitAlgorithm, algorithm)


class RedisService(ICacheService):
    def __init__(self, client: redis.Redis = redis_client):
        self.client = client
        # Scripts are content-addressed; EVALSHA is one round trip once loaded.
        # A process-local set avoids repeating SCRIPT LOAD for every request.
        self._loaded_scripts: set[str] = set()

    async def _run_script(self, script: str, keys: list[str], args: list[Any]) -> Any:
        """Run ``script`` with EVALSHA, loading it once and after a Redis restart."""
        # SHA1 is only a content address for Redis' script cache, not a
        # security primitive; saying so keeps the scanner from flagging it.
        sha = hashlib.sha1(script.encode("utf-8"), usedforsecurity=False).hexdigest()
        if sha not in self._loaded_scripts:
            await self.client.script_load(script)
            self._loaded_scripts.add(sha)
        try:
            return await self.client.evalsha(sha, len(keys), *keys, *args)
        except NoScriptError:
            # Redis restarted (or flushed its script cache) after our load.
            await self.client.script_load(script)
            return await self.client.evalsha(sha, len(keys), *keys, *args)

    async def get(self, key: str) -> str | None:
        return await self.client.get(key)

    async def set(self, key: str, value: str, ttl_seconds: int | None = None) -> bool:
        if ttl_seconds:
            return await self.client.set(key, value, ex=ttl_seconds)
        return await self.client.set(key, value)

    async def set_if_absent(self, key: str, value: str, ttl_seconds: int) -> bool:
        """Atomically write ``key`` only if it does not exist (SETNX + TTL).

        Returns True when the write succeeded (key was absent), False when the
        key is already present. Used for single-use refresh-token guards and
        the resilience guards in ``infrastructure.resilience.guards``.
        """
        return bool(await self.client.set(key, value, nx=True, ex=ttl_seconds))

    async def delete(self, key: str) -> int:
        return await self.client.delete(key)

    async def scan(self, prefix: str, limit: int = 1000) -> list[str]:
        """Bounded incremental key scan. Never uses KEYS (blocks Redis)."""
        if not prefix or limit < 1:
            return []
        found: list[str] = []
        cursor = 0
        while True:
            cursor, batch = await self.client.scan(cursor, match=f"{prefix}*", count=min(100, limit))
            found.extend(batch)
            if cursor == 0 or len(found) >= limit:
                break
        return found[:limit]

    async def is_token_blacklisted(self, jti: str) -> bool:
        return await self.client.exists(f"blacklist:{jti}") > 0

    async def blacklist_token(self, jti: str, ttl_seconds: int) -> None:
        await self.client.setex(f"blacklist:{jti}", ttl_seconds, "true")

    async def check_rate_limit(
        self,
        identifier: str,
        limit: int = 100,
        window_seconds: int = 60,
        cost: int = 1,
        *,
        algorithm: str = "auto",
    ) -> tuple[bool, int]:
        """Atomically consume rate-limit budget. Returns (is_allowed, remaining).

        Two storage tiers share one atomic decision:

        * ``token_bucket`` (default for API/tool/image paths) stores two numbers
          in a hash and refills at ``limit / window_seconds``. Storage is O(1),
          so a 100,000-request budget cannot become 100,000 ZSET members.
        * ``sliding_log`` keeps an exact per-request window and is used only for
          the tiny auth/OTP/reset limits (5-20) where precision matters.

        Both scripts read Redis' own ``TIME`` and return in one round trip, so
        two racing requests cannot both pass and instances cannot disagree
        because of app-clock skew. ``algorithm="auto"`` preserves the historical
        behaviour for callers that do not name a tier.
        """
        if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 256:
            raise ValueError("identifier must be a non-empty string of at most 256 characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100000:
            raise ValueError("limit must be an integer between 1 and 100000")
        if isinstance(window_seconds, bool) or not isinstance(window_seconds, int) or not 1 <= window_seconds <= 86400:
            raise ValueError("window_seconds must be an integer between 1 and 86400")
        if isinstance(cost, bool) or not isinstance(cost, int) or not 1 <= cost <= limit:
            raise ValueError("cost must be an integer between 1 and limit")

        tier = resolve_rate_limit_algorithm(algorithm, limit, window_seconds)
        if tier == "sliding_log" and limit > settings.RATE_LIMIT_LOG_MAX_ENTRIES:
            # A log stores one member per request, up to ``limit`` of them. Past
            # this bound it is an OOM/noisy-neighbour hazard; the caller must
            # use the O(1) bucket instead.
            raise ValueError(
                "sliding_log is unsafe above "
                f"{settings.RATE_LIMIT_LOG_MAX_ENTRIES} entries; use algorithm='token_bucket' "
                "for large limits"
            )

        key = f"rate_limit:{identifier}"
        if tier == "sliding_log":
            result = await self._run_script(
                _SLIDING_LOG_SCRIPT,
                [key],
                [window_seconds, limit, cost, uuid.uuid4().hex],
            )
        else:
            result = await self._run_script(
                _BUCKET_SCRIPT,
                [key],
                [limit, window_seconds, cost],
            )
        allowed = bool(result[0])
        remaining = max(0, int(result[1]))
        return allowed, remaining

    async def rotate_refresh_token(
        self,
        jti: str,
        ttl_seconds: int,
        grace_window_seconds: int,
        race_response: str | None = None,
    ) -> dict[str, Any]:
        """
        Atomically rotate a single-use refresh token via a Lua script.

        Uses SET NX on ``refresh:used:{jti}`` so exactly one caller wins and
        mints new tokens; any duplicate presentation of the same jti either
        replays the winner's tokens (race replay, within grace window) or is
        treated as theft (no race response published).

        Both entries carry a TTL: the used marker lives for the life of the
        token it consumed, and the race entry lives for exactly
        ``grace_window_seconds``. That second TTL *is* the grace window. Without
        it the window was only a flag Python checked on read, so a captured
        token replayed days later was still answered with the winner's session.

        Returns a dict with one of:
          {"action": "first_use"}        -- key was absent, we claimed it
          {"action": "race_replay", "data": str} -- jti already used, race response cached
          {"action": "theft"}            -- jti already used, no race response (stolen token)
        """
        script = """
        local used_key = KEYS[1]
        local race_key = KEYS[2]
        local race_json = ARGV[1]
        local grace = tonumber(ARGV[2])
        local ttl = tonumber(ARGV[3])

        local existing = redis.call('GET', used_key)
        if existing then
            -- Already consumed: check if the winner published a race response
            local cached = redis.call('GET', race_key)
            if cached then
                return {1, cached}
            end
            -- Return empty string instead of nil to prevent nil being dropped
            -- from the Lua table when passed to Python (nil values are
            -- dropped from tables, causing index out of range errors)
            return {1, ""}
        end

        -- First use: claim the jti, keeping the marker for as long as the
        -- token it consumed could still be presented.
        redis.call('SET', used_key, '1', 'EX', ttl)

        -- Publish the winner's tokens for the loser. The expiry *is* the grace
        -- window: once it lapses a replay has no cached response and is theft.
        if race_json and #race_json > 0 and grace and grace > 0 then
            redis.call('SET', race_key, race_json, 'EX', grace)
        end

        return {0, ""}
        """
        result = await self._run_script(
            script,
            [f"refresh:used:{jti}", f"refresh:race:{jti}"],
            [
                # Nothing to replay when the window is off: with no TTL to
                # apply the script would cache the winner's tokens forever.
                (race_response or "") if grace_window_seconds > 0 else "",
                grace_window_seconds,
                max(1, ttl_seconds),
            ],
        )
        action = int(result[0])
        data = result[1]
        if action == 0:
            return {"action": "first_use"}
        if data and grace_window_seconds > 0:
            return {"action": "race_replay", "data": data}
        return {"action": "theft"}


# Singleton instance for backwards-compatibility
redis_service = RedisService()


def get_cache_service() -> ICacheService:
    """Dependency provider returning the active ICacheService implementation."""
    return redis_service
