"""Benchmark the in-process LiteLLM gateway against the custom gateway PoC.

This script makes REAL provider calls. It refuses to run unless `--live` is
passed and the provider keys resolve from backend/.env (or the process env).
It never prints keys.

Usage (from the repo root):
    uv run --project backend python scripts/bench_llm_gateway.py --live --calls 5

Outputs a small table with p50/p95 latency, success/error counts, resolved
model, token usage, and cost fields for each gateway.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

# Make `backend.*` importable when running this file directly by path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from litellm import Router

from backend.app.core.config import settings
from backend.app.infrastructure.ai import custom_gateway as cg
from backend.app.infrastructure.ai.custom_gateway import CustomGatewayService
from backend.app.infrastructure.ai.hybrid_gateway import HybridGatewayService
from backend.app.infrastructure.ai.litellm_client import LiteLLMService

PROMPT = [
    {"role": "user", "content": "Reply with the single word OK and nothing else."}
]


@dataclass
class Result:
    gateway: str
    ok: bool
    latency_ms: float
    model: str | None = None
    resolved: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None
    cost_usd: float | None = None
    pricing_known: bool | None = None
    cached: bool = False
    error: str | None = None


@dataclass
class Summary:
    gateway: str
    calls: int = 0
    ok: int = 0
    errors: list[str] = field(default_factory=list)
    latencies: list[float] = field(default_factory=list)
    tokens_in: list[int] = field(default_factory=list)
    tokens_out: list[int] = field(default_factory=list)
    costs: list[float] = field(default_factory=list)
    pricing_known: list[bool] = field(default_factory=list)
    cache_hits: int = 0
    resolved: set[str] = field(default_factory=set)

    def add(self, r: Result) -> None:
        self.calls += 1
        if r.ok:
            self.ok += 1
            self.latencies.append(r.latency_ms)
            if r.prompt_tokens is not None:
                self.tokens_in.append(r.prompt_tokens)
            if r.completion_tokens is not None:
                self.tokens_out.append(r.completion_tokens)
            if r.cost_usd is not None:
                self.costs.append(r.cost_usd)
            if r.pricing_known is not None:
                self.pricing_known.append(r.pricing_known)
            if r.cached:
                self.cache_hits += 1
            if r.resolved:
                self.resolved.add(r.resolved)
        else:
            self.errors.append(r.error or "unknown")


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * p
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    frac = rank - low
    return ordered[low] * (1 - frac) + ordered[high] * frac


async def call_once(gateway: str, service: Any, model: str, timeout: float) -> Result:
    started = time.perf_counter()
    try:
        res = await asyncio.wait_for(
            service.complete(
                messages=PROMPT, model=model, temperature=0.0, max_tokens=8
            ),
            timeout=timeout,
        )
        latency_ms = (time.perf_counter() - started) * 1000
        return Result(
            gateway=gateway,
            ok=bool(str(res.get("content", "")).strip()),
            latency_ms=latency_ms,
            model=model,
            resolved=str(res.get("model") or ""),
            prompt_tokens=res.get("tokens_input"),
            completion_tokens=res.get("tokens_output"),
            cached_tokens=res.get("cached_tokens"),
            cost_usd=res.get("cost_usd"),
            pricing_known=res.get("pricing_known"),
            cached=bool(res.get("cached", False)),
            error=None if res.get("content") else "empty content",
        )
    except Exception as exc:  # noqa: BLE001 - benchmark must record any provider failure
        latency_ms = (time.perf_counter() - started) * 1000
        return Result(
            gateway=gateway,
            ok=False,
            latency_ms=latency_ms,
            model=model,
            error=f"{type(exc).__name__}: {exc}",
        )


def print_summary(s: Summary) -> None:
    p50 = percentile(s.latencies, 0.50)
    p95 = percentile(s.latencies, 0.95)
    print(f"\n[{s.gateway}]")
    print(f"  success: {s.ok}/{s.calls}")
    if s.errors:
        print(f"  errors: {s.errors[:3]}")
    if p50 is not None:
        print(
            f"  latency_ms: p50={p50:.1f} p95={p95:.1f} min={min(s.latencies):.1f} max={max(s.latencies):.1f}"
        )
    if s.tokens_in:
        print(
            f"  tokens_in: mean={statistics.mean(s.tokens_in):.1f} values={s.tokens_in}"
        )
    if s.tokens_out:
        print(
            f"  tokens_out: mean={statistics.mean(s.tokens_out):.1f} values={s.tokens_out}"
        )
    if s.costs:
        print(f"  cost_usd: total={sum(s.costs):.8f} values={s.costs}")
    if s.pricing_known:
        known = sum(1 for p in s.pricing_known if p)
        print(f"  pricing_known: {known}/{len(s.pricing_known)}")
    if s.cache_hits:
        print(f"  cache_hits: {s.cache_hits}/{s.ok}")
    if s.resolved:
        print(f"  resolved: {sorted(s.resolved)}")


def _keys_present() -> bool:
    return bool(
        settings.GROQ_API_KEY or settings.GEMINI_API_KEY or settings.OPENROUTER_API_KEY
    )


def _fallback_router() -> Router:
    """A throwaway Router whose primary key is deliberately invalid.

    This exercises LiteLLM's own fallback map (not just the service-level retry
    loop), while the fallback model uses the real Gemini key.
    """
    if not settings.GEMINI_API_KEY:
        raise SystemExit(
            "--force-fallback needs GEMINI_API_KEY for the fallback deployment"
        )
    return Router(
        model_list=[
            {
                "model_name": "fast_chat",
                "litellm_params": {
                    "model": "groq/qwen/qwen3.8-27b",
                    "api_key": "invalid-key-for-fallback-test",
                    "api_base": "https://api.groq.com/openai/v1",
                    "timeout": 15,
                },
            },
            {
                "model_name": "gemini_free",
                "litellm_params": {
                    "model": "gemini/gemini-3.5-flash-lite",
                    "api_key": settings.GEMINI_API_KEY,
                    "timeout": 30,
                },
            },
        ],
        fallbacks=[{"fast_chat": ["gemini_free"]}],
        num_retries=0,
        timeout=30,
    )


def _invalid_groq_key() -> Any:
    """Patch custom_gateway's key lookup so only Groq fails."""
    original = cg._provider_api_key

    def _lookup(provider: str) -> str | None:
        return (
            "invalid-key-for-fallback-test"
            if provider == "groq"
            else original(provider)
        )

    return patch.object(cg, "_provider_api_key", side_effect=_lookup)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live", action="store_true", help="Actually make provider calls (required)."
    )
    parser.add_argument(
        "--calls", type=int, default=5, help="Calls per gateway (default 5)."
    )
    parser.add_argument(
        "--model",
        default="fast_chat",
        help="Model group to benchmark (default fast_chat).",
    )
    parser.add_argument(
        "--timeout", type=float, default=45.0, help="Per-call timeout in seconds."
    )
    parser.add_argument(
        "--gateway", choices=["both", "litellm", "custom", "hybrid"], default="both"
    )
    parser.add_argument(
        "--force-fallback",
        action="store_true",
        help="Deliberately break the primary provider to observe the fallback path.",
    )
    args = parser.parse_args()

    if not args.live:
        print(
            "Refusing to run: pass --live to make real provider calls.", file=sys.stderr
        )
        return 2
    if not _keys_present():
        print(
            "No provider key found. Set GROQ_API_KEY / GEMINI_API_KEY / OPENROUTER_API_KEY "
            "in backend/.env (gitignored) or the process environment.",
            file=sys.stderr,
        )
        return 2

    services: list[tuple[str, Any]] = []
    if args.gateway in ("both", "litellm"):
        router = _fallback_router() if args.force_fallback else None
        services.append(
            (
                "litellm",
                LiteLLMService(llm_router=router) if router else LiteLLMService(),
            )
        )
    if args.gateway in ("both", "custom"):
        services.append(("custom", CustomGatewayService()))
    if args.gateway == "hybrid":
        services.append(
            (
                "hybrid",
                HybridGatewayService(
                    primary=CustomGatewayService(), fallback=LiteLLMService()
                ),
            )
        )

    for name, service in services:
        summary = Summary(gateway=name)
        print(f"Running {args.calls} calls against {name} (model={args.model}) ...")
        # Only the custom primary needs the invalid-Groq patch; LiteLLM uses a
        # throwaway Router with the invalid primary above, and hybrid intentionally
        # breaks only its custom primary so the LiteLLM fallback can answer.
        context = (
            _invalid_groq_key()
            if args.force_fallback and name in ("custom", "hybrid")
            else nullcontext()
        )
        with context:
            for i in range(args.calls):
                r = await call_once(name, service, args.model, args.timeout)
                summary.add(r)
                status = "ok" if r.ok else f"error={r.error}"
                print(f"  {i + 1}/{args.calls}: {r.latency_ms:.1f} ms {status}")
        print_summary(summary)

    print(
        "\nDone. Copy the measured numbers into docs/llm-gateway-eval.md (do not invent values)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
