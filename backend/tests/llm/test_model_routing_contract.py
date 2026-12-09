"""
Contract tests for the LiteLLM model routing tables.

Why this file exists
--------------------
``litellm_client.py`` carries three tables that have to agree with each other
and with the router's own fallback declarations:

  * ``model_list``            -- what the router will actually call
  * ``_GROUP_TO_MODEL``       -- group -> model, used for token/cost attribution
  * ``_MODEL_GROUP_ALIASES``  -- a model name a caller passed -> group

Nothing enforced that agreement, and the tables had already drifted once: after
the free-tier remap, ``qwen3.8-27b`` was deployed as ``fast_chat`` while the
alias map still pointed it at ``complex_reasoning``, which serves a *different*
model. Every such call would have run one model and had its tokens and cost
recorded against another, and nothing in the test suite could see it. That is the
same class of defect as the repository-filter operator gap in the D3 tests -- a
table that is right in isolation and wrong in composition.

The checks below are about agreement between tables, so they are cheap and need
no network, no API key, and no database.
"""

import pytest
from backend.app.infrastructure.ai import litellm_client as lc

GROUPS = [entry["model_name"] for entry in lc.model_list]

# A group may deliberately appear more than once so weighted load balancing has
# something to select between. Any *other* repeated group is an accident and is
# rejected below.
MULTI_DEPLOYMENT_GROUPS = {"fast_chat"}


def _model_of(group: str) -> str:
    for entry in lc.model_list:
        if entry["model_name"] == group:
            return entry["litellm_params"]["model"]
    raise AssertionError(f"{group} is not in model_list")


# ── model_list itself ────────────────────────────────────────────────────────


def test_groups_are_unique_except_documented_multi_deployment_groups():
    """A duplicate model_name is only valid when it is a deliberate pool.

    Several deployments under one ``model_name`` are what makes weighted
    selection and in-group failover work. Everywhere else, a duplicate still
    makes the router's fallback map ambiguous, so it is only allowed for the
    groups declared in ``MULTI_DEPLOYMENT_GROUPS``.
    """
    duplicates = {g for g in GROUPS if GROUPS.count(g) > 1}
    undeclared = sorted(duplicates - MULTI_DEPLOYMENT_GROUPS)
    assert undeclared == [], f"undeclared duplicate model_name entries: {undeclared}"


def test_every_group_declares_a_model_and_a_key():
    for entry in lc.model_list:
        params = entry["litellm_params"]
        assert params.get("model"), f"{entry['model_name']} has no model"
        # None is the dangerous value: LiteLLM does not reject it at construction,
        # it fails at call time with a provider auth error, which the fallback
        # chain then turns into a slower but still-working request. So the check
        # is that the key is *plumbed*, not that it is set in this environment.
        assert "api_key" in params, f"{entry['model_name']} never sets api_key"


def test_fast_chat_has_a_second_failover_deployment():
    """`fast_chat` pools Groq with a Gemini failover-only deployment.

    Weight 0 is deliberate: measured Gemini flash-lite is ~10x slower than Groq
    with multi-second stalls, so it must not take healthy traffic. It is still in
    the group, so a Groq failure fails over inside the group instead of paying a
    whole cross-group fallback.
    """
    deployments = [entry for entry in lc.model_list if entry["model_name"] == "fast_chat"]
    assert len(deployments) == 2, "fast_chat should pool Groq with a second deployment"
    models = [entry["litellm_params"]["model"] for entry in deployments]
    assert models[0] == "groq/qwen/qwen3.8-27b", "the first entry stays the cost/attribution primary"
    weights = [entry["litellm_params"].get("weight", 1) for entry in deployments]
    assert weights[0] > 0, "Groq must serve the healthy path"
    assert weights[1] == 0, "Gemini is failover-only; weight 0 keeps it out of the healthy path"
    assert all(entry["litellm_params"]["timeout"] == 12 for entry in deployments)


def test_groups_that_share_a_model_are_declared_not_accidental():
    """A shared slug is allowed, but only if the code says so on purpose.

    `large_context` deliberately reuses `fast_chat`'s model, and the second
    `fast_chat` deployment deliberately reuses `gemini_free`'s flash-lite slug
    so the group has a non-Groq failover option. This test exists so that adding
    a *silent* repeat -- which is what turns one provider outage into a total
    outage -- has to be acknowledged here first.
    """
    documented = {("fast_chat", "large_context"), ("fast_chat", "gemini_free")}
    seen: dict[str, list[str]] = {}
    for entry in lc.model_list:
        seen.setdefault(entry["litellm_params"]["model"], []).append(entry["model_name"])
    for model, groups in seen.items():
        if len(groups) < 2:
            continue
        for pair in zip(sorted(groups), sorted(groups)[1:]):
            assert (pair[0], pair[1]) in documented or (pair[1], pair[0]) in documented, (
                f"{model} is now shared by {groups} but that pairing is not "
                f"documented; add it to `documented` only if it is deliberate"
            )


# ── _GROUP_TO_MODEL vs model_list ────────────────────────────────────────────


def test_group_to_model_covers_exactly_the_deployed_groups():
    assert set(lc._GROUP_TO_MODEL) == set(GROUPS), (
        "_GROUP_TO_MODEL and model_list disagree; a group missing from one is either unroutable or unattributable"
    )


def test_group_to_model_names_the_model_that_group_actually_calls():
    """The drift this file exists for.

    `_GROUP_TO_MODEL` is what token and cost maths reads. If it disagrees with
    `model_list`, usage is attributed to a model that was never called -- the
    live-evals cost table and the spend meter both trust it.
    """
    for group, model in lc._GROUP_TO_MODEL.items():
        actual = _model_of(group)
        assert model == actual, f"_GROUP_TO_MODEL[{group!r}] says {model!r} but model_list runs {actual!r}"


def test_resolve_provider_model_agrees_with_the_table():
    for group in GROUPS:
        assert lc.resolve_provider_model(group) == lc._GROUP_TO_MODEL[group]


# ── aliases ──────────────────────────────────────────────────────────────────


def test_every_alias_points_at_a_real_group():
    for alias, group in lc._MODEL_GROUP_ALIASES.items():
        assert group in GROUPS, f"alias {alias!r} -> {group!r}, which is not a deployed model group"


def test_current_aliases_resolve_to_the_group_running_that_model():
    """A current alias is a promise; a legacy one is a courtesy.

    `_CURRENT_MODEL_ALIASES` claims these names are the models we deploy, so the
    group they resolve to has to be a group that serves them. This is the check
    that fails for `qwen3.8-27b -> complex_reasoning`.
    """
    for alias, group in lc._CURRENT_MODEL_ALIASES.items():
        served = _model_of(group)
        # Compare on the last path segment so `groq/qwen/qwen3.8-27b` and
        # `qwen3.8-27b` both match a served model of `groq/qwen/qwen3.8-27b`.
        bare = alias.split("/", 1)[-1]
        assert bare in served.split("/", 1)[-1], (
            f"{alias!r} is declared as a currently-deployed model but resolves to {group!r}, which serves {served!r}"
        )


def test_current_and_legacy_aliases_do_not_overlap():
    overlap = sorted(set(lc._CURRENT_MODEL_ALIASES) & set(lc._LEGACY_MODEL_ALIASES))
    assert overlap == [], (
        f"{overlap} are in both tables; the current one wins, so the legacy entry "
        f"is dead and one of the two claims is wrong"
    )


def test_every_deployed_model_is_reachable_by_name():
    """A model the router calls should be addressable without knowing the group.

    Without this, a caller can only reach a deployed model by knowing the
    internal group name, which is the thing the aliases exist to hide.
    """
    for group in GROUPS:
        model = _model_of(group)
        bare = model.split("/", 1)[-1]
        assert bare in lc._MODEL_GROUP_ALIASES or model in lc._MODEL_GROUP_ALIASES, (
            f"deployed model {model!r} has no alias"
        )


def test_config_defaults_all_resolve_to_a_deployed_group():
    """A default that resolves to nothing falls through the router unrecognised.

    `FAST_MODEL` and `DEFAULT_MODEL` in core/config.py still carry Groq slugs
    from before the remap, so they land in the legacy table. That is the intended
    behaviour, but it is only safe while the legacy table keeps covering them --
    and a renamed model in config.py would otherwise look like a working
    default right up until a request was made.
    """
    from backend.app.core.config import settings

    for setting_name in ("DEFAULT_MODEL", "FAST_MODEL", "MEMORY_EXTRACTION_MODEL"):
        value = getattr(settings, setting_name, None)
        if not value:
            continue
        assert lc.resolve_model_group(value) in GROUPS, f"{setting_name}={value!r} does not resolve to a deployed group"


# ── the free fallback layer ──────────────────────────────────────────────────


def test_the_answer_groups_fall_back_to_gemini_free():
    """Every free text layer can fail at once; one group has to survive that.

    Groq is denied at the egress under some VPNs, OpenRouter's
    ``free-models-per-day`` cap is account-wide and can be exhausted, and the
    larger free Gemini slug (``vision_analysis``) 503s under demand. Without
    ``gemini_free`` in these chains a text-only request has no reachable group --
    the request fails even though a free provider is answering. The chain is code,
    so this reads ``router.fallbacks`` rather than trusting the comment above it.
    """
    by_group = {next(iter(entry)): next(iter(entry.values())) for entry in lc.router.fallbacks}
    for group in ("fast_chat", "complex_reasoning", "large_context", "vision_analysis"):
        assert "gemini_free" in by_group[group], (
            f"{group} no longer falls back to gemini_free; the free fallback layer "
            f"has no reachable provider when Groq and OpenRouter both fail"
        )


def test_gemini_free_runs_the_available_free_slug():
    """`gemini_free` is only useful if it runs the slug that actually answers.

    It exists because ``gemini-3.5-flash`` returns 503 under load while
    ``gemini-3.5-flash-lite`` keeps serving, so pinning the group to the wrong
    slug silently makes the whole fallback layer dead again.
    """
    assert _model_of("gemini_free") == "gemini/gemini-3.5-flash-lite"


# ── A fallback must leave a trace ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_provider_fallback_is_logged_rather_than_inferred(monkeypatch):
    """The router falls back inside litellm, where this module cannot see it.

    Observed live on 2026-11-01: every run of a session logged
    ``model=complex_reasoning resolved=gemini-3.5-flash-lite`` -- the picker's
    Groq group never answering -- and nothing in the log said a fallback had
    happened. The only evidence was a model name in a field nobody was reading,
    so it read as a routing bug rather than a transient provider failure. The
    warning below is that missing signal.

    A fallback is not an error: the answer is real, it just came from elsewhere,
    so this must log and still return the content.
    """

    class _Usage:
        prompt_tokens = 3
        completion_tokens = 4

    class _Msg:
        content = "from gemini"
        tool_calls = None

    class _Choice:
        message = _Msg()

    class _Resp:
        model = "gemini/gemini-3.5-flash-lite"
        usage = _Usage()
        choices = [_Choice()]

    async def _fake(**_kwargs):
        return _Resp()

    events: list[tuple[str, dict]] = []

    class _Logger:
        def warning(self, event, **kw):
            events.append((event, kw))

        def info(self, event, **kw):
            events.append((event, kw))

    monkeypatch.setattr(lc, "logger", _Logger())
    monkeypatch.setattr(lc, "charge_tokens", lambda _n: None)
    monkeypatch.setattr(lc, "completion_cost", lambda **_kw: 0.0)
    monkeypatch.setattr(lc.router, "acompletion", _fake)

    # Pin the LiteLLM implementation: the app default is hybrid, whose primary
    # is the custom gateway, so `ai_client` would not exercise this path.
    result = await lc.litellm_service.complete(
        messages=[{"role": "user", "content": "hi"}],
        model="complex_reasoning",
        max_tokens=16,
    )

    assert result["content"] == "from gemini"
    fallbacks = [kw for name, kw in events if name == "llm_provider_fallback"]
    assert fallbacks, "a fallback to another group must be logged"
    assert fallbacks[0]["model"] == "complex_reasoning"
    assert fallbacks[0]["resolved_group"] == "gemini_free"


def test_routing_a_multimodal_turn_does_not_raise():
    """A vision turn must route on its text, not crash on its content blocks.

    Live defect: `route()` called `.strip()` on the raw message content, and a
    vision turn's content is a list of OpenAI-style blocks. The router is the
    second node in the graph, so EVERY image send died there with
    ``'list' object has no attribute 'strip'`` -- the user turn was stored, no
    model was ever called, and the transcript stayed silent. The extractor keeps
    the words so hints still apply.
    """
    from backend.app.agents.orchestrator.model_router import route

    blocks = [
        {"type": "text", "text": "Compare these two charts step by step"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]
    decision = route(blocks)
    # The text still drives the choice: a complex hint must not be lost just
    # because the message also carries an image.
    assert decision.group == "complex_reasoning"

    # The degenerate shapes must not raise either.
    assert route([]).group in ("fast_chat", "complex_reasoning")
    assert route(None).group == "fast_chat"
