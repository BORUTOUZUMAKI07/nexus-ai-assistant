"""
Application Settings — loaded from environment / .env file.
All optional keys default to None (free-tier compatible).
"""

import json
import logging
import os
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Literal, cast

from dotenv import load_dotenv
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

# Load backend/.env into os.environ as well as into Settings. Several internal
# consumers read the process environment directly — mem0 (MEM0_API_KEY),
# LangSmith (LANGSMITH_API_KEY), and the LangGraph Postgres checkpointer
# (DATABASE_URL in orchestrator/graph.py) — and would otherwise miss the same
# values pydantic-settings loads below. `override=False` keeps real deployment
# env vars higher-priority than the local .env file.
load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)

# Prevent LiteLLM from blocking boot/imports with remote GitHub retries when
# offline or during cold start. Bundled local cost map is used immediately.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "true")


# Secret values that have appeared in backend/.env.example, and which therefore
# live in a public repository. An operator who copies the example to .env and
# only flips ENVIRONMENT=production would otherwise boot with a signing key
# anyone can read — the previous guard compared against placeholder strings that
# no longer matched the example file, so it silently stopped protecting it.
#
# The production validator rejects any of these by value. Keep this set in sync
# with backend/.env.example; tests/security/test_config_secrets.py fails if they drift.
PUBLISHED_EXAMPLE_SECRETS: frozenset[str] = frozenset(
    {
        # Current .env.example text.
        "change-this-to-a-super-secret-hex-key-in-production-min-32-chars",
        "super-secret-aes256-encryption-key-for-byok-keys-32bytes",
        # Historical values from earlier revisions, still worth refusing.
        "nexus-development-secret-key-min-32-chars-long-must-be-secure",
        "nexus-aes256-key-32bytes-long!!",
    }
)


# Non-production secret persistence.
#
# In a non-production environment a missing/placeholder SECRET_KEY or
# ENCRYPTION_KEY used to be regenerated on *every* boot. For ENCRYPTION_KEY that
# is silent data loss: every BYOK ``api_keys`` row encrypted under the previous
# process's key becomes undecryptable the moment the process restarts -- which
# includes a staging restart, not just a throwaway dev box. Generated values are
# now written to a gitignored file and reused, so the key is stable across
# restarts and shared by every worker on the host. An environment that supplies
# the keys explicitly is unaffected. Override the location with
# ``NEXUS_DEV_SECRETS_FILE`` (tests point it at a temp path).
_DEV_SECRETS_PATH = Path(
    os.environ.get("NEXUS_DEV_SECRETS_FILE") or (Path(__file__).resolve().parents[2] / ".dev_secrets.json")
)


def _load_dev_secrets() -> dict[str, str]:
    try:
        return cast("dict[str, str]", json.loads(_DEV_SECRETS_PATH.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    except Exception as exc:
        logger.warning("dev_secrets_file_unreadable error_type=%s", type(exc).__name__)
        return {}


def _store_dev_secret(name: str, value: str) -> None:
    data = _load_dev_secrets()
    data[name] = value
    try:
        _DEV_SECRETS_PATH.parent.mkdir(parents=True, exist_ok=True)
        _DEV_SECRETS_PATH.write_text(json.dumps(data), encoding="utf-8")
    except Exception as exc:
        logger.warning("dev_secret_not_persisted name=%s error_type=%s", name, type(exc).__name__)


def _stable_dev_secret(name: str, generator: Callable[[], str]) -> str:
    """Return a persisted non-production secret, creating it on first boot."""
    existing = _load_dev_secrets().get(name)
    if existing:
        return existing
    value = generator()
    _store_dev_secret(name, value)
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
        # Decoding off is what makes a plain CORS_ORIGINS value usable. With it
        # on (the default) pydantic-settings JSON-decodes every env var whose
        # field is a list BEFORE any validator runs, so the documented
        # "comma-separated allow-list" form dies inside the settings source with
        # `SettingsError: error parsing value for field "CORS_ORIGINS"` -- and
        # because that happens at `settings = Settings()` during import, the API
        # never starts. Measured on a Render deploy: the container exited on
        # boot and the platform reported only "deploy failed". With decoding
        # off, the raw string reaches `parse_cors` (mode="before"), which
        # accepts both `["https://a"]` and `https://a,https://b`. The only other
        # complex field here is TRUSTED_PROXY_IPS, which now has its own
        # before-validator for the same reason.
        enable_decoding=False,
    )

    # ── App Identity ───────────────────────────────────────────────────────────
    ENVIRONMENT: str = Field(default="development", description="development | staging | production")
    # The single source for the app's display name. A second APP_NAME field with
    # the identical default used to sit here as a bare "# alias"; nothing read
    # it, so the two could drift apart silently. Use PROJECT_NAME.
    PROJECT_NAME: str = Field(default="Nexus AI Assistant")

    # ── API Routing ────────────────────────────────────────────────────────────
    # One setting for the mount prefix. API_V1_STR was a duplicate of this with
    # the same default, used in exactly one place (a Location header). Changing
    # API_V1_PREFIX left that header pointing at the old prefix, so the two are
    # now merged — every caller reads API_V1_PREFIX.
    API_V1_PREFIX: str = Field(default="/api/v1")  # used in main.py include_router

    # ── Security ───────────────────────────────────────────────────────────────
    # No built-in defaults: secrets must come from the environment. In
    # non-production a random value is generated at boot; in production a
    # missing/placeholder value hard-fails startup (see _guard_prod_secrets).
    SECRET_KEY: str | None = Field(default=None, description="HMAC/JWT signing secret")
    JWT_SECRET_KEY: str | None = Field(default=None, description="Alias of SECRET_KEY")
    JWT_ALGORITHM: str = Field(default="HS256")
    ENCRYPTION_KEY: str | None = Field(default=None, description="AES-256 key material (≥32 bytes)")

    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=60)
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(default=30)
    # When a refresh token is presented twice *outside* the grace window below,
    # revoke the token's whole family for the remainder of the refresh-token
    # lifetime. Families are per sign-in, so a stolen web session no longer logs
    # the user out of their phone and laptop too. Set False to keep per-token
    # refusal only.
    REFRESH_REVOKE_ON_REUSE: bool = Field(default=True)

    # Grace window, in seconds, for a duplicate exchange of one refresh token.
    #
    # Two tabs whose access tokens expire together both present the same cookie.
    # The server cannot tell that apart from a replay, so without a window the
    # loser of that race was treated as a thief and every session was revoked --
    # users were logged out of everything by opening two tabs. Inside the window
    # the duplicate is answered with the tokens the first exchange already
    # issued, which leaks nothing (the caller already holds that exact token) and
    # costs an attacker who races the owner a brief window to do the same. 0
    # restores the strict behaviour.
    REFRESH_REUSE_GRACE_SECONDS: int = Field(default=10)

    # ── OAuth / OAuth (Authorization Code + PKCE) ────────────────────────────────
    # Two first-class providers: Google (OIDC; the userinfo `email_verified`
    # claim gates the login) and GitHub (OAuth2; a verified email — primary
    # preferred — is fetched from /user/emails, which GitHub's userinfo lacks).
    # Leave a provider's client id empty to disable it: /auth/oauth/{provider}
    # then 404s and the frontend hides that provider's button.
    GOOGLE_OAUTH_CLIENT_ID: str | None = Field(default=None, description="Google OAuth client id")
    GOOGLE_OAUTH_CLIENT_SECRET: str | None = Field(default=None, description="Google OAuth client secret")
    GOOGLE_OAUTH_REDIRECT_URI: str = Field(
        default="http://localhost:3000/api/auth/oauth/google/callback",
        description="Google redirect_uri — must match the authorized URI in Google Cloud Console",
    )
    GITHUB_OAUTH_CLIENT_ID: str | None = Field(default=None, description="GitHub OAuth client id")
    GITHUB_OAUTH_CLIENT_SECRET: str | None = Field(default=None, description="GitHub OAuth client secret")
    GITHUB_OAUTH_REDIRECT_URI: str = Field(
        default="http://localhost:3000/api/auth/oauth/github/callback",
        description="GitHub redirect_uri — must match the authorized URI in the GitHub OAuth App",
    )
    # Lifetime of the stored PKCE state codes (one-time use).
    OAUTH_STATE_TTL_SECONDS: int = Field(default=600, description="PKCE state/verifier lifetime")

    # ── CORS ───────────────────────────────────────────────────────────────────
    # Single source for the browser allow-list. A second ALLOWED_ORIGINS field
    # with identical defaults used to sit here; only CORS_ORIGINS was ever read,
    # so an operator who edited ALLOWED_ORIGINS saw no effect and had no warning.
    CORS_ORIGINS: list[str] = Field(default=["http://localhost:3000", "http://127.0.0.1:3000"])

    # ── Trusted proxies ────────────────────────────────────────────────────────
    # Comma-separated IPs/CIDRs of reverse proxies whose ``X-Forwarded-For`` is
    # trusted. A forwarded header is honoured only when the direct peer is in
    # this list; otherwise the header is ignored and the peer address is used.
    # An empty list means "trust no forwarded header" -- the safe default. A
    # wildcard here (or a deployment that forwards XFF without stripping it)
    # is what makes a client-chosen rate-limit key possible.
    TRUSTED_PROXY_IPS: list[str] = Field(default_factory=list)

    @field_validator("TRUSTED_PROXY_IPS", mode="before")
    @classmethod
    def parse_trusted_proxies(cls, v: str | list[str]) -> list[str]:
        """Accept a comma-separated list as well as a JSON array.

        Sibling of `parse_cors`: `enable_decoding=False` means the raw env
        string arrives here, so a value like `10.0.0.1,10.0.0.0/8` must be split
        rather than rejected as a non-list.
        """
        if isinstance(v, str):
            import json

            try:
                parsed = json.loads(v)
            except Exception:
                return [item.strip() for item in v.split(",") if item.strip()]
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed]
            return [v.strip()] if v.strip() else []
        return v

    # ── Database ───────────────────────────────────────────────────────────────
    DATABASE_URL: str = Field(default="postgresql+asyncpg://nexus:nexus@localhost:5432/nexus_dev")
    # Optional read-replica DSN. When set, read-only queries route to a separate
    # engine so read traffic does not contend with writes on the primary.
    # Left unset, reads fall back to DATABASE_URL (single-engine behaviour).
    DATABASE_READ_URL: str | None = None
    # Echo every SQL statement to the console. Off by default even in
    # development — on by default it floods the dev console with every
    # sqlalchemy query (pg_catalog table checks, etc.).
    DATABASE_ECHO: bool = Field(default=False)
    # DSN for LangGraph's Postgres checkpointer, if it must differ from
    # DATABASE_URL.
    #
    # Why it exists: the two consumers have incompatible connection-lifetime
    # needs.
    #
    #   * The SQLAlchemy engine uses NullPool — a fresh connection per request,
    #     discarded immediately. It cannot hold a stale socket.
    #   * The checkpointer (orchestrator/graph.py) uses a psycopg connection pool
    #     for concurrent checkpoint operations. It must not share SQLAlchemy's
    #     request-scoped lifecycle.
    #
    # On a transaction-mode pooler (Supabase's port 6543, i.e. pgbouncer) a
    # long-lived idle connection can be reaped by the pooler. Leave it unset and
    # graph.py derives a session-mode DSN from DATABASE_URL when possible.
    LANGGRAPH_CHECKPOINT_DSN: str | None = None
    # Max connections in the LangGraph checkpointer psycopg pool. Default 5 gives
    # concurrent checkpoint throughput without unbounded DB pressure.
    LANGGRAPH_CHECKPOINT_POOL_MAX_SIZE: int = Field(default=5, ge=1)
    SUPABASE_URL: str | None = None
    # Only the service-role (admin) key belongs on a server. Every Storage call
    # authenticates with it. SUPABASE_ANON_KEY is a publishable, client-side key
    # that was declared here and never read; leaving it in the server config
    # only invited someone to reach for it where it would not be appropriate.
    SUPABASE_SERVICE_ROLE_KEY: str | None = None

    # ── Redis ──────────────────────────────────────────────────────────────────
    # Cache, rate-limit counters and idempotency keys. Not a job queue: uploads
    # index inline, because a background consumer needs an always-on worker
    # process that the free deployment target does not offer.
    #
    # Production must use ``rediss://``. Redis holds session blacklist entries,
    # rate-limit state and cached prompts; plaintext ``redis://`` to a remote
    # host leaks all of it on the wire. Loopback is exempt (local dev/test).
    REDIS_URL: str = Field(default="redis://localhost:6379/0")
    # Per-process redis-py connection pool size. Default 20 preserves prior
    # behavior; increase cautiously based on instance count and Redis plan limits.
    REDIS_MAX_CONNECTIONS: int = Field(default=20, ge=1)

    # ── Qdrant ─────────────────────────────────────────────────────────────────
    QDRANT_URL: str = Field(default="http://localhost:6333")
    QDRANT_HOST: str = Field(default="localhost")
    QDRANT_PORT: int = Field(default=6333)
    QDRANT_API_KEY: str | None = None
    QDRANT_COLLECTION_NAME: str = Field(default="nexus_knowledge")
    # Quantization tier: "binary" (1-bit BQ with 32x RAM reduction + oversampling rescore)
    # or "int8" (Scalar quantization, 4x RAM reduction, default).
    QDRANT_QUANTIZATION: str = Field(default="int8", description="int8 | binary")

    # ── LLM Providers ──────────────────────────────────────────────────────────
    GROQ_API_KEY: str | None = None
    GEMINI_API_KEY: str | None = None
    OPENROUTER_API_KEY: str | None = None
    # Gateway selector. "hybrid" (default) runs the in-repo OpenAI-compatible
    # gateway first and falls back to the in-process LiteLLM Router only when it
    # raises, so one process uses both implementations. "custom" runs only the
    # in-repo gateway, and "litellm" runs only the Router. All three now share
    # the same policy surface: ordered fallbacks, weighted deployments,
    # per-deployment RPM/TPM budgets, and bounded retry/backoff.
    LLM_GATEWAY: Literal["litellm", "custom", "hybrid"] = Field(default="hybrid")
    # Opt-in bounded in-process cache for deterministic (temperature 0) calls on
    # the custom/hybrid gateway. Off by default: the Redis ResponseCache at the
    # API layer already caches chat answers for both gateways, and turning this on
    # would make repeated benchmark calls hit the cache instead of the provider.
    LLM_GATEWAY_CACHE_ENABLED: bool = Field(default=False)
    # Router-style policy for the custom gateway. Retries apply to transient
    # failures (429/5xx/timeouts) within one deployment before the fallback chain
    # moves on; 400/401/403/404 fail over immediately. Backoff doubles from the
    # base, adds jitter, and is capped so one provider cannot stall a run; a
    # provider's Retry-After wins up to the same cap.
    # Default 1 (was 2): a retry is worth one quick second chance, but with the
    # LiteLLM safety net in hybrid mode another attempt only delays the hand-off.
    # Hybrid constructs its custom primary with this override set to 0.
    CUSTOM_GATEWAY_MAX_RETRIES: int = Field(default=1, ge=0, le=10)
    CUSTOM_GATEWAY_RETRY_BASE_SECONDS: float = Field(default=0.2, gt=0.0)
    CUSTOM_GATEWAY_RETRY_MAX_SECONDS: float = Field(default=2.0, gt=0.0)
    CUSTOM_GATEWAY_RETRY_JITTER: float = Field(default=0.25, ge=0.0, le=1.0)
    # Opt-in hedging for the hybrid gateway. When the primary has not produced a
    # result after ``CUSTOM_GATEWAY_HEDGE_DELAY_SECONDS``, the LiteLLM fallback is
    # started in parallel and the first success wins; the loser is cancelled. This
    # caps tail latency at the cost of an extra provider call on slow requests, so
    # it is off by default. It does not help when the primary provider itself is
    # slow, because the fallback may share that provider; it helps when the
    # fallback can route to a different deployment or provider.
    CUSTOM_GATEWAY_HEDGE_ENABLED: bool = Field(default=False)
    CUSTOM_GATEWAY_HEDGE_DELAY_SECONDS: float = Field(default=0.8, gt=0.0)
    # Global per-minute budgets applied to deployments that do not declare their
    # own rpm/tpm in the Router model_list. 0 disables that dimension, which is
    # the default: an unconfigured limit must never throttle a free-tier deploy.
    CUSTOM_GATEWAY_DEFAULT_RPM: int = Field(default=0, ge=0)
    CUSTOM_GATEWAY_DEFAULT_TPM: int = Field(default=0, ge=0)
    # Declared for operators who set them expecting direct-provider routing.
    # Nothing in this codebase reads them: every model in the LiteLLM Router's
    # model_list is a Groq, Gemini or OpenRouter deployment, and a bare
    # OpenAI/Anthropic/Together model id would not resolve to any registered
    # model_group, so routing one in would fail rather than switch provider. Kept
    # as pass-through env for litellm itself, which reads them from the process
    # environment.
    OPENAI_API_KEY: str | None = None
    ANTHROPIC_API_KEY: str | None = None
    TOGETHER_API_KEY: str | None = None

    # Default model aliases used across the app.
    #
    # Both are logical model names, resolved to a Router model_group by
    # litellm_client.resolve_model_group — the provider prefix is stripped, so
    # "groq/qwen/qwen3.8-27b" and "qwen/qwen3.8-27b" both land in fast_chat.
    #
    # The defaults name the models each group actually runs (see
    # `_GROUP_TO_MODEL` in litellm_client). They used to point at
    # `llama-3.3-70b-versatile` / `llama-3.1-8b-instant`, which live in
    # `_LEGACY_MODEL_ALIASES` — "a model we used to deploy". Calls still resolved
    # to live groups, so nothing failed, but a fresh install had no signal about
    # the intended current model, and the pinning in the chat route stored a
    # retired slug on new conversations.
    #
    # FAST_MODEL backs the cheap calls (planner, Tree-of-Thought, the coder /
    # critic / researcher subagents, RAGAS judging). It was previously unused:
    # those six call sites each hardcoded the literal "llama-3.1-8b-instant", so
    # pointing FAST_MODEL at a different fast model changed nothing.
    DEFAULT_MODEL: str = Field(default="groq/openai/gpt-oss-120b")
    FAST_MODEL: str = Field(default="groq/qwen/qwen3.8-27b")
    COMPLEX_REASONING_MODEL: str = Field(
        default="groq/openai/gpt-oss-120b",
        description="Model used by the complex_reasoning router group",
    )
    FAST_CHAT_MODEL: str = Field(
        default="groq/qwen/qwen3.8-27b",
        description="Model used by the fast_chat router group",
    )

    # ── Embeddings ─────────────────────────────────────────────────────────────
    EMBEDDING_MODEL: str = Field(default="models/gemini-embedding-001")
    EMBEDDING_DIMENSION: int = Field(default=768)
    # Local FastEmbed model used as the offline embedding fallback in
    # services/rag/retrieval.py when GEMINI_API_KEY is unset. It must be a
    # fastembed-loaderable model (e.g. BAAI/bge-base-en-v1.5 = 768-dim, matching
    # EMBEDDING_DIMENSION) and is deliberately distinct from EMBEDDING_MODEL,
    # which names the Gemini endpoint id. This used to pass EMBEDDING_MODEL into
    # the fallback, so a Gemini id ("models/gemini-embedding-001") was handed
    # to fastembed, which can never load it — the fallback was broken on two
    # axes (module not installed AND wrong model name) and masked by the API key
    # being set. Guarded by test_rag_embedding_fallback.py.
    FASTEMBED_MODEL: str = Field(default="BAAI/bge-base-en-v1.5")

    # ── Where embeddings come from ─────────────────────────────────────────────
    # `auto` prefers the Gemini API when a key is configured and otherwise uses
    # the local model IF the host has room for it. `gemini` refuses to run
    # without a key rather than quietly loading 400 MB of ONNX. `fastembed`
    # pins the local model for an offline/self-hosted deployment.
    #
    # This exists because of a production incident: on a 512 MB instance the
    # first upload or RAG query loaded the local model, the kernel killed the
    # process, and every request in flight got a 502 for ~50s. The load was
    # implicit -- nothing in the code said "this may need half a gigabyte" --
    # so the only way to see it was an instance dying. Making the choice explicit
    # lets an embedder that cannot fit the host answer 503 and stay up.
    EMBEDDINGS_PROVIDER: Literal["auto", "gemini", "fastembed"] = "auto"
    # Free RAM required before the local model is loaded. Measured headroom for
    # an ONNX bge-base forward pass plus the API's own working set; below this
    # the load is refused instead of attempted.
    FASTEMBED_MIN_FREE_RAM_MB: int = Field(default=1024, ge=128)

    # ── Ingestion bounds ──────────────────────────────────────────────────────
    # A single upload must not be able to decide the process's memory footprint.
    # Text beyond INGEST_MAX_CHARS is truncated (and the file reports it), and
    # chunks beyond MAX_CHUNKS_PER_FILE are dropped with a warning: an unbounded
    # 4 MB document can chunk into tens of thousands of vectors, and the vectors
    # -- not the text -- are the large object.
    INGEST_MAX_CHARS: int = Field(default=2_000_000, ge=10_000)
    MAX_CHUNKS_PER_FILE: int = Field(default=800, ge=1)
    # FlashRank cross-encoder used to re-order retrieved chunks. Must be one of
    # the names FlashRank ships (ms-marco-TinyBERT-L-2-v2, ms-marco-MiniLM-L-12-v2,
    # ms-marco-MultiBERT-L-12) — NOT a HuggingFace cross-encoder path.
    #
    # This used to default to "cross-encoder/ms-marco-MiniLM-L-6-v2", a
    # HuggingFace repo id that FlashRank cannot load. Nothing read the setting,
    # so the mismatch never mattered and the bad value went unnoticed; the
    # reranker silently kept using its own hardcoded ms-marco-TinyBERT-L-2-v2.
    # Wiring it up as-is would have made every rerank fail to load and quietly
    # fall back to plain vector-score ordering. Validated in RerankingService.
    RERANKER_MODEL: str = Field(default="ms-marco-TinyBERT-L-2-v2")

    # ── External Services ──────────────────────────────────────────────────────
    E2B_API_KEY: str | None = None
    TAVILY_API_KEY: str | None = None
    FIRECRAWL_API_KEY: str | None = None
    MEM0_API_KEY: str | None = None
    MEMORY_EXTRACTION_MODEL: str = Field(default="groq/qwen/qwen3.8-27b")

    # ── Unified memory layer ───────────────────────────────────────────────────
    # Canonical memory rows are written synchronously; the outbox worker only
    # derives edges/audit projections. Keeping the layer enabled by default is
    # what makes episodic/procedural/working memory actually persistent.
    MEMORY_LAYER_ENABLED: bool = True
    MEMORY_OUTBOX_ENABLED: bool = True
    MEMORY_OUTBOX_POLL_SECONDS: int = Field(default=30, ge=1, le=3600)
    MEMORY_WORKING_TTL_MINUTES: int = Field(default=120, ge=1, le=10080)
    MEMORY_EPISODE_TTL_DAYS: int = Field(default=90, ge=1, le=3650)
    MEMORY_PROCEDURE_TTL_DAYS: int = Field(default=180, ge=1, le=3650)

    # ── Object Storage (Supabase Storage — uses SUPABASE_URL + SERVICE_ROLE_KEY) ─
    # Storage goes through the Supabase REST API (infrastructure/storage/
    # supabase_storage.py), which needs no boto2 credentials. The four
    # SUPABASE_S3_* fields that used to sit here were the boto3-era settings from
    # the old app/settings.py, read by nothing once the REST client landed.
    #
    # Two of them were duplicates of live settings, which is why they were worth
    # removing rather than keeping: SUPABASE_S3_BUCKET repeated STORAGE_BUCKET
    # and STORAGE_MAX_FILE_SIZE_MB repeated MAX_UPLOAD_SIZE_MB, both with
    # identical defaults. Editing either one did nothing.
    #
    # The upload ceiling is MAX_UPLOAD_SIZE_MB (enforced in api/v1/files.py).
    STORAGE_BUCKET: str = Field(default="nexus-knowledge", description="Supabase Storage bucket name")
    # Optional CDN / edge host in front of object storage. When set, signed
    # download URLs are rewritten to this host so asset bytes are served from
    # the edge rather than transiting the API origin. Left unset, downloads use
    # the Supabase storage host directly.
    ASSET_BASE_URL: str | None = None

    # ── Prompt templates ──────────────────────────────────────────────────────
    # Single source of truth, computed at import so the default works in any
    # checkout without duplication.
    PROMPT_DIR: str = Field(
        default="",
        description="Directory containing prompt template .txt files",
    )

    # ── Observability (LangSmith Free Tier) ────────────────────────────────────
    # Read from the process environment by the LangSmith SDK itself, not by this
    # codebase — core.config calls load_dotenv() at import, so the variables are
    # present in os.environ. Declared here so they are documented, defaulted and
    # type-checked alongside everything else; do not delete them from .env on the
    # grounds that nothing references these attributes.
    LANGSMITH_API_KEY: str | None = None
    # Which LangSmith *deployment* to talk to. LangSmith runs four of them
    # (GCP US / GCP EU / GCP APAC / AWS US), each with separate accounts, and a
    # key from one is unknown to the other three — every call 403s. Left unset,
    # the SDK silently defaults to the GCP-US host, which is why a perfectly
    # valid key can fail everywhere while `/info` (unauthenticated) still answers
    # 200. Set it to the API host for the region you signed up at:
    #   https://api.smith.langchain.com       (GCP US, the SDK default)
    #   https://eu.api.smith.langchain.com    (GCP EU)
    #   https://apac.api.smith.langchain.com  (GCP APAC)
    #   https://aws.api.smith.langchain.com   (AWS US)
    # Note the API host is not the UI host: aws.smith.langchain.com is a web
    # page and will not accept ingest. None here is the right default because
    # picking the wrong one is the silent failure, not an obvious error.
    LANGSMITH_ENDPOINT: str | None = None
    LANGSMITH_PROJECT: str = Field(default="nexus-ai-assistant")
    LANGSMITH_TRACING: bool = Field(default=False)
    # Verbosity for the whole app. None means "work it out from ENVIRONMENT":
    # INFO in production, DEBUG elsewhere. Set it to override that explicitly
    # (e.g. LOG_LEVEL=DEBUG on a production box to debug one incident).
    #
    # This used to default to the string "INFO" and was never read — logging
    # picked its level straight from settings.ENVIRONMENT — so setting it did
    # nothing. Resolution and validation live in core/logging.setup_logging.
    LOG_LEVEL: str | None = None

    # ── Rate Limiting ──────────────────────────────────────────────────────────
    # Default API budget per (scope, tenant), enforced in
    # infrastructure/resilience/rate_limit.py via a Redis Lua script.
    #
    # Two storage tiers share that script seam:
    #   * token bucket (O(1) hash) for API, tool and image budgets;
    #   * exact sliding-window log only for the small auth/OTP/reset windows.
    #
    # If Redis is unreachable the request path degrades to a bounded in-process
    # limiter, not to an open gate. Per-process fallback capacity is roughly the
    # configured budget, so N instances can admit ~N x that budget during an
    # outage. Fail-open events are counted as nexus_requests_total{operation=
    # "redis_fail_open"} and nexus_requests_total{operation="rate_limit_fallback"}.
    RATE_LIMIT_PER_MINUTE: int = Field(default=100)
    #
    # Hard ceiling for the exact sliding log. A log stores one member per
    # request up to its limit, so a large budget is an OOM/noisy-neighbour
    # hazard. Requests above this bound must use the token bucket, and the
    # limiter rejects a log-based call that exceeds it.
    RATE_LIMIT_LOG_MAX_ENTRIES: int = Field(default=10_000, ge=1, le=100_000)
    #
    # A companion cap on *spend* per streaming response used to sit here as
    # RATE_LIMIT_STREAM_COST. It was removed rather than wired: spend-based
    # limiting has never been implemented anywhere in this codebase — there is
    # no per-response cost accumulator, only the per-minute request counter
    # above — so it was a setting for a feature that did not exist.
    #
    # Reinstating it means a real feature, not a wire: a Redis float counter
    # keyed per tenant, incremented as usage is recorded and checked alongside
    # the request limit. It would also need its own window setting, since this
    # one was per-minute-denominated and cost is not. It is intentionally not
    # added back on a speculative basis, to keep the invariant that every
    # field in this class is actually read by the application.

    # ── PII Redaction ──────────────────────────────────────────────────────────
    # When True, a structlog processor scrubs emails, phone numbers, SSNs,
    # credit cards, IPs and bearer/secret tokens from every emitted log event
    # (industry-grade log hygiene — PII/secrets scrubbing).
    PII_REDACTION_ENABLED: bool = Field(default=False)
    PII_REDACTION_REPLACEMENT: str = Field(default="[REDACTED]")

    # ── Observability: New Relic via Layer-2 collector (OTLP) ───────────────
    # The app exports structured logs, metrics and traces over OTLP/HTTP to the
    # OpenTelemetry collector (docker-compose "otel-collector" service, or the
    # Render web service). The collector owns the NEW_RELIC_LICENSE_KEY and
    # forwards everything on — the app never holds vendor credentials, and its
    # public receiver requires basic auth (OTLP_AUTH_*). The app's /metrics
    # endpoint stays as a local debug view but is no longer scraped by the
    # collector: metrics travel over OTLP, so per-worker counts are aggregated
    # instead of undercounted. LangSmith remains the LLM/agent trace view; this
    # pipeline supplies the infra/ops trace view. Strict no-op when disabled,
    # when the endpoint is unset, or when the [observability] extras are not
    # installed.
    NEW_RELIC_ENABLED: bool = Field(default=False)
    NEW_RELIC_OTLP_ENDPOINT: str = Field(
        default="http://localhost:4318",
        description=(
            "Layer-2 collector OTLP/HTTP base URL (local collector default; "
            "set to the Render collector URL in production)"
        ),
    )
    NEW_RELIC_EXPORT_INTERVAL_SECONDS: int = Field(
        default=30, description="How often to flush the OTLP batch to the collector (seconds)"
    )
    # HTTP basic auth for the collector's OTLP receiver (which is a public
    # endpoint in the Render deployment). Empty means "send no Authorization
    # header" — correct when the collector runs unauthenticated. Set BOTH to
    # the same pair the collector uses (docker-compose env OTLP_AUTH_*). The
    # values are intentionally not defaulted to a literal here: a hardcoded
    # credential in Python trips bandit, and an empty default is honest — the
    # documented local flow copies them from .env.example.
    OTLP_AUTH_USER: str = Field(default="")
    OTLP_AUTH_PASSWORD: str = Field(default="")
    # Reported as the OTel `service.version` resource attribute on every signal,
    # so a metric or trace can be attributed to a release.
    SERVICE_VERSION: str = Field(default="dev")

    # ── Response Caching (semantic-cost redaction) ───────────────────────────
    # Exact-normalized-query response cache for the synchronous message path.
    # Keyed per user+model; stores the generated text + token/cost telemetry so
    # repeated identical questions skip the LLM round-trip. Fail-open.
    RESPONSE_CACHE_ENABLED: bool = Field(default=False)
    RESPONSE_CACHE_TTL_SECONDS: int = Field(default=3600)
    RESPONSE_CACHE_MIN_LENGTH: int = Field(default=8, description="Minimum query length eligible for caching")

    # Semantic variant of the response cache above: catches paraphrases the
    # exact-match key cannot ("what is the capital of France?" vs "France's
    # capital?"). It embeds each query, which is one extra embedding call per
    # request on the query path -- a real cost, so it is off by default and the
    # cost/benefit is measurable by flipping this flag. Requires
    # RESPONSE_CACHE_ENABLED (the master switch). Strictly fail-open: any
    # embedding or store error is a miss, never a failed request.
    RESPONSE_CACHE_SEMANTIC_ENABLED: bool = Field(default=False)
    RESPONSE_CACHE_SEMANTIC_THRESHOLD: float = Field(
        default=0.95,
        description="Cosine similarity a paraphrase must clear to reuse a cached "
        "answer. High on purpose: too low and a different question is answered "
        "with someone else's text.",
    )
    RESPONSE_CACHE_SEMANTIC_MAX_ENTRIES: int = Field(
        default=50,
        description="Recent queries kept per (user, model, prompt_variant) bucket. "
        "Comparison is a bounded linear scan because plain Redis has no vector "
        "index; this caps the per-request cost.",
    )
    RESPONSE_CACHE_SEMANTIC_EMBED_TIMEOUT_SECONDS: float = Field(default=3.0)

    # ── Experiments / Canary-Shadow (safe release) ───────────────────────────
    # Deterministic user-bucket assignment for shadow/gradual prompt release.
    # EXPERIMENTS_CONFIG_PATH may point at a YAML file describing experiments
    # and variant weights; when unset, experiments resolve to their default
    # variant (zero behavioral change).
    EXPERIMENTS_CONFIG_PATH: str | None = Field(default=None)
    EXPERIMENTS_DEFAULT_BUCKETS: int = Field(default=100)

    # ── RAG ────────────────────────────────────────────────────────────────────
    RAG_TOP_K: int = Field(default=20)
    RAG_RERANK_TOP_N: int = Field(default=5)

    # Minimum cross-encoder relevance for a chunk to be allowed into the
    # synthesis context. Retrieval has a similarity floor, but reranking
    # replaces the score with a FlashRank relevance in [0, 1], and until this
    # existed nothing filtered that number: a top_n of 5 always returned 5
    # chunks, so an unrelated passage (measured at 0.00002) was attached to the
    # answer as a "grounding source" and shown to the user as 0% relevance.
    #
    # 0.05 is deliberately low. FlashRank's ms-marco scores run 0.5+ for a real
    # match and near 0 for an unrelated one, and the cost of the two mistakes is
    # asymmetric: dropping good evidence makes the model disclaim knowledge it
    # has, while keeping one weak chunk only wastes context. Set to 0 to
    # restore the old keep-everything behaviour.
    RAG_MIN_RERANK_SCORE: float = Field(default=0.05)

    # HyDE (Hypothetical Document Embeddings). "llm" asks the model to imagine
    # the answer and searches THAT, which is the whole point: a real answer
    # contains the vocabulary a question does not ("how do I stop the model
    # looping" -> "add a per-run step ceiling and a token budget"). The previous
    # implementation emitted a fixed template, "An overview of <query>,
    # including definition, key concepts, ...", which embeds close to the query
    # itself and re-retrieves what variant #1 already found.
    #
    # "template" keeps that old behaviour with no model call, and "off" skips
    # HyDE entirely. Both exist so the cost/benefit is measurable by flipping
    # one variable, which is the only honest way to decide whether the extra
    # model call earns its place.
    RAG_HYDE_MODE: str = Field(default="llm", description="HyDE: 'llm', 'template', or 'off'")
    RAG_HYDE_MODEL: str = Field(
        default="fast_chat",
        description="Model group for HyDE generation. Cheap on purpose: one short "
        "hypothetical per abstract query, on the query path.",
    )
    RAG_HYDE_MAX_TOKENS: int = Field(default=220)
    RAG_HYDE_TIMEOUT_SECONDS: float = Field(
        default=6.0,
        description="Hard ceiling on the HyDE call. Retrieval must not wait on "
        "generation, so this fails to the template rather than to an error.",
    )

    # Batch size for Gemini embedContent/batchEmbedContents calls. The Gemini API
    # accepts up to 100 texts per batch; this ceiling keeps each request bounded
    # while allowing an operator to lower it for tighter per-call cost control.
    RAG_EMBEDDING_BATCH_SIZE: int = Field(
        default=100,
        ge=1,
        le=100,
        description="Max texts per embedding batch (Gemini API hard limit is 100)",
    )

    # Query decomposition (multi-hop retrieval). Multi-query rewriting produces
    # lexical *variants* of one question; decomposition is the other half -- one
    # question that is really two ("compare X and Y", "what is X and how does it
    # relate to Y") is split into its sub-questions so each is searched on its
    # own terms. Heuristic and LLM-free on purpose: a per-query model call is
    # real cost on free tiers, and clause splitting catches the common cases.
    # Only fires on clear multi-hop signals, so single questions are unchanged.
    RAG_DECOMPOSITION_ENABLED: bool = Field(default=True)
    RAG_DECOMPOSITION_MAX_SUBQUERIES: int = Field(
        default=3,
        description="Cap on parts a query is split into. Each sub-query is a "
        "separate retrieval, so this bounds the extra search cost.",
    )
    RAG_DECOMPOSITION_MIN_CHARS: int = Field(
        default=40,
        description="Queries shorter than this are never multi-hop.",
    )

    # ── Typed decisions (services/confidence/decision.py) ─────────────────────────────────
    # A decision reads the model's real per-token scores over a closed set of
    # answers. It must never ask a chat model how sure it is: that returns a
    # number the model invented, and it is indistinguishable from a measured
    # one. Where a provider cannot supply logprobs the decision layer returns
    # None -- a heuristic that may not be promoted into a probability.
    DECISION_MODEL: str = Field(
        default="fast_chat",
        description="Cheap model group for decisions. One word out, so latency and cost both stay negligible.",
    )
    DECISION_MAX_TOKENS: int = Field(
        default=8,
        description="Enough for one label and slack. The distribution is read at "
        "the first token, so anything beyond that is charged and never read.",
    )
    DECISION_TIMEOUT_SECONDS: float = Field(default=6.0)
    DECISION_TOP_LOGPROBS: int = Field(
        default=20,
        description="Alternatives requested per token. Providers cap this and drop "
        "the request if it is out of range; 20 is the widest commonly accepted.",
    )

    # ── Answer coverage (the one retrieval check similarity cannot make) ───────
    # Every retrieval stage in this app measures *similarity*, so a passage
    # about the wrong version of the right thing scores well and gets cited.
    # This grades whether a passage actually *answers* the question.
    # OFF by default, and that is a cost decision, not a correctness one: it
    # adds one cheap model call per graded chunk on the query path, and whether
    # that buys more than it costs is measurable only against real queries. Set
    # this to true to find out.
    RAG_ANSWER_COVERAGE_ENABLED: bool = Field(default=False)
    RAG_ANSWER_COVERAGE_TOP_N: int = Field(
        default=5,
        description="Only the best reranked chunks are graded. Grading all 20 "
        "candidates would cost four times as much to change the same answer.",
    )
    RAG_ANSWER_COVERAGE_DROP_BELOW: float = Field(
        default=0.6,
        description="A graded chunk whose measured probability for 'answers' is "
        "below this is dropped before it can be cited. Only applies when a real "
        "distribution was read; a rule-based decision never drops anything.",
    )
    RAG_ANSWER_COVERAGE_CHARS: int = Field(
        default=1200,
        description="Passage characters sent for grading. A decision needs the "
        "claim being judged, not the whole parent chunk.",
    )
    CHUNK_SIZE: int = Field(default=512)
    CHUNK_OVERLAP: int = Field(default=64)
    PARENT_CHUNK_SIZE: int = Field(default=512, description="Parent chunk target tokens")
    CHILD_CHUNK_SIZE: int = Field(default=128, description="Child chunk target tokens")
    CHILD_CHUNK_OVERLAP: int = Field(default=32, description="Child chunk overlap tokens")
    # 4 MB, not 50. The browser never reaches the backend directly: an upload
    # crosses the Next BFF, and on Vercel a function request body is capped at
    # ~4.5 MB. A larger ceiling here would be a limit the platform rejects first,
    # with an opaque error. Raise it only where the body is not proxied through
    # a function-size-capped host (and mirror it in frontend/src/lib/upload-limits.ts).
    MAX_UPLOAD_SIZE_MB: int = Field(default=4)
    # Audio upload ceiling for /audio/transcribe. This was read as
    # `getattr(settings, "MAX_AUDIO_MB", 25)` -- a setting that did not exist, so
    # the default was the only value it ever took and a config override silently
    # did nothing (audit finding #8). It is a real field now.
    MAX_AUDIO_MB: int = Field(default=25)

    # ── Static Corpus / "CAG-lite" (opt-in, off by default) ────────────────────
    # A fixed shared knowledge base injected as a stable prefix so that a
    # provider's automatic prefix caching can hit between turns. It does *not*
    # avoid retrieval, and on free tiers it does not use explicit context
    # caching (Anthropic-style) unless the provider already does. It is useful
    # only if STATIC_CORPUS_PATH points to a real static corpus; when disabled
    # or missing it is inert. Fail-open and never raises at runtime.
    STATIC_CORPUS_ENABLED: bool = Field(default=False)
    STATIC_CORPUS_PATH: str = Field(
        default="",
        description="File or directory (.md/.txt). If a directory, files are "
        "read in deterministic order and concatenated.",
    )
    STATIC_CORPUS_MAX_CHARS: int = Field(default=20000)

    # ── Build / prompt identity (log attribution) ─────────────────────────────
    # Bound into every request's log context (core/logging.bind_request_context)
    # so a log line can be traced to the agent graph revision and the prompt set
    # that produced it. Without these, prompt-regression CI failures and
    # production incidents cannot be attributed to a specific prompt revision.
    AGENT_VERSION: str = Field(
        default="1.0.0",
        description="Version of the agent graph (nodes/routing). Bump on behavioural graph changes.",
    )
    PROMPT_SET_VERSION: str = Field(
        default="2026-10-13",
        description="Version of the prompt_templates/*.txt set. Bump whenever any template file changes.",
    )

    # ── Self-Refinement (Critic Subagent) ─────────────────────────────────────
    CRITIC_MAX_REVISIONS: int = Field(
        default=2, description="Max revision passes of the critic subagent before a draft is accepted as-is"
    )

    # ── Research depth (D1) ───────────────────────────────────────────────────
    # The researcher used to be exactly one search plus one synthesis call, so
    # it could not notice that its own evidence was inadequate. These bound
    # breadth, parallelism and the one extra round reflection may buy. Every
    # knob is a ceiling, not a target: the common case must not pay for them.
    RESEARCH_MAX_SUBQUERIES: int = Field(
        default=3,
        description="Breadth: max sub-queries a topic is decomposed into. 1 disables decomposition",
    )
    RESEARCH_MAX_SCRAPES: int = Field(
        default=4,
        description="Total scrapes across all sub-queries, not per sub-query",
    )
    RESEARCH_SCRAPE_CONCURRENCY: int = Field(
        default=3,
        description="Concurrent scrapes. Higher is faster but loads the provider harder",
    )
    RESEARCH_MAX_REFLECTIONS: int = Field(
        default=1,
        description="Max gap-filling rounds after the researcher inspects its own evidence. 0 disables",
    )
    #: Below this many characters of gathered evidence, the researcher assumes
    #: it found nothing useful and reflects rather than synthesizing a hollow
    #: answer. Above it, reflection usually only adds cost.
    RESEARCH_EVIDENCE_FLOOR_CHARS: int = Field(
        default=1200,
        description="Chars of evidence below which the researcher treats its own harvest as inadequate",
    )
    #: Token ceiling for the final synthesis. The old 800-token cap truncated
    #: multi-source findings mid-sentence, which reads as a bug to the user.
    RESEARCH_SYNTHESIS_MAX_TOKENS: int = Field(
        default=1400,
        description="Max tokens for the researcher's final synthesis",
    )
    #: Hard ceiling on LLM calls per researcher turn, including reflection.
    #: The decomposition round is only taken when at least this many calls
    #: remain, so the cap can never be spent into an over-budget call.
    RESEARCH_MAX_MODEL_CALLS: int = Field(
        default=4,
        description="Hard ceiling on LLM calls per researcher turn (decompose + reflect + synthesize)",
    )

    # ── Agent-loop spend ceiling (D2) ─────────────────────────────────────────
    # No reference implementation bounds a research agent's spend. Without a
    # ceiling the graph's own bounds compose into an unbounded product: N
    # tool calls x M CRAG revisions x K critic revisions x R research rounds.
    AGENT_LOOP_MAX_STEPS: int = Field(
        default=8,
        description="Hard ceiling on graph iterations before the synthesizer force-accepts",
    )
    AGENT_LOOP_TOKEN_BUDGET: int = Field(
        default=60000,
        description="Cumulative token ceiling for one graph run; the cheapest way to stop is to refuse to start the next step",
    )

    # ── Durable run log ─────────────────────────────────────────────────────
    # A run's frames go to connected clients the instant they are produced, and
    # to the database in batches. The two are separated because a per-frame
    # insert is one round-trip per token delta, which against a hosted pooler
    # costs more than the model call that produced the token.
    #
    # The trade-off these two settings expose: the durable copy trails live
    # streaming by at most RUN_EVENT_FLUSH_INTERVAL_SECONDS. Lower it and the
    # trail shrinks but the insert rate rises; raise it and the write cost drops
    # but a client that reconnects has more to replay. Nothing is lost either
    # way -- a reader replays from the log, and the terminal `done` frame carries
    # the full reply -- so this is latency against database load, not durability.
    RUN_EVENT_FLUSH_INTERVAL_SECONDS: float = Field(
        default=0.25,
        ge=0.0,
        description="Max seconds a run-event frame may sit unflushed before the batch is committed",
    )
    RUN_EVENT_BATCH_SIZE: int = Field(
        default=64,
        ge=1,
        description="Frame count that forces a flush regardless of the interval",
    )

    # Liveness for a run whose executor process died. The executor refreshes
    # ``agent_runs.updated_at`` on a heartbeat and on every flush; the reaper
    # fails rows whose heartbeat is older than the window. The window must be a
    # multiple of the interval -- a run parked in a long model call writes no
    # frames, so the interval is what keeps it from being mistaken for dead.
    RUN_HEARTBEAT_INTERVAL_SECONDS: float = Field(
        default=15.0,
        ge=1.0,
        description="Seconds between executor heartbeats while a run is in flight",
    )
    RUN_STALE_AFTER_SECONDS: float = Field(
        default=120.0,
        ge=10.0,
        description="Mark a running run failed when its heartbeat is older than this",
    )
    RUN_REAPER_INTERVAL_SECONDS: float = Field(
        default=60.0,
        ge=5.0,
        description="Seconds between sweeps for stale running runs",
    )

    # How often the erasure reconciliation sweep retries cross-store purges
    # (Qdrant / object storage / Mem0) that the post-commit attempt did not
    # finish. Pending rows back off to an hourly ceiling on repeated failure.
    ERASURE_RECONCILE_INTERVAL_SECONDS: float = Field(
        default=60.0,
        ge=5.0,
        description="Seconds between cross-store erasure reconciliation sweeps",
    )

    # ── Artifact generation (D3) ─────────────────────────────────────────────
    # When a finished turn is a durable document, save it as a versioned
    # artifact so the canvas and SavedArtifacts list have something to show.
    # Costs at most one small classifier call, and only on turns where the two
    # free signals are both silent -- the body is never regenerated, because
    # the synthesizer already paid for that text.
    ARTIFACT_GENERATION_ENABLED: bool = Field(
        default=True,
        description=(
            "Master switch for saving document-shaped answers as artifacts. "
            "Set False to make the feature record-only (the decision is still "
            "computed and logged, nothing is written)."
        ),
    )
    ARTIFACT_MIN_DOCUMENT_CHARS: int = Field(
        default=1200,
        description=(
            "Minimum answer length before the structural document signal can "
            "fire. Length alone never decides it -- document headings must be "
            "present too, or a long chat reply would become a file."
        ),
    )
    ARTIFACT_MIN_CODE_CHARS: int = Field(
        default=400,
        description=(
            "Separate, lower floor for the code-block signal. A code file is "
            "worth keeping well before it reaches prose length, so holding it "
            "to the document floor would lose the clearest case in the feature."
        ),
    )
    ARTIFACT_MIN_CODE_SHARE: float = Field(
        default=0.25,
        description=(
            "What fraction of an answer must be fenced code before it counts as "
            "a code artifact rather than an explanation that quotes code. This "
            "is the main false-positive guard in the feature: without it, 'use "
            "`%` to test evenness: ```x % 2 == 0```' becomes a source file. "
            "Raise it to be stricter about what counts as a file."
        ),
    )
    ARTIFACT_MIN_CLASSIFIER_CHARS: int = Field(
        default=200,
        description=(
            "Below this answer length the LLM tie-breaker never runs. A "
            "two-line answer is not a document under any reading, so asking "
            "about it is pure spend."
        ),
    )
    ARTIFACT_ALLOW_CLASSIFIER: bool = Field(
        default=True,
        description=(
            "Allow the one small typed LLM call that breaks the tie when the "
            "two free signals are silent. Turning this off leaves the free "
            "signals deciding alone, which is how the thresholds above were "
            "tuned -- keep it off if LLM spend matters more than recall."
        ),
    )

    # ── Candidate feature sweep (CRAG / confidence / bandit / optimizer) ──────
    # Knobs for the industry-aligned features landed in the "8 candidates"
    # milestone. Each is fail-open: wrong tuning degrades gracefully, never
    # crashes the hot path.
    CRAG_MAX_REVISIONS: int = Field(
        default=1,
        description="CRAG corrective retrieval: max refined local re-queries before falling back to web search",
    )
    CONFIDENCE_THRESHOLD: float = Field(
        default=0.6,
        description="Calibrated confidence gate: composite confidence below this marks a response low-confidence",
    )
    CONFIDENCE_ACTION_ENABLED: bool = Field(
        default=True,
        description=(
            "Act on the confidence gate's verdict. When False the gate is "
            "record-only (its previous behaviour: computed, logged, returned, "
            "and nothing branched on it)"
        ),
    )
    CONFIDENCE_HEDGE_MODE: str = Field(
        default="annotate",
        description=(
            "What to do when the gate says 'hedge': 'annotate' prefixes an "
            "explicit uncertainty note, 'abstain' replaces the answer with a "
            "refusal, 'none' records only"
        ),
    )
    EVIDENCE_ACTION_ENABLED: bool = Field(
        default=True,
        description=(
            "Act on the evidence gate's verdict. When False the gate is "
            "record-only (computed, logged and shown as a badge, but the "
            "answer is delivered as-is)"
        ),
    )
    BANDIT_EPSILON: float = Field(
        default=0.1,
        description="ε-greedy exploration rate for bandit-selected experiment variants",
    )
    BANDIT_REWARD_WINDOW: int = Field(
        default=200,
        description="Most-recent reward rows considered when recomputing empirical arm means",
    )
    OPTIMIZATION_DEFAULT_CANDIDATES: int = Field(
        default=3,
        description="Default candidate rewrites proposed per prompt-optimization run",
    )

    # ── HITL Approvals ────────────────────────────────────────────────────────
    HITL_APPROVAL_TIMEOUT_SECONDS: int = Field(
        default=900, description="How long a parked HITL approval stays valid before auto-expiring"
    )

    # ── Two-Factor Authentication (TOTP, RFC 6238) ────────────────────────────
    TOTP_ISSUER: str = Field(default="Nexus AI Assistant")
    TOTP_VALID_WINDOW: int = Field(default=1, description="±1 step tolerance for clock drift")
    TOTP_PREAUTH_MINUTES: int = Field(default=5, description="Lifetime of the 2FA challenge (preauth) token")

    # ── Email verification / password reset ───────────────────────────────────
    EMAIL_VERIFICATION_REQUIRED: bool = Field(
        default=False,
        description="When True, new users cannot authenticate until email is verified (off preserves the current free-tier flow)",
    )
    FIRST_USER_IS_ADMIN: bool = Field(
        default=True,
        description=(
            "Promote the first account ever registered on an empty users table to "
            "role=admin. Without it nothing in the app can create an admin, so the "
            "admin console is unreachable on every fresh deployment. It only fires "
            "when no user exists, so it can never escalate an existing account."
        ),
    )
    EMAIL_VERIFY_TOKEN_MINUTES: int = Field(default=1440, description="24h default for verification links")
    PASSWORD_RESET_TOKEN_MINUTES: int = Field(default=30)
    APP_PUBLIC_URL: str = Field(default="http://localhost:3000", description="Public origin used to build magic links")
    # Dev-only escape hatch. When True, auth endpoints attach the raw magic
    # link (which contains a reset/verify token) to their HTTP response so a
    # local UI can follow it without a mail provider. It must be OFF anywhere
    # a request can come from someone other than the account owner: the token
    # is a full credential for that account. Default-off is the security
    # boundary -- without it, POST /auth/forgot-password hands any caller the
    # reset link for any address (unauthenticated account takeover).
    EMAIL_DEV_LINK_ENABLED: bool = Field(
        default=False, description="DEV ONLY: include raw reset/verify links in HTTP responses (default off)"
    )

    # ── Outbound webhooks ─────────────────────────────────────────────────────
    WEBHOOK_MAX_ATTEMPTS: int = Field(default=3, description="Delivery attempts before a webhook delivery is terminal")

    # ── Read-only conversation shares ─────────────────────────────────────────
    SHARE_DEFAULT_TTL_SECONDS: int | None = Field(
        default=None, description="Optional global expiry for new share links (None = no expiry)"
    )

    # ── Text-to-speech (TTS) ──────────────────────────────────────────────────
    # Key-less Microsoft Edge neural voices (edge-tts) — free, no API key,
    # no billing. TTS_VOICE is an edge-tts voice id (e.g. en-US-AriaNeural).
    # /audio/speech always works; no provider key is ever required.
    # Validated on every synthesis call by litellm_client.tts_media_type(),
    # which rejects anything outside these sets instead of ignoring it.
    TTS_MODEL: str = Field(default="edge-tts")
    TTS_VOICE: str = Field(default="en-US-AriaNeural")
    TTS_FORMAT: str = Field(default="mp3")

    # ── Image generation (free, key-less) ─────────────────────────────────────
    # Pollinations.ai renders an image from a URL with no key and no billing --
    # the only genuinely free image generator in this deployment (Gemini's image
    # models are ``limit: 0`` on the free tier). The master switch makes the
    # feature disable-able without a redeploy stopping the rest of the API.
    IMAGE_GENERATION_ENABLED: bool = Field(
        default=True,
        description="Master switch for the free image-generation endpoint (Pollinations, key-less)",
    )
    IMAGE_DEFAULT_WIDTH: int = Field(default=1024)
    IMAGE_DEFAULT_HEIGHT: int = Field(default=1024)
    IMAGE_MAX_PROMPT_CHARS: int = Field(default=1000)
    IMAGE_REQUEST_TIMEOUT_SECONDS: float = Field(default=60.0)

    # ── Speech-to-text (STT) ──────────────────────────────────────────────────
    # Groq Whisper is the primary (free tier, fast). It is a single point of
    # failure: litellm's `atranscription` has no router fallback (its provider
    # branches are openai/azure/nvidia_riva/soniox/bedrock, and Groq is reached
    # as the openai-compatible one), so a network egress denial -- a 403 under
    # some VPNs, the exact symptom recorded for the chat providers -- takes STT
    # down entirely while chat survives on its fallback chain. When the primary
    # fails we retry on Gemini, which transcribes audio through the multimodal
    # chat path (the browser records `audio/webm`, which Gemini accepts) and is
    # free and reachable over 443. Set STT_FALLBACK_ENABLED=false to disable.
    STT_PRIMARY_MODEL: str = Field(default="groq/whisper-large-v3")
    STT_PRIMARY_TIMEOUT_SECONDS: float = Field(default=30.0)
    STT_FALLBACK_ENABLED: bool = Field(default=True)
    STT_FALLBACK_MODEL: str = Field(default="gemini/gemini-3.5-flash-lite")
    STT_FALLBACK_TIMEOUT_SECONDS: float = Field(default=60.0)
    # edge-tts opens a websocket to Microsoft; a hung connection can occupy a
    # worker indefinitely on a free-tier instance. Bound every TTS call.
    TTS_TIMEOUT_SECONDS: float = Field(default=30.0)
    TTS_MAX_CONCURRENT: int = Field(default=4)

    # ── Visual PDF fallback ───────────────────────────────────────────────────
    # A scanned or image-only PDF has no text layer, so `extract_text` returns
    # nothing and the whole file is rejected as "empty content" -- even though
    # it is a perfectly readable document that only a human eye (or a vision
    # model) can read. When the text layer yields less than
    # PDF_VISION_MIN_TEXT_CHARS we render the pages with PyMuPDF (already a
    # declared dependency) and transcribe them with the vision model, reusing
    # the multimodal path the STT fallback and image analysis already use. No
    # new dependency, no new provider key. Set PDF_VISION_ENABLED=false to make
    # ingestion text-layer-only again.
    PDF_VISION_ENABLED: bool = Field(
        default=True,
        description="Fall back to rendering + vision transcription when a PDF's text layer is too thin",
    )
    PDF_VISION_MIN_TEXT_CHARS: int = Field(
        default=200,
        description="A PDF text layer below this many characters triggers the vision fallback",
    )
    PDF_VISION_MAX_PAGES: int = Field(
        default=20,
        description="Hard ceiling on pages rendered for one PDF (cost/resource bound)",
    )
    PDF_VISION_DPI: int = Field(
        default=120,
        description="Render resolution for vision OCR; higher is more accurate and much larger",
    )
    PDF_VISION_MODEL: str = Field(
        default="vision_analysis",
        description="Model group used to read the rendered pages",
    )
    PDF_VISION_MAX_TOKENS: int = Field(default=2048)
    PDF_VISION_TIMEOUT_SECONDS: float = Field(default=90.0)

    # ── Email (Gmail API over HTTPS) ───────────────────────────────────────────
    # Render Free blocks outbound SMTP ports, so mail is sent through Gmail's
    # HTTPS API. The Google OAuth client above is reused; GMAIL_REFRESH_TOKEN is
    # a separate one-time grant scoped to
    # https://www.googleapis.com/auth/gmail.send (never the sign-in token).
    # EMAIL_FROM must be the authenticated mailbox or a verified Gmail alias.
    # Source: https://developers.google.com/workspace/gmail/api/guides/sending
    GMAIL_REFRESH_TOKEN: str | None = Field(
        default=None, description="Admin Gmail refresh token granted the gmail.send scope"
    )
    GMAIL_TOKEN_URL: str = Field(default="https://oauth2.googleapis.com/token")
    GMAIL_API_URL: str = Field(default="https://gmail.googleapis.com/gmail/v1/users/me/messages/send")
    # Accepted alias for deployments that follow the other Nexus projects'
    # GMAIL_FROM naming. EMAIL_FROM remains the default so existing configs work.
    GMAIL_FROM: str | None = Field(default=None)
    EMAIL_FROM: str = Field(default="noreply@nexus-assistant.ai")
    EMAIL_FROM_NAME: str = Field(default="Nexus AI Assistant")

    # ── MCP ────────────────────────────────────────────────────────────────────
    MCP_SERVER_NAME: str = Field(default="nexus-mcp")
    MCP_SERVER_VERSION: str = Field(default="1.0.0")
    # Shared secret accepted by the MCP endpoint (x-nexus-mcp-key header). When
    # set, both a valid Bearer JWT and this static key are accepted.
    MCP_API_KEY: str | None = Field(default=None)
    # When True (default) the /mcp endpoint rejects requests without valid auth.
    # Set to False only for unauthenticated local tooling; do NOT disable in prod.
    MCP_AUTH_ENABLED: bool = Field(default=True)

    # ── Observability / metrics ─────────────────────────────────────────────────
    # Bearer token guarding the Prometheus /metrics scrape endpoint. When set,
    # scrapers must send `Authorization: Bearer <METRICS_TOKEN>`. When unset the
    # endpoint is open (local/dev scraping) — always set it in production.
    METRICS_TOKEN: str | None = Field(default=None)

    # ── Dependency health probe ────────────────────────────────────────────────
    # /health/dependencies is cached so a monitor cannot turn into a probe storm
    # against Qdrant or Supabase Storage. Every network check is bounded by the
    # timeout and the whole snapshot is reused for the TTL window.
    HEALTH_DEPENDENCIES_CACHE_TTL_SECONDS: float = Field(default=30.0, gt=0)
    # Production `SELECT 1` measured ~3.1 s while /health/ready still reported
    # the database available; 2 s produced a permanent false degradation.
    HEALTH_DEPENDENCIES_TIMEOUT_SECONDS: float = Field(default=5.0, gt=0)
    # One bounded startup probe per telemetry backend, run in the background.
    STARTUP_TELEMETRY_TIMEOUT_SECONDS: float = Field(default=5.0, gt=0)

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors(cls, v: str | list[str]) -> list[str]:
        if isinstance(v, str):
            import json

            try:
                return cast("list[str]", json.loads(v))
            except Exception:
                return [origin.strip() for origin in v.split(",")]
        return v

    @model_validator(mode="after")
    def _resolve_secrets(self) -> "Settings":
        """
        Secret hygiene:
        * JWT_SECRET_KEY falls back to SECRET_KEY (single canonical signing key).
        * Missing secrets — or ones still carrying published example text — get a
          random value in non-production, so dev stays single-process-functional
          without a checked-in secret and never runs on a key from the repo.
        * In production a missing key, or any value published in
          ``.env.example``, aborts startup instead of shipping with a
          guessable key.
        """
        self.JWT_SECRET_KEY = self.JWT_SECRET_KEY or self.SECRET_KEY

        if self.ENVIRONMENT == "production":
            missing = [
                name
                for name in ("SECRET_KEY", "ENCRYPTION_KEY", "JWT_SECRET_KEY")
                if not getattr(self, name) or getattr(self, name) in PUBLISHED_EXAMPLE_SECRETS
            ]
            if missing:
                raise ValueError(
                    "Refusing to start in production with missing/insecure secrets: "
                    f"{', '.join(missing)}. Set them explicitly in the environment "
                    "(generate fresh random values — do not reuse the .env.example text)."
                )
            # EMAIL_DEV_LINK_ENABLED leaks raw reset/verify tokens over HTTP —
            # it must be off in production. Treat it as a boolean, not a secret.
            if self.EMAIL_DEV_LINK_ENABLED:
                raise ValueError(
                    "Refusing to start in production with EMAIL_DEV_LINK_ENABLED=true: "
                    "that returns raw password-reset / verification tokens over HTTP "
                    "and allows account takeover. Set it to false."
                )
            # Redis carries token blacklist entries, rate-limit state and cached
            # prompts. A remote plaintext connection exposes all of it. Loopback
            # and unix-socket DSNs stay allowed (local dev / sidecar).
            from urllib.parse import urlparse

            redis_url = urlparse(self.REDIS_URL)
            if redis_url.scheme == "redis" and redis_url.hostname not in {
                None,
                "localhost",
                "127.0.0.1",
                "::1",
            }:
                raise ValueError(
                    "REDIS_URL must use rediss:// in production for a non-loopback host; "
                    "plaintext Redis exposes tokens and rate-limit state on the wire."
                )
        else:
            if not self.SECRET_KEY or self.SECRET_KEY in PUBLISHED_EXAMPLE_SECRETS:
                self.SECRET_KEY = _stable_dev_secret("SECRET_KEY", lambda: secrets.token_urlsafe(48))
                logger.info("using_stable_development_secret_key")
            if not self.JWT_SECRET_KEY or self.JWT_SECRET_KEY in PUBLISHED_EXAMPLE_SECRETS:
                self.JWT_SECRET_KEY = _stable_dev_secret("JWT_SECRET_KEY", lambda: secrets.token_urlsafe(48))
                logger.info("using_stable_development_jwt_secret_key")
            if not self.ENCRYPTION_KEY or self.ENCRYPTION_KEY in PUBLISHED_EXAMPLE_SECRETS:
                self.ENCRYPTION_KEY = _stable_dev_secret(
                    "ENCRYPTION_KEY",
                    lambda: secrets.token_hex(32),  # 64 hex chars → 32 bytes
                )
                logger.info("using_stable_development_encryption_key")

        if not self.PROMPT_DIR:
            self.PROMPT_DIR = str(Path(__file__).resolve().parent.parent / "prompt_templates")
        return self


settings = Settings()
