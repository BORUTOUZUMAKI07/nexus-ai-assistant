# LLM Gateway Evaluation (PoC-style)

> Purpose: document how Nexus evaluates LLM gateway/routing choices. This is a small, honest evaluation artifact for the "gateway / routing infrastructure PoC" angle.
>
> **No fabricated benchmark numbers.** Every number below comes from the
> recorded command on the recorded date. Re-run the script in your own
> environment before reusing a number; provider latency moves.

## Scope

Question: what should Nexus use as the model gateway/routing layer for agent and chat workloads?

Candidates considered:

| Option | Role | Status |
|---|---|---|
| LiteLLM (in-project router/groups) | Multi-provider gateway: model groups, provider fallback, request shaping, usage/cost hooks | **Adopted (current)** |
| Direct provider SDKs (OpenAI/Groq/Gemini separately) | No gateway abstraction | Rejected for app runtime (duplicated routing/fallback/cost logic) |
| Open-Jev decision runtime | Typed decision model (not a general LLM gateway) | **Evaluated, not adopted** as a runtime dependency; useful idea reimplemented in-house. See [`upstream-adoption.md`](upstream-adoption.md) |

## Which gateway runs today

- **Default:** `LLM_GATEWAY=litellm`. The in-process LiteLLM Router serves the
  chat/agent path unless the flag is changed.
- `LLM_GATEWAY=custom`: the custom gateway serves chat completions.
- `LLM_GATEWAY=hybrid`: the custom gateway serves first and LiteLLM is the
  fallback, so both implementations are used in one process.
- STT/TTS always route through LiteLLM (the custom and hybrid gateways delegate).
- The API-layer `ResponseCache`/`SemanticResponseCache` sits above the gateway, so
  normal chat caching applies to both.
- Only one `ai_client` is selected per process. The benchmark script runs
  LiteLLM, custom, and hybrid side by side for comparison.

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

## Custom gateway PoC (built and wired)

To evaluate the "replace LiteLLM" question rather than only evaluating LiteLLM
config variants, the repo includes a small custom gateway:

- Implementation: `backend/app/infrastructure/ai/custom_gateway.py`
  (`CustomGatewayService`).
- Hybrid wrapper: `backend/app/infrastructure/ai/hybrid_gateway.py`
  (`HybridGatewayService`) runs the custom gateway first and falls back to
  LiteLLM on failure.
- Selector: `LLM_GATEWAY` in `backend/app/core/config.py`
  (`litellm` default; `custom` and `hybrid` opt-in).
- Wiring: `backend/app/infrastructure/ai/litellm_client.py` chooses the
  implementation for `ai_client`; default behavior is unchanged.
- Benchmark: `scripts/bench_llm_gateway.py` (real calls only with `--live`).

What the PoC does:

- OpenAI-compatible chat-completions calls to Groq, OpenRouter, and Gemini
  (Gemini's official OpenAI-compatibility endpoint:
  `https://generativelanguage.googleapis.com/v1beta/openai/`).
- Group aliasing and provider/model resolution from the existing routing tables.
- One pooled `httpx.AsyncClient` per service instance, so connections are reused
  across calls instead of paying client setup on every request.
- Ordered fallback across model groups on HTTP errors or empty output, with
  provider-aware short-circuiting: a 401/403 or connection failure marks that
  provider exhausted for the current call, so the remaining groups on the same
  provider are skipped rather than retried.
- The same `CircuitBreaker` and `InFlightLimiter` used by LiteLLM, so a group
  that keeps failing is skipped during its cooldown and concurrent calls are
  capped per group.
- Optional bounded in-process cache for deterministic (`temperature == 0`)
  calls, gated by `LLM_GATEWAY_CACHE_ENABLED` (off by default).
- Per-call logging of latency, prompt/completion tokens, cached tokens, cost,
  pricing provenance, provider, resolved model, and fallback events.
- BYOK keys through the existing contextvar bridge.

What it deliberately does not do yet (why LiteLLM stays the default):

- No weighted load balancing, per-deployment RPM/TPM budgets, retry/backoff
  policy, or the rest of the Router policy surface.
- The opt-in cache is process-local (one worker), not a shared Redis cache. The
  API layer already runs `ResponseCache`/`SemanticResponseCache` above the
  gateway, so normal chat traffic is cached for both implementations.
- Does not replace the LiteLLM/instructor structured-output path, and delegates
  STT/TTS to the existing LiteLLM service. It is a gateway/routing PoC, not a
  drop-in full-platform replacement.

## Measured results (real run)

**Run:** 2026-12-09, local Windows development machine, Python 3.12.13.
**Workload:** `fast_chat` (`groq/qwen/qwen3.8-27b`), prompt
"Reply with the single word OK and nothing else.", `max_tokens=8`,
`temperature=0.0`.

Command:

```bash
uv run --project backend python scripts/bench_llm_gateway.py \
  --live --calls 10 --model fast_chat --timeout 60
```

### Normal path (10 calls per gateway)

| Candidate | p50 ms | p95 ms | Min / Max ms | Success | Resolved model | Tokens in/out per call | Cost field |
|---|---:|---:|---:|---:|---|---|---|
| LiteLLM Router | 127.6 | 1142.3 | 93.0 / 1424.3 | 10/10 | `qwen/qwen3.8-27b` | 22 / 2 | `0.0` (pricing known) |
| Custom gateway | 102.5 | 339.6 | 88.4 / 427.5 | 10/10 | `qwen/qwen3.8-27b` | 22 / 2 | `0.0` (pricing known) |

Notes:

- These are one run; provider latency is noisy, so treat small p50 differences as
  directional rather than stable. An earlier run (before connection pooling) had
  the custom gateway at ~1070 ms p50, so the pooling change is the meaningful
  delta here.
- Both gateways returned identical token counts and resolved the same provider
  model.
- No fallback was observed on the normal path (the primary answered every time).
- `cost_usd` is `0.0` because the router registers every deployed model at
  `$0/token` (free tier), and the custom gateway reads that same table. It is a
  real zero, not a missing field; `pricing_known: true` in the logs makes the
  distinction explicit.

### Forced fallback path (3 calls per gateway)

The primary Groq key was deliberately made invalid; Gemini Flash-Lite was the
fallback. This exercises LiteLLM's own `fallbacks` map and the custom gateway's
provider-aware fallback loop.

| Candidate | p50 ms | p95 ms | Min / Max ms | Success | Resolved model | Fallback logged |
|---|---:|---:|---:|---:|---|---|
| LiteLLM Router | 8765.9 | 9662.2 | 7765.5 / 9761.8 | 3/3 | `gemini-3.5-flash-lite` | `llm_provider_fallback` |
| Custom gateway | 7840.7 | 10265.0 | 6916.5 / 10534.4 | 3/3 | `gemini-3.5-flash-lite` | `llm_provider_fallback` + `custom_gateway_provider_skipped` |

Finding: both reach the fallback and return a real answer. In the custom gateway
the first Groq attempt now fails with `provider_exhausted=True`, and the two
remaining Groq groups (`complex_reasoning`, `large_context`) are skipped with
`custom_gateway_provider_skipped` instead of being retried. Both gateways are
dominated by Gemini's response time in this run, so the fallback latency is
roughly comparable rather than a differentiator. The earlier run's "custom spends
~3 s retrying Groq groups" finding is fixed by the provider-aware short-circuit.

## Reproduce it

Provider keys come from `backend/.env` (gitignored) or the process environment.
The script refuses to run without `--live`, and it never prints keys.

```bash
# Normal path
uv run --project backend python scripts/bench_llm_gateway.py \
  --live --calls 10 --model fast_chat --timeout 60

# Fallback path (breaks only the primary Groq key for the measurement)
uv run --project backend python scripts/bench_llm_gateway.py \
  --live --calls 3 --model fast_chat --timeout 90 --force-fallback
```

To wire the PoC into the app for a local comparison:

```bash
# Custom gateway only
LLM_GATEWAY=custom

# Custom primary with LiteLLM fallback (both used)
LLM_GATEWAY=hybrid
```

Leave it unset (or `litellm`) for the production path. The opt-in in-process
cache is off by default; set `LLM_GATEWAY_CACHE_ENABLED=true` to enable it.

## Decision summary

- **Keep LiteLLM as the default** in-repo model gateway for routing/fallback/group
  selection: it is already the production dependency and owns the full Router
  policy surface (load balancing, rate/TPM budgets, retries/backoff) that the
  custom PoC does not implement.
- **Custom gateway is now a credible PoC**, not just a slower reference: pooled
  connections removed the per-call client cost, provider-aware fallback stops
  retrying dead-provider groups, and it shares the same breaker/bulkhead. It is
  still not the default because the remaining Router policies are real
  production requirements, not polish.
- **`LLM_GATEWAY=hybrid`** shows both implementations in one process: custom
  first, LiteLLM on failure. It costs the custom path's latency on every call, so
  it is an experiment rather than a recommended production setting.
- **Do not adopt Open-Jev** runtime; keep the typed-decision idea and implement
  it on LiteLLM logprobs.
- **Next PoC if needed:** add per-deployment RPM/TPM budgets and retry/backoff to
  the custom gateway, move the opt-in cache to Redis for multi-worker runs, then
  compare against a LiteLLM proxy deployment (centralized keys, rate limits,
  cross-service observability) before considering a production switch.

## Sources used for the PoC

- LiteLLM Router/fallback and cost tracking (official docs):
  `https://docs.litellm.ai/docs/proxy/reliability`,
  `https://docs.litellm.ai/docs/completion/token_usage`.
- Gemini OpenAI compatibility (official docs):
  `https://ai.google.dev/gemini-api/docs/openai`.
- Groq and OpenRouter expose OpenAI-compatible `/chat/completions` endpoints;
  the PoC uses those base URLs directly through `httpx`.
