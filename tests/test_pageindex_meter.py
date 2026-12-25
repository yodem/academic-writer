"""The dollar limit of the PageIndex helper: the highest cost of each paid call is set aside before the call."""
import asyncio
import pathlib
import sys
import types

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src" / "scripts" / "pageindex"))

from pilib.meter import DollarLimitExceeded, LLMMeter, price_of  # noqa: E402

MODEL = "gemini/gemini-3.8-flash"


def stub(monkeypatch, cost=0.001, fail=False):
    seen = []

    def completion(**kw):
        seen.append(kw)
        if fail:
            raise RuntimeError("no answer")
        return types.SimpleNamespace(usage=None, cost=cost)

    litellm = types.SimpleNamespace(completion=completion, acompletion=completion,
                                    completion_cost=lambda completion_response: completion_response.cost)
    monkeypatch.setitem(sys.modules, "litellm", litellm)
    return litellm, seen


def call(litellm):
    return litellm.completion(model=MODEL, messages=[{"role": "user", "content": "x" * 1000}])


def test_a_call_that_may_cost_more_than_is_left_is_not_sent(monkeypatch):
    litellm, seen = stub(monkeypatch)
    with LLMMeter(10, max_usd=0.001) as meter:
        with pytest.raises(DollarLimitExceeded):
            call(litellm)
    assert seen == [] and meter.dollar_hit and meter.summary()["charged_usd"] == 0


def test_the_reply_replaces_the_reservation_and_an_unanswered_call_keeps_it(monkeypatch):
    litellm, seen = stub(monkeypatch)
    with LLMMeter(10, max_usd=1.0) as meter:
        call(litellm)
    assert seen[0]["max_tokens"] > 0 and meter.summary()["charged_usd"] == pytest.approx(0.001)
    litellm, _ = stub(monkeypatch, fail=True)
    with LLMMeter(10, max_usd=1.0) as meter:
        with pytest.raises(RuntimeError):
            call(litellm)
    assert meter.summary()["charged_usd"] > 0.01


@pytest.mark.parametrize("status,charged", [(400, False), (429, False), (408, True), (499, True), (500, True)])
def test_a_call_the_api_refused_unbilled_costs_nothing(monkeypatch, status, charged):
    error = RuntimeError("refused")
    error.status_code = status

    def refuse(**kw):
        raise error

    async def arefuse(**kw):
        raise error

    litellm = types.SimpleNamespace(completion=refuse, acompletion=arefuse)
    monkeypatch.setitem(sys.modules, "litellm", litellm)
    with LLMMeter(10, max_usd=1.0) as meter:
        with pytest.raises(RuntimeError):
            call(litellm)
        first = meter.summary()["charged_usd"]
        with pytest.raises(RuntimeError):
            asyncio.run(litellm.acompletion(model=MODEL, messages=[{"role": "user", "content": "x"}]))
    assert (first > 0) is charged and (meter.summary()["charged_usd"] > first) is charged
    assert meter.summary()["llm_failures"] == 2


def test_a_reply_is_priced_from_its_usage_when_litellm_has_no_price(monkeypatch):
    usage = types.SimpleNamespace(prompt_tokens=1000, completion_tokens=100, total_tokens=1300)

    def unpriced(completion_response):
        raise Exception("this model isn't mapped yet")

    litellm = types.SimpleNamespace(completion=lambda **kw: types.SimpleNamespace(usage=usage), acompletion=None,
                                    completion_cost=unpriced)
    monkeypatch.setitem(sys.modules, "litellm", litellm)
    with LLMMeter(10, max_usd=1.0) as meter:
        call(litellm)
    sent, got = price_of(MODEL)
    expected = (1000 * sent + 300 * got) / 1_000_000
    assert meter.summary()["charged_usd"] == pytest.approx(expected)
    assert meter.summary()["cost_unknown_calls"] == 0 and meter.summary()["cost_usd"] > 0


def test_without_a_limit_nothing_changes(monkeypatch):
    litellm, seen = stub(monkeypatch)
    with LLMMeter(10) as meter:
        call(litellm)
    assert "max_tokens" not in seen[0] and "charged_usd" not in meter.summary()
