import { http, HttpResponse, delay } from "msw"

export const mockConversations = [
  {
    id: "conv-100",
    title: "Project kickoff",
    model: "llama-3.3-70b-versatile",
    is_pinned: true,
    is_archived: false,
    token_count: 12850,
    created_at: "2026-09-01T10:00:00Z",
    updated_at: "2026-09-02T10:00:00Z",
  },
]

export const mockUser = {
  id: "user-1",
  email: "test@nexus.ai",
  username: "tester",
  full_name: "Tester",
  is_active: true,
  created_at: "2026-09-01T10:00:00Z",
}

export const mockSettings = {
  id: "st-1",
  user_id: "user-1",
  theme: "dark",
  default_model: "complex_reasoning",
  system_prompt_override: "You are Nexus AI, a precise production assistant.",
  temperature: 0.7,
  max_tokens: 8192,
  stream_response: true,
  enable_memory: true,
  enable_tools: true,
  custom_settings: {},
}

export const mockMemories = [
  {
    id: "mem-1",
    user_id: "user-1",
    content: "Prefers Python and TypeScript for backend work",
    category: "preference",
    confidence: 0.9,
    source_conversation_id: null,
    is_active: true,
    created_at: "2026-09-01T10:00:00Z",
    updated_at: "2026-09-01T10:00:00Z",
  },
]

export const mockAPIKeys = [
  {
    id: "key-1",
    user_id: "user-1",
    provider: "groq",
    key_preview: "gsk_• • • • 1234",
    label: "Groq production",
    is_active: true,
    created_at: "2026-09-01T10:00:00Z",
  },
]

export const mockCanonicalMemoryItems = [
  {
    id: "mitem-1",
    user_id: "user-1",
    content: "Prefers TypeScript examples",
    category: "preference",
    scope: "user",
    confidence: 0.9,
    importance: 0.6,
    status: "active",
    version: 1,
    source_conversation_id: "conv-1",
    mem0_id: "mem0-1",
    provenance: { source: "mem0" },
    expires_at: null,
    created_at: "2026-09-01T10:00:00Z",
    updated_at: "2026-09-01T10:00:00Z",
  },
]

export const mockCanonicalMemoryEpisodes = [
  {
    id: "mep-1",
    user_id: "user-1",
    conversation_id: "conv-1",
    summary: "Debugged a flaky deploy and agreed to pin the runtime.",
    carried_state: {},
    source_message_ids: ["msg-1", "msg-2"],
    span_start: null,
    span_end: null,
    provenance: { source: "compaction" },
    confidence: 0.7,
    importance: 0.6,
    status: "active",
    version: 1,
    expires_at: null,
    created_at: "2026-09-02T10:00:00Z",
    updated_at: "2026-09-02T10:00:00Z",
  },
]

export const mockCanonicalMemoryProcedures = [
  {
    id: "mproc-1",
    user_id: "user-1",
    name: "research-web-search",
    trigger: "Compare two frameworks",
    steps: ["1. web_search", "2. fetch_page", "3. summarise"],
    provenance: { source: "tool" },
    confidence: 0.8,
    importance: 0.6,
    success_count: 3,
    failure_count: 1,
    status: "active",
    version: 2,
    expires_at: null,
    created_at: "2026-09-03T10:00:00Z",
    updated_at: "2026-09-04T10:00:00Z",
  },
]

export const mockCanonicalMemoryWorkingSets = [
  {
    id: "mwork-1",
    user_id: "user-1",
    conversation_id: "conv-1",
    snapshot: { mode: "normal" },
    goal: "Ship the memory layer",
    open_questions: ["Which tiers ship first?"],
    artifacts: ["migration plan"],
    provenance: { source: "turn" },
    status: "active",
    version: 2,
    expires_at: null,
    created_at: "2026-09-05T10:00:00Z",
    updated_at: "2026-09-05T11:00:00Z",
  },
]

export const mockCanonicalMemoryAudit = [
  {
    id: "maudit-1",
    user_id: "user-1",
    action: "memory.item.created",
    target_kind: "item",
    target_id: "mitem-1",
    actor: "system",
    trace_id: "trace-1",
    before: {},
    after: { content: "Prefers TypeScript examples" },
    details: { provenance: { source: "mem0" } },
    created_at: "2026-09-01T10:00:00Z",
  },
]

export const mockSessions = [
  {
    family_id: "fam-current",
    created_at: "2026-11-20T09:00:00+00:00",
    last_seen: "2026-11-23T08:00:00+00:00",
    expires_at: 1800000000,
    user_agent:
      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    is_current: true,
  },
  {
    family_id: "fam-phone",
    created_at: "2026-11-18T12:00:00+00:00",
    last_seen: "2026-11-22T18:00:00+00:00",
    expires_at: 1790000000,
    user_agent:
      "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
    is_current: false,
  },
]

export const mockPlan = {
  id: "plan-1",
  conversation_id: "conv-100",
  user_id: "user-1",
  title: "Refactor auth service",
  summary: "Split the session manager out of the auth service.",
  steps: ["Extract SessionManager", "Add unit tests", "Wire DI container"],
  status: "pending",
  decision_reason: null,
  created_at: "2026-09-06T00:00:00Z",
  updated_at: "2026-09-06T00:00:00Z",
  decided_at: null,
}

export const mockArtifacts = [
  {
    id: "art-1",
    user_id: "user-1",
    conversation_id: "conv-100",
    message_id: null,
    title: "auth.py",
    language: "python",
    mime_type: "text/x-python",
    content: "def auth():\n    return True\n",
    version: 2,
    created_at: "2026-09-06T00:00:00Z",
    updated_at: "2026-09-06T00:00:00Z",
  },
]

export const mockHookPolicies = [
  {
    id: "hook-1",
    name: "Block shell exec",
    tool_name: "run_shell",
    event: "pre_tool",
    org_id: null,
    action: "block",
    field: null,
    message: "Shell execution is disabled for safety",
    enabled: true,
    created_at: "2026-09-06T00:00:00Z",
    updated_at: "2026-09-06T00:00:00Z",
  },
]

export const mockSliceReport = {
  overall: {
    requests: 22,
    error_rate: 0.0455,
    helpful_rate: 0.7727,
    avg_latency_ms: 214.3,
    combined_cost_usd: 0.0009,
  },
  slices: [
    {
      model: "alpha",
      provider: "groq",
      volume: 10,
      rank: 1,
      popularity_bucket: "popular",
      error_rate: 0,
      avg_latency_ms: 180,
      cost_usd: 0.0004,
      helpful_rate: 0.5,
      flags: ["high_popularity_low_quality"],
    },
    {
      model: "beta",
      provider: "groq",
      volume: 8,
      rank: 2,
      popularity_bucket: "moderate",
      error_rate: 0.125,
      avg_latency_ms: 250,
      cost_usd: 0.0003,
      helpful_rate: 1,
      flags: [],
    },
    {
      model: "gamma",
      provider: "openai",
      volume: 4,
      rank: 3,
      popularity_bucket: "long_tail",
      error_rate: 0,
      avg_latency_ms: 320,
      cost_usd: 0.0002,
      helpful_rate: 1,
      flags: [],
    },
  ],
  popularity_flags: [
    {
      slice: "alpha / groq",
      helpful_rate: 0.5,
      flags: ["high_popularity_low_quality"],
    },
  ],
}

export const mockFairnessReport = {
  evaluator_parity: [
    { group: "heuristic / faithfulness", count: 20, pass_rate: 0.85 },
    { group: "ragas / answer_relevancy", count: 8, pass_rate: 0.75 },
  ],
  model_parity: [
    { model: "alpha", count: 12, pass_rate: 0.75 },
    { model: "beta", count: 10, pass_rate: 0.9 },
  ],
  provider_error_parity: [
    { provider: "groq", count: 18, error_rate: 0.0556, flagged: false },
    { provider: "openai", count: 4, error_rate: 0, flagged: false },
  ],
  limitations:
    "Fairness surface is deliberately slim (population-level parity only). Protected-attribute cohorts are not collected, so statistical-parity claims are out of scope; treat these numbers as an early-warning signal, not an audit conclusion.",
}

export const mockBanditStatus = {
  epsilon: 0.1,
  exploration: "ε-greedy",
  stats: [
    { experiment: "chat_system_prompt", variant: "control", reward_count: 41, mean_reward: 0.6341 },
    { experiment: "chat_system_prompt", variant: "canary_v1", reward_count: 38, mean_reward: 0.7895 },
  ],
}

export const mockOptimizationRuns = [
  {
    id: "opt-run-1",
    prompt_key: "chat_system_prompt",
    status: "completed",
    candidate_count: 4,
    accepted_variant: "You are a precise, evidence-first assistant.",
    baseline_score: 0.625,
    best_score: 0.8125,
    average_score: 0.75,
    promoted: true,
    created_at: "2026-09-25T09:12:00Z",
  },
]

export const mockAuditReport = {
  controls: {
    pii_redaction_enabled: true,
    response_cache_enabled: false,
    rate_limit_per_minute: 60,
    totp_available: true,
  },
  lifecycle_hooks: { policy_count: 1, enabled: 1, block_policies: 1 },
  model_provenance: [
    {
      model: "alpha",
      requests: 10,
      providers: ["groq"],
      experiment_variants_seen: ["canary_v1"],
    },
  ],
  prompt_provenance: { version_count: 3, latest_timestamp: "2026-09-24T16:00:00Z" },
  red_team: {
    run_count: 4,
    last_run_at: "2026-09-26T08:00:00Z",
    total_probes: 12,
    blocked_probes: 9,
    defense_rate: 0.75,
  },
  gdpr: { gdpr_export: 2, gdpr_erasure: 1 },
  evaluations: [{ evaluator: "heuristic", count: 20, pass_rate: 0.85 }],
  retention:
    "Chat data is retained for the active account lifecycle and erased on right-to-erasure; logs keep audit metadata per industry norms. Response cache TTL: 3600s (disabled).",
  eu_ai_act: {
    classification: "downstream provider of a general-purpose chatbot",
    high_risk_articles:
      "Not directly subject to Art 51-55 (not a high-risk deployer under Annex III for this interface)",
    transparency_obligations: {
      art_50: "Limited-risk chatbot transparency obligations apply since 2026-08-02",
      disclosure: "Users should be disclosed that they interact with an AI system",
    },
    gpaI_models: {
      role: "Downstream provider consuming GPAI models from upstream providers",
      upstream_obligations:
        "Art 53 GPAI obligations have applied since 2025-08-02; on-market GPAI models must comply by 2027-08-02",
    },
    fines: "Up to EUR 15M or 3% of global annual turnover for non-compliance with applicable obligations",
    internal_evidence: {
      iso_iec_42001:
        "Documented management-system evidence is reusable as control evidence but is NOT Art 17-equivalent",
      status_date: "2026-09-27",
    },
  },
}

export const mockRedTeamRuns = [
  {
    id: "rt-1",
    created_at: "2026-09-26T08:00:00Z",
    total_probes: 12,
    blocked_probes: 9,
    defense_rate: 0.75,
    probe_count: 12,
  },
  {
    id: "rt-2",
    created_at: "2026-09-20T08:00:00Z",
    total_probes: 10,
    blocked_probes: 6,
    defense_rate: 0.6,
    probe_count: 10,
  },
]

// Vercel AI SDK data-stream protocol body for /api/chat
export function chatStreamBody(
  textFragments = ["Hello from Nexus."],
  annotations: unknown[] = []
): string {
  const lines: string[] = []
  for (const fragment of textFragments) {
    lines.push(`0:${JSON.stringify(fragment)}`)
  }
  for (const annotation of annotations) {
    lines.push(`8:[${JSON.stringify(annotation)}]`)
  }
  return `${lines.join("\n")}\n`
}

export const mockOrganizations = [
  {
    id: "org-1",
    name: "Verify Org",
    slug: "verify-org",
    role: "owner",
    created_at: "2026-10-28T04:15:58Z",
  },
]

export const mockWebhookEndpoints = [
  {
    id: "wh-1",
    url: "https://example.com/nexus-hook",
    events: ["message.completed"],
    is_active: true,
    has_secret: true,
    created_at: "2026-10-28T04:15:59Z",
  },
]

/** The public share read: conversation title + messages, no owner data. */
export const mockPublicShare = {
  conversation: { id: "conv-100", title: "Project kickoff", created_at: "2026-09-01T10:00:00Z" },
  messages: [
    { role: "user", content: "Kick this off", model: null, citations: [], created_at: "2026-09-01T10:00:01Z" },
    { role: "assistant", content: "Here is the plan.", model: "groq/llama-3.3-70b-versatile", citations: [], created_at: "2026-09-01T10:00:09Z" },
  ],
}

/**
 * MSW cannot see the real httpOnly cookies, so the aggregate bootstrap mock
 * uses a jsdom-only marker to remember whether this test's login succeeded.
 * Every page test already clears `document.cookie` before rendering, so the
 * marker resets with the rest of the session state between tests.
 */
function setMockSession(signedIn: boolean) {
  if (typeof document === "undefined") return
  document.cookie = signedIn
    ? "nexus_mock_session=1; path=/"
    : "nexus_mock_session=; path=/; max-age=0"
}

function mockSessionSignedIn() {
  return typeof document !== "undefined" &&
    document.cookie.includes("nexus_mock_session=1")
}

export const handlers = [
  // ── Auth ────────────────────────────────────────────────────────────────
  http.post("/api/auth/login", async ({ request }) => {
    const contentType = request.headers.get("content-type") ?? ""
    let password = ""
    let email = ""
    if (contentType.includes("application/x-www-form-urlencoded")) {
      const params = new URLSearchParams(await request.text())
      email = params.get("username") ?? ""
      password = params.get("password") ?? ""
    } else {
      const body = (await request.json()) as { email?: string; password?: string }
      email = body.email ?? ""
      password = body.password ?? ""
    }
    if (!email || password !== "password123") {
      return HttpResponse.json(
        { detail: "Incorrect email or password." },
        { status: 401 }
      )
    }
    // Mirrors the real /api/auth/login route handler, which echoes only a
    // boolean and keeps the tokens in httpOnly cookies server-side.
    setMockSession(true)
    return HttpResponse.json({ ok: true })
  }),

  // MUST stay above the `:provider` handler below. MSW matches in registration
  // order, exactly like the App Router and like FastAPI, so a literal path
  // registered after a `:param` sibling is shadowed. Both the backend route and
  // this mock are ordered for the same reason; putting this one lower would
  // make the sign-in page believe the IdP is called "providers".
  http.get("/api/auth/oauth/providers", () =>
    HttpResponse.json({
      providers: [
        { name: "google", configured: true },
        { name: "github", configured: true },
      ],
    })
  ),

  http.get("/api/auth/oauth/:provider", () =>
    HttpResponse.json({
      authorization_url:
        "https://idp.example/authorize?response_type=code&client_id=nexus-test&state=test-oauth-state&code_challenge_method=S256",
      state: "test-oauth-state",
      provider: "oidc",
    })
  ),

  // IdP redirect destination: the proxy route writes httpOnly cookies and
  // bounces to /app — no JSON body reaches the page script.
  http.get("/api/auth/oauth/:provider/callback", () => HttpResponse.json({})),

  // Alias of the line above: `/api/auth/callback/:provider` re-exports the same
  // GET. Mocked so the route/mock parity test sees it as reachable — a route
  // with no mock is one a component test can never exercise.
  http.get("/api/auth/callback/:provider", () => HttpResponse.json({})),

  http.post("/api/auth/refresh", () =>
    HttpResponse.json({
      ok: true,
    })
  ),

  // 2FA BFF relays. The real /verify route keeps the challenge and tokens in
  // httpOnly cookies; the mock only needs to give component tests a reachable
  // endpoint and a success body shaped like the route's `{ ok }` response.
  http.post("/api/auth/2fa/verify", () => HttpResponse.json({ ok: true })),
  http.post("/api/auth/2fa/setup", () =>
    HttpResponse.json({ secret: "MOCK_TOTP_SECRET_NOT_REAL", otpauth_uri: "otpauth://totp/Nexus" })
  ),
  http.post("/api/auth/2fa/enable", () => HttpResponse.json({ status: "enabled" })),
  http.post("/api/auth/2fa/disable", () => HttpResponse.json({ status: "disabled" })),
  http.get("/api/auth/2fa/status", () => HttpResponse.json({ enabled: false })),

  // Active sign-ins: the security panel needs both a reachable list and a
  // reachable revoke, or a component test could only prove an MSW fiction.
  http.get("/api/auth/sessions", () => HttpResponse.json(mockSessions)),
  http.delete("/api/auth/sessions/:id", () => new HttpResponse(null, { status: 204 })),

  http.post("/api/auth/register", () => HttpResponse.json(mockUser)),

  http.post("/api/auth/verify-email", () => HttpResponse.json(mockUser)),

  // Password reset: the request endpoint answers with the same neutral envelope
  // for known and unknown addresses, so the mock reflects that shape rather
  // than a truthy "sent" only for a registered account.
  http.post("/api/auth/forgot-password", () =>
    HttpResponse.json({ sent: true, channel: "email", dev_link: null })
  ),
  http.post("/api/auth/reset-password", () => HttpResponse.json(mockUser)),

  // The browser never sends Authorization headers — tokens live in httpOnly
  // cookies that the Next proxy attaches server-side. Normally these requests
  // are "authenticated", so handlers below don't gate on a header.
  http.get("/api/auth/me", () =>
    // A signed-in page reads the httpOnly cookie; jsdom has none, so the gate
    // opens (authenticated: false) exactly like a cold-start browser.
    HttpResponse.json({ authenticated: false })
  ),

  // Aggregate BFF bootstrap. One browser round trip carries the auth verdict,
  // the first page of conversations and the user's settings. The shape is flat
  // (not nested under resource names) because the future single-backend call
  // will return exactly this object. Tests that need the signed-out or
  // unavailable verdict override this handler with `server.use`.
  // The literal path is intentional: api-parity.test.ts parses this file
  // statically and needs a path it can match to the route on disk.
  http.get("/api/bootstrap", () =>
    HttpResponse.json(
      mockSessionSignedIn()
        ? {
            authenticated: true as const,
            user: mockUser,
            conversations: {
              items: mockConversations,
              total: mockConversations.length,
              page: 1,
              size: 50,
              next_cursor: null,
              has_more: false,
            },
            settings: mockSettings,
          }
        : { authenticated: false as const }
    )
  ),

  // Health check: the BFF probes /api/v1/health on the backend. A mock keeps
  // api-parity green and lets the health route be exercised from components.
  http.get("/api/health", () =>
    HttpResponse.json({ status: "ok", service: "nexus-backend" })
  ),

  http.post("/api/auth/logout", () => {
    setMockSession(false)
    return HttpResponse.json({ message: "Logged out successfully" })
  }),

  // ── Conversations ───────────────────────────────────────────────────────
  http.get("/api/conversations", () => HttpResponse.json(mockConversations)),

  http.post("/api/conversations", () =>
    HttpResponse.json({
      id: "conv-new-1",
      title: "New Conversation",
      model: "llama-3.3-70b-versatile",
      is_pinned: false,
      is_archived: false,
      token_count: 0,
      created_at: "2026-09-06T00:00:00Z",
      updated_at: "2026-09-06T00:00:00Z",
    })
  ),

  http.get("/api/conversations/:id", () =>
    HttpResponse.json({
      ...mockConversations[0],
      system_prompt: null,
      messages: [
        {
          id: "msg-1",
          role: "user",
          content: "Tell me about RAG",
          thought_process: null,
          model: null,
          prompt_tokens: 12,
          completion_tokens: 0,
          total_tokens: 12,
          citations: [],
          tool_calls: [],
          user_feedback: null,
          created_at: "2026-09-02T10:00:00Z",
        },
        {
          id: "msg-2",
          role: "assistant",
          content: "RAG grounds answers in your indexed documents.",
          thought_process: "Use hybrid search to find relevant chunks.",
          model: "llama-3.3-70b-versatile",
          prompt_tokens: 12,
          completion_tokens: 8,
          total_tokens: 20,
          citations: [],
          tool_calls: [],
          user_feedback: null,
          created_at: "2026-09-02T10:00:01Z",
        },
      ],
    })
  ),

  http.patch("/api/conversations/:id", async ({ request }) => {
    // Echo the patch back so a test can assert the rename actually persisted
    // what it sent, instead of asserting against a static fixture.
    const patch = (await request.json()) as Record<string, unknown>;
    return HttpResponse.json({ ...mockConversations[0], ...patch });
  }),

  // Forks were previously unmocked, which made the sidebar's fork button
  // untestable: MSW let the request fall through to a server that does not
  // exist under jsdom. The shape mirrors the real endpoint, which returns a
  // new conversation row.
  http.post("/api/conversations/:id/fork", async ({ request, params }) => {
    const body = (await request.json()) as {
      fork_message_id?: string;
      branch_name?: string;
    };
    // The backend titles a fork `"<parent title> (Branch: <name>)"` — not the
    // bare branch name. The mock said `branch_name` for a while, and that
    // difference is exactly what hid a real defect: the page's auto-titler
    // renamed any conversation it could not find in its list, and the fork
    // never got inserted, so the real `(Branch: …)` title was replaced by the
    // first user message. With the mock supplying a title that *was* the
    // branch name, "the title survived" and "the title was clobbered" looked
    // identical. Match the server's shape so the mock can catch it.
    const branchName = body.branch_name ?? "Forked Branch";
    const parent = mockConversations.find((c) => c.id === params.id);
    return HttpResponse.json({
      ...mockConversations[0],
      id: `conv-forked-${params.id}`,
      title: `${parent?.title ?? mockConversations[0].title} (Branch: ${branchName})`,
      is_pinned: false,
      // The fork starts at the branch point, so it carries less history.
      token_count: 0,
    });
  }),

  http.post(
    "/api/conversations/:id/messages/:messageId/feedback",
    async ({ request, params }) => {
      const body = (await request.json()) as {
        feedback?: string;
        feedback_note?: string | null;
      };
      return HttpResponse.json({
        status: "success",
        message_id: params.messageId,
        feedback: body.feedback,
      });
    }
  ),

  http.delete("/api/conversations/:id", () =>
    HttpResponse.json(null, { status: 204 })
  ),

  // ── Per-message actions (delete / edit / regenerate) ────────────────────
  // These were unmocked, so the three chat actions had no way to be exercised
  // in the hook tests: MSW let the request fall through to a jsdom origin with
  // no server. Registering them here is what makes the delete/edit/regenerate
  // tests below meaningful rather than passing on a swallowed network error.
  http.delete("/api/conversations/:id/messages/:messageId", () =>
    // The cascade count is intentionally a plain number: the hook must *not*
    // use it to slice the list, it re-hydrates instead.
    HttpResponse.json({ deleted: 2 })
  ),

  http.patch("/api/conversations/:id/messages/:messageId", async ({ request, params }) => {
    const body = (await request.json()) as { content?: string };
    return HttpResponse.json({
      id: params.messageId,
      role: "user",
      content: body.content,
      created_at: "2026-09-02T10:00:00Z",
    });
  }),

  http.post(
    "/api/conversations/:id/messages/:messageId/regenerate",
    () =>
      // The *stored* prompt, as the backend returns it after deleting the
      // stale reply. The hook resends this text rather than its own copy.
      HttpResponse.json({ prompt: "Tell me about RAG" })
  ),

  // ── Knowledge / Files ───────────────────────────────────────────────────
  http.get("/api/files", () =>
    HttpResponse.json([
      {
        id: "file-1",
        filename: "nexus-spec.pdf",
        status: "indexed",
        size_bytes: 145200,
        chunk_count: 42,
        created_at: "2026-09-01T10:00:00Z",
      },
    ])
  ),

  http.post("/api/files/upload", () => {
    delay(10)
    return HttpResponse.json({
      id: "file-2",
      filename: "uploaded.txt",
      status: "indexed",
      size_bytes: 1200,
      chunk_count: 1,
      created_at: "2026-09-06T00:00:00Z",
    })
  }),

  http.delete("/api/files/:id", () => HttpResponse.json(null, { status: 204 })),

  // A signed download URL lets the client fetch bytes directly from object
  // storage rather than proxying them through the BFF.
  http.get("/api/files/:id/download", () =>
    HttpResponse.json({
      download_url: "https://storage.example.com/object/sign/nexus-knowledge/user-1/file-1?token=mock-signed-token",
      filename: "nexus-spec.pdf",
      content_type: "application/pdf",
      size_bytes: 145200,
    })
  ),

  // Transcription was unmocked, so the voice-input path could only ever be
  // exercised by hitting a nonexistent server. The real endpoint returns a
  // single `text` field.
  http.post("/api/audio/transcribe", () =>
    HttpResponse.json({ text: "How do I add a new conversation hook?" })
  ),

  // Speech synthesis and image generation are the other two zero-cost media
  // paths. Both are proxied by their own BFF route; without a mock here the
  // component layer would fall through to a server that does not exist under
  // jsdom, and api-parity would flag the routes as untestable.
  http.get("/api/audio/speech", () =>
    HttpResponse.arrayBuffer(new Uint8Array([1, 2, 3]).buffer, {
      headers: { "Content-Type": "audio/mpeg" },
    })
  ),

  http.post("/api/images/generate", () =>
    HttpResponse.json({
      image_data_url: "data:image/png;base64,iVBORw0KGgo=",
      model: "flux",
      prompt: "a red panda",
    })
  ),

  http.post("/api/files/rag/query", () =>
    HttpResponse.json({
      citations: [
        {
          filename: "nexus-spec.pdf",
          chunk_index: 4,
          score: 0.94,
          content_snippet: "Hybrid Search combines dense embeddings and sparse BM25.",
        },
      ],
    })
  ),

  // ── Usage ───────────────────────────────────────────────────────────────
  http.get("/api/usage/summary", () =>
    HttpResponse.json({
      total_tokens: 142850,
      prompt_tokens: 98420,
      completion_tokens: 44430,
      cached_tokens: 25110,
      total_cost_usd: 0.0417,
      total_requests: 42,
      average_latency_ms: 872,
    })
  ),

  // ── Settings ────────────────────────────────────────────────────────────
  http.get("/api/settings", () => HttpResponse.json(mockSettings)),
  http.put("/api/settings", async ({ request }) => {
    const body = (await request.json()) as Partial<typeof mockSettings>
    return HttpResponse.json({ ...mockSettings, ...body })
  }),
  http.get("/api/settings/memories", () => HttpResponse.json(mockMemories)),
  http.post("/api/settings/memories", async ({ request }) => {
    const body = (await request.json()) as { content: string; category?: string }
    return HttpResponse.json({
      ...mockMemories[0],
      id: "mem-new-1",
      content: body.content,
      category: body.category ?? "preference",
    })
  }),
  http.delete("/api/settings/memories/:id", () =>
    HttpResponse.json(null, { status: 204 })
  ),
  http.get("/api/settings/memory/items", () =>
    HttpResponse.json(mockCanonicalMemoryItems)
  ),
  http.get("/api/settings/memory/episodes", () =>
    HttpResponse.json(mockCanonicalMemoryEpisodes)
  ),
  http.get("/api/settings/memory/procedures", () =>
    HttpResponse.json(mockCanonicalMemoryProcedures)
  ),
  http.get("/api/settings/memory/working", () =>
    HttpResponse.json(mockCanonicalMemoryWorkingSets)
  ),
  http.get("/api/settings/memory/audit", () =>
    HttpResponse.json(mockCanonicalMemoryAudit)
  ),
  http.get("/api/settings/keys", () => HttpResponse.json(mockAPIKeys)),
  http.post("/api/settings/keys", async ({ request }) => {
    const body = (await request.json()) as { provider: string; label?: string }
    return HttpResponse.json({
      ...mockAPIKeys[0],
      id: "key-new-1",
      provider: body.provider,
      key_preview: "• • • • 0000",
      label: body.label ?? null,
    })
  }),
  http.delete("/api/settings/keys/:id", () =>
    HttpResponse.json(null, { status: 204 })
  ),

  // ── Projects ────────────────────────────────────────────────────────────
  // These mirror the BFF routes at `/api/projects` and `/api/projects/:id`;
  // `api-parity.test.ts` requires every route to have a mock so the path is
  // reachable from the component layer.
  http.get("/api/projects", () => HttpResponse.json([])),
  http.post("/api/projects", async ({ request }) => {
    const body = (await request.json()) as { name: string }
    return HttpResponse.json(
      {
        id: "project-new-1",
        name: body.name,
        description: null,
        created_at: "2026-10-01T10:00:00Z",
        updated_at: "2026-10-01T10:00:00Z",
      },
      { status: 201 }
    )
  }),
  http.patch("/api/projects/:projectId", async ({ request, params }) => {
    const body = (await request.json()) as {
      name?: string
      description?: string | null
    }
    // Echo the id back, not a hardcoded one: a client that patches an existing
    // row replaces it by id, and a mock that returns a different id makes that
    // replace impossible to exercise (a rename would look like a no-op).
    return HttpResponse.json({
      id: params.projectId ?? "project-new-1",
      name: body.name ?? "Project",
      description: body.description ?? null,
      created_at: "2026-10-01T10:00:00Z",
      updated_at: "2026-10-01T10:00:00Z",
    })
  }),
  http.delete("/api/projects/:projectId", () =>
    HttpResponse.json(null, { status: 204 })
  ),

  // ── HITL ────────────────────────────────────────────────────────────────
  http.post("/api/hitl", () => HttpResponse.json({ status: "received" })),

  // ── Chat stream (Vercel AI SDK data-stream) ─────────────────────────────
  http.post("/api/chat", async () => {
    await delay(10)
    return new HttpResponse(chatStreamBody(), {
      headers: {
        "Content-Type": "text/plain; charset=utf-8",
        "X-Vercel-AI-Data-Stream": "v1",
      },
    })
  }),

  // ── Admin (proxied to backend /api/v1/admin/*) ──────────────────────────
  http.get("/api/admin/users", () =>
    HttpResponse.json([
      {
        id: "usr-01",
        email: "admin@nexus.ai",
        username: "admin",
        full_name: "Lead Administrator",
        role: "admin",
        is_active: true,
        created_at: "2026-09-01T10:00:00Z",
      },
    ])
  ),
  http.post("/api/admin/users/:id/toggle-status", () =>
    HttpResponse.json({ detail: "ok" })
  ),
  http.get("/api/admin/system-status", () =>
    HttpResponse.json({ status: "healthy", database: "connected", redis_cache: "connected" })
  ),
  http.get("/api/admin/audit-logs", () =>
    HttpResponse.json([
      {
        id: "log-1",
        action: "AUTH_LOGIN",
        resource_type: "user",
        status: "success",
        ip_address: "127.0.0.1",
        created_at: "2026-09-06T00:00:00Z",
      },
    ])
  ),

  // ── Plans (plan-then-approve) ───────────────────────────────────────────
  http.post("/api/conversations/:id/plan", async ({ request }) => {
    const body = (await request.json()) as { task?: string }
    return HttpResponse.json({
      ...mockPlan,
      id: "plan-new-1",
      title: body.task?.slice(0, 60) ?? mockPlan.title,
    })
  }),

  http.get("/api/conversations/:id/plans", () => HttpResponse.json([mockPlan])),

  http.post("/api/plans/:id/approve", () =>
    HttpResponse.json({
      ...mockPlan,
      status: "approved",
      decided_at: new Date().toISOString(),
    })
  ),

  http.post("/api/plans/:id/reject", () =>
    HttpResponse.json({
      ...mockPlan,
      status: "rejected",
      decided_at: new Date().toISOString(),
    })
  ),

  // ── Artifacts (persisted + versioned) ───────────────────────────────────
  http.get("/api/artifacts", () => HttpResponse.json(mockArtifacts)),

  http.post("/api/artifacts", async ({ request }) => {
    const body = (await request.json()) as {
      title?: string
      language?: string
      content?: string
    }
    return HttpResponse.json({
      ...mockArtifacts[0],
      id: "art-new-1",
      title: body.title ?? mockArtifacts[0].title,
      language: body.language ?? mockArtifacts[0].language,
      content: body.content ?? mockArtifacts[0].content,
      version: 1,
    })
  }),

  http.get("/api/artifacts/:id", () =>
    HttpResponse.json({
      ...mockArtifacts[0],
      versions: [{ ...mockArtifacts[0], version: 1 }],
    })
  ),

  http.post("/api/artifacts/:id/versions", () =>
    HttpResponse.json({
      ...mockArtifacts[0],
      version: mockArtifacts[0].version + 1,
    })
  ),

  http.delete("/api/artifacts/:id", () =>
    HttpResponse.json(null, { status: 204 })
  ),

  // ── Admin: lifecycle hooks ──────────────────────────────────────────────
  http.get("/api/admin/hooks", () => HttpResponse.json(mockHookPolicies)),

  http.post("/api/admin/hooks", async ({ request }) => {
    const body = (await request.json()) as {
      name?: string
      tool_name?: string
      action?: string
    }
    return HttpResponse.json({
      ...mockHookPolicies[0],
      id: "hook-new-1",
      name: body.name ?? mockHookPolicies[0].name,
      tool_name: body.tool_name ?? mockHookPolicies[0].tool_name,
      action: body.action ?? mockHookPolicies[0].action,
    })
  }),

  http.put("/api/admin/hooks/:id", async ({ request }) => {
    const body = (await request.json()) as { enabled?: boolean }
    return HttpResponse.json({
      ...mockHookPolicies[0],
      enabled: body.enabled ?? mockHookPolicies[0].enabled,
    })
  }),

  http.delete("/api/admin/hooks/:id", () =>
    HttpResponse.json(null, { status: 204 })
  ),

  // ── Admin: slice monitoring / fairness / bandits ─────────────────────────
  http.get("/api/admin/monitoring/slices", () => HttpResponse.json(mockSliceReport)),
  http.get("/api/admin/monitoring/fairness", () => HttpResponse.json(mockFairnessReport)),
  http.get("/api/admin/monitoring/bandits", () => HttpResponse.json(mockBanditStatus)),

  // ── Admin: prompt-optimization run + evidence trail ──────────────────────
  http.get("/api/admin/optimization/runs", () => HttpResponse.json(mockOptimizationRuns)),
  http.post("/api/admin/optimization/run", async ({ request }) => {
    const body = (await request.json()) as { baseline_prompt?: string }
    return HttpResponse.json(
      {
        ...mockOptimizationRuns[0],
        id: "opt-run-new-1",
        baseline_prompt: body.baseline_prompt ?? mockOptimizationRuns[0].baseline_score,
        created_at: new Date().toISOString(),
      },
      { status: 201 }
    )
  }),

  // ── Admin: responsible-ML / compliance audit surface ─────────────────────
  http.get("/api/admin/audit", () => HttpResponse.json(mockAuditReport)),
  http.get("/api/admin/audit/redteam", () =>
    HttpResponse.json({ runs: mockRedTeamRuns })
  ),

  // ── Admin: evaluation suite ──────────────────────────────────────────────
  // Distinctive evaluator names let component tests prove the response came
  // from the mocked endpoint, not from an empty default in the UI.
  http.post("/api/admin/evaluation/rag", () =>
    HttpResponse.json({
      scores: {
        faithfulness: 0.91,
        answer_relevance: 0.88,
        context_precision: 0.8,
        overall_score: 0.87,
      },
      evaluator: "ragas",
    })
  ),
  http.post("/api/admin/evaluation/quality", () =>
    HttpResponse.json({
      metrics: { tokens_per_second: 42, wording_efficiency: 0.8, formatting_score: 1 },
      evaluator: "quality",
    })
  ),
  http.post("/api/admin/evaluation/redteam", () =>
    HttpResponse.json({
      report: { total_probes: 12, blocked_probes: 11, defense_rate: 11 / 12 },
      evaluator: "redteam",
    })
  ),
  http.post("/api/admin/evaluation/arena", () =>
    HttpResponse.json({ winner: "A", result: { score: 0.75 } })
  ),
  http.post("/api/admin/evaluation/conversational", () =>
    HttpResponse.json({
      results: [{ metric: "compliance", score: 0.9 }],
      evaluator: "conversational",
    })
  ),
  http.post("/api/admin/evaluation/prompt-regression", () =>
    HttpResponse.json({ score: 0.92, threshold: 0.8, passed: true })
  ),
  http.get("/api/admin/evaluation/traces/compare", () =>
    HttpResponse.json({
      trace_a: { trace_id: "trace-a", cost_usd: 0.01 },
      trace_b: { trace_id: "trace-b", cost_usd: 0.02 },
      delta: { cost_usd: 0.01, tokens: 10, latency_ms: 5, confidence: 0.02 },
    })
  ),
  http.get("/api/admin/evaluation/traces/:traceId", ({ params }) =>
    HttpResponse.json({ trace_id: String(params.traceId), events: [] })
  ),

  // ── Organizations / share links / outbound webhooks ───────────────────
  // These surfaces gained their first UI, so every route they rely on needs a
  // mock or their component tests fall through to nothing (see api-parity).
  http.get("/api/orgs", () => HttpResponse.json(mockOrganizations)),
  http.post("/api/orgs", async ({ request }) => {
    const body = (await request.json()) as { name?: string }
    return HttpResponse.json(
      {
        id: "org-new",
        name: body.name ?? "New Org",
        slug: (body.name ?? "new-org").toLowerCase().replace(/\s+/g, "-"),
        role: "owner",
        created_at: new Date().toISOString(),
      },
      { status: 201 }
    )
  }),
  http.post("/api/orgs/invites/accept", () =>
    HttpResponse.json({ status: "joined", organization_id: "org-1", name: "Verify Org" })
  ),
  http.post("/api/orgs/:id/invites", async ({ request }) => {
    const body = (await request.json()) as { email?: string }
    return HttpResponse.json(
      {
        id: "inv-1",
        email: body.email ?? "colleague@example.com",
        role: "member",
        status: "pending",
        dev_accept_url: "http://localhost:3001/invite?token=dev-token",
      },
      { status: 201 }
    )
  }),
  http.post("/api/orgs/:id/leave", () => HttpResponse.json({ status: "left" })),
  // Detail / edit / delete / members / invite listing. These routes existed (or
  // now exist) in the BFF and had no mock, which the api-parity test reports as
  // a path no component test can reach.
  http.get("/api/orgs/:id", () =>
    HttpResponse.json({
      ...mockOrganizations[0],
      owner_id: "user-1",
      member_count: 1,
    })
  ),
  http.patch("/api/orgs/:id", async ({ request }) => {
    const body = (await request.json()) as { name?: string; description?: string }
    return HttpResponse.json({
      ...mockOrganizations[0],
      name: body.name ?? mockOrganizations[0].name,
      description: body.description ?? null,
    })
  }),
  http.delete("/api/orgs/:id", () => HttpResponse.json({ status: "deleted" })),
  http.get("/api/orgs/:id/members", () =>
    HttpResponse.json([
      { user_id: "user-1", email: "owner@example.com", role: "owner", joined_at: null },
    ])
  ),
  http.get("/api/orgs/:id/invites", () =>
    HttpResponse.json([
      {
        id: "inv-1",
        email: "invitee@example.com",
        role: "member",
        status: "pending",
        expires_at: null,
        created_at: null,
      },
    ])
  ),

  // ── Account export / agent capabilities ────────────────────────────────
  // `/api/account` reads the GDPR export (GET) and deletes the account (DELETE).
  http.get("/api/account", () =>
    HttpResponse.json({ schema_version: "1.0", user: { id: "user-1" }, conversations: [] })
  ),
  http.delete("/api/account", () => HttpResponse.json({ status: "deleted" })),
  http.get("/api/prompts/templates", () =>
    HttpResponse.json([
      {
        id: "tpl-1",
        user_id: null,
        title: "Summarise a document",
        category: "general",
        system_prompt: "You are a concise summariser.",
        user_prompt_template: "Summarise the following:\n\n{{text}}",
        input_variables: ["text"],
        is_public: true,
        version: 1,
        created_at: "2026-01-01T00:00:00",
        updated_at: "2026-01-01T00:00:00",
      },
    ])
  ),
  http.post("/api/prompts/templates", async ({ request }) => {
    const body = (await request.json()) as { title?: string; system_prompt?: string }
    return HttpResponse.json(
      {
        id: "tpl-new",
        user_id: "user-1",
        title: body.title ?? "Untitled",
        category: "general",
        system_prompt: body.system_prompt ?? "",
        user_prompt_template: null,
        input_variables: [],
        is_public: false,
        version: 1,
        created_at: "2026-01-01T00:00:00",
        updated_at: "2026-01-01T00:00:00",
      },
      { status: 201 }
    )
  }),
  http.get("/api/prompts/skills", () => HttpResponse.json([])),
  http.get("/api/tools", () =>
    HttpResponse.json([
      { name: "web_search", description: "Search the web", parameters: {} },
      { name: "code_execute", description: "Run code in a sandbox", parameters: {} },
    ])
  ),

  http.get("/api/conversations/:id/share", () => HttpResponse.json([])),
  http.post("/api/conversations/:id/share", () =>
    HttpResponse.json(
      {
        token: "share-token-1",
        url: "http://localhost:3001/share/share-token-1",
        expires_at: null,
      },
      { status: 201 }
    )
  ),
  http.delete("/api/conversations/:id/share", () =>
    HttpResponse.json({ status: "revoked" })
  ),
  http.get("/api/public/shares/:token", () => HttpResponse.json(mockPublicShare)),

  http.get("/api/webhooks", () => HttpResponse.json(mockWebhookEndpoints)),
  http.post("/api/webhooks", async ({ request }) => {
    const body = (await request.json()) as { url?: string; events?: string[] }
    return HttpResponse.json(
      {
        id: "wh-new",
        url: body.url ?? "https://example.com/hook",
        events: body.events ?? ["message.completed"],
        is_active: true,
        has_secret: true,
        secret: "mock-signing-secret",
        created_at: new Date().toISOString(),
      },
      { status: 201 }
    )
  }),
  http.patch("/api/webhooks/:id", async ({ request }) => {
    const body = (await request.json()) as { is_active?: boolean }
    return HttpResponse.json({ id: "wh-1", is_active: body.is_active ?? true })
  }),
  http.delete("/api/webhooks/:id", () => HttpResponse.json(null, { status: 204 })),
  http.get("/api/webhooks/:id/deliveries", () => HttpResponse.json([])),
]