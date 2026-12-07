"""Time and confidence policy for every canonical memory tier.

These functions are pure so the same decay curve that runs in the hourly sweeper
can be asserted in a unit test without a database. They mirror the existing
``user_memories`` lifecycle constants rather than inventing a second trust
model: a fact does not become more trustworthy because it moved tables.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from backend.app.services.memory.contracts import MemoryStatus

CONFIDENCE_FLOOR = 0.2
INITIAL_CONFIDENCE = 0.7
REINFORCEMENT_STEP = 0.05
DEFAULT_HALF_LIFE_DAYS = 30.0
WORKING_TTL_MINUTES = 120
EPISODE_TTL_DAYS = 90
PROCEDURE_TTL_DAYS = 180


def naive_utc_now() -> datetime:
    """Project timestamps the way the existing SQLModel columns store them."""
    return datetime.now(UTC).replace(tzinfo=None)


def coerce_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=None) if value.tzinfo else value


def decay_confidence(
    confidence: float,
    *,
    last_used_at: datetime | None,
    updated_at: datetime | None,
    now: datetime | None = None,
    half_life_days: float = DEFAULT_HALF_LIFE_DAYS,
) -> float:
    """Time-decay towards the floor; reinforcement is the only upward force.

    ``max(last_used_at, updated_at)`` is the anchor: a memory that was written
    yesterday but recalled today must not decay as if it had been idle for a
    month.
    """
    now = coerce_datetime(now) or naive_utc_now()
    anchors = [d for d in (coerce_datetime(last_used_at), coerce_datetime(updated_at)) if d]
    anchor = max(anchors) if anchors else now
    elapsed_days = max(0.0, (now - anchor).total_seconds() / 86400.0)
    decayed = confidence * (0.5 ** (elapsed_days / max(half_life_days, 0.001)))
    return float(round(max(CONFIDENCE_FLOOR, min(1.0, decayed)), 6))


def reinforce_confidence(confidence: float) -> float:
    """One observed useful recall, bounded below 1.0."""
    return round(min(1.0, max(CONFIDENCE_FLOOR, confidence) + REINFORCEMENT_STEP), 6)


def working_expires_at(now: datetime | None = None, ttl_minutes: int = WORKING_TTL_MINUTES) -> datetime:
    return (coerce_datetime(now) or naive_utc_now()) + timedelta(minutes=ttl_minutes)


def episode_expires_at(now: datetime | None = None, ttl_days: int = EPISODE_TTL_DAYS) -> datetime:
    return (coerce_datetime(now) or naive_utc_now()) + timedelta(days=ttl_days)


def procedure_expires_at(now: datetime | None = None, ttl_days: int = PROCEDURE_TTL_DAYS) -> datetime:
    return (coerce_datetime(now) or naive_utc_now()) + timedelta(days=ttl_days)


def is_expired(status: str, expires_at: datetime | None, *, now: datetime | None = None) -> bool:
    """Expired means 'eligible for archive', never 'delete the evidence'."""
    if status != "active":
        return False
    if expires_at is None:
        return False
    expiry = coerce_datetime(expires_at)
    return expiry is not None and expiry <= (coerce_datetime(now) or naive_utc_now())


def archive_status(status: str, expires_at: datetime | None, *, now: datetime | None = None) -> MemoryStatus:
    if is_expired(status, expires_at, now=now):
        return "archived"
    return cast(MemoryStatus, status)


def build_idempotency_key(scope: str, **parts: Any) -> str:
    """Deterministic, opaque key for a logical memory write.

    Callers pass stable business identifiers (conversation, message span, tool
    names) rather than random UUIDs, so a retried request or duplicated graph
    node cannot create a second row. Sorting and string-coercing keeps UUIDs,
    ints and lists stable across processes.
    """
    payload = json.dumps(
        {"scope": scope, **{key: _stable(value) for key, value in sorted(parts.items())}},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _stable(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        coerced = coerce_datetime(value)
        return coerced.isoformat() if coerced else ""
    if isinstance(value, (list, tuple)):
        return [_stable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _stable(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    return value
