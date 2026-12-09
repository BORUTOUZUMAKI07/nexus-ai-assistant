# LLM Gateway Evaluation (custom gateway at parity)

> Purpose: document how Nexus evaluates LLM gateway/routing choices. This is a
> small, honest evaluation artifact for the "gateway / routing infrastructure PoC"
> angle.
>
> **No fabricated benchmark numbers.** Every number below comes from the
> recorded command on the recorded date. Re-run the script in your own
> environment before reusing a number; provider latency moves.

## Scope

Question: what should Nexus use as the model gateway/routing layer for agent and
chat workloads?

Candidates considered:

| Option | Role | Status |
|---|---|---|
| LiteLLM (in-project router/groups) | Multi-provider gateway: model groups, provider fallback, request shaping, usage/cost hooks | **Adopted; selectable and the hybrid fallback** |
| Direct provider SDKs (OpenAI/Groq/Gemini separately) | No gateway abstraction | Rejected for app runtime (duplicated routing/fallback/cost logic) |
| Custom gateway (in-repo) | OpenAI-compatible gateway with full parity to every `ai_client` method the app calls, plus Router-style policies | **Built at full parity; default primary under `hybrid`** |
| Open-Jev decision runtime | Typed decision model (not a general LLM gateway) | **Evaluated, not adopted** as a runtime dependency; useful idea reimplemented in-house. See [`upstream-adoption.md`](upstream-adoption.md) |

## Which gateway runs today

- **Default:** `LLM_GATEWAY=hybrid`. The custom gateway serves the chat/agent path
  and LiteLLM is the fallback when the custom path raises, so both
  implementations are used in one process.
- `LLM_GATEWAY=custom`: only the custom gateway serves chat, streaming,
  speech-to-text, text-to-speech, and token counting.
- `LLM_GATEWAY=litellm`: only the in-process LiteLLM Router serves the path.
- All three share the same policy surface: ordered fallbacks, weighted
  deployment selection, per-deployment RPM/TPM budgets, and bounded
  retry/backoff with jitter.
- Both gateways implement STT and TTS directly. TTS is a single shared edge-tts
  helper (`backend/app/infrastructure/ai/speech.py`) — it is provider-agnostic and
  key-less, so neither gateway "delegates" it to the other. STT is implemented per
  gateway: `litellm.atranscription` for LiteLLM, raw OpenAI-compatible HTTP for the
  custom gateway, both with the same Gemini fallback.
- The API-layer `ResponseCache`/`SemanticResponseCache` sits above the gateway, so
  normal chat caching applies to both.
- Only one `ai_client` is selected per process. The benchmark script runs
  LiteLLM, custom, and hybrid side by side for comparison.

## Capability parity matrix

The custom gateway is not a chat-only wrapper: it implements the full public
`ai_client` surface the app calls (`complete`, `completion`, `astream`,
`stream_completion`, `transcribe_audio`, `synthesize_speech`, `stream_speech`,
`count_tokens`).

| Capability | LiteLLM | Custom | Hybrid |
|---|---|---|---|
| Model-group routing / provider resolution | Yes | Yes | Custom primary |
| Ordered fallback chain | Router `fallbacks` | Shared `CHAT_FALLBACK_GROUPS` | Primary group only, then LiteLLM (single fallback owner) |
| Provider-aware short-circuit (401/403/connect) | Router policy | Yes | Yes (custom primary) |
| Circuit breaker + in-flight bulkhead | Yes | Same guards | Same guards |
| Per-group timeouts | Router `model_list` | `_GROUP_TIMEOUTS` (mirrors router) | Custom + LiteLLM |
| Non-streaming completion | Yes | Yes | Yes |
| Streaming completion | Yes | Yes | Yes (no replay after first chunk) |
| Streaming usage accounting | Provider `stream_options` | Provider `stream_options`, else chars/4 | Same as custom |
| Token usage + cost + provenance | `completion_cost` | `_DEPLOYED_MODEL_COSTS`, `pricing_known` | Same as custom |
| Logprobs passthrough | Yes | Yes | Custom primary |
| `response_format` passthrough | Yes | Yes | Custom primary |
| BYOK provider keys | Yes | Yes (shared ContextVar bridge) | Custom primary |
| Budget choke point | Yes | Yes | Custom primary |
| STT primary (Groq Whisper) | `litellm.atranscription` | Raw `/audio/transcriptions` | Custom primary |
| STT fallback (Gemini) | Multimodal chat path | Native `generateContent` | Custom primary, then LiteLLM |
| TTS synthesize / stream | Shared edge-tts | Shared edge-tts | Custom primary, then LiteLLM |
| Token counting | `litellm.encode` | `litellm.encode` | LiteLLM |
| Router load balancing / RPM / TPM budgets | Yes | Yes (`gateway_policy.py`) | Custom primary |
| Router retry/backoff policy | Yes | Yes (bounded, jittered, honors `Retry-After`) | Custom primary (retries 0; LiteLLM retries) |
| Opt-in hedged tail latency | No | No | Yes (off by default) |
| Instructor structured-output pipeline | Yes | `response_format` passthrough only | Custom primary, LiteLLM on failure |
| Cross-worker response cache | Redis (litellm cache) | Process-local opt-in cache | Custom cache + Redis above |

The custom gateway now implements the Router policies that were the last real gap.
`backend/app/infrastructure/ai/gateway_policy.py` owns them:

- **Weighted deployment selection:** a group's `model_list` entries are ordered
  by weighted random permutation (LiteLLM's default `simple-shuffle` family).
  A `weight <= 0` deployment is only used after every positive-weight deployment
  fails. `fast_chat` now pools Groq `qwen3.8-27b` (weight 4, the healthy path)
  with Gemini `gemini-3.5-flash-lite` as a **failover-only** deployment
  (weight 0). A live run showed Gemini flash-lite is ~10x slower than Groq
  (~1 s typical, with 8–12 s stalls, vs ~85–210 ms on Groq), so sending it
  healthy traffic inflated p95 by 30–65x. Weight 0 keeps the failover benefit —
  a bad Groq moment is routed around *inside* the group instead of paying a whole
  cross-group fallback — without the tail cost. Both deployments use the
  tightened 12 s timeout.
- **Per-deployment RPM/TPM budgets:** sliding 60-second windows keyed by
  deployment, admitted against an estimated prompt and reconciled with reported
  completion tokens. Budgets default to `0` (disabled) and can be set per
  deployment or globally via `CUSTOM_GATEWAY_DEFAULT_RPM` / `_TPM`.
- **Retry/backoff:** transient failures (408/409/425/429/5xx/timeouts) retry
  within the same deployment before the fallback chain moves on. Backoff doubles
  from `CUSTOM_GATEWAY_RETRY_BASE_SECONDS`, adds jitter, is capped by
  `CUSTOM_GATEWAY_RETRY_MAX_SECONDS`, and honors a provider's `Retry-After` up to
  that cap. 400/401/403/404 fail over immediately. Streaming retries only happen
  before the first byte reaches the caller. The default is one retry; hybrid
  constructs its custom primary with `max_retries=0` and the fallback chain
  disabled, so LiteLLM is the only fallback owner and there is no stacked
  retry/backoff budget before the hand-off.
- **Opt-in hedging (hybrid only):** with
  `CUSTOM_GATEWAY_HEDGE_ENABLED=true`, the primary gets
  `CUSTOM_GATEWAY_HEDGE_DELAY_SECONDS` (default 0.8 s) to produce a completion or
  first stream chunk. If it has not, the LiteLLM fallback starts in parallel and
  the first success wins; the loser is cancelled. It spends an extra provider
  call on slow requests and does not help when the fallback shares the same slow
  provider, so it is off by default.

## Network / VPN behavior

The gateway choice does **not** change which hosts must be reachable:

| Path | Endpoint(s) |
|---|---|
| Chat / agents | `api.groq.com`, `openrouter.ai`, `generativelanguage.googleapis.com` |
| Speech-to-text | Groq, then Gemini |
| Text-to-speech | `edge-tts` WebSocket to Microsoft |

Under a VPN that denies one provider (the 403-on-egress symptom recorded in the
code comments), both gateways recover through fallback: chat moves to
Gemini/OpenRouter, STT moves to Gemini. The custom gateway skips the failed
provider for the rest of the call; LiteLLM uses its router `fallbacks`.

A VPN that blocks **all** providers, or blocks Microsoft's WSS endpoint, will
break **both** implementations equally. TTS is the most VPN-sensitive path
because edge-tts is a WebSocket. This was not tested under a VPN; treat
"works over VPN" as dependent on which hosts the VPN allows, not on the gateway.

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

## Custom gateway (full-parity implementation)

- Implementation: `backend/app/infrastructure/ai/custom_gateway.py`
  (`CustomGatewayService`).
- Shared speech helper: `backend/app/infrastructure/ai/speech.py`
  (`synthesize_speech`, `stream_speech`, `tts_media_type`), used by both gateways.
- Hybrid wrapper: `backend/app/infrastructure/ai/hybrid_gateway.py`
  (`HybridGatewayService`) runs the custom gateway first and falls back to
  LiteLLM on failure. In hybrid mode the custom primary only tries its own model
  group (its multi-group chain is disabled) and retries are 0, so the two layers
  do not both own the fallback. Speech follows the same primary-then-fallback
  shape.
- Selector: `LLM_GATEWAY` in `backend/app/core/config.py`
  (`hybrid` default; `custom` and `litellm` select one implementation).
- Wiring: `backend/app/infrastructure/ai/litellm_client.py` chooses the
  implementation for `ai_client`.
- Policy module: `backend/app/infrastructure/ai/gateway_policy.py` supplies
  weighted deployment selection, RPM/TPM admission, and retry/backoff.
- Benchmark: `scripts/bench_llm_gateway.py` (real calls only with `--live`;
  `--include-audio` adds TTS and STT).

What it does:

- OpenAI-compatible chat-completions calls to Groq, OpenRouter, and Gemini
  (Gemini's official OpenAI-compatibility endpoint:
  `https://generativelanguage.googleapis.com/v1beta/openai/`).
- Group aliasing and provider/model resolution from the existing routing tables,
  and the **same ordered fallback chain** as the LiteLLM service
  (`CHAT_FALLBACK_GROUPS`) when the custom gateway runs standalone
  (`LLM_GATEWAY=custom`). Under `hybrid` the chain is deliberately handed to
  LiteLLM so there is a single fallback owner.
- One pooled `httpx.AsyncClient` per service instance, so connections are reused
  across calls instead of paying client setup on every request.
- Provider-aware short-circuiting: a 401/403 or connection failure marks that
  provider exhausted for the current call, so the remaining groups on the same
  provider are skipped rather than retried.
- The same `CircuitBreaker` and `InFlightLimiter` used by LiteLLM, and the same
  per-group timeouts declared in the Router's `model_list` (`fast_chat` is 12 s;
  the other groups remain 20–30 s).
- Weighted deployment selection within a group (`fast_chat` pools Groq with a
  Gemini failover-only deployment at weight 0), per-deployment RPM/TPM budgets
  over sliding 60-second windows, and bounded retry/backoff with jitter that
  honors `Retry-After` (see the policy section above).
- On `hybrid`, an opt-in hedge that starts LiteLLM in parallel if the custom
  primary has not produced a result or first chunk within the configured delay;
  the first success wins and the loser is cancelled.
- Streaming usage accounting: requests `stream_options.include_usage` where the
  provider supports it and records provider-reported usage; otherwise the honest
  chars/4 estimate stands.
- Real speech-to-text: Groq Whisper through the OpenAI-compatible
  `/audio/transcriptions` endpoint, then Gemini's native `generateContent` with
  inline audio for the same fallback the LiteLLM path uses.
- Real text-to-speech through the shared edge-tts helper (same engine as LiteLLM,
  not a delegation call).
- Optional bounded in-process cache for deterministic (`temperature == 0`)
  calls, gated by `LLM_GATEWAY_CACHE_ENABLED` (off by default).
- Per-call logging of latency, prompt/completion tokens, cached tokens, cost,
  pricing provenance, provider, resolved model, and fallback events.
- BYOK keys through the existing contextvar bridge.

## Measured results (full-parity build)

**Run:** 2026-12-10, local Windows development machine, Python 3.12.13.
**Chat workload:** `fast_chat` (`groq/qwen/qwen3.8-27b`), prompt
"Reply with the single word OK and nothing else.", `max_tokens=8`,
`temperature=0.0`, 10 calls per gateway.
**Audio workload:** 4 TTS calls per gateway on the same sentence; 4 STT calls
per gateway on 4 *distinct* edge-tts-generated MP3 fixtures (distinct content so
LiteLLM's Redis transcription cache does not serve repeats).

Commands:

```bash
# Chat + TTS + STT for LiteLLM and custom
uv run --project backend python scripts/bench_llm_gateway.py \
  --live --calls 10 --gateway both --include-audio --audio-calls 4 --timeout 60

# Chat + TTS + STT for hybrid
uv run --project backend python scripts/bench_llm_gateway.py \
  --live --calls 10 --gateway hybrid --include-audio --audio-calls 4 --timeout 60
```

### Chat (10 calls per gateway)

| Candidate | p50 ms | p95 ms | Min / Max ms | Success | Resolved model | Tokens in/out per call | Cost field |
|---|---:|---:|---:|---:|---|---|---|
| LiteLLM Router | 129.3 | 1012.1 | 92.3 / 1028.9 | 10/10 | `qwen/qwen3.8-27b` | 22 / 2 | `0.0` (pricing known) |
| Custom gateway | 160.8 | 425.3 | 93.9 / 452.7 | 10/10 | `qwen/qwen3.8-27b` | 22 / 2 | `0.0` (pricing known) |
| Hybrid (custom first) | 99.7 | 159.0 | 83.9 / 201.5 | 10/10 | `qwen/qwen3.8-27b` | 22 / 2 | `0.0` (pricing known) |

Notes:

- One run; provider latency is noisy, so treat the p50 spread as directional,
  not a stable ranking. The meaningful earlier delta was connection pooling
  (custom ~1070 ms p50 before pooling).
- All three returned identical token counts and resolved the same provider
  model (`qwen/qwen3.8-27b`). No fallback fired on the normal path.
- The `fast_chat` group now carries a second Gemini flash-lite deployment at
  weight `0` (failover-only). An earlier 4:1 run that let Gemini take ~20% of
  healthy traffic inflated custom/hybrid p95 to ~5.1 s / ~11.1 s, because
  flash-lite is ~1 s typical with 8–12 s stalls versus ~85–210 ms on Groq. With
  weight 0 no chat call in this run touched Gemini and p95 returned to
  sub-second, while the deployment stays available for in-group failover.
- LiteLLM's p95 here is two ~1 s warm-up spikes (calls 1 and 5), not steady-state
  latency; the steady state is ~92–169 ms. Hybrid tracks the custom gateway's
  fast path (p50 99.7 ms, min 83.9 ms) because the custom side answers without a
  second call.

### Text-to-speech (4 calls per gateway)

| Candidate | p50 ms | p95 ms | Min / Max ms | Success | Audio bytes | Engine |
|---|---:|---:|---:|---:|---:|---|
| LiteLLM | 1020.9 | 1228.3 | 911.7 / 1261.8 | 4/4 | 27648 | Shared edge-tts |
| Custom | 854.9 | 868.7 | 851.0 / 870.7 | 4/4 | 27648 | Shared edge-tts |
| Hybrid (custom first) | 972.5 | 1065.8 | 929.2 / 1081.7 | 4/4 | 27648 | Shared edge-tts |

TTS is the same shared helper in every gateway, so identical byte counts are
expected and the timing spread is network jitter to Microsoft's endpoint.

### Speech-to-text (4 distinct fixtures per gateway)

| Candidate | p50 ms | p95 ms | Min / Max ms | Success | Transcript word hits | Primary |
|---|---:|---:|---:|---:|---:|---|
| LiteLLM (`litellm.atranscription`) | 335.5 | 1627.8 | 297.4 / 1851.0 | 4/4 | 7/9 | Groq Whisper |
| Custom (raw HTTP) | 331.1 | 399.8 | 307.6 / 407.9 | 4/4 | 7/9 | Groq Whisper |
| Hybrid (custom first) | 320.0 | 372.3 | 279.9 / 379.2 | 4/4 | 7/9 | Groq Whisper |

Notes:

- The first LiteLLM STT call in a process is ~1.9 s (client/import warm-up); warm
  calls are ~297–363 ms. The custom raw-HTTP path is ~308–408 ms throughout, with
  no cold-start spike.
- `7/9` word hits is expected: edge-tts says "river bank" as two words but the
  recognizer returns "riverbank" as one token, so `river` and `bank` are not
  matched separately. The transcript is otherwise verbatim, and all gateways
  produced the same text.
- **Dependency finding (fixed):** on a clean install, 1–3 of the LiteLLM STT calls
  failed with `ModuleNotFoundError: No module named 'soundfile'`. LiteLLM's
  transcription logging module imports `soundfile` at module top level, so the
  provider call itself being HTTP-only is not enough. Added
  `soundfile>=0.12.1` to `backend/pyproject.toml`; after the rebuild all 4/4
  LiteLLM STT calls succeeded. The custom gateway's raw HTTP STT never needed it.

### Earlier forced-fallback measurement (previous build)

These numbers are from an earlier build/date and are kept for history. The
fallback chain was later unified into `CHAT_FALLBACK_GROUPS`, so re-run
`--force-fallback` before quoting them as current.

| Candidate | p50 ms | p95 ms | Min / Max ms | Success | Resolved model | Fallback logged |
|---|---:|---:|---:|---:|---|---|
| LiteLLM Router | 8765.9 | 9662.2 | 7765.5 / 9761.8 | 3/3 | `gemini-3.5-flash-lite` | `llm_provider_fallback` |
| Custom gateway | 7840.7 | 10265.0 | 6916.5 / 10534.4 | 3/3 | `gemini-3.5-flash-lite` | `llm_provider_fallback` + `custom_gateway_provider_skipped` |

Finding then: both reached the fallback and returned a real answer; the custom
gateway skipped the remaining Groq groups after the first fatal failure instead
of retrying them.

## Reproduce it

Provider keys come from `backend/.env` (gitignored) or the process environment.
The script refuses to run without `--live`, and it never prints keys.

```bash
# Normal chat path
uv run --project backend python scripts/bench_llm_gateway.py \
  --live --calls 10 --model fast_chat --timeout 60

# Chat + TTS + STT (LiteLLM and custom)
uv run --project backend python scripts/bench_llm_gateway.py \
  --live --calls 10 --gateway both --include-audio --audio-calls 4 --timeout 60

# Chat + TTS + STT (hybrid)
uv run --project backend python scripts/bench_llm_gateway.py \
  --live --calls 10 --gateway hybrid --include-audio --audio-calls 4 --timeout 60

# Fallback path (breaks only the primary Groq key for the measurement)
uv run --project backend python scripts/bench_llm_gateway.py \
  --live --calls 3 --model fast_chat --timeout 90 --force-fallback
```

To select a gateway for a local comparison:

```bash
# Custom gateway only
LLM_GATEWAY=custom

# Custom primary with LiteLLM fallback (default)
LLM_GATEWAY=hybrid
```

Leaving `LLM_GATEWAY` unset uses `hybrid`. The opt-in in-process
cache is off by default; set `LLM_GATEWAY_CACHE_ENABLED=true` to enable it.

## Decision summary

- **Default gateway is `hybrid`:** the custom gateway serves first and the
  in-process LiteLLM Router is the fallback when the custom path raises, so both
  implementations are exercised in one process.
- **Hybrid has a single fallback owner.** The custom primary tries its own model
  group only, with retries 0; LiteLLM owns the cross-group chain and its own
  retry policy. This removes the stacked retry/timeout budget that used to sit
  before the hand-off.
- **The custom gateway is at feature and policy parity for everything the app
  calls** (chat, streaming, STT, TTS, token counting) and is competitive on
  latency. It now also implements weighted deployment selection (with
  `fast_chat`'s Gemini deployment kept at weight 0, failover-only),
  per-deployment RPM/TPM budgets, and bounded retry/backoff with jitter, closing
  the last Router-policy gap.
- **`LLM_GATEWAY=litellm` and `=custom` remain selectable** for comparing one
  implementation on its own or rolling back without a code change.
- **The policy layer does not change healthy-path numbers.** The measured run
  above had no failures, so no retry or budget fired; those rows remain the
  honest normal-path comparison. p50 is already near the free-provider floor, so
  the optimization work targets failure paths and the tail, not the median.
- **Hedging is opt-in.** It is the only mechanism that can cut a provider stall
  that is still under the timeout, but it spends extra quota and cannot help if
  the fallback shares the slow provider, so it stays off by default.
- **Do not adopt Open-Jev** runtime; keep the typed-decision idea and implement
  it on LiteLLM logprobs.
- **Next steps:** move the opt-in gateway cache to Redis for multi-worker runs,
  evaluate hedging with a live run when tail latency matters, and compare against
  a LiteLLM proxy deployment (centralized keys, rate limits, cross-service
  observability).

## Sources used

- LiteLLM Router/fallback and cost tracking (official docs):
  `https://docs.litellm.ai/docs/proxy/reliability`,
  `https://docs.litellm.ai/docs/completion/token_usage`.
- Gemini OpenAI compatibility (official docs):
  `https://ai.google.dev/gemini-api/docs/openai`.
- Groq and OpenRouter expose OpenAI-compatible `/chat/completions` endpoints;
  the custom gateway uses those base URLs directly through `httpx`.
- Groq audio transcription endpoint (official docs):
  `https://console.groq.com/docs/speech-to-text`.
- Gemini `generateContent` inline audio (official docs):
  `https://ai.google.dev/gemini-api/docs/audio`.
