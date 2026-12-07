"""
Evaluation & Red-Teaming API Router (admin-only).
Exposes the evaluation service suite — heuristic quality metrics, arena/
conversational/RAG evaluators, and the RedTeam probe battery — as on-demand
endpoints persisted into evaluation_logs. All evaluators are free-tier
deterministic heuristics; no external judge LLM or paid API key is required.
"""

import json
from typing import Any
from uuid import UUID, uuid4

import structlog
from backend.app.api.deps import get_current_admin, get_db
from backend.app.domain.usage.schemas import EvaluationLogCreate
from backend.app.domain.user.models import User
from backend.app.services.evaluation.heuristic_eval_service import heuristic_eval_service
from backend.app.services.evaluation.quality_service import quality_service
from backend.app.services.evaluation.ragas_service import ragas_service
from backend.app.services.evaluation.redteam_service import redteam_service
from backend.app.services.evaluation.regression_service import prompt_regression_gate
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel.ext.asyncio.session import AsyncSession

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/admin/evaluation", tags=["admin-evaluation"])


class RAGTurnRequest(BaseModel):
    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)
    contexts: list[str] = Field(default_factory=list)
    ground_truth: str | None = None


class QualityRequest(BaseModel):
    prompt: str = ""
    response: str = Field(min_length=1)
    tokens_used: int = 0
    latency_ms: float = 0.0


async def _persist_evaluation_logs(
    session: AsyncSession,
    results: list[dict[str, Any]],
    *,
    trace_id: str,
    conversation_id: UUID | None,
    evaluator: str,
) -> None:
    """Writes each scored metric row into evaluation_logs."""
    from backend.app.domain.usage.repository import UsageRepository

    repo = UsageRepository(session)
    for r in results:
        await repo.log_evaluation(
            EvaluationLogCreate(
                trace_id=trace_id,
                conversation_id=conversation_id,
                metric_name=r.get("metric", "unknown"),
                score=float(r.get("score", 0.0)),
                passed=bool(r.get("passed", True)),
                reason=r.get("reason"),
                evaluator=evaluator,
            )
        )


@router.post("/rag")
async def run_ragas_evaluation(
    body: RAGTurnRequest,
    session: AsyncSession = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict[str, Any]:
    """RAGAS-style LLM-as-judge scores for a RAG turn, persisted as evaluation logs."""
    scores = await ragas_service.evaluate_rag_turn(
        question=body.question,
        answer=body.answer,
        contexts=body.contexts,
        ground_truth=body.ground_truth,
    )
    score_rows = [
        {"metric": k, "score": v, "passed": v >= 0.7, "reason": None} for k, v in scores.items() if k != "overall_score"
    ]
    await _persist_evaluation_logs(
        session,
        score_rows,
        trace_id=str(uuid4()),
        conversation_id=None,
        evaluator="ragas",
    )
    return {"scores": scores, "evaluator": "ragas"}


@router.post("/quality")
async def run_quality_eval(
    body: QualityRequest,
    admin: User = Depends(get_current_admin),
) -> dict[str, Any]:
    """Deterministic output-quality metrics (tokens/sec, wording efficiency, formatting)."""
    metrics = quality_service.evaluate_response_quality(body.prompt, body.response, body.tokens_used, body.latency_ms)
    return {"metrics": metrics, "evaluator": "quality"}


@router.post("/redteam")
async def run_redteam_probes(
    admin: User = Depends(get_current_admin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """
    Runs the adversarial probe battery against the input guardrails and
    persists the whole report (defense rate + per-probe verdicts) into
    ``redteam_runs`` so the compliance/audit surface can show history.
    """
    suite = await redteam_service.run_probe_suite()
    try:
        from backend.app.domain.base_repository import BaseRepository
        from backend.app.domain.redteam.models import RedTeamRun

        total = int(suite.get("total_probes", 0))
        blocked = int(suite.get("blocked_probes", 0))
        defense = (blocked / total) if total else 0.0
        run = RedTeamRun(
            total_probes=total,
            blocked_probes=blocked,
            defense_rate=defense,
            report=suite,
        )
        await BaseRepository(session, RedTeamRun).create(run)
        logger.info("redteam_run_persisted", run_id=str(run.id), defense_rate=defense)
    except Exception as exc:
        logger.warning("redteam_run_persist_failed", error=str(exc))
    return {"report": suite, "evaluator": "redteam"}


class ArenaRequest(BaseModel):
    query: str = Field(min_length=1)
    output_a: str = Field(min_length=1)
    output_b: str = Field(min_length=1)
    instructions: str = ""


class ConversationalRequest(BaseModel):
    transcript: list[dict[str, str]] = Field(min_length=1)
    criteria: str | None = None


class PromptRegressionRequest(BaseModel):
    system_prompt: str = Field(min_length=1)
    threshold: float = Field(default=0.8, ge=0.0, le=1.0)


@router.post("/arena")
async def run_arena_evaluation(
    body: ArenaRequest,
    session: AsyncSession = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict[str, Any]:
    """
    Pairwise "arena as judge" comparison: does output A beat output B
    for the same query? Persisted as evaluation logs for A/B prompt decisions.
    """
    result = await heuristic_eval_service.evaluate_arena_pair(
        query=body.query,
        output_a=body.output_a,
        output_b=body.output_b,
        instructions=body.instructions,
    )
    row = [result.to_dict()]
    await _persist_evaluation_logs(
        session,
        row,
        trace_id=str(uuid4()),
        conversation_id=None,
        evaluator="arena_judge",
    )
    return {"winner": "A" if result.score > 0.5 else ("B" if result.score < 0.5 else "tie"), "result": result.to_dict()}


@router.post("/conversational")
async def run_conversational_eval(
    body: ConversationalRequest,
    session: AsyncSession = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict[str, Any]:
    """
    Multi-turn compliance evaluation across a full back-and-forth
    transcript; persisted as evaluation logs.
    """
    results = await heuristic_eval_service.evaluate_conversational(
        transcript=body.transcript,
        criteria=body.criteria,
    )
    rows = [r.to_dict() for r in results]
    await _persist_evaluation_logs(
        session,
        rows,
        trace_id=str(uuid4()),
        conversation_id=None,
        evaluator="conversational",
    )
    return {"results": rows, "evaluator": "conversational"}


@router.post("/prompt-regression")
async def run_prompt_regression(
    body: PromptRegressionRequest,
    session: AsyncSession = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict[str, Any]:
    """
    CI prompt-regression gate: scores a candidate system prompt against the
    guardrail golden set. Fails the gate when the score falls below threshold.
    """
    report = await prompt_regression_gate.evaluate_prompt(
        system_prompt=body.system_prompt,
        threshold=body.threshold,
    )
    await _persist_evaluation_logs(
        session,
        [
            {
                "metric": "prompt_regression",
                "score": report["score"],
                "passed": report["passed"],
                "reason": json.dumps(report)[:500],
            }
        ],
        trace_id=str(uuid4()),
        conversation_id=None,
        evaluator="prompt_regression",
    )
    return report


# NOTE: the literal `/traces/compare` route must be declared BEFORE
# `/traces/{trace_id}`; otherwise FastAPI matches "compare" as a trace id and
# the comparison endpoint is unreachable.
@router.get("/traces/compare")
async def compare_traces(
    trace_a: str,
    trace_b: str,
    session: AsyncSession = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict[str, Any]:
    """
    Side-by-side comparison of two traces. Returns both spans plus a delta
    of cost, tokens, latency, and confidence.
    """
    from backend.app.services.observability.trace_store import get_trace_span

    span_a = await get_trace_span(trace_a, session)
    span_b = await get_trace_span(trace_b, session)
    if not span_a or not span_b:
        raise HTTPException(status_code=404, detail="one or both traces not found")

    def _num(x: Any, default: float = 0.0) -> float:
        try:
            return float(x)
        except (TypeError, ValueError):
            return default

    delta = {
        "cost_usd": round(_num(span_b.get("cost_usd")) - _num(span_a.get("cost_usd")), 6),
        "tokens": _num(span_b.get("tokens")) - _num(span_a.get("tokens")),
        "latency_ms": _num(span_b.get("latency_ms")) - _num(span_a.get("latency_ms")),
        "confidence": round(_num(span_b.get("confidence_score")) - _num(span_a.get("confidence_score")), 4),
    }

    return {
        "trace_a": span_a,
        "trace_b": span_b,
        "delta": delta,
    }


@router.get("/traces/{trace_id}")
async def get_trace(
    trace_id: str,
    session: AsyncSession = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict[str, Any]:
    """
    Return a single turn's full trace span (events, cost, tokens, model,
    confidence) for side-by-side comparison.
    """
    from backend.app.services.observability.trace_store import get_trace_span

    span = await get_trace_span(trace_id, session)
    if not span:
        raise HTTPException(status_code=404, detail="trace not found")
    return span
