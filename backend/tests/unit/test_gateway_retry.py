import time
from types import SimpleNamespace

import pytest

from app.core.errors import RateLimited, TransientError
from app.providers import gemini


def _gw(monkeypatch, once):
    gw = gemini.Gateway.__new__(gemini.Gateway)
    gw.s = SimpleNamespace(llm_retry_rounds=2, llm_retry_max_wait_s=15)
    monkeypatch.setattr(gw, "_generate_once", once)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    return gw


def test_brief_outage_of_every_provider_is_retried(monkeypatch):
    calls = []

    def once(*a):
        calls.append(1)
        if len(calls) < 3:
            raise TransientError("503 high demand", retry_after=0.01)
        return "ok"

    assert _gw(monkeypatch, once).generate_text("s", "p", "x") == "ok"
    assert len(calls) == 3


def test_long_quota_window_is_not_waited_out(monkeypatch):
    calls = []

    def once(*a):
        calls.append(1)
        raise RateLimited("daily quota", retry_after=68000)

    with pytest.raises(RateLimited):
        _gw(monkeypatch, once).generate_text("s", "p", "x")
    assert len(calls) == 1


def test_gives_up_after_the_configured_rounds(monkeypatch):
    calls = []

    def once(*a):
        calls.append(1)
        raise TransientError("still down", retry_after=1)

    with pytest.raises(TransientError):
        _gw(monkeypatch, once).generate_text("s", "p", "x")
    assert len(calls) == 3  # first try + 2 retry rounds


def test_bare_json_list_is_normalised(monkeypatch):
    gw = _gw(monkeypatch, lambda *a: '[{"i": 1, "s": 3}]')
    assert gw.generate_json("s", "p", "rerank", list_key="scores") == {"scores": [{"i": 1, "s": 3}]}
    assert gw.generate_json("s", "p", "analyze") == {"i": 1, "s": 3}


# ---------- model router: per-model cooldowns ----------
from app.core.errors import PermanentError  # noqa: E402


class FakeRedis:
    def __init__(self):
        self.d = {}

    def setex(self, k, ttl, v):
        self.d[k] = time.monotonic() + ttl

    def pttl(self, k):
        left = self.d.get(k, 0) - time.monotonic()
        return int(left * 1000) if left > 0 else -2


def _router(monkeypatch, behaviour):
    """behaviour: {(provider, model): exception-or-text}. Returns (gateway, calls)."""
    r = FakeRedis()
    monkeypatch.setattr(gemini, "cache", lambda: r)
    gw = gemini.Gateway.__new__(gemini.Gateway)
    gw.s = SimpleNamespace(gemini_api_key="k", gemini_model="g1", gemini_model_fallbacks="g2", groq_api_key="k",
                           groq_model="q1", groq_model_fallbacks="q2", llm_retry_rounds=0, llm_retry_max_wait_s=15)
    calls = []

    def answer(provider, model):
        calls.append((provider, model))
        out = behaviour.get((provider, model), "ok")
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(gw, "_gemini_generate", lambda model, *a, **k: answer("gemini", model))
    monkeypatch.setattr(gw, "_groq_generate", lambda *a, model=None, **k: answer("groq", model))
    return gw, calls


def test_overloaded_model_falls_through_and_is_skipped_next_time(monkeypatch):
    gw, calls = _router(monkeypatch, {("gemini", "g1"): TransientError("503 high demand")})
    assert gw.generate_text("s", "p", "x") == "ok"
    assert calls == [("gemini", "g1"), ("gemini", "g2")]
    calls.clear()
    gw.generate_text("s", "p", "x")
    assert calls == [("gemini", "g2")], "a cooling model is not called again"


def test_withdrawn_model_is_skipped(monkeypatch):
    gw, calls = _router(monkeypatch, {("gemini", "g1"): PermanentError("404 NOT_FOUND no longer available", code="404")})
    assert gw.generate_text("s", "p", "x") == "ok"
    assert gw.cooldown_left("gemini", "g1") > 3600


def test_request_too_large_for_one_model_tries_the_next_without_cooling_it(monkeypatch):
    gw, calls = _router(monkeypatch, {("gemini", "g1"): RateLimited("quota"), ("gemini", "g2"): RateLimited("quota"),
                                      ("groq", "q1"): PermanentError("Request too large", code="too_large")})
    assert gw.generate_text("s", "p", "x") == "ok"
    assert calls[-1] == ("groq", "q2")
    assert gw.cooldown_left("groq", "q1") == 0


def test_every_model_out_raises_rate_limited_with_soonest_return(monkeypatch):
    gw, _ = _router(monkeypatch, {m: RateLimited("quota", retry_after=30) for m in
                                  [("gemini", "g1"), ("gemini", "g2"), ("groq", "q1"), ("groq", "q2")]})
    with pytest.raises(RateLimited) as ei:
        gw.generate_text("s", "p", "x")
    assert 0 < ei.value.retry_after <= 30


def test_daily_quota_cools_for_at_least_an_hour(monkeypatch):
    gw, _ = _router(monkeypatch, {("gemini", "g1"): RateLimited("429 RESOURCE_EXHAUSTED [daily quota]", retry_after=40)})
    gw.generate_text("s", "p", "x")
    assert gw.cooldown_left("gemini", "g1") >= 3500


def test_vision_calls_never_route_to_groq(monkeypatch):
    gw, _ = _router(monkeypatch, {})
    assert all(p == "gemini" for p, _ in gw.candidates(vision=True))


def test_invalid_json_tries_the_next_model_without_cooling(monkeypatch):
    gw, calls = _router(monkeypatch, {("gemini", "g1"): '{"claims": [{"text": "cut o', ("gemini", "g2"): '{"claims": []}'})
    assert gw.generate_json("s", "p", "generate") == {"claims": []}
    assert calls == [("gemini", "g1"), ("gemini", "g2")]
    assert gw.cooldown_left("gemini", "g1") == 0


def test_thinking_does_not_eat_the_answer_budget(monkeypatch):
    seen = {}

    def generate_content(model, contents, config):
        seen["config"] = config
        return SimpleNamespace(text="{}", usage_metadata=None)

    gw = gemini.Gateway.__new__(gemini.Gateway)
    gw.s = SimpleNamespace(gemini_thinking_budget=None, llm_query_timeout_s=25, llm_timeout_s=60)
    gw._client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    gw._lock = gemini.threading.Lock()
    gw.gem_limiter = SimpleNamespace(acquire=lambda n: None)
    gw.gem_breaker = SimpleNamespace(success=lambda: None)
    monkeypatch.setattr(gw, "_record", lambda *a, **k: None)
    gw._gemini_generate("gemini-3-flash-preview", "s", "p", "rerank", True, 1500, 0.0, None)
    assert seen["config"].max_output_tokens == 1500 + gemini.THINKING_HEADROOM
    assert seen["config"].thinking_config.thinking_level.value.lower() == "low"
    gw._gemini_generate("gemini-2.5-flash", "s", "p", "rerank", True, 1500, 0.0, None)
    assert seen["config"].thinking_config is None
