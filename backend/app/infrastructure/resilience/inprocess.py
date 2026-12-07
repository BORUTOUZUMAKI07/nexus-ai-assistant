"""Bounded in-process fallback limiter for Redis outages.

Redis is the shared decision point: one Lua script, one round trip, correct
across every instance. When Redis is unreachable the request path must still be
bounded. This module is that degradation, not a second primary limiter.

Two algorithms mirror the Redis tiers:

* ``token_bucket`` -- O(1) state per key, refilling at ``limit / window``
  tokens per second. Used for general API, tool and image paths.
* ``sliding_log`` -- an exact window, used only for the tiny auth/OTP/reset
  buckets where precision matters more than memory.

Capacity is *per process*: N instances can admit roughly N times the configured
budget during an outage. That is the documented trade-off of staying available
without failing open. The next call after Redis recovers goes back to Redis;
there is no sticky mode switch.

State is bounded so a flood of distinct identifiers cannot grow the process
without limit. The structures are plain dicts mutated without an ``await`` in
between, which is atomic from the event loop's point of view.
"""
from __future__ import annotations

import math
import time
from collections import deque
from typing import Literal

RateLimitAlgorithm = Literal["token_bucket", "sliding_log"]

#: Per-structure cap. A dictionary sweep removes expired buckets first, then the
#: least-recently-used entry if the cap is still reached.
_MAX_BUCKETS = 4096

#: The oldest a bucket can plausibly be and still matter. Used only to decide
#: whether a bucket is safe to evict; callers supply the real window.
_MAX_WINDOW_SECONDS = 86_400

_TOKEN_BUCKETS: dict[str, tuple[float, float]] = {}
_LOG_WINDOWS: dict[str, deque[float]] = {}


def reset_in_process_state() -> None:
    """Drop all fallback state. Tests use this between cases."""
    _TOKEN_BUCKETS.clear()
    _LOG_WINDOWS.clear()


def _validate(
    identifier: str,
    limit: int,
    window_seconds: int,
    cost: int,
    algorithm: str,
) -> None:
    if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 256:
        raise ValueError("identifier must be a non-empty string of at most 256 characters")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100000:
        raise ValueError("limit must be an integer between 1 and 100000")
    if (
        isinstance(window_seconds, bool)
        or not isinstance(window_seconds, int)
        or not 1 <= window_seconds <= 86400
    ):
        raise ValueError("window_seconds must be an integer between 1 and 86400")
    if isinstance(cost, bool) or not isinstance(cost, int) or not 1 <= cost <= limit:
        raise ValueError("cost must be an integer between 1 and limit")
    if algorithm not in ("token_bucket", "sliding_log"):
        raise ValueError("algorithm must be 'token_bucket' or 'sliding_log'")


def _evict_one(now: float) -> None:
    """Make room in the bounded fallback state.

    Expired entries are dropped first; if every entry is still live the least
    recently used one is evicted. Eviction can only *loosen* a fallback cap, and
    it happens at the cap boundary, so a flood cannot both fill memory and gain
    unlimited allowance.

    The sweep runs only when a structure is actually at its cap. Doing it on
    every request would make the fallback O(number of live buckets) on the hot
    path for no benefit.
    """
    if len(_TOKEN_BUCKETS) < _MAX_BUCKETS and len(_LOG_WINDOWS) < _MAX_BUCKETS:
        return

    cutoff = now - _MAX_WINDOW_SECONDS
    for key in [k for k, (_tokens, last) in _TOKEN_BUCKETS.items() if last <= cutoff]:
        _TOKEN_BUCKETS.pop(key, None)
    for key in [k for k, window in _LOG_WINDOWS.items() if not window or window[-1] <= cutoff]:
        _LOG_WINDOWS.pop(key, None)

    if len(_TOKEN_BUCKETS) >= _MAX_BUCKETS and _TOKEN_BUCKETS:
        oldest = min(_TOKEN_BUCKETS, key=lambda k: _TOKEN_BUCKETS[k][1])
        _TOKEN_BUCKETS.pop(oldest, None)
    if len(_LOG_WINDOWS) >= _MAX_BUCKETS and _LOG_WINDOWS:
        oldest = min(_LOG_WINDOWS, key=lambda k: _LOG_WINDOWS[k][-1])
        _LOG_WINDOWS.pop(oldest, None)


def in_process_rate_limit(
    identifier: str,
    limit: int = 100,
    window_seconds: int = 60,
    cost: int = 1,
    *,
    algorithm: RateLimitAlgorithm = "token_bucket",
    now: float | None = None,
) -> tuple[bool, int]:
    """Consume ``cost`` from a bounded local bucket. Returns (allowed, remaining).

    ``now`` is injectable so property tests can advance the clock without
    sleeping. Production callers leave it unset and get ``time.monotonic()``.
    """
    _validate(identifier, limit, window_seconds, cost, algorithm)
    current = time.monotonic() if now is None else now
    _evict_one(current)

    if algorithm == "sliding_log":
        window = _LOG_WINDOWS.get(identifier)
        if window is None:
            window = deque()
            _LOG_WINDOWS[identifier] = window
        cutoff = current - window_seconds
        while window and window[0] <= cutoff:
            window.popleft()
        if len(window) + cost > limit:
            return False, max(0, limit - len(window))
        for _ in range(cost):
            window.append(current)
        return True, max(0, limit - len(window))

    tokens, last = _TOKEN_BUCKETS.get(identifier, (float(limit), current))
    refill_per_second = limit / float(window_seconds)
    tokens = min(float(limit), tokens + max(0.0, current - last) * refill_per_second)
    if tokens + 1e-9 >= cost:
        tokens -= cost
        allowed = True
    else:
        allowed = False
    _TOKEN_BUCKETS[identifier] = (tokens, current)
    return allowed, max(0, int(math.floor(tokens)))
