# Nexus AI Assistant — Frontend

The Next.js **16.4.6** (App Router) + **React 19.2.8** chat client for Nexus AI
Assistant. It proxies every backend call through BFF-style route handlers:
the browser talks to `localhost:3000`, and `src/app/api/**/route.ts` forwards
to the FastAPI backend (`localhost:8000`) with credentials/cookies attached.

## At a glance

- **Pages**: landing (`src/app/page.tsx`), OAuth sign-in (`src/app/signin/`),
  the main app shell (`src/app/app/page.tsx` — sidebar + chat + views).
- **Core components** (`src/components/`): `ChatArea`, `ChatInput` (slash
  commands, audio capture, file attach), `CommandPalette` (⌘K), `Sidebar`,
  `ArtifactCanvas` (find/save keyboard shortcuts), `KnowledgeView` (RAG),
  `SettingsView` (BYOK keys, memories, appearance), `UsageView`,
  `AdminView`, `PlanHistory`, `AuthModal`, `CitationInspector`.
- **State/hooks**: `hooks/useNexusChat.ts` drives the chat (SSE via
  `POST /api/v1/conversations/{conversation_id}/messages/stream`).
- **BFF proxy**: route handlers in `src/app/api/**` forward via the shared
  helper in `src/lib/proxy.ts` (reads the JWT cookie → `Authorization: Bearer`
  header); `src/proxy.ts` is the edge middleware that server-side-gates `/app`.
  Backend address resolution: `BACKEND_URL` → `http://127.0.0.1:8000`.
- **Stack**: Next 16.4.6 · React 19.2.8 · TypeScript 5 · Tailwind 4 ·
  Radix UI + `cmdk` · `lucide-react` · `motion` · `sonner` · Vitest 4 ·
  Playwright · MSW (test mocking).

> **Note:** Next.js may auto-generate agent instruction files in dev mode. Read the relevant guides in `node_modules/next/dist/docs/` before writing Next-specific code, and run `npx next typegen` before `tsc --noEmit` (`LayoutProps` / `PageProps` are generated globals).

## Getting started

```bash
npm install
npm run dev          # http://localhost:3000
```

The backend must be running (`make backend` from the repo root, or see
[`../backend/README.md`](../backend/README.md)). Local infra (Postgres, Redis,
Qdrant) comes from `docker compose up -d` at the repo root.

To point at a non-default backend, set `BACKEND_URL` in `.env.local` (fallback is
`http://127.0.0.1:8000` — see `src/lib/proxy.ts`).

## Scripts

| Command | What it does |
|---|---|
| `npm run dev` | dev server on :3000 |
| `npm run build` | production build |
| `npm run start` | run the production build (`node scripts/serve.js`) |
| `npm run lint` | ESLint over `src` and `scripts` |
| `npm test` | Vitest run (unit tests) |
| `npm run test:watch` | Vitest watch |
| `npm run test:coverage` | Vitest + V8 coverage |
| `npm run test:e2e` | Playwright e2e (6 specs in `e2e/`) |

Windows note: invoke Vitest as
`node "node_modules\vitest\vitest.mjs" run` — the `vitest` bin shim is broken
under PowerShell.

## Testing

- **Unit**: 25 Vitest files under `src/test/` — components, hooks (`useNexusChat`),
  lib (`api`, `auth`, `proxy`, theme), BFF route handlers, plus cross-tab
  refresh and API-parity/wiring suites. MSW mocks live in `src/test/mocks/`.
- **E2E**: Playwright specs in `frontend/e2e/` (`*.spec.ts`).
- CI runs `next typegen` → `tsc --noEmit` → `eslint` → `vitest` → `next build`.

## Keyboard shortcuts (the ones that actually exist)

| Shortcut | Where | Effect |
|---|---|---|
| `⌘K` / `Ctrl+K` | anywhere | toggle command palette |
| `⌘F` / `Ctrl+F` | artifact canvas | find in artifact |
| `⌘S` / `Ctrl+S` | artifact canvas, while editing | save the edit |
| `Esc` | artifact canvas / slash menu | close search, abandon edit, dismiss menu |
| `↑`/`↓`/`Tab`/`Enter` | chat input (slash menu open) | navigate/apply slash command |
| `Enter` | chat input | send (Shift+Enter inserts a newline) |

Verified against `src/components/layout/CommandPalette.tsx:68`,
`src/features/chat/ArtifactCanvas.tsx:92,97,108`, and
`src/features/chat/ChatInput.tsx:117-137`. Nothing else is bound.

## Project structure (src)

```
src/
├── app/
│   ├── page.tsx              # landing page
│   ├── signin/page.tsx       # OAuth sign-in
│   ├── app/page.tsx          # main app shell
│   ├── api/**/*/route.ts     # BFF route handlers (proxy to backend)
│   └── layout.tsx, globals.css, ...
├── components/               # feature + UI components
├── hooks/useNexusChat.ts     # chat state machine (SSE)
├── lib/                      # api.ts, auth.ts, models.ts, proxy.ts, theme.ts, utils.ts
├── proxy.ts                  # shared BFF proxy implementation (server side)
└── test/                     # Vitest suites + MSW mocks + setup
```
## PWA (installable app)

Nexus ships a minimal, safe PWA setup (no offline chat/data caching):

- Manifest: `src/app/manifest.ts` (served as `/manifest.webmanifest`).
- Icons: `public/icons/` (192/512, maskable, Apple touch icon) generated from `public/nexus-logo.svg`.
- Service worker: `public/sw.js` (production-only registration via `src/components/pwa/ServiceWorkerRegistration.tsx`).
- Offline fallback: `src/app/offline/page.tsx`.

### Caching policy (intentional)
- Cached: versioned static assets (`/_next/static/*`, icons, logo, manifest) and the offline fallback page.
- Not cached: `/api/*`, auth flows, non-GET requests, streaming chat responses, and dynamic/RSC data. This avoids stale or leaked private data.

### How to test
1. Build and run production mode: `npm run build && npm run start`.
2. Open Chrome DevTools > Application > Manifest/Service Workers.
3. Confirm manifest is installable and `sw.js` is active.
4. Test install (desktop/Android) and Safari Add to Home Screen.
5. In DevTools Network, set Offline and reload a navigation: offline page should appear; `/api/*` must not be served from cache.
