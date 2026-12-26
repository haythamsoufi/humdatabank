"""Runtime hardening regressions: settings/client factory (AI-5/6/15), budgets (AI-17),
worker slots (AI-13), tool cache + confirmation tokens (AI-14/20/21), synthesis cost (AI-5).

DB- and LLM-free: fakes only.
"""

import logging
import time
from types import SimpleNamespace

import pytest
from flask import Flask, g

from app.services.ai import ai_settings
from app.services.ai.chat import inflight_turns
from app.services.ai.policies import usage_budget
from app.services.ai.providers import openai_client as oc


# ---------------------------------------------------------------------------
# ai_settings (AI-15 / AI-6)
# ---------------------------------------------------------------------------

def test_model_by_role_uses_config_then_defaults():
    cfg = {"OPENAI_MODEL": "gpt-5.2", "AI_VERIFIER_MODEL": "gpt-4o-mini"}
    assert ai_settings.get_model("chat", cfg) == "gpt-5.2"
    assert ai_settings.get_model("verifier", cfg) == "gpt-4o-mini"
    assert ai_settings.get_model("qa", cfg) == "gpt-5.2"
    assert ai_settings.get_model("chat", {}) == ai_settings.DEFAULT_CHAT_MODEL
    # Side-task roles default to the small non-reasoning model, not the chat model.
    assert ai_settings.get_model("title", {"OPENAI_MODEL": "gpt-5.2"}) == ai_settings.DEFAULT_AUX_MODEL
    assert ai_settings.get_model("rewrite", {"AI_QUERY_REWRITE_MODEL": " custom "}) == "custom"


@pytest.mark.parametrize(
    "model,reasoning",
    [("gpt-5-mini", True), ("gpt-6.1-terra", True), ("gpt-5.2", True), ("gpt-5.1-codex", True), ("o3-mini", True), ("gpt-4o-mini", False), ("gpt-4.1", False)],
)
def test_is_reasoning_model(model, reasoning):
    assert ai_settings.is_reasoning_model(model) is reasoning


def test_completion_token_kwargs_never_uses_max_tokens_and_adds_headroom_for_reasoning():
    reasoning = ai_settings.completion_token_kwargs("gpt-5-mini", 300)
    plain = ai_settings.completion_token_kwargs("gpt-4o-mini", 300)
    assert set(reasoning) == {"max_completion_tokens"} == set(plain)
    assert plain["max_completion_tokens"] == 300
    assert reasoning["max_completion_tokens"] == 300 + ai_settings.REASONING_TOKEN_HEADROOM


def test_sampling_kwargs_only_for_models_that_accept_them():
    assert ai_settings.sampling_kwargs("gpt-5-mini", temperature=0.2) == {}
    assert ai_settings.sampling_kwargs("gpt-6.1-terra", temperature=0.2) == {}
    assert ai_settings.sampling_kwargs("gpt-4o-mini", temperature=0.2, top_p=None) == {"temperature": 0.2}


def test_shutdown_chat_models_are_remapped():
    assert ai_settings.resolve_chat_model("gpt-5-mini") == "gpt-6.1-terra"
    assert ai_settings.resolve_chat_model("gpt-5-mini-2025-08-07") == "gpt-6.1-terra"
    assert ai_settings.get_model("chat", {"OPENAI_MODEL": "gpt-5-mini"}) == "gpt-6.1-terra"
    assert ai_settings.get_model("chat", {}) == "gpt-6.1-terra"
    assert ai_settings.resolve_chat_model("gpt-4o-mini") == "gpt-4o-mini"


def test_timeouts_and_retries_by_role_with_overrides():
    cfg = {"AI_HTTP_TIMEOUT_SECONDS": 90}
    assert ai_settings.get_timeout_seconds("verifier", cfg) == 25  # capped side call
    assert ai_settings.get_timeout_seconds("chat", cfg) == 90
    assert ai_settings.get_timeout_seconds("verifier", {**cfg, "AI_VERIFIER_TIMEOUT_SECONDS": "40"}) == 40
    assert ai_settings.get_max_retries("agent", {}) == 0
    assert ai_settings.get_max_retries("qa", {"AI_QA_MAX_RETRIES": "9"}) == 5  # clamped


def test_log_fallback_warns_and_counts(caplog):
    before = ai_settings.get_fallback_counts().get("unit_test_component", 0)
    with caplog.at_level(logging.WARNING, logger=ai_settings.logger.name):
        ai_settings.log_fallback("unit_test_component", ValueError("nope"), detail="using heuristic")
    assert ai_settings.get_fallback_counts()["unit_test_component"] == before + 1
    rec = [r for r in caplog.records if "unit_test_component" in r.getMessage()]
    assert rec and rec[0].levelno == logging.WARNING


# ---------------------------------------------------------------------------
# OpenAI client factory (AI-5)
# ---------------------------------------------------------------------------

def test_factory_requires_key():
    with pytest.raises(oc.OpenAIClientUnavailable):
        oc.get_openai_client(role="chat", config={})


def test_factory_applies_role_profile_and_caches():
    oc.reset_client_cache()
    cfg = {"AI_HTTP_TIMEOUT_SECONDS": 60}
    a = oc.get_openai_client(role="verifier", api_key="sk-test", config=cfg)
    b = oc.get_openai_client(role="verifier", api_key="sk-test", config=cfg)
    assert a is b
    assert a.max_retries == 0 and float(a.timeout) == 25.0
    c = oc.get_openai_client(role="verifier", api_key="sk-test", config=cfg, timeout=7, max_retries=2)
    assert c is not a and float(c.timeout) == 7.0 and c.max_retries == 2
    d = oc.get_openai_client(role="verifier", api_key="sk-test", config=cfg, cache=False)
    assert d is not a
    oc.reset_client_cache()


def test_is_retryable_openai_error_classifies_by_status_not_message():
    class E(Exception):
        def __init__(self, status, msg="x"):
            super().__init__(msg)
            self.status_code = status

    assert oc.is_retryable_openai_error(E(429))
    assert oc.is_retryable_openai_error(E(503))
    assert not oc.is_retryable_openai_error(E(400, "invalid model 500"))
    assert not oc.is_retryable_openai_error(E(401))
    assert not oc.is_retryable_openai_error(ValueError("rate limit 429 in text"))
    assert oc.is_retryable_openai_error(TimeoutError())


# ---------------------------------------------------------------------------
# synthesize_partial_answer bills its call (AI-5)
# ---------------------------------------------------------------------------

def _fake_client(content="Summary.", usage=(1000, 200), raises=None):
    class _Completions:
        calls = []

        def create(self, **kw):
            _Completions.calls.append(kw)
            if raises:
                raise raises
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                usage=SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1]),
            )

    return SimpleNamespace(chat=SimpleNamespace(completions=_Completions())), _Completions


STEPS = [{"action": "search_documents", "observation": {"success": True, "result": [{"content": "x"}]}}]


def test_synthesis_cost_goes_to_sink_and_uses_completion_tokens():
    from app.services.ai.runtime.runtime_utils import estimate_openai_cost, synthesize_partial_answer

    client, comps = _fake_client()
    sink = {}
    answer = synthesize_partial_answer(STEPS, client, "gpt-5-mini", cost_sink=sink)
    assert answer == "Summary."
    assert sink["cost"] == pytest.approx(estimate_openai_cost("gpt-5-mini", 1000, 200))
    kwargs = comps.calls[0]
    assert "max_tokens" not in kwargs and kwargs["max_completion_tokens"] >= 600


def test_synthesis_failure_is_logged_not_raised(caplog):
    from app.services.ai.runtime.runtime_utils import synthesize_partial_answer

    client, _ = _fake_client(raises=RuntimeError("down"))
    with caplog.at_level(logging.WARNING):
        out = synthesize_partial_answer(STEPS, client, "gpt-5-mini", cost_sink={})
    assert out.startswith("Based on partial analysis")
    assert any("synthesize_partial_answer" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------------------
# stream worker slots (AI-13)
# ---------------------------------------------------------------------------

@pytest.fixture
def clean_slots():
    def _drain():
        total, per = inflight_turns.worker_slot_counts()
        for key, n in per.items():
            for _ in range(n):
                inflight_turns.release_worker_slot(None if key == "anon" else int(key.split(":")[-1]))

    _drain()
    yield
    _drain()


def test_per_user_limit_returns_false_and_release_frees_slot(clean_slots):
    kw = dict(max_per_user=2, max_per_anon=1, max_global=10)
    assert inflight_turns.acquire_worker_slot(7, **kw)
    assert inflight_turns.acquire_worker_slot(7, **kw)
    assert not inflight_turns.acquire_worker_slot(7, **kw)
    assert inflight_turns.acquire_worker_slot(8, **kw)  # other user unaffected
    inflight_turns.release_worker_slot(7)
    assert inflight_turns.acquire_worker_slot(7, **kw)
    inflight_turns.release_worker_slot(7)
    inflight_turns.release_worker_slot(7)
    inflight_turns.release_worker_slot(8)
    assert inflight_turns.worker_slot_counts()[0] == 0


def test_global_and_anonymous_limits(clean_slots):
    kw = dict(max_per_user=5, max_per_anon=1, max_global=2)
    assert inflight_turns.acquire_worker_slot(None, **kw)
    assert not inflight_turns.acquire_worker_slot(None, **kw)  # anon cap
    assert inflight_turns.acquire_worker_slot(1, **kw)
    assert not inflight_turns.acquire_worker_slot(2, **kw)  # global cap
    inflight_turns.release_worker_slot(None)
    inflight_turns.release_worker_slot(1)


def test_release_without_acquire_is_safe(clean_slots):
    inflight_turns.release_worker_slot(12345)
    assert inflight_turns.worker_slot_counts()[0] == 0


# ---------------------------------------------------------------------------
# usage budget (AI-17)
# ---------------------------------------------------------------------------

@pytest.fixture
def budget_app(monkeypatch):
    app = Flask("budget-test")
    app.config.update(AI_DAILY_COST_BUDGET_ANON_USD=25, AI_DAILY_COST_BUDGET_USER_USD=10, AI_DAILY_COST_BUDGET_SYSTEM_USD=250)
    monkeypatch.setattr(usage_budget, "_shared_redis", lambda: None)
    usage_budget.reset_untraced_spend()
    usage_budget.reset_budget_cache()
    with app.app_context():
        yield app
    usage_budget.reset_untraced_spend()
    usage_budget.reset_budget_cache()


def test_anonymous_fails_closed_when_spend_lookup_fails(monkeypatch, budget_app):
    monkeypatch.setattr(usage_budget, "_persisted_spent_today", lambda scope, uid: -1.0)
    verdict = usage_budget.check_daily_cost_budget(None)
    assert verdict.allowed is False and verdict.reason == "lookup_failed"
    payload = usage_budget.budget_exceeded_payload(verdict)
    assert payload["error_type"] == "budget_unavailable"


def test_authenticated_user_still_fails_open_on_lookup_failure(monkeypatch, budget_app):
    monkeypatch.setattr(usage_budget, "_persisted_spent_today", lambda scope, uid: -1.0)
    assert usage_budget.check_daily_cost_budget(42).allowed is True


def test_budget_exceeded_by_persisted_spend(monkeypatch, budget_app):
    monkeypatch.setattr(usage_budget, "_persisted_spent_today", lambda scope, uid: 30.0 if scope == "anonymous" else 0.0)
    verdict = usage_budget.check_daily_cost_budget(None)
    assert not verdict.allowed and verdict.scope == "anonymous" and verdict.reason is None


def test_untraced_spend_counts_toward_budget(monkeypatch, budget_app):
    monkeypatch.setattr(usage_budget, "_persisted_spent_today", lambda scope, uid: 0.0)
    assert usage_budget.check_daily_cost_budget(None).allowed
    usage_budget.record_untraced_spend(26.0, None)  # e.g. title / rewrite / verifier calls
    verdict = usage_budget.check_daily_cost_budget(None)
    assert not verdict.allowed and verdict.scope == "anonymous"


def test_untraced_user_spend_is_per_user(monkeypatch, budget_app):
    monkeypatch.setattr(usage_budget, "_persisted_spent_today", lambda scope, uid: 0.0)
    usage_budget.record_untraced_spend(11.0, 5)
    assert not usage_budget.check_daily_cost_budget(5).allowed
    assert usage_budget.check_daily_cost_budget(6).allowed


def test_record_untraced_usage_prices_openai_usage(monkeypatch, budget_app):
    cost = usage_budget.record_untraced_usage(
        SimpleNamespace(prompt_tokens=1_000_000, completion_tokens=0), "gpt-4o-mini", user_id=9
    )
    assert cost == pytest.approx(0.15)
    assert usage_budget._shared_spent_today("user", 9) == pytest.approx(0.15)
    assert usage_budget._shared_spent_today("system", None) == pytest.approx(0.15)


def test_untraced_spend_uses_atomic_redis_counter_when_available(monkeypatch, budget_app):
    class FakePipe:
        def __init__(self, store):
            self.store, self.ops = store, []

        def incrbyfloat(self, k, v):
            self.ops.append(("incr", k, v))

        def expire(self, k, ttl):
            self.ops.append(("expire", k, ttl))

        def execute(self):
            for op in self.ops:
                if op[0] == "incr":
                    self.store[op[1]] = float(self.store.get(op[1], 0)) + op[2]

    class FakeRedis:
        def __init__(self):
            self.store = {}

        def pipeline(self):
            return FakePipe(self.store)

        def get(self, k):
            return self.store.get(k)

    fake = FakeRedis()
    monkeypatch.setattr(usage_budget, "_shared_redis", lambda: fake)
    usage_budget.record_untraced_spend(1.5, 3)
    usage_budget.record_untraced_spend(2.0, 3)
    assert usage_budget._shared_spent_today("user", 3) == pytest.approx(3.5)
    assert any(k.endswith(":user:3") for k in fake.store)
    # Nothing was kept in the in-process fallback.
    assert usage_budget._local_spend == {}


# ---------------------------------------------------------------------------
# tool cache (AI-21)
# ---------------------------------------------------------------------------

from app.services.ai.tools import _cache  # noqa: E402


@pytest.fixture(autouse=False)
def clean_cache():
    _cache.tool_cache_clear()
    yield
    _cache.tool_cache_clear()


def test_cache_ttl_expiry_and_lazy_prune(monkeypatch, clean_cache):
    now = [1000.0]
    monkeypatch.setattr(_cache.time, "time", lambda: now[0])
    _cache.tool_cache_set("a", {"v": 1}, 10, max_entries=100)
    _cache.tool_cache_set("b", {"v": 2}, 100, max_entries=100)
    assert _cache.tool_cache_get("a") == {"v": 1}
    now[0] += 50
    _cache.tool_cache_set("c", {"v": 3}, 100, max_entries=100)  # prune pass drops expired "a"
    assert _cache.tool_cache_size() == 2
    assert _cache.tool_cache_get("a") is None
    assert _cache.tool_cache_get("b") == {"v": 2}


def test_cache_overwrite_does_not_drop_fresh_entry_on_stale_heap_row(monkeypatch, clean_cache):
    now = [1000.0]
    monkeypatch.setattr(_cache.time, "time", lambda: now[0])
    _cache.tool_cache_set("k", {"v": 1}, 10, max_entries=100)
    _cache.tool_cache_set("k", {"v": 2}, 1000, max_entries=100)  # refreshed; old heap row is stale
    now[0] += 50
    _cache.tool_cache_set("other", {"v": 3}, 1000, max_entries=100)
    assert _cache.tool_cache_get("k") == {"v": 2}


def test_cache_size_cap_evicts_lru(clean_cache):
    for i in range(60):
        _cache.tool_cache_set(f"k{i}", {"v": i}, 1000, max_entries=50)
    assert _cache.tool_cache_size() == 50
    assert _cache.tool_cache_get("k0") is None
    assert _cache.tool_cache_get("k59") == {"v": 59}


def test_cache_heap_growth_is_bounded(clean_cache):
    for _ in range(5000):
        _cache.tool_cache_set("same", {"v": 1}, 1000, max_entries=50)
    assert len(_cache._EXPIRY_HEAP) <= 4 * 50 + 64 + 1


def test_bump_permission_epoch_invalidates_everything(clean_cache):
    _cache.tool_cache_set("k", {"v": 1}, 1000, max_entries=100)
    before = _cache.permission_epoch()
    assert _cache.bump_permission_epoch() == before + 1
    assert _cache.tool_cache_get("k") is None


# ---------------------------------------------------------------------------
# tool wrapper: cache key carries access fingerprint + epoch; logs no raw args (AI-20/21)
# ---------------------------------------------------------------------------

@pytest.fixture
def wrapper_env(monkeypatch, clean_cache):
    from app.services.ai.tools import registry

    app = Flask("tool-test")
    app.config.update(AI_TOOL_CACHE_ENABLED=True, AI_TOOL_CACHE_TTL_SECONDS=300)
    fingerprint = ["fp-A"]
    monkeypatch.setattr(registry, "resolve_ai_user_context", lambda: (1, "admin", True))
    monkeypatch.setattr(registry, "resolve_source_config", lambda: None)
    monkeypatch.setattr(registry, "resolve_form_builder_context", lambda: None)
    monkeypatch.setattr(registry, "log_tool_usage", lambda **kw: None)
    monkeypatch.setattr(registry, "access_fingerprint", lambda: fingerprint[0])
    with app.test_request_context():
        yield registry, fingerprint


def test_cache_key_changes_with_access_fingerprint_and_epoch(wrapper_env):
    registry, fingerprint = wrapper_env
    calls = []

    @registry.tool_wrapper
    def get_system_statistics():
        calls.append(1)
        return {"n": len(calls)}

    assert get_system_statistics()["result"] == {"n": 1}
    assert get_system_statistics()["cache_hit"] is True and len(calls) == 1
    fingerprint[0] = "fp-B"  # the user's effective permissions changed
    assert "cache_hit" not in get_system_statistics() and len(calls) == 2
    _cache.bump_permission_epoch()
    assert "cache_hit" not in get_system_statistics() and len(calls) == 3


def test_tool_call_log_contains_shape_and_hash_not_raw_kwargs(wrapper_env, caplog):
    registry, _ = wrapper_env

    @registry.tool_wrapper
    def get_country_information(country_identifier):
        return {"ok": True}

    secret = "jane.doe@example.org-SECRET"
    with caplog.at_level(logging.INFO, logger=registry.logger.name):
        get_country_information(country_identifier=secret)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert secret not in text
    assert "get_country_information" in text and "hash=" in text and "country_identifier" in text


def test_summarize_tool_args_is_stable_and_shape_only():
    from app.services.ai.tools.registry import summarize_tool_args

    a = summarize_tool_args((), {"query": "volunteers in Syria", "top_k": 5})
    b = summarize_tool_args((), {"top_k": 5, "query": "volunteers in Syria"})
    assert a == b
    assert "volunteers in Syria" not in a and "str[19]" in a and "int" in a


# ---------------------------------------------------------------------------
# destructive tool confirmation tokens (AI-14 / SEC-12)
# ---------------------------------------------------------------------------

from app.services.ai.tools import confirmation as conf  # noqa: E402

SECRET = "unit-test-secret"


@pytest.fixture(autouse=False)
def fresh_tokens():
    conf.reset_used_tokens()
    yield
    conf.reset_used_tokens()


def _issue(turn="t1", user=5, resource=3):
    return conf.issue_confirmation_token(
        action="discard_template_draft", user_id=user, resource_id=resource, turn_id=turn, secret=SECRET
    )


def _verify(token, turn="t2", user=5, resource=3, **kw):
    return conf.verify_confirmation_token(
        token, action="discard_template_draft", user_id=user, resource_id=resource, turn_id=turn, secret=SECRET, **kw
    )


def test_token_valid_only_in_later_turn(fresh_tokens):
    token = _issue("t1")
    assert _verify(token, turn="t1", consume=False) == (False, "same_turn")
    assert _verify(token, turn="t2") == (True, "ok")


def test_token_is_single_use(fresh_tokens):
    token = _issue()
    assert _verify(token)[0] is True
    assert _verify(token) == (False, "used")


@pytest.mark.parametrize(
    "kwargs,reason",
    [
        ({"user": 6}, "wrong_user"),
        ({"resource": 4}, "wrong_resource"),
        ({"turn": None}, "no_turn"),
    ],
)
def test_token_bound_to_user_resource_and_turn(fresh_tokens, kwargs, reason):
    assert _verify(_issue(), **kwargs) == (False, reason)


def test_token_rejects_missing_forged_expired(fresh_tokens):
    assert _verify(None) == (False, "missing")
    assert _verify("   ") == (False, "missing")
    assert _verify("forged.token.value") == (False, "invalid")
    assert _verify(_issue(), max_age=-1) == (False, "expired")
    other = conf.issue_confirmation_token(
        action="other_action", user_id=5, resource_id=3, turn_id="t1", secret=SECRET
    )
    assert _verify(other) == (False, "wrong_action")


@pytest.fixture
def discard_env(monkeypatch, clean_cache, fresh_tokens):
    from app.services.ai.tools import registry

    app = Flask("discard-test")
    app.config.update(AI_TOOL_CACHE_ENABLED=False, SECRET_KEY=SECRET)
    discarded = []

    class FakeService:
        def discard_draft(self, template_id, user):
            discarded.append(template_id)
            return {"template_id": template_id, "discarded_version_id": 99}

    monkeypatch.setattr(registry, "resolve_ai_user_context", lambda: (5, "admin", True))
    monkeypatch.setattr(registry, "resolve_source_config", lambda: None)
    monkeypatch.setattr(registry, "resolve_form_builder_context", lambda: None)
    monkeypatch.setattr(registry, "log_tool_usage", lambda **kw: None)
    monkeypatch.setattr(registry, "resolve_form_builder_user", lambda: SimpleNamespace(id=5))
    monkeypatch.setattr(registry.AIToolsRegistry, "_form_template_service", staticmethod(lambda: FakeService()))
    tools = registry.AIToolsRegistry.__new__(registry.AIToolsRegistry)
    with app.test_request_context():
        yield tools, discarded


def _turn(tid):
    g.ai_trace_id = tid


def test_discard_requires_confirmation_in_a_later_turn(discard_env):
    tools, discarded = discard_env

    _turn("trace-1")
    first = tools.discard_template_draft(template_id=3)
    assert first["success"] is True
    assert first["result"]["requires_confirmation"] is True and first["result"]["discarded"] is False
    token = first["result"]["confirmation_token"]
    assert discarded == []

    # The model tries to self-confirm inside the same turn -> refused.
    same = tools.discard_template_draft(template_id=3, confirmation_token=token)
    assert same["success"] is False and discarded == []

    # The user confirms in their next message (new turn) -> runs exactly once.
    _turn("trace-2")
    done = tools.discard_template_draft(template_id=3, confirmation_token=token)
    assert done["success"] is True and discarded == [3]

    replay = tools.discard_template_draft(template_id=3, confirmation_token=token)
    assert replay["success"] is False and discarded == [3]


def test_discard_token_for_one_template_cannot_discard_another(discard_env):
    tools, discarded = discard_env
    _turn("trace-1")
    token = tools.discard_template_draft(template_id=3)["result"]["confirmation_token"]
    _turn("trace-2")
    bad = tools.discard_template_draft(template_id=4, confirmation_token=token)
    assert bad["success"] is False and discarded == []


def test_discard_without_known_turn_never_executes(discard_env):
    tools, discarded = discard_env
    _turn("trace-1")
    token = tools.discard_template_draft(template_id=3)["result"]["confirmation_token"]
    _turn(None)
    res = tools.discard_template_draft(template_id=3, confirmation_token=token)
    assert res["success"] is False and discarded == []


def test_discard_tool_spec_advertises_confirmation_token():
    from app.services.ai.tools.form_template_specs import FORM_TEMPLATE_TOOL_SPECS

    spec = next(s for s in FORM_TEMPLATE_TOOL_SPECS if s["function"]["name"] == "discard_template_draft")
    assert "confirmation_token" in spec["function"]["parameters"]["properties"]
    assert spec["function"]["parameters"]["required"] == ["template_id"]


def test_template_service_errors_do_not_echo_exception_text():
    import inspect

    from app.services.forms import template_ai_service

    src = inspect.getsource(template_ai_service)
    assert 'FormTemplateAIError(f"Failed to' not in src
