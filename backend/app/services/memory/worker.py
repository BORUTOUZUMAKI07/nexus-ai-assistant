"""Background projector for canonical memory mutations.

The outbox exists so a canonical write does not have to wait on derived work or
on a third-party vector store. This worker drains pending rows, creates the
derived edges, and retries with bounded backoff. It is opt-in at the process
level, matching the existing post-answer outbox worker; the canonical rows and
their audit entries are durable even when the worker is off.
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog
from backend.app.core.config import settings

logger = structlog.get_logger(__name__)


def memory_outbox_worker_enabled() -> bool:
    return bool(settings.MEMORY_LAYER_ENABLED and settings.MEMORY_OUTBOX_ENABLED)


class MemoryOutboxWorker:
    def __init__(self, session_factory: Any, poll_seconds: int | None = None) -> None:
        self._session_factory = session_factory
        self._poll_seconds = max(1, int(poll_seconds or settings.MEMORY_OUTBOX_POLL_SECONDS))
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._run(), name="memory-outbox-worker")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            return
        finally:
            self._task = None

    async def _run(self) -> None:
        from backend.app.services.memory.canonical import CanonicalMemoryService

        while True:
            try:
                service = CanonicalMemoryService(session_factory=self._session_factory)
                processed = await service.process_pending_outbox(limit=50)
                if processed:
                    logger.info("memory_outbox_batch_processed", processed=processed)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("memory_outbox_batch_failed", error=str(exc))
            await asyncio.sleep(self._poll_seconds)
