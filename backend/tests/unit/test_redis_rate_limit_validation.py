from unittest.mock import AsyncMock

import pytest
from backend.app.core.config import settings
from backend.app.infrastructure.cache.redis_client import RedisService


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"identifier": "", "limit": 10, "window_seconds": 60, "cost": 1},
        {"identifier": "x" * 257, "limit": 10, "window_seconds": 60, "cost": 1},
        {"identifier": "user", "limit": 0, "window_seconds": 60, "cost": 1},
        {"identifier": "user", "limit": True, "window_seconds": 60, "cost": 1},
        {"identifier": "user", "limit": 10, "window_seconds": 0, "cost": 1},
        {"identifier": "user", "limit": 10, "window_seconds": 60, "cost": 0},
        {"identifier": "user", "limit": 10, "window_seconds": 60, "cost": 11},
        {"identifier": "user", "limit": 10, "window_seconds": 60, "cost": 1, "algorithm": "bogus"},
    ],
)
async def test_rate_limiter_rejects_invalid_parameters(kwargs):
    client = AsyncMock()
    service = RedisService(client)

    with pytest.raises(ValueError):
        await service.check_rate_limit(**kwargs)

    client.script_load.assert_not_awaited()
    client.evalsha.assert_not_awaited()


@pytest.mark.asyncio
async def test_rate_limiter_accepts_valid_parameters_and_uses_evalsha():
    client = AsyncMock()
    client.evalsha.return_value = [1, 9]
    service = RedisService(client)

    allowed, remaining = await service.check_rate_limit(
        identifier="user:123",
        limit=10,
        window_seconds=60,
        cost=1,
        algorithm="token_bucket",
    )

    assert allowed is True
    assert remaining == 9
    client.script_load.assert_awaited_once()
    client.evalsha.assert_awaited_once()
    client.eval.assert_not_awaited()


@pytest.mark.asyncio
async def test_token_bucket_script_uses_redis_time_and_constant_storage():
    client = AsyncMock()
    client.evalsha.return_value = [1, 99]
    service = RedisService(client)

    await service.check_rate_limit(
        "api:org:1", limit=100_000, window_seconds=86_400, algorithm="token_bucket"
    )

    script = client.script_load.await_args.args[0]
    assert "redis.call('TIME')" in script
    assert "HSET" in script
    assert "HMGET" in script
    # A 100k budget must not write 100k set members.
    assert "ZADD" not in script
    # The script sees only capacity/window/cost; the app clock is not an input.
    assert client.evalsha.await_args.args[1:] == (
        1,
        "rate_limit:api:org:1",
        100_000,
        86_400,
        1,
    )


@pytest.mark.asyncio
async def test_sliding_log_uses_redis_time_and_a_unique_request_token():
    client = AsyncMock()
    client.evalsha.return_value = [1, 4]
    service = RedisService(client)

    for _ in range(2):
        await service.check_rate_limit(
            "auth:login:ip", limit=5, window_seconds=60, algorithm="sliding_log"
        )

    script = client.script_load.await_args.args[0]
    assert "redis.call('TIME')" in script
    assert "ZADD" in script
    assert "PEXPIRE" in script
    # Two calls must never share a ZSET member, even if they read the same
    # Redis clock value: the per-call token is the disambiguator.
    calls = client.evalsha.await_args_list
    first_token = calls[0].args[-1]
    second_token = calls[1].args[-1]
    assert first_token != second_token
    assert len(first_token) == 32


@pytest.mark.asyncio
async def test_auto_uses_the_log_only_for_small_windows():
    client = AsyncMock()
    client.evalsha.return_value = [1, 9]
    service = RedisService(client)

    await service.check_rate_limit("auth:login", limit=10, window_seconds=60)
    assert "ZADD" in client.script_load.await_args.args[0]

    client.reset_mock()
    client.evalsha.return_value = [1, 99]
    await service.check_rate_limit("api:search", limit=100, window_seconds=60)
    assert "HSET" in client.script_load.await_args.args[0]


@pytest.mark.asyncio
async def test_sliding_log_rejects_a_dangerously_large_budget():
    client = AsyncMock()
    service = RedisService(client)

    with pytest.raises(ValueError, match="sliding_log is unsafe"):
        await service.check_rate_limit(
            "api:search",
            limit=settings.RATE_LIMIT_LOG_MAX_ENTRIES + 1,
            window_seconds=60,
            algorithm="sliding_log",
        )

    client.script_load.assert_not_awaited()
    client.evalsha.assert_not_awaited()
