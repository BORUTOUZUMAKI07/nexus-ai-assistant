"""
Pytest configuration, path fixtures, and shared database/client/user fixtures.

The heavy fixtures below are opt-in (lazy): standalone unit tests continue to
run without a database, while the ``tests/integration`` and ``tests/e2e``
tiers request them explicitly.  Every repository and route under test runs
against a real Dockerized PostgreSQL (see ``_testcontainers``) — the same
dialect, JSONB/ARRAY columns, and constraint behavior as production.
"""
import sys
import uuid
from itertools import count
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

# Ensure root directory and backend directory are in sys.path
root_dir = Path(__file__).resolve().parent.parent.parent
backend_dir = Path(__file__).resolve().parent.parent
tests_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(root_dir))
sys.path.insert(0, str(backend_dir))
sys.path.insert(0, str(tests_dir))

# Tests must not ship telemetry out of the machine. backend/.env turns tracing
# (LangSmith) and log/trace/metric export (New Relic) ON because the *app* should
# emit them, and pytest loads that file, so the guards below force both off
# before any backend module constructs the settings singleton — env vars override
# the file. Both rules matter: a missing guard leaks real traces/logs, and a
# guard placed after the first backend import is a no-op because the singleton
# has already read the file.
import os  # noqa: E402
import tempfile  # noqa: E402

# Guard 1 -- LangSmith. backend/.env sets LANGSMITH_TRACING=true because the
# *app* should trace, and pytest loads that file. tests/agents/test_node_policies.py
# compiles a real StateGraph, so one local suite run uploaded 120 spans into the
# LangSmith project (measured 2026-10-05) and mixed pytest fixtures in with real
# conversation traces. Nothing failed; the pollution was only visible from the
# API side.
#
# Placed before the backend imports on purpose: langsmith's get_env_var is
# @functools.lru_cache'd on its *arguments*, not on the environment, so a "true"
# read once during import would survive every later assignment for the whole
# session. Nothing in this file's import chain reaches langsmith first (there is
# no conftest above this one), so ordering is the entire mechanism -- and
# test_the_sdk_would_not_trace_from_this_session reads *through* that cache, so
# a stale value would fail there rather than silently upload spans.
os.environ["LANGSMITH_TRACING"] = "false"

# Guard 2 -- New Relic. Tests must not ship LOGS to New Relic either.
# backend/.env:91 sets NEW_RELIC_ENABLED=true because the *app* should export,
# and pytest loads that file, so conftest's first backend import builds the
# settings singleton with it true and main.py:40 -> setup_logging() -> the
# logging.py:183 gate attaches the OTLP LoggingHandler to the ROOT logger at
# DEBUG (LOG_LEVEL unset + ENVIRONMENT=development -> logging.py:84 -> DEBUG).
# Everything a session logs then leaves the machine, and most of it is not the
# app's: faker's autouse session fixture (faker/contrib/pytest/plugin.py:9-20)
# constructs a Faker in EVERY session, emitting 44 DEBUG locale messages, so
# one measured session left exactly one 47-record batch in the collector
# (44 faker + 3 app-init; measured 2026-10-07) and every suite run repeated it.
# Same position rule as the guards above: an assignment made after the
# first backend import is a no-op, because the singleton has already read the
# file. The app itself is unaffected -- nothing sets this outside pytest, so
# `make backend` still exports (viewer.py's "inactive" status in tests is the
# honest reading of this).
os.environ["NEW_RELIC_ENABLED"] = "false"

# Guard 3 -- keep the non-production secret store out of the working tree.
# config.py now *persists* generated SECRET_KEY/ENCRYPTION_KEY (P0 #9) so a
# restart no longer silently rotates the encryption key and orphans encrypted
# BYOK keys. Without this, the suite would drop backend/.dev_secrets.json into
# the repo on every run. Same position rule again: it is read at settings
# construction, which the import below triggers.
os.environ["NEXUS_DEV_SECRETS_FILE"] = str(
    Path(tempfile.gettempdir()) / "nexus_pytest_dev_secrets.json"
)

# Guard 4 -- first-user admin bootstrap. The suite shares one database for the
# whole session, so whichever test registers first would be promoted and
# `test_register_creates_user` (which asserts role="user") would pass or fail
# purely on file ordering. The bootstrap itself is covered explicitly in
# tests/integration/test_auth.py, which turns the flag back on.
os.environ["FIRST_USER_IS_ADMIN"] = "false"

# Guard 5 -- LiteLLM local cost map. LiteLLM.__init__ fetches the remote cost map
# from GitHub with backoff retries when offline, which delays test execution by
# ~10 seconds and leaves background retry threads hanging. Force local cost map.
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "true"

import backend.app.infrastructure.cache.redis_client as cache_module  # noqa: E402
import redis.asyncio as redis  # noqa: E402
from _testcontainers import (  # noqa: E402
    build_session_factory,
    build_test_engine,
    get_postgres_url,
    get_redis_url,
    init_db_schema,
    stop_containers,
)
from backend.app.api import deps  # noqa: E402
from backend.app.core import security  # noqa: E402
from backend.app.domain.user.repository import UserRepository  # noqa: E402
from backend.app.domain.user.schemas import UserCreate  # noqa: E402
from backend.app.main import app  # noqa: E402

TEST_PASSWORD = "TestPass123!"


def pytest_sessionfinish(session, exitstatus):  # pragma: no cover
    """Stop any testcontainers that were started during the session."""
    stop_containers()


# ─────────────────────────────────────────────────────────────────────────── #
# Database
# ─────────────────────────────────────────────────────────────────────────── #


@pytest.fixture(autouse=True)
def _reset_in_process_rate_limiters():
    """Each test starts with an empty fallback limiter.

    The in-process buckets are module-level state by design (they stand in for
    Redis), so a previous test's consumption must not leak into the next one.
    """
    from backend.app.infrastructure.resilience.inprocess import reset_in_process_state

    reset_in_process_state()
    yield
    reset_in_process_state()


@pytest.fixture(scope="session")
def db_engine():
    """Session-scoped async engine backed by a real Postgres testcontainer."""
    url = get_postgres_url("nexus_test")
    engine = build_test_engine(url)
    yield engine
    import asyncio

    asyncio.run(engine.dispose())


@pytest.fixture(scope="session")
def session_factory(db_engine):
    """Session-scoped sqlmodel AsyncSession factory bound to ``db_engine``."""
    return build_session_factory(db_engine)


@pytest.fixture(scope="session")
def schema_ready(db_engine):
    """Drop and recreate all tables once per session (deterministic state)."""
    import asyncio

    asyncio.run(init_db_schema(db_engine))


@pytest.fixture
async def db_session(session_factory, schema_ready):
    """Function-scoped AsyncSession for direct repository/service tests."""
    async with session_factory() as session:
        yield session


@pytest.fixture(scope="session")
def redis_backend():
    """Session-scoped local Redis testcontainer repointed into the app singletons.

    The ``redis_client`` module builds its client at import time from
    ``settings.REDIS_URL``; the auth service now resolves the cache provider
    dynamically, so swapping both the client and the singleton here routes every
    cache-backed code path (refresh-token guards, revocation) to the container.
    """
    from backend.app.core.config import settings

    url = get_redis_url("nexus_redis")
    cache_module.redis_client = redis.from_url(
        url,
        encoding="utf-8",
        decode_responses=True,
        max_connections=settings.REDIS_MAX_CONNECTIONS,
        protocol=2,
        socket_connect_timeout=2.0,
        socket_timeout=2.0,
    )
    stale = cache_module.redis_service
    cache_module.redis_service = cache_module.RedisService(cache_module.redis_client)

    # Modules that did ``from ...redis_client import redis_service`` captured the
    # object at *their* import time, so rebinding the module attribute above does
    # not reach them -- they keep calling the pre-container client and time out.
    # Repoint every holder of the stale object. Without this, tests that patch
    # ``redis_service.check_rate_limit`` silently patch an object the route no
    # longer uses, and pass or fail purely on test execution order.
    for module in list(sys.modules.values()):
        if module is None or module is cache_module:
            continue
        if getattr(module, "redis_service", None) is stale:
            module.redis_service = cache_module.redis_service

    yield cache_module.redis_service


# ─────────────────────────────────────────────────────────────────────────── #
# FastAPI application + dependency overrides
# ─────────────────────────────────────────────────────────────────────────── #


@pytest.fixture
def override_get_db(session_factory, schema_ready):
    """Override ``get_db``/``get_db_session`` to serve Postgres-backed sessions.

    Every route and service dependency built on ``Depends(get_db)`` (auth,
    conversation, usage, settings, prompts, tools, files) cascades onto the
    testcontainer factory.
    """

    async def _get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[deps.get_db] = _get_db
    app.dependency_overrides[deps.get_read_db] = _get_db
    yield
    app.dependency_overrides.pop(deps.get_db, None)
    app.dependency_overrides.pop(deps.get_read_db, None)


class _PerTestClientIp:
    """ASGI wrapper that presents a unique client IP to the app per test.

    The auth rate limiter buckets by client IP, and every request made through
    ``ASGITransport`` reports the same one. So a test that registers a handful
    of users exhausts the shared bucket and silently 429s a later test's
    setup -- which then fails somewhere unrelated, as a 401 on login.

    Giving each test its own IP keeps the limiter real (it is still enforced
    within a test) while removing the cross-test bleed. Tests that exercise
    the limiter patch ``check_rate_limit`` directly and are unaffected.
    """

    def __init__(self, app, host):
        self.app = app
        self.host = host

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            scope = dict(scope, client=(self.host, 0))
        await self.app(scope, receive, send)


_CLIENT_IP_SEQ = count(1)


@pytest.fixture
async def client(override_get_db):
    """httpx AsyncClient talking to the ASGI app with Postgres overrides."""
    # Unique for the first 65_536 tests in a session; the suite is ~10x smaller,
    # so no two tests can land on the same bucket.
    seq = next(_CLIENT_IP_SEQ)
    host = f"10.{seq // 65536 % 256}.{seq // 256 % 256}.{seq % 256}"
    transport = ASGITransport(app=_PerTestClientIp(app, host))
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


# ─────────────────────────────────────────────────────────────────────────── #
# Users & authentication
# ─────────────────────────────────────────────────────────────────────────── #


@pytest.fixture
async def test_user(db_session):
    """A persisted regular user (role ``user``)."""
    repo = UserRepository(db_session)
    return await repo.create(
        UserCreate(
            email=f"user-{uuid.uuid4().hex[:8]}@example.com",
            username=f"tester-{uuid.uuid4().hex[:8]}",
            password=TEST_PASSWORD,
            full_name="Test User",
        )
    )


@pytest.fixture
async def admin_user(db_session):
    """A persisted admin user (role ``admin``)."""
    from backend.app.domain.user.models import User
    from sqlmodel import select

    user = User(
        email=f"admin-{uuid.uuid4().hex[:8]}@example.com",
        username=f"admin-{uuid.uuid4().hex[:8]}",
        hashed_password=security.get_password_hash(TEST_PASSWORD),
        full_name="Admin User",
        role="admin",
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    assert (await db_session.exec(select(User).where(User.id == user.id))).first()
    return user


@pytest.fixture
async def user_auth_headers(test_user):
    """Bearer token headers for ``test_user``."""
    token = security.create_access_token(
        test_user.id,
        role=test_user.role,
        additional_claims={"email": test_user.email},
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def admin_auth_headers(admin_user):
    """Bearer token headers for ``admin_user``."""
    token = security.create_access_token(
        admin_user.id,
        role="admin",
        additional_claims={"email": admin_user.email},
    )
    return {"Authorization": f"Bearer {token}"}
