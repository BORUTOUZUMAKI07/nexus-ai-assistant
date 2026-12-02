"""Dependency health: cached probes, honest statuses, no leaked credentials."""

import asyncio
import json
from types import SimpleNamespace

import backend.app.services.health.dependencies as deps
import pytest
from backend.app.core.config import settings as real_settings
from backend.app.main import app
from backend.app.services.observability.metrics import MetricsCollector
from httpx import ASGITransport, AsyncClient

EXPECTED_SERVICES = {
    "database",
    "redis",
    "qdrant",
    "mem0",
    "e2b",
    "firecrawl",
    "tavily",
    "new_relic",
    "langsmith",
    "storage",
    "email",
}
SECRET_MARKERS = (
    "secret-mem0-value",
    "secret-ls-value",
    "secret-sr-value",
    "secret-gmail-refresh",
)


class FakeMemoryClient:
    """A cloud-shaped client so mem0 status does not depend on local env."""


class FakeSettings:
    MEM0_API_KEY = "secret-mem0-value"
    E2B_API_KEY = "e2b-secret"
    FIRECRAWL_API_KEY = "fc-secret"
    TAVILY_API_KEY = "tvly-secret"
    NEW_RELIC_ENABLED = True
    NEW_RELIC_OTLP_ENDPOINT = "https://collector.example.com"
    OTLP_AUTH_USER = "collector-user"
    OTLP_AUTH_PASSWORD = "collector-password"
    LANGSMITH_TRACING = True
    LANGSMITH_API_KEY = "secret-ls-value"
    SUPABASE_URL = "https://db.example.com"
    SUPABASE_SERVICE_ROLE_KEY = "secret-sr-value"
    STORAGE_BUCKET = "nexus-files"
    GOOGLE_OAUTH_CLIENT_ID = "google-client-id"
    GOOGLE_OAUTH_CLIENT_SECRET = "secret-google-client"
    GMAIL_REFRESH_TOKEN = "secret-gmail-refresh"
    EMAIL_FROM = "sender@example.com"
    HEALTH_DEPENDENCIES_CACHE_TTL_SECONDS = 30.0
    HEALTH_DEPENDENCIES_TIMEOUT_SECONDS = 2.0


class _FakePingClient:
    """Read-only Mem0 ping stand-in: no network, no credential on the wire."""

    def __init__(self, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, *_args, **_kwargs):
        return SimpleNamespace(status_code=200)


@pytest.fixture(autouse=True)
def _isolated_dependency_cache(monkeypatch):
    monkeypatch.setattr(deps, "settings", FakeSettings())
    monkeypatch.setattr(deps.long_term_memory, "_client", FakeMemoryClient())
    # The aggregation tests use a fake key; keep the new Mem0 ping from ever
    # sending it to the real API. _probe_mem0 itself is covered separately in
    # tests/health/test_mem0_dependency_probe.py.
    monkeypatch.setattr(deps.httpx, "AsyncClient", _FakePingClient)
    deps.clear_dependency_health_cache()
    yield
    deps.clear_dependency_health_cache()


@pytest.mark.asyncio
async def test_endpoint_serves_one_cached_snapshot(monkeypatch):
    calls = 0

    async def fake_collect():
        nonlocal calls
        calls += 1
        return {"status": "ok", "services": {"database": {"status": "ok"}}, "fallback_counters": {}}

    monkeypatch.setattr(deps, "_collect", fake_collect)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        first = await ac.get("/health/dependencies")
        second = await ac.get("/health/dependencies")

    assert first.status_code == 200
    assert first.json() == second.json()
    assert calls == 1, "two requests inside the TTL must not re-probe external services"


@pytest.mark.asyncio
async def test_cache_expires_after_ttl(monkeypatch):
    clock = [100.0]
    calls = 0

    async def fake_collect():
        nonlocal calls
        calls += 1
        return {"status": "ok", "services": {}, "fallback_counters": {"round": calls}}

    monkeypatch.setattr(deps, "_now", lambda: clock[0])
    monkeypatch.setattr(deps.settings, "HEALTH_DEPENDENCIES_CACHE_TTL_SECONDS", 5.0)
    monkeypatch.setattr(deps, "_collect", fake_collect)

    first = await deps.get_dependency_health()
    clock[0] += 10.0
    second = await deps.get_dependency_health()

    assert first["fallback_counters"] == {"round": 1}
    assert second["fallback_counters"] == {"round": 2}
    assert calls == 2


@pytest.mark.asyncio
async def test_collect_reports_every_service_without_credentials(monkeypatch):
    async def ok_db():
        return True

    async def ok_redis():
        return True

    async def ok_collections():
        return ["nexus_knowledge"]

    async def ok_storage(timeout):
        return {"status": "ok"}

    monkeypatch.setattr(deps, "check_database_health", ok_db)
    monkeypatch.setattr(deps.redis_client, "ping", ok_redis)
    monkeypatch.setattr(deps.vector_db.client, "get_collections", ok_collections)
    monkeypatch.setattr(deps, "_probe_storage", ok_storage)
    monkeypatch.setattr(deps, "collector_endpoint_resolvable", lambda: True)

    counters = MetricsCollector()
    counters.increment("dependency_fallback:mem0_add")
    counters.increment("http_requests_total")
    monkeypatch.setattr(deps, "metrics_collector", counters)

    result = await deps.get_dependency_health()
    body = json.dumps(result)

    assert result["status"] == "ok"
    assert result["services"]["mem0"]["status"] == "ok"
    assert set(result["services"]) == EXPECTED_SERVICES
    assert set(result["startup_telemetry"]) == {"new_relic", "langsmith"}
    assert result["fallback_counters"] == {"dependency_fallback:mem0_add": 1}
    assert not [marker for marker in SECRET_MARKERS if marker in body], "response leaked a credential"


@pytest.mark.asyncio
async def test_collect_marks_degraded_when_a_probe_fails(monkeypatch):
    async def dead_db():
        raise ConnectionError("db down")

    async def ok_redis():
        return True

    async def ok_collections():
        return []

    async def ok_storage(timeout):
        return {"status": "ok"}

    monkeypatch.setattr(deps, "check_database_health", dead_db)
    monkeypatch.setattr(deps.redis_client, "ping", ok_redis)
    monkeypatch.setattr(deps.vector_db.client, "get_collections", ok_collections)
    monkeypatch.setattr(deps, "_probe_storage", ok_storage)
    monkeypatch.setattr(deps, "collector_endpoint_resolvable", lambda: True)

    result = await deps.get_dependency_health()

    assert result["status"] == "degraded"
    assert result["services"]["database"]["status"] == "degraded"
    assert result["services"]["redis"]["status"] == "ok"


def test_email_status_names_gmail_only_when_the_send_grant_is_complete(monkeypatch):
    assert deps._email_status() == {"status": "ok", "channel": "gmail"}

    monkeypatch.setattr(deps.settings, "GMAIL_REFRESH_TOKEN", "")
    assert deps._email_status() == {"status": "not_configured", "channel": "dev_sink"}


def test_existing_redis_fail_open_counter_is_surfaced(monkeypatch):
    counters = MetricsCollector()
    counters.increment("redis_fail_open")
    monkeypatch.setattr(deps, "metrics_collector", counters)

    assert deps._fallback_counters() == {"redis_fail_open": 1}


@pytest.mark.asyncio
async def test_timed_probe_reports_timeout_instead_of_hanging():
    async def slow():
        await asyncio.sleep(0.1)

    result = await deps._timed("slow", slow, 0.01)

    assert result["status"] == "degraded"
    assert result["detail"] == "timeout"


def test_default_probe_budget_covers_a_slow_but_healthy_database():
    # Production `SELECT 1` measured ~3.1 s; a 2 s budget reported a false
    # degradation while /health/ready still called the database available.
    budget = real_settings.HEALTH_DEPENDENCIES_TIMEOUT_SECONDS
    assert budget >= 4.0


def test_mem0_mode_is_reported_from_the_live_client(monkeypatch):
    class AsyncMemoryClient:
        pass

    monkeypatch.setattr(deps.long_term_memory, "_client", AsyncMemoryClient())
    assert deps._mem0_status()["mode"] == "cloud"
    assert deps._mem0_status()["status"] == "ok"

    monkeypatch.setattr(deps.long_term_memory, "_client", None)
    assert deps._mem0_status()["mode"] == "noop"
    assert deps._mem0_status()["status"] == "degraded"


def test_new_relic_is_degraded_when_collector_cannot_resolve(monkeypatch):
    monkeypatch.setattr(deps, "collector_endpoint_resolvable", lambda: False)
    result = deps._new_relic_status()
    assert result["status"] == "degraded"
    assert result["detail"] == "collector_unresolvable"
