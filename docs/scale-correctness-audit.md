# Nexus — Correctness & Scale Audit

**Status:** read-only audit, no production mutations, no paid LLM calls, no load tests run
**Revision audited:** `1f5c0f6` (working tree clean)
**Scope:** Nexus only (`backend/`, `frontend/`, infra, tests). The `url-shortner` and
`ai-civic-issue-monitoring-main` projects were explicitly out of scope.
**Evidence standard:** every finding below was read in source. Where a claim came from a
sub-audit it was re-opened and re-verified before it was promoted into this report. Capacity
numbers are *derived from the code*, not benchmarked; they are labelled as estimates.

---

## 1. Executive summary

Nexus is a well-instrumented single-instance product that is **correct for one careful user
at a time** and **not yet safe to scale**. The base is stronger than the average codebase at
this stage: server-held tokens, explicit CORS/CSP, durable run log with gap-free `seq`,
`SKIP LOCKED` outbox claiming, fail-open telemetry/rate limiting, RLS, SSRF/PII guards, and a
serious test suite. Nothing here says "rewrite".

The two structural problems are:

1. **The system's advertised limits do not bind.** The run-wide token/step ceiling is only
   checked at the synthesizer and artifact nodes; the durable cost row records only the final
   exchange, not the 10–20 model calls a run actually makes. So the number the product bills,
   the number it shows, and the number it spends are three different numbers.
2. **Single-process assumptions are load-bearing but unenforced.** SSE readers poll Postgres
   every 0.5 s through `NullPool`; a restart leaves runs `running` forever; the per-thread
   slot and the live-frame broker live in process memory. Production happens to be one Uvicorn
   worker on Render's free plan, so these are latent — but one `WEB_CONCURRENCY` change or one
   deploy at the wrong moment makes them live.

**Verdict:** acceptable for a controlled single-instance beta; **not scale-ready**. Fix the
P0 set below before adding users or raising concurrency. The P1 set is the 10× boundary; P2 is
hardening.

---

## 2. Capacity model (assumptions and derivation)

| Assumption | Value | Source |
|---|---|---|
| Web process | 1 Uvicorn worker, Render free | `render.yaml:50-57`, `backend/Dockerfile:90` |
| Host class | ~0.1 vCPU / 512 MB (free) | Render free plan |
| DB access | `NullPool`, Supabase pgbouncer transaction mode (port 6543) | `backend/app/infrastructure/database/engine.py:31-45` |
| Checkpoint pool | 5 connections/process | `backend/app/core/config.py:255`, `graph.py:573-586` |
| Run-event flush | batching writer, ~0.25 s / 64 frames | `config.py:790-804`, `runs/log.py` |
| Provider concurrency | 8 in-flight per model group, no acquire timeout | `litellm_client.py:660`, `guards.py:109-116` |
| SSE liveness poll | 0.5 s fixed | `runs/log.py:285,353` |

**Derived ceiling on the current topology:**

- Each **idle** stream/rejoin reader opens ~2 fresh connections every 0.5 s (status read +
  event page) ≈ **4 new connections/s**, because `NullPool` means every session is a new
  asyncpg connection (`runs/log.py:310-326,353-365`).
- Each **active** run adds a checkpoint write per node plus the event flush.
- With ~10 active runs + ~10 idle readers this is already **~80 new connections/s** to the
  pooler before ordinary API traffic. The engine's own comment records 5–12 s stalls against
  this pooler when connection churn is high (`engine.py:34-36`).

**Estimated safe envelope today:** ~5–10 concurrent chats, ~20–30 streams/readers.
**10×:** connection establishment and checkpointer-pool waits dominate; p95 crosses the
2 s load-test gate long before data is lost.
**100×:** pooler and memory exhaustion; stale `running` rows accumulate on every restart.

---

## 3. Findings — P0 (fix before scaling)

### P0-1. Idle SSE readers hammer the database
**Evidence:** `tail_run` waits 0.5 s for a broker frame (`backend/app/services/runs/log.py:62`),
then on every timeout opens one session to read run status (`:321-326`) and another to page
events (`:310-319`). With `NullPool` each session is a new asyncpg connection
(`engine.py:31-45`). A single idle reader costs ~4 connections/s even when no data exists.

**Impact:** pooler connection exhaustion and connect-latency collapse across *all* endpoints,
not just streaming. An open tab is a load source. This is the first thing to fail.

**Fix:** treat the in-process broker's end signal as authoritative; replace the fixed 0.5 s
timeout with exponential backoff (0.5 → 2 → 5 s); reuse one session for status + page reads;
longer term publish run-end over Redis so rejoin does not poll at all.

### P0-2. A restart leaves runs `running` forever
**Evidence:** `AgentRun.status` is the sole source of truth (`domain/run/models.py:14-19,53-54`),
set terminal only by `_terminate` (`runs/executor.py:468-512`). The task done-callback only
*logs* an unhandled exception (`executor.py:160-170`); there is no startup or periodic
reconciliation of stale `running` rows. `tail_run` treats `running` as live and loops
indefinitely (`log.py:321-326,346-365`).

**Impact:** Render free spins down when idle and redeploys on every push. Any in-flight run at
that moment is killed, its row stays `running`, and a client rejoining hangs forever with no
terminal frame. The answer is lost with no `failed` record. This is routine, not an edge case.

**Fix:** `reconcile_stale_runs(older_than=...)` at startup and periodically — mark `running`
rows whose heartbeat (`updated_at`) is stale as `failed` with `error="interrupted by restart"`.
Make `RunWriter.flush` touch `updated_at`; make the done-callback call `_terminate(failed)` as
a last resort.

### P0-3. Persisted usage/cost is the final exchange, not the run
**Evidence:** `executor.py:985-998` derives prompt tokens from the user messages and completion
tokens from `emitted_text`, prices that, and writes it to `usage_logs`/`cost_logs`
(`:1028-1067`; `cost_tracking.py:101-137`). A run makes ~10–20 model calls (router, ARQ,
planner, ToT, researcher up to 4, critic, HyDE, synthesizer drafts, memory extraction,
artifact classifier). Their tokens exist only in `spend_meter.tokens`, are surfaced on the
transient `done` frame (`executor.py:431-446`), then discarded.

**Impact:** billing, admin rollups, drift monitoring, and any quota built on those tables
under-count by the fan-out factor. The UI cost chip and the billing table disagree. Budgets
derived from these tables can never bind.

**Fix:** persist the meter's cumulative tokens (plus reported/cached tokens) on the run's
usage/cost row, or accumulate per-call usage into a run record. Keep the answer-only estimate
as a separate field, never as `cost_usd`.

### P0-4. The run ceiling is only consulted at the synthesizer
**Evidence:** `budget_exhausted` is called at exactly two places — the synthesizer revision loop
(`nodes.py:1733`, only when `attempt > 0`) and the artifact node (`artifact_node.py:78`).
`_charge_step` is called only at `nodes.py:1743,1788`. Planner, router/ARQ, ToT, researcher,
critic and RAG/HyDE make model calls with no pre-call check.

**Impact:** `AGENT_LOOP_TOKEN_BUDGET=60_000` (`config.py:778`) is charged retrospectively
(`litellm_client.py:882,1059-1064`); the front half of a turn can blow through it before the
synthesizer notices. `AGENT_LOOP_MAX_STEPS=8` (`config.py:774`) counts synthesizer revisions,
which `CRITIC_MAX_REVISIONS=2` caps well below 8 — the step ceiling is effectively dead.

**Fix:** call `budget_exhausted()` at the entry of every spending node and degrade/answer rather
than call; charge a step per dispatch. Charging inside `ai_client.complete/astream` before the
call is the most durable version. Fail-open behavior already exists, so this is low-risk.

### P0-5. Transcripts are silently truncated at 100 messages
**Evidence:** `get_messages(limit=100)` returns the newest 100 (`domain/conversation/repository.py:273-329`);
`GET /conversations/{id}` passes no cursor (`services/conversations/service.py:77-86`);
`frontend/src/hooks/useNexusChat.ts:1526-1530` hydrates purely from `detail.messages`; there is
no "load earlier" control in `ChatArea`.

**Impact:** a conversation over 100 turns opens looking as if its history was deleted. The
oldest messages are unreachable from the UI even though they exist server-side. Silent,
irreversible from the client, and it destroys trust in persistence.

**Fix:** add `before`/cursor to the detail contract, hydrate the newest page, render "Load
earlier messages". Until then show a visible "earlier messages not shown" marker.

### P0-6. Repository write boundary breaks transaction composition
**Evidence:** `BaseRepository.create/update/delete` commit inside the repo
(`domain/base_repository.py:69-98`). `ConversationRepository.add_message` commits after
insert + token update (`repository.py:342-392`). `UsageRepository.log_usage/log_evaluation`
commit per row (`domain/usage/repository.py:24-52,123-152`). `RunService.finish` opens its own
session/commit (`runs/executor.py:556-577`). Concretely: the "one transaction" comment at
`executor.py:1069-1070` is **wrong** — `add_message` already committed at
`repository.py:390`, so the assistant row is durable before usage/cost commit at
`executor.py:1068`.

**Impact:** multi-step flows cannot be atomic at the service boundary; a crash between
`add_message` and the usage/cost commit yields an answer with no billing row. Under
concurrency, per-op commits increase write amplification and lock windows.

**Fix:** add `commit: bool = True`/flush-only mode to base + hot repos; let services own the
commit (unit of work). Migrate `add_message`, usage/cost logging, and run finish first.

### P0-7. GDPR erasure is DB-atomic but cross-store inconsistent; evaluation telemetry survives
**Evidence:** `account.py:314-455` snapshots files, deletes DB rows, commits once
(`:343-346,433-435`), then purges Qdrant/storage fail-open (`:443-455`). Mem0 delete happens
*before* the DB commit (`:406-412`). `EvaluationLog` has no `user_id`/FK (`usage/models.py:50-62`)
and is never deleted by account erasure (`account.py` has no `EvaluationLog` delete);
conversation delete also leaves `evaluation_logs` (`conversation/repository.py:146-235`).

**Impact:** DB rollback after the Mem0 delete diverges memory from DB. Post-commit
Qdrant/storage failure leaves orphaned vectors/blobs with no reconciliation job. Evaluation rows
tied to deleted users remain (privacy/retention gap).

**Fix:** delete `EvaluationLog` rows for owned conversations inside the same DB transaction;
move Mem0 deletion after the successful commit with the same fail-open/reconcile pattern; add a
reconciliation sweep for failed cross-store deletes.

---

## 4. Findings — P1 (the 10× boundary and serious operational risk)

### P1-1. No global run-concurrency limit
Every request spawns a background task (`conversations.py:523-553`, `executor.py:155-173`) with
no semaphore; only per-conversation, per-user serialization exists. One user can run 20
conversations; many users have no ceiling. With a 5-connection checkpointer pool, runs queue on
pool acquisition. **Fix:** process-wide `asyncio.Semaphore` (start at 8) around `execute_run`,
returning `503`/queued status when full; raise the checkpoint pool only with evidence.

### P1-2. Anonymous rate limiting ignores the proxy-aware IP resolver
`rate_limit_anon` keys on `request.client.host` only
(`backend/app/infrastructure/resilience/rate_limit.py:196-199`), while a resolver with
`TRUSTED_PROXY_IPS` exists (`core/client_ip.py:48-67`, `config.py:195-224`) and is unused by
the limiter. Behind Render all unauthenticated traffic can collapse into one bucket (global
429) or be inconsistently throttled. **Fix:** resolve via
`resolve_client_ip(request, settings.TRUSTED_PROXY_IPS)`; test trusted/untrusted peer +
`X-Forwarded-For`.

### P1-3. Render health check is liveness, not readiness
Render uses `healthCheckPath: /health` (`render.yaml:57`), which returns healthy process
metadata even when the DB is unavailable (`main.py:728-774`). DB-gated readiness exists at
`/health/ready` returning 503 on DB failure (`main.py:776-813`). **Fix:** point Render at
`/health/ready` once cold-start timing is acceptable; keep `/health` for liveness/debug.

### P1-4. Migrations run async and the app starts immediately
Container CMD backgrounds `alembic upgrade head` then `exec uvicorn`
(`backend/Dockerfile:75-90`). Requests can hit before migration completes; multiple instances
can race on `upgrade head`; failures are only tailed to logs and do not stop the instance.
**Fix:** run migrations as a single pre-deploy/release step (or one leader) and start only on
success; if kept in-container, remove backgrounding and fail fast.

### P1-5. `tool_node` is retryable and re-runs the whole batch
`tool_node` is not in `NO_RETRY_NODES` (`retry_policy.py:366-368`), so it gets
`RETRY_TRANSIENT` (`:292-298`). The node executes pending calls in a loop
(`nodes.py:997-1051`). If an exception escapes after some tools ran, LangGraph retries the
node and re-executes completed calls. Tools include sandbox code and web side effects; the
permission ladder includes destructive names. **Fix:** add `tool_node` to `NO_RETRY_NODES`
and/or attach an idempotency key per tool call so a re-entered node skips calls already in
`tool_results`.

### P1-6. RAG fan-out is sequential and re-embeds the same queries
`service.py:96-126` runs up to 4 variants (`MAX_VARIANTS=3` + HyDE) then `retrieve_multi`;
`retrieval.py:532-541` awaits each variant serially, each re-embeds at `:491` and issues a
hybrid search, and `:549` re-embeds `queries[0]` again for MMR. CRAG re-runs the whole pipeline
on "insufficient" (`retrieval_guard.py:87-99`). **Fix:** batch-embed all variants in one call,
`asyncio.gather` the searches, drop the redundant MMR re-embed, skip CRAG re-query on an empty
corpus.

### P1-7. Checkpointer pool is 5 connections/process, written synchronously every step
`durability="sync"` (`executor.py:602`) and `max_size=5` (`config.py:255`, `graph.py:573-586`).
At 100 concurrent runs checkpoint writes queue; a `PoolTimeout` becomes a retry of a
non-`NO_RETRY` node (duplicate spend) or fails `bootstrap` outright. **Fix:** size the pool from
expected concurrency (or a separate session-mode DB); keep `sync` only for write-bearing nodes.

### P1-8. Provider concurrency is a hard 8/group with no acquire timeout
`InFlightLimiter(max_in_flight=8)` (`litellm_client.py:660`); `guards.py:109-116` awaits
`sem.acquire()` with no timeout, and a stream holds its slot for the whole stream
(`guards.py:94-96`). At 100× calls queue; a wedged stream holds a slot until the node timeout
(up to 300 s), collapsing effective concurrency. Queue depth is unbounded and unobservable.
**Fix:** acquire timeout with a fast "provider busy" failure, size per plan, export queue depth.

### P1-9. No run-level wall-clock deadline
Each node has a timeout (`retry_policy.py:343-354`) but nothing caps the whole run; worst-case
node ceilings sum to ~1,725 s before retries. Combined with P0-2, a deploy mid-run leaves a dead
run and a waiting client. **Fix:** propagate a run deadline into node timeouts and reuse the
stale-run sweep.

### P1-10. `/messages` routes have no rate limiting
`POST /messages` and `POST /messages/stream`
(`backend/app/api/v1/messages.py:201-231,491-537`) have no `rate_limit` dependency, unlike
`/conversations/{id}/stream` (`conversations.py:268`). These are the cheapest to abuse and the
most expensive to serve (ownership read, insert+commit, 100-row history load, prompt/memory
compilation, blocking LLM call). **Fix:** add `rate_limit("messages", ...)` and a lower stream
limit.

### P1-11. Per-thread slot and live-frame broker are process-local
The slot registry is a module-level `set` (`conversations.py:80-95`); the broker is in-process
(`runs/log.py:7-11,170-173`). With `WEB_CONCURRENCY>1` (allowed by the Dockerfile), two workers
can run the same LangGraph thread concurrently, double-executing tools and racing checkpoint
writes; live frames only reach subscribers on the producing worker. **Fix:** pin workers to 1
in production, or replace with a Redis `SET NX PX` lock + heartbeat and Redis pub/sub fan-out.

### P1-12. Duplicate user message on a rejected concurrent stream
The user message is persisted at `conversations.py:434-438`, but the per-thread slot is acquired
later at `:502-506`. A double-submit writes the prompt before the second request gets its `409`;
the orphan prompt is replayed into the next turn and the retry writes it again. **Fix:** acquire
the slot before persisting (release on every failure path), or delete/rollback on `409` and
return the message id for reuse.

### P1-13. Claimed outbox rows can stay `running` forever; webhook retry is unlocked
Outbox claim is atomic (`outbox/service.py:158-189`), but on `CancelledError` the worker leaves
the row `running` (`outbox/worker.py:145-149`) and no sweep requeues stale `running` rows.
`retry_failed_deliveries` selects failed webhooks without locking
(`webhooks/service.py:286-302`) and runs once per process every 5 minutes
(`main.py:320-336`), so multiple workers deliver the same webhook. **Fix:** requeue/fail
`running` rows older than a lease; lock the webhook sweep or dedupe by `delivery_id`.

### P1-14. Hot-path indexes are missing for the actual query shapes
Messages are queried by `conversation_id` ordered by `created_at,id` with a limit
(`conversation/repository.py:273-329`) but only single-column indexes exist
(`conversation/models.py:46-73`; migrations show no composite). Conversations are listed by
`user_id,is_archived` ordered by `is_pinned desc, updated_at desc` (`repository.py:71-114`) with
no composite. Outbox claims order pending by `available_at,created_at`
(`outbox/service.py:155-169`) with separate single-column indexes
(`f9a0b1c2d3e4_post_answer_outbox.py:77-92`). Usage summaries scan all user/org rows
(`usage/repository.py:48-99`) with only single-column indexes. **Fix:** add
`messages(conversation_id, created_at DESC, id DESC)`,
`conversations(user_id, is_archived, is_pinned DESC, updated_at DESC, id DESC)`,
`post_answer_tasks(status, available_at, created_at) WHERE status='pending'`, and
`usage_logs(user_id, created_at)` (plus a monthly rollup for dashboards).

### P1-15. Unbounded search and heavy read/delete patterns
`search_user_conversations` does `ILIKE '%q%'` on title and message content
(`conversation/repository.py:116-141`). `get_messages` loads full rows including large JSONB
and content (`conversation/models.py:46-73`). `delete()` loads all messages into memory before
per-row purge (`repository.py:146-172,360-435`). **Fix:** add Postgres FTS/trigram (or cap to
titles + recent messages); add a lightweight message projection for the list; delete in
message-id chunks.

### P1-16. Conversation list is capped at 50 and pagination is never connected
`useConversations` fetches `fetchConversations(1, 50)` (`frontend/src/lib/queries.ts:136-141`);
`useInfiniteConversations` exists (`:148-157`) but is unused; `app/page.tsx:415` consumes the
capped query; `Sidebar` accepts `hasMoreConversations`/`onLoadMoreConversations`
(`Sidebar.tsx:81-84,122-128`) but the page passes neither. **Impact:** users with >50
conversations cannot reach older chats at all. **Fix:** switch to the infinite query and wire
the sentinel/“load more”.

### P1-17. Archived list has a response-shape mismatch that can crash the sidebar
Backend returns a bare array only when `len(items) < limit`, otherwise
`{items,next_cursor,has_more}` (`api/v1/conversations.py:98-125`).
`fetchArchivedConversations` types the body as `Conversation[]`
(`frontend/src/lib/api.ts:738-746`), consumed by `.filter`/`.map`. At exactly 50 archived
conversations the value becomes an object and the shell throws. **Fix:** reuse the
`fetchConversations` envelope normalization.

### P1-18. Long transcripts/artifacts render fully; images are inline base64
No virtualization of the message list (`ChatArea.tsx:1352+`), full Markdown re-parse per
stream patch (`:724-894`), per-line artifact DOM and O(lines) search per keystroke
(`ArtifactCanvas.tsx:294-299,670-744`), and full-resolution base64 image data URLs retained in
message state/query cache. Sequential attachment uploads also block send and swallow failures
(`app/page.tsx:1195-1204`). **Fix:** virtualize transcript + artifact, memoize completed
messages, move images to blob URLs/ids, parallelize uploads with per-file error surfacing.

### P1-19. Tenant-scope guard is easy to bypass in the generic repository
`BaseRepository.get_by_id/delete` take only a UUID and no tenant predicate
(`base_repository.py:56-98`); `ConversationRepository.get_by_id` scopes by user only when
`user_id` is passed (`conversation/repository.py:36-41`). Any future caller using base methods
on tenant tables risks cross-tenant read/delete. **Fix:** deprecate base `delete(id)` for
tenant tables; require tenant-scoped methods; add a lint/static check.

### P1-20. Open registration + first-user admin promotion is a bootstrap race
`FIRST_USER_IS_ADMIN` defaults to `true` (`config.py:923-931`) and is not overridden in
`render.yaml`; `EMAIL_VERIFICATION_REQUIRED` is explicitly `false` (`render.yaml:187-188`).
`register` checks `any_users_exist()` and then creates the user
(`services/auth/service.py:99-121`) — a non-atomic check-then-act. Two concurrent
registrations against an empty database (or two instances during a fresh deploy) can both be
promoted to admin. If a deployment is ever reset, the first public registrant becomes admin.
**Fix:** make the bootstrap promotion atomic (`INSERT ... WHERE NOT EXISTS`/advisory lock),
require email verification before admin privileges, or set `FIRST_USER_IS_ADMIN=false` in
production and provision the owner out-of-band.

### P1-21. No backup/restore runbook and no load test in CI
No backup/DR/RPO/RTO runbook in `docs/runbooks/*`; deployment guide has no restore section.
No load/stress test is wired into CI (`.github/workflows/ci.yml` runs lint/type/unit/e2e/
security/frontend/build/live-LLM only; nightly adds full tests + dependency smoke). A Locust
harness exists at `scripts/loadtest/` but `backend/loadtests/` is empty and no workflow
references it. **Fix:** add a backup/restore runbook with owners and a restore drill; wire the
existing harness into a scheduled/manual job (not PR-blocking first).

---

## 5. Findings — P2 (hardening and hygiene)

- **UUIDv4 PKs on hot append tables** (`messages`, `run_events`, `usage_logs`,
  `post_answer_tasks`) inflate B-tree churn at 100× insert volume. Move new high-volume tables
  to UUIDv7/time-ordered IDs.
- **Schema authority is split-brain.** Non-prod runs `create_all`; all envs run additive
  reconcile at boot (`engine.py:95-136`) that only adds columns and swallows failures
  (`schema_sync.py:75-170`); `0001` also uses `create_all`. Make migrations the sole DDL
  authority; turn reconcile into an explicit doctor/health signal.
- **Token counting blocks the event loop.** `count_tokens` calls synchronous `litellm.encode`
  (`litellm_client.py:1255-1259`) from async context (`conversations/context.py:142-143,193,207`).
  Use `asyncio.to_thread` or a cheap estimate.
- **GZip is applied to SSE** (`main.py:490`, `minimum_size=1024`), adding per-chunk
  compression CPU on a 0.1-vCPU box. Exclude `text/event-stream`.
- **Provider defaults have no retry** (`num_retries=0`, `timeout=25`,
  `litellm_client.py:650-651`); a transient hiccup fails the run.
- **Rate limiting fails open on Redis errors** (`rate_limit.py:88-118`, 2 s timeouts
  `redis_client.py:17-25`), removing backpressure exactly during overload. Add a small
  in-process fallback bucket or fail-closed for expensive scopes.
- **Observability is degraded by the free tier.** The collector is a public free Render
  service that can cold-start/drop the first batch; SLO docs already note no Prometheus
  scraper and that `NexusRequestsDown` is local-only (`docs/slo.md:3-16,74-77,116-121`).
  Mark scrape-based alerts non-prod and add "no data / OTLP 401 / collector down" alerting.
- **Frontend retry budget can stack** (`api.ts:~660-698`, 6 attempts against a 55 s upstream
  timeout). Cap total elapsed retry budget and surface a cancellable state.
- **Hydration ID adoption is O(n²)** (`useNexusChat.ts:524-543`); becomes quadratic once
  earlier-page loading lands. Use a `Map`.
- **CSP still allows `'unsafe-inline'` for scripts** (`next.config.ts:25-98`); move to nonces.
- **Artifact sandbox allows scripts + network** (`ArtifactPreview.tsx:226-232`); model HTML can
  make outbound calls. Add a restrictive `connect-src`/`img-src` CSP or a separate origin.
- **Cost/optimization defaults:** HyDE on by default for short queries (`config.py:590`),
  artifact classifier adds a synchronous LLM call before `done` (`artifact_node.py:127-146`),
  and memory recall/extraction runs every agent turn (`nodes.py:665,682,2066,2077,2115`).
  Make `template` HyDE the default, gate recall like the write gate, and decide whether the
  classifier is worth the tail latency.
- **Spend meter is fail-open when unbound** (`spend.py:324-326`); log/metric the unbound case.

---

## 6. What is already right (do not regress)

- **Durable run log:** `seq` assigned at creation, `(run_id, seq)` unique, live frames emitted
  only when contiguous, DB fallback on gaps (`domain/run/models.py:70-73`, `runs/log.py:21-33,370-391`).
- **Outbox claiming:** `FOR UPDATE SKIP LOCKED` (`outbox/service.py:158-181`), durable enqueue
  even when the worker is off.
- **Shutdown:** cancellation marks the run failed before re-raising (`executor.py:267-280`);
  Uvicorn gets a 20 s graceful window (`Dockerfile:90`).
- **Bounded buffers:** subscriber queues cap at 1000 frames (`log.py:48-51`); event batches cap
  at 64 frames / 0.25 s and drop with a counter (`log.py:233-276`, `config.py:795-804`).
- **Auth/session:** JWT type/blacklist/user-active checks centralized (`api/deps.py:41-101`);
  refresh rotation, reuse detection, family revocation, logout revocation
  (`services/auth/service.py:492-807`); password reset single-use/fingerprint (`:447-486`).
- **Transport/security:** explicit CORS allow-list + credentials, correlation IDs, RFC7807
  errors, schema-drift 503, SSRF controls for web search/webhooks, PII redaction, production
  example-secret rejection, RLS migration, non-root container.
- **Retry predicate:** excludes timeouts, programming errors and non-429 4xx; write nodes are
  `NO_RETRY` (`retry_policy.py:143-311,356-368`).
- **Central spend charging:** every completion and stream charges the meter
  (`litellm_client.py:882,1059-1064`), so new call sites cannot escape accounting.
- **Tool gateway:** fail-closed on rate-limit outage, 20 calls/min/user cap
  (`tool_gateway.py:243-256`).
- **Fail-open retrieval controls:** reranker falls back to fusion score; answer coverage only
  drops on a measured distribution and restores the top chunk
  (`reranking.py:256-264`, `answer_coverage.py:186-212`).
- **Frontend:** httpOnly cookies (no bearer in JS), Origin/Host checks, bounded SSE parse
  buffer, rejoin/replay, cross-tab refresh leader election, upload size pre-check, lazy
  highlighter/mermaid, `output:"standalone"`.

---

## 7. First failure by load

| Load | First failure | Evidence |
|---|---|---|
| ~10 streams | Pooler connection churn from 0.5 s SSE polling | `runs/log.py:310-326,353-365`, `engine.py:31-45` |
| 10× | Conversation list/search latency (missing composite/FTS indexes), message sort/IO | `repository.py:116-141,273-329` |
| 10× | Provider calls queue behind the 8-slot per-group limiter; RAG fan-out serial | `litellm_client.py:660`, `guards.py:109-116`, `retrieval.py:532-549` |
| 100× | Checkpoint writes queue on 5 connections; `PoolTimeout` → retries/duplicate spend | `graph.py:573-586`, `executor.py:602` |
| 100× | UUIDv4 index bloat on append tables; usage dashboard scans | `usage/models.py`, `usage/repository.py:48-99` |
| Every deploy/restart | Orphaned `running` run; client waits forever; no terminal frame | `executor.py:152-173,468-512`, `log.py:321-326` |

---

## 8. Staged remediation plan

Each phase ends green on the existing gates (ruff, mypy allowlist, backend tests, frontend
lint/tsc/test/build) and is independently revertible. No new suppressions, skips, or deleted
assertions.

### Phase 0 — stop the bleeding (low risk, high leverage)
1. SSE rejoin: backoff + single session per poll; broker end authoritative.
2. Stale-run reaper + done-callback `_terminate(failed)`.
3. Budget check at every spending node entry; persist meter totals to usage/cost.
4. Archived-list envelope fix.
5. Anonymous rate limit uses `resolve_client_ip`.
6. Point Render health check at `/health/ready`.
7. `tool_node` → `NO_RETRY_NODES`.

**Gate:** unit tests for each; a restart-mid-run test; a cost test asserting a multi-call run's
persisted tokens equal the meter; lint/typecheck/test/build.

### Phase 1 — correctness and transactions
1. Unit-of-work commit boundary for `add_message`, usage/cost, run finish.
2. Fork: single transaction, batched ascending copy, completeness check.
3. Erasure: `EvaluationLog` in-transaction; Mem0 after commit; reconciliation sweep.
4. Global run semaphore.
5. `/messages` rate limits.
6. Acquire stream slot before persisting the user message.
7. Outbox stale-`running` requeue; webhook sweep lock.

**Gate:** new tests for atomicity (inject failure between steps), fork >100 messages, erasure
completeness, concurrent double-submit, dual-worker outbox.

### Phase 2 — scale
1. Composite indexes migration (messages, conversations, outbox, usage).
2. Batch/concurrent RAG; drop redundant MMR embed; CRAG empty-corpus skip.
3. Size checkpointer pool from concurrency; keep `sync` only for write-bearing nodes.
4. Provider acquire timeout + queue-depth metric.
5. Frontend: infinite conversation list; "load earlier" transcript pagination; virtualization;
   blob image references; parallel uploads.
6. Multi-instance: pin worker=1 or add Redis slot/broker/leader election.
7. Cap run wall-clock; propagate deadline.

**Gate:** index `EXPLAIN` checks; a load smoke (Locust, read-heavy + chat) with documented
p95/error SLO; frontend interaction budgets; multi-worker integration test.

### Phase 3 — operability
1. Pre-deploy migration step; fail fast.
2. Backup/restore runbook + one restore drill (Supabase PITR, Qdrant snapshot, storage bucket,
   Redis expectations) with RPO/RTO owners.
3. Wire `scripts/loadtest` into a scheduled/manual workflow; publish the result.
4. Alerting for collector down / no data / OTLP 401; mark local-only alerts non-prod.
5. Schema authority cleanup (migrations only; reconcile as doctor).

**Gate:** a documented, rehearsed restore; a scheduled load job with a retained report; alert
fire-drill.

---

## 9. Read corpus → engineering checklist

The `C:\Users\ramat\Desktop\read` corpus (18 topic folders, 1,808 rendered pages + PDFs/scripts)
was fully OCR'd and mined for the checklists below. It is treated as a **design/scale checklist
source, not production evidence**. The corpus reinforces the findings above; it does not
independently prove Nexus behaviour.

### 9.1 Coverage

- **1,808 / 1,808** images OCR'd (Tesseract 5.4), **0 failures**, **7.17M characters**.
- Three PDFs extracted separately: `Heaps_Handwritten_Interview_Notes.pdf` (182 pp),
  `build/book.pdf` (182 pp), `cover.pdf` (1 p).
- Low-text pages were re-OCR'd in sparse-text mode (`--psm 6/11`) and confirmed to be
  cover/teaser cards and diagrams (e.g. `postgres_connection_issue_p1`,
  `transformer_one_sheet_p1`, `api_traffic_bottleneck_p1`). No hidden prose.

| Folder | Pages | Folder | Pages |
|---|---:|---|---:|
| devops_cloud | 237 | system_design | 192 |
| langgraph_agents | 189 | heaps_handwritten | 184 |
| llm | 157 | backend | 151 |
| sql_dbms | 143 | rag | 109 |
| deep_learning | 75 | transformers_nlp | 66 |
| machine_learning | 50 | frontend_react | 48 |
| operating_systems | 46 | computer_networks | 37 |
| kafka_streaming | 32 | auth_security | 31 |
| programming_languages | 31 | engineering_math | 30 |

**Domain coverage** (share of pages mentioning the topic): LLM/agents 51%, devops 40%,
API/backend 30%, databases 29%, scalability 26%, RAG 19%, queues/streaming 17%, ML systems 15%,
caching 13%, distributed systems 13%, frontend 10%, security 10%.

**Most recurring terms:** memory (424 pages), LLM (336), latency (302), deployment (291),
token (284), metrics (256), RAG (255), agent (206), authentication (200), retrieval (194),
prompt (187), index (178), evaluation (171), pipeline (170), cache (160), partition (150),
rate limit (123), throughput (117), redis (112), retry (102), observability (80).

### 9.2 Engineering checklist extracted from the corpus

Each item is something the corpus teaches that a production system should be able to answer.
The right column is this audit's answer for Nexus.

#### Scalability and distributed systems
- [ ] State a capacity model (throughput, latency, concurrency) per component.
  **Nexus:** absent; §2 derives it from code (~5–10 chats, ~20–30 streams).
- [ ] Name the first bottleneck and how it is measured. **Nexus:** DB connection churn from SSE
  polling (P0-1); no metric distinguishes it.
- [ ] Backpressure and bounded queues at every hop. **Nexus:** provider limiter is bounded but
  unbounded-waiting (P1-8); run spawn has no global cap (P1-1).
- [ ] Horizontal scale without shared mutable process state. **Nexus:** slot + broker are
  process-local (P1-11).
- [ ] Idempotency for retries and at-least-once delivery. **Nexus:** tool node retry re-runs a
  batch (P1-5); webhook retry unlocked (P1-13).
- [ ] Leader election / run-once guard for periodic jobs. **Nexus:** decay + webhook retry run
  per process (`main.py:289-337`).

#### Databases, indexes and transactions
- [ ] Composite index for every hot `WHERE + ORDER BY`. **Nexus:** missing on messages,
  conversations, outbox, usage (P1-14).
- [ ] Know the query plan and row estimates. **Nexus:** no `EXPLAIN` gate; search is `ILIKE '%q%'`
  (P1-15).
- [ ] Transaction boundary owned by the service, not the repository. **Nexus:** per-op commits
  (P0-6).
- [ ] ACID + isolation level chosen per flow; no lost updates. **Nexus:** token_count uses an
  atomic `UPDATE ... +`, good; multi-step flows are not atomic.
- [ ] Connection pooling matched to the pooler mode. **Nexus:** `NullPool` is deliberate but
  turns idle polling into connection storms (P0-1).
- [ ] Time-ordered keys for append-heavy tables. **Nexus:** UUIDv4 on `messages`, `run_events`,
  `usage_logs` (P2).
- [ ] Backup/restore and delete-recovery drill (the corpus has a dedicated
  `sql_delete_recovery` scenario). **Nexus:** no runbook or drill (P1-21).
- [ ] Avoid N+1 and full-row loads on list endpoints. **Nexus:** message window loads large JSONB;
  delete loads all rows (P1-15).

#### Messaging, streaming and consistency
- [ ] Partitioning key, consumer groups, offset commits, rebalance plan. **Nexus:** not used;
  outbox is the queue (acceptable at this scale).
- [ ] At-least-once + idempotent consumers, or exactly-once with evidence. **Nexus:** outbox
  `SKIP LOCKED` is correct; stale `running` rows need a lease sweep (P1-13).
- [ ] Dead-letter + retry with bounded attempts. **Nexus:** outbox has `max_attempts`; webhook
  retry exists but is unlocked.
- [ ] Transactional outbox for post-commit side effects. **Nexus:** present and healthy.
- [ ] Saga/compensation for cross-store writes. **Nexus:** erasure is the weak point (P0-7).

#### Caching
- [ ] Cache-aside with explicit TTL and invalidation on write. **Nexus:** Redis TTLs present;
  no namespace-level quota/metric (P2).
- [ ] Stampede protection and fail-open policy. **Nexus:** rate limit fails open during Redis
  outage (P2).
- [ ] CDN for static assets and immutable bundles. **Nexus:** Next.js standalone; not audited as
  a gap.

#### API and backend engineering
- [ ] Cursor pagination on every list. **Nexus:** backend supports it; frontend caps
  conversations at 50 and transcript at 100 (P0-5, P1-16).
- [ ] Rate limit every expensive route. **Nexus:** stream is limited, `/messages` is not
  (P1-10).
- [ ] Idempotency keys for mutating requests. **Nexus:** partial (reuse message id), but a
  double-submit still writes the prompt before the 409 (P1-12).
- [ ] Consistent error envelope and schema-drift handling. **Nexus:** strong (RFC7807, 503
  mapping).
- [ ] SSE/WebSocket lifecycle: heartbeat, rejoin, backpressure, compression. **Nexus:** rejoin
  works but polls the DB (P0-1); GZip is applied to SSE (P2).

#### Security
- [ ] OWASP coverage: injection, XSS, CSRF, SSRF, IDOR, broken access control. **Nexus:** good
  controls; tenant-scope bypass in base repo (P1-19).
- [ ] JWT rotation, revocation, reuse detection. **Nexus:** strong (rotation, family revocation,
  blacklist).
- [ ] OAuth/OIDC subject-first linking. **Nexus:** documented and careful.
- [ ] Secrets never in repo/logs; rotation runbook. **Nexus:** example-secret guard present; a
  previously exposed PAT still needs rotation.
- [ ] Rate-limit by real client IP behind a proxy. **Nexus:** anon limiter ignores the resolver
  (P1-2).
- [ ] Bootstrap/admin provisioning is not a race. **Nexus:** first-user admin is check-then-act
  (P1-20).

#### RAG
- [ ] Chunking strategy, overlap, parent/child resolution. **Nexus:** present.
- [ ] Batch embeddings and parallel retrieval. **Nexus:** sequential fan-out + duplicate embed
  (P1-6).
- [ ] Hybrid search (dense + sparse/BM25) and reranking. **Nexus:** present.
- [ ] MMR/HyDE with a cost budget. **Nexus:** HyDE defaults to LLM for short queries (P2);
  MMR re-embeds (P1-6).
- [ ] Grounding, citations, hallucination/faithfulness evaluation. **Nexus:** citations persisted;
  evaluation logs exist but are not erased with the user (P0-7).
- [ ] Empty-corpus and low-confidence behavior. **Nexus:** CRAG re-runs the pipeline even when
  the corpus is empty (P1-6).

#### LLM and agents
- [ ] Per-run token/step/cost ceiling enforced *before* the next call. **Nexus:** checked only at
  the synthesizer/artifact (P0-4).
- [ ] Persist the real run cost, not the final exchange. **Nexus:** under-counts (P0-3).
- [ ] Tool retries are safe (idempotent or non-retryable). **Nexus:** `tool_node` is retryable
  (P1-5).
- [ ] Run-level deadline and crash recovery. **Nexus:** no run deadline; stale runs never reaped
  (P0-2, P1-9).
- [ ] Memory read/write is gated and erasure-complete. **Nexus:** write gate exists; erasure is
  cross-store inconsistent (P0-7).
- [ ] Provider concurrency, timeouts and queue depth are observable. **Nexus:** hard 8-slot
  limiter, no acquire timeout, no queue metric (P1-8).
- [ ] Prompt-injection and output guardrails. **Nexus:** guardrail service + PII redaction present.

#### DevOps and SRE
- [ ] Readiness vs liveness separated and wired to the platform. **Nexus:** separated but Render
  uses liveness (P1-3).
- [ ] Migrations run once, before traffic, and fail closed. **Nexus:** backgrounded in-container
  (P1-4).
- [ ] Rolling/blue-green/canary deploys with rollback. **Nexus:** Render redeploy; no documented
  strategy.
- [ ] SLI/SLO/error budget, alerting, runbooks, dashboards. **Nexus:** docs exist; free-tier
  collector weakens proof (P2).
- [ ] Load test in CI/nightly with a stated SLO. **Nexus:** harness exists but is not wired
  (P1-21).
- [ ] Backup/restore + DR drill with RPO/RTO owners. **Nexus:** missing (P1-21).
- [ ] Infrastructure as code and secret management. **Nexus:** `render.yaml` + Dockerfiles; secrets
  `sync: false`.

#### Frontend and ML systems
- [ ] Virtualize long lists; memoize heavy renderers. **Nexus:** full transcript/artifact render
  (P1-18).
- [ ] Keep large payloads out of app state (object URLs, not base64). **Nexus:** inline base64
  (P1-18).
- [ ] Handle pagination and response-shape changes defensively. **Nexus:** archived envelope bug
  (P1-17).
- [ ] Web-vitals and bundle budgets. **Nexus:** dynamic imports and React Compiler present; no
  budget gate audited.
- [ ] Model evaluation, drift monitoring, and metric choice (precision/recall/F1/AUC).
  **Nexus:** evaluation logs exist; drift/rollup not tied to persisted run cost (P0-3).

### 9.3 High-signal corpus scenarios that map to real failures here

The corpus is interview-scenario driven. Four of its scenarios are effectively this audit:

1. *"API normally handles 900 req/s, traffic rises to 2,000, CPU 40%, memory fine, DB healthy,
   yet requests time out — what is the bottleneck?"* (`system_design/30_api_traffic_bottleneck_p1`)
   → Nexus P0-1: connection churn / pooler saturation, invisible to CPU and memory.
2. *"You ran `DELETE` without `WHERE`; 10M rows gone in 3 seconds — how do you recover?"*
   (`sql_dbms/71_sql_delete_recovery_p1`) → Nexus P1-21: no backup/restore drill.
3. *"Why do banks still use SQL when NoSQL is faster?"* (`sql_dbms/143_sql_vs_nosql_p1`)
   → Nexus P0-6/P1-14: transactions and indexes are the reason; per-op commits and missing
   composite indexes erode both.
4. *"Postgres connection issue"* (`sql_dbms/37_postgres_connection_issue_p1`)
   → Nexus P0-1/P1-7: `NullPool` + pgbouncer + 5-connection checkpointer pool.

These are useful as an external check that the failures found in code are exactly the failures a
senior interview loop would probe first.

---

## 10. Limits of this audit

- No production or staging load test was run; capacity numbers are derived from code paths.
- Docker/testcontainers integration tests could not run locally (Docker daemon unavailable);
  the existing CI e2e job is the evidence for that layer.
- No paid LLM calls were made. Cost behaviour is established from the accounting code, not a
  live billing comparison.
- The OCR corpus is interpreted text; diagram-only pages were reviewed separately and are not
  relied on as evidence.
- Secrets were never read into notes, logs, or this document. A previously exposed PAT must
  still be rotated and never re-used.

---

## 11. Evidence index

| Claim | File |
|---|---|
| NullPool + pgbouncer rationale | `backend/app/infrastructure/database/engine.py:31-45` |
| SSE polling / replay | `backend/app/services/runs/log.py:285-391` |
| Run lifecycle, persistence, cost | `backend/app/services/runs/executor.py:140-173,468-512,940-1117` |
| Per-op commits | `backend/app/domain/base_repository.py:56-98`, `domain/conversation/repository.py:342-392` |
| 100-message window / fork | `backend/app/domain/conversation/repository.py:273-329,545-658` |
| Budget / steps | `backend/app/core/spend.py:63-72,315`, `agents/orchestrator/nodes.py:1733,1743,1788` |
| Retry policy | `backend/app/agents/orchestrator/retry_policy.py:280-374` |
| Checkpointer pool | `backend/app/core/config.py:255`, `agents/orchestrator/graph.py:568-610` |
| Provider limiter | `backend/app/infrastructure/ai/litellm_client.py:640-660`, `resilience/guards.py:94-116` |
| Anon rate limit | `backend/app/infrastructure/resilience/rate_limit.py:186-199`, `core/client_ip.py:48-67` |
| Readiness | `render.yaml:50-57`, `backend/app/main.py:728-813` |
| Migrations at boot | `backend/Dockerfile:75-90` |
| Outbox/webhook | `backend/app/services/outbox/{service,worker}.py`, `services/webhooks/service.py:286-302` |
| Erasure | `backend/app/services/auth/account.py:314-455`, `domain/usage/models.py:50-62` |
| Frontend contracts | `frontend/src/lib/api.ts:702-746`, `lib/queries.ts:136-157`, `hooks/useNexusChat.ts:524-543,1526-1530` |
| CI/deploy | `.github/workflows/{ci,nightly,production-deploy}.yml`, `scripts/loadtest/` |
