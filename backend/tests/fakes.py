"""
Shared in-memory fakes for unit tests (no database, no network).

A single ``FakeSession`` understands the small subset of sqlmodel/sqlalchemy
queries the services under test issue — ``select(...).where(...)`` with
equality / ``in_`` / ``ilike`` / and/or composition, ``add``, ``delete``,
``get`` — plus explicit per-entity select hooks for the joined queries that
are not practical to decompile (e.g. ``select(Organization, Role).join(...)``).
This mirrors the existing repo style (``test_elicitation.py``'s FakeRepo).
"""
import operator as _pyop
from datetime import UTC, datetime
from typing import Any

# Imported for the isinstance check in FakeRunSession.add, which decides which
# table a row belongs to. Test-module scope only; nothing in the app imports this.
from backend.app.domain.run.models import AgentRun
from sqlalchemy.orm.attributes import InstrumentedAttribute
from sqlalchemy.sql import operators as _saop
from sqlalchemy.sql.dml import Delete, Update
from sqlalchemy.sql.elements import BinaryExpression, BindParameter, BooleanClauseList
from sqlalchemy.sql.selectable import ScalarSelect, Select


class FakeResult:
    def __init__(self, rows: list[Any] | None):
        self._rows = rows or []

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return list(self._rows)

    def one(self):
        return self._rows[0] if self._rows else None


def _select_entity(statement) -> Any | None:
    """Best-effort primary entity detection for a sqlmodel Select."""
    try:
        desc = statement.column_descriptions[0]
        return desc.get("entity") or desc.get("type")
    except Exception:
        return None


def _left_key(left) -> str | None:
    """Column name behind either an InstrumentedAttribute or AnnotatedColumn."""
    return getattr(left, "key", None)


def _unwrap(value):
    """SQLAlchemy 2 binds literals into BindParameters — yield the raw value."""
    return value.value if isinstance(value, BindParameter) else value


def _clause_attrs_present(clause, row) -> bool:
    """True when every column referenced by a clause exists on the row."""
    if isinstance(clause, BinaryExpression):
        key = _left_key(clause.left)
        if key is not None:
            return hasattr(row, key)
        return True
    if isinstance(clause, BooleanClauseList):
        return all(_clause_attrs_present(c, row) for c in clause.get_children())
    return True


def _resolve_scalar_subquery(select_stmt, rows_by_entity) -> list[Any] | None:
    """Best-effort resolution of a single-column Select against seeded rows.

    Services filter with ``col.in_(select(...))``. SQLAlchemy leaves that as a
    nested Select rather than a list, so without resolving it the fake treated
    every row as matching -- and a delete built that way looked like it dropped
    everything. That is exactly how it hid the co-member erasure in
    ``account_service.delete_account``. Resolving the simple single-column case
    (declarative where clauses over seeded rows) makes those filters real.
    """
    if rows_by_entity is None:
        return None
    entity = _select_entity(select_stmt)
    if entity is None:
        return None
    try:
        column = select_stmt.column_descriptions[0].get("name")
    except Exception:
        return None
    if column is None:
        return None
    rows = list(rows_by_entity.get(entity, []))
    for c in getattr(select_stmt, "_where_criteria", []):
        rows = [r for r in rows if _eval_clause(c, r, rows_by_entity)]
    return [getattr(r, column) for r in rows]


def _eval_clause(clause, row, rows_by_entity=None) -> bool:
    """Evaluate a where-clause subtree against a model row."""
    if clause is None or clause is True:
        return True
    if isinstance(clause, BinaryExpression):
        left, raw_right = clause.left, clause.right
        op = getattr(clause, "operator", None)
        key = _left_key(left)
        if key is not None:
            if not hasattr(row, key):
                # Joined-column filter (e.g. member.user_id on an Organization
                # row): cannot evaluate against this row — defer to the caller's
                # select hook. We answer True so no row is wrongly excluded;
                # tests that need real join semantics register a hook.
                return True
            val = getattr(row, key)
            right = _unwrap(raw_right)
            if op in (_pyop.eq, _pyop.is_):
                return val == right
            if op in (_pyop.ne, _pyop.is_not):
                return val != right
            if op in (_pyop.lt, _pyop.le, _pyop.gt, _pyop.ge):
                try:
                    return bool(op(val, right))
                except Exception:
                    return True
            if op is _saop.in_op:
                if isinstance(right, (list, tuple, set)):
                    return val in right
                # ``col.in_(select(...))`` binds a ScalarSelect wrapping the
                # Select; handle both so the filter is actually evaluated.
                subquery = None
                if isinstance(right, ScalarSelect):
                    subquery = right.element
                elif isinstance(right, Select):
                    subquery = right
                if subquery is not None:
                    resolved = _resolve_scalar_subquery(subquery, rows_by_entity)
                    if resolved is not None:
                        return val in resolved
                return True  # in_(subquery): cannot evaluate — defer
            if op in (_pyop.contains, _saop.contains_op):
                if isinstance(right, (list, tuple, set)):
                    return val in right
                return True
            if isinstance(right, str):  # ilike / like patterns
                return right.strip("%").lower() in str(val).lower()
            if op in (_pyop.and_, _pyop.or_):  # pragma: no cover
                return bool(op(_eval_clause(left, row, rows_by_entity), _eval_clause(right, row, rows_by_entity)))
            return True  # operators we don't model: do not exclude
        return True
    if isinstance(clause, BooleanClauseList):
        op = getattr(clause, "operator", None)
        children = list(getattr(clause, "get_children", lambda: [])())
        results = [_eval_clause(c, row, rows_by_entity) for c in children]
        if op is _pyop.or_:
            return any(results)
        return all(results)
    return True


class FakeSession:
    """In-memory stand-in for sqlmodel AsyncSession used by the services."""

    def __init__(self) -> None:
        self.rows: dict[type, list[Any]] = {}
        self.gets: dict[tuple[type, Any], Any] = {}
        self.added: list[Any] = []
        self.deleted: list[Any] = []
        self.delete_statements: list[Any] = []
        self.update_statements: list[Any] = []
        self.select_hooks: dict[type, Any] = {}
        self.commits = 0

    # ── seeding ──────────────────────────────────────────────────────────────
    def seed(self, entity: type, rows: list[Any]) -> None:
        self.rows.setdefault(entity, []).extend(rows)
        for r in rows:
            if getattr(r, "id", None) is not None:
                self.gets[(entity, r.id)] = r

    def add_hook(self, entity: type, fn) -> None:
        """Register a filter applied after the declarative where pass."""
        self.select_hooks[entity] = fn

    # ── session API ──────────────────────────────────────────────────────────
    async def get(self, entity: type, ident: Any):
        return self.gets.get((entity, ident))

    async def exec(self, statement, *args, **kwargs):
        if isinstance(statement, Update):
            # Mirrors the DELETE branch: only the statement's own table is
            # touched, and only rows matching its criteria. Without this, an
            # UPDATE fell through to the SELECT path and raised on
            # `column_descriptions`, which hid the service behaviour under test.
            self.update_statements.append(statement)
            try:
                target_name = statement.table.name
            except Exception:
                target_name = None
            criteria = list(getattr(statement, "_where_criteria", ()))
            # Values arrive as BindParameters, not literals, so a
            # `.values(org_id=None)` would otherwise store the parameter object.
            values = {
                getattr(col, "key", None) or getattr(col, "name", None): (
                    val.value if isinstance(val, BindParameter) else val
                )
                for col, val in dict(getattr(statement, "_values", {})).items()
            }
            if target_name is not None:
                for entity, rows in list(self.rows.items()):
                    if getattr(entity, "__tablename__", None) != target_name:
                        continue
                    for row in rows:
                        if all(_eval_clause(c, row, self.rows) for c in criteria):
                            for key, val in values.items():
                                if key:
                                    setattr(row, key, val)
            return FakeResult([])
        if isinstance(statement, Delete):
            self.delete_statements.append(statement)
            try:
                target_name = statement.table.name
            except Exception:
                target_name = None
            try:
                criteria = list(statement._where_criteria)
            except Exception:
                criteria = []
            if target_name is not None and criteria:
                for entity, rows in list(self.rows.items()):
                    # A DELETE only ever touches its own table. Applying the
                    # criteria to every entity by column name let an earlier
                    # `delete(APIKey).where(APIKey.user_id == ...)` silently erase
                    # the user's OrganizationMember rows, which hid the co-member
                    # erasure in account_service.delete_account (project guidelines).
                    if getattr(entity, "__tablename__", None) != target_name:
                        continue
                    survived = [r for r in rows if not all(_eval_clause(c, r, self.rows) for c in criteria)]
                    self.rows[entity] = survived
            return FakeResult([])
        entity = _select_entity(statement)
        rows = list(self.rows.get(entity, []))
        # declarative where pass (equality / in_/ ilike / and-or)
        try:
            where = list(statement._where_criteria) if entity is not None else []
            if where:
                rows = [r for r in rows if all(_eval_clause(c, r, self.rows) for c in where)]
        except Exception:
            pass
        hook = self.select_hooks.get(entity)
        if hook:
            rows = list(hook(rows))
        return FakeResult(rows)

    def add(self, obj) -> None:
        self.added.append(obj)
        entity = type(obj)
        rows = self.rows.setdefault(entity, [])
        if all(r is not obj for r in rows):  # _deliver re-adds after commit
            rows.append(obj)
        if getattr(obj, "id", None) is not None:
            self.gets[(entity, obj.id)] = obj

    async def delete(self, obj) -> None:
        self.deleted.append(obj)
        entity = type(obj)
        rows = self.rows.get(entity, [])
        self.rows[entity] = [r for r in rows if r is not obj]

    async def commit(self) -> None:
        self.commits += 1

    async def flush(self) -> None:
        pass

    async def refresh(self, obj) -> None:
        pass


class FakeRunStore:
    """Shared backing rows for the run log, so several sessions see one dataset.

    A *store* rather than one session per test: the writer, the tailer and the
    executor each open their own session, and a test that cannot see across them
    is testing nothing. Modelled here rather than on ``FakeSession`` because the
    run log has its own persistence shape -- ordered paging, ``add_all`` batches,
    an async context manager -- and bolting that onto the general fake would give
    it two unrelated jobs.
    """

    def __init__(self) -> None:
        self.runs: list[Any] = []
        self.events: list[Any] = []
        self.commits = 0


class FakeRunSession:
    """The slice of session ``RunRepository`` uses: insert, and select with a
    declarative where-clause, an order-by and a limit.

    ``order_by`` and ``limit`` are honoured from the statement rather than
    ignored, because the tailer pages with them and a fake that quietly dropped
    them would make a broken page size look correct.

    It is deliberately a *narrow* fake. SQLAlchemy's ability to filter is not
    what any of these tests is about -- the query itself is verified by compiling
    the statement (project guidelines) -- so only what the repository actually issues
    is modelled, and anything else surfaces as an ``AttributeError`` rather than
    silently returning nothing.
    """

    def __init__(self, store: FakeRunStore) -> None:
        self.store = store
        self.added: list[Any] = []

    async def __aenter__(self) -> "FakeRunSession":
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def commit(self) -> None:
        self.store.commits += 1

    async def flush(self) -> None:
        # The real AsyncSession.flush() sends pending changes without committing.
        # touch_run(commit=False) uses it so the heartbeat can share a transaction
        # with the event batch.
        return None

    async def refresh(self, obj: Any) -> None:
        return None

    def add(self, obj: Any) -> None:
        self.added.append(obj)
        table = (
            self.store.runs
            if isinstance(obj, AgentRun)
            else self.store.events
        )
        for i, existing in enumerate(table):
            if existing.id == obj.id:
                table[i] = obj
                return
        table.append(obj)

    def add_all(self, objs: Any) -> None:
        for obj in objs:
            self.add(obj)

    async def exec(self, statement, *args, **kwargs) -> FakeResult:
        entity = statement.column_descriptions[0].get("entity")
        rows = self.store.runs if entity is AgentRun else self.store.events
        matched = list(rows)
        for clause in statement._where_criteria:
            matched = [r for r in matched if _eval_clause(clause, r)]

        for clause in reversed(getattr(statement, "_order_by_clauses", ())):
            column = getattr(getattr(clause, "modifier", None), "key", None)
            if column is None:
                continue
            descending = str(clause).upper().endswith("DESC")
            matched.sort(key=lambda r, c=column: getattr(r, c), reverse=descending)

        limit = getattr(statement, "_limit", None)
        if limit is not None:
            matched = matched[:limit]
        return FakeResult(matched)


class RecordingRunSession(FakeRunSession):
    """Captures the statements the repository actually builds.

    Subclassing rather than wrapping keeps the query behaviour identical, so a
    test that asserts on the recorded statements cannot be perturbed by the
    recording itself.
    """

    def __init__(self, store: FakeRunStore) -> None:
        super().__init__(store)
        self.statements: list[Any] = []

    async def exec(self, statement, *args, **kwargs) -> FakeResult:
        self.statements.append(statement)
        return await super().exec(statement, *args, **kwargs)
