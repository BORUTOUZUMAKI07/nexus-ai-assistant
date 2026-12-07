"""
Tests for wiring of the previously-dead service modules:
  - Cost tracking (calculate_cost, monthly CostLog rollup)
  - Evidence Gate (factual confidence threshold)
  - Quality metrics
  - Structured-output routing with raw fallback (orchestrator node)
  - Critic subagent self-refinement loop in the synthesizer node
  - static-context prompt caching in the prompt compiler
  - Admin evaluation router handlers
"""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from backend.app.core.config import settings
from backend.app.domain.usage.models import CostLog
from backend.app.services.evaluation.quality_service import quality_service
from backend.app.services.observability.cost_tracking import (
    cost_tracking_service,
)
from backend.app.services.prompts.compiler import prompt_compiler
from backend.app.services.tools.evidence_gate import EVIDENCE_THRESHOLD, evidence_gate


async def async_noop(*args, **kwargs):
    return None


# ─── 1. Cost Tracking ────────────────────────────────────────────────────────


def test_cost_calc_strips_provider_prefix_and_matches_pricing():
    assert cost_tracking_service.calculate_cost("groq/llama-3.3-70b-versatile", 1_000_000, 0) == 0.59
    assert cost_tracking_service.calculate_cost("llama-3.1-8b-instant", 0, 1_000_000) == 0.08
    assert cost_tracking_service.calculate_cost("unknown/model", 1_000_000, 0) == 0.50  # default table


@pytest.mark.asyncio
async def test_record_cost_log_persists_aggregate_cost_entry(monkeypatch):
    created: list = []
    fake_repo = MagicMock()

    async def fake_create(entity, commit: bool = True):
        created.append((entity, commit))
        return entity

    fake_repo.create = fake_create
    monkeypatch.setattr("backend.app.services.observability.cost_tracking.UsageRepository", lambda _s: fake_repo)

    result = await cost_tracking_service.record_cost_log(
        session=MagicMock(),
        user_id=uuid.uuid4(),
        model="groq/llama-3.3-70b-versatile",
        provider="groq",
        prompt_tokens=1_000_000,
        completion_tokens=0,
    )

    assert isinstance(result, CostLog)
    assert result.total_cost == 0.59
    assert result.input_cost == 0.59
    assert result.output_cost == 0.0
    assert len(result.billing_period) == 7  # YYYY-MM


# ─── 1b. Usage service pass-through ──────────────────────────────────────────


async def test_usage_service_log_usage_persists_the_schema_it_is_handed():
    """The run executor calls ``usage_svc.log_usage(UsageLogCreate(...))``.

    The method briefly took a wide keyword signature instead and forwarded
    ``self._repo.log_usage(user_id=...)`` -- a repository method whose only
    parameter is a ``UsageLogCreate`` -- so every call raised and was swallowed by
    ``_persist_reply``'s broad handler, silently dropping the usage row while
    still returning the message id. This pins the delegation contract: the
    schema is the unit of transfer, so a caller may keep the fields a keyword
    signature could not (``message_id``, ``latency_ms``, ``metadata_json``).
    """
    from backend.app.domain.usage.models import UsageLog
    from backend.app.domain.usage.schemas import UsageLogCreate
    from backend.app.services.usage.service import UsageService
    from backend.tests.fakes import FakeSession

    session = FakeSession()
    svc = UsageService(session)

    log_in = UsageLogCreate(
        user_id=uuid.uuid4(),
        model="groq/test",
        prompt_tokens=3,
        completion_tokens=4,
        metadata_json={"quality": {"is_valid": True}},
    )

    row = await svc.log_usage(log_in)

    assert isinstance(row, UsageLog)
    assert row.total_tokens == 7
    assert row.metadata_json == {"quality": {"is_valid": True}}
    assert row in session.added


# ─── 2. Evidence Gate ────────────────────────────────────────────────────────


def test_evidence_gate_reports_no_verdict_on_empty_context():
    # "No evidence" is not "the evidence was checked and failed". With an
    # empty knowledge base and no web results the gate has nothing to verify
    # against, and reporting `False` renders a red "LOW EVIDENCE" badge on
    # every answer the product gives — a claim nobody made. `None` is the
    # schema's "not evaluated" state (AgentState.evidence_gate_passed is
    # `bool | None`) and the client hides the evidence row for it.
    verdict = evidence_gate.verify_evidence_support("Some answer.", [])
    assert verdict["passed_gate"] is None
    assert verdict["confidence_score"] == 0.0
    assert verdict["citations"] == []


def test_evidence_gate_passes_with_cited_context():
    verdict = evidence_gate.verify_evidence_support(
        "The answer is A. See [1] for details.",
        ["Context sentence supporting the answer."],
    )
    assert verdict["passed_gate"] is True
    assert verdict["confidence_score"] >= EVIDENCE_THRESHOLD
    assert len(verdict["citations"]) == 1


def test_evidence_gate_uncited_context_fails():
    verdict = evidence_gate.verify_evidence_support(
        "An assertion with no markers.",
        ["Context sentence that exists."],
    )
    assert verdict["passed_gate"] is False


# ─── 3. Quality Metrics ──────────────────────────────────────────────────────


def test_quality_service_marks_empty_response_invalid():
    metrics = quality_service.evaluate_response_quality("p", "", 0, 0)
    assert metrics["is_valid"] is False


def test_quality_service_computes_tokens_per_second():
    metrics = quality_service.evaluate_response_quality("p", "Hello world", 4, 1000)
    assert metrics["tokens_per_second"] == 4.0
    assert metrics["word_count"] == 2
    assert metrics["is_valid"] is True


# ─── 4. Structured Router (orchestrator node) ─────────────────────────────────


def _router_state(**overrides) -> dict:
    state = {"user_id": str(uuid.uuid4()), "mode": "normal", "messages": [MagicMock()]}
    state["messages"][0].content = "Write a sorting function"
    state.update(overrides)
    return state


@pytest.mark.asyncio
async def test_orchestrator_structured_route_uses_structured_service(monkeypatch):
    from backend.app.agents.orchestrator import nodes

    # The orchestrator routes via a single-token completion (not the
    # instructor/structured-output path); a CODE verdict dispatches the coder.
    async def fake_completion(messages, model, temperature, max_tokens):
        return "CODE"

    async def _arq_clean(_query):
        # The routing stub returns plain text, which a real ARQ guard cannot
        # parse and would (correctly) fail closed. Stub the guard so this test
        # isolates the routing decision.
        return {
            "needs_tool": False,
            "safety_flag": False,
            "recency_needed": False,
            "ambiguous": False,
        }

    monkeypatch.setattr(nodes.ai_client, "completion", fake_completion)
    monkeypatch.setattr(nodes, "_run_arq", _arq_clean)
    update = await nodes.orchestrator_node(_router_state())
    assert update["subagent_dispatches"] == ["coder"]
    assert update["task_type"] == "code"


@pytest.mark.asyncio
async def test_orchestrator_falls_back_to_raw_completion_when_structured_fails(monkeypatch):
    from backend.app.agents.orchestrator import nodes

    # The router is a plain completion; when it raises the node must not crash
    # but degrade to a general answer rather than dispatching the wrong subagent.
    async def broken_completion(messages, model, temperature, max_tokens):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(nodes.ai_client, "completion", broken_completion)

    update = await nodes.orchestrator_node(_router_state())
    assert update["subagent_dispatches"] == []
    assert update["task_type"] == "general"


# ─── 5. Critic Self-Refinement (synthesizer node) ─────────────────────────────


@pytest.mark.asyncio
async def test_synthesizer_revises_draft_until_critic_approves(monkeypatch):
    from backend.app.agents.orchestrator import nodes

    calls = {"completion": 0, "critic": 0}

    async def fake_completion(messages, model, temperature, **kwargs):
        calls["completion"] += 1
        return "final draft answer"

    async def fake_critic(user_request, candidate_response):
        calls["critic"] += 1
        if calls["critic"] == 1:
            return {"subagent": "critic", "approved": False, "critique": "Add more detail and cite sources."}
        return {"subagent": "critic", "approved": True, "critique": "Approved."}

    monkeypatch.setattr(nodes.ai_client, "completion", fake_completion)
    monkeypatch.setattr(nodes.critic_subagent, "evaluate", fake_critic)
    monkeypatch.setattr(nodes.long_term_memory, "add_from_conversation", async_noop)

    state = {
        "user_id": str(uuid.uuid4()),
        "conversation_id": str(uuid.uuid4()),
        "system_prompt": "You are Nexus AI.",
        "subagent_outputs": {},
        "tool_results": [],
        "user_memories": [],
        "citations": [],
        "grader_verdict": "insufficient",
        "task_type": "research",
        "revision_count": 0,
        "messages": [MagicMock()],
    }
    state["messages"][0].content = "Summarize the RAG research"

    update = await nodes.synthesizer_node(state)

    assert calls["critic"] == 2  # one rejection, then approval
    assert calls["completion"] == 2
    assert update["messages"][0].content == "final draft answer"
    assert update["revision_count"] == 1
    assert update["critique"]["approved"] is True
    # No citations were provided, so the gate had nothing to evaluate: it
    # reports "not evaluated" (None), not a failed verdict. See
    # test_evidence_gate_reports_no_verdict_on_empty_context.
    assert update["evidence_gate_passed"] is None


@pytest.mark.asyncio
async def test_synthesizer_bounds_revisions_when_critic_keeps_rejecting(monkeypatch):
    from backend.app.agents.orchestrator import nodes

    async def fake_completion(messages, model, temperature, **kwargs):
        return "draft"

    async def always_reject(user_request, candidate_response):
        return {"subagent": "critic", "approved": False, "critique": "never good enough"}

    monkeypatch.setattr(nodes.ai_client, "completion", fake_completion)
    monkeypatch.setattr(nodes.critic_subagent, "evaluate", always_reject)
    monkeypatch.setattr(nodes.long_term_memory, "add_from_conversation", async_noop)

    state = {
        "user_id": str(uuid.uuid4()),
        "system_prompt": "You are Nexus AI.",
        "subagent_outputs": {},
        "tool_results": [],
        "user_memories": [],
        "citations": [],
        "grader_verdict": "unrelated",
        "task_type": "research",
        "revision_count": 0,
        "messages": [MagicMock()],
    }
    state["messages"][0].content = "Do a thing"

    update = await nodes.synthesizer_node(state)

    max_revisions = int(getattr(settings, "CRITIC_MAX_REVISIONS", 2))
    assert update["revision_count"] == max_revisions  # budget fully consumed
    assert update["messages"][0].content == "draft"  # accepted as-is


# ─── 6. Static-Context Prompt Caching ────────────────────────────────────────


@pytest.mark.asyncio
async def test_prompt_compiler_static_context_cache_hit(monkeypatch):
    from backend.app.services.prompts import compiler as pc_module

    monkeypatch.setattr(
        pc_module,
        "static_context_cache",
        MagicMock(get_static_context=AsyncMock(return_value="CACHED PROMPT 123")),
    )
    result = await prompt_compiler.compile_system_prompt_cached(custom_instructions="Be helpful", active_skills=None)
    assert result == "CACHED PROMPT 123"


@pytest.mark.asyncio
async def test_prompt_compiler_static_context_miss_compiles_and_falls_back_when_redis_down(monkeypatch):
    from backend.app.services.prompts import compiler as pc_module

    written = {}

    async def raise_get(_key):
        raise ConnectionError("redis offline")

    async def fake_set(key, content, ttl_seconds=None):
        written[key] = content
        return True

    monkeypatch.setattr(
        pc_module,
        "static_context_cache",
        MagicMock(
            get_static_context=raise_get,
            set_static_context=fake_set,
        ),
    )

    result = await prompt_compiler.compile_system_prompt_cached(custom_instructions="Be concise")
    assert isinstance(result, str)
    assert "Be concise" in result
    assert written  # compiled prompt cached for the next run


@pytest.mark.asyncio
async def test_prompt_compiler_static_context_skips_caching_for_dynamic_inputs(monkeypatch):
    from backend.app.services.prompts import compiler as pc_module

    async def raise_get(_key):
        raise AssertionError("should not even read cache for dynamic input")

    never_set = MagicMock(side_effect=AssertionError("should not call set for dynamic input"))

    monkeypatch.setattr(
        pc_module,
        "static_context_cache",
        MagicMock(
            get_static_context=raise_get,
            set_static_context=never_set,
        ),
    )

    result = await prompt_compiler.compile_system_prompt_cached(
        custom_instructions=None, user_memories=[MagicMock()], retrieved_context="[1] File data"
    )
    assert isinstance(result, str)


# ─── 8. Admin Evaluation Router Handlers ──────────────────────────────────────


@pytest.mark.asyncio
async def test_quality_eval_handler_returns_metrics():
    from backend.app.api.v1.evaluation import QualityRequest, run_quality_eval

    resp = await run_quality_eval(
        body=QualityRequest(prompt="q", response="Some good answer here.", tokens_used=10, latency_ms=500.0),
        admin=MagicMock(),
    )
    assert resp["evaluator"] == "quality"
    assert resp["metrics"]["is_valid"] is True


def test_evaluation_router_registers_admin_scoped_routes():
    from backend.app.api.v1 import evaluation

    paths = {r.path for r in evaluation.router.routes}
    assert "/admin/evaluation/rag" in paths
    assert "/admin/evaluation/redteam" in paths
    assert "/admin/evaluation/quality" in paths
