# Nexus AI Assistant

Nexus is a full-stack AI assistant platform built with Next.js and FastAPI. It combines streaming chat, agent orchestration, RAG, tool/MCP execution, auth, and production-minded backend controls (rate limiting, migrations, observability, CI).

> **Demo:** https://nexus-ai-assistant-azure.vercel.app/  
> **App:** https://nexus-ai-assistant-azure.vercel.app/app  
> **Release:** `v1.0.0`

## What it does

- **Streaming chat UX** - Real-time responses over SSE with resumable runs.
- **Agentic workflows** - LangGraph orchestration for planning, routing, tool use, critique, and synthesis.
- **RAG / knowledge** - Document ingestion + semantic retrieval using Postgres/pgvector and Qdrant.
- **Tools & MCP** - Built-in tools and FastMCP integration for external capabilities.
- **Auth & access control** - JWT + OAuth sign-in, role-based access, org/admin surfaces.
- **PWA** - Installable app with safe offline fallback (static assets only; API/auth/dynamic data never cached).
- **Operational controls** - Usage tracking, observability, health checks, CI/CD, and deploy configs.

## Engineering highlights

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

  ORCH --> LLM[LLM Providers via LiteLLM]
  ORCH --> TOOLS[Tools / MCP / Web / Code Exec]
  ORCH --> CKPT[(Checkpointer: Postgres / Memory)]

  RAG --> PG[(PostgreSQL + pgvector)]
  RAG --> QD[(Qdrant)]
  API --> PG
  API --> REDIS[(Redis Cache / Rate Limit)]
  API --> STORE[(Object Storage)]
```

## Context Engineering 2.0 (Assembler)

The context layer is built around a deterministic assembler (`backend/app/services/context/assembler.py`) instead of ad-hoc prompt concatenation.

**What it does**
- Normalizes context items (source, status, trust, timestamps, token estimate, conflict key).
- Resolves conflicts by rank (`status` priority + source trust + recency), demoting losers to historical evidence when useful.
- Dedupes repeated content.
- Applies a token budget (mandatory system/user request first, then section-priority selection).
- Emits an auditable trace: selected/dropped items, drop reasons, conflict decisions, section counts, prompt snapshot.

**Evidence-aware prompt assembly in the agent**
- RAG chunks, web search, research synthesis, and tool outputs are converted into typed context items.
- The assembler decides what survives when evidence overlaps/conflicts.
- The orchestrator preserves untrusted-evidence wrapping and passes the selected blocks into synthesis.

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

Main graph nodes (LangGraph):
- `model_router` - picks answer model/group and execution mode (fast chat vs full graph); compacts long histories.
- `bootstrap` - initializes run state.
- `planner` - builds plan for complex requests.
- `orchestrator` - decides next step.
- `subagent_dispatcher` - dispatches specialized work.
- `tool_node` - executes tool calls.
- `critic_grader` / `tree_of_thoughts` - quality/reasoning checks for complex paths.
- `synthesizer` - produces final response.
- `artifact_node` - artifact handling.

The graph uses a checkpointer (Postgres when available, in-memory fallback) for durable/resumable execution.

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

- [Interview prep / resume bullets](docs/interview-prep.md)
- [Database](docs/database.md)
- [Frontend design](docs/frontend-design.md)
- [SLOs](docs/slo.md)
- [Deployment guide](docs/deployment-guide.md)

## License

See [LICENSE](LICENSE).
