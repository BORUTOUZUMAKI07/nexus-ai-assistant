"""Unit tests for the custom gateway's Router-style policy layer.

No network, no provider keys, no event loop: these pin deployment loading,
weighted selection, sliding-window rate admission, and retry classification /
backoff, which are the behaviours the custom gateway used to lack.
"""

from __future__ import annotations

import random

import httpx
import pytest
from backend.app.infrastructure.ai.gateway_policy import (
    Deployment,
    DeploymentRateLimiter,
    WeightedDeploymentSelector,
    estimate_prompt_tokens,
    is_retryable,
    load_deployments,
    retry_delay,
)


class _Router:
    def __init__(self, model_list: list[dict]):
        self.model_list = model_list


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _status_error(code: int, headers: dict[str, str] | None = None) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    response = httpx.Response(code, request=request, headers=headers or {})
    return httpx.HTTPStatusError("provider error", request=request, response=response)


# ── Deployment loading ───────────────────────────────────────────────────────


def test_load_deployments_groups_a_pool_and_keeps_policy_fields():
    router = _Router(
        [
            {
                "model_name": "fast_chat",
                "litellm_params": {
                    "model": "groq/qwen/qwen3.8-27b",
                    "weight": 3,
                    "rpm": 30,
                    "tpm": 6000,
                    "timeout": 12,
                },
            },
            {
                "model_name": "fast_chat",
                "litellm_params": {"model": "gemini/gemini-3.5-flash-lite", "weight": 1},
            },
            {"model_name": "complex_reasoning", "litellm_params": {"model": "groq/openai/gpt-oss-120b"}},
        ]
    )

    grouped = load_deployments(router, default_rpm=7, default_tpm=700, default_timeout=25.0)

    assert set(grouped) == {"fast_chat", "complex_reasoning"}
    primary, secondary = grouped["fast_chat"]
    assert primary.provider == "groq"
    assert primary.model == "groq/qwen/qwen3.8-27b"
    assert (primary.weight, primary.rpm, primary.tpm, primary.timeout) == (3.0, 30, 6000, 12.0)
    assert secondary.provider == "gemini"
    # No explicit weight means the neutral default; no explicit budgets means
    # the operator's global default is applied.
    assert secondary.weight == 1.0
    assert (secondary.rpm, secondary.tpm, secondary.timeout) == (7, 700, 25.0)
    # Two deployments of the same group must not share a state key.
    assert primary.key != secondary.key


def test_load_deployments_treats_explicit_zero_as_disabled():
    router = _Router(
        [
            {
                "model_name": "fast_chat",
                "litellm_params": {"model": "groq/qwen/qwen3.8-27b", "rpm": 0, "tpm": 0},
            }
        ]
    )

    deployment = load_deployments(router, default_rpm=50, default_tpm=5000)["fast_chat"][0]

    assert deployment.rpm == 0
    assert deployment.tpm == 0


def test_load_deployments_skips_incomplete_entries():
    router = _Router(
        [
            {"model_name": "", "litellm_params": {"model": "groq/x"}},
            {"model_name": "fast_chat", "litellm_params": {}},
            "not-a-dict",
        ]
    )

    assert load_deployments(router) == {}


# ── Weighted selection ───────────────────────────────────────────────────────


def _deployment(name: str, weight: float) -> Deployment:
    return Deployment(group="g", model=f"groq/{name}", provider="groq", weight=weight)


def test_weighted_selector_sends_most_traffic_to_the_heaviest_deployment():
    selector = WeightedDeploymentSelector(rng=random.Random(1234))
    heavy = _deployment("heavy", 3.0)
    light = _deployment("light", 1.0)

    first_choices = [selector.order([heavy, light])[0] for _ in range(2000)]
    heavy_share = first_choices.count(heavy) / len(first_choices)

    assert 0.65 < heavy_share < 0.85, heavy_share


def test_weighted_selector_orders_every_deployment_exactly_once():
    selector = WeightedDeploymentSelector(rng=random.Random(7))
    deployments = [_deployment(f"d{i}", weight) for i, weight in enumerate([1.0, 2.0, 5.0])]

    ordered = selector.order(deployments)

    assert sorted(d.model for d in ordered) == sorted(d.model for d in deployments)


def test_zero_weight_deployment_is_only_used_as_a_last_resort():
    selector = WeightedDeploymentSelector(rng=random.Random(3))
    active = _deployment("active", 1.0)
    parked = _deployment("parked", 0.0)

    for _ in range(50):
        assert selector.order([parked, active])[0] is active
    assert selector.order([parked]) == [parked]


def test_single_deployment_skips_selection():
    selector = WeightedDeploymentSelector(rng=random.Random(0))
    only = _deployment("only", 0.0)
    assert selector.order([only]) == [only]


# ── Rate limiting ────────────────────────────────────────────────────────────


def test_rate_limiter_enforces_rpm_with_a_sliding_window():
    clock = _Clock()
    limiter = DeploymentRateLimiter(window_seconds=60.0, clock=clock)
    deployment = Deployment(group="g", model="groq/m", provider="groq", rpm=2)

    assert limiter.try_acquire(deployment) is True
    assert limiter.try_acquire(deployment) is True
    assert limiter.try_acquire(deployment) is False

    clock.advance(59.0)
    assert limiter.try_acquire(deployment) is False, "window is 60s, not 59s"

    clock.advance(2.0)
    assert limiter.try_acquire(deployment) is True


def test_rate_limiter_enforces_tpm_and_records_completion_tokens():
    clock = _Clock()
    limiter = DeploymentRateLimiter(window_seconds=60.0, clock=clock)
    deployment = Deployment(group="g", model="groq/m", provider="groq", tpm=10)

    assert limiter.try_acquire(deployment, prompt_tokens=6) is True
    assert limiter.try_acquire(deployment, prompt_tokens=5) is False

    limiter.record_tokens(deployment, 4)  # 6 reserved + 4 generated = 10
    assert limiter.try_acquire(deployment, prompt_tokens=1) is False

    clock.advance(61.0)
    assert limiter.try_acquire(deployment, prompt_tokens=1) is True


def test_rate_limiter_is_a_noop_when_budgets_are_zero():
    limiter = DeploymentRateLimiter(clock=_Clock())
    deployment = Deployment(group="g", model="groq/m", provider="groq", rpm=0, tpm=0)

    assert all(limiter.try_acquire(deployment, prompt_tokens=10_000) for _ in range(100))
    limiter.record_tokens(deployment, 10_000)  # must not raise or track
    assert limiter.try_acquire(deployment) is True


def test_rate_limits_are_per_deployment_not_per_group():
    limiter = DeploymentRateLimiter(clock=_Clock())
    first = Deployment(group="g", model="groq/a", provider="groq", rpm=1, deployment_id="a")
    second = Deployment(group="g", model="groq/b", provider="groq", rpm=1, deployment_id="b")

    assert limiter.try_acquire(first) is True
    assert limiter.try_acquire(first) is False
    assert limiter.try_acquire(second) is True


# ── Retry classification and backoff ─────────────────────────────────────────


@pytest.mark.parametrize("code", [408, 409, 425, 429, 500, 502, 503, 504, 529])
def test_retryable_status_codes(code: int):
    assert is_retryable(_status_error(code)) is True


@pytest.mark.parametrize("code", [400, 401, 403, 404, 422])
def test_non_retryable_status_codes(code: int):
    assert is_retryable(_status_error(code)) is False


def test_transport_and_timeout_errors_are_retryable():
    assert is_retryable(httpx.ReadTimeout("slow")) is True
    assert is_retryable(httpx.RemoteProtocolError("reset")) is True
    assert is_retryable(RuntimeError("model returned empty output")) is False


def test_retry_delay_grows_then_caps_and_stays_bounded():
    rng = random.Random(0)
    first = retry_delay(0, base=0.1, cap=1.0, jitter=0.0, rng=rng)
    second = retry_delay(1, base=0.1, cap=1.0, jitter=0.0, rng=rng)
    late = retry_delay(10, base=0.1, cap=1.0, jitter=0.0, rng=rng)

    assert first == pytest.approx(0.1)
    assert second == pytest.approx(0.2)
    assert late == pytest.approx(1.0)


def test_retry_delay_honors_retry_after_up_to_the_cap():
    exc = _status_error(429, headers={"retry-after": "1.5"})
    assert retry_delay(0, exc, base=0.1, cap=2.0, jitter=0.0) == pytest.approx(1.5)

    too_long = _status_error(429, headers={"retry-after": "30"})
    assert retry_delay(0, too_long, base=0.1, cap=2.0, jitter=0.0) == pytest.approx(2.0)


def test_estimate_prompt_tokens_handles_text_and_multimodal_blocks():
    assert estimate_prompt_tokens([{"role": "user", "content": "hello world"}]) == 3
    assert (
        estimate_prompt_tokens(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hello"},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                    ],
                }
            ]
        )
        >= 1
    )
