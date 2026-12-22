"""
Run durability and rejoin — the tests for the fix recorded in project guidelines.

The defect under test: the SSE endpoint ran the graph inside its own
``StreamingResponse`` generator, so a run's lifetime was the HTTP request's. A
refresh closed the generator, the event loop hit its ``is_disconnected`` break,
and the rest of the answer was never produced — along with the assistant
message, the usage row and the cost row, because those were written *after* that
break. There was also no run id, no event log, and no endpoint to replay them,
so "resume after refresh" could not honestly be built on the client side.

Grouped by what has to be true. Each group is written so that reverting the
corresponding part of the fix makes it fail:

  A. The repository issues the queries we think it does — asserted on the
     compiled statement including the comparison *operator*, because flipping
     ``>`` to ``>=`` or ``eq`` to ``ne`` changes neither the parameters nor the
     string form (project guidelines).
  B. The writer's batching contract: live before durable, both flush triggers,
     and a bounded retry when the database is broken.
  C. The tailer's two rules: contiguous-only live delivery, and termination from
     ``status`` rather than from a stream going quiet.
  D. The executor's frame sequence is unchanged by the refactor — the refactor
     moved *who writes the log*, not what a client sees.
  E. The HTTP surface, including the ownership check on rejoin.
  F. The migration matches the models, so autogenerate reports no drift.

The durable store is faked (``FakeRunStore``) because SQLAlchemy's ability to
filter is not what is under test; group A is where the query itself is verified.
"""

import asyncio
import json
import operator
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from backend.app.domain.run.models import AgentRun, RunEvent
from backend.app.domain.run.repository import RunRepository
from backend.app.domain.run.service import RunService
from backend.app.services.runs import executor as run_executor
from backend.app.services.runs.executor import execute_run, iter_graph_frames
from backend.app.services.runs.log import (
    SUBSCRIBER_QUEUE_SIZE,
    RunBroker,
    RunWriter,
    tail_run,
)
from backend.tests.fakes import (
    FakeResult,
    FakeRunSession,
    FakeRunStore,
    RecordingRunSession,
    _eval_clause,
)
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage

# ── The durable store is faked ───────────────────────────────────────────────
# FakeRunStore / FakeRunSession live in tests/fakes.py alongside every other
# fake in this repo (project guidelines), because two
# test files need them: this one, and test_batch_a_wiring.py, whose /stream tests
# have to stop writing to the real database now that the endpoint opens a session
# for the run log. A second copy would be a second answer to "what does
# RunRepository actually issue", and the two would drift.

# The repo root, for the cross-repo checks (the migration's SQL, and that the BFF
# forwards the same header name). Resolved from this file rather than assumed to
# be the CWD, because project guidelines is explicit that pytest must be run from
# `backend/` and a relative path would be the first thing to break under it.
REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def store() -> FakeRunStore:
    return FakeRunStore()


@pytest.fixture
def session_factory(store: FakeRunStore):
    return lambda: FakeRunSession(store)


@pytest.fixture
def broker() -> RunBroker:
    return RunBroker()


def _always_fails(message: str):
    """A session factory that dies on call.

    Synchronous on purpose: the writer enters the factory's *result* as an async
    context manager, so an ``async def`` factory would fail somewhere else
    entirely and never reach its body — which would make a retry-count assertion
    vacuous.
    """

    def _factory():
        raise RuntimeError(message)

    return _factory


async def _new_run(session_factory, **kw) -> AgentRun:
    async with session_factory() as session:
        return await RunService(session).start_run(
            conversation_id=kw.pop("conversation_id", uuid4()),
            user_id=kw.pop("user_id", uuid4()),
            thread_id=kw.pop("thread_id", "t"),
            mode=kw.pop("mode", "normal"),
        )


async def _collect(gen: AsyncGenerator) -> list:
    return [item async for item in gen]


async def _await_listener(broker, run_id, timeout: float = 5.0) -> None:
    """Wait until a reader is attached to ``run_id``, or raise ``TimeoutError``.

    Deliberately bounded *and* deliberately sleeping. The unbounded form,
    ``while broker.listener_count(run_id) < 1: await asyncio.sleep(0)``, looks
    like patience and is a busy-wait: it burns a core, and the moment the
    condition stops being reachable it never returns. That is not a theoretical
    concern -- it is exactly what the ``is_terminal`` revert produces, because
    the reader then returns before it ever subscribes. Discovered by the C2
    revert harness, which spent six minutes on 381s of CPU and then reported the
    revert as INCONCLUSIVE: a hang is not a result, and a harness that can hang
    cannot tell "load-bearing" from "machine is slow". A 10ms poll keeps the
    wait as cheap as ``sleep(0)`` without the spin.
    """

    async def _poll() -> None:
        while broker.listener_count(run_id) < 1:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(_poll(), timeout=timeout)


def _predicates(statement) -> dict[str, tuple]:
    """``{column: (operator, bound value)}`` for every conjunct of a statement.

    Read from the AST of the expression rather than from ``str(statement)``: the
    string form of ``seq > 3`` and ``seq >= 3`` differ only by one character,
    which is exactly the kind of difference a reader skims past.
    """
    from sqlalchemy.sql.elements import BinaryExpression

    out: dict[str, tuple] = {}
    for clause in statement._where_criteria:
        assert isinstance(clause, BinaryExpression), f"unexpected clause {clause!r}"
        out[clause.left.key] = (clause.operator, clause.right.value)
    return out


# ══ Group A — the queries are the ones we think ══════════════════════════════


async def test_the_replay_cursor_is_strictly_greater_than_what_the_client_has():
    """``seq > after_seq``, not ``>=``.

    ``>=`` replays the frame the client already holds on every reconnect, and the
    duplicate is indistinguishable from a real one downstream. Neither mistake
    shows up in the bound parameters, so the operator is asserted on its own.
    """
    session = RecordingRunSession(FakeRunStore())
    await RunRepository(session).events_after(uuid4(), 7)
    predicates = _predicates(session.statements[0])

    assert predicates["run_id"][0] is operator.eq
    assert predicates["seq"][0] is operator.gt, "must be strictly greater, not >="
    assert predicates["seq"][1] == 7


async def test_replay_is_ordered_ascending_and_bounded():
    """Ascending because frames replay out of order otherwise; bounded so a
    pathological run cannot make one reconnect buffer an unbounded response."""
    session = RecordingRunSession(FakeRunStore())
    await RunRepository(session).events_after(uuid4(), 0)
    statement = session.statements[0]

    assert statement._limit == 500
    assert "DESC" not in str(statement).upper()


async def test_the_ownership_check_filters_user_id_in_the_same_statement():
    """The IDOR guard must not be fetch-then-compare.

    Fetch-then-compare answers differently for "not yours" and "does not exist",
    which confirms to a caller that a guessed run id is real. Both predicates
    belong in one statement, so a run is never read before ownership is known.
    """
    session = RecordingRunSession(FakeRunStore())
    intruder = uuid4()
    await RunRepository(session).get_run_for_user(uuid4(), intruder)
    predicates = _predicates(session.statements[0])

    assert set(predicates) == {"id", "user_id"}
    assert predicates["user_id"] == (operator.eq, intruder)


async def test_events_from_two_runs_never_share_rows(session_factory):
    """``add_events`` takes the run id as an argument, not as instance state.

    Two runs in flight at once is the normal case, so a "current run" attribute
    would cross-write them silently instead of raising.
    """
    run_a, run_b = uuid4(), uuid4()
    async with session_factory() as session:
        await RunService(session).append_events(run_a, [(1, {"type": "a"})])
        await RunService(session).append_events(run_b, [(1, {"type": "b"})])

    async with session_factory() as session:
        got_a = await RunService(session).events_after(run_a, 0)
        got_b = await RunService(session).events_after(run_b, 0)

    assert [e.payload["type"] for e in got_a] == ["a"]
    assert [e.payload["type"] for e in got_b] == ["b"]


async def test_the_latest_run_for_a_conversation_is_the_newest_one(session_factory, store):
    """Ordering by time, so "which run was I watching" has an answer."""
    conversation_id, user_id = uuid4(), uuid4()
    created = []
    for day in (3, 1, 2):
        run = await _new_run(session_factory, conversation_id=conversation_id, user_id=user_id)
        run.created_at = datetime(2026, 1, day)
        created.append(run)

    async with session_factory() as session:
        latest = await RunService(session).latest_for_conversation(conversation_id, user_id)
        other_users = await RunService(session).latest_for_conversation(conversation_id, uuid4())

    assert latest.id == created[0].id, "day 3 is the newest despite being inserted first"
    assert other_users is None, "a conversation with no runs of the caller's is not someone else's"


# ══ Group B — the writer's batching contract ════════════════════════════════


async def test_a_frame_reaches_a_subscriber_before_any_row_is_written(session_factory, broker):
    """Live delivery must not wait on the database.

    With batching effectively disabled the frame is observable while
    ``persisted`` is zero. A writer that flushed *before* publishing would pass
    every other test in this file and make streaming as slow as the database.
    """
    run_id = uuid4()
    writer = RunWriter(
        run_id=run_id,
        broker=broker,
        session_factory=session_factory,
        flush_interval=3600.0,
        batch_size=100_000,
    )
    queue = broker.subscribe(run_id)

    await writer.emit({"type": "text_delta", "content": "hi"})

    assert queue.get_nowait() == (1, {"type": "text_delta", "content": "hi"})
    assert writer.persisted == 0


async def test_sequence_numbers_are_one_based_and_gap_free(session_factory, broker):
    """A reader treats "the next seq" as the next frame, so there can be no holes."""
    writer = RunWriter(run_id=uuid4(), broker=broker, session_factory=session_factory)
    seqs = [await writer.emit({"type": "text_delta", "content": str(i)}) for i in range(25)]
    assert seqs == list(range(1, 26))


async def test_the_batch_size_forces_a_flush(session_factory, broker):
    writer = RunWriter(
        run_id=uuid4(),
        broker=broker,
        session_factory=session_factory,
        flush_interval=3600.0,
        batch_size=4,
    )
    for i in range(3):
        await writer.emit({"type": "text_delta", "content": str(i)})
    assert writer.persisted == 0, "3 of 4 must stay buffered"

    await writer.emit({"type": "text_delta", "content": "3"})
    assert writer.persisted == 4, "the fourth frame must force the batch out"


async def test_the_interval_forces_a_flush(session_factory, broker):
    """Time, not only count, must flush — a slow answer is still a stream."""
    writer = RunWriter(
        run_id=uuid4(),
        broker=broker,
        session_factory=session_factory,
        flush_interval=0.05,
        batch_size=100_000,
    )
    await writer.emit({"type": "text_delta", "content": "a"})
    assert writer.persisted == 0

    await asyncio.sleep(0.08)
    await writer.emit({"type": "text_delta", "content": "b"})
    assert writer.persisted == 2


async def test_flushing_an_empty_buffer_does_not_touch_the_database(session_factory, broker, store):
    """``flush`` runs from the terminal path, which may have nothing buffered."""
    writer = RunWriter(run_id=uuid4(), broker=broker, session_factory=session_factory)
    await writer.flush()
    assert store.commits == 0


async def test_a_broken_database_is_retried_then_dropped_rather_than_forever(broker):
    """Every attempt failing drops the batch; an unbounded retry buffer would be
    a memory leak with a delayed fuse that only manifests while the database is
    unhealthy — exactly when the run is already at risk. The count is pinned so
    "bounded" stays true rather than becoming "a lot"."""
    attempts = {"n": 0}

    def exploding_session_factory():
        attempts["n"] += 1
        raise RuntimeError("database is on fire")

    writer = RunWriter(
        run_id=uuid4(),
        broker=broker,
        session_factory=exploding_session_factory,
        flush_interval=0.0,
        batch_size=10,
    )
    await writer.emit({"type": "text_delta", "content": "a"})

    assert attempts["n"] == 3, "three bounded attempts, not an unbounded loop"
    assert writer.dropped == 1, "the batch must be dropped, not queued forever"


async def test_a_transient_flush_failure_recovers_without_dropping(broker, store):
    """One bad connection is retried, not thrown away.

    Regression origin: a live run dropped a frame to ``ConnectionDoesNotExistError``
    followed by ``OSError`` because both attempts fired within a millisecond of
    each other. Retrying with no delay is one attempt written twice; the backoff
    is what makes the second one able to succeed.
    """
    calls = {"n": 0}

    def real_factory():
        return FakeRunSession(store)

    def flaky_session_factory():
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("connection reset")
        return real_factory()

    writer = RunWriter(
        run_id=uuid4(),
        broker=broker,
        session_factory=flaky_session_factory,
        flush_interval=0.0,
        batch_size=10,
    )
    await writer.emit({"type": "text_delta", "content": "recovered"})

    assert calls["n"] == 2, "the retry must actually reconnect"
    assert writer.persisted == 1
    assert writer.dropped == 0
    assert len(store.events) == 1


async def test_a_frame_still_reaches_subscribers_when_the_database_is_down(broker):
    """The live path must not depend on the durable path at all.

    Asserted on the subscriber rather than on the writer's internals: if this
    failed, every connected user would get nothing during a database blip even
    though the answer was being produced normally.
    """
    dead_session_factory = _always_fails("no database")

    run_id = uuid4()
    queue = broker.subscribe(run_id)
    writer = RunWriter(
        run_id=run_id,
        broker=broker,
        session_factory=dead_session_factory,
        flush_interval=0.0,
        batch_size=1,
    )
    await writer.emit({"type": "text_delta", "content": "still streamed"})

    seq, frame = queue.get_nowait()
    assert (seq, frame["content"]) == (1, "still streamed")


async def test_a_full_subscriber_queue_drops_the_frame_rather_than_stalling_the_run(broker):
    """A slow reader must not be able to apply backpressure to the run.

    Dropping is the right direction: the reader detects the missing sequence and
    re-reads the durable copy. Blocking would let one abandoned browser tab
    freeze an answer for everyone else on the run.
    """
    run_id = uuid4()
    queue = broker.subscribe(run_id)
    assert queue.maxsize == SUBSCRIBER_QUEUE_SIZE

    for i in range(SUBSCRIBER_QUEUE_SIZE):
        broker.publish(run_id, i + 1, {"type": "text_delta", "content": str(i)})
    # The run must keep going. This returns rather than blocking.
    broker.publish(run_id, SUBSCRIBER_QUEUE_SIZE + 1, {"type": "text_delta", "content": "after"})

    assert queue.qsize() == SUBSCRIBER_QUEUE_SIZE
    assert queue.get_nowait()[0] == 1, "the oldest frames survive; the overflow is the cost"


# ══ Group C — the tailer's two rules ════════════════════════════════════════


async def test_a_client_joining_a_finished_run_gets_the_whole_answer(session_factory, broker):
    """The §9.25 promise, stated as a test: a refresh loses nothing.

    The run is terminal and every frame is durable, so the reader replays the
    answer from the start and stops — instead of showing the truncated tail that
    used to be all a reconnecting client could get.
    """
    run = await _new_run(session_factory)
    frames = [
        {"type": "text_delta", "content": "Hello"},
        {"type": "text_delta", "content": ", world"},
        {"type": "done", "content": "Hello, world"},
    ]
    async with session_factory() as session:
        await RunRepository(session).add_events(run.id, [(i + 1, f) for i, f in enumerate(frames)])
        await RunService(session).finish(run.id, status="completed", event_count=3)

    replayed = await _collect(tail_run(run.id, session_factory=session_factory, broker=broker))
    assert replayed == frames


async def test_after_seq_resumes_without_duplicating_or_skipping(session_factory, broker):
    """A client holding frames 1-2 asks for the rest, not for all of them."""
    run = await _new_run(session_factory)
    frames = [{"type": "text_delta", "content": str(i)} for i in range(5)]
    async with session_factory() as session:
        await RunRepository(session).add_events(run.id, [(i + 1, f) for i, f in enumerate(frames)])
        await RunService(session).finish(run.id, status="completed")

    resumed = await _collect(tail_run(run.id, after_seq=2, session_factory=session_factory, broker=broker))
    assert [f["content"] for f in resumed] == ["2", "3", "4"]


async def test_a_dropped_live_frame_is_recovered_from_the_log_before_its_successors(session_factory, broker):
    """Contiguous-only delivery, and what happens when a frame never arrives live.

    Frames 1-4 arrive live. Frames 5 and 6 are written durably but not published
    (the shape a full subscriber queue produces), and 7 arrives live. A reader
    that yielded 7 on sight would advance its cursor to 7 and skip 5 and 6 as
    already seen — the answer silently loses a chunk.
    """
    run = await _new_run(session_factory)
    writer = RunWriter(
        run_id=run.id,
        broker=broker,
        session_factory=session_factory,
        flush_interval=0.0,
        batch_size=1,
    )
    # The reader attaches *first*, so frames 1-4 arrive live while it is reading.
    #
    # On `listener_count`, not on a sleep. A sleep is a guess about how long the
    # reader takes to reach `broker.subscribe`, and under a loaded machine (the
    # full suite) it guessed wrong: the reader attached *after* `publish_end`,
    # so it never saw frame 7 live, replayed only the six durable rows, and
    # stopped — `['0'..'5']` instead of `['0'..'6']`. This test passed alone and
    # failed in the suite, which is the shape of a flaky test rather than of a
    # flaky reader, and it was only the ordering of the assertions that made the
    # cause visible.
    reader = tail_run(run.id, session_factory=session_factory, broker=broker, poll_seconds=0.05)
    task = asyncio.create_task(_collect(reader))
    await _await_listener(broker, run.id)

    for i in range(4):
        await writer.emit({"type": "text_delta", "content": str(i)})

    # Durable, but never published live — the shape a full subscriber queue
    # produces when frames are dropped on their way to this reader.
    async with session_factory() as session:
        await RunRepository(session).add_events(
            run.id,
            [
                (5, {"type": "text_delta", "content": "4"}),
                (6, {"type": "text_delta", "content": "5"}),
            ],
        )
    broker.publish(run.id, 7, {"type": "text_delta", "content": "6"})

    async with session_factory() as session:
        await RunService(session).finish(run.id, status="completed")
    broker.publish_end(run.id)

    delivered = await asyncio.wait_for(task, timeout=5.0)
    assert [f["content"] for f in delivered] == ["0", "1", "2", "3", "4", "5", "6"]


async def test_the_reader_replays_first_then_follows_live(session_factory, broker):
    """The normal rejoin-mid-run shape: catch up, then stream.

    Both frames come from one writer with immediate flushes, which is the real
    shape -- a run has exactly one writer, and it owns the numbering. Hand-
    inserting a durable row and then letting a fresh writer publish would create
    a duplicate sequence number, which is not a state the executor can produce.
    """
    run = await _new_run(session_factory)
    writer = RunWriter(
        run_id=run.id,
        broker=broker,
        session_factory=session_factory,
        flush_interval=0.0,
        batch_size=1,
    )
    await writer.emit({"type": "text_delta", "content": "past"})

    reader = tail_run(run.id, session_factory=session_factory, broker=broker, poll_seconds=0.05)
    first = await anext(reader)

    await writer.emit({"type": "text_delta", "content": "live"})
    second = await anext(reader)

    async with session_factory() as session:
        await RunService(session).finish(run.id, status="completed")
    broker.publish_end(run.id)
    rest = await asyncio.wait_for(_collect(reader), timeout=5.0)

    assert [first["content"], second["content"]] == ["past", "live"]
    assert rest == [], "the completed run ends the read rather than hanging"


async def test_a_quiet_stream_does_not_end_the_read_only_status_does(session_factory, broker):
    """A silent stream is indistinguishable from a dead client.

    If "no frames for a while" ended the read, every quiet run would look
    finished and the client would stop before the answer arrived — which is the
    failure this whole change exists to remove.
    """
    run = await _new_run(session_factory)
    reader = tail_run(run.id, session_factory=session_factory, broker=broker, poll_seconds=0.02)

    task = asyncio.create_task(_collect(reader))
    # Wait for the reader to actually be attached before claiming it is still
    # reading. With a bare sleep the assertion holds even when the reader has not
    # started yet -- the task is trivially not done -- so the test would pass
    # without ever having exercised the idle path it exists to check.
    await _await_listener(broker, run.id)
    assert not task.done(), "the run is still running, so the reader must still be reading"

    async with session_factory() as session:
        await RunService(session).finish(run.id, status="failed", error="graph exploded")

    assert await asyncio.wait_for(task, timeout=5.0) == []


async def test_the_final_frames_are_read_even_when_status_flipped_first(session_factory, broker):
    """The ordering guarantee, read from the tailer's side.

    A run marked complete with its last frames still unflushed would make a
    reader stop at whatever it had. Asserting that the ``done`` frame — the last
    one, and the only one carrying the full reply — is included pins the
    flush-before-status rule from both ends.
    """
    run = await _new_run(session_factory)
    async with session_factory() as session:
        await RunRepository(session).add_events(run.id, [(1, {"type": "text_delta", "content": "hi"})])
    # Terminal status first, tail written after: exactly the ordering bug.
    async with session_factory() as session:
        await RunService(session).finish(run.id, status="completed")
    async with session_factory() as session:
        await RunRepository(session).add_events(run.id, [(2, {"type": "done", "content": "hi"})])

    replayed = await asyncio.wait_for(
        _collect(tail_run(run.id, session_factory=session_factory, broker=broker, poll_seconds=0.05)),
        timeout=5.0,
    )
    assert replayed[-1]["type"] == "done"


async def test_closing_the_reader_unsubscribes_it(session_factory, broker):
    """A reader that goes away must not leave a queue still receiving frames.

    The run is seeded with one durable frame so the reader has something to
    yield: a reader attached to a run that is still running with nothing to say
    correctly waits, and waiting forever is the behaviour under test in the
    neighbouring test, not here.
    """
    run = await _new_run(session_factory)
    assert broker.listener_count(run.id) == 0
    async with session_factory() as session:
        await RunRepository(session).add_events(run.id, [(1, {"type": "text_delta", "content": "x"})])

    reader = tail_run(run.id, session_factory=session_factory, broker=broker, poll_seconds=0.02)
    await anext(reader)
    assert broker.listener_count(run.id) == 1

    await reader.aclose()
    assert broker.listener_count(run.id) == 0


async def test_an_idle_reader_backs_off_and_uses_one_session_per_poll(session_factory, broker, monkeypatch):
    """A quiet run must not cost ~4 connection checkouts/second per open tab.

    The tailer backs off exponentially while silent (0.5 -> 2 -> 5 s in
    production) and issues both the status and event queries in one session.
    Both properties are asserted here so either regression fails the suite.

    `wait_for` is driven directly rather than by wall-clock sleeping, so the
    exact delay sequence is checked without depending on scheduler timing.
    """
    monkeypatch.setattr("backend.app.services.runs.log.MAX_POLL_SECONDS", 0.32)
    run = await _new_run(session_factory)

    sessions: list[RecordingRunSession] = []
    delays: list[float] = []

    def factory():
        session = RecordingRunSession(session_factory().store)
        sessions.append(session)
        return session

    class _StopPollingError(Exception):
        pass

    async def fake_wait_for(awaitable, timeout=None):
        awaitable.close()
        delays.append(timeout)
        if len(delays) >= 7:
            raise _StopPollingError
        raise TimeoutError

    monkeypatch.setattr(asyncio, "wait_for", fake_wait_for)

    with suppress(_StopPollingError):
        await _collect(tail_run(run.id, session_factory=factory, broker=broker, poll_seconds=0.01))

    assert delays == pytest.approx([0.05, 0.1, 0.2, 0.32, 0.32, 0.32, 0.32])
    assert len(sessions) == 7, "one initial poll plus one per idle timeout"
    assert all(len(session.statements) == 2 for session in sessions), (
        "each idle poll must read status and events in one session"
    )


async def test_the_end_of_run_sentinel_alone_stops_a_reader(session_factory, broker):
    """The sentinel is the fast path; ``status`` is the authority behind it.

    The reader has to be subscribed *before* the signal is published. Publishing
    first would send it to a queue that does not exist yet, and the reader would
    correctly wait — so the test would pass for a reason that has nothing to do
    with the sentinel.
    """
    run = await _new_run(session_factory)
    reader = tail_run(run.id, session_factory=session_factory, broker=broker, poll_seconds=30.0)
    task = asyncio.create_task(_collect(reader))
    await asyncio.sleep(0)

    broker.publish_end(run.id)
    assert await asyncio.wait_for(task, timeout=5.0) == []


async def test_a_missing_run_row_ends_the_reader_rather_than_hanging_it(session_factory, broker):
    """A stored run id referring to a deleted run gets an empty stream, so the
    client clears its storage, instead of a request that never completes."""
    collected = await asyncio.wait_for(
        _collect(tail_run(uuid4(), session_factory=session_factory, broker=broker, poll_seconds=0.02)),
        timeout=5.0,
    )
    assert collected == []


# ══ Group D — the executor ══════════════════════════════════════════════════


class FakeGraph:
    """Emits a fixed list of LangGraph event dicts."""

    def __init__(self, events: list[dict]) -> None:
        self.events = events
        self.seen: list[dict] = []

    async def astream_events(self, input, config=None, **kwargs):
        self.seen.append({"input": input, "config": config, **kwargs})
        for event in self.events:
            yield event

    async def aget_state(self, config):
        return None


def _msg(content: str):
    return SimpleNamespace(content=content)


# Transcribed from the pre-refactor endpoint
# (``git show HEAD~:backend/app/api/v1/conversations.py``, the on_tool_start /
# on_tool_end / on_chain_stream / on_custom_event branches). If the refactor
# changes what a client sees, the next assertion fails — which is the point: it
# must not change what a client sees.
GOLDEN_EVENTS = [
    {"event": "on_chain_start", "name": "bootstrap"},
    {"event": "on_chat_model_stream", "data": {"chunk": _msg("Hello")}},
    {"event": "on_chat_model_stream", "data": {"chunk": _msg(" there")}},
    {"event": "on_tool_start", "name": "search", "run_id": "r1", "data": {"input": {"q": "x"}}},
    {"event": "on_tool_end", "name": "search", "run_id": "r1", "data": {"output": "found"}},
    {"event": "on_custom_event", "name": "citation", "data": {"source": "s1"}},
    {"event": "on_custom_event", "name": "not_forwarded", "data": {"x": 1}},
    {"event": "on_chain_end", "name": "synthesizer", "data": {"output": {"messages": [_msg("Hello there")]}}},
]

CONFIG = {"configurable": {"thread_id": "t"}}

# Just the two token streams, named so the intent survives: a reply of "Hello
# there", the shape every assertion in the executor group is about. Slicing
# GOLDEN_EVENTS[:2] would have included the on_chain_start and one delta, and the
# mismatch reads as a bug in the accumulator rather than in the fixture.
TWO_DELTAS = GOLDEN_EVENTS[1:3]


async def test_the_frame_sequence_is_unchanged_by_the_refactor():
    """Every frame, in order, exactly as the old endpoint produced them.

    Two things in there are easy to get wrong in a rewrite. The ``on_chain_end``
    fallback must not re-emit the final message once tokens have already
    streamed — that bug shipped once and produced the answer three times. And an
    unrecognised custom event must not be forwarded.

    The leading ``status`` frame is deliberate and new: a node starting now
    announces itself (see ``_NODE_STATUS_LABELS``), because the synthesizer
    emits only finished text and an agent-mode run would otherwise be silent for
    close to a minute.
    """
    frames = [frame async for frame, _ in iter_graph_frames(FakeGraph(GOLDEN_EVENTS), config=CONFIG, graph_input={})]

    assert [f["type"] for f in frames] == [
        "status",  # bootstrap starting
        "text_delta",  # "Hello"
        "text_delta",  # " there"
        "tool_call",
        "tool_result",
        "citation",
        # "not_forwarded" is absent: only the six named custom events are relayed.
        # The AG-UI `TOOL_CALL_START`/`TOOL_CALL_COMPLETE` aliases are gone too:
        # nothing consumed them and the BFF dropped them, so each invocation is
        # now exactly one `tool_call` frame and one `tool_result` frame.
    ]
    assert frames[0] == {
        "type": "status",
        "stage": "bootstrap",
        "label": "Preparing the conversation",
    }
    assert frames[1] == {"type": "text_delta", "content": "Hello"}
    # Index-shifted by the status frame above; pinned by tool_call_id rather
    # than by position so a later frame insertion fails on the right assertion.
    tool_call_frame = next(f for f in frames if f["type"] == "tool_call")
    assert tool_call_frame["tool_call_id"] == "r1"
    assert tool_call_frame["tool_input"] == {"q": "x"}
    assert next(f for f in frames if f["type"] == "tool_result")["result"] == "found"
    assert next(f for f in frames if f["type"] == "citation") == {
        "type": "citation",
        "source": "s1",
    }
    assert "not_forwarded" not in [f.get("type") for f in frames]


async def test_a_node_start_announces_a_status_frame_exactly_once():
    """A node starting is the only progress signal before the first token.

    The synthesizer emits its *finished* text (guardrails run on the whole
    answer), so an agent-mode run produces no frame until the graph is done --
    measured live at 53 s of silence. These frames are what turn that silence
    into "Checking evidence" / "Writing the answer".

    A retried node must not re-announce: the client shows the latest label, and
    a duplicate would rewrite it to a stage it is no longer on. A nested
    runnable inside a node carries its own name and must emit nothing at all --
    a guessed label describes work that is not happening.
    """
    events = [
        {"event": "on_chain_start", "name": "planner", "data": {}},
        {"event": "on_chain_start", "name": "planner", "data": {}},
        {"event": "on_chain_start", "name": "RunnableSequence", "data": {}},
        {"event": "on_chain_start", "name": "synthesizer", "data": {}},
    ]
    pairs = [pair async for pair in iter_graph_frames(FakeGraph(events), config=CONFIG, graph_input={})]

    assert [frame for frame, _ in pairs] == [
        {"type": "status", "stage": "planner", "label": "Planning the answer"},
        {"type": "status", "stage": "synthesizer", "label": "Writing the answer"},
    ]
    # A status frame is never answer text: flipping this flag would make the
    # executor accumulate a label into the persisted reply.
    assert all(is_text is False for _, is_text in pairs)


async def test_every_graph_node_has_a_status_label():
    """The labels are a map, so an unnamed node fails silently.

    A node renamed or added without an entry here still runs; it just never
    announces itself, and the progress line goes quiet mid-run with nothing to
    point at. Checked against the graph itself so the two cannot drift.
    """
    from backend.app.agents.orchestrator.graph import _build_workflow
    from backend.app.services.runs.executor import _NODE_STATUS_LABELS

    registered = set(_build_workflow().nodes)
    # LangGraph's native error handlers show up as internal
    # `__error_handler__<node>` nodes. They are plumbing with no edges: the
    # executor's label lookup deliberately ignores them, so the user never sees
    # a progress line for a recovery step. Every real node still needs a label.
    real_nodes = {n for n in registered if not n.startswith("__error_handler__")}
    assert set(_NODE_STATUS_LABELS) == real_nodes


async def test_a_custom_text_delta_event_is_marked_as_text():
    """``is_text_delta`` decides whether the reply is accumulated, so getting it
    wrong loses the answer while still showing it on screen."""
    event = {"event": "on_custom_event", "name": "text_delta", "data": {"content": "typed"}}
    pairs = [pair async for pair in iter_graph_frames(FakeGraph([event]), config=CONFIG, graph_input={})]
    assert pairs == [({"type": "text_delta", "content": "typed"}, True)]


async def test_tool_output_is_truncated_before_it_reaches_the_log():
    """The log replays this frame to every reconnecting client, for as long as
    the run row exists."""
    event = {"event": "on_tool_end", "name": "t", "run_id": "r", "data": {"output": "x" * 9000}}
    frames = [frame async for frame, _ in iter_graph_frames(FakeGraph([event]), config=CONFIG, graph_input={})]
    assert frames[0]["result"] == "x" * 2000


async def test_the_non_streaming_fallback_still_emits_the_final_message():
    """When no token stream arrives (the ToT node), the answer must still appear.

    The fallback is the ToT node's only delivery path. The synthesizer's is the
    writer, and it is excluded from this fallback on purpose -- see
    test_the_writer_owner_never_delivers_its_answer_twice.
    """
    pairs = [
        pair
        async for pair in iter_graph_frames(
            FakeGraph(
                [
                    {
                        "event": "on_chain_end",
                        "name": "tree_of_thoughts",
                        "data": {"output": {"messages": [_msg("Hello there")]}},
                    }
                ]
            ),
            config=CONFIG,
            graph_input={},
        )
    ]
    assert pairs == [({"type": "text_delta", "content": "Hello there"}, True)]


async def test_a_user_message_in_a_state_delta_is_not_streamed_as_the_answer():
    """A node's state delta can carry the *user's* message, not the model's.

    ``bootstrap``'s update includes the prompt, and the fallback fires whenever
    no token stream arrived -- which is exactly the case for a run that pauses at
    the HITL interrupt before the synthesizer. Without the role guard the prompt
    was streamed and persisted as the assistant's reply (observed live: an
    approval run left an assistant message repeating the user's request).
    """
    event = {
        "event": "on_chain_end",
        "name": "bootstrap",
        "data": {"output": {"messages": [HumanMessage(content="run os.system")]}},
    }
    pairs = [pair async for pair in iter_graph_frames(FakeGraph([event]), config=CONFIG, graph_input={})]
    assert pairs == []


async def test_a_real_ai_message_in_a_state_delta_is_still_the_answer():
    """The role guard must not suppress the case the fallback exists for."""
    event = {
        "event": "on_chain_end",
        "name": "tree_of_thoughts",
        "data": {"output": {"messages": [AIMessage(content="the answer")]}},
    }
    pairs = [pair async for pair in iter_graph_frames(FakeGraph([event]), config=CONFIG, graph_input={})]
    assert pairs == [({"type": "text_delta", "content": "the answer"}, True)]


async def test_a_synthesizer_token_stream_is_not_forwarded_twice():
    """The synthesizer's raw draft must never be the delivered answer.

    It is emitted before PII redaction and the confidence hedge run, and the
    sanitised text arrives a moment later through the writer's `text_delta` drip.
    Forwarding both put the answer on the wire twice: measured live as two
    identical `text_delta` frames in one run, and a regenerated reply persisted
    as "sweep one editedsweep one edited". The provider only streams on some
    runs, which is why it looked intermittent rather than broken.
    """
    event = {
        "event": "on_chat_model_stream",
        "name": "ChatLiteLLM",
        "metadata": {"langgraph_node": "synthesizer"},
        "data": {"chunk": AIMessageChunk(content="raw unredacted draft")},
    }
    frames = [frame async for frame, _ in iter_graph_frames(FakeGraph([event]), config=CONFIG, graph_input={})]
    assert frames == []


async def test_a_token_stream_from_another_node_is_still_forwarded():
    """The suppression is scoped to the synthesizer, not to model streaming."""
    event = {
        "event": "on_chat_model_stream",
        "name": "ChatLiteLLM",
        "metadata": {"langgraph_node": "tree_of_thoughts"},
        "data": {"chunk": AIMessageChunk(content="branch")},
    }
    pairs = [pair async for pair in iter_graph_frames(FakeGraph([event]), config=CONFIG, graph_input={})]
    assert pairs == [({"type": "text_delta", "content": "branch"}, True)]


async def test_the_stream_subscribes_to_custom_events_in_string_form():
    """String, not list. `stream_mode=["custom"]` subscribes to nothing and
    looks identical to a working subscription from the call site (project guidelines), so the form itself has to be asserted."""
    graph = FakeGraph([])
    async for _ in iter_graph_frames(graph, config=CONFIG, graph_input={}):
        pass
    assert graph.seen[0]["stream_mode"] == "custom"


async def test_a_root_custom_text_delta_is_delivered_and_marks_the_reply_streamed():
    """The synthesizer's progressive pieces arrive as a root `on_chain_stream`
    whose `data["chunk"]` is the payload the writer was handed."""
    event = {
        "event": "on_chain_stream",
        "name": "LangGraph",
        "data": {"chunk": {"type": "text_delta", "content": "Hi"}},
    }
    pairs = [pair async for pair in iter_graph_frames(FakeGraph([event]), config=CONFIG, graph_input={})]
    assert pairs == [({"type": "text_delta", "content": "Hi"}, True)]


async def test_a_streamed_custom_delta_suppresses_the_full_message_fallback():
    """The drip and the `on_chain_end` fallback describe the same answer.
    Emitting both is the "answer three times" bug; the custom delta must win."""
    events = [
        {
            "event": "on_chain_stream",
            "name": "LangGraph",
            "data": {"chunk": {"type": "text_delta", "content": "Hello"}},
        },
        {
            "event": "on_chain_end",
            "name": "synthesizer",
            "data": {"output": {"messages": [_msg("Hello")]}},
        },
    ]
    frames = [frame async for frame, _ in iter_graph_frames(FakeGraph(events), config=CONFIG, graph_input={})]
    assert frames == [{"type": "text_delta", "content": "Hello"}]


async def test_the_writer_owner_never_delivers_its_answer_twice():
    """The defect this pins: one answer, two `text_delta` frames.

    The synthesizer's `on_chain_end` output carries the final `AIMessage`, and
    its writer payload arrives as a separate root `on_chain_stream`. Which of the
    two the event loop dispatches first is scheduling, not design, so the
    `messages` fallback used to fire *before* the writer chunk on some runs:
    the flag was still False, the whole answer went out, and the writer chunk
    then sent it again. Persisted as `"del onedel one"` / `"turn twoturn two"`;
    reproduced in 2 of 8 parallel runs and 0 of 26 serial ones, which is exactly
    why it read as a flaky client bug for a week.

    Both orders are asserted because the racy one is the whole point: a fix that
    only holds when the writer wins would leave the bug in place.
    """
    writer_chunk = {
        "event": "on_chain_stream",
        "name": "LangGraph",
        "data": {"chunk": {"type": "text_delta", "content": "del one"}},
    }
    synthesizer_end = {
        "event": "on_chain_end",
        "name": "synthesizer",
        "data": {"output": {"messages": [_msg("del one")]}},
    }

    for label, events in (
        ("writer first", [writer_chunk, synthesizer_end]),
        ("on_chain_end first", [synthesizer_end, writer_chunk]),
    ):
        frames = [frame async for frame, _ in iter_graph_frames(FakeGraph(events), config=CONFIG, graph_input={})]
        assert frames == [{"type": "text_delta", "content": "del one"}], (
            f"{label}: expected one delivery of the answer, got {frames!r}"
        )


async def test_a_non_text_custom_frame_does_not_suppress_the_answer():
    """`is_text_delta` decides whether the reply is accumulated, so a status
    frame must be relayed without being mistaken for the answer and without
    telling the executor the answer already arrived."""
    events = [
        {
            "event": "on_chain_stream",
            "name": "LangGraph",
            "data": {"chunk": {"type": "thinking", "content": "composing"}},
        },
        # A node that does not write through the stream: the `messages`
        # fallback is *its* delivery path (the synthesizer's is the writer, and
        # it is deliberately excluded -- see
        # test_the_writer_owner_never_delivers_its_answer_twice).
        {
            "event": "on_chain_end",
            "name": "tree_of_thoughts",
            "data": {"output": {"messages": [_msg("Hello there")]}},
        },
    ]
    pairs = [pair async for pair in iter_graph_frames(FakeGraph(events), config=CONFIG, graph_input={})]
    assert pairs == [
        ({"type": "thinking", "content": "composing"}, False),
        ({"type": "text_delta", "content": "Hello there"}, True),
    ]


@pytest.fixture
def executor_env(monkeypatch, session_factory):
    """Replace the executor's collaborators with recorders.

    These are the *caller's* dependencies, so substituting them is the right kind
    of fake; the persistence path is asserted through the calls they receive
    rather than through a mocked repository (project guidelines).
    """
    recorded: dict = {"messages": [], "usage": [], "costs": []}

    class _ConvSvc:
        def __init__(self, session):
            pass

        async def add_message(self, **kw):
            recorded["messages"].append(kw)
            return SimpleNamespace(id=uuid4())

    class _UsageSvc:
        def __init__(self, session):
            pass

        @property
        def _repo(self):
            return self

        async def log_usage(self, payload, *, commit: bool = True):
            recorded["usage"].append(payload)

    class _CostTracking:
        def calculate_cost(self, model, prompt_tokens, completion_tokens):
            return 0.0

        async def record_cost_log(self, **kw):
            recorded["costs"].append(kw)

    class _Quality:
        def evaluate_response_quality(self, *args):
            return {"score": 1.0}

    class _Tokens:
        @staticmethod
        def count_tokens(text, model):
            return 1

    @asynccontextmanager
    async def _span(name, attrs):
        yield

    monkeypatch.setattr(run_executor, "ConversationService", _ConvSvc)
    monkeypatch.setattr(run_executor, "UsageService", _UsageSvc)
    monkeypatch.setattr(run_executor, "cost_tracking_service", _CostTracking())
    monkeypatch.setattr(run_executor, "quality_service", _Quality())
    monkeypatch.setattr(run_executor, "ai_client", _Tokens)
    monkeypatch.setattr(run_executor, "trace_span", _span)
    return recorded


async def _run_executor(session_factory, broker, *, run, graph, user_messages=None, **kw):
    await execute_run(
        run_id=run.id,
        graph=graph,
        config=CONFIG,
        graph_input={},
        conversation_id=run.conversation_id,
        user_id=run.user_id,
        mode="normal",
        user_messages=user_messages or [],
        session_factory=session_factory,
        broker=broker,
        **kw,
    )


async def test_the_run_completes_and_persists_the_reply_with_nobody_attached(session_factory, executor_env, broker):
    """The point of the whole change, as a test.

    Nothing is subscribed to this run — the closest a unit test gets to a browser
    that closed the tab. The reply must still be written, because that is exactly
    what the old design lost whenever a client disconnected.
    """
    run = await _new_run(session_factory)
    await _run_executor(session_factory, broker, run=run, graph=FakeGraph(TWO_DELTAS))

    assert [m["content"] for m in executor_env["messages"]] == ["Hello there"]
    assert broker.listener_count(run.id) == 0


async def test_a_finished_run_is_terminal_only_after_every_frame_is_durable(session_factory, executor_env, broker):
    """The ordering that stops a reconnect ending mid-answer.

    A reader decides the run is over from ``status``. If the status flipped
    before the final batch was committed, it would stop reading while the tail of
    the answer was still buffered — and the client would be short precisely the
    frames that had not been committed.
    """
    run = await _new_run(session_factory)
    await _run_executor(session_factory, broker, run=run, graph=FakeGraph(TWO_DELTAS))

    async with session_factory() as session:
        finished = await RunService(session).get_for_user(run.id, run.user_id)
        events = await RunService(session).events_after(run.id, 0)

    assert finished.status == "completed"
    # Two text deltas plus the terminal `done`: nothing emitted is left behind.
    assert [e.payload["type"] for e in events] == ["text_delta", "text_delta", "done"]
    assert events[-1].payload["content"] == "Hello there"
    assert finished.event_count == len(events)
    assert finished.message_id is not None


async def test_a_graph_failure_becomes_an_error_frame_and_a_failed_run(session_factory, executor_env, broker):
    class Exploding:
        async def astream_events(self, **kw):
            yield {"event": "on_chat_model_stream", "data": {"chunk": _msg("partial")}}
            raise RuntimeError("retrieval exploded")

        async def aget_state(self, config):
            return None

    run = await _new_run(session_factory)
    await _run_executor(session_factory, broker, run=run, graph=Exploding())

    async with session_factory() as session:
        finished = await RunService(session).get_for_user(run.id, run.user_id)
        events = await RunService(session).events_after(run.id, 0)

    assert finished.status == "failed"
    assert finished.error == "retrieval exploded"
    assert any(e.payload["type"] == "error" for e in events)
    # A failed run still persists what it produced: the partial answer the user
    # already had on screen must not be thrown away by a later failure.
    assert [m["content"] for m in executor_env["messages"]] == ["partial"]


async def test_an_empty_answer_fails_loudly_instead_of_completing_silently(session_factory, executor_env, broker):
    """An answerless run is a failure the client can see, not a quiet success.

    This asserted ``status == "completed"`` before, and that contract was the
    defect: a run whose model produced nothing emitted ``done`` with empty
    content and persisted no row, so the turn ended with no answer, no error and
    nothing to retry. It is exactly what a live vision turn did — the user turn
    landed, the assistant side stayed silent.

    Three assertions, one per way the old behaviour hid the failure: no done
    frame (it would read as a finished answer), an error frame on the log, and a
    terminal ``failed`` status.
    """
    run = await _new_run(session_factory)
    await _run_executor(session_factory, broker, run=run, graph=FakeGraph([]))

    async with session_factory() as session:
        finished = await RunService(session).get_for_user(run.id, run.user_id)
        events = await RunService(session).events_after(run.id, 0)

    assert finished.status == "failed"
    assert finished.error == "empty answer"
    assert executor_env["messages"] == []
    types = [e.payload.get("type") for e in events]
    assert "error" in types, types
    assert "done" not in types, types


async def test_execute_run_binds_the_users_byok_key_for_the_graph(monkeypatch, store, executor_env, broker):
    """A stored BYOK key is in context for the whole run, and gone after.

    The binding lives in the executor, not the request, because the run outlives
    the response: a key bound in the request would be reset before the graph
    (which a background task runs) ever made a model call. The second assertion
    is the other half -- a key left bound is used for the *next* run served by
    this task, a credential leak rather than merely a stale value.
    """
    from backend.app.core.security import encrypt_api_key
    from backend.app.domain.user.models import APIKey as _APIKey
    from backend.app.services.llm.byok import byok_keys

    user_id = uuid4()
    key_row = _APIKey(
        user_id=user_id,
        provider="groq",
        encrypted_key=encrypt_api_key("gsk-user-secret"),
        key_preview="cret",
    )

    class _ByokSession(FakeRunSession):
        """FakeRunSession that also answers the APIKey select the loader issues."""

        async def exec(self, statement, *a, **k):
            try:
                entity = statement.column_descriptions[0].get("entity")
            except Exception:
                entity = None
            if entity is _APIKey:
                return FakeResult([key_row])
            return await super().exec(statement, *a, **k)

    def session_factory():
        return _ByokSession(store)

    seen: list[dict] = []

    async def fake_iter(graph, *, config, graph_input):
        seen.append(byok_keys())
        if False:  # pragma: no cover - makes this an async generator
            yield {}

    monkeypatch.setattr(run_executor, "iter_graph_frames", fake_iter)

    run = await _new_run(session_factory, user_id=user_id)
    await _run_executor(session_factory, broker, run=run, graph=FakeGraph([]))

    assert seen == [{"groq": "gsk-user-secret"}]
    assert byok_keys() == {}


async def test_the_slot_is_released_even_when_the_graph_fails(session_factory, executor_env, broker):
    """The per-thread slot is what serialises runs on a thread; leaking it wedges
    the conversation permanently, so it is released on every exit path."""
    released: list[int] = []

    class Exploding:
        async def astream_events(self, **kw):
            raise RuntimeError("nope")
            yield  # pragma: no cover - unreachable, makes this an async generator

        async def aget_state(self, config):
            return None

    async def _release() -> None:
        released.append(1)

    run = await _new_run(session_factory)
    await _run_executor(session_factory, broker, run=run, graph=Exploding(), on_finish=_release)

    assert released == [1]


async def test_the_done_frame_carries_the_thread_and_the_latency(session_factory, executor_env, broker):
    """The terminal frame is what the BFF and the client both key off."""
    run = await _new_run(session_factory)
    await _run_executor(session_factory, broker, run=run, graph=FakeGraph(TWO_DELTAS))

    async with session_factory() as session:
        events = await RunService(session).events_after(run.id, 0)

    done = events[-1].payload
    assert done["type"] == "done"
    assert done["thread_id"] == "t"
    assert done["latency_ms"] >= 0


def test_the_encoder_matches_the_wire_format():
    """Replay and live share one encoder, so they cannot drift apart."""
    assert run_executor.encode_frame({"type": "done", "content": "x"}) == ('data: {"type": "done", "content": "x"}\n\n')


async def test_an_unreadable_finished_state_does_not_lose_the_answer(session_factory, executor_env, broker):
    """``aget_state`` failing must not swallow a complete reply.

    The pre-refactor code let that read raise into the stream's own handler, which
    emitted an error frame and no ``done`` — so a perfectly good answer was
    reported to the user as a failure.
    """

    class StateUnreadable(FakeGraph):
        async def aget_state(self, config):
            raise RuntimeError("checkpointer unavailable")

    run = await _new_run(session_factory)
    await _run_executor(session_factory, broker, run=run, graph=StateUnreadable(TWO_DELTAS))

    async with session_factory() as session:
        finished = await RunService(session).get_for_user(run.id, run.user_id)
        events = await RunService(session).events_after(run.id, 0)

    assert finished.status == "completed"
    assert events[-1].payload["type"] == "done"


# The finished-state values that produce all three post-run frames at once. Every
# field is load-bearing and asserted below: a fixture that produced only `quality`
# would let the other two frames be lost without anything going red, which is
# exactly what happened here once (see the three tests below).
POST_RUN_VALUES = {
    "critique": {"verdict": "weak", "notes": "unsupported"},
    "revision_count": 2,
    "evidence_score": 0.42,
    "evidence_gate_passed": False,
    "artifact_id": "11111111-2222-3333-4444-555555555555",
    "artifact_title": "Deployment runbook",
    "artifact_version": 3,
    "artifact_created": False,
}


class StateWithResults(FakeGraph):
    """A graph whose finished checkpoint has a critique and an artifact.

    Every other executor test leaves ``aget_state`` returning ``None``, which is
    why the post-run frames were never exercised through the executor at all.
    """

    async def aget_state(self, config):
        return SimpleNamespace(
            values=POST_RUN_VALUES,
            next=(),
            tasks=[],
            created_at="2026-10-04T00:00:00Z",
        )


async def _post_run_frames_on_the_wire(session_factory, broker):
    """Run the executor over ``StateWithResults`` and return (run, logged frames)."""
    run = await _new_run(session_factory)
    await _run_executor(session_factory, broker, run=run, graph=StateWithResults(TWO_DELTAS))
    async with session_factory() as session:
        events = await RunService(session).events_after(run.id, 0)
    return run, events


async def test_every_persisted_frame_is_an_object_and_not_a_pre_rendered_string(session_factory, executor_env, broker):
    """The regression: the run log stores frames, so it must store objects.

    ``finished_run_events`` returns ready-to-yield SSE *strings*
    (``data: {...}\\n\\n``) because for its original caller -- a generator writing
    straight to the HTTP response -- that was exactly right. Splicing those
    strings into the list of frames the executor persists makes the run log hold a
    JSON string per frame, and ``encode_frame`` then serialises it a second time:

        data: "data: {\\"type\\": \\"quality\\"}\\n\\n"

    The client parses that, finds no ``type``, and drops the frame. So the
    critique, the quality score and the notification that a document was saved all
    disappear, with no error anywhere. It shipped green because
    ``test_batch_d3_run_events.py`` tests the pure function,
    ``test_batch_d3_artifact.py`` is a source-grep for the call, and every
    executor fixture left ``aget_state`` returning ``None`` so the frames were
    never built. Four layers, each green, and the user's artifact notification
    gone.
    """
    _, events = await _post_run_frames_on_the_wire(session_factory, broker)

    assert events, "the run persisted no frames at all; the fixture is wrong"
    for event in events:
        assert isinstance(event.payload, dict), (
            f"frame {event.seq} is a {type(event.payload).__name__}, not an object: {event.payload!r}"
        )
        assert isinstance(event.payload.get("type"), str)


async def test_all_three_post_run_frames_survive_into_the_log(session_factory, executor_env, broker):
    """Each of critique, quality and artifact must be *present*, not merely typed.

    A separate assertion from the one above on purpose: that one says "no frame is
    a string", which a log containing only ``text_delta`` and ``done`` also
    satisfies. This is the half that fails if the post-run frames are dropped,
    skipped, or emitted only when a field happens to be set.
    """
    _, events = await _post_run_frames_on_the_wire(session_factory, broker)
    by_type = {e.payload["type"]: e.payload for e in events}

    # Asserted against the fixture rather than a literal, so adding a field to
    # POST_RUN_VALUES cannot silently make this test pass on an empty frame.
    assert POST_RUN_VALUES["critique"]
    assert POST_RUN_VALUES["artifact_id"]

    assert by_type["critique"] == {
        "type": "critique",
        "critique": POST_RUN_VALUES["critique"],
        "revision_count": POST_RUN_VALUES["revision_count"],
    }
    assert by_type["quality"] == {
        "type": "quality",
        "evidence_score": POST_RUN_VALUES["evidence_score"],
        "evidence_gate_passed": POST_RUN_VALUES["evidence_gate_passed"],
    }
    assert by_type["artifact"] == {
        "type": "artifact",
        "artifact_id": POST_RUN_VALUES["artifact_id"],
        "title": POST_RUN_VALUES["artifact_title"],
        "version": POST_RUN_VALUES["artifact_version"],
        "created": False,
    }
    # The contract that puts artifact last: the client must have the final text
    # before it is asked to open a canvas over it, and the done frame last of all.
    order = [e.payload["type"] for e in events]
    assert order.index("artifact") > order.index("quality")
    assert order.index("quality") < order.index("done")


# A finished checkpoint that names the provider model that answered, alongside
# the post-run values above.
ANSWER_MODEL_VALUES = {**POST_RUN_VALUES, "answer_model": "groq/openai/gpt-oss-120b"}


class StateWithAnswerModel(FakeGraph):
    """A graph whose finished checkpoint reports which model actually answered."""

    async def aget_state(self, config):
        return SimpleNamespace(
            values=ANSWER_MODEL_VALUES,
            next=(),
            tasks=[],
            created_at="2026-10-04T00:00:00Z",
        )


async def test_a_model_info_frame_reports_the_model_that_answered(session_factory, executor_env, broker):
    """The transcript's model label comes from this frame and nowhere else.

    ``run_executor._post_run_frames`` reads ``answer_model`` off the finished
    checkpoint and appends a ``model_info`` payload. Without it the UI has only
    the group the user picked, so a provider fallback (the case where the label
    matters most) is invisible. The synthesizer writes ``answer_model``; this
    pins that the executor surfaces it.
    """
    run = await _new_run(session_factory)
    await _run_executor(session_factory, broker, run=run, graph=StateWithAnswerModel(TWO_DELTAS))

    async with session_factory() as session:
        events = await RunService(session).events_after(run.id, 0)

    by_type = {e.payload["type"]: e.payload for e in events}
    assert "model_info" in by_type, [e.payload.get("type") for e in events]
    assert by_type["model_info"] == {
        "type": "model_info",
        "model": ANSWER_MODEL_VALUES["answer_model"],
    }
    # Emitted before the terminal frame, so a client that stops reading at `done`
    # still has the label.
    assert [e.payload["type"] for e in events][-1] == "done"


async def test_no_model_info_frame_when_the_checkpoint_names_no_model(session_factory, executor_env, broker):
    """The frame is emitted only when there is a model to report.

    ``POST_RUN_VALUES`` carries no ``answer_model`` -- a run whose state is
    unreadable, or one that never reached the synthesizer, must not invent a
    label. (The positive test above would still pass if the frame were emitted
    unconditionally; this is the half that fails then.)
    """
    assert "answer_model" not in POST_RUN_VALUES

    _, events = await _post_run_frames_on_the_wire(session_factory, broker)

    assert "model_info" not in {e.payload["type"] for e in events}


class StateInterrupted(FakeGraph):
    """A graph parked on a HITL interrupt.

    LangGraph keeps the pending interrupt on ``snapshot.tasks[].interrupts`` --
    *not* on a ``__interrupt__`` values key -- and ``_post_run_frames`` is the
    only place that reads it. Every other executor fixture left ``aget_state``
    returning ``None``, so the ``hitl_request`` frame, which is the single thing
    that makes an approval card appear at all, was never built in a test.
    """

    async def aget_state(self, config):
        interrupt = SimpleNamespace(
            value={
                "tool_name": "execute_python",
                "arguments": {"code": "import os; os.system('ls')"},
                "reason": "runs a shell command",
            }
        )
        return SimpleNamespace(
            values={},
            next=("approval",),
            tasks=[SimpleNamespace(interrupts=[interrupt])],
            created_at="2026-10-13T00:00:00Z",
        )


async def test_an_interrupted_run_persists_a_hitl_request_frame(session_factory, executor_env, broker):
    """The approval card exists only if this frame reaches the log.

    The BFF translates ``hitl_request`` into an annotation and the hook turns
    that into ``pendingHITL``; if the frame is missing the run finishes
    "completed" with the flagged tool silently unexecuted and nothing to click.
    This is the seam that had no test: ``test_hitl_approval.py`` covers the
    graph-level interrupt, and the frontend covers rendering, but nothing asked
    whether the *executor* surfaces the parked interrupt.
    """
    run = await _new_run(session_factory)
    await _run_executor(session_factory, broker, run=run, graph=StateInterrupted([]))

    async with session_factory() as session:
        events = await RunService(session).events_after(run.id, 0)

    by_type = {e.payload["type"]: e.payload for e in events}
    assert "hitl_request" in by_type, [e.payload.get("type") for e in events]
    frame = by_type["hitl_request"]
    assert frame["thread_id"] == "t"
    assert frame["tool_name"] == "execute_python"
    assert frame["arguments"] == {"code": "import os; os.system('ls')"}
    assert frame["reason"] == "runs a shell command"
    # The parked node's name travels so the BFF can build a readable request.
    assert frame["state"]["next"] == ["approval"]
    # Emitted before the terminal frame, so a client that stops reading at `done`
    # still has the card.
    assert [e.payload["type"] for e in events][-1] == "done"


async def test_a_replayed_post_run_frame_is_byte_identical_to_the_old_wire_format(
    session_factory, executor_env, broker
):
    """The refactor changed *who writes the log*, not *what a client sees*.

    ``finished_run_events`` is used as the oracle precisely because it is the
    pre-refactor wire format, unchanged by this work -- so this compares the new
    path against the old definition rather than against a hand-copied string that
    would drift with it.
    """
    from backend.app.services.runs.events import finished_run_events

    _, events = await _post_run_frames_on_the_wire(session_factory, broker)
    produced = [run_executor.encode_frame(e.payload) for e in events]
    old_wire = finished_run_events(POST_RUN_VALUES)

    for frame in old_wire:
        assert frame in produced, f"the old wire format produced a frame the run log cannot reproduce: {frame!r}"

    # And the two-frame shape the client would parse. Every line is checked the
    # way the BFF translator reads it: strip "data: ", JSON.parse, read .type.
    parsed = []
    for line in produced:
        assert line.startswith("data: ")
        assert line.endswith("\n\n")
        payload = json.loads(line[len("data: ") : -2])
        assert isinstance(payload, dict), f"not an object: {payload!r}"
        parsed.append(payload["type"])

    for expected in ("critique", "quality", "artifact"):
        assert expected in parsed, f"{expected} does not survive to the wire"


# ══ Group E — the HTTP surface ══════════════════════════════════════════════


def test_parse_last_event_id_falls_back_to_replaying_everything():
    """Unparseable input replays from the start.

    Duplicated frames are recoverable — the client already has them — whereas
    resuming from a wrong offset silently skips part of the answer.
    """
    from backend.app.api.v1.conversations import parse_last_event_id

    assert parse_last_event_id(None) == 0
    assert parse_last_event_id("") == 0
    assert parse_last_event_id("42") == 42
    assert parse_last_event_id("  7 ") == 7
    assert parse_last_event_id("not-a-number") == 0
    assert parse_last_event_id("-3") == 0, "a negative cursor must not read backwards"


def test_the_bff_forwards_the_same_run_id_header_name_the_backend_sets():
    """The header is one value across two repos, and nothing type-checks it.

    A rename on either side leaves a client that can never rejoin, with no failing
    test and no error anywhere — the same failure mode as an untranslated SSE
    frame. This is the test that makes the rename a red build.
    """
    from backend.app.api.v1.conversations import RUN_ID_HEADER

    bff = (REPO_ROOT / "frontend" / "src" / "app" / "api" / "chat" / "route.ts").read_text(encoding="utf-8")
    assert RUN_ID_HEADER == "X-Nexus-Run-Id"
    assert RUN_ID_HEADER.lower() in bff.lower(), f"{RUN_ID_HEADER} is set by the backend but not forwarded by the BFF"


async def test_another_users_run_is_a_404(session_factory, monkeypatch):
    """The IDOR guard, end to end."""
    import backend.app.api.v1.conversations as conv_mod
    from backend.app.api.deps import get_current_user
    from backend.app.main import app
    from httpx import ASGITransport, AsyncClient

    victim = await _new_run(session_factory)
    intruder = SimpleNamespace(id=uuid4())

    async def _override():
        return intruder

    monkeypatch.setattr(conv_mod, "async_session_factory", session_factory)
    app.dependency_overrides[get_current_user] = _override
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get(f"/api/v1/conversations/{victim.conversation_id}/runs/{victim.id}/stream")
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert resp.status_code == 404
    assert "Run not found" in resp.text


async def test_a_run_cannot_be_rejoined_through_the_wrong_conversation(session_factory, monkeypatch):
    """The path's conversation is checked too, not just ownership.

    Without it, a caller who owns conversation A could read the answer of a run
    they own on conversation B by quoting A's id in the path.
    """
    import backend.app.api.v1.conversations as conv_mod
    from backend.app.api.deps import get_current_user
    from backend.app.main import app
    from httpx import ASGITransport, AsyncClient

    me = uuid4()
    other_conversation = uuid4()
    run = await _new_run(session_factory, user_id=me, conversation_id=other_conversation)

    async def _override():
        return SimpleNamespace(id=me)

    monkeypatch.setattr(conv_mod, "async_session_factory", session_factory)
    app.dependency_overrides[get_current_user] = _override
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get(f"/api/v1/conversations/{uuid4()}/runs/{run.id}/stream")
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert resp.status_code == 404


async def test_a_replay_is_byte_identical_to_a_live_stream(session_factory, monkeypatch):
    """One encoder, one log, one order — so a client needs no second code path
    for the reconnect case.

    This is the whole justification for reading both out of one place: if the
    formats could differ, every reconnect would be a chance to hit the truncated
    answer again.
    """
    import backend.app.api.v1.conversations as conv_mod

    run = await _new_run(session_factory)
    frames = [
        {"type": "text_delta", "content": "a"},
        {"type": "done", "content": "a"},
    ]
    async with session_factory() as session:
        await RunRepository(session).add_events(run.id, [(i + 1, f) for i, f in enumerate(frames)])
        await RunService(session).finish(run.id, status="completed")

    monkeypatch.setattr(conv_mod, "async_session_factory", session_factory)

    lines = [line async for line in conv_mod.frame_stream(run.id, after_seq=0)]

    assert lines[-1] == "data: [DONE]\n\n"
    assert [json.loads(line[len("data: ") :]) for line in lines[:-1]] == frames


async def test_the_stream_reader_turns_an_internal_failure_into_one_error_frame(session_factory, monkeypatch):
    """A broken read must end the response, not hang the browser forever.

    And it must not fabricate a terminal ``done``: the client is told the stream
    broke, and the run's own status stays authoritative.
    """
    import backend.app.api.v1.conversations as conv_mod

    run = await _new_run(session_factory)

    def _exploding():
        raise RuntimeError("database is on fire")

    monkeypatch.setattr(conv_mod, "async_session_factory", _exploding)

    lines = [line async for line in conv_mod.frame_stream(run.id, after_seq=0)]

    assert lines[-1] == "data: [DONE]\n\n"
    assert json.loads(lines[0][len("data: ") :])["type"] == "error"


# ══ Group F — the migration matches the models ══════════════════════════════


def test_the_model_indexes_use_the_names_alembic_would_generate():
    """Autogenerate compares names, not intentions.

    ``index=True`` makes SQLModel name the index ``ix_<table>_<col>``. A migration
    that builds ``idx_<table>_<col>`` therefore reports a phantom diff on every
    future autogenerate, which is how real drift gets buried.
    """
    names = {index.name for index in RunEvent.__table__.indexes}
    assert "ix_run_events_run_id" in names
    assert "ix_run_events_seq" in names

    run_names = {index.name for index in AgentRun.__table__.indexes}
    assert {"ix_agent_runs_conversation_id", "ix_agent_runs_user_id", "ix_agent_runs_status"} <= run_names


def test_the_sequence_constraint_is_named_so_autogenerate_can_compare_it():
    """SQLAlchemy needs the name to match a constraint; an unnamed one is
    invisible to autogenerate and reads as drift forever."""
    unique = {
        constraint.name
        for constraint in RunEvent.__table__.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert unique == {"uq_run_events_run_id_seq"}


def test_the_columns_the_tailer_depends_on_exist():
    """Deleting any of these is a runtime AttributeError in production otherwise."""
    assert {"status", "conversation_id", "user_id", "message_id"} <= set(AgentRun.__table__.columns.keys())
    assert {"run_id", "seq", "payload"} <= set(RunEvent.__table__.columns.keys())


def test_there_is_no_second_column_copying_the_payload_type():
    """``payload["type"]`` is the type.

    A parallel ``event_type`` column would be a second source of truth for the
    same value — the trap §9.18 documents about ``RAG_ANSWER_COVERAGE_DROP_BELOW``.
    Nothing needs to query by type here: replay is by ``seq`` and termination is
    ``AgentRun.status``.
    """
    assert "event_type" not in RunEvent.__table__.columns


def test_the_revision_extends_the_previous_head():
    """The graph must stay linear or ``upgrade head`` refuses to run at all —
    which is exactly how two independently-written revisions once left this
    repository with two heads and a dead first-boot command."""
    import ast

    path = next(Path("migrations/versions").glob("c2a1b2c3d4e5_*.py"))
    tree = ast.parse(path.read_text(encoding="utf-8"))
    values = {
        node.target.id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id in ("revision", "down_revision")
    }
    assert values["revision"] == "c2a1b2c3d4e5"
    assert values["down_revision"] == "b1c2d3e4f5a6"


def test_the_migration_emits_the_same_table_and_index_names_it_declares():
    """The revision's SQL is checked against the models without a database.

    ``alembic upgrade --sql`` is the offline path: it renders the DDL without
    opening a connection, which is the only way to check a migration here without
    running it against a real database.
    """
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateTable

    dialect = postgresql.dialect()
    revision_sql = next(Path("migrations/versions").glob("c2a1b2c3d4e5_*.py")).read_text(encoding="utf-8")

    for model in (AgentRun, RunEvent):
        table = model.__table__
        compiled = str(CreateTable(table).compile(dialect=dialect))
        assert f"CREATE TABLE {table.name}" in compiled or f"CREATE TABLE IF NOT EXISTS {table.name}" in compiled
        assert table.name in revision_sql
        for index in table.indexes:
            assert index.name in revision_sql, f"{index.name} missing from the revision"
