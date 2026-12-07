# Nexus AI Assistant

Nexus is a full-stack AI assistant platform with multi-agent orchestration, retrieval-augmented generation (RAG), tool use, streaming responses, and a Next.js interface backed by a FastAPI service.

> **Demo:** https://nexus-ai-assistant-azure.vercel.app/  
> **App:** https://nexus-ai-assistant-azure.vercel.app/app  
> **Release:** `v1.0.0`

## Features

- **Chat + streaming** - Real-time assistant responses with SSE streaming and resumable runs.
- **Agent orchestration** - LangGraph-powered flows for routing, planning, tool execution, and synthesis.
- **RAG / knowledge** - Document ingestion, chunking, and semantic retrieval (pgvector/Qdrant).
- **Tools & MCP** - Built-in tools and FastMCP server integration.
- **Auth & orgs** - JWT auth, OAuth sign-in, role-based access, organization management, audit logging.
- **Files & artifacts** - Uploads, artifact rendering, and sharing.
- **PWA** - Installable web app with safe offline fallback (static assets only; API/auth/dynamic data never cached).
- **Usage & observability** - Token/cost tracking, usage analytics, OpenTelemetry tracing/metrics, structured logs.

## Engineering highlights

- **Safe PWA caching:** custom service worker caches only static assets/offline fallback; `/api`, auth, non-GET, streaming, and dynamic data are network-only.
- **Rate limiting:** tiered limits (token bucket for high-volume paths, sliding window for strict auth windows) with Redis Lua scripts and bounded in-process fallback.
- **Reliability:** Alembic migrations, health checks, CI gates, and deploy configs (Docker/Render/Vercel).
- **Security basics:** env-based secrets, JWT/OAuth auth, request validation, guardrails, and role-based access controls.

## Architecture

```mermaid
graph TD
  A[Browser - Next.js App Router] -->|BFF API Routes| B[Next.js API Layer]
  B -->|HTTP/JSON/SSE| C[FastAPI Backend]
  C --> D[LangGraph Orchestrator]
  D --> E[Tools/MCP]
  D --> F[LLM Providers via LiteLLM]
  C --> G[(PostgreSQL + pgvector)]
  C --> H[(Redis Cache/Rate Limit)]
  C --> I[(Qdrant Vector Store)]
  C --> J[Object Storage - Supabase/S3]
```

## How it works

1. User signs in (JWT/OAuth) and opens the chat UI.
2. Next.js sends requests through the app/API layer to the FastAPI backend.
3. Backend validates auth/rate limits, loads conversation/context, and runs the orchestrated agent flow.
4. For knowledge queries, the backend retrieves relevant chunks (pgvector/Qdrant) and uses them as context.
5. Tool/MCP calls run when needed; responses stream back to the UI (SSE).
6. Usage, logs, traces/metrics, and persisted data are recorded for observability and product features.

## Tech Stack

**Frontend:** Next.js 16, React 19, TypeScript, TanStack Query, Tailwind CSS, Vercel AI SDK  
**Backend:** FastAPI, LangGraph, LangChain, SQLModel, Alembic, Pydantic v2, Uvicorn  
**Data & Infra:** PostgreSQL, pgvector, Redis, Qdrant, OpenTelemetry, Docker

## Screenshots

| Landing | Sign in |
|---|---|
| ![Landing page](docs/screenshots/landing.png) | ![Sign in](docs/screenshots/signin.png) |

| Offline fallback |
|---|
| ![Offline fallback](docs/screenshots/offline.png) |

<!-- Add chat/settings screenshots from a logged-in session before sharing publicly -->

## Quick Start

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

## Database
See [docs/database.md](docs/database.md) for schema details and ERD.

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

- Frontend: Vercel (see `frontend/` and project config).
- Backend: Docker/Render (see `backend/Dockerfile`, `render.yaml`).
- CI: GitHub Actions workflows in `.github/workflows/`.

## License
See [LICENSE](LICENSE) for details.
