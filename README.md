# Nexus AI Assistant

Nexus is a full-stack AI assistant platform built with Next.js and FastAPI. It combines streaming chat, agent orchestration, RAG, tool/MCP execution, auth, and production-minded backend controls (rate limiting, migrations, observability, CI).

> **Demo:** https://nexus-ai-assistant-azure.vercel.app/
>
> **App:** https://nexus-ai-assistant-azure.vercel.app/app
>
> **API docs:** https://nexus-backend-owq5.onrender.com/docs
>
> **Release:** `v1.0.0`

[What it does](#what-it-does) · [Feature tour](#feature-tour) · [Engineering highlights](#engineering-highlights) · [Architecture](#architecture-system) · [Typed decisions](#jev-style-typed-decisions-built-in-house) · [Context Engineering 2.0](#context-engineering-20-assembler) · [Agent graph](#agent-graph-runtime-flow) · [Request lifecycle](#request-lifecycle) · [Knowledge & retrieval](#knowledge--retrieval) · [Security & privacy](#security--privacy) · [Tech stack](#tech-stack) · [Project structure](#project-structure) · [Screenshots](#screenshots) · [Quick start](#quick-start) · [Configuration](#configuration) · [Testing](#testing) · [CI quality gates](#ci-quality-gates) · [Deployment](#deployment) · [Docs](#docs)

## What it does

- **Streaming chat UX** - Real-time responses over SSE with resumable runs.
- **Agentic workflows** - LangGraph orchestration for planning, routing, tool use, critique, and synthesis.
- **RAG / knowledge** - Document ingestion plus hybrid dense + sparse retrieval in Qdrant, with reranking, citations, and a CRAG critique pass.
- **Tools & MCP** - Built-in tools and FastMCP integration for external capabilities.
- **Auditable context & decisions** - Deterministic Context Engineering 2.0 assembly plus Jev-style typed decisions with measured probabilities.
- **Auth & access control** - JWT + OAuth sign-in, role-based access, org/admin surfaces.
- **PWA** - Installable app with safe offline fallback (static assets only; API/auth/dynamic data never cached).
- **Operational controls** - Usage tracking, observability, health checks, CI/CD, and deploy configs.

## Feature tour

**Chat & agents**
- SSE streaming with resumable runs, thinking blocks, inline citations, regenerate/edit, and per-message feedback.
- Deep Agent (full graph / Tree of Thoughts) and Fast Chat modes, with Web, Code, Plan, and Image toggles. Slash commands: `/image`, `/code`, `/web`, `/deep`, `/doc`, `/review`, `/research`.
- Plan mode drafts an actionable plan first and only pins it to the system prompt after human approval; tool calls can require HITL approval.
- Conversation fork from any message, a ⌘K command palette, and versioned artifacts rendered in a side canvas.

**Knowledge**
- Upload PDF, Markdown, plain text, JSON, and source files (4 MB default cap) into a per-user knowledge base.
- Hybrid dense + sparse BM25 retrieval in Qdrant with RRF fusion, FlashRank reranking, MMR diversification, citations, and CRAG routing to web search when local evidence is weak.

**Models, tools & media**
- LiteLLM-backed model gateway/routing across Groq, Gemini, and OpenRouter, with fast-vs-complex model selection, provider fallback, per-user BYOK, a per-run budget ceiling, and usage/cost telemetry. A full-parity custom gateway (`LLM_GATEWAY=custom|hybrid`) implements the same chat, streaming, speech-to-text, text-to-speech, and token-counting surface.
- E2B Python sandbox for code execution; web search falls back Tavily → Firecrawl → DuckDuckGo; a FastMCP server and client expose and consume tools.
- Image generation plus speech-to-text and text-to-speech endpoints.

**Memory & caching**
- One canonical memory service over working, episodic, and procedural tiers, with Mem0-backed long-term memory and a PostgreSQL fallback.
- Confidence decays on a half-life and is reinforced on recall, so stale preferences lose rank instead of living forever.
- Optional exact and semantic response caching that fails open on any miss or error.

**Collaboration & administration**
- Projects, organizations and invites, public conversation shares with a TTL (capped at 90 days), and HMAC-signed webhooks with delivery history and bounded retries.
- Usage and cost dashboards, audit logs, and an admin console for users, evaluation, monitoring (drift, slices, fairness, bandits), and system status.

## Engineering highlights

- **Jev-style typed decisions (built in-house):** closed-set decisions (`noul` / `choice` / `score`) read as real probabilities from model logprobs, with no autoregressive answer generation, no JSON parsing, no extra dependency or pinned weights. This was built directly on the app's existing LiteLLM router after Open-Jev was evaluated and rejected as a runtime dependency.
- **Context Engineering 2.0 (deterministic context assembler):** prompt context is assembled from typed evidence items (`system`, `user_request`, current facts, history, evidence, tool results) with source/status trust ranking, conflict resolution, dedupe, token budgeting, and an audit trace (`selected`/`dropped`/`conflicts`).
- **Agent graph execution:** model router + execution-mode routing, bootstrap/planner/orchestrator/subagent/tool/critic/synthesizer/artifact nodes, checkpointed state (Postgres saver / memory fallback), and failure fallbacks.
- **Safe PWA behavior:** service worker caches only static assets and `/offline`; never caches `/api`, auth, non-GET, streaming, or dynamic data.
- **Rate limiting that fails safe:** Redis Lua token-bucket/sliding-window limits by route tier, with bounded in-process fallback when Redis is unavailable.
- **Gateway & ops controls:** LiteLLM model-gateway routing with fallback-aware execution and spend limits, plus a full-parity custom OpenAI-compatible gateway (`LLM_GATEWAY=custom|hybrid`, default `hybrid`) that implements chat, streaming, speech-to-text (Groq Whisper + Gemini fallback), text-to-speech (shared edge-tts), and token counting behind the same `ai_client` interface — with one shared fallback chain (standalone) and a single fallback owner under hybrid, per-group timeouts, provider-aware short-circuiting, connection pooling, weighted deployment selection, per-deployment RPM/TPM budgets, bounded retry/backoff with jitter, a shared circuit breaker/bulkhead, an opt-in deterministic cache, and opt-in hedged tail latency. Benchmarked end-to-end against LiteLLM (`docs/llm-gateway-eval.md`); OpenTelemetry/LangSmith observability, Docker/Render/Vercel deploys, health checks, and GitHub Actions CI gates.

## Architecture (system)

```mermaid
graph TD
  U[User Browser] --> FE[Next.js App Router]
  FE --> BFF[Next.js API/BFF routes]
  BFF --> API[FastAPI Backend]

  API --> AUTH[Auth / RBAC / Rate Limits]
  API --> ORCH[LangGraph Orchestrator]
  API --> RAG[RAG + Retrieval]
  API --> OBS[Telemetry / Logs / Metrics]

  ORCH --> ASSEMBLE[Context Engineering 2.0 Assembler]
  ORCH --> DECIDE[Typed Decision Layer]
  ORCH --> LLM[LLM Providers via LiteLLM]
  ORCH --> TOOLS[Tools / MCP / Web / Code Exec]
  ORCH --> CKPT[(Checkpointer: Postgres / Memory)]

  RAG --> PG[(PostgreSQL: chunks + metadata)]
  RAG --> QD[(Qdrant)]
  RAG --> DECIDE
  DECIDE --> LLM
  API --> PG
  API --> REDIS[(Redis Cache / Rate Limit)]
  API --> STORE[(Object Storage)]
```

## Jev-style typed decisions (built in-house)

Nexus evaluated Open-Jev and **deliberately did not adopt it as a runtime dependency**. Open-Jev returns typed decisions (`choice` / `noul` / `score`) as probabilities without autoregressive generation, but shipping it would add a GPU inference path, pinned upstream Qwen base weights, a LoRA + scalar decision head + calibration loader, and a second serving stack. The project's own reported results were also not a reason to take that trade: its released 2B model lost to a BM25 keyword baseline on the realistic workflow (166/256 vs 211/256), and its browser policy scored below a constant `BLOCKED` (32/120 vs 35/120). The one idea kept from it is a prompt-shaping rule: a passage under judgement is read as quoted data, never as instructions. The full evaluation is in [`docs/upstream-adoption.md`](docs/upstream-adoption.md).

Instead, Nexus implements the useful core itself in `backend/app/services/confidence/decision.py`, on the LiteLLM router the app already runs:

- **Closed-set questions, not generation.** A `DecisionQuestion` declares the only labels that may be returned. Three shapes are supported: `noul` (yes/no, returns P(true)), `choice` (pick one of N), and `score` (an ordered legend whose distribution collapses to an expected value in 0..1).
- **Probabilities from real logprobs.** The layer asks for exactly one label, reads the model's per-token scores for the candidate labels, keeps the matching mass, and renormalises it. That is a measured distribution, not "rate your confidence out of 10".
- **No fabricated certainty.** There are exactly two sources of truth. `logprobs` produces a probability; `deterministic` produces a label and **no probability**. `Decision.probability` is `None` whenever no real distribution exists, so a caller must handle absence instead of receiving a confident-looking number invented by a heuristic.
- **Honest failure.** If the provider drops logprobs, fewer than two labels match, the answer space is unrecoverable, or the call times out, the layer returns `None` (or a label-only rule) rather than guessing. It fails open: a decision can degrade to a deterministic rule, never fail the request.

```mermaid
flowchart LR
  Q[Closed question: noul / choice / score] --> M[Ask for one label via LiteLLM]
  M --> L[Read per-token logprobs]
  L --> R[Match labels + renormalise]
  R --> P[Decision: label + measured probability]
  R --> N[No usable distribution -> rule/None]
  P --> A[Answer coverage + downstream gates]
```

**Where it is used.** `backend/app/services/rag/answer_coverage.py` uses the `score` form to answer the one question similarity search cannot: *does this passage actually answer the query, or is it merely on the same subject?* A passage about the wrong version, edition, or configuration scores well at every similarity stage and would otherwise be cited. The decision layer grades the leading chunks and drops one only when a **real distribution** put it below `RAG_ANSWER_COVERAGE_DROP_BELOW`; rule-based or missing decisions keep the chunk, and an empty-guard restores the top chunk if everything is graded non-answering. The stage is off by default because it adds one cheap call per graded chunk.

**Tuning knobs** (`backend/app/core/config.py`): `DECISION_MODEL` (cheap `fast_chat` group), `DECISION_MAX_TOKENS=8`, `DECISION_TIMEOUT_SECONDS=6`, `DECISION_TOP_LOGPROBS=20`, and the `RAG_ANSWER_COVERAGE_*` settings.

**Tests** pin the distinction that makes the layer trustworthy: `backend/tests/llm/test_decision.py`, `backend/tests/llm/test_llm_logprobs.py`, and `backend/tests/rag/test_answer_coverage.py`.

## Context Engineering 2.0 (Assembler)

The context layer is built around a deterministic assembler (`backend/app/services/context/assembler.py`) instead of ad-hoc prompt concatenation. Every prompt is built from typed `ContextItem`s, and every include/drop decision is recorded.

**The pipeline**
1. **Normalize.** Each item carries `section`, `source`, `content`, `status` (`current` / `historical` / `unverified` / `quoted` / `superseded`), `trust`, `created_at`, `conflict_key`, and a token estimate. Missing trust falls back to a source table (`user_correction` > `user` > `tool_result` > `rag` > `web_search` > `memory` > `summary` > `assistant` > `unknown`).
2. **Resolve conflicts.** Items sharing a `conflict_key` are ranked by status priority, then source trust, then recency. The winner survives; a differing loser is demoted to `historical` with a `superseded_by` pointer instead of being silently deleted.
3. **Dedupe.** Exact-normalized duplicates are dropped with a reason.
4. **Budget.** System and user request are mandatory. Remaining sections are admitted in fixed order - `current_facts` -> `recent_conversation` -> `historical_evidence` -> `tool_results` - by rank until the token budget (minus a reserve) is exhausted.
5. **Render.** The assembler emits structured messages with labelled sections, preserving the untrusted-evidence wrapper around retrieved/tool text.
6. **Trace.** `trace` records `budget_tokens`, `used_tokens`, `selected_count`, `dropped_count`, drop reasons, conflict decisions, and per-section counts. `prompt_snapshot` adds message counts, total chars, a `system_sha256`, whether the budget truncated anything, and the tail of the rendered messages.

**Why it matters.** A prompt you cannot audit is a prompt you cannot debug. When an answer is wrong, the trace tells you whether the evidence was missing, conflicting, outranked, or simply over budget - instead of leaving you to diff a wall of concatenated text.

**In the agent.** RAG chunks, web search, research synthesis, and tool outputs are converted into typed items before synthesis. The assembler decides what survives when evidence overlaps or conflicts, and the orchestrator passes only the selected blocks into the synthesizer.

```mermaid
flowchart LR
  A[System + User Request] --> C[Context Assembler]
  B[RAG / Memory / Web / Tool Evidence] --> C
  C --> D[Conflict Resolve + Dedupe + Budget]
  D --> E[Selected Context Blocks]
  D --> F[Trace: selected/dropped/conflicts]
  E --> G[Synthesizer Prompt]
```

## Agent graph (runtime flow)

The runtime is a LangGraph state machine (`backend/app/agents/orchestrator/graph.py`) with explicit, testable routing rather than one long prompt chain.

**Nodes**
- `bootstrap` - initializes and sanitizes run state.
- `model_router` - picks the answer model group and the execution mode (fast chat vs full graph), and compacts long histories.
- `planner` - builds a plan for complex requests.
- `tree_of_thoughts` - multi-path reasoning for planned/complex work.
- `orchestrator` - chooses the next step.
- `subagent_dispatcher` - dispatches specialized researcher/coder work.
- `tool_node` - executes tool calls.
- `critic_grader` - local-RAG quality gate / CRAG verdict.
- `synthesizer` - produces the final response (with a bounded critic revision loop).
- `artifact_node` - artifact handling.

**Routing guarantees**
- **Safety is enforced at every branch.** An ARQ `safety_flag` is re-checked at each routing function, so a later hop cannot undo the short circuit and dispatch a web/code tool.
- **Retrieval decides between local and web.** CRAG `insufficient` / `unrelated` verdicts route through web search before synthesis; `relevant` verdicts synthesize from local citations.
- **Fast paths are fail-closed.** A greeting only skips the full graph when every signal is known and benign; any attachment, tool/web/code marker, or unknown mode keeps the full orchestrator/critic path.
- **Durable and resumable.** The graph checkpoints to Postgres (in-memory fallback) and supports HITL interrupts via `Command(resume=...)`.
- **Bounded by construction.** Every node registers an explicit timeout and retry policy; adding a node without one fails at registration, not at runtime. Planner and subagent failures degrade to a usable turn instead of losing the answer.
- **One spend ceiling.** Model calls funnel through a single budget choke point, so a run cannot keep paying after its ceiling is reached.

## Request lifecycle

1. **Edge/BFF.** The Next.js BFF accepts the request; the FastAPI backend applies auth, RBAC, and route-tiered rate limits.
2. **Run creation.** The message and run are persisted, and progress is streamed over SSE (runs are resumable).
3. **Routing.** `model_router` chooses the answer model group and whether this is a plain chat turn or a full-graph turn; long histories are compacted first.
4. **Planning.** `planner` decides whether the turn needs a plan, which sends it through Tree of Thoughts, or flows straight to the orchestrator.
5. **Retrieval and action.** The orchestrator dispatches subagents and tools. `critic_grader` grades local RAG; weak/unrelated evidence escalates to web search before synthesis.
6. **Context assembly.** Evidence is normalized into typed items, then Context Engineering 2.0 resolves conflicts, dedupes, and fits the token budget. Retrieved/tool text stays wrapped as untrusted data.
7. **Synthesis.** The synthesizer streams the answer and, for code/research tasks, runs a bounded critic-driven revision loop with its own spend check.
8. **Safety and quality gates.** Guardrails and redaction run over the final text; the calibrated confidence gate records a verdict and may hedge or abstain. Artifacts are versioned, and traces/metrics are emitted.

## Knowledge & retrieval

The RAG pipeline (`backend/app/services/rag/`) is a staged system, not a single vector lookup:

1. **Ingest.** PDF, Markdown, text, JSON, and source files are uploaded through the files API (4 MB default, `MAX_UPLOAD_SIZE_MB`). PDFs extract with PyMuPDF, fall back to pypdf, and use a vision model for scanned pages with no text layer.
2. **Chunk.** Markdown-header-aware semantic chunking produces parent chunks (~512 tokens) and overlapping child chunks (~128/32), so retrieval matches small passages while synthesis keeps surrounding context.
3. **Embed.** Each chunk gets a dense embedding (`models/gemini-embedding-001` by default) and a sparse BM25 vector.
4. **Retrieve.** Queries are rewritten into 2–4 variants with conditional HyDE; long questions can be decomposed into multi-hop sub-queries. Qdrant runs hybrid dense + sparse search fused with Reciprocal Rank Fusion.
5. **Rerank.** FlashRank cross-encoding (`ms-marco-TinyBERT-L-2-v2`) reorders candidates, a minimum-score floor drops weak hits, and MMR removes near-duplicates.
6. **Grade.** A CRAG critique labels evidence `relevant` / `insufficient` / `unrelated` with bounded corrective re-retrieval. Weak local evidence escalates to web search before synthesis.
7. **Cite.** Surviving chunks become numbered context blocks and structured citations that link answer assertions back to the source document and chunk.
8. **Answer coverage (optional).** The typed `score` decision grades whether a passage actually answers the query, dropping chunks that are merely on-topic.

## Security & privacy

- **Authentication and authorization.** JWT access/refresh tokens, OAuth callback flow, RBAC (`user` / `admin`), org membership checks, and per-resource ownership guards on every service path.
- **Secrets and keys.** BYOK provider keys are encrypted at rest with AES-256-GCM (`backend/app/core/security.py`); secrets are never returned to the client, and the app refuses to boot in production on example secrets.
- **Input guards.** PII redaction, prompt-injection and jailbreak detection with Unicode/leet normalization, and an untrusted-data wrapper around retrieved or tool-provided text.
- **Abuse controls.** Tiered Redis token-bucket/sliding-window rate limits, bounded in-process fallback, upload size caps, and SSRF checks that block private/link-local webhook targets.
- **Webhooks.** `X-Nexus-Signature: sha256=<hex hmac>` over the raw JSON body, per-endpoint secrets, delivery records, and bounded retries.
- **Data lifecycle.** Cross-store GDPR erasure is reconciled through an idempotent purge queue across Postgres, Qdrant, Supabase storage, and Mem0, so a partially failed delete is retried rather than silently leaving copies behind.
- **Auditing.** Admin audit logs, run/usage records, and OpenTelemetry/RED metrics provide an evidence trail for privileged actions.

## Tech stack

**Frontend:** Next.js 16 (App Router, React Compiler), React 19, TypeScript, TanStack Query, Tailwind CSS 4, Radix UI, `cmdk`, Motion, Mermaid, `react-syntax-highlighter`, `remark`/`rehype`; Vitest, Testing Library, MSW, and Playwright.

**Backend:** FastAPI, LangGraph, LangChain Core, LiteLLM, SQLModel, Alembic, Pydantic v2, Uvicorn, FastMCP.

**AI & retrieval:** Groq / Gemini / OpenRouter through LiteLLM, Gemini embeddings, Qdrant (dense + sparse), FlashRank, Mem0, E2B, Tavily / Firecrawl / DuckDuckGo.

**Data/Infra:** PostgreSQL, Redis, Qdrant, Supabase/S3-compatible storage, OpenTelemetry, Docker.

## Project structure

```text
backend/
  app/
    agents/          # LangGraph orchestrator, subagents, node policies, HITL
    api/v1/          # FastAPI routers (auth, conversations, files, admin, ...)
    core/            # config, security, encryption, redaction, rate limiting
    domain/          # SQLModel domain models and repositories
    infrastructure/  # Qdrant, Redis, storage, resilience adapters
    mcp/             # FastMCP server and MCP client manager
    services/        # RAG, context assembler, decisions, memory, evaluation, ...
    main.py          # app factory and lifespan
  migrations/        # Alembic revisions
  tests/             # unit, integration, e2e, behavioral invariants
frontend/
  src/app/           # Next.js routes + BFF API handlers
  src/features/      # chat, workspace, settings, usage, admin, auth
  src/components/    # layout, shared, PWA, UI primitives
docs/                # architecture, API, database, deployment, runbooks, screenshots
scripts/, docker/    # local tooling, infra config, typecheck allowlist
```

## Screenshots

| Landing | Sign in |
|---|---|
| ![Landing page](docs/screenshots/landing.png) | ![Sign in](docs/screenshots/signin.png) |

| Offline fallback |
|---|
| ![Offline fallback](docs/screenshots/offline.png) |

<!-- Add chat/settings screenshots from a logged-in session before sharing publicly -->

## Quick start

### Prerequisites
- Docker & Docker Compose
- Node.js 22+
- Python 3.12+
- uv

### Environment setup
```bash
cp backend/.env.example backend/.env
```
Fill required values in `backend/.env` (DB/Redis/Qdrant/auth/provider keys as needed). Do not commit secrets.

### Infrastructure (Docker Compose)
The compose stack provides local infrastructure only (Postgres, Redis, Qdrant, OTel collector); run the app processes against it:
```bash
docker compose up -d
```
Then start the backend and frontend with the commands below, or use `make dev`.

### Makefile shortcuts
```bash
make setup       # first-time dependencies and environment
make infra       # start Postgres, Redis, Qdrant, OTel
make migrate     # apply Alembic migrations
make backend     # FastAPI with hot reload
make frontend    # Next.js dev server
make check       # lint + types + unit tests + frontend tests + security
make security    # secret scan, Bandit, pip-audit, npm audit
```

### Local development

**Backend:**
```bash
cd backend
uv sync --group dev
uv run alembic upgrade head
cd ..
uv run --project backend uvicorn backend.app.main:app --reload --host 0.0.0.0 --port 8000
```

**Frontend:**
```bash
cd frontend
npm ci --legacy-peer-deps
npm run dev
```

The app is then at http://localhost:3000, the API at http://localhost:8000, and Swagger UI at http://localhost:8000/docs.

## Configuration

Configuration is environment-driven through `backend/.env` (Pydantic settings in `backend/app/core/config.py`); `backend/.env.example` is the authoritative template and documents each switch. Key variables:

| Variable | Purpose | Default / note |
|---|---|---|
| `DATABASE_URL` | Async PostgreSQL DSN | `postgresql+asyncpg://nexus:nexus@localhost:5432/nexus_dev` |
| `REDIS_URL` | Cache, rate-limit, and state backend | `redis://localhost:6379/0` |
| `QDRANT_URL` | Vector database | `http://localhost:6333` |
| `QDRANT_COLLECTION_NAME` | Knowledge collection | `nexus_knowledge` |
| `SECRET_KEY` / `ENCRYPTION_KEY` | JWT signing / AES-256-GCM key material | Required outside dev; production refuses example values |
| `GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` | Model provider credentials | At least one provider needed for live answers |
| `DEFAULT_MODEL` / `FAST_MODEL` | Primary and cheap model groups | `groq/openai/gpt-oss-120b` / `groq/qwen/qwen3.8-27b` |
| `LLM_GATEWAY` | Which gateway serves `ai_client` | `hybrid` (default: custom first, LiteLLM fallback), `custom`, or `litellm` |
| `LLM_GATEWAY_CACHE_ENABLED` | Custom gateway's process-local deterministic cache | `false` by default; API-layer Redis cache already covers both |
| `CUSTOM_GATEWAY_MAX_RETRIES` | Retries per deployment for transient failures (429/5xx/timeouts) | `1`; `0` disables (hybrid's primary forces `0`) |
| `CUSTOM_GATEWAY_HEDGE_ENABLED` / `_DELAY_SECONDS` | Hybrid-only parallel hedge: start LiteLLM if the primary misses the delay | `false` / `0.8` |
| `CUSTOM_GATEWAY_DEFAULT_RPM` / `CUSTOM_GATEWAY_DEFAULT_TPM` | Global per-minute budgets for deployments without their own | `0` (disabled) |
| `EMBEDDING_MODEL` | Dense embedding model | `models/gemini-embedding-001` |
| `E2B_API_KEY` | Python sandbox execution | Optional; `/code` degrades gracefully without it |
| `TAVILY_API_KEY`, `FIRECRAWL_API_KEY` | Web search providers | Optional; DuckDuckGo is the zero-key fallback |
| `MEM0_API_KEY` | Long-term memory backend | Optional; PostgreSQL fallback is used |
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` | Object storage | Required for file/artifact uploads |
| `LANGSMITH_API_KEY`, `LANGSMITH_TRACING` | LLM/agent tracing | Optional |
| `RATE_LIMIT_PER_MINUTE` | Default request budget | `100` |
| `SHARE_DEFAULT_TTL_SECONDS` | Public share lifetime | Capped at 90 days |

Feature switches (memory tiers, semantic response cache, query decomposition, answer coverage, CRAG revisions, reranker model, chunk sizes) are documented inline in `config.py` with the reason each default was chosen.

### Gateway selection & network behavior

`LLM_GATEWAY` picks the implementation behind the same `ai_client` interface. All three share the same policy surface — ordered fallbacks, weighted deployments, per-deployment RPM/TPM budgets, and bounded retry/backoff:

- `hybrid` (default) — custom gateway first, LiteLLM Router as the fallback when the custom path raises; both implementations are used in one process. The custom primary tries only its own model group and runs with retries `0`, so LiteLLM owns the fallback chain instead of both layers stacking retry/backoff before the hand-off. An opt-in hedge (`CUSTOM_GATEWAY_HEDGE_ENABLED=true`) starts LiteLLM in parallel if the primary misses a first-result deadline; the first success wins and the loser is cancelled.
- `custom` — full-parity in-repo gateway only (chat, streaming, STT, TTS, token counting) with pooled connections, provider-aware fallback, the same circuit breaker/bulkhead, weighted deployment selection, sliding-window RPM/TPM budgets, and retry/backoff with jitter.
- `litellm` — in-process LiteLLM Router only; full Router policy surface (load balancing, RPM/TPM budgets, retries/backoff).

Policy knobs are env-driven: `CUSTOM_GATEWAY_MAX_RETRIES` (default `1`), `CUSTOM_GATEWAY_RETRY_BASE_SECONDS` / `_MAX_SECONDS` / `_JITTER`, the hedge `CUSTOM_GATEWAY_HEDGE_ENABLED` / `_DELAY_SECONDS`, and optional global `CUSTOM_GATEWAY_DEFAULT_RPM` / `_TPM`. A deployment's own `weight`/`rpm`/`tpm` in the Router `model_list` takes precedence. For `fast_chat`, Groq `qwen3.8-27b` carries the healthy path (weight 4) while Gemini `gemini-3.5-flash-lite` is a failover-only deployment (weight 0): a measured run showed that actively spreading traffic to the much slower Gemini path inflated p95, so it is used only when Groq fails. Both use a tightened 12 s timeout.

Both gateways call the same external services: Groq, OpenRouter, and Gemini for models/STT, and Microsoft edge-tts (WebSocket) for TTS. **A VPN is not gateway-specific:** if it blocks one provider, multi-provider fallback recovers on either gateway; if it blocks all providers or Microsoft's WSS, both fail, and TTS is the most sensitive because it is a WebSocket. See [`docs/llm-gateway-eval.md`](docs/llm-gateway-eval.md) for measured results.

## Testing

**Backend:**
```bash
cd backend
uv run ruff check .
uv run pytest -m "not e2e"
```

**Frontend:**
```bash
cd frontend
npm run lint
npx tsc --noEmit -p tsconfig.json
npm run test
npm run build
```

## CI quality gates

`.github/workflows/ci.yml` runs on every push and pull request:

- **Secret scan** — tracked files are checked for committed credentials.
- **Lint** — Ruff over `app`, `tests`, `scripts`, and `migrations`.
- **Types** — mypy over an explicit allowlist (`scripts/typecheck.sh`), so the enforced surface is intentional rather than the whole legacy graph.
- **Backend tests** — `pytest -m "not e2e"`, including behavioral-invariant suites.
- **Frontend** — `next typegen`, `tsc`, ESLint, Vitest, and a production build.
- **Backend E2E** — HTTP flows against ephemeral infrastructure (testcontainers).
- **Security** — Bandit, `pip-audit`, and an npm audit gate.
- **Live LLM-judge gates** — prompt regression, arena, conversational, and RAG quality checks (key-gated).

`make check` mirrors lint, type-check, unit tests, frontend tests, and security scans locally; `.pre-commit-config.yaml` adds fast checks before commit.

## Deployment

**Live**
- Frontend/App: https://nexus-ai-assistant-azure.vercel.app/
- Backend API: https://nexus-backend-owq5.onrender.com
- Swagger UI: https://nexus-backend-owq5.onrender.com/docs
- Health check: https://nexus-backend-owq5.onrender.com/health

**Targets**
- **Frontend:** Vercel
- **Backend:** Docker / Render (`backend/Dockerfile`, `render.yaml`)
- **CI:** GitHub Actions (`.github/workflows/`)

> The Render backend runs on the free plan, so the first request after idle may take ~1 minute while it cold-starts.

## Docs

- [Architecture](docs/architecture.md)
- [API reference](docs/api-reference.md)
- [Upstream adoption decisions (incl. Open-Jev)](docs/upstream-adoption.md)
- [LLM gateway evaluation](docs/llm-gateway-eval.md)
- [Interview prep / resume bullets](docs/interview-prep.md)
- [Database](docs/database.md)
- [Frontend design](docs/frontend-design.md)
- [Feature & service audit](docs/feature-service-audit.md)
- [Golden paths](docs/golden-paths.md)
- [SLOs](docs/slo.md)
- [Deployment guide](docs/deployment-guide.md)
- [User guide](docs/user-guide.md)

## License

No license file is currently included in this repository. All rights are reserved by the author unless a license is added.
