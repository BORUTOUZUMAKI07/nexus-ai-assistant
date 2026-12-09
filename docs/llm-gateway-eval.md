# LLM Gateway Evaluation (PoC-style)

> Purpose: document how Nexus evaluates LLM gateway/routing choices. This is a small, honest evaluation artifact for the "gateway / routing infrastructure PoC" angle.
>
> **No fabricated benchmark numbers.** Results marked "not captured" must be filled by running the benchmark in your own environment with your own keys.

## Scope

Question: what should Nexus use as the model gateway/routing layer for agent and chat workloads?

Candidates considered:

| Option | Role | Status |
|---|---|---|
| LiteLLM (in-project router/groups) | Multi-provider gateway: model groups, provider fallback, request shaping, usage/cost hooks | **Adopted (current)** |
| Direct provider SDKs (OpenAI/Groq/Gemini separately) | No gateway abstraction | Rejected for app runtime (duplicated routing/fallback/cost logic) |
| Open-Jev decision runtime | Typed decision model (not a general LLM gateway) | **Evaluated, not adopted** as a runtime dependency; useful idea reimplemented in-house. See [`upstream-adoption.md`](upstream-adoption.md) |

## What is already implemented (evidence)

- LiteLLM-backed routing in `backend/app/infrastructure/ai/litellm_client.py` and model-group selection in `backend/app/agents/orchestrator/model_router.py`.
- Fast vs complex model groups (`FAST_MODEL`, `DEFAULT_MODEL` / complex group) in `backend/app/core/config.py`.
- Per-run spend/budget guardrails (`AGENT_LOOP_TOKEN_BUDGET` / budget choke point in the orchestrator path).
- Per-user BYOK provider keys (encrypted at rest) via `backend/app/services/llm/byok.py`.
- Usage/cost telemetry and admin usage surfaces (`backend/app/api/v1/usage.py`, cost tracking services).
- Observability hooks: OpenTelemetry/LangSmith config (`backend/app/core/config.py`, `backend/app/core/telemetry.py`).
- Fallback-aware execution: provider/model routing through LiteLLM, tool/web fallbacks (Tavily -> Firecrawl -> DuckDuckGo), and fail-open/fail-closed paths documented in code.

## Completed PoC-style evaluation: Open-Jev (real)

This was a real evaluate/adopt-reject decision, not a hypothetical note.

- Source: `Zefan-Cai/Open-Jev` README (read 2026-10-03). Reported results are the project's own; not independently reproduced here.
- Reported negatives that mattered:
  - Natural support pilot (released 2B): 166/256 (64.8%) vs BM25 211/256 (82.4%).
  - Support pilot acceptance policy: 14 errors among 88 accepted rows (human review remains default).
  - Browser snapshot: 32/120 (26.67%) below constant `BLOCKED` 35/120 (29.17%).
- Operational cost: would add GPU inference path, pinned Qwen base weights, LoRA + scalar decision head + calibration loader, and a second serving stack.
- Decision: **reject as runtime dependency**. Keep one prompt-shaping idea (treat judged passages as quoted data). Reimplement the useful core as a lightweight logprob decision layer on the existing LiteLLM gateway (`backend/app/services/confidence/decision.py`).

Full rationale: [`upstream-adoption.md`](upstream-adoption.md).

## Reproducible gateway benchmark (run locally)

Use this to capture environment-specific numbers for LiteLLM group/config variants (or an alternative gateway you prototype). Do not commit API keys.

### Metrics to capture

- **Latency:** p50 / p95 end-to-end per request (ms).
- **Reliability:** success rate, error classes/timeouts.
- **Fallback handling:** does a forced primary failure reach a fallback model/provider? time to recover.
- **Cost/token observability:** prompt/completion/total tokens and cost fields present in logs/usage records.

### Minimal benchmark script

Save as a local scratch script (example: `scripts/bench_llm_gateway.py`) and run with project env loaded. This template measures latency and records token/cost fields when the provider returns them.

```python
import asyncio
import os
import statistics
import time

import litellm


MODELS = [
    os.getenv("FAST_MODEL", "groq/llama-3.1-8b-instant"),
    # add a second candidate/fallback model here
]

PROMPT = [{"role": "user", "content": "Reply with the word OK and nothing else."}]


async def one(model: str) -> dict:
    t0 = time.perf_counter()
    try:
        resp = await litellm.acompletion(model=model, messages=PROMPT, max_tokens=8, temperature=0)
        ms = (time.perf_counter() - t0) * 1000
        usage = getattr(resp, "usage", None)
        return {
            "model": model,
            "ok": True,
            "ms": ms,
            "prompt_tokens": getattr(usage, "prompt_tokens", None),
            "completion_tokens": getattr(usage, "completion_tokens", None),
            "total_tokens": getattr(usage, "total_tokens", None),
        }
    except Exception as e:
        ms = (time.perf_counter() - t0) * 1000
        return {"model": model, "ok": False, "ms": ms, "error": type(e).__name__}


async def main() -> None:
    results = []
    for model in MODELS:
        for _ in range(5):  # increase for stable percentiles
            results.append(await one(model))
    for model in MODELS:
        rows = [r for r in results if r["model"] == model]
        ok = [r["ms"] for r in rows if r["ok"]]
        errs = [r for r in rows if not r["ok"]]
        p50 = statistics.median(ok) if ok else None
        p95 = statistics.quantiles(ok, n=20)[18] if len(ok) >= 20 else (max(ok) if ok else None)
        print(model)
        print(f"  success={len(ok)}/{len(rows)} errors={[r['error'] for r in errs]}")
        print(f"  latency_ms p50={p50} p95={p95}")
        print(f"  sample={rows[:1]}")


if __name__ == "__main__":
    asyncio.run(main())
```

Run (after setting provider keys in your environment; do not paste keys into docs or commits):

```bash
cd backend
uv run python ../scripts/bench_llm_gateway.py
```

### Results (fill in when run)

| Candidate/config | p50 ms | p95 ms | Success rate | Fallback observed | Token/cost fields present | Notes |
|---|---:|---:|---:|---|---|---|
| LiteLLM `FAST_MODEL` (default) | not captured | not captured | not captured | n/a | verify via usage/logs |  |
| LiteLLM fallback path | not captured | not captured | not captured | not captured | verify via usage/logs | Force primary failure safely |
| Alternative gateway (if tested) | not captured | not captured | not captured | not captured | verify |  |

## Decision summary

- **Adopt LiteLLM** as the in-repo model gateway for routing/fallback/group selection because the codebase already depends on it and it centralizes provider differences.
- **Do not adopt Open-Jev** runtime; keep the typed-decision idea and implement it on LiteLLM logprobs.
- **Next PoC if needed:** benchmark a LiteLLM proxy/gateway deployment vs in-process router for centralized key management, rate limits, and cross-service observability; capture the table above before deciding.
