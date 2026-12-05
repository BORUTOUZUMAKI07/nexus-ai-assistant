"""Durable reconciliation for cross-store deletions owed by a DB erasure.

A GDPR erasure or a conversation delete is authoritative in Postgres, but the
vector index, object storage and Mem0 cannot join that transaction. Trying to
delete them *before* the commit meant a rolled-back erasure could leave those
stores erased for an account that still existed; deleting them only after the
commit means a crash in between leaves data behind with nothing that remembers to
remove it.

The fix is the small outbox in ``domain/system/models.ErasurePurgeTask``:

* the purge rows are written in the same transaction as the DB deletion, so a
  failure before the commit loses both and a success keeps exactly the work owed;
* the caller attempts the purges immediately after the commit (latency), and
  ``reconcile_purge_tasks`` retries anything that failed or never got attempted.

Every purge is idempotent. Qdrant deletes by filter, Supabase storage delete
treats a missing object as gone, and Mem0's delete-all is a namespace wipe, so a
task attempted twice by the inline path and the sweep is harmless.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import structlog
from backend.app.domain.system.models import ErasurePurgeTask
from sqlmodel import select

logger = structlog.get_logger(__name__)

#: Bounded exponential backoff between failed sweep attempts. The sweep runs on
#: an interval, so the ceiling keeps a permanently broken store from being
#: hammered once per tick.
_BACKOFF_BASE_SECONDS = 30
_BACKOFF_MAX_SECONDS = 3600


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class PurgeSpec:
    """One cross-store deletion. Its key makes re-enqueueing idempotent."""

    kind: str
    user_id: UUID
    target: str | None = None

    @property
    def idempotency_key(self) -> str:
        scope = f"erasure:{self.user_id}:{self.kind}"
        return f"{scope}:{self.target}" if self.target else scope


class ErasurePurger:
    """Applies one purge to the store it names.

    Dependencies are injectable so fake-based tests never touch Qdrant,
    Supabase or Mem0. Defaults are resolved lazily, which also keeps importing
    this module cheap.
    """

    def __init__(
        self,
        *,
        vector_store: Any | None = None,
        storage: Any | None = None,
        long_term: Any | None = None,
    ) -> None:
        self._vector_store = vector_store
        self._storage = storage
        self._long_term = long_term

    def _vector(self) -> Any:
        if self._vector_store is None:
            from backend.app.infrastructure.vector.qdrant_client import vector_db

            self._vector_store = vector_db
        return self._vector_store

    def _storage_client(self) -> Any:
        if self._storage is None:
            from backend.app.infrastructure.storage.supabase_storage import (
                storage_client,
            )

            self._storage = storage_client
        return self._storage

    def _ltm(self) -> Any:
        if self._long_term is None:
            from backend.app.services.memory.long_term import long_term_memory

            self._long_term = long_term_memory
        return self._long_term

    async def run(self, spec: PurgeSpec) -> tuple[bool, str | None]:
        """Attempt one purge. Returns ``(ok, detail)`` and never raises.

        A ``False`` return from a store (rather than an exception) is a failure
        too: ``delete_all_for_user`` and the storage client deliberately swallow
        their own errors and report ``False``, which the old call sites ignored.
        """
        try:
            if spec.kind == "vector_user":
                await self._vector().delete_by_filter({"user_id": str(spec.user_id)})
            elif spec.kind == "vector_file":
                if not spec.target:
                    return False, "vector_file purge is missing a file id"
                await self._vector().delete_by_filter({"file_id": spec.target})
            elif spec.kind == "storage":
                if not spec.target:
                    return False, "storage purge is missing a path"
                deleted = await self._storage_client().delete(spec.target)
                if deleted is False:
                    return False, "storage delete reported failure"
            elif spec.kind == "mem0":
                removed = await self._ltm().delete_all_for_user(spec.user_id)
                if removed is False:
                    return False, "mem0 delete reported failure"
            else:
                return False, f"unknown purge kind: {spec.kind}"
            return True, None
        except Exception as exc:
            logger.warning(
                "erasure_purge_attempt_failed",
                kind=spec.kind,
                user_id=str(spec.user_id),
                target=spec.target,
                error_type=type(exc).__name__,
            )
            return False, f"{type(exc).__name__}: {exc}"


async def enqueue_purge_tasks(
    session: Any, specs: Iterable[PurgeSpec]
) -> dict[str, UUID]:
    """Record the purges owed by an erasure, in the caller's transaction.

    Returns ``{idempotency_key: task_id}`` for the rows actually added. Writes
    nothing when the table is unavailable (a deploy ahead of its migration):
    adding rows that cannot be flushed would abort the erasure commit itself,
    which is worse than falling back to the pre-existing inline purge.
    """
    specs = list(specs)
    if not specs:
        return {}
    keys = [spec.idempotency_key for spec in specs]
    try:
        existing_rows = (
            await session.exec(
                select(ErasurePurgeTask).where(
                    ErasurePurgeTask.idempotency_key.in_(keys)
                )
            )
        ).all()
    except Exception as exc:
        logger.warning(
            "erasure_purge_enqueue_unavailable",
            error_type=type(exc).__name__,
            detail="table missing or unreadable; using inline purge only",
        )
        return {}

    existing = {row.idempotency_key for row in existing_rows}
    task_ids: dict[str, UUID] = {}
    for spec in specs:
        key = spec.idempotency_key
        if key in existing or key in task_ids:
            continue
        task = ErasurePurgeTask(
            user_id=spec.user_id,
            kind=spec.kind,
            target=spec.target,
            idempotency_key=key,
        )
        session.add(task)
        task_ids[key] = task.id
    return task_ids


def record_attempt(
    task: ErasurePurgeTask, *, ok: bool, detail: str | None
) -> None:
    """Apply one attempt's outcome to a task row (no commit)."""
    now = _now()
    task.attempts += 1
    if ok:
        task.status = "succeeded"
        task.last_error = None
        task.finished_at = now
        return
    task.last_error = (detail or "purge failed")[:2000]
    if task.attempts >= task.max_attempts:
        task.status = "dead_letter"
        task.finished_at = now
        return
    task.status = "pending"
    delay = min(
        _BACKOFF_MAX_SECONDS,
        _BACKOFF_BASE_SECONDS * (2 ** max(0, task.attempts - 1)),
    )
    task.available_at = now + timedelta(seconds=delay)


async def attempt_purge_jobs(
    session_factory: Callable[[], Any] | None,
    specs: Iterable[PurgeSpec],
    task_ids: dict[str, UUID],
    *,
    purger: ErasurePurger,
) -> None:
    """Attempt the purges immediately after the erasure commit.

    The purges themselves always run (latency: the user's data should not wait
    for the next sweep). Their *bookkeeping* runs on a separate unit of work
    when one is available, so the erasure transaction stays exactly what it was
    -- the DB deletion plus the enqueued tasks -- and a failure to record the
    outcome cannot reopen or dirty it.

    ``session_factory=None`` is the unit-test / session-scoped case: the purge
    still runs, and the next sweep records the result. That keeps the erasure's
    commit count independent of cross-store availability.
    """
    specs = list(specs)
    if not specs:
        return

    results: list[tuple[PurgeSpec, bool, str | None]] = []
    for spec in specs:
        ok, detail = await purger.run(spec)
        results.append((spec, ok, detail))

    if not task_ids or session_factory is None:
        # No separate unit of work: leave the rows pending for the sweep. The
        # purge already happened; redoing an idempotent delete is harmless and
        # the sweep is what turns "attempted" into "recorded".
        return

    try:
        async with session_factory() as session:
            for spec, ok, detail in results:
                task_id = task_ids.get(spec.idempotency_key)
                if task_id is None:
                    continue
                task = await session.get(ErasurePurgeTask, task_id)
                if task is None:
                    continue
                record_attempt(task, ok=ok, detail=detail)
                session.add(task)
            await session.commit()
    except Exception as exc:
        logger.warning(
            "erasure_purge_bookkeeping_failed",
            error_type=type(exc).__name__,
            jobs=len(specs),
        )


async def reconcile_purge_tasks(
    *,
    session_factory: Callable[[], Any],
    purger: ErasurePurger | None = None,
    limit: int = 200,
) -> int:
    """Retry due pending purges. Returns the number attempted.

    Fail-open by design: this runs from a background loop whose only failure
    mode should be a log line. Bounded by ``limit`` so a large backlog drains
    over several ticks instead of one long transaction.
    """
    purger = purger or ErasurePurger()
    now = _now()
    try:
        async with session_factory() as session:
            rows = list(
                (
                    await session.exec(
                        select(ErasurePurgeTask)
                        .where(
                            ErasurePurgeTask.status == "pending",
                            ErasurePurgeTask.available_at <= now,
                        )
                        .order_by(ErasurePurgeTask.available_at.asc())
                        .limit(limit)
                    )
                ).all()
            )
            if not rows:
                return 0
            for row in rows:
                spec = PurgeSpec(
                    kind=row.kind, user_id=row.user_id, target=row.target
                )
                ok, detail = await purger.run(spec)
                record_attempt(row, ok=ok, detail=detail)
                session.add(row)
            await session.commit()
            return len(rows)
    except Exception as exc:
        logger.warning(
            "erasure_purge_sweep_failed", error_type=type(exc).__name__
        )
        return 0
