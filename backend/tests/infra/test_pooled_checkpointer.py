"""Tests for the pool-backed LangGraph checkpointer concurrency path."""

from __future__ import annotations

import asyncio

import pytest
from backend.app.agents.orchestrator.graph import PooledAsyncPostgresSaver
from langgraph.checkpoint.base import BaseCheckpointSaver
from psycopg_pool import AsyncConnectionPool


class _FakeCursor:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None


class _FakeConn:
    def cursor(self, *args, **kwargs):
        return _FakeCursor()


class _FakeConnCM:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, exc_type, exc, tb):
        return None


def _make_pool() -> AsyncConnectionPool:
    # Closed pool object is enough for isinstance checks and lifecycle tests;
    # we monkeypatch connection checkout in concurrency tests.
    return AsyncConnectionPool(
        conninfo="postgresql://user:pass@localhost:5432/db",
        min_size=1,
        max_size=2,
        open=False,
    )


@pytest.mark.asyncio
async def test_pooled_saver_is_langgraph_checkpointer():
    pool = _make_pool()
    saver = PooledAsyncPostgresSaver(pool)
    assert isinstance(saver, BaseCheckpointSaver)


@pytest.mark.asyncio
async def test_pooled_saver_aclose_closes_pool():
    pool = _make_pool()
    # Simulate an open pool without connecting to a real DB.
    pool._closed = False
    closed = {"called": False}

    async def fake_close():
        closed["called"] = True
        pool._closed = True

    pool.close = fake_close  # type: ignore[method-assign]
    saver = PooledAsyncPostgresSaver(pool)
    await saver.aclose()
    assert closed["called"] is True


@pytest.mark.asyncio
async def test_pooled_cursor_does_not_hold_global_lock(monkeypatch):
    """Concurrent pool operations must not serialize on saver.lock."""
    from langgraph.checkpoint.postgres import _ainternal

    pool = _make_pool()
    saver = PooledAsyncPostgresSaver(pool)

    in_cursor = 0
    max_in_cursor = 0
    lock_held_inside = False
    release = asyncio.Event()

    class _FakeGetConn:
        def __init__(self, _conn):
            self.conn = _FakeConn()

        async def __aenter__(self):
            return self.conn

        async def __aexit__(self, exc_type, exc, tb):
            return None

    monkeypatch.setattr(_ainternal, "get_connection", lambda _conn: _FakeGetConn(_conn))

    async def hold_cursor():
        nonlocal in_cursor, max_in_cursor, lock_held_inside
        async with saver._cursor() as _cur:
            in_cursor += 1
            max_in_cursor = max(max_in_cursor, in_cursor)
            if saver.lock.locked():
                lock_held_inside = True
            await release.wait()
            in_cursor -= 1

    t1 = asyncio.create_task(hold_cursor())
    await asyncio.sleep(0.05)
    t2 = asyncio.create_task(hold_cursor())
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.gather(t1, t2)

    assert max_in_cursor == 2
    assert lock_held_inside is False
