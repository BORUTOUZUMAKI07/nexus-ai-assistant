"""Property and race tests for the Redis-outage fallback limiter.

These run without Redis by design: the fallback is what protects the request
path when Redis is gone, so its burst/boundary behaviour deserves direct tests.
"""
from __future__ import annotations

import asyncio

import pytest
from backend.app.infrastructure.resilience import inprocess
from backend.app.infrastructure.resilience.inprocess import (
    in_process_rate_limit,
    reset_in_process_state,
)
from hypothesis import given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st


@pytest.fixture(autouse=True)
def _clean_state():
    reset_in_process_state()
    yield
    reset_in_process_state()


@hypothesis_settings(max_examples=100, deadline=None)
@given(
    limit=st.integers(min_value=1, max_value=50),
    window_seconds=st.integers(min_value=1, max_value=3600),
)
def test_token_bucket_admits_exactly_the_burst_then_refuses(limit, window_seconds):
    # Hypothesis re-enters this function for every example, but the autouse
    # fixture runs once per test; clear the module state for each generated case.
    reset_in_process_state()
    now = 1_000.0
    results = [
        in_process_rate_limit(
            "property:bucket",
            limit=limit,
            window_seconds=window_seconds,
            algorithm="token_bucket",
            now=now,
        )[0]
        for _ in range(limit + 1)
    ]
    assert results == [True] * limit + [False]


@hypothesis_settings(max_examples=100, deadline=None)
@given(
    limit=st.integers(min_value=1, max_value=50),
    window_seconds=st.integers(min_value=1, max_value=3600),
)
def test_exact_log_admits_the_same_burst(limit, window_seconds):
    reset_in_process_state()
    now = 1_000.0
    results = [
        in_process_rate_limit(
            "property:log",
            limit=limit,
            window_seconds=window_seconds,
            algorithm="sliding_log",
            now=now,
        )[0]
        for _ in range(limit + 1)
    ]
    assert results == [True] * limit + [False]


@hypothesis_settings(max_examples=100, deadline=None)
@given(
    limit=st.integers(min_value=2, max_value=30),
    cost=st.integers(min_value=1, max_value=5),
)
def test_cost_weighting_rounds_down_to_whole_calls(limit, cost):
    if cost > limit:
        return
    reset_in_process_state()
    now = 2_000.0
    expected_allowed = limit // cost
    outcomes = [
        in_process_rate_limit(
            "property:cost",
            limit=limit,
            window_seconds=60,
            cost=cost,
            algorithm="token_bucket",
            now=now,
        )[0]
        for _ in range(expected_allowed + 1)
    ]
    assert outcomes == [True] * expected_allowed + [False]


def test_token_bucket_refills_over_time():
    limit, window = 10, 10
    now = 3_000.0
    for _ in range(limit):
        assert in_process_rate_limit("refill", limit, window, algorithm="token_bucket", now=now)[0]
    assert not in_process_rate_limit("refill", limit, window, algorithm="token_bucket", now=now)[0]

    # One full window later the bucket is full again.
    assert in_process_rate_limit(
        "refill", limit, window, algorithm="token_bucket", now=now + window
    )[0]


def test_exact_log_forgets_entries_outside_the_window():
    now = 4_000.0
    for _ in range(3):
        assert in_process_rate_limit(
            "expire-log", limit=3, window_seconds=60, algorithm="sliding_log", now=now
        )[0]
    assert not in_process_rate_limit(
        "expire-log", limit=3, window_seconds=60, algorithm="sliding_log", now=now
    )[0]
    assert in_process_rate_limit(
        "expire-log", limit=3, window_seconds=60, algorithm="sliding_log", now=now + 61
    )[0]


@pytest.mark.asyncio
async def test_concurrent_consumers_cannot_oversubscribe_the_bucket():
    """No await occurs inside the fallback, so 100 racing tasks admit exactly 10.

    The request path is a single event loop per worker; the fallback deliberately
    does no I/O, so a read-modify-write cannot interleave between tasks.
    """

    async def consume():
        return in_process_rate_limit(
            "race:bucket", 10, 60, algorithm="token_bucket", now=5_000.0
        )

    outcomes = await asyncio.gather(*[consume() for _ in range(100)])
    assert sum(1 for allowed, _ in outcomes if allowed) == 10


def test_fallback_state_is_bounded_and_evicts_the_oldest(monkeypatch):
    monkeypatch.setattr(inprocess, "_MAX_BUCKETS", 3)
    for i in range(10):
        in_process_rate_limit(
            f"bounded:{i}", limit=10, window_seconds=60, algorithm="token_bucket", now=float(i)
        )
    assert len(inprocess._TOKEN_BUCKETS) <= 3
    assert "bounded:0" not in inprocess._TOKEN_BUCKETS
    assert "bounded:9" in inprocess._TOKEN_BUCKETS
