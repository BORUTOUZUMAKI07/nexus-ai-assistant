# Nexus AI Assistant

Nexus is a full-stack AI assistant platform built with Next.js and FastAPI. It combines streaming chat, agent orchestration, RAG, tool/MCP execution, auth, and production-minded backend controls (rate limiting, migrations, observability, CI).

> **Demo:** https://nexus-ai-assistant-azure.vercel.app/  
> **App:** https://nexus-ai-assistant-azure.vercel.app/app  
> **Release:** `v1.0.0`

[What it does](#what-it-does) · [Engineering highlights](#engineering-highlights) · [Architecture](#architecture-system) · [Typed decisions](#jev-style-typed-decisions-built-in-house) · [Context Engineering 2.0](#context-engineering-20-assembler) · [Agent graph](#agent-graph-runtime-flow) · [Request lifecycle](#request-lifecycle) · [Tech stack](#tech-stack) · [Screenshots](#screenshots) · [Quick start](#quick-start) · [Testing](#testing) · [Deployment](#deployment) · [Docs](#docs)

## What it does

- **Streaming chat UX** - Real-time responses over SSE with resumable runs.
- **Agentic workflows** - LangGraph orchestration for planning, routing, tool use, critique, and synthesis.
- **RAG / knowledge** - Document ingestion + semantic retrieval using Postgres/pgvector and Qdrant.
- **Tools & MCP** - Built-in tools and FastMCP integration for external capabilities.
- **Auditable context & decisions** - Deterministic Context Engineering 2.0 assembly plus Jev-style typed decisions with measured probabilities.
- **Auth & access control** - JWT + OAuth sign-in, role-based access, org/admin surfaces.
- **PWA** - Installable app with safe offline fallback (static assets only; API/auth/dynamic data never cached).
- **Operational controls** - Usage tracking, observability, health checks, CI/CD, and deploy configs.

## Engineering highlights

- **Jev-style typed decisions (built in-house):** closed-set decisions (`noul` / `choice` / `score`) read as real probabilities from model logprobs, with no autoregressive answer generation, no JSON parsing, no extra dependency or pinned weights. This was built directly on the app's existing LiteLLM router after Open-Jev was evaluated and rejected as a runtime dependency.
- **Context Engineering 2.0 (deterministic context assembler):** prompt context is assembled from typed evidence items (`system`, `user_request`, current facts, history, evidence, tool results) with source/status trust ranking, conflict resolution, dedupe, token budgeting, and an audit trace (`selected`/`dropped`/`conflicts`).
- **Agent graph execution:** model router + execution-mode routing, bootstrap/planner/orchestrator/subagent/tool/critic/synthesizer/artifact nodes, checkpointed state (Postgres saver / memory fallback), and failure fallbacks.
- **Safe PWA behavior:** service worker caches only static assets and `/offline`; never caches `/api`, auth, non-GET, streaming, or dynamic data.
- **Rate limiting that fails safe:** Redis Lua token-bucket/sliding-window limits by route tier, with bounded in-process fallback when Redis is unavailable.
- **Production hygiene:** Alembic migrations, env-based config, OpenTelemetry hooks, Docker/Render/Vercel deploy setup, and GitHub Actions CI gates.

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

  RAG --> PG[(PostgreSQL + pgvector)]
  RAG --> QD[(Qdrant)]
  RAG --> DECIDE
  DECIDE --> LLM
  API --> PG
  API --> REDIS[(Redis Cache / Rate Limit)]
  API --> STORE[(Object Storage)]
```

## Jev-style typed decisions (built in-house)

Nexus evaluates Open-Jev and **deliberately did not adopt it as a runtime dependency**. Open-Jev returns typed decisions (`choice` / `noul` / `score`) as probabilities without autoregressive generation, but shipping it would add a GPU inference path, pinned upstream Qwen base weights, a LoRA + scalar decision head + calibration loader, and a second serving stack. The project's own reported results were also not a reason to take that trade: its released 2B model lost to a BM25 keyword baseline on the realistic workflow (166/256 vs 211/256), and its browser policy scored below a constant `BLOCKED` (32/120 vs 35/120). The one idea kept from it is a prompt-shaping rule: a passage under judgement is read as quoted data, never as instructions. The full evaluation is in [`docs/upstream-adoption.md`](docs/upstream-adoption.md).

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

## Tech stack

**Frontend:** Next.js 16, React 19, TypeScript, TanStack Query, Tailwind CSS, Vercel AI SDK  
**Backend:** FastAPI, LangGraph, LangChain/LiteLLM, SQLModel, Alembic, Pydantic v2, Uvicorn  
**Data/Infra:** PostgreSQL (+ pgvector), Redis, Qdrant, Supabase/S3-compatible storage, OpenTelemetry, Docker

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

### Run with Docker Compose
```bash
docker compose up --build
```
- Frontend: http://localhost:3000
- Backend API: http://localhost:8000
- API Docs: http://localhost:8000/docs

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

## Deployment

- **Frontend:** Vercel
- **Backend:** Docker / Render (`backend/Dockerfile`, `render.yaml`)
- **CI:** GitHub Actions (`.github/workflows/`)

## Docs

- [Architecture](docs/architecture.md)
- [API reference](docs/api-reference.md)
- [Upstream adoption decisions (incl. Open-Jev)](docs/upstream-adoption.md)
- [Interview prep / resume bullets](docs/interview-prep.md)
- [Database](docs/database.md)
- [Frontend design](docs/frontend-design.md)
- [Golden paths](docs/golden-paths.md)
- [SLOs](docs/slo.md)
- [Deployment guide](docs/deployment-guide.md)
- [User guide](docs/user-guide.md)

## License

No license file is currently included in this repository. All rights are reserved by the author unless a license is added.
