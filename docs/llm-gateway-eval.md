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
- Selector: `LLM_GATEWAY` in `backend/app/core/config.py`
  (`litellm` default, `custom` opt-in).
- Wiring: `backend/app/infrastructure/ai/litellm_client.py` chooses the
  implementation for `ai_client`; default behavior is unchanged.
- Benchmark: `scripts/bench_llm_gateway.py` (real calls only with `--live`).

What the PoC does:

- OpenAI-compatible chat-completions calls to Groq, OpenRouter, and Gemini
  (Gemini's official OpenAI-compatibility endpoint:
  `https://generativelanguage.googleapis.com/v1beta/openai/`).
- Group aliasing and provider/model resolution from the existing routing tables.
- Ordered fallback across model groups on HTTP errors or empty output.
- Per-call logging of latency, prompt/completion tokens, cached tokens, cost,
  provider, resolved model, and fallback events.
- BYOK keys through the existing contextvar bridge.

What it deliberately does not do yet (why LiteLLM stays the default):

- No connection reuse across calls (the PoC creates an `httpx.AsyncClient` per
  call), no Redis completion cache, no provider cooldown/circuit-breaker, and
  no LiteLLM-style Router policies.
- Naive fallback: it retries the whole group chain even when several groups share
  a provider, so an auth failure on Groq burns multiple attempts.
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
| LiteLLM Router | 513.0 | 1636.2 | 200.2 / 2154.3 | 10/10 | `qwen/qwen3.8-27b` | 22 / 2 | `0.0` (free tier) |
| Custom gateway | 1070.0 | 2107.5 | 793.1 / 2109.0 | 10/10 | `qwen/qwen3.8-27b` | 22 / 2 | `0.0` (free tier) |

Notes:

- The first LiteLLM call included client warm-up (2154.3 ms); it is included in
  the p95 rather than hidden.
- Both gateways returned identical token counts and resolved the same provider
  model. The custom gateway was slower in this run; it does not pool connections.
- No fallback was observed on the normal path (the primary answered every time).
- `cost_usd` is `0.0` because every configured deployment is a free-tier model —
  this is a real zero, not a missing field.

### Forced fallback path (3 calls per gateway)

The primary Groq key was deliberately made invalid; Gemini Flash-Lite was the
fallback. This exercises LiteLLM's own `fallbacks` map and the custom gateway's
ordered fallback loop.

| Candidate | p50 ms | p95 ms | Min / Max ms | Success | Resolved model | Fallback logged |
|---|---:|---:|---:|---:|---|---|
| LiteLLM Router | 1765.3 | 2679.6 | 653.3 / 2781.2 | 3/3 | `gemini-3.5-flash-lite` | `llm_provider_fallback` |
| Custom gateway | 3079.3 | 3094.7 | 2991.2 / 3096.4 | 3/3 | `gemini-3.5-flash-lite` | `llm_provider_fallback` |

Finding: both reach the fallback and return a real answer, but the custom
gateway took ~3 s because it tried three Groq groups before leaving the provider.
LiteLLM's Router went straight to the configured Gemini fallback. This is the
main routing-quality gap the PoC exposes, and it is a fixable one (dedupe
attempts by provider, or let the router own the fallback map).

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
LLM_GATEWAY=custom
```

Leave it unset (or `litellm`) for the production path.

## Decision summary

- **Adopt LiteLLM** as the in-repo model gateway for routing/fallback/group
  selection: it is already the production dependency, its Router fallback was
  measurably faster under forced failure, and it centralizes provider
  differences.
- **Keep the custom gateway as a PoC**, not the default runtime. It proves the
  routing/fallback/observability concept and gives a benchmarkable alternative,
  but it is missing pooling, caching, cooldown, and full platform parity.
- **Do not adopt Open-Jev** runtime; keep the typed-decision idea and implement
  it on LiteLLM logprobs.
- **Next PoC if needed:** fix the custom gateway's provider-dedupe fallback,
  add connection reuse and a circuit breaker, then re-run the same benchmark and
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
