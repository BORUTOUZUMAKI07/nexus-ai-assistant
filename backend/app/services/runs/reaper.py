"""Reap agent runs whose executor died without marking them terminal.

A run's row is the single source of truth for whether a reader should keep
waiting (``domain/run/models.py``). If the process that owns the run is killed
by a deploy, an OOM, or a free-tier spin-down, nothing in that process can flip
the row, so every rejoin waits on a run nobody owns and the per-thread slot
guard can refuse the conversation permanently. The reaper is the out-of-process
tombstone: it fails rows whose heartbeat has not moved within the staleness
window, and the normal reader path then ends and replays.

The sweep is intentionally small and idempotent. It is safe to run at boot and
on a timer, from more than one process at once: it only transitions
``running -> failed`` and a second pass finds nothing to do.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Callable

import structlog
from backend.app.core.config import settings
from backend.app.domain.run.repository import RunRepository

logger = structlog.get_logger(__name__)


async def reap_stale_runs(
    *,
    session_factory: Callable[[], Any],
    stale_after_seconds: float | None = None,
    limit: int = 200,
) -> int:
    """Fail up to ``limit`` running runs whose heartbeat is older than the window.

    Returns the number reaped. Never raises for an infrastructure error: the
    reaper runs from a background task whose only failure mode should be a log
    line, not a crashed lifespan.
    """
    window = (
        settings.RUN_STALE_AFTER_SECONDS
        if stale_after_seconds is None
        else stale_after_seconds
    )
    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(
        seconds=max(1.0, float(window))
    )
    try:
        async with session_factory() as session:
            reaped = await RunRepository(session).reap_stale_runs(
                stale_before=cutoff, limit=limit
            )
    except Exception as exc:  # fail-open: a maintenance sweep must not break boot
        logger.warning(
            "run_reaper_failed",
            error_type=type(exc).__name__,
            stale_after_seconds=window,
        )
        return 0
    if reaped:
        logger.warning(
            "stale_runs_reaped",
            count=reaped,
            stale_after_seconds=window,
        )
    return reaped
