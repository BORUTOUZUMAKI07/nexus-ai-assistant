# Nexus — Resume & Interview Prep

## Resume bullets (pick 3-4 you can defend)

- Built Nexus, a full-stack AI assistant (Next.js + FastAPI) with authenticated chat, streaming responses, RAG/knowledge workflows, tool-enabled agent orchestration, and a PWA install/offline fallback experience.
- Designed backend services with PostgreSQL + Alembic migrations, Redis rate limiting/caching, and Qdrant vector search; implemented safe service-worker caching that excludes API/auth/non-GET/dynamic data.
- Hardened production behavior with JWT/OAuth authentication, request validation/guardrails, tiered rate limiting (Redis Lua scripts with bounded in-process fallback), and observability/health checks.
- Set up CI/CD and deployment workflows (GitHub Actions, Docker/Render, Vercel) and maintained regression coverage with Vitest and Pytest.
- Built an in-house typed-decision layer (`noul` / `choice` / `score`) that reads real model logprobs for closed-set judgements instead of trusting self-reported confidence, and used it to grade whether retrieved passages actually answer a query; evaluated Open-Jev and rejected it as a runtime dependency (GPU/weights/loader cost) while reimplementing the useful core on the existing LiteLLM router.
- Designed a deterministic context assembler (Context Engineering 2.0) that ranks evidence by source/status trust, resolves conflicts, dedupes, enforces a token budget, and emits an auditable trace of selected/dropped items.

## 2-minute demo script (word-for-word)

1. “This is Nexus, a full-stack AI assistant I built with Next.js and FastAPI.”
2. “On the landing page you can see the product flow and install it as a PWA.”
3. “I’ll sign in — the app supports JWT auth and OAuth.”
4. “In chat, responses stream in real time. I can ask a normal question or a document/RAG question, and the backend retrieves context before answering.”
5. “The backend uses Postgres for app data, Redis for rate limiting/cache, and Qdrant for vector search. I also added safe service-worker caching so API/auth data is never cached.”
6. “In settings/admin, you can see the product controls around auth, usage, and operations. CI runs tests/lint/build before deploy.”

## Demandbase (AI platform / DevOps intern) — tailored bullets

Use these when the role emphasizes internal AI agents, LLM gateway/routing, runtime services, and developer enablement. All grounded in this repo.

- Built Nexus as a custom internal-style AI agent platform: a LangGraph-based runtime (planner/router/subagents/tools/critic/synthesizer) with HITL approvals, checkpointed state, bounded retries/timeouts, and fail-closed routing.
- Integrated LiteLLM-backed multi-provider model gateway/routing (Groq/Gemini/OpenRouter) with fast-vs-complex model groups, per-user BYOK, per-run spend/budget guardrails, usage/cost telemetry, and fallback-aware execution.
- Built a full-parity OpenAI-compatible custom gateway behind a config flag: the same `ai_client` surface as the LiteLLM path (chat, streaming, speech-to-text, text-to-speech, token counting) with one shared fallback chain, per-group timeouts, provider-aware short-circuiting, connection pooling, shared circuit breaker/bulkhead, streaming usage accounting, and an opt-in deterministic cache. Then closed the remaining Router-policy gap in-house: weighted deployment selection (Groq primary; Gemini failover-only at weight 0 after a live run showed active spreading inflated p95), sliding-window per-deployment RPM/TPM budgets, and bounded retry/backoff with jitter that honors `Retry-After`. Benchmarked end-to-end with a reproducible script: chat p50 ~100–170 ms across all three gateways on Groq's free tier (hybrid 100, LiteLLM 129, custom 161 in the recorded run; provider jitter dominates at this sample size), STT p50 ~330 ms (LiteLLM 336, custom 331) on distinct fixtures, and TTS byte-identical on the shared edge-tts engine. Also fixed a real LiteLLM STT failure by declaring the `soundfile` dependency its transcription logger imports, and documented the remaining limitation (the opt-in gateway cache is process-local) instead of hiding it.
- Evaluated an external decision-model approach (Open-Jev) and documented a no-adopt decision based on measured quality and operational tradeoffs; implemented a lightweight in-house logprob decision layer instead (see [`upstream-adoption.md`](upstream-adoption.md) and `backend/app/services/confidence/decision.py`).
- Added developer/ops enablement: Docker/Render/Vercel deploys, health checks, CI quality gates (lint/types/tests/e2e/security/LLM eval), OpenTelemetry/LangSmith observability, env-driven config, and Makefile workflows.

## Application / interview story (for this role)

Lead with: “I built Nexus, a custom internal AI agent platform.” Then show:

1. **Agent runtime:** the LangGraph graph (`backend/app/agents/orchestrator/graph.py`) — routing, tool calling, subagents, critic loop, HITL, checkpointing, and failure fallbacks.
2. **LLM gateway/routing:** LiteLLM model groups/fallbacks, fast-vs-complex selection, BYOK, budget ceiling, and cost/usage observability; then the full-parity custom gateway (`backend/app/infrastructure/ai/custom_gateway.py`) with chat + streaming + STT + TTS + token counting, one shared fallback chain when standalone, per-group timeouts, provider-aware fallback, shared breaker/bulkhead, streaming usage accounting, an opt-in cache, Router-style weighted selection + RPM/TPM budgets + retry/backoff (`gateway_policy.py`), and `hybrid` as the default where the custom primary tries one group and LiteLLM is the single fallback owner (plus an opt-in hedge for tail latency). Then measured it end-to-end and recorded the decision in `docs/llm-gateway-eval.md`.
3. **Evaluation mindset (PoC style):** the Open-Jev evaluation (`docs/upstream-adoption.md`) - measured results, operational cost, and a documented adopt/reject decision; then the small in-house logprob decision layer built on the existing gateway.
4. **Developer enablement/ops:** Docker, Makefile, CI gates, health checks, deploy configs, and docs that make the system runnable and diagnosable.

## 5-minute architecture walkthrough

- **Frontend:** Next.js App Router UI, BFF/API routes, TanStack Query, SSE streaming UI.
- **Backend:** FastAPI endpoints, service layer, LangGraph/LangChain orchestration for agent flow.
- **Data:** PostgreSQL (+ pgvector) for app data, Redis for cache/rate limits, Qdrant for vector retrieval, object storage for files.
- **Security:** JWT/OAuth, role-based access, input validation/guardrails, env-based secrets, rate limiting.
- **Ops:** Docker/Render deployment, Vercel frontend, GitHub Actions CI, OpenTelemetry/logging.

## Self-interview (practice)

### 1) "Walk me through the architecture."
The Next.js frontend handles the UI and calls FastAPI APIs. FastAPI authenticates the request, applies rate limits/validation, loads conversation context, and runs an agent workflow (LangGraph) that can retrieve knowledge and call tools. Responses stream back via SSE. Postgres stores app data, Redis handles rate limiting/caching, and Qdrant stores vectors for retrieval.

### 2) "Why this stack?"
Next.js gives a fast product UI and good deployment story. FastAPI gives typed, async Python APIs that fit LLM/tooling workflows. Postgres is reliable for relational data, Redis is good for fast counters/cache, and Qdrant is purpose-built for vector search.

### 3) "Tell me about a real bug/tradeoff."
Pick one you actually fixed:
- **PWA cache safety:** A naive service worker can cache private/dynamic data. I limited caching to static assets and offline fallback; API/auth/non-GET/streaming/dynamic data are network-only.
- **Rate limiting:** Needed correctness and low latency. Used Redis Lua token bucket for high-volume paths and sliding window for strict auth windows, with bounded in-process fallback when Redis is unavailable (fail closed for sensitive paths).
- **CI/layout drift:** A UI layout change (OAuth moved below sign-in form) broke a test that asserted old order; fixed the test to match intended UX and re-ran checks.

### 4) "How did you handle auth/security?"
JWT-based auth with OAuth support, protected routes, server-side validation, env-managed secrets, rate limits on sensitive endpoints, and no secrets committed to the repo. I’d also mention least-privilege and audit/logging where applicable.

### 5) "Did you use AI?"
Yes, as a development accelerator for scaffolding, debugging, and cleanup. I reviewed changes, ran tests/lint/type checks, and made/validated the architecture and product decisions. I can explain the code and tradeoffs.

### 6) "What would you improve next?"
Stronger end-to-end test coverage, clearer SLO/alerting dashboards, more evaluation/quality gates for agent outputs, and tighter cost/performance budgets for LLM/tool calls.

### 7) "You mentioned Jev-style decisions - what does that mean?"
Open-Jev returns typed decisions (`choice` / `noul` / `score`) as probabilities without generating an answer, but it needs pinned Qwen base weights, a LoRA + decision-head loader, and a GPU serving path. I evaluated it and rejected it as a runtime dependency. Instead I implemented the useful core in `services/confidence/decision.py`: ask the model for one label from a closed set, read the per-token logprobs, match the candidate labels, and renormalise that mass into a distribution. A score question collapses to an expected value in 0..1. The key design rule is that a probability only exists when a real distribution was read - a deterministic rule returns a label with `probability = None`, so a heuristic can never be laundered into a confident-looking 0.93. If logprobs are unavailable or fewer than two labels match, the layer returns `None` rather than guessing.

### 8) "Why does retrieval need a decision layer at all?"
Similarity search answers "is this about the same subject", not "does this answer the question". A passage about the wrong version or edition scores well at every stage. I use the `score` decision to grade the leading chunks and drop one only when a measured distribution puts it below the threshold; if the decision is unavailable, the chunk is kept, because losing evidence is worse than citing something redundant.

## Topics to be ready to whiteboard

- Request lifecycle for one chat message.
- RAG flow: ingest -> chunk/embed -> store -> retrieve -> answer.
- Rate-limit design and failure modes.
- PWA service worker strategy (what is cached vs never cached).
- A migration/deploy issue and how to verify DB version safely.
