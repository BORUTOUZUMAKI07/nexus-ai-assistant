/**
 * Nexus AI SDK – Typed API client for the FastAPI backend.
 *
 * Every request hits an /api/* App Router route handler on the Next.js server.
 * Those handlers (src/app/api/...) forward the request to FastAPI with the JWT
 * read from the `nexus_access_token` cookie attached as
 * `Authorization: Bearer <token>` (see lib/proxy.ts), so the token never has
 * to travel in browser-initiated headers.
 */

const API_BASE = "/api";
import { clearSession, SESSION_EXPIRED_EVENT } from "./auth";

// ─── Types (mirror backend Pydantic schemas) ────────────────────────────────

export type ConversationMode = "normal" | "agent" | "code" | "research" | "fast";

export interface Conversation {
  id: string;
  title: string;
  model: string;
  is_pinned: boolean;
  is_archived: boolean;
  project_id: string | null;
  token_count: number;
  created_at: string;
  updated_at: string;
}

export interface Project {
  id: string;
  name: string;
  description: string | null;
  created_at: string;
  updated_at: string;
}

export interface ConversationPage {
  items: Conversation[];
  total: number;
  page: number;
  size: number;
  next_cursor?: string | null;
  has_more?: boolean;
}

export interface MessageCitation {
  filename?: string;
  chunk_index?: number;
  score?: number;
  content_snippet?: string;
  source?: string;
  snippet?: string;
}

export interface MessageToolCall {
  tool_name?: string;
  name?: string;
  tool_input?: Record<string, unknown>;
  args?: unknown;
  tool_call_id?: string;
  status?: string;
  result?: unknown;
}

export interface ConversationMessage {
  id: string;
  role: "user" | "assistant" | "system";
  content: string;
  thought_process: string | null;
  model: string | null;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost_usd?: number;
  citations: MessageCitation[];
  tool_calls: MessageToolCall[];
  user_feedback: string | null;
  created_at: string;
}

export interface ConversationDetail extends Conversation {
  system_prompt: string | null;
  messages: ConversationMessage[];
  has_more_before?: boolean;
  before_cursor?: string | null;
}

export interface UsageStats {
  total_tokens: number;
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  total_cost_usd: number;
  total_requests: number;
  average_latency_ms: number;
}

export interface KnowledgeFile {
  id: string;
  filename: string;
  original_filename?: string;
  status: "pending" | "processing" | "indexed" | "failed";
  size_bytes: number;
  chunk_count: number;
  error_message?: string | null;
  created_at: string;
}

export interface UserSettings {
  id: string;
  user_id: string;
  theme: string;
  default_model: string;
  system_prompt_override: string | null;
  temperature: number;
  max_tokens: number;
  stream_response: boolean;
  enable_memory: boolean;
  enable_tools: boolean;
  custom_settings: Record<string, unknown>;
}

export interface UserSettingsUpdate {
  theme?: string;
  default_model?: string;
  system_prompt_override?: string | null;
  temperature?: number;
  max_tokens?: number;
  stream_response?: boolean;
  enable_memory?: boolean;
  enable_tools?: boolean;
  custom_settings?: Record<string, unknown>;
}

export interface UserMemory {
  id: string;
  user_id: string;
  content: string;
  category: string;
  confidence: number;
  source_conversation_id: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface UserMemoryCreate {
  content: string;
  category?: string;
  confidence?: number;
  source_conversation_id?: string | null;
}

export interface MemoryProvenance {
  source?: string;
  actor?: string;
  conversation_id?: string | null;
  message_ids?: string[];
  trace_id?: string | null;
  model?: string | null;
  metadata?: Record<string, unknown>;
}

export interface CanonicalMemoryItem {
  id: string;
  user_id: string;
  content: string;
  category: string;
  scope: string;
  confidence: number;
  importance: number;
  status: string;
  version: number;
  source_conversation_id: string | null;
  mem0_id: string | null;
  provenance: Record<string, unknown>;
  expires_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CanonicalMemoryEpisode {
  id: string;
  user_id: string;
  conversation_id: string | null;
  summary: string;
  carried_state: Record<string, unknown>;
  source_message_ids: string[];
  span_start: string | null;
  span_end: string | null;
  provenance: Record<string, unknown>;
  confidence: number;
  importance: number;
  status: string;
  version: number;
  expires_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CanonicalMemoryProcedure {
  id: string;
  user_id: string;
  name: string;
  trigger: string;
  steps: string[];
  provenance: Record<string, unknown>;
  confidence: number;
  importance: number;
  success_count: number;
  failure_count: number;
  status: string;
  version: number;
  expires_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CanonicalMemoryWorkingSet {
  id: string;
  user_id: string;
  conversation_id: string;
  snapshot: Record<string, unknown>;
  goal: string | null;
  open_questions: string[];
  artifacts: string[];
  provenance: Record<string, unknown>;
  status: string;
  version: number;
  expires_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface CanonicalMemoryAuditEntry {
  id: string;
  user_id: string;
  action: string;
  target_kind: string;
  target_id: string | null;
  actor: string;
  trace_id: string | null;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  details: Record<string, unknown>;
  created_at: string;
}

export interface APIKey {
  id: string;
  user_id: string;
  provider: string;
  key_preview: string;
  label: string | null;
  is_active: boolean;
  created_at: string;
}

export interface APIKeyCreate {
  provider: string;
  key_value: string;
  label?: string | null;
}

export interface HITLFeedback {
  threadId: string;
  action: "approve" | "reject" | "modify";
  data?: Record<string, unknown>;
}

// ─── Auth helpers ────────────────────────────────────────────────────────────

// The browser never holds a token: /api/* route handlers read the httpOnly
// access cookie server-side and attach Authorization themselves (lib/proxy.ts).
function authHeaders(extra?: Record<string, string>): Record<string, string> {
  return { ...(extra ?? {}) };
}

/**
 * Reduce a parsed error-payload value to a human-readable string.
 *
 * A business error carries `detail` as a string, but a FastAPI
 * request-validation failure (HTTP 422) carries it as an *array* of
 * `{loc, msg, type}` objects. Handing that array to `new Error(...)`
 * stringifies it as "[object Object]", and the sign-in page rendered that
 * verbatim -- telling the user nothing about which field was rejected.
 */
function errorMessageFrom(value: unknown): string | null {
  if (typeof value === "string") return value.trim() ? value : null;
  if (Array.isArray(value)) {
    const messages = value
      .map((item) =>
        item && typeof item === "object" && "msg" in item
          ? String((item as { msg: unknown }).msg)
          : null,
      )
      .filter((msg): msg is string => Boolean(msg && msg.trim()));
    return messages.length > 0 ? messages.join("; ") : null;
  }
  if (value && typeof value === "object" && "msg" in value) {
    const msg = (value as { msg: unknown }).msg;
    return typeof msg === "string" && msg.trim() ? msg : null;
  }
  return null;
}

async function parseError(res: Response, fallback: string): Promise<Error> {
  const body = (await res.json().catch(() => null)) as
    | { detail?: unknown; error?: unknown }
    | null;
  return new Error(
    errorMessageFrom(body?.detail) ?? errorMessageFrom(body?.error) ?? fallback,
  );
}

// Backend cold start (imports + schema sync) can take 30-60s, so gateway-style
// statuses returned by the /api/* proxy when the backend is momentarily
// unreachable (503) are retried with exponential backoff — letting the UI
// self-heal instead of showing a permanent error. The proxy turns a refused
// connection into a clean 503, so only HTTP gateway statuses are retried; a
// thrown fetch error means Next itself failed and fails fast. Auth/business
// errors (401/4xx) surface immediately.
const TRANSIENT_STATUS = new Set([429, 502, 503, 504]);
const DEFAULT_RETRY_ATTEMPTS = 6;
const DEFAULT_RETRY_BASE_DELAY_MS = 1000;
const RETRY_MAX_DELAY_MS = 16000;

export interface FetchRetryOptions {
  attempts?: number;
  baseDelayMs?: number;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// ─── Silent session refresh ───────────────────────────────────────────────────
// The backend access token expires after ACCESS_TOKEN_EXPIRE_MINUTES and the
// refresh token is single-use (rotated on every exchange). When an
// authenticated call comes back 401, POST /api/auth/refresh — which reads the
// httpOnly refresh cookie server-side, exchanges it, and re-bakes both cookies
// — then retry the request once. Only one refresh may run at a time; if it
// fails the session is cleared and the app is bounced to /signin.

const NO_AUTO_REFRESH_PATHS = [
  "/api/auth/login",
  "/api/auth/register",
  "/api/auth/refresh",
  // A verification link is followed while signed out. A 401 here means the
  // token is bad, not that the session expired; refreshing would clear the
  // session and hide the real error.
  "/api/auth/verify-email",
  "/api/auth/2fa/verify",
  "/api/auth/logout",
];

const NO_AUTO_REFRESH_PREFIXES = [
  // OAuth start/list endpoints are pre-session; a 401 must not trigger a
  // refresh loop or a fake "session expired" UX on the sign-in screen.
  "/api/auth/oauth",
];

function isAuthRoute(url: string): boolean {
  // Exact match on the path, or the path with a query string appended. This
  // used to be `url.includes(path)`, which meant any URL merely *containing*
  // one of these substrings silently opted out of session recovery - a
  // hypothetical `/api/auth/refresh-status`, or any path with "refresh" in it,
  // would have been excluded from the 401 retry. Nothing collides today, which
  // is exactly why it would have been introduced unnoticed.
  const path = url.split("?")[0];
  if (NO_AUTO_REFRESH_PREFIXES.some((p) => path === p || path.startsWith(`${p}/`))) return true;
  return NO_AUTO_REFRESH_PATHS.some((p) => path === p);
}

let refreshInFlight: Promise<boolean> | null = null;

// ─── Cross-tab refresh coordination ───────────────────────────────────────────
//
// refreshInFlight above only serialises refreshes *within* one tab. Two tabs
// whose access tokens expire together each fire their own refresh carrying the
// same httpOnly cookie, and the server cannot distinguish that from a stolen
// token being replayed -- so it revoked every session and the user was logged
// out of everything just for opening a second tab.
//
// A BroadcastChannel elects one refresher per browser. The other tabs wait for
// the result instead of calling the backend, which removes the race at the
// source. The server-side grace window (REFRESH_REUSE_GRACE_SECONDS) covers the
// cases this cannot: two devices, or a tab that dies mid-refresh.

const REFRESH_CHANNEL = "nexus:auth-refresh";
/** How long a follower waits for the leader to report success. */
const REFRESH_WAIT_MS = 5000;
/**
 * How long a contender collects claims before declaring itself leader.
 *
 * This must be comfortably longer than ``REFRESH_BEAT_MS``, and that relation is
 * the load-bearing invariant, not the absolute values. BroadcastChannel does not
 * replay, so a tab that opens after the leader already claimed never sees that
 * claim; it can only learn the lock is held by hearing a later heartbeat. If
 * the election were shorter than the beat, a tab that arrived just after a beat
 * would sit out the whole window in silence, conclude it won, and race the
 * leader -- reintroducing the double refresh this exists to prevent. With the
 * beat faster than the election, any tab that starts hears a heartbeat several
 * times over before it has to decide.
 *
 * The cost is one extra heartbeat interval of latency on a refresh that happens
 * roughly once an hour, in exchange for correctness.
 */
const REFRESH_ELECTION_MS = 150;
/** How often the leader re-announces that it still holds the lock. */
const REFRESH_BEAT_MS = 50;
/** How long a leader may hold the claim before followers assume it died. */
const REFRESH_LOCK_TTL_MS = 10_000;
/**
 * Identifies this tab for the lifetime of the document.
 *
 * It has two jobs: recognising the echo of our own messages, and being the base
 * of the nonce that separates two claims made in the same millisecond. A
 * collision between two tabs would make them each ignore the other's claim and
 * both refresh, so this wants real entropy -- 52 bits from `Math.random` is
 * plenty for two or three tabs in one browser, and the `claimSeq` suffix
 * removes any repeat within this tab.
 */
const TAB_ID = Math.random().toString(36).slice(2);
let claimSeq = 0;

interface RefreshMessage {
  /** "claim": I am contending. "done": the cookies are re-baked. */
  type: "claim" | "done";
  /** Unique per attempt, so a tab ignores the echo of its own message. */
  nonce: string;
  /**
   * When this refresh round started (ms since epoch). Carried on every claim
   * from the same round, heartbeats included, so it identifies the round rather
   * than the message. This is what makes leadership stable: a tab that joins
   * late sees the incumbent's *earlier* timestamp and stands down, whereas
   * comparing nonces would let a latecomer with a smaller nonce outrank a
   * leader that is already mid-exchange.
   */
  at: number;
}

/**
 * The channel, tagged with the nonce this tab won (if any). A property beats
 * threading a second return value through every step: the nonce is only needed
 * when announcing the result, and the channel is the thing that carries it.
 */
type RefreshChannel = BroadcastChannel & { __nonce: string; __at: number };

function nextNonce(): string {
  claimSeq += 1;
  return `${TAB_ID}:${claimSeq}`;
}

/**
 * Open a channel for electing this round's refresher, or null if this
 * environment cannot.
 *
 * Two separate failures are covered. During server rendering there is no browser
 * to coordinate with -- and `BroadcastChannel` does exist as a Node global, so
 * without the guard we would quietly open a channel to nobody and hold the event
 * loop open with it. In the browser, the constructor can be missing or can
 * refuse; the try/catch covers both, because an absent `BroadcastChannel` is just
 * a `ReferenceError` like any other. Checking `in window` beforehand would be a
 * second spelling of the same thing, and an untestable one.
 */
function openRefreshChannel(): RefreshChannel | null {
  if (typeof window === "undefined") return null;
  try {
    // __nonce starts empty and is filled in by runElection; the leader is the
    // only one that reads it back.
    return Object.assign(new BroadcastChannel(REFRESH_CHANNEL), {
      __nonce: "",
      __at: 0,
    }) as RefreshChannel;
  } catch {
    return null;
  }
}

async function refreshAccessToken(): Promise<boolean> {
  if (!refreshInFlight) {
    refreshInFlight = runRefresh().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

async function runRefresh(): Promise<boolean> {
  const ch = openRefreshChannel();
  let stopBeating: (() => void) | null = null;

  try {
    if (ch) {
      if (!(await runElection(ch))) {
        // Another tab is the leader. Wait for it to report rather than guessing:
        // claiming first is not the same as succeeding, and returning early would
        // retry the original request against a token that is still expired.
        return await waitForPeerDone(ch);
      }
      // We lead. Keep re-announcing until we are finished, so a tab that starts
      // *after* us learns the lock is held instead of racing us.
      stopBeating = startBeating(ch, ch.__nonce, ch.__at);
    }

    // No body needed: the route handler reads the refresh token from its
    // httpOnly cookie. The browser attaches it automatically.
    const res = await fetch(`${API_BASE}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    const ok = res.ok
      ? Boolean(
          ((await res.json().catch(() => null)) as { ok?: boolean } | null)?.ok,
        )
      : false;
    if (ch && ok) {
      // Announce the result under *our* nonce. The tabs that stood down are
      // waiting on this message, and a nonce they never sent themselves is
      // unambiguous -- whereas a fixed "leader" tag would also match messages from
      // a different refresh round that happened to overlap this one.
      ch.postMessage({
        type: "done",
        nonce: ch.__nonce,
        at: ch.__at,
      } satisfies RefreshMessage);
    }
    return ok;
  } finally {
    // A failed exchange is still the end of this refresh round. Leaving the
    // heartbeat or the channel open kept a leaderless lock alive in the tab and
    // made later elections defer to a process that was never coming back.
    stopBeating?.();
    ch?.close();
  }
}

/**
 * Contend for the refresh lock. Returns true if this tab should do the
 * exchange, false if a peer is already handling it.
 *
 * The tie-break is the important part, and getting it wrong is worse than not
 * having it. Tabs waking together all broadcast a claim at the same moment and
 * each sees the others', so the obvious rule -- "someone else claimed, so I
 * stand down" -- makes *every* tab stand down and nobody refreshes at all,
 * turning a race into a deadlock. So leadership is a total order: the earliest
 * round wins, and the nonce only separates claims made in the same millisecond.
 * Exactly one tab ever proceeds.
 *
 * A peer that is already mid-exchange needs no special case -- its round started
 * earlier, so a tab joining now sees a smaller ``at`` and stands down.
 */
async function runElection(ch: RefreshChannel): Promise<boolean> {
  const nonce = nextNonce();
  // One timestamp per refresh round, reused on every heartbeat. It has to be
  // captured once: a leader that stamped each beat afresh would look newer than
  // a tab that joined after it, and that tab would refuse to defer to it.
  const at = Date.now();
  ch.__nonce = nonce;
  ch.__at = at;
  return new Promise<boolean>((resolve) => {
    let beaten = false;
    let settled = false;

    const finish = (result: boolean) => {
      if (settled) return;
      settled = true;
      clearTimeout(electionTimer);
      clearTimeout(lockTimer);
      ch.removeEventListener("message", onMessage);
      resolve(result);
    };

    function onMessage(event: MessageEvent) {
      const msg = event.data as RefreshMessage | null;
      if (!msg || msg.nonce === nonce) return;
      if (msg.type === "done") {
        // A leader already finished; nothing to contend for.
        finish(false);
        return;
      }
      // An *earlier* round outranks ours: that tab has been waiting longer, and
      // may already be mid-exchange. A later one is a tab that started after us
      // and will defer to us instead.
      //
      // This is why the ordering is by timestamp and not by nonce. A tab that
      // joins late with a small nonce would otherwise outrank a leader already
      // holding the lock, and both would refresh. Nonce only breaks ties within
      // the same millisecond, which is what genuinely simultaneous claims look
      // like, and a total order there means exactly one of them proceeds.
      const older = msg.at < at || (msg.at === at && msg.nonce < nonce);
      if (older) {
        beaten = true;
        finish(false);
      }
    }

    const electionTimer = setTimeout(() => finish(!beaten), REFRESH_ELECTION_MS);
    // If the leader dies between claiming and reporting, followers must not wait
    // forever: past the lock TTL, take over.
    const lockTimer = setTimeout(() => finish(!beaten), REFRESH_LOCK_TTL_MS);

    ch.addEventListener("message", onMessage);
    postClaim(ch, nonce, at);
  });
}

function postClaim(ch: RefreshChannel, nonce: string, at: number) {
  ch.postMessage({ type: "claim", nonce, at } satisfies RefreshMessage);
}

/**
 * Re-announce leadership on a timer until stopped.
 *
 * BroadcastChannel does not replay, so a tab that opens after we claimed never
 * sees that claim. Without the heartbeat it would time out its own election and
 * race us, reintroducing the exact double-refresh this exists to prevent. The
 * heartbeat also covers the leader's own channel being the only one open.
 */
function startBeating(ch: RefreshChannel, nonce: string, at: number): () => void {
  const timer = setInterval(() => {
    postClaim(ch, nonce, at);
  }, REFRESH_BEAT_MS);
  return () => clearInterval(timer);
}

/** Wait for the elected refresher to report that the cookies were re-baked. */
function waitForPeerDone(ch: RefreshChannel): Promise<boolean> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(false), REFRESH_WAIT_MS);
    ch.onmessage = (event: MessageEvent) => {
      if ((event.data as RefreshMessage | null)?.type === "done") {
        clearTimeout(timer);
        resolve(true);
      }
    };
  });
}

function notifySessionExpired(): void {
  if (typeof window === "undefined") return;
  try {
    window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
  } catch {
    // Event dispatch must never break the caller on exotic environments.
  }
}

async function nexusFetch(
  url: string,
  init: RequestInit | undefined,
  retried = false
): Promise<Response> {
  const res = await fetch(url, init);
  if (res.status === 401 && !retried && !isAuthRoute(url)) {
    if (await refreshAccessToken()) {
      // Cookies were re-baked server-side; retry the identical request.
      return nexusFetch(url, init, true);
    }
    // Terminal: refresh declined or refresh token already gone.
    await clearSession();
    notifySessionExpired();
  }
  return res;
}

/**
 * A plain `fetch` that heals an expired access token before giving up.
 *
 * Exported because the chat stream is not an ordinary JSON call: it consumes a
 * `ReadableStream` and therefore cannot go through the JSON helpers above. It
 * used to use a bare `fetch`, which made it the one authenticated call in the
 * app with no session recovery. An hour into a session, sending a message
 * produced a raw "Backend returned 401" banner instead of quietly refreshing,
 * even though every other call self-healed. Reusing the same single-flight,
 * cross-tab-elected refresh keeps one recovery implementation rather than two
 * that can drift apart.
 */
export const fetchWithSessionRecovery = nexusFetch;

async function fetchWithRetry(
  url: string,
  init: RequestInit | undefined,
  options: FetchRetryOptions = {}
): Promise<Response> {
  const attempts = Math.max(1, options.attempts ?? DEFAULT_RETRY_ATTEMPTS);
  const baseDelayMs = Math.max(
    0,
    options.baseDelayMs ?? DEFAULT_RETRY_BASE_DELAY_MS
  );
  let lastStatus = 503;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    const res = await nexusFetch(url, init);
    if (!TRANSIENT_STATUS.has(res.status)) return res;
    lastStatus = res.status;
    if (attempt < attempts) {
      const delay = Math.min(
        baseDelayMs * 2 ** (attempt - 1),
        RETRY_MAX_DELAY_MS
      );
      await sleep(delay + Math.random() * 250);
    }
  }
  throw new Error(`Backend unavailable (${lastStatus})`);
}

// ─── Conversations ───────────────────────────────────────────────────────────

export async function fetchConversations(
  page = 1,
  size = 50,
  retry: FetchRetryOptions = {},
  cursor?: string | null,
): Promise<ConversationPage> {
  const limit = size;
  const offset = (page - 1) * size;
  const cursorQuery = cursor ? `&cursor=${encodeURIComponent(cursor)}` : `&offset=${offset}`;
  const res = await fetchWithRetry(
    `${API_BASE}/conversations?limit=${limit}${cursorQuery}&archived=false`,
    { headers: authHeaders() },
    retry
  );
  if (!res.ok) throw new Error(`Fetch conversations failed: ${res.status}`);
  const data = await res.json();
  if (Array.isArray(data)) {
    return { items: data, total: data.length, page, size };
  }
  return {
    items: data.items ?? [],
    total: data.items ? data.items.length : 0,
    page,
    size,
    next_cursor: data.next_cursor ?? null,
    has_more: data.has_more ?? false,
  };
}

/**
 * Archived conversations.
 *
 * `fetchConversations` hardcodes `archived=false`, so before this there was no
 * way to see an archived chat again — and no UI to archive one either, even
 * though the PATCH endpoint accepted `is_archived`.
 */
export async function fetchArchivedConversations(): Promise<Conversation[]> {
  const res = await fetchWithRetry(
    `${API_BASE}/conversations?limit=50&offset=0&archived=true`,
    { headers: authHeaders() },
    {},
  );
  if (!res.ok) throw new Error(`Fetch archived conversations failed: ${res.status}`);
  return res.json();
}

export async function fetchConversation(
  id: string,
  options: (FetchRetryOptions & { before?: string; limit?: number }) = {}
): Promise<ConversationDetail> {
  const { before, limit, ...retry } = options;
  const params = new URLSearchParams();
  if (before) params.set("before", before);
  if (typeof limit === "number") params.set("limit", String(limit));
  const qs = params.toString();
  const res = await fetchWithRetry(
    `${API_BASE}/conversations/${id}${qs ? `?${qs}` : ""}`,
    { headers: authHeaders() },
    retry
  );
  if (!res.ok) throw new Error(`Fetch conversation failed: ${res.status}`);
  return res.json();
}

/**
 * Creates a conversation.
 *
 * `mode` is deliberately NOT sent, even though the signature still accepts it.
 * `ConversationCreate` in the backend is `extra="forbid"` and declares only
 * `title`, `model`, `system_prompt` and `is_pinned` — so including `mode` made
 * *every* call fail with a 422, and the failure was invisible because both call
 * sites swallow it into a `console.warn`. That is why "New Chat" appeared to
 * work in the UI: it went through the stream endpoint's own conversation
 * creation, and this call had already failed.
 *
 * The value was also never used. There is no mode column on `Conversation`, and
 * `ConversationService.create_conversation` reads only title/model/system_prompt.
 * Mode is a property of a *message*, not a conversation: it travels on
 * `StreamChatRequest.mode` and is chosen per send. Keeping it in the parameter
 * list avoids churning the two call sites for a field that has no server-side
 * meaning; it is accepted and discarded.
 */
export async function createConversation(
  titleOrOptions?:
    | string
    | { title?: string; mode?: ConversationMode; model?: string },
  // Retained for call-site compatibility. Not forwarded: see above. The leading
  // underscore is the TypeScript convention for "deliberately unread", which is
  // exactly what this is, and it keeps the lint rule quiet without a suppression.
  _mode?: ConversationMode,
  model?: string
): Promise<Conversation> {
  let title = "New Conversation";
  let convModel = model;
  if (typeof titleOrOptions === "object" && titleOrOptions !== null) {
    title = titleOrOptions.title ?? "New Conversation";
    convModel = titleOrOptions.model;
  } else if (typeof titleOrOptions === "string") {
    title = titleOrOptions;
  }

  const res = await nexusFetch(`${API_BASE}/conversations`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    // Exactly the fields `ConversationCreate` accepts. The backend is
    // `extra="forbid"`, so this object and that schema must stay in agreement —
    // adding a key here is a 422 in production, not a type error locally.
    body: JSON.stringify({
      title,
      ...(convModel ? { model: convModel } : {}),
    }),
  });
  if (!res.ok) throw new Error(`Create conversation failed: ${res.status}`);
  return res.json();
}

export async function deleteConversation(id: string): Promise<void> {
  const res = await nexusFetch(`${API_BASE}/conversations/${id}`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!res.ok && res.status !== 404) {
    throw new Error(`Delete conversation failed: ${res.status}`);
  }
}

export async function updateConversation(
  id: string,
  patch: { title?: string; is_pinned?: boolean; is_archived?: boolean; project_id?: string | null }
): Promise<Conversation> {
  const res = await nexusFetch(`${API_BASE}/conversations/${id}`, {
    method: "PATCH",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Update conversation failed: ${res.status}`);
  return res.json();
}

export async function fetchProjects(): Promise<Project[]> {
  const res = await nexusFetch(`${API_BASE}/projects`, { headers: authHeaders() });
  if (!res.ok) return [];
  return res.json();
}

export async function createProject(name: string): Promise<Project> {
  const res = await nexusFetch(`${API_BASE}/projects`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ name }),
  });
  if (!res.ok) throw new Error(`Create project failed: ${res.status}`);
  return res.json();
}

export async function updateProject(id: string, patch: { name?: string; description?: string | null }): Promise<Project> {
  const res = await nexusFetch(`${API_BASE}/projects/${id}`, {
    method: "PATCH",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Update project failed: ${res.status}`);
  return res.json();
}

export async function deleteProject(id: string): Promise<void> {
  const res = await nexusFetch(`${API_BASE}/projects/${id}`, { method: "DELETE", headers: authHeaders() });
  if (!res.ok && res.status !== 404) throw new Error(`Delete project failed: ${res.status}`);
}

export async function moveConversationToProject(id: string, projectId: string | null): Promise<Conversation> {
  const res = await nexusFetch(`${API_BASE}/conversations/${id}`, {
    method: "PATCH",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ project_id: projectId }),
  });
  if (!res.ok) throw new Error(`Move conversation failed: ${res.status}`);
  return res.json();
}

/**
 * Fork a conversation at a message.
 *
 * `forkMessageId` is optional and is deliberately dropped unless it is a server
 * message id (a UUID). A turn streamed live keeps a client-side `msg-<ts>` id
 * until the transcript is reloaded from the server, so passing it through would
 * have the backend reject the whole request with a 422 `uuid_parsing` error --
 * which is exactly what "fork does nothing after a fresh answer" looked like.
 * Omitting it makes the backend fork at the latest persisted message, the only
 * fork point the UI offers.
 */
const SERVER_MESSAGE_ID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export async function forkConversation(
  id: string,
  forkMessageId?: string | null,
  branchName?: string
): Promise<Conversation> {
  const body: Record<string, unknown> = {
    branch_name: branchName ?? "Forked Branch",
  };
  if (forkMessageId && SERVER_MESSAGE_ID_RE.test(forkMessageId)) {
    body.fork_message_id = forkMessageId;
  }
  const res = await nexusFetch(`${API_BASE}/conversations/${id}/fork`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`Fork conversation failed: ${res.status}`);
  return res.json();
}

/**
 * Delete a turn. Returns how many rows the server removed.
 *
 * The count is returned rather than discarded because the client's optimistic
 * update cannot know it: deleting a user turn also removes the assistant reply
 * the server found after it. The caller trims its own list to match.
 */
export async function deleteMessage(
  conversationId: string,
  messageId: string
): Promise<{ deleted: number }> {
  const res = await nexusFetch(
    `${API_BASE}/conversations/${conversationId}/messages/${messageId}`,
    { method: "DELETE", headers: authHeaders() }
  );
  if (!res.ok) throw new Error(`Delete message failed: ${res.status}`);
  return res.json();
}

/**
 * Edit a user turn. The backend truncates every message after it (a time-travel
 * edit) and returns the updated row.
 */
export async function editMessage(
  conversationId: string,
  messageId: string,
  content: string
): Promise<ConversationMessage> {
  const res = await nexusFetch(
    `${API_BASE}/conversations/${conversationId}/messages/${messageId}`,
    {
      method: "PATCH",
      headers: authHeaders({ "Content-Type": "application/json" }),
      // `MessageEdit` is `extra="forbid"`, so this must carry `content` and
      // nothing else — a stray key is a 422 in production, not a type error.
      body: JSON.stringify({ content }),
    }
  );
  if (!res.ok) throw new Error(`Edit message failed: ${res.status}`);
  return res.json();
}

/**
 * Drop an assistant reply and return the prompt that produced it, so the caller
 * can re-run the turn. The server deletes first, which keeps the transcript
 * consistent even if the resend never completes.
 */
export async function regenerateMessage(
  conversationId: string,
  messageId: string
): Promise<{ prompt: string; user_message_id: string }> {
  const res = await nexusFetch(
    `${API_BASE}/conversations/${conversationId}/messages/${messageId}/regenerate`,
    { method: "POST", headers: authHeaders() }
  );
  if (!res.ok) throw new Error(`Regenerate failed: ${res.status}`);
  return res.json();
}

// ─── Knowledge / Files ───────────────────────────────────────────────────────

export async function fetchKnowledgeFiles(
  retry: FetchRetryOptions = {}
): Promise<KnowledgeFile[]> {
  const res = await fetchWithRetry(
    `${API_BASE}/files`,
    { headers: authHeaders() },
    retry
  );
  if (!res.ok) throw new Error(`Fetch files failed: ${res.status}`);
  return res.json();
}

export async function uploadFile(file: File): Promise<KnowledgeFile> {
  const form = new FormData();
  form.append("file", file);
  const res = await nexusFetch(`${API_BASE}/files/upload`, {
    method: "POST",
    headers: authHeaders(),
    body: form,
  });
  if (!res.ok) {
    // A 413 is the one failure the server explains better than we can: the body
    // names the file's size, the limit and the fix. Every other status keeps the
    // status-only message, because a generic 500 body says less than the code.
    if (res.status === 413) throw await parseError(res, "Upload failed: 413");
    throw new Error(`Upload failed: ${res.status}`);
  }
  return res.json();
}

export async function deleteFile(id: string): Promise<void> {
  const res = await nexusFetch(`${API_BASE}/files/${id}`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!res.ok && res.status !== 404) {
    throw new Error(`Delete file failed: ${res.status}`);
  }
}

export interface FileDownload {
  download_url: string;
  filename: string;
  content_type: string;
  size_bytes: number;
}

/** Resolve a signed download URL for a file; the client navigates to it directly. */
export async function fetchFileDownload(id: string): Promise<FileDownload> {
  const res = await nexusFetch(`${API_BASE}/files/${id}/download`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`Fetch download failed: ${res.status}`);
  return res.json();
}

export async function ragQuery(query: string, topK = 5): Promise<{
  citations: MessageCitation[];
  query: string;
  took_ms?: number;
}> {
  const res = await nexusFetch(`${API_BASE}/files/rag/query`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ query, top_k: topK }),
  });
  if (!res.ok) throw new Error(`RAG query failed: ${res.status}`);
  return res.json();
}

// ─── Usage ───────────────────────────────────────────────────────────────────

export async function fetchUsage(): Promise<UsageStats> {
  const res = await nexusFetch(`${API_BASE}/usage/summary`, { headers: authHeaders() });
  if (!res.ok) throw new Error(`Fetch usage failed: ${res.status}`);
  return res.json();
}

// ─── Settings ────────────────────────────────────────────────────────────────

export async function fetchSettings(): Promise<UserSettings> {
  const res = await nexusFetch(`${API_BASE}/settings`, { headers: authHeaders() });
  if (!res.ok) throw new Error(`Fetch settings failed: ${res.status}`);
  return res.json();
}

export async function updateSettings(
  patch: UserSettingsUpdate
): Promise<UserSettings> {
  const res = await nexusFetch(`${API_BASE}/settings`, {
    method: "PUT",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Update settings failed: ${res.status}`);
  return res.json();
}

export async function fetchMemories(): Promise<UserMemory[]> {
  const res = await nexusFetch(`${API_BASE}/settings/memories`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`Fetch memories failed: ${res.status}`);
  return res.json();
}

export async function createMemory(memory: UserMemoryCreate): Promise<UserMemory> {
  const res = await nexusFetch(`${API_BASE}/settings/memories`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(memory),
  });
  if (!res.ok) throw new Error(`Create memory failed: ${res.status}`);
  return res.json();
}

export async function deleteMemory(id: string): Promise<void> {
  const res = await nexusFetch(`${API_BASE}/settings/memories/${id}`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!res.ok && res.status !== 404) {
    throw new Error(`Delete memory failed: ${res.status}`);
  }
}

export async function fetchCanonicalMemoryItems(): Promise<CanonicalMemoryItem[]> {
  const res = await nexusFetch(`${API_BASE}/settings/memory/items`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`Fetch memory items failed: ${res.status}`);
  return res.json();
}

export async function fetchCanonicalMemoryEpisodes(
  conversationId?: string
): Promise<CanonicalMemoryEpisode[]> {
  const query = conversationId
    ? `?conversation_id=${encodeURIComponent(conversationId)}`
    : "";
  const res = await nexusFetch(`${API_BASE}/settings/memory/episodes${query}`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`Fetch memory episodes failed: ${res.status}`);
  return res.json();
}

export async function fetchCanonicalMemoryProcedures(): Promise<
  CanonicalMemoryProcedure[]
> {
  const res = await nexusFetch(`${API_BASE}/settings/memory/procedures`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`Fetch memory procedures failed: ${res.status}`);
  return res.json();
}

export async function fetchCanonicalMemoryWorkingSets(): Promise<
  CanonicalMemoryWorkingSet[]
> {
  const res = await nexusFetch(`${API_BASE}/settings/memory/working`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`Fetch working memory failed: ${res.status}`);
  return res.json();
}

export async function fetchCanonicalMemoryAudit(): Promise<
  CanonicalMemoryAuditEntry[]
> {
  const res = await nexusFetch(`${API_BASE}/settings/memory/audit`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`Fetch memory audit failed: ${res.status}`);
  return res.json();
}

export async function fetchAPIKeys(): Promise<APIKey[]> {
  const res = await nexusFetch(`${API_BASE}/settings/keys`, { headers: authHeaders() });
  if (!res.ok) throw new Error(`Fetch API keys failed: ${res.status}`);
  return res.json();
}

export async function addAPIKey(key: APIKeyCreate): Promise<APIKey> {
  const res = await nexusFetch(`${API_BASE}/settings/keys`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(key),
  });
  if (!res.ok) throw new Error(`Add API key failed: ${res.status}`);
  return res.json();
}

export async function deleteAPIKey(id: string): Promise<void> {
  const res = await nexusFetch(`${API_BASE}/settings/keys/${id}`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!res.ok && res.status !== 404) {
    throw new Error(`Delete API key failed: ${res.status}`);
  }
}

// ─── Message Feedback ─────────────────────────────────────────────────────────

export async function sendMessageFeedback(
  conversationId: string,
  messageId: string,
  feedback: "thumbs_up" | "thumbs_down",
  note?: string
): Promise<{ status: string }> {
  const res = await nexusFetch(
    `${API_BASE}/conversations/${conversationId}/messages/${messageId}/feedback`,
    {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ feedback, feedback_note: note ?? null }),
    }
  );
  if (!res.ok) throw new Error(`Feedback failed: ${res.status}`);
  return res.json();
}

// ─── HITL ────────────────────────────────────────────────────────────────────

export async function sendHITLFeedback(
  feedback: HITLFeedback
): Promise<{ status: string; run_id?: string }> {
  // `/api/hitl` is a bespoke BFF route that reads `threadId`/`action`/`data`
  // from the body and forwards them to `POST /api/v1/conversations/{threadId}/hitl`
  // with the session bearer token attached server-side.
  const res = await nexusFetch(`${API_BASE}/hitl`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(feedback),
  });
  if (!res.ok) throw new Error(`HITL feedback failed: ${res.status}`);
  return res.json();
}

// ─── Authentication ──────────────────────────────────────────────────────────

export interface CurrentUser {
  id?: string;
  email?: string;
  role?: string;
  [key: string]: unknown;
}

/**
 * Resolves the caller's session via /api/auth/me. The browser cannot read the
 * httpOnly access cookie, so this server-side probe is the source of truth for
 * "am I signed in" and which UI sections (e.g. Admin) are visible.
 */
export type SessionProbe = {
  authenticated: boolean;
  user?: CurrentUser;
  /**
   * The probe could not reach the backend, so `authenticated` is *not* a
   * verdict. `/api/auth/me` answers 503 in that case (a cold start, a timeout)
   * rather than claiming signed-out, and the caller must retry instead of
   * showing the login form.
   */
  unavailable?: boolean;
};

export async function fetchCurrentUser(): Promise<SessionProbe> {
  try {
    const res = await fetch(`${API_BASE}/auth/me`, {
      method: "GET",
      cache: "no-store",
    });
    if (res.status === 503) return { authenticated: false, unavailable: true };
    if (!res.ok) return { authenticated: false };
    const data = (await res.json().catch(() => null)) as {
      authenticated?: boolean;
      user?: CurrentUser;
    } | null;
    // A 200 this route cannot be parsed is a broken response, not a session
    // answer; say so instead of guessing.
    if (!data) return { authenticated: false, unavailable: true };
    return { authenticated: Boolean(data.authenticated), user: data.user };
  } catch {
    return { authenticated: false, unavailable: true };
  }
}

/**
 * Human-readable text for a cold-start 503.
 *
 * `parseError` surfaces the backend's machine detail, which is exactly right for
 * an API client and useless to a person: the first sign-up after an idle period
 * used to fail with the literal word "backend_timeout".
 */
function friendlyAuthError(err: Error): Error {
  if (err.message === "backend_timeout" || err.message === "backend_unavailable") {
    return new Error(
      "Nexus is still waking up after being idle. We retried a few times — please try again in a moment."
    );
  }
  return err;
}

/** Auth POSTs that survive a backend cold start.
 *
 * The proxy gives up on one upstream attempt after 55s, but a Render free-plan
 * instance waking from idle can take longer than that, so a single POST turned a
 * normal cold start into a hard failure for the first user. Retrying the *same*
 * call (each attempt is its own request, so no platform timeout is exceeded)
 * lets the second or third attempt land on a warm backend.
 *
 * Register is safe to repeat: if the first attempt actually created the account
 * before the proxy gave up, the retry answers 409 and the caller falls through to
 * login with the same credentials.
 */
async function authPostWithWakeRetry(
  url: string,
  payload: unknown,
  attempts = 4,
): Promise<Response> {
  let last: Response | null = null;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    const res = await nexusFetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!TRANSIENT_STATUS.has(res.status)) return res;
    last = res;
    if (attempt < attempts) await sleep(Math.min(5000 * attempt, 20000));
  }
  return last as Response;
}

export async function registerUser(payload: {
  email: string;
  username: string;
  password: string;
  full_name?: string;
}): Promise<{ id: string; email: string; username: string }> {
  const res = await authPostWithWakeRetry(`${API_BASE}/auth/register`, payload);
  if (!res.ok) {
    const err = await parseError(res, "Registration failed");
    // The status travels with the error: a 409 after a cold-start retry means the
    // timeout swallowed a registration that did land, and the caller should sign
    // in instead of reporting "registration failed".
    throw Object.assign(friendlyAuthError(err), { status: res.status });
  }
  return res.json();
}

export interface LoginResult {
  ok: boolean;
  /** Present when a TOTP-enabled account still needs a second factor. */
  status?: string;
  /** Lifetime of the BFF's hidden preauth challenge, in seconds. */
  expires_in?: number;
}

export async function loginUser(payload: {
  email: string;
  password: string;
}): Promise<LoginResult> {
  const res = await authPostWithWakeRetry(`${API_BASE}/auth/login`, payload);
  if (!res.ok) {
    const retryAfter = res.headers.get("Retry-After");
    throw Object.assign(
      friendlyAuthError(await parseError(res, "Invalid email or password")),
      { retryAfter: retryAfter ? parseInt(retryAfter, 10) : undefined },
    );
  }
  return (await res.json()) as LoginResult;
}

/** Complete a TOTP challenge. The preauth token stays in a BFF-only cookie. */
export async function verifyTwoFactor(code: string): Promise<{ ok: boolean }> {
  const res = await authPostWithWakeRetry(`${API_BASE}/auth/2fa/verify`, { code });
  if (!res.ok) {
    throw await parseError(res, "Two-factor verification failed");
  }
  return (await res.json()) as { ok: boolean };
}

export interface TwoFactorStatus {
  enabled: boolean;
}

export interface TwoFactorSetup {
  secret: string;
  otpauth_uri: string;
}

export async function getTwoFactorStatus(): Promise<TwoFactorStatus> {
  const res = await nexusFetch(`${API_BASE}/auth/2fa/status`, undefined);
  if (!res.ok) {
    throw await parseError(res, "Could not load two-factor status");
  }
  return (await res.json()) as TwoFactorStatus;
}

export async function setupTwoFactor(): Promise<TwoFactorSetup> {
  const res = await nexusFetch(`${API_BASE}/auth/2fa/setup`, {
    method: "POST",
    headers: authHeaders(),
  });
  if (!res.ok) {
    throw await parseError(res, "Could not start two-factor enrollment");
  }
  return (await res.json()) as TwoFactorSetup;
}

export async function enableTwoFactor(code: string): Promise<{ status: string }> {
  const res = await nexusFetch(`${API_BASE}/auth/2fa/enable`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ code }),
  });
  if (!res.ok) {
    throw await parseError(res, "Could not enable two-factor authentication");
  }
  return (await res.json()) as { status: string };
}

export async function disableTwoFactor(code: string): Promise<{ status: string }> {
  const res = await nexusFetch(`${API_BASE}/auth/2fa/disable`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ code }),
  });
  if (!res.ok) {
    throw await parseError(res, "Could not disable two-factor authentication");
  }
  return (await res.json()) as { status: string };
}

/** Redeem the token in an email verification link (no session required). */
export async function verifyEmailToken(token: string): Promise<CurrentUser> {
  const res = await nexusFetch(`${API_BASE}/auth/verify-email`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token }),
  });
  if (!res.ok) {
    throw await parseError(res, "Email verification failed");
  }
  return (await res.json()) as CurrentUser;
}

/**
 * Ask the backend to email a password-reset link (no session required).
 *
 * The response is deliberately identical for known and unknown addresses, so
 * callers must show the same neutral confirmation either way; do not assume a
 * 2xx means an account exists. A cold-start retry can re-send the mail if the
 * first attempt reached the backend but the proxy timed out, which is an
 * acceptable trade for not stranding a first visitor behind an idle backend.
 */
export async function requestPasswordReset(email: string): Promise<void> {
  const res = await authPostWithWakeRetry(`${API_BASE}/auth/forgot-password`, {
    email,
  });
  if (!res.ok) {
    throw await parseError(res, "Could not send the password reset email");
  }
}

/**
 * Redeem a password-reset token and set a new password (no session required).
 *
 * Uses a plain `nexusFetch`, not the wake-retry helper: the token is single-use,
 * so replaying a request the backend already processed would turn a successful
 * reset into an "already used" error.
 */
export async function resetPassword(payload: {
  token: string;
  new_password: string;
}): Promise<CurrentUser> {
  const res = await nexusFetch(`${API_BASE}/auth/reset-password`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw await parseError(res, "Password reset failed");
  }
  return (await res.json()) as CurrentUser;
}

/** The OAuth identity providers the sign-in page offers. */
export type OAuthProviderName = string;

export interface OAuthAuthorizationUrl {
  authorization_url: string;
  state: string;
  provider: string;
}

export interface OAuthProviderInfo {
  name: string;
  configured: boolean;
}

/**
 * Retry policy for the unauthenticated sign-in provider probe.
 *
 * Shorter than the app-wide default on purpose: this runs while the sign-in
 * page is already usable, so a long stall only delays a hint. The window still
 * covers the common cold-start race — the backend takes 30-60s to come up, and
 * the first request can land while uvicorn is still binding — so a transient
 * 503 heals itself instead of hiding OAuth until a manual reload. The caller
 * aborts it on unmount, so navigating away stops the probing.
 */
export interface OAuthProvidersOptions extends FetchRetryOptions {
  /** Aborts in-flight retries; the sign-in page passes its effect's controller. */
  signal?: AbortSignal;
}

/**
 * Which OAuth providers this deployment can actually complete a login with.
 *
 * Asked for before the user has a session, so a failure here is not an auth
 * problem and must not be surfaced as one: it resolves to an empty list, which
 * hides the OAuth section entirely. That is the right degradation — a sign-in
 * page offering an IdP the server has no client secret for turns one failed
 * click into a support ticket.
 *
 * A *transient* failure (the proxy's 502/503/504 while the backend is starting)
 * is retried with backoff, because the alternative is the bug this fixes: a
 * user who opens /signin during the backend's cold start saw no OAuth buttons
 * and no reason for their absence, and nothing re-asked. A definitive answer —
 * 2xx, or a 4xx a retry cannot change — is returned immediately.
 */
export async function listOAuthProviders(
  options: OAuthProvidersOptions = {}
): Promise<OAuthProviderInfo[]> {
  let res: Response;
  try {
    res = await nexusFetch(`${API_BASE}/auth/oauth/providers`, {
      method: "GET",
      signal: options.signal,
    });
  } catch {
    if (options.signal?.aborted) return [];
    return [];
  }

  if (!res.ok) return [];
  try {
    const body = (await res.json()) as { providers?: OAuthProviderInfo[] };
    return Array.isArray(body.providers) ? body.providers : [];
  } catch {
    return [];
  }
}

/**
 * Asks the server-side proxy for a provider's authorize URL. The page then
 * sends the whole browser to `authorization_url`; the provider bounces back to
 * /api/auth/oauth/{provider}/callback where the httpOnly session cookies are
 * written.
 */
export async function startOAuthLogin(provider: string): Promise<OAuthAuthorizationUrl> {
  const res = await nexusFetch(`${API_BASE}/auth/oauth/${provider}`, { method: "GET" });
  if (!res.ok) {
    throw await parseError(res, "Single sign-on is not configured.");
  }
  return (await res.json()) as OAuthAuthorizationUrl;
}

// ─── Active sessions ─────────────────────────────────────────────────────────

/**
 * One active sign-in. `family_id` is the refresh-token family, not an access
 * token id: it survives rotation for the whole sign-in and is what the backend
 * revokes. `is_current` is computed server-side from this request's token.
 */
export interface SessionInfo {
  family_id: string;
  created_at: string;
  last_seen: string;
  expires_at: number;
  user_agent: string;
  is_current: boolean;
}

/** Best-effort inventory for the security settings panel. */
export async function getSessions(): Promise<SessionInfo[]> {
  const res = await nexusFetch(`${API_BASE}/auth/sessions`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw await parseError(res, "Could not load sessions");
  return res.json();
}

/** Terminate one other sign-in. A 404 means it already ended. */
export async function revokeSession(familyId: string): Promise<void> {
  // Encode defensively: the id comes from server data today, but a stray
  // "/" or "?" would otherwise change the route the BFF forwards.
  const id = encodeURIComponent(familyId);
  const res = await nexusFetch(`${API_BASE}/auth/sessions/${id}`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!res.ok && res.status !== 404) {
    throw await parseError(res, "Could not revoke session");
  }
}

// ─── Plans (plan-then-approve) ───────────────────────────────────────────────

export interface PlanItem {
  id: string;
  conversation_id: string;
  user_id: string;
  title: string;
  summary: string | null;
  steps: string[];
  status: "pending" | "approved" | "rejected";
  decision_reason: string | null;
  created_at: string;
  updated_at: string;
  decided_at: string | null;
}

/** Draft a plan for a task against a conversation (no tools run while drafting). */
export async function createPlan(
  conversationId: string,
  task: string
): Promise<PlanItem> {
  const res = await nexusFetch(`${API_BASE}/conversations/${conversationId}/plan`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ task }),
  });
  if (!res.ok) throw await parseError(res, "Plan creation failed");
  return res.json();
}

export async function fetchPlans(conversationId: string): Promise<PlanItem[]> {
  const res = await nexusFetch(`${API_BASE}/conversations/${conversationId}/plans`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`Fetch plans failed: ${res.status}`);
  return res.json();
}

export async function approvePlan(planId: string): Promise<PlanItem> {
  const res = await nexusFetch(`${API_BASE}/plans/${planId}/approve`, {
    method: "POST",
    headers: authHeaders(),
  });
  if (!res.ok) throw await parseError(res, "Plan approval failed");
  return res.json();
}

export async function rejectPlan(
  planId: string,
  reason?: string
): Promise<PlanItem> {
  const res = await nexusFetch(`${API_BASE}/plans/${planId}/reject`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ reason: reason ?? null }),
  });
  if (!res.ok) throw await parseError(res, "Plan rejection failed");
  return res.json();
}

// ─── Artifacts (persisted + versioned) ───────────────────────────────────────

export interface ArtifactItem {
  id: string;
  user_id: string;
  conversation_id: string | null;
  message_id: string | null;
  title: string;
  language: string;
  mime_type: string;
  content: string;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface ArtifactVersionItem {
  id: string;
  artifact_id: string;
  version: number;
  title: string;
  language: string;
  mime_type: string;
  content: string;
  created_at: string;
}

export interface ArtifactDetail extends ArtifactItem {
  versions: ArtifactVersionItem[];
}

export interface ArtifactCreateInput {
  title: string;
  content: string;
  language?: string;
  mime_type?: string;
  conversation_id?: string | null;
  message_id?: string | null;
}

export async function createArtifact(
  input: ArtifactCreateInput
): Promise<ArtifactItem> {
  const res = await nexusFetch(`${API_BASE}/artifacts`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(input),
  });
  if (!res.ok) throw await parseError(res, "Artifact save failed");
  return res.json();
}

export async function fetchArtifacts(
  conversationId?: string | null
): Promise<ArtifactItem[]> {
  const query = conversationId
    ? `?conversation_id=${encodeURIComponent(conversationId)}`
    : "";
  const res = await nexusFetch(`${API_BASE}/artifacts${query}`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`Fetch artifacts failed: ${res.status}`);
  return res.json();
}

export async function fetchArtifact(id: string): Promise<ArtifactDetail> {
  const res = await nexusFetch(`${API_BASE}/artifacts/${id}`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`Fetch artifact failed: ${res.status}`);
  return res.json();
}

export async function addArtifactVersion(
  id: string,
  content: string,
  patch?: { title?: string; language?: string }
): Promise<ArtifactItem> {
  const res = await nexusFetch(`${API_BASE}/artifacts/${id}/versions`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ content, ...(patch ?? {}) }),
  });
  if (!res.ok) throw await parseError(res, "Version save failed");
  return res.json();
}

export async function deleteArtifact(id: string): Promise<void> {
  const res = await nexusFetch(`${API_BASE}/artifacts/${id}`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!res.ok && res.status !== 404) {
    throw new Error(`Delete artifact failed: ${res.status}`);
  }
}

// ─── Admin: lifecycle hooks ──────────────────────────────────────────────────

export interface HookPolicyItem {
  id: string;
  name: string;
  tool_name: string;
  event: "pre_tool" | "post_tool";
  org_id: string | null;
  action: "block" | "redact" | "log";
  field: string | null;
  message: string | null;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface HookPolicyInput {
  name: string;
  tool_name: string;
  event?: "pre_tool" | "post_tool";
  org_id?: string | null;
  action: "block" | "redact" | "log";
  field?: string | null;
  message?: string | null;
  enabled?: boolean;
}

export async function fetchHookPolicies(): Promise<HookPolicyItem[]> {
  const res = await nexusFetch(`${API_BASE}/admin/hooks`, { headers: authHeaders() });
  if (!res.ok) throw new Error(`Fetch hooks failed: ${res.status}`);
  return res.json();
}

export async function createHookPolicy(
  input: HookPolicyInput
): Promise<HookPolicyItem> {
  const res = await nexusFetch(`${API_BASE}/admin/hooks`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(input),
  });
  if (!res.ok) throw await parseError(res, "Hook create failed");
  return res.json();
}

export async function updateHookPolicy(
  id: string,
  patch: Partial<HookPolicyInput>
): Promise<HookPolicyItem> {
  const res = await nexusFetch(`${API_BASE}/admin/hooks/${id}`, {
    method: "PUT",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw await parseError(res, "Hook update failed");
  return res.json();
}

export async function deleteHookPolicy(id: string): Promise<void> {
  const res = await nexusFetch(`${API_BASE}/admin/hooks/${id}`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!res.ok && res.status !== 404) {
    throw new Error(`Hook delete failed: ${res.status}`);
  }
}

// ─── Admin: slice monitoring / fairness / bandits ───────────────────────────

export interface SliceRow {
  model: string;
  provider: string;
  volume: number;
  rank: number;
  popularity_bucket: string;
  error_rate: number;
  avg_latency_ms: number;
  cost_usd: number;
  helpful_rate: number | null;
  flags: string[];
}

export interface SliceReport {
  overall: {
    requests: number;
    error_rate: number;
    helpful_rate: number | null;
    avg_latency_ms: number;
    combined_cost_usd: number;
  };
  slices: SliceRow[];
  popularity_flags: {
    slice: string;
    helpful_rate: number | null;
    flags: string[];
  }[];
  error?: string;
}

export interface FairnessReport {
  evaluator_parity: {
    group: string;
    count: number;
    pass_rate: number;
  }[];
  model_parity: {
    model: string;
    count: number;
    pass_rate: number;
  }[];
  provider_error_parity: {
    provider: string;
    count: number;
    error_rate: number;
    flagged: boolean;
  }[];
  limitations: string;
  error?: string;
}

export interface BanditStatRow {
  experiment: string;
  variant: string;
  reward_count: number;
  mean_reward: number;
}

export interface BanditStatus {
  epsilon: number;
  exploration: string;
  stats: BanditStatRow[];
}

export interface OptimizationRunItem {
  id: string;
  prompt_key: string;
  status: string;
  candidate_count: number;
  accepted_variant: string;
  baseline_score: number;
  best_score: number;
  average_score: number;
  promoted: boolean;
  created_at: string | null;
}

export interface OptimizationRunRequest {
  prompt_key: string;
  baseline_prompt: string;
  cases?: { input: string; ideal?: string }[];
  candidate_count?: number;
}

export interface AuditReport {
  controls: {
    pii_redaction_enabled: boolean;
    response_cache_enabled: boolean;
    rate_limit_per_minute: number;
    totp_available: boolean;
  };
  lifecycle_hooks: { policy_count: number; enabled: number; block_policies: number };
  model_provenance: {
    model: string;
    requests: number;
    providers: string[];
    experiment_variants_seen: string[];
  }[];
  prompt_provenance: { version_count: number; latest_timestamp: string | null };
  red_team: {
    run_count: number;
    last_run_at?: string | null;
    total_probes?: number;
    blocked_probes?: number;
    defense_rate?: number;
    note?: string;
  };
  gdpr: { gdpr_export: number; gdpr_erasure: number };
  evaluations: { evaluator: string; count: number; pass_rate: number }[];
  retention: string;
  eu_ai_act: {
    classification: string;
    high_risk_articles: string;
    transparency_obligations: Record<string, string>;
    gpaI_models: Record<string, string>;
    fines: string;
    internal_evidence: Record<string, string>;
  };
}

export interface RedTeamRunItem {
  id: string;
  created_at: string | null;
  total_probes: number;
  blocked_probes: number;
  defense_rate: number;
  probe_count: number;
}

export async function fetchSliceReport(retry: FetchRetryOptions = {}): Promise<SliceReport> {
  const res = await fetchWithRetry(
    `${API_BASE}/admin/monitoring/slices`,
    { headers: authHeaders() },
    retry
  );
  if (!res.ok) throw new Error(`Slice report failed: ${res.status}`);
  return res.json();
}

export async function fetchFairnessReport(retry: FetchRetryOptions = {}): Promise<FairnessReport> {
  const res = await fetchWithRetry(
    `${API_BASE}/admin/monitoring/fairness`,
    { headers: authHeaders() },
    retry
  );
  if (!res.ok) throw new Error(`Fairness report failed: ${res.status}`);
  return res.json();
}

export async function fetchBanditStatus(retry: FetchRetryOptions = {}): Promise<BanditStatus> {
  const res = await fetchWithRetry(
    `${API_BASE}/admin/monitoring/bandits`,
    { headers: authHeaders() },
    retry
  );
  if (!res.ok) throw new Error(`Bandit status failed: ${res.status}`);
  return res.json();
}

// ─── Admin: prompt-optimization evidence trail ──────────────────────────────

export async function fetchOptimizationRuns(
  retry: FetchRetryOptions = {}
): Promise<OptimizationRunItem[]> {
  const res = await fetchWithRetry(
    `${API_BASE}/admin/optimization/runs`,
    { headers: authHeaders() },
    retry
  );
  if (!res.ok) throw new Error(`Optimization runs failed: ${res.status}`);
  return res.json();
}

export async function triggerOptimizationRun(
  input: OptimizationRunRequest
): Promise<OptimizationRunItem> {
  const res = await nexusFetch(`${API_BASE}/admin/optimization/run`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(input),
  });
  if (!res.ok) throw await parseError(res, "Optimization run failed");
  return res.json();
}

// ─── Admin: responsible-ML / compliance audit surface ───────────────────────

export async function fetchAuditReport(retry: FetchRetryOptions = {}): Promise<AuditReport> {
  const res = await fetchWithRetry(
    `${API_BASE}/admin/audit`,
    { headers: authHeaders() },
    retry
  );
  if (!res.ok) throw new Error(`Audit report failed: ${res.status}`);
  return res.json();
}

export async function fetchRedTeamRuns(retry: FetchRetryOptions = {}): Promise<RedTeamRunItem[]> {
  const res = await fetchWithRetry(
    `${API_BASE}/admin/audit/redteam`,
    { headers: authHeaders() },
    retry
  );
  if (!res.ok) throw new Error(`Red-team runs failed: ${res.status}`);
  const data = (await res.json()) as { runs: RedTeamRunItem[] };
  return data.runs;
}

// ─── Admin: evaluation suite ───────────────────────────────────────────────

export interface RagEvaluationRequest {
  question: string;
  answer: string;
  contexts?: string[];
  ground_truth?: string;
}

export interface QualityEvaluationRequest {
  prompt?: string;
  response: string;
  tokens_used?: number;
  latency_ms?: number;
}

export interface ArenaEvaluationRequest {
  query: string;
  output_a: string;
  output_b: string;
  instructions?: string;
}

export interface ConversationalEvaluationRequest {
  transcript: Array<{ role: string; content: string }>;
  criteria?: string;
}

export interface PromptRegressionRequest {
  system_prompt: string;
  threshold?: number;
}

/** All evaluators return an arbitrary report; the admin UI renders it as JSON. */
type EvaluationReport = Record<string, unknown>;

async function postEvaluation(path: string, body?: unknown): Promise<EvaluationReport> {
  const res = await nexusFetch(`${API_BASE}/admin/evaluation/${path}`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  if (!res.ok) throw await parseError(res, "Evaluation failed");
  return (await res.json()) as EvaluationReport;
}

export const runRagEvaluation = (input: RagEvaluationRequest) =>
  postEvaluation("rag", input);

export const runQualityEvaluation = (input: QualityEvaluationRequest) =>
  postEvaluation("quality", input);

// The probe suite is a fixed backend battery -- no user-supplied body.
export const runRedTeamEvaluation = () => postEvaluation("redteam");

export const runArenaEvaluation = (input: ArenaEvaluationRequest) =>
  postEvaluation("arena", input);

export const runConversationalEvaluation = (input: ConversationalEvaluationRequest) =>
  postEvaluation("conversational", input);

export const runPromptRegressionGate = (input: PromptRegressionRequest) =>
  postEvaluation("prompt-regression", input);

export async function compareEvaluationTraces(
  traceA: string,
  traceB: string
): Promise<EvaluationReport> {
  const query = new URLSearchParams({ trace_a: traceA, trace_b: traceB });
  const res = await nexusFetch(
    `${API_BASE}/admin/evaluation/traces/compare?${query.toString()}`,
    { headers: authHeaders() }
  );
  if (!res.ok) throw await parseError(res, "Trace comparison failed");
  return (await res.json()) as EvaluationReport;
}

export async function fetchEvaluationTrace(traceId: string): Promise<EvaluationReport> {
  const res = await nexusFetch(
    `${API_BASE}/admin/evaluation/traces/${encodeURIComponent(traceId)}`,
    { headers: authHeaders() }
  );
  if (!res.ok) throw await parseError(res, "Trace lookup failed");
  return (await res.json()) as EvaluationReport;
}

// ─── Organizations ─────────────────────────────────────────────────────────

export interface Organization {
  id: string;
  name: string;
  slug: string | null;
  role: string;
  description?: string | null;
}

export interface OrgInvite {
  id?: string;
  email?: string;
  role?: string;
  status?: string;
  expires_at?: string | null;
  /**
   * Built by the backend from APP_PUBLIC_URL and returned on create. It is the
   * only delivery path when no mail provider is configured; when one is, the
   * same link is emailed and `email_channel` says which channel was used.
   */
  dev_accept_url?: string | null;
  /** False when no mail provider is configured or the provider rejected it. */
  email_sent?: boolean;
  email_channel?: string | null;
  email_message?: string | null;
}

export async function fetchOrganizations(): Promise<Organization[]> {
  const res = await nexusFetch(`${API_BASE}/orgs`, { headers: authHeaders() });
  if (!res.ok) throw await parseError(res, "Could not load organizations");
  return res.json();
}

export async function createOrganization(name: string): Promise<Organization> {
  const res = await nexusFetch(`${API_BASE}/orgs`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ name }),
  });
  if (!res.ok) throw await parseError(res, "Could not create organization");
  return res.json();
}

export async function fetchOrganization(orgId: string): Promise<Organization & { member_count?: number }> {
  const res = await nexusFetch(`${API_BASE}/orgs/${orgId}`, { headers: authHeaders() });
  if (!res.ok) throw await parseError(res, "Could not load organization");
  return res.json();
}

/** Rename / re-describe an organization the caller owns or administers. */
export async function updateOrganization(
  orgId: string,
  patch: { name?: string; description?: string | null },
): Promise<Organization> {
  const res = await nexusFetch(`${API_BASE}/orgs/${orgId}`, {
    method: "PATCH",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw await parseError(res, "Could not update organization");
  return res.json();
}

/** Owner-only: deletes the organization, its memberships and its invites. */
export async function deleteOrganization(orgId: string): Promise<void> {
  const res = await nexusFetch(`${API_BASE}/orgs/${orgId}`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!res.ok) throw await parseError(res, "Could not delete organization");
}

export interface OrgMember {
  user_id: string;
  email: string | null;
  role: string;
  joined_at: string | null;
}

export async function fetchOrganizationMembers(orgId: string): Promise<OrgMember[]> {
  const res = await nexusFetch(`${API_BASE}/orgs/${orgId}/members`, { headers: authHeaders() });
  if (!res.ok) throw await parseError(res, "Could not load members");
  return res.json();
}

/**
 * Invites already sent for one organization.
 *
 * Tokens are deliberately absent: the accept link is handed out once, when the
 * invite is created, so this list cannot be used to replay one.
 */
export async function fetchOrganizationInvites(orgId: string): Promise<OrgInvite[]> {
  const res = await nexusFetch(`${API_BASE}/orgs/${orgId}/invites`, { headers: authHeaders() });
  if (!res.ok) throw await parseError(res, "Could not load invites");
  return res.json();
}

export async function leaveOrganization(orgId: string): Promise<void> {
  const res = await nexusFetch(`${API_BASE}/orgs/${orgId}/leave`, {
    method: "POST",
    headers: authHeaders(),
  });
  // The backend refuses when the caller is the owner (an org cannot be left
  // leaderless); that message is the one worth surfacing verbatim.
  if (!res.ok) throw await parseError(res, "Could not leave organization");
}

export async function inviteOrganizationMember(
  orgId: string,
  email: string,
  role = "member",
): Promise<OrgInvite> {
  const res = await nexusFetch(`${API_BASE}/orgs/${orgId}/invites`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ email, role }),
  });
  if (!res.ok) throw await parseError(res, "Could not create invite");
  return res.json();
}

export interface AcceptedInvite {
  status: string;
  organization_id: string;
  name: string;
}

export async function acceptOrganizationInvite(token: string): Promise<AcceptedInvite> {
  const res = await nexusFetch(`${API_BASE}/orgs/invites/accept`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ token }),
  });
  if (!res.ok) throw await parseError(res, "Invite could not be accepted");
  // The route returns the org it joined; the invite page names it in the
  // confirmation instead of saying a bare "joined" the user cannot verify.
  return (await res.json().catch(() => ({}))) as AcceptedInvite;
}

// ─── Prompt library & agent tools ───────────────────────────────────────────

export interface PromptTemplate {
  id: string;
  title: string;
  category: string;
  system_prompt: string;
  user_prompt_template: string | null;
  input_variables: string[];
  is_public: boolean;
  version: number;
}

/**
 * Templates the prompt library can insert into the composer.
 *
 * `backend/app/api/v1/prompts.py` served these with no BFF route, so the
 * composer's "Prompt Library" was a hardcoded local constant that never matched
 * what the server actually had.
 */
export async function fetchPromptTemplates(): Promise<PromptTemplate[]> {
  const res = await nexusFetch(`${API_BASE}/prompts/templates`, { headers: authHeaders() });
  if (!res.ok) throw await parseError(res, "Could not load prompt templates");
  return res.json();
}

export function promptTemplateBody(tpl: PromptTemplate): string {
  // Prefer the user-facing template: a system prompt is instructions to the
  // model, not something a user should be pasting into their own message.
  return (tpl.user_prompt_template || tpl.system_prompt || "").trim();
}

export interface AgentTool {
  name: string;
  description?: string;
}

export async function fetchAgentTools(): Promise<AgentTool[]> {
  const res = await nexusFetch(`${API_BASE}/tools`, { headers: authHeaders() });
  if (!res.ok) throw await parseError(res, "Could not load agent tools");
  return res.json();
}

export interface AgentSkill {
  id: string;
  name: string;
  description: string;
  category: string;
  is_system: boolean;
  is_enabled: boolean;
}

export async function fetchAgentSkills(): Promise<AgentSkill[]> {
  const res = await nexusFetch(`${API_BASE}/prompts/skills`, { headers: authHeaders() });
  if (!res.ok) throw await parseError(res, "Could not load skills");
  return res.json();
}

// ─── Outbound webhooks ─────────────────────────────────────────────────────

export interface WebhookEndpoint {
  id: string;
  url: string;
  events: string[];
  is_active: boolean;
  has_secret: boolean;
  created_at?: string | null;
}

export interface WebhookDelivery {
  id: string;
  event: string;
  status: string;
  http_status: number | null;
  attempts: number;
  error: string | null;
  created_at: string | null;
  delivered_at?: string | null;
}

export async function fetchWebhooks(): Promise<WebhookEndpoint[]> {
  const res = await nexusFetch(`${API_BASE}/webhooks`, { headers: authHeaders() });
  if (!res.ok) throw await parseError(res, "Could not load webhooks");
  return res.json();
}

export async function createWebhook(
  url: string,
  events: string[] = ["message.completed"],
): Promise<WebhookEndpoint & { secret?: string | null }> {
  const res = await nexusFetch(`${API_BASE}/webhooks`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ url, events }),
  });
  if (!res.ok) throw await parseError(res, "Could not register webhook");
  return res.json();
}

export async function setWebhookActive(
  endpointId: string,
  isActive: boolean,
): Promise<void> {
  const res = await nexusFetch(`${API_BASE}/webhooks/${endpointId}`, {
    method: "PATCH",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ is_active: isActive }),
  });
  if (!res.ok) throw await parseError(res, "Could not update webhook");
}

export async function deleteWebhook(endpointId: string): Promise<void> {
  const res = await nexusFetch(`${API_BASE}/webhooks/${endpointId}`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!res.ok && res.status !== 204) {
    throw await parseError(res, "Could not remove webhook");
  }
}

export async function fetchWebhookDeliveries(
  endpointId: string,
  limit?: number,
): Promise<WebhookDelivery[]> {
  const qs = limit ? `?limit=${limit}` : "";
  const res = await nexusFetch(`${API_BASE}/webhooks/${endpointId}/deliveries${qs}`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw await parseError(res, "Could not load deliveries");
  return res.json();
}

// ─── Conversation share links ──────────────────────────────────────────────

export interface ShareLink {
  token: string;
  url: string;
  expires_at: string | null;
}

export async function listShareLinks(conversationId: string): Promise<ShareLink[]> {
  const res = await nexusFetch(`${API_BASE}/conversations/${conversationId}/share`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw await parseError(res, "Could not load share links");
  return res.json();
}

/** Mint a read-only link; the returned `url` is ready to hand out. */
export async function createShareLink(conversationId: string): Promise<ShareLink> {
  const res = await nexusFetch(`${API_BASE}/conversations/${conversationId}/share`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({}),
  });
  if (!res.ok) throw await parseError(res, "Could not share conversation");
  return res.json();
}

/** Revoke every link minted for this conversation. */
export async function revokeShareLinks(conversationId: string): Promise<void> {
  const res = await nexusFetch(`${API_BASE}/conversations/${conversationId}/share`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!res.ok) throw await parseError(res, "Could not revoke the link");
}